"""Build bounded preview controls from verified Unity draw bindings."""

import os
import re

from . import paths
from .material_evidence import matches_capture
from .game_extract.unity_surface import CAPS, LIMIT, filename, fingerprint
from .textures import asset_texture_key
from .verified_files import sha256_matches


def _color(facts, name, default):
    rgb = facts.get("colors", {}).get(name, default)[:3]
    return rgb if all(0 <= x <= 4 for x in rgb) else None


def _metal(facts):
    f = facts["floats"]
    if (f.get("_MetalMaterial") != 1 or f.get("_UseCharacterLeather", 0) != 0
            or f.get("_UseCharacterStockings", 0) != 0):
        return
    brightness, scale = f.get("_MTMapBrightness", -1), f.get("_MTMapTileScale", -1)
    dark = _color(facts, "_MTMapDarkColor", [0.65] * 3)
    light = _color(facts, "_MTMapLightColor", [1.5] * 3)
    if dark and light and 0 <= brightness <= 10 and 0 < scale <= 2:
        return dict(kind="metal", brightness=brightness, scale=scale, dark=dark, light=light, slots=["unity_metal"])


def _layers(facts):
    f = facts["floats"]
    if (f.get("_MatCap") != 1 or f.get("_UseMatCapMask") != 1 or f.get("_LegacyOtherData", 0)
            or f.get("_MatCapFX") != 0):
        return
    layers = []
    for i, name in enumerate(CAPS):
        suffix = name.removeprefix("_MatCapTex")
        if (not facts["textures"].get(name) or f.get("_MatCapTexID" + suffix) != 100
                or any(f.get("_MatCap" + field + suffix) != 0 for field in ("Refract", "USpeed", "VSpeed"))):
            continue
        mode = f.get("_MatCapBlendMode" + suffix)
        color = f.get("_MatCapColorBurst" + suffix, -1)
        alpha = f.get("_MatCapAlphaBurst" + suffix, -1)
        # Missing colors on legacy sidecars have a neutral preview. A new
        # extraction drops conflicting tints during renderer intersection.
        tint_name = "_MatCapColorTint" + suffix
        if "colors" in facts and tint_name not in facts["colors"]:
            continue
        tint = _color(facts, tint_name, [1] * 3)
        if mode in (0, 1, 2) and 0 <= color <= 4 and 0 <= alpha <= 4 and tint:
            layers.append(dict(region=i, mode=mode, color=color, alpha=alpha, tint=tint, slot=f"unity_cap{i}"))
    if layers:
        return dict(kind="regions", layers=layers, slots=[layer["slot"] for layer in layers])


def _shadow(facts):
    """Return the static GIMI ramp route when its complete signature agrees."""
    f = facts["floats"]
    if f.get("_UseShadowRamp") != 1 or not facts["textures"].get("_PackedShadowRampTex"):
        return
    area = f.get("_LightArea", 0.55)
    width = f.get("_ShadowRampWidth", 1)
    if not (0 <= area <= 2 and 0.2 <= width <= 3):
        return
    # The ramp is authored in sRGB and is sampled on the key light only.  The
    # controls are retained in the proof so later code cannot silently turn an
    # unsupported material into a generic ramp.
    return dict(kind="shadow", slots=["unity_shadow"], area=area, width=width,
                ramp="_PackedShadowRampTex")


def _stockings(facts):
    """Bounded fabric approximation for the explicitly enabled material."""
    f = facts["floats"]
    if f.get("_UseCharacterStockings") != 1 or not facts["textures"].get("_StockingsDetailTex"):
        return
    tiling = f.get("_StockingsDetailTilingNear", f.get("_StockingsDetailTiling", 1))
    strength = f.get("_StockingsDetailScale", 1)
    if not (0.05 <= tiling <= 32 and 0 <= strength <= 4):
        return
    return dict(kind="stockings", slots=["unity_stockings"], scale=tiling,
                strength=strength, detail="_StockingsDetailTex")


def _configs(facts, *, atlas):
    if atlas:
        config = _layers(facts)
        return [config] if config else []
    return [config for config in (_metal(facts), _shadow(facts), _stockings(facts)) if config]


def _config_slots(config):
    if config.get("kind") == "composite":
        return [slot for item in config["effects"] for slot in item["slots"]]
    return list(config["slots"])


def _config_native_slot(config, slot):
    if config.get("kind") == "composite":
        for item in config["effects"]:
            if slot in item["slots"]:
                return _config_native_slot(item, slot)
    return {
        "unity_metal": "_MTMap", "unity_shadow": "_PackedShadowRampTex",
        "unity_stockings": "_StockingsDetailTex",
    }.get(slot, CAPS[int(slot[-1])] if slot.startswith("unity_cap") else slot)


def _image(root, asset, row, name, expected, files, lookup):
    staged = row.get("surface_maps", {})
    digest = staged.get(name) if isinstance(staged, dict) else None
    if isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest):
        path = paths.safe_asset_path(root, os.path.join(asset, filename(digest)))
        try:
            if path and sha256_matches(path, digest, LIMIT):
                if expected[2] == 3:
                    from .material_evidence import _fingerprint
                    actual = _fingerprint(path, None, staged_rgb24=True)
                else:
                    actual = lookup(path, None)
                if actual == expected:
                    return path
        except OSError:
            pass
        return
    matches = {path for path in files.values() if lookup(path, None) == expected}
    if not matches and row.get("bc7_matches"):
        matches = {path for path in files.values() if matches_capture(row, name, expected, lookup(path, None))}
    if len(matches) == 1:
        return matches.pop()


def register(entry, row, facts, root, asset, files, textures, source, lookup, *, atlas):
    """Only full Asset draws can promote auxiliary content to live texture keys."""
    native = facts["textures"]
    configs = _configs(facts, atlas=atlas)
    if not configs:
        return
    required = {"tex_key": "_MainTex", "light_map_key": "_LightMapTex"}
    if atlas:
        required.update(light_map_key="_OtherDataTex", material_map_key="_OtherDataTex2")
    elif entry.get("normal_map_key"):
        required["normal_map_key"] = "_BumpMap"
    for field, prop in required.items():
        path = files.get(entry.get(field))
        if (not path or not native.get(prop)
                or not matches_capture(row, prop, fingerprint(native[prop]), lookup(path, None))):
            return
    keys, auxiliary = {}, {}
    config_slots = [slot for config in configs for slot in _config_slots(config)]
    for slot in config_slots:
        name = _config_native_slot(next(config for config in configs if slot in _config_slots(config)), slot)
        if not native.get(name):
            return
        image = _image(root, asset, row, name, fingerprint(native[name]), files, lookup)
        if not image:
            return
        role = "diffuse" if atlas else "light_map"
        key = asset_texture_key(root, image, role)
        uri = textures.get(key) or (source(image, role) if source else key)
        if not uri:
            return
        auxiliary[key] = uri
        keys[slot] = key
        keys[name] = key
    textures.update(auxiliary)
    proof = entry.setdefault("material_features", dict(id=row["material"], origin="asset", features=[],
                                                       bindings={}, textures={}, unavailable=[]))
    proof["features"].append("unity_reflection")
    config = configs[0] if len(configs) == 1 else dict(kind="composite", effects=configs,
                                                      slots=config_slots)
    proof["surface"] = dict(unity=config)
    proof["bindings"].update({field: entry[field] for field in required})
    if atlas and entry.get("normal_map_key"):
        proof["bindings"]["normal_map_key"] = entry["normal_map_key"]
    proof["textures"].update({prop: entry[field] for field, prop in required.items()})
    proof["textures"].update(keys)
    proof["unavailable"] = sorted(name for name, image in native.items() if image and name not in proof["textures"])
