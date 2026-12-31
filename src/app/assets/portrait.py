"""Profile-selected face and eye layers for component Assets."""

import hashlib
import math
import os
import re

from app.assets.paths import safe_asset_path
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


def skin_sections(document, game, profile):
    """Index unique native bindings, including Assets extracted before portrait support."""
    from .material_evidence import material_id

    if not profile.get("skin") or not document or document.get("game") != game:
        return {}
    rows, materials = document.get("components"), document.get("materials")
    if not isinstance(rows, list) or not isinstance(materials, dict):
        return {}
    result = {}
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
        if native["parent"] not in (profile["skin"], profile.get("skinEmissive")):
            continue
        try:
            if material_id(native) == digest:
                result[key] = row, native, profile.get("skinMask")
        except (ValueError, RecursionError):
            continue
    return result


def skin_matches(section, unreal, geometry, vertices, indices):
    if not section or not unreal:
        return False
    row, native, mask = section
    textures = native.get("textures")
    image = textures.get(mask) if isinstance(textures, dict) else None
    return (isinstance(image, dict) and mask in unreal["textures"]
            and image.get("package") == unreal["textures"][mask]
            and native.get("package") == unreal["material"]
            and row.get("geometry_hash") == geometry
            and row.get("vertex_sha256") == hashlib.sha256(vertices).hexdigest()
            and row.get("index_sha256") == hashlib.sha256(indices).hexdigest())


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
    maps, pending = {}, {}
    for slot in LAYERS[layer]:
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
