"""Resolve optional profile-declared surface maps from native section evidence."""

import hashlib
import math
import os
import re

from core.textures.dds import inspect_dds_header
from core.games.surface_effects import surface_parameters

from . import paths, texture_match, textures as asset_textures, verified_files
from .material_evidence import material_id
from .texture_rows import canonical_rows

_STAGED_MAP = re.compile(r"Surface-([0-9a-f]{64})\.dds")
_MAX_STAGED_MAP_BYTES = 96 * 1024 * 1024


def map_filename(data):
    """Content-address a game surface map staged outside captured slot names."""
    return "Surface-" + hashlib.sha256(data).hexdigest() + ".dds"


def auxiliary_role(path, legacy_srgb=False):
    """Preserve a DDS's explicit color space in the texture transport key."""
    if isinstance(path, bytes):
        header = path[:148]
    else:
        try:
            with open(path, "rb") as stream:
                header = stream.read(148)
        except OSError:
            header = b""
    info = inspect_dds_header(header)
    if info and info.format.endswith("_srgb"):
        return "diffuse"
    if info and header[84:88] == b"DX10":
        return "light_map"
    # Legacy DDS has no color-space tag. Use the profile fallback.
    return "diffuse" if legacy_srgb else "light_map"


def sections(document, game):
    """Index unique, digest-verified native material records by exact section."""
    if not isinstance(document, dict) or document.get("game") != game:
        return {}
    materials, components = document.get("materials"), document.get("components")
    if not isinstance(materials, dict) or not isinstance(components, list) or len(components) > 65536:
        return {}
    result, verified = {}, {}
    for row in components:
        if not isinstance(row, dict) or not isinstance(row.get("object"), str):
            continue
        if any(type(row.get(k)) is not int for k in ("first_index", "index_count")):
            continue
        key = row["object"], row["first_index"], row["index_count"]
        if key in result:
            result[key] = None
            continue
        digest = row.get("material")
        if not isinstance(digest, str):
            result[key] = None
            continue
        if digest not in verified:
            native = materials.get(digest)
            try:
                verified[digest] = native if isinstance(native, dict) and material_id(native) == digest else None
            except (ValueError, TypeError, RecursionError):
                verified[digest] = None
        result[key] = (row, verified[digest]) if verified[digest] else None
    return result


def _painted_hair(spec, native, unreal, rows):
    profile = spec.archive_effects
    parent = profile["parents"]["painted_hair"]
    if not unreal or unreal.get("material") != native.get("package") or unreal.get("parents") != [
            parent, spec.solid_mask_master]:
        return None
    for key in ("painted_hair", "hair_mask"):
        switch = profile["switches"].get(key)
        if not switch or native["switches"].get(switch) is not True:
            return None
    labels = [k for k, v in spec.texture_slot_labels.items() if v == "ShadowMask"]
    if len(labels) != 1:
        return None
    for name in (labels[0], spec.extraction_materials["diffuse_parameter"]):
        ref = native["textures"].get(name)
        if not isinstance(ref, dict) or not ref.get("package") or ref["package"] != unreal["textures"].get(name):
            return None
    paint = unreal.get("resources", {}).get("diffuse", {})
    labelled = [r for r in canonical_rows(rows) if len(r) > 4]
    masks = [r for r in labelled if r[4] == "ShadowMask"]
    if len(masks) != 1 or [r[3] for r in labelled if r[4] == "Diffuse"] != [paint.get("file")]:
        return None
    digest, path = masks[0][2:4]
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{8}", digest) or not isinstance(path, str):
        return None
    band = dict(uv=0, slots=["band_mask"], palette=profile["hair_palette"])
    return dict(maps=dict(band_mask=path), previews=dict(masked_band=band), paint=paint.get("sha256"),
                mask_digest=digest)


def _matches_mask(path, digest):
    try:
        with open(path, "rb") as stream:
            info = inspect_dds_header(stream.read(148))
            if not info or info.format != "bc7_unorm":
                return False
            size = ((info.width + 3) // 4) * ((info.height + 3) // 4) * 16
            if size > _MAX_STAGED_MAP_BYTES:
                return False
            data = stream.read(size)
            return len(data) == size and hashlib.sha256(data).hexdigest().startswith(digest)
    except OSError:
        return False


def resolve(section, geometry, vertices, indices, rows, spec, unreal=None):
    """Return unique labelled map paths only for the original, proven geometry."""
    if not section:
        return None
    row, native = section
    if (row.get("geometry_hash") != geometry
            or row.get("vertex_sha256") != hashlib.sha256(vertices).hexdigest()
            or row.get("index_sha256") != hashlib.sha256(indices).hexdigest()):
        return None
    if not all(isinstance(native.get(k), dict) for k in ("textures", "switches", "floats")):
        return None
    if getattr(spec, "archive_effects", None):
        from . import archive_effects

        if "hair_palette" in spec.archive_effects and native.get("parent") == spec.archive_effects["parents"]["painted_hair"]:
            return _painted_hair(spec, native, unreal, rows)
        return archive_effects.resolve(spec.archive_effects, native, unreal)
    rows = canonical_rows(rows)

    effects = spec.surface_effects
    if not effects:
        return None
    portrait = dict(spec.portrait)
    labels = spec.texture_slot_labels or {}
    authored = native.get("surface_parameters")
    authored = authored if isinstance(authored, dict) else {}
    names = surface_parameters(spec) or {}
    # Resolved values include inherited bindings and explicit null/false overrides.
    # Older exports contain only local bindings.

    def parameters(field):
        local = native.get(field)
        local = local if isinstance(local, dict) else {}
        saved = authored.get(field)
        saved = saved if isinstance(saved, dict) else {}
        return {**{key: local[name] for key, name in names.get(field, {}).items() if name in local}, **saved}

    params, switches = parameters("textures"), parameters("switches")
    scalars, vectors = parameters("floats"), parameters("vectors")

    conflicts = {}

    def file(slot, label):
        if not label:
            return None
        if not isinstance(params.get(label), dict) or not params[label].get("package"):
            return None
        matches = {r[3] for r in rows if len(r) > 4 and r[4] in (label, labels.get(label, label))
                   and isinstance(r[3], str)}
        if len(matches) == 2:
            staged = [name for name in matches if _STAGED_MAP.fullmatch(name)]
            if len(staged) == 1:
                other = next(iter(matches - set(staged)))
                if other and any(r[0].startswith("TextureSlot") and r[3] == other for r in rows):
                    conflicts[slot] = other
                    return staged[0]
        return next(iter(matches)) if len(matches) == 1 else None

    # Each auxiliary effect also requires the section's authored paint.
    paint = [r for r in rows if len(r) > 4 and r[4] == "Diffuse" and isinstance(r[3], str)]
    if len({r[3] for r in paint}) != 1:
        return None
    parent = native.get("parent", "")
    eye = bool(portrait.get("iris")) and parent == portrait["iris"]
    face = parent in (portrait.get("face"), *effects["face_parents"]) and bool(parent)
    matcap, eye_config = effects.get("matcap"), effects.get("eye")
    maps = {}
    if matcap and switches.get(matcap["switch"]) is True and (path := file("matcap", matcap["texture"])):
        maps["matcap"] = path
    if eye and eye_config and switches.get(portrait.get("glintSwitch")) is True and (path := file("glint", portrait.get("glint"))):
        maps["glint"] = path
    if ((eye and switches.get(portrait.get("eyeSwitch")) is True
         or face and switches.get(portrait.get("faceSwitch")) is True)
            and (path := file("face_sdf", portrait.get("shadow")))):
        maps["face_sdf"] = path
    if eye and eye_config and "glint" in maps and (path := file("eye_mask", eye_config["mask"])):
        maps["eye_mask"] = path

    def bounded(value, default, minimum, maximum):
        return float(value) if type(value) in (int, float) and math.isfinite(value) and minimum <= value <= maximum else default

    previews = {}
    if band := effects.get("masked_band"):
        binding = effects["auxiliary_textures"]["band_mask"]
        if switches.get(binding["switch"]) is True and (path := file("band_mask", binding["parameter"])):
            maps["band_mask"] = path
            previews["masked_band"] = dict(band, uv=0, slots=["band_mask"])
    for kind, config in effects.get("previews", {}).items():
        controls = {key: bounded(scalars.get(key), None, *bounds) for key, bounds in config["controls"].items()}
        if None in controls.values():
            continue
        if kind == "hair":
            slots = ["hair_ramp", "hair_uv"]
            if controls["hair_noise"]:
                slots.append("hair_noise")
        else:
            if (not controls["relief_height"] or not controls["relief_max"]
                    or controls["relief_min"] > controls["relief_max"]):
                continue
            slots = ["height_map", "flow_map"]
            if config["mask"]:
                slots.append("coverage")
        required = {}
        for slot in slots:
            binding = effects["auxiliary_textures"].get(slot)
            if binding and switches.get(binding.get("switch")) is True and (path := file(slot, binding["parameter"])):
                required[slot] = path
        if len(required) == len(slots):
            maps.update(required)
            previews[kind] = dict(config, slots=slots, controls=controls)
    if not maps:
        return None
    limits = effects.get("limits", {})
    legacy = tuple(key for key, item in effects.get("auxiliary_textures", {}).items() if item.get("legacy_srgb"))
    result = dict(maps=maps, previews=previews, eye=eye, portrait=portrait, conflicts=conflicts, legacy_srgb=legacy)
    if matcap:
        result["matcapStrength"] = bounded(scalars.get("matcap_strength"), matcap["strength_default"],
                                           0, matcap["strength_max"])
        metal = bounded(scalars.get("matcap_metal_strength"), None, 0, limits.get("matcap_metal_strength", 0))
        if metal is not None and "matcap_metal_strength" in limits:
            result["matcapMetalStrength"] = metal
    if eye_config:
        result.update(glintPower=bounded(scalars.get("eye_height_max"), eye_config["power_default"], 0,
                                         eye_config["power_max"]),
                      eyeWidth=[bounded(scalars.get("eye_width_" + axis), eye_config["width_default"],
                                        eye_config["width_min"], eye_config["width_max"]) for axis in ("x", "y")],
                      glintChannel=eye_config["glint_channel"], eyeMaskChannel=eye_config["mask_channel"],
                      eyeMaskCutoutChannel=eye_config["cutout_channel"])
        scale = bounded(scalars.get("eye_scale"), None, 0, limits.get("eye_scale", 0))
        if scale is not None and "eye_scale" in limits:
            result["eyeScale"] = scale
        extent = limits.get("eye_position", 0)
        position = [bounded(scalars.get("eye_position_" + axis), None, -extent, extent) for axis in ("x", "y")]
        if "eye_position" in limits and all(value is not None for value in position):
            result["eyePosition"] = position
        rotation = bounded(scalars.get("eye_rotation"), None, -math.tau, math.tau)
        if rotation is not None:
            result["eyeRotation"] = rotation
        color = vectors.get("eye_color")
        if "eye_color" in limits and isinstance(color, dict):
            rgb = [bounded(color.get(channel), None, 0, limits.get("eye_color", 0)) for channel in "RGB"]
            if all(value is not None for value in rgb):
                result["eyeColor"] = rgb
    return result


def register(part, entry, root, textures, texture_source, make_texture):
    """Publish auxiliary textures independently of selectable paint and packed roles."""
    data = part.surface_effects
    if not data or not part.uvs or not entry.get("tex_key"):
        return
    if "paint" in data:
        paint = part.textures.get("diffuse")
        digest = data["paint"]
        if not paint or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            return
        try:
            if not verified_files.sha256_matches(paint.path, digest, _MAX_STAGED_MAP_BYTES):
                return
        except OSError:
            return
    maps, pending = {}, {}
    directory = os.path.dirname(os.path.join(root, part.metadata_path))
    asset_dir = paths.safe_asset_dir(root, part.asset_path)
    for slot, name in data["maps"].items():
        relative = os.path.normpath(os.path.join(os.path.dirname(part.metadata_path), name))
        path = paths.safe_asset_path(root, relative)
        staged = _STAGED_MAP.fullmatch(name)
        if staged and path:
            try:
                if not verified_files.sha256_matches(path, staged[1], _MAX_STAGED_MAP_BYTES):
                    continue
            except OSError:
                continue
        path = asset_textures.metadata_texture_file(path, authored=bool(staged), ordinal=part.component_ordinal,
                                                   directory=directory, asset_dir=asset_dir)
        if path and data.get("mask_digest") and not _matches_mask(path, data["mask_digest"]):
            continue
        legacy = slot in data.get("legacy_srgb", ())
        role = auxiliary_role(path, legacy) if path else "light_map"
        if path and (other := data.get("conflicts", {}).get(slot)):
            relative = os.path.normpath(os.path.join(os.path.dirname(part.metadata_path), other))
            captured = asset_textures.metadata_texture_file(
                paths.safe_asset_path(root, relative), authored=False, ordinal=part.component_ordinal,
                directory=directory, asset_dir=asset_dir)
            if not captured or auxiliary_role(captured, legacy) != role or not texture_match.equivalent(path, captured):
                continue
        item = make_texture(root, path, role, texture_source=texture_source) if path else None
        if item:
            pending[item.key] = item.uri
            maps[slot] = item.key
    previews = {}
    for kind, config in data.get("previews", {}).items():
        if all(slot in maps for slot in config["slots"]):
            previews[kind] = config
        else:
            for slot in config["slots"]:
                maps.pop(slot, None)
    if not maps:
        return
    proof = entry.get("material_features") or {}
    proof.update(textures={**proof.get("textures", {}), **maps}, bindings={field: entry.get(field) for field in
                                        ("tex_key", "normal_map_key", "light_map_key")})
    if "face_sdf" in maps or "glint" in maps:
        layer = "eye" if data["eye"] else "face"
        settings = data["portrait"]
        proof.setdefault("portrait", dict(layer="iris" if data["eye"] else "face", channels=settings.get("channels", "rg"),
                                         forward=settings.get("forward", "z"), mirror=settings.get("mirror", "right")))
        if data["eye"] and "glint" in maps:
            proof["portrait"].update({key: data[key] for key in
                                      ("glintPower", "glintChannel", "eyeWidth", "eyeMaskChannel", "eyeMaskCutoutChannel")})
            proof["portrait"].update({key: data[key] for key in ("eyeScale", "eyePosition", "eyeRotation", "eyeColor") if key in data})
            proof["portrait"]["eyeMask"] = "eye_mask" in maps
        features = proof.setdefault("features", [])
        if "face_sdf" in maps and "face_sdf" not in features:
            features.append("face_sdf")
        entry.update(material_kind=layer, material_kind_reliable=True,
                     material_kind_reason="Verified section material and texture bindings.")
    if "matcap" in maps:
        proof["surface"] = dict(matcap=True, matcapStrength=data["matcapStrength"])
        if "matcapMetalStrength" in data:
            proof["surface"]["matcapMetalStrength"] = data["matcapMetalStrength"]
    proof.setdefault("features", [])
    if previews:
        proof.setdefault("surface", {}).update(previews)
    textures.update({key: pending[key] for key in maps.values()})
    entry["material_features"] = proof
