"""Resolve optional profile-declared surface maps from native section evidence."""

import hashlib
import math
import os
import re

from core.textures.dds import inspect_dds_header
from core.games.surface_effects import surface_parameters

from . import paths, textures as asset_textures, verified_files
from .material_evidence import material_id
from .texture_rows import canonical_rows

_STAGED_MAP = re.compile(r"Surface-([0-9a-f]{64})\.dds")
_MAX_STAGED_MAP_BYTES = 96 * 1024 * 1024


def map_filename(data):
    """Content-address a game surface map staged outside captured slot names."""
    return "Surface-" + hashlib.sha256(data).hexdigest() + ".dds"


def auxiliary_role(path, slot):
    """Preserve a DDS's explicit color space in the texture transport key."""
    try:
        with open(path, "rb") as stream:
            header = stream.read(148)
        info = inspect_dds_header(header)
    except OSError:
        info = None
    if info and info.format.endswith("_srgb"):
        return "diffuse"
    if info and header[84:88] == b"DX10":
        return "light_map"
    # Legacy DDS has no color-space tag. Retain the existing matcap convention.
    return "diffuse" if slot == "matcap" else "light_map"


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


def resolve(section, geometry, vertices, indices, rows, spec):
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

    def file(label):
        if not label:
            return None
        if not isinstance(params.get(label), dict) or not params[label].get("package"):
            return None
        matches = {r[3] for r in rows if len(r) > 4 and r[4] in (label, labels.get(label, label))
                   and isinstance(r[3], str)}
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
    if matcap and switches.get(matcap["switch"]) is True and (path := file(matcap["texture"])):
        maps["matcap"] = path
    if eye and eye_config and switches.get(portrait.get("glintSwitch")) is True and (path := file(portrait.get("glint"))):
        maps["glint"] = path
    if ((eye and switches.get(portrait.get("eyeSwitch")) is True
         or face and switches.get(portrait.get("faceSwitch")) is True)
            and (path := file(portrait.get("shadow")))):
        maps["face_sdf"] = path
    if eye and eye_config and "glint" in maps and (path := file(eye_config["mask"])):
        maps["eye_mask"] = path
    if not maps:
        return None
    def bounded(value, default, minimum, maximum):
        return float(value) if type(value) in (int, float) and math.isfinite(value) and minimum <= value <= maximum else default

    result = dict(maps=maps, eye=eye, portrait=portrait)
    if matcap:
        result["matcapStrength"] = bounded(scalars.get("matcap_strength"), matcap["strength_default"],
                                           0, matcap["strength_max"])
        metal = bounded(scalars.get("matcap_metal_strength"), None, 0, 16)
        if metal is not None:
            result["matcapMetalStrength"] = metal
    if eye_config:
        result.update(glintPower=bounded(scalars.get("eye_height_max"), eye_config["power_default"], 0,
                                         eye_config["power_max"]),
                      eyeWidth=[bounded(scalars.get("eye_width_" + axis), eye_config["width_default"],
                                        eye_config["width_min"], eye_config["width_max"]) for axis in ("x", "y")],
                      glintChannel=eye_config["glint_channel"], eyeMaskChannel=eye_config["mask_channel"],
                      eyeMaskCutoutChannel=eye_config["cutout_channel"])
        scale = bounded(scalars.get("eye_scale"), None, 0, 16)
        if scale is not None:
            result["eyeScale"] = scale
        position = [bounded(scalars.get("eye_position_" + axis), None, -16, 16) for axis in ("x", "y")]
        if all(value is not None for value in position):
            result["eyePosition"] = position
        color = vectors.get("eye_color")
        if isinstance(color, dict):
            rgb = [bounded(color.get(channel), None, 0, 16) for channel in "RGB"]
            if all(value is not None for value in rgb):
                result["eyeColor"] = rgb
    return result


def register(part, entry, root, textures, texture_source, make_texture):
    """Publish auxiliary textures independently of selectable paint and packed roles."""
    data = part.surface_effects
    if not data or not part.uvs or not entry.get("tex_key"):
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
        role = auxiliary_role(path, slot) if path else "light_map"
        item = make_texture(root, path, role, texture_source=texture_source) if path else None
        if item:
            pending[item.key] = item.uri
            maps[slot] = item.key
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
            proof["portrait"].update({key: data[key] for key in ("eyeScale", "eyePosition", "eyeColor") if key in data})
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
    textures.update(pending)
    entry["material_features"] = proof
