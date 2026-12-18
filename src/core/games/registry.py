"""Bundled, strictly validated game profiles.

Every per-game value the Load Mod path consumes (structural detection weights,
texture profile, geometry convention, material rules, Asset type mapping and
Asset texture API) is declared in ``profiles/*.json``.  This module loads and
validates those files.  Problems are reported as ``GameProfileError`` naming
the offending file and the path of the offending value.

Profiles are read with a lazy, cached load so that the modules that consume
them can import this one without creating an import cycle.
"""

import contextlib
import dataclasses
import math
from pathlib import Path
import re
from types import MappingProxyType
import typing

from .formats import (
    RESERVED_IDS, GameProfileError, _check_notes, _fail, _ID_RE, _is_int, _object,
    evidence_codes, format_profiles, iter_json_documents, use_format_directory)
from .modules import DEFAULT_MODULES, parse_modules
from ..textures.profiles import TextureProfile
from ..geometry.conventions import GeometryConvention
from ..materials.profiles import ChannelRef, MaterialInterpretation
from ..materials.kind import MATERIAL_KINDS


PROFILE_DIRECTORY = Path(__file__).resolve().parent / "profiles"
# Asset layouts are code (indexing, loading, enrichment); a profile names one of
# these families and may reuse an existing family for its own Asset type.
ASSET_LAYOUTS = frozenset({"hash_components", "component_metadata"})
# Game-folder extraction adapters are per-game code; a profile names one by id
# (ids are also the persisted `game` value of extraction reports).
ASSET_EXTRACTION_BACKENDS = frozenset({"wuwa", "zzz", "gi", "nte"})
# Frame-dump capture classifier families (app/assets/extractor/profiles modules);
# ids also appear in persisted `inferred_<family>_pass_format_bindings` role confidences.
ASSET_CAPTURE_FAMILIES = frozenset({"gimi", "zzz", "wwmi"})
ASSET_INDEX_DIALECTS = frozenset({"gimi", "zzmi"})
_ASSET_TYPE_RE = re.compile(r"[A-Z][A-Z0-9_]*")
# Capabilities that only the hash-component family implements.
_HASH_ONLY_CAPABILITIES = (
    "face_alignment", "weightless_attachment", "merged_skeleton_layout")
_ASSET_CAPABILITIES = _HASH_ONLY_CAPABILITIES + ("rig_rest_positions",)
# Dialog fields a profile opts into; the frontend shows only the fields a profile lists,
# so a field added later never changes an existing profile.
ASSET_ADD_FIELDS = frozenset({"dump_folder", "character"})
ASSET_FOLDER_FIELDS = frozenset({"game_folder", "aes_key", "mappings"})
GAME_SETTINGS_FIELDS = frozenset({"default_animation", "aes_key", "mappings"})
_VIEW_KEYS = frozenset({"upright_rotation", "initial_rotation_y_deg", "notes"})
_ASSET_KEYS = frozenset({
    "type", "layout", "index_dialect", "texture_api", "clip_label_pattern",
    "extraction", "capture", "add_fields", "folder_fields", "settings_fields", "package_mods", "notes",
    *_ASSET_CAPABILITIES})
_PACKAGE_MOD_KEYS = frozenset({"content_root", "notes"})
_CONTENT_ROOT_RE = re.compile(r"[A-Za-z0-9_]+/Content/")

_TOP_LEVEL_KEYS = frozenset({
    "schema", "id", "label", "order", "asset", "view",
    "detection", "texture", "geometry", "materials", "notes", "formats",
    "modules",
})
_RULE_KEYS = frozenset({"texture_apis", "material_kind", "id", "fields", "notes"})
_CHANNEL_KEYS = frozenset({"source", "channel", "invert"})
_CHANNEL_FIELDS = frozenset({
    "normal_data_b", "normal_data_a", "toon_specular_mask", "metal_route",
    "shadow_mask", "material_id", "metalness", "specular", "specular_area",
})
# Rule identity fields are owned by the profile loader, not by rule fields.
_RULE_EXCLUDED_FIELDS = frozenset({"id", "game", "texture_api", "material_kind"})


@dataclasses.dataclass(frozen=True)
class MaterialRule:
    """One material rule: matching kind-``unknown`` rules merge into the base."""

    texture_apis: frozenset | None  # None means "*" (any API)
    material_kind: str  # "unknown" for base rules
    id: str | None
    fields: MappingProxyType  # parsed MaterialInterpretation kwargs

    def matches(self, texture_api):
        return self.texture_apis is None or texture_api in self.texture_apis


@dataclasses.dataclass(frozen=True)
class PackageModSpec:
    """How a game's archive-container mods name their packages."""

    content_root: str  # container path prefix of the game's own packages, e.g. "XX/Content/"


@dataclasses.dataclass(frozen=True)
class AssetSpec:
    """Validated Asset Folder layout that a game profile declares."""

    type: str  # persisted Asset Folder type id
    layout: str  # one of ASSET_LAYOUTS
    index_dialect: str | None  # "gimi" | "zzmi" for hash_components, else None
    texture_api: str | None
    face_alignment: bool = False
    weightless_attachment: bool = False
    merged_skeleton_layout: bool = False
    rig_rest_positions: bool = False
    clip_label_pattern: re.Pattern | None = None  # full match of a stored clip name; group 1 is its listed label
    extraction: str | None = None
    capture: str | None = None
    add_fields: tuple = ()  # Add/Update Asset dialog fields (ASSET_ADD_FIELDS)
    folder_fields: tuple = ()  # Add Asset Folder dialog fields (ASSET_FOLDER_FIELDS)
    settings_fields: tuple = ()  # Game settings dialog fields (GAME_SETTINGS_FIELDS)
    package_mods: PackageModSpec | None = None  # archive-container mods (optional)


@dataclasses.dataclass(frozen=True)
class ViewSpec:
    """Initial viewer orientation that a game profile declares."""

    upright_rotation: bool = False  # rotate Z-up source geometry upright on first frame
    initial_rotation_y_deg: float = 0.0  # initial model yaw in degrees


@dataclasses.dataclass(frozen=True)
class GameProfile:
    """Validated, immutable per-game values."""

    id: str
    label: str
    order: int
    asset: AssetSpec | None
    detection: MappingProxyType  # evidence code -> strength
    texture: TextureProfile
    geometry: GeometryConvention
    materials: tuple  # tuple[MaterialRule, ...]
    formats: tuple = ()  # format ids this game uses; validated against loaded formats
    view: ViewSpec = ViewSpec()
    # pipeline -> slot -> module id, complete (omitted slots hold the default)
    modules: MappingProxyType = DEFAULT_MODULES

    @property
    def asset_type(self):
        return self.asset.type if self.asset is not None else None



def _required(data, source, key):
    if key not in data:
        _fail(source, key, "is required")
    return data[key]


def _field_specs():
    """Map each rule field to ``(kind, nullable)`` from the dataclass annotations."""
    hints = typing.get_type_hints(MaterialInterpretation)
    specs = {}
    for item in dataclasses.fields(MaterialInterpretation):
        if item.name in _RULE_EXCLUDED_FIELDS:
            continue
        hint = hints[item.name]
        args = typing.get_args(hint)
        nullable = type(None) in args
        base = [arg for arg in args if arg is not type(None)] if nullable else [hint]
        if item.name in _CHANNEL_FIELDS:
            kind = "channel"
        elif item.name == "normal_xy":
            kind = "normal_xy"
        elif base[0] is float:
            kind = "float"
        elif base[0] is str:
            kind = "str"
        else:
            raise TypeError(f"Unsupported profile field: {item.name}")
        specs[item.name] = (kind, nullable)
    return MappingProxyType(specs)


_FIELD_SPECS = _field_specs()


def _parse_channel(value, source, path):
    if isinstance(value, str):
        source_name, separator, channel = value.partition(".")
        if not separator:
            _fail(source, path, 'must be "source.channel"')
        try:
            return ChannelRef(source_name, channel)
        except ValueError as exc:
            _fail(source, path, str(exc))
    _object(value, source, path, _CHANNEL_KEYS)
    if "source" not in value or "channel" not in value:
        _fail(source, path, 'must name "source" and "channel"')
    if not isinstance(value["source"], str) or not isinstance(value["channel"], str):
        _fail(source, path, "source and channel must be strings")
    invert = value.get("invert", False)
    if not isinstance(invert, bool):
        _fail(source, f"{path}.invert", "must be a boolean")
    try:
        return ChannelRef(value["source"], value["channel"], invert)
    except ValueError as exc:
        _fail(source, path, str(exc))


def _parse_field(name, value, source, path):
    kind, nullable = _FIELD_SPECS[name]
    if value is None:
        if nullable:
            return None
        _fail(source, path, "must not be null")
    if kind == "channel":
        return _parse_channel(value, source, path)
    if kind == "normal_xy":
        if (not isinstance(value, list) or len(value) != 2
                or not all(isinstance(item, str) for item in value)):
            _fail(source, path, "must be a list of two channel names")
        return tuple(value)
    if kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            _fail(source, path, "must be a number")
        return float(value)
    if not isinstance(value, str):
        _fail(source, path, "must be a string")
    return value


def _parse_rule(item, source, path, profile_id):
    rule = _object(item, source, path, _RULE_KEYS)
    _check_notes(rule.get("notes"), source, f"{path}.notes")
    if "texture_apis" not in rule:
        _fail(source, f"{path}.texture_apis", "is required")
    raw_apis = rule["texture_apis"]
    if raw_apis == "*":
        texture_apis = None
    elif (isinstance(raw_apis, list) and raw_apis
          and all(isinstance(api, str) and _ID_RE.fullmatch(api) for api in raw_apis)):
        texture_apis = frozenset(raw_apis)
    else:
        _fail(source, f"{path}.texture_apis",
              'must be "*" or a non-empty list of texture API names')

    material_kind = rule.get("material_kind", "unknown")
    if not isinstance(material_kind, str) or material_kind not in MATERIAL_KINDS:
        _fail(source, f"{path}.material_kind", "must be a known material kind")

    rule_id = rule.get("id")
    if rule_id is not None and (not isinstance(rule_id, str) or not rule_id):
        _fail(source, f"{path}.id", "must be a non-empty string")

    raw_fields = _object(rule.get("fields", {}), source, f"{path}.fields", _FIELD_SPECS)
    parsed = {}
    for name, value in raw_fields.items():
        parsed[name] = _parse_field(name, value, source, f"{path}.fields.{name}")
    try:
        MaterialInterpretation(
            id="validate", game=profile_id, texture_api="validate",
            material_kind=material_kind, **parsed)
    except (TypeError, ValueError) as exc:
        _fail(source, path, str(exc))
    return MaterialRule(
        texture_apis=texture_apis, material_kind=material_kind, id=rule_id,
        fields=MappingProxyType(parsed))


def _parse_package_mods(value, source, layout, extraction):
    """Validate the optional ``asset.package_mods`` object; None when absent."""
    if value is None:
        return None
    path = "asset.package_mods"
    if extraction is None or layout != "component_metadata":
        _fail(source, path, "requires asset.extraction and the component_metadata layout")
    mods = _object(value, source, path, _PACKAGE_MOD_KEYS)
    _check_notes(mods.get("notes"), source, f"{path}.notes")
    root = _required(mods, source, "content_root")
    if not isinstance(root, str) or not _CONTENT_ROOT_RE.fullmatch(root):
        _fail(source, f"{path}.content_root", "must match ^[A-Za-z0-9_]+/Content/$")
    return PackageModSpec(content_root=root)


def _parse_asset(value, source):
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
    for name in _ASSET_CAPABILITIES:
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

    for name, allowed in (("extraction", ASSET_EXTRACTION_BACKENDS), ("capture", ASSET_CAPTURE_FAMILIES)):
        if name in asset and (not isinstance(asset[name], str) or asset[name] not in allowed):
            _fail(source, f"asset.{name}", f"must be one of {sorted(allowed)}")

    fields = {}
    for name, allowed in (("add_fields", ASSET_ADD_FIELDS), ("folder_fields", ASSET_FOLDER_FIELDS),
                          ("settings_fields", GAME_SETTINGS_FIELDS)):
        listed = asset.get(name, [])
        if (not isinstance(listed, list) or not all(isinstance(item, str) and item in allowed for item in listed)
                or len(set(listed)) != len(listed)):
            _fail(source, f"asset.{name}", f"must be a list of distinct values from {sorted(allowed)}")
        fields[name] = tuple(listed)

    package_mods = _parse_package_mods(asset.get("package_mods"), source, layout, asset.get("extraction"))

    return AssetSpec(
        type=asset_type,
        layout=layout,
        index_dialect=index_dialect,
        texture_api=texture_api,
        clip_label_pattern=label_pattern,
        extraction=asset.get("extraction"),
        capture=asset.get("capture"),
        package_mods=package_mods,
        **fields,
        **values,
    )


def _parse_view(value, source):
    """Validate the optional ``view`` object; absent means the defaults."""
    if value is None:
        return ViewSpec()
    view = _object(value, source, "view", _VIEW_KEYS)
    _check_notes(view.get("notes"), source, "view.notes")
    upright = view.get("upright_rotation", False)
    if not isinstance(upright, bool):
        _fail(source, "view.upright_rotation", "must be a boolean")
    yaw = view.get("initial_rotation_y_deg", 0)
    if (isinstance(yaw, bool) or not isinstance(yaw, (int, float))
            or not math.isfinite(yaw)):
        _fail(source, "view.initial_rotation_y_deg", "must be a finite number")
    return ViewSpec(upright_rotation=upright, initial_rotation_y_deg=float(yaw))


def parse_profile(data, source="<profile>", expected_id=None, *, formats=None):
    """Validate one decoded profile object and return a ``GameProfile``.

    ``formats`` are the loaded ``FormatProfile`` objects the profile may name
    and whose evidence vocabulary it may weight; None uses the active formats.
    """
    if formats is None:
        formats = format_profiles()
    vocabulary = evidence_codes(formats)
    known_formats = {fmt.id for fmt in formats}
    if not isinstance(data, dict):
        _fail(source, "profile", "must be a JSON object")
    for key in data:
        if key not in _TOP_LEVEL_KEYS:
            _fail(source, key, "unknown key")
    _check_notes(data.get("notes"), source, "notes")

    schema = _required(data, source, "schema")
    if not _is_int(schema) or schema != 1:
        _fail(source, "schema", "must be the integer 1")

    profile_id = _required(data, source, "id")
    if not isinstance(profile_id, str) or not _ID_RE.fullmatch(profile_id):
        _fail(source, "id", "must match ^[a-z][a-z0-9_]*$")
    if profile_id in RESERVED_IDS:
        _fail(source, "id", f"{profile_id!r} is a reserved id")
    if expected_id is not None and profile_id != expected_id:
        _fail(source, "id", f"must equal the file name stem {expected_id!r}")

    label = _required(data, source, "label")
    if not isinstance(label, str) or not label.strip():
        _fail(source, "label", "must be a non-empty string")

    game_formats = _required(data, source, "formats")
    if not isinstance(game_formats, list):
        _fail(source, "formats", "must be a list of format ids")
    for index, format_id in enumerate(game_formats):
        if not isinstance(format_id, str) or format_id not in known_formats:
            _fail(source, f"formats[{index}]", f"unknown format {format_id!r}")

    order = data.get("order", 100)
    if not _is_int(order):
        _fail(source, "order", "must be an integer")

    asset = _parse_asset(data.get("asset"), source)
    view = _parse_view(data.get("view"), source)
    modules = parse_modules(data.get("modules"), source)
    declares_package_mods = modules["load_package_mod"]["package_index"] != "none"
    if declares_package_mods != (asset is not None and asset.package_mods is not None):
        _fail(source, "modules.load_package_mod",
              "package modules and asset.package_mods must be declared together")

    detection = _object(data.get("detection", {}), source, "detection", ("evidence",))
    evidence = detection.get("evidence", {})
    if not isinstance(evidence, dict):
        _fail(source, "detection.evidence", "must be an object")
    strengths = {}
    for code, strength in evidence.items():
        if code not in vocabulary:
            _fail(source, f"detection.evidence.{code}", "unknown evidence code")
        if not _is_int(strength) or not 1 <= strength <= 100:
            _fail(source, f"detection.evidence.{code}",
                  "must be an integer from 1 to 100")
        strengths[code] = strength

    texture = _object(data.get("texture", {}), source, "texture",
                      ("normal_y_sign", "bind_normal_map", "normal_transport_role", "notes"))
    _check_notes(texture.get("notes"), source, "texture.notes")
    normal_y_sign = texture.get("normal_y_sign", 1)
    if not _is_int(normal_y_sign) or normal_y_sign not in (-1, 1):
        _fail(source, "texture.normal_y_sign", "must be -1 or 1")
    bind_normal_map = texture.get("bind_normal_map", False)
    if not isinstance(bind_normal_map, bool):
        _fail(source, "texture.bind_normal_map", "must be a boolean")
    transport_role = texture.get("normal_transport_role", "normal_map")
    if not isinstance(transport_role, str):
        _fail(source, "texture.normal_transport_role", "must be a string")
    try:
        texture_profile = TextureProfile(
            profile_id, normal_y_sign, bind_normal_map,
            normal_transport_role=transport_role)
    except ValueError as exc:
        _fail(source, "texture.normal_transport_role", str(exc))

    geometry = _object(data.get("geometry", {}), source, "geometry",
                       ("reverse_winding",))
    reverse_winding = geometry.get("reverse_winding", False)
    if not isinstance(reverse_winding, bool):
        _fail(source, "geometry.reverse_winding", "must be a boolean")

    raw_materials = data.get("materials", [])
    if not isinstance(raw_materials, list):
        _fail(source, "materials", "must be a list")
    materials = tuple(
        _parse_rule(item, source, f"materials[{index}]", profile_id)
        for index, item in enumerate(raw_materials))

    return GameProfile(
        id=profile_id,
        label=label,
        order=order,
        asset=asset,
        detection=MappingProxyType(strengths),
        texture=texture_profile,
        geometry=GeometryConvention(reverse_winding=reverse_winding),
        materials=materials,
        formats=tuple(game_formats),
        view=view,
        modules=modules,
    )


def load_profiles(directory, formats=None):
    """Load every ``*.json`` profile in ``directory``, ordered by ``(order, id)``.

    Profiles are validated against ``formats`` (None means the active formats).
    """
    if formats is None:
        formats = format_profiles()
    loaded = [(path.name, parse_profile(
        data, source=path.name, expected_id=path.stem, formats=formats))
        for path, data in iter_json_documents(directory)]

    seen = {}
    for name, profile in loaded:
        asset = profile.asset
        for kind, value in (("id", profile.id), ("asset type", asset and asset.type),
                            ("extraction backend", asset and asset.extraction)):
            if value is None:
                continue
            if (kind, value) in seen:
                raise GameProfileError(
                    f"{seen[kind, value]} and {name}: duplicate {kind} {value!r}")
            seen[kind, value] = name
    return tuple(sorted(
        (profile for _name, profile in loaded),
        key=lambda profile: (profile.order, profile.id)))


_active_directory = PROFILE_DIRECTORY
_cache = None


def game_profiles():
    """Return the validated profiles of the active directory, loaded once."""
    global _cache
    if _cache is None:
        _cache = load_profiles(_active_directory)
    return _cache


@contextlib.contextmanager
def use_profile_directory(game_directory=None, format_directory=None):
    """Temporarily load game and format profiles from the given directories.

    A None directory keeps the bundled one.  The game cache is cleared on entry
    and exit, so game profiles are always validated against the active formats.
    """
    global _active_directory, _cache
    previous = _active_directory
    _active_directory = (
        PROFILE_DIRECTORY if game_directory is None else Path(game_directory))
    _cache = None
    try:
        with use_format_directory(format_directory):
            yield
    finally:
        _active_directory = previous
        _cache = None


def _game_id(game):
    if isinstance(game, dict):
        game = game.get("id") or game.get("game")
    elif not isinstance(game, str):
        game = getattr(game, "game", None)
    return game if isinstance(game, str) else None


def game_profile(game):
    """Return the profile for a game id, detection object or metadata dict."""
    key = _game_id(game)
    if key is None:
        return None
    key = key.casefold()
    for profile in game_profiles():
        if profile.id == key:
            return profile
    return None


def _profile_for_asset_type(asset_type):
    """Return the profile whose Asset type matches exactly, or None."""
    if not isinstance(asset_type, str):
        return None
    for profile in game_profiles():
        if profile.asset is not None and profile.asset.type == asset_type:
            return profile
    return None


def game_for_asset_type(asset_type):
    """Return the profile id that owns an Asset type, exact and case-sensitive."""
    profile = _profile_for_asset_type(asset_type)
    return profile.id if profile is not None else None


def asset_spec(asset_type):
    """Return the ``AssetSpec`` whose type id matches exactly, or None."""
    profile = _profile_for_asset_type(asset_type)
    return profile.asset if profile is not None else None


def extraction_profile(backend):
    """Return the profile whose ``asset.extraction`` is ``backend``."""
    for profile in game_profiles():
        if profile.asset is not None and profile.asset.extraction == backend:
            return profile
    raise LookupError(f"no game profile uses extraction backend {backend!r}")


def is_component_metadata(asset_type):
    """Whether an Asset type uses the component-metadata layout."""
    spec = asset_spec(asset_type)
    return spec is not None and spec.layout == "component_metadata"


def is_hash_components(asset_type):
    """Whether an Asset type uses the hash-component layout."""
    spec = asset_spec(asset_type)
    return spec is not None and spec.layout == "hash_components"


def asset_capability(asset_type, name):
    """Whether an Asset type declares capability ``name``; False for unknown types."""
    if name not in _ASSET_CAPABILITIES:
        raise ValueError(f"unknown Asset capability {name!r}")
    spec = asset_spec(asset_type)
    return spec is not None and bool(getattr(spec, name))


def asset_type_for_game(game):
    """Return the Asset type of a game profile, or None."""
    profile = game_profile(game)
    return profile.asset_type if profile else None


def pipeline_module(game, pipeline, slot):
    """Return the module id a game selects for a pipeline slot.

    ``game`` is a game id, detection object or metadata dict; a game without
    a profile uses the slot's default module.
    """
    if slot not in DEFAULT_MODULES[pipeline]:
        raise ValueError(f"unknown {pipeline} slot {slot!r}")
    profile = game_profile(game)
    modules = profile.modules if profile is not None else DEFAULT_MODULES
    return modules[pipeline][slot]


def package_mod_profiles():
    """Profiles that open package mods, in ``(order, id)`` order."""
    return tuple(profile for profile in game_profiles()
                 if profile.modules["load_package_mod"]["package_index"] != "none")


def asset_types():
    """Return the Asset types in profile order, without duplicates."""
    return tuple(dict.fromkeys(
        profile.asset_type for profile in game_profiles()
        if profile.asset_type is not None))


__all__ = [
    "ASSET_CAPTURE_FAMILIES", "ASSET_EXTRACTION_BACKENDS", "GameProfileError",
    "PROFILE_DIRECTORY",
    "asset_capability", "asset_spec", "asset_type_for_game", "asset_types",
    "extraction_profile", "game_for_asset_type", "game_profile",
    "package_mod_profiles", "pipeline_module", "PackageModSpec",
    "game_profiles",
    "is_component_metadata", "is_hash_components", "load_profiles",
    "use_profile_directory",
]
