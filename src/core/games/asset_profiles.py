"""Asset Folder specifications, dialog fields and capabilities for game profiles."""

import dataclasses
import math
import re
from types import MappingProxyType
from typing import Mapping

from .archive_extraction import VIRTUAL_CONTENT, SurfaceMap, parse_surface, ArchiveSpec, parse_archive, parse_engine, _archive_folder
from .extraction import ASSET_EXTRACTION_BACKENDS, parse_extraction_materials, parse_extraction_paths
from .surface_effects import parse_surface_effects
from .formats import RESERVED_IDS, _ID_RE, _check_notes, _fail, _object, _required


# Asset layouts are code (indexing, loading, enrichment); a profile names one of
# these families and may reuse an existing family for its own Asset type.
ASSET_LAYOUTS = frozenset({"hash_components", "component_metadata"})
# Frame-dump capture classifier families (app/assets/extractor/profiles modules);
# ids also appear in persisted `inferred_<family>_pass_format_bindings` role confidences.
ASSET_CAPTURE_FAMILIES = frozenset({"gimi", "zzz", "wwmi"})
ASSET_INDEX_DIALECTS = frozenset({"gimi", "zzmi"})
_ASSET_TYPE_RE = re.compile(r"[A-Z][A-Z0-9_]*")
# Capabilities that only the hash-component family implements.
_HASH_ONLY_CAPABILITIES = (
    "face_alignment", "weightless_attachment", "merged_skeleton_layout")
ASSET_CAPABILITIES = _HASH_ONLY_CAPABILITIES + ("rig_rest_positions", "native_material_evidence")
# Dialog fields a profile opts into; the frontend shows only the fields a profile lists,
# so a field added later never changes an existing profile.
ASSET_ADD_FIELDS = frozenset({"dump_folder", "character"})
ASSET_FOLDER_FIELDS = frozenset({"game_folder", "aes_key", "mappings", "key_manifest"})
GAME_SETTINGS_FIELDS = frozenset({"default_animation", "aes_key", "mappings", "key_manifest"})
# Folder/settings fields a profile may offer without requiring a value.
OPTIONAL_FIELDS = frozenset({"mappings"})
_ASSET_KEYS = frozenset({
    "type", "layout", "index_dialect", "texture_api", "clip_label_pattern",
    "extraction", "extraction_paths", "extraction_materials", "texture_slot_labels", "surface_effects",
    "archive_effects", "unreal_archive", "surface_map", "portrait", "solid_mask_master",
    "capture", "add_fields", "folder_fields", "settings_fields", "optional_fields", "package_mods", "notes",
    *ASSET_CAPABILITIES})
_PACKAGE_MOD_KEYS = frozenset({"content_root", "engine", "notes", "preview_limits"})
_CONTENT_ROOT_RE = re.compile(r"[A-Za-z0-9_]+/Content/")


@dataclasses.dataclass(frozen=True)
class PreviewLimits:
    vertices: int = 500_000
    indices: int = 3_000_000
    uv_values: int = 1_000_000
    buffer_mib: int = 64

    @property
    def buffer_bytes(self):
        return self.buffer_mib * 1024 * 1024


def _preview_limits(value, source):
    path = "asset.package_mods.preview_limits"
    ceilings = dict(vertices=2_000_000, indices=12_000_000, uv_values=8_000_000, buffer_mib=256)
    fields = _object(value, source, path, ceilings)
    for key, number in fields.items():
        if type(number) is not int or not 1 <= number <= ceilings[key]:
            _fail(source, f"{path}.{key}", f"expected an integer from 1 to {ceilings[key]}")
    return PreviewLimits(**fields)


@dataclasses.dataclass(frozen=True)
class PackageModSpec:
    """How a game's archive-container mods name their packages."""

    content_root: str  # container path prefix of the game's own packages, e.g. "XX/Content/"
    engine: str
    read_container_soft_references: bool = True
    preview_limits: PreviewLimits = PreviewLimits()
    relative_roots: tuple = ()


@dataclasses.dataclass(frozen=True)
class AssetSpec:
    """Validated Asset Folder layout that a game profile declares."""

    type: str  # persisted Asset Folder type id
    layout: str  # one of ASSET_LAYOUTS
    index_dialect: str | None  # "gimi" | "zzmi" for hash_components, else None
    texture_api: str | None
    native_material_evidence: bool = False
    face_alignment: bool = False
    weightless_attachment: bool = False
    merged_skeleton_layout: bool = False
    rig_rest_positions: bool = False
    clip_label_pattern: re.Pattern | None = None  # full match of a stored clip name; group 1 is its listed label
    extraction: str | None = None
    extraction_paths: Mapping[str, str | tuple[str, ...]] | None = None
    extraction_materials: Mapping[str, str] | None = None
    texture_slot_labels: Mapping[str, str] | None = None
    surface_effects: Mapping | None = None
    portrait: tuple = ()
    archive_effects: Mapping | None = None
    surface_map: SurfaceMap | None = None
    solid_mask_master: str | None = None
    unreal_archive: ArchiveSpec | None = None
    capture: str | None = None
    add_fields: tuple = ()  # Add/Update Asset dialog fields (ASSET_ADD_FIELDS)
    folder_fields: tuple = ()  # Add Asset Folder dialog fields (ASSET_FOLDER_FIELDS)
    settings_fields: tuple = ()  # Game settings dialog fields (GAME_SETTINGS_FIELDS)
    optional_fields: tuple = ()  # listed fields that may stay empty (OPTIONAL_FIELDS)
    package_mods: PackageModSpec | None = None  # archive-container mods (optional)

    @property
    def shadow_parameter(self):
        names = [name for name, label in (self.texture_slot_labels or {}).items() if label == "ShadowMask"]
        return names[0] if len(names) == 1 else None

    def requires(self, field):
        """Whether the game source must have *field*: listed in the folder form and not optional."""
        return field in self.folder_fields and field not in self.optional_fields


def _parse_package_mods(value, source, layout, extraction, archive):
    """Validate the optional ``asset.package_mods`` object; None when absent."""
    if value is None:
        return None
    path = "asset.package_mods"
    if extraction is None or layout != "component_metadata":
        _fail(source, path, "requires asset.extraction and the component_metadata layout")
    mods = _object(value, source, path, _PACKAGE_MOD_KEYS)
    _check_notes(mods.get("notes"), source, f"{path}.notes")
    if archive:
        if "content_root" in mods or "engine" in mods:
            _fail(source, path, "configure the content root and engine in asset.unreal_archive")
        root = archive.content_root + "/"
    else:
        root = _required(mods, source, "content_root")
    if not isinstance(root, str) or not _CONTENT_ROOT_RE.fullmatch(root):
        _fail(source, f"{path}.content_root", "must match ^[A-Za-z0-9_]+/Content/$")
    limits = _preview_limits(mods.get("preview_limits", {}), source)
    if archive:
        roots = tuple(path.removeprefix(VIRTUAL_CONTENT + "/") for path in archive.character_roots)
        return PackageModSpec(root, archive.engine, archive.read_container_soft_references, limits, roots)
    return PackageModSpec(root, parse_engine(mods.get("engine"), source, path), preview_limits=limits)


def parse_asset(value, source):
    """Validate the optional ``asset`` object and return an ``AssetSpec`` or None."""
    if value is None:
        return None
    asset = _object(value, source, "asset", _ASSET_KEYS)
    _check_notes(asset.get("notes"), source, "asset.notes")

    asset_type = _required(asset, source, "type")
    if not isinstance(asset_type, str) or not _ASSET_TYPE_RE.fullmatch(asset_type):
        _fail(source, "asset.type", "must match ^[A-Z][A-Z0-9_]*$")

    layout = _required(asset, source, "layout")
    if not isinstance(layout, str) or layout not in ASSET_LAYOUTS:
        _fail(source, "asset.layout", f"must be one of {sorted(ASSET_LAYOUTS)}")

    index_dialect = asset.get("index_dialect")
    if layout == "hash_components":
        if not isinstance(index_dialect, str) or index_dialect not in ASSET_INDEX_DIALECTS:
            _fail(source, "asset.index_dialect",
                  f"required for hash_components; must be one of {sorted(ASSET_INDEX_DIALECTS)}")
    elif "index_dialect" in asset:
        _fail(source, "asset.index_dialect", "only allowed with hash_components")

    texture_api = asset.get("texture_api")
    if texture_api is not None and (
            not isinstance(texture_api, str) or not _ID_RE.fullmatch(texture_api)):
        _fail(source, "asset.texture_api", "must be a texture API name")

    values = {}
    for name in ASSET_CAPABILITIES:
        if name not in asset:
            continue
        if not isinstance(asset[name], bool):
            _fail(source, f"asset.{name}", "must be a boolean")
        if name in _HASH_ONLY_CAPABILITIES and layout != "hash_components":
            _fail(source, f"asset.{name}", "only allowed with hash_components")
        values[name] = asset[name]

    label_pattern = asset.get("clip_label_pattern")
    if label_pattern is not None:
        try:
            label_pattern = re.compile(label_pattern) if isinstance(label_pattern, str) else None
        except re.error:
            label_pattern = None
        if label_pattern is None or label_pattern.groups != 1:
            _fail(source, "asset.clip_label_pattern", "must be null or a regular expression with exactly one group")

    archive = None
    if "unreal_archive" in asset:
        archive = parse_archive(asset["unreal_archive"], source)
        extraction = asset.get("extraction")
        if (not isinstance(extraction, str) or not _ID_RE.fullmatch(extraction)
                or extraction in ASSET_EXTRACTION_BACKENDS or extraction in RESERVED_IDS):
            _fail(source, "asset.extraction", "an unreal_archive profile names its own extraction id, "
                  f"which must not be one of {sorted(ASSET_EXTRACTION_BACKENDS)}")
        if layout != "component_metadata":
            _fail(source, "asset.unreal_archive", "requires the component_metadata layout")
        for name in ("extraction_paths", "extraction_materials"):
            if name in asset:
                _fail(source, f"asset.{name}", "configure the archive in asset.unreal_archive")
    for name, allowed in (("extraction", ASSET_EXTRACTION_BACKENDS), ("capture", ASSET_CAPTURE_FAMILIES)):
        if name == "extraction" and archive is not None:
            continue
        if name in asset and (not isinstance(asset[name], str) or asset[name] not in allowed):
            _fail(source, f"asset.{name}", f"must be one of {sorted(allowed)}")

    fields = {}
    for name, allowed in (("add_fields", ASSET_ADD_FIELDS), ("folder_fields", ASSET_FOLDER_FIELDS),
                          ("settings_fields", GAME_SETTINGS_FIELDS), ("optional_fields", OPTIONAL_FIELDS)):
        listed = asset.get(name, [])
        if (not isinstance(listed, list) or not all(isinstance(item, str) and item in allowed for item in listed)
                or len(set(listed)) != len(listed)):
            _fail(source, f"asset.{name}", f"must be a list of distinct values from {sorted(allowed)}")
        fields[name] = tuple(listed)
        if "key_manifest" in listed and (archive is None or "aes_key" in listed):
            _fail(source, f"asset.{name}", "key_manifest requires an unreal_archive profile and replaces aes_key")
    if not set(fields["optional_fields"]).issubset(fields["folder_fields"]):
        _fail(source, "asset.optional_fields", "must be listed in folder_fields")

    master = None
    if "solid_mask_master" in asset:
        master = _archive_folder(asset["solid_mask_master"], source, "asset.solid_mask_master", virtual=True)
        if asset.get("extraction") != "nte" or master == VIRTUAL_CONTENT:
            _fail(source, "asset.solid_mask_master", "requires an NTE master material package")
    package_mods = _parse_package_mods(asset.get("package_mods"), source, layout, asset.get("extraction"), archive)
    paths = None if archive is not None else parse_extraction_paths(asset, source)
    slot_labels = asset.get("texture_slot_labels")
    if slot_labels is not None:
        if (layout != "component_metadata" or not isinstance(slot_labels, dict)
                or any(not isinstance(k, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", k)
                       or not isinstance(v, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", v)
                       for k, v in slot_labels.items())):
            _fail(source, "asset.texture_slot_labels", "expected parameter-to-label names for component metadata")
        slot_labels = MappingProxyType(slot_labels)
    if package_mods and paths:
        package_mods = dataclasses.replace(package_mods, relative_roots=paths.get("player_roots", ()))

    return AssetSpec(
        type=asset_type,
        layout=layout,
        index_dialect=index_dialect,
        texture_api=texture_api,
        clip_label_pattern=label_pattern,
        extraction=asset.get("extraction"),
        extraction_paths=paths,
        extraction_materials=None if archive is not None else parse_extraction_materials(asset, source),
        texture_slot_labels=slot_labels,
        surface_effects=parse_surface_effects(asset, source),
        portrait=_portrait(asset, source),
        archive_effects=_archive_effects(asset, source),
        surface_map=parse_surface(asset, source),
        solid_mask_master=master,
        unreal_archive=archive,
        capture=asset.get("capture"),
        package_mods=package_mods,
        **fields,
        **values,
    )


def _portrait(asset, source):
    config = asset.get("portrait", {})
    slots = {"skin", "skinEmissive", "skinMask", "face", "pupil", "ring", "lash", "cornea", "shadow", "specular", "expression",
             "occlusion", "transition", "matcap", "glow", "highlight", "reflection", "reflectionShade",
             "lip", "lipShade", "channels", "forward", "mirror", "iris", "glint", "glintPower",
             "faceSwitch", "eyeSwitch", "glintSwitch", "atlas", "eyePalette", "lightTexture", "depthPass", "faceMulColor"}
    if not isinstance(config, dict) or any(
            key not in slots or not isinstance(value, str) or not value.strip()
            for key, value in config.items() if key not in ("static_blush", "faceMulMask")):
        _fail(source, "asset.portrait", "expected named face and eye parameters")
    if "faceMulMask" in config:
        mask = config["faceMulMask"]
        if (not isinstance(mask, dict) or set(mask) != {"channel", "uv", "uv_switch", "depth_fade"}
                or not config.get("faceMulColor") or not config.get("shadow")
                or mask["channel"] not in ("r", "g", "b", "a")
                or type(mask["uv"]) is not int or not 1 <= mask["uv"] <= 3
                or not isinstance(mask["uv_switch"], str) or not mask["uv_switch"].strip()
                or not isinstance(mask["depth_fade"], list) or len(mask["depth_fade"]) != 2
                or not all(type(v) in (int, float) and math.isfinite(v) for v in mask["depth_fade"])
                or not 0 <= mask["depth_fade"][0] < mask["depth_fade"][1]):
            _fail(source, "asset.portrait.faceMulMask", "expected a mask channel and UV switch")
    if "static_blush" in config:
        blush = config["static_blush"]
        keys = {"model", "parameters", "center", "offset_y_scale", "radius_scale"}
        if (not isinstance(blush, dict) or set(blush) != keys or blush["model"] != "mirrored_uv"
                or not config.get("face") or not config.get("shadow")):
            _fail(source, "asset.portrait.static_blush", "expected a face, shadow map and supported blush model")
        names = blush["parameters"]
        if (not isinstance(names, dict) or set(names) != {"color", "offset_x", "offset_y", "width", "smooth"}
                or not all(isinstance(v, str) and v.strip() for v in names.values())):
            _fail(source, "asset.portrait.static_blush", "expected named blush parameters")
        center = blush["center"]
        numbers = [*center, blush["offset_y_scale"], blush["radius_scale"]] if isinstance(center, list) else []
        if (len(numbers) != 4 or not all(type(v) in (int, float) and math.isfinite(v) for v in numbers)
                or not all(0 <= v <= 1 for v in center) or blush["radius_scale"] <= 0):
            _fail(source, "asset.portrait.static_blush", "expected finite UV coefficients")
    if config.get("channels", "rg") not in ("r", "rg", "ra") or config.get("forward", "z") not in ("z", "-y", "y", "-z"):
        _fail(source, "asset.portrait", "unsupported shadow channels or forward axis")
    if config.get("mirror", "right") not in ("left", "right"):
        _fail(source, "asset.portrait.mirror", "expected left or right")
    if "atlas" in config and (not {"eyePalette", "faceSwitch", "lightTexture", "depthPass"} <= config.keys()
                              or not asset.get("native_material_evidence")):
        _fail(source, "asset.portrait", "atlas layers require native evidence and complete property names")
    return tuple(config.items())


def _archive_effects(asset, source):
    if "archive_effects" not in asset:
        return None
    groups = {"textures", "switches", "floats", "parents"}
    if "surface_effects" in asset or asset.get("layout") != "component_metadata":
        _fail(source, "asset.archive_effects", "requires a dedicated component metadata profile")
    data = _object(asset["archive_effects"], source, "asset.archive_effects",
                   groups | {"switch_table", "paired_floats", "strand_ramp", "vectors", "glitter_star_texture",
                             "hair_palette"})
    if data.get("switch_table") not in ("RuntimeEntries[7]", "RuntimeEntries[8]"):
        _fail(source, "asset.archive_effects", "expected cooked switch table")
    result = {"switch_table": data["switch_table"]}
    if "glitter_star_texture" in data:
        path = data["glitter_star_texture"]
        if (not isinstance(path, str) or len(path) > 1024
                or not re.fullmatch(r"Client/Content/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+", path)):
            _fail(source, "asset.archive_effects.glitter_star_texture", "expected a texture package")
        result["glitter_star_texture"] = path
    if "strand_ramp" in data:
        ramp = _object(data["strand_ramp"], source, "asset.archive_effects.strand_ramp",
                       {"curve_pattern", "mask_channel"})
        pattern = ramp.get("curve_pattern")
        try:
            compiled = re.compile(pattern) if isinstance(pattern, str) and len(pattern) <= 256 else None
        except re.error:
            compiled = None
        if not compiled or "row" not in compiled.groupindex or ramp.get("mask_channel") not in ("r", "g", "b", "a"):
            _fail(source, "asset.archive_effects.strand_ramp", "expected a named row group and mask channel")
        result["strand_ramp"] = MappingProxyType(dict(ramp))
    for group in groups | {"vectors"}:
        names = data.get(group, {} if group == "vectors" else None)
        if not isinstance(names, dict) or len(names) > 32 or not all(
                _ID_RE.fullmatch(k) and isinstance(v, str) and v.strip() for k, v in names.items()):
            _fail(source, "asset.archive_effects", "expected parameter and parent names")
        result[group] = MappingProxyType(dict(names))
    if "hair_palette" in data:
        gains = data["hair_palette"]
        if (not isinstance(gains, list) or len(gains) != 3
                or not all(type(v) in (int, float) and 0 <= v <= 1 for v in gains)
                or not result["parents"].get("painted_hair")
                or not {"painted_hair", "hair_mask"} <= result["switches"].keys()
                or not asset.get("solid_mask_master") or not asset.get("texture_slot_labels")):
            _fail(source, "asset.archive_effects.hair_palette", "expected three gains and hair bindings")
        result["hair_palette"] = tuple(gains)
    if "strand_ramp" in result and not all((
            "strand" in result["parents"], "atlas" in result["textures"], "strand_row" in result["floats"])):
        _fail(source, "asset.archive_effects.strand_ramp", "requires strand, atlas and strand_row parameters")
    # Paired highlight controls use an unsuffixed first layer and a literal 2
    # on the second. Preserve the cooked spelling of both names.
    pairs = _object(data.get("paired_floats", {}), source, "asset.archive_effects.paired_floats",
                    {"direction", "roughness"})
    if pairs:
        floats = dict(result["floats"])
        for key, second in pairs.items():
            if (not isinstance(second, str) or not second.endswith("2") or not second[:-1].strip()
                    or key in floats or key + "_two" in floats):
                _fail(source, "asset.archive_effects.paired_floats", "expected distinct second-layer controls")
            floats[key] = second[:-1]
            floats[key + "_two"] = second
        result["floats"] = MappingProxyType(floats)
    return MappingProxyType(result)
