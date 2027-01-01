"""Profile-selected face and eye layers for component Assets."""

import hashlib
import math
import os
import re

from app.assets.paths import safe_asset_path
from core.games.archive_extraction import unique_parameters
from core.games.registry import extraction_profile

LAYERS = {
    "face": ("shadow", "specular", "transition", "expression", "occlusion"),
    "iris": ("shadow", "glint"),
    "pupil": ("glow",),
    "ring": (),
    "lash": (),
    "cornea": ("matcap", "glow"),
}
COLOR = ("glow", "matcap")
CONTROLS = ("glintPower", "highlight", "lip", "lipShade", "reflection", "reflectionShade")


def extraction_settings(game):
    try:
        profile = extraction_profile(game)
    except LookupError:
        return {}
    return dict(profile.asset.portrait)


def map_filename(data):
    return "Portrait-" + hashlib.sha256(data).hexdigest()[:32] + ".dds"


def _sections(document, game, parents, parameter):
    from .material_evidence import material_id

    if not any(parents) or not document or document.get("game") != game:
        return {}
    rows, materials = document.get("components"), document.get("materials")
    if not isinstance(rows, list) or not isinstance(materials, dict):
        return {}
    result, verified = {}, {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("object"), str):
            continue
        key = row["object"], row.get("first_index"), row.get("index_count")
        if any(type(n) is not int for n in key[1:]):
            continue
        duplicate = key in result
        result[key] = None
        digest = row.get("material")
        native = materials.get(digest) if isinstance(digest, str) else None
        if duplicate or not isinstance(native, dict) or not native.get("parent"):
            continue
        if native["parent"] not in parents:
            continue
        if digest not in verified:
            try:
                verified[digest] = material_id(native) == digest
            except (ValueError, RecursionError):
                verified[digest] = False
        if verified[digest]:
            result[key] = row, native, parameter
    return result


def skin_sections(document, game, profile):
    """Index unique native bindings, including older extracted Assets."""
    return _sections(document, game, (profile.get("skin"), profile.get("skinEmissive")), profile.get("skinMask"))


def face_sections(document, game, profile):
    return _sections(document, game, (profile.get("face"),), None) if (
        profile.get("static_blush") or profile.get("faceMulColor")) else {}


def face_color(parameter, native, fallback=None):
    """Read an unambiguous linear RGB multiplier from the native material."""
    if not parameter or not isinstance(native, dict) or not isinstance(native.get("vectors"), dict):
        return None
    matches = [v for k, v in native["vectors"].items() if isinstance(k, str) and k.casefold() == parameter.casefold()]
    if len(matches) > 1:
        return None
    return _linear_rgb(matches[0] if matches else fallback)


def _linear_rgb(value):
    if isinstance(value, dict):
        value = [value.get(c) for c in "RGB"]
    if (not isinstance(value, list) or len(value) != 3
            or not all(type(v) in (int, float) and 0 <= v <= 16 for v in value)):
        return None
    return value


def face_color_uv(config, native, fallback=None):
    """Resolve the authored face-mask UV switch, preserving a saved inherited value."""
    if not config or not isinstance(native, dict) or not isinstance(native.get("switches"), dict):
        return None
    matches = [v for k, v in native["switches"].items()
               if isinstance(k, str) and k.casefold() == config["uv_switch"].casefold()]
    if len(matches) > 1:
        return None
    if matches:
        return (config["uv"] if matches[0] else 0) if type(matches[0]) is bool else None
    return fallback if type(fallback) is int and fallback in (0, config["uv"]) else None


def blush_values(config, native, defaults=None):
    """Resolve a complete set of authored parameters without guessing missing values."""
    if not config or not isinstance(native, dict):
        return None
    defaults = defaults if _valid_blush(defaults) else None
    values = {}
    for key, name in config["parameters"].items():
        group = native.get("vectors" if key == "color" else "floats")
        if not isinstance(group, dict):
            return None
        matches = [v for k, v in group.items() if isinstance(k, str) and k.casefold() == name.casefold()]
        if not matches and defaults:
            values[key] = defaults[key]
            continue
        if len(matches) != 1:
            return None
        value = matches[0]
        if key == "color":
            if not isinstance(value, dict) or not all(c in value for c in "RGB"):
                return None
            values[key] = [value[c] for c in "RGB"]
        else:
            values[key] = value
    return values if _valid_blush(values) else None


def _valid_blush(values):
    if not isinstance(values, dict) or set(values) != {"color", "offset_x", "offset_y", "width", "smooth"}:
        return False
    color = values["color"]
    if not isinstance(color, list) or len(color) != 3:
        return False
    numbers = [*color, *(values[k] for k in ("offset_x", "offset_y", "width", "smooth"))]
    return (all(type(v) in (int, float) and abs(v) <= 16 for v in numbers)
            and all(v >= 0 for v in color) and values["width"] >= 0 and values["smooth"] > 0)


def _section_matches(row, native, unreal, geometry, vertices, indices):
    return (native.get("package") == unreal["material"]
            and row.get("geometry_hash") == geometry
            and row.get("vertex_sha256") == hashlib.sha256(vertices).hexdigest()
            and row.get("index_sha256") == hashlib.sha256(indices).hexdigest())


def face_matches(section, unreal, geometry, vertices, indices):
    if not section or not unreal:
        return False
    row, native, _ = section
    textures = native.get("textures")
    if not isinstance(textures, dict) or not any(isinstance(ref, dict) for ref in textures.values()):
        return False
    refs = unique_parameters(textures.items())
    if len(refs) != len(textures):
        return False
    bindings = unique_parameters(unreal["textures"].items())
    for key, ref in refs.items():
        if ref is None and key not in bindings:
            continue
        if not isinstance(ref, dict) or not ref.get("package") or ref["package"] != bindings.get(key):
            return False
    return _section_matches(row, native, unreal, geometry, vertices, indices)


def skin_matches(section, unreal, geometry, vertices, indices):
    if not section or not unreal:
        return False
    row, native, mask = section
    textures = native.get("textures")
    image = textures.get(mask) if isinstance(textures, dict) else None
    return (isinstance(image, dict) and mask in unreal["textures"]
            and image.get("package") == unreal["textures"][mask]
            and _section_matches(row, native, unreal, geometry, vertices, indices))


def layer_for(profile, parent):
    if not isinstance(parent, str):
        return None
    matches = [layer for layer in LAYERS if parent and profile.get(layer) == parent]
    return matches[0] if len(matches) == 1 else None


def register(spec, part, entry, root, textures, texture_source, make_texture):
    data = part.portrait
    profile = dict(spec.portrait)
    layer = layer_for(profile, data.get("parent"))
    files = data.get("maps")
    paint = part.textures.get("diffuse")
    if not layer or not isinstance(files, dict) or not paint or not part.uvs:
        return
    if os.path.basename(paint.path) != data.get("paint"):
        return
    if layer in ("ring", "lash", "cornea") and part.blend_mode != "translucent":
        return
    config = profile.get("static_blush")
    blush = data.get("blush")
    has_blush = layer == "face" and config and _valid_blush(blush)
    maps, pending = {}, {}
    for slot in LAYERS[layer]:
        if slot == "expression" and has_blush:
            continue
        name = files.get(slot)
        if not profile.get(slot) or not isinstance(name, str) or not re.fullmatch(r"Portrait-[a-f0-9]{32}\.dds", name):
            continue
        path = safe_asset_path(root, os.path.join(os.path.dirname(part.metadata_path), name))
        role = "diffuse" if slot in COLOR else "light_map"
        item = make_texture(root, path, role, texture_source=texture_source) if path else None
        if item:
            pending[item.key] = item.uri
            maps["face_sdf" if slot == "shadow" else slot] = item.key
    required = {"face": "face_sdf", "pupil": "glow", "cornea": "matcap"}
    if layer == "iris" and not maps:
        return
    if layer in required and required[layer] not in maps:
        return
    textures.update(pending)
    settings = dict(layer=layer, channels=profile.get("channels", "rg"), forward=profile.get("forward", "z"))
    settings["mirror"] = profile.get("mirror", "right")
    if has_blush:
        settings["blush"] = dict(blush, model=config["model"], center=config["center"],
                                 offset_y_scale=config["offset_y_scale"], radius_scale=config["radius_scale"])
    mask = profile.get("faceMulMask")
    uv = data.get("face_color_uv")
    if (layer == "face" and mask and type(uv) is int and uv in (0, mask["uv"])
            and (not uv or uv in (part.extra_uvs or {}))
            and (color := _linear_rgb(data.get("face_color")))):
        settings["faceColor"] = color
        settings["faceColorUv"] = uv
        settings["faceColorChannel"] = mask["channel"]
        settings["faceColorFade"] = mask["depth_fade"]
    for key in CONTROLS:
        value = data.get(key)
        if key in profile and type(value) in (int, float) and 0 <= value <= 16 and math.isfinite(value):
            settings[key] = value
    gain = data.get("glowGain")
    if layer == "cornea" and type(gain) in (int, float) and 0 <= gain <= 16:
        settings["glowGain"] = gain
    bindings = {key: entry[key] for key in ("tex_key", "light_map_key", "normal_map_key")}
    entry.update(material_kind="face" if layer == "face" else "eye", material_kind_reliable=True,
                 material_kind_reason="Profile material parent and component texture bindings.",
                 material_features=dict(features=["face_sdf"] if "face_sdf" in maps else [],
                                        textures=maps, portrait=settings, bindings=bindings))
