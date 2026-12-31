"""Strict extraction adapter schemas. Only names and search locations are profile data."""

import re
from types import MappingProxyType
from typing import NamedTuple

from .formats import _fail, _object


class _Schema(NamedTuple):
    paths: tuple[str, ...]
    materials: tuple[str, ...]


# Adapter ids are also persisted in extraction reports.
_SCHEMAS = {
    "gi": _Schema(
        ("block_dirs", "unsupported_data"),
        ("blend_source", "blend_destination", "opacity_scalar")),
    "zzz": _Schema(
        ("block_dirs",),
        ("blend_source", "blend_destination", "depth_write")),
    "wuwa": _Schema(
        ("paks_candidates", "character_root", "role_root", "companion_root", "body_folders"),
        ("opacity_scalar", "diffuse_parameter", "normal_parameter", "translucent_switch", "translucent_mask_parameter",
         "masked_diffuse_parameter", "masked_diffuse_parent",
         "effect_mask_parent", "effect_mask_enabled", "effect_mask_material", "effect_mask_second",
         "ramp_texture", "ramp_enabled", "ramp_index", "ramp_intensity", "ramp_mask", "ramp_id_mask", "ramp_curve")),
    "nte": _Schema(
        ("content_candidates", "archive_dirs", "player_roots", "physics_root", "weapon_root", "blueprint_root"),
        ("opacity_scalar", "diffuse_parameter", "normal_parameter")),
}
ASSET_EXTRACTION_BACKENDS = frozenset(_SCHEMAS)
_UNITY_BLOCKS = {
    "gi": ("GenshinImpact_Data/StreamingAssets/AssetBundles/blocks", "GenshinImpact_Data/Persistent/AssetBundles/blocks"),
    "zzz": ("ZenlessZoneZero_Data/StreamingAssets/Blocks", "ZenlessZoneZero_Data/Persistent/Blocks"),
}


_PATH_LISTS = {"block_dirs", "paks_candidates", "content_candidates", "archive_dirs", "player_roots", "body_folders"}


def parse_extraction_paths(asset, source):
    backend = asset.get("extraction")
    path = "asset.extraction_paths"
    if backend is None:
        if "extraction_paths" in asset:
            _fail(source, path, "requires asset.extraction")
        return None
    fields = _SCHEMAS[backend].paths
    paths = _object(asset.get("extraction_paths"), source, path, fields)
    result = {}
    for key in fields:
        field = f"{path}.{key}"
        value = paths.get(key)
        entries = value if key in _PATH_LISTS else [value]
        if not isinstance(entries, list) or not entries:
            _fail(source, field, "expected a nonempty list of paths")
        for entry in entries:
            if (not isinstance(entry, str) or not re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", entry)
                    or any(re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9]", part, re.I) for part in entry.split("/"))):
                _fail(source, field, "expected a relative slash-separated path")
            if key == "body_folders" and "/" in entry:
                _fail(source, field, "expected a single folder name")
            if (key.endswith("_root") or key == "player_roots") and (entry.casefold() + "/").startswith("client/content/"):
                _fail(source, field, "package roots must be relative to the virtual content prefix")
        if len(set(map(str.casefold, entries))) != len(entries):
            _fail(source, field, "duplicate path")
        if key == "block_dirs" and len(entries) != 2:
            _fail(source, field, "expected base and persistent block directories")
        if key == "block_dirs" and tuple(entries) != _UNITY_BLOCKS[backend]:
            _fail(source, field, "must match the native block mounts")
        # The native provider receives the content directory and opens these exact children.
        if key == "archive_dirs" and entries != ["Paks", "PatchPaks"]:
            _fail(source, field, "must match the native base and patch mounts")
        result[key] = tuple(entries) if key in _PATH_LISTS else value
    return MappingProxyType(result)


def parse_extraction_materials(asset, source):
    """Bind each shader property used by the adapter to one distinct parameter name."""
    backend = asset.get("extraction")
    path = "asset.extraction_materials"
    if backend is None:
        if "extraction_materials" in asset:
            _fail(source, path, "requires asset.extraction")
        return None
    fields = _SCHEMAS[backend].materials
    names = _object(asset.get("extraction_materials"), source, path, fields)
    for key in fields:
        name = names.get(key)
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            _fail(source, f"{path}.{key}", "expected a shader parameter name")
    if len(set(map(str.casefold, names.values()))) != len(fields):
        _fail(source, path, "expected distinct shader parameter names")
    return MappingProxyType(dict(names))
