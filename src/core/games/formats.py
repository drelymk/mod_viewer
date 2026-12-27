"""Bundled format profiles: modding frameworks and texture-binding APIs.

A format is a framework or texture-binding API.  Its id is the value used on
the detection runtime and texture-API axes.  Format files declare the
structural evidence each axis weights, the texture namespace spelled in
``Resource\\<Name>\\<Role>`` and ``CommandList\\<name>\\SetTextures``, the runtime
marker patterns, and the scanner vocabulary (entry-point texture checks, helper
sections, bone-offset and shape-key variables).

The vocabulary unions below are always active.  Format order reproduces the
namespace precedence and the iteration order of the detection axes.
"""

import contextlib
import dataclasses
import functools
import json
from pathlib import Path
import re
from types import MappingProxyType

from .detection_rules import parse_rules, rule_codes, rule_conditions
from .evidence import FIXED_EVIDENCE_CODES, NAMESPACE_EVIDENCE_SUFFIXES
from .handlers import HANDLER_IDS


FORMAT_DIRECTORY = Path(__file__).resolve().parent / "format_profiles"
RESERVED_IDS = frozenset({"unknown", "none"})

_ID_RE = re.compile(r"[a-z][a-z0-9_]*")
_NAMESPACE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_TOP_LEVEL_KEYS = frozenset({
    "schema", "id", "label", "order", "notes", "texture_namespace",
    "runtime_markers", "detection", "vocabulary", "handlers", "skinning",
})
_SKINNING_KEYS = frozenset({"unformatted_blend", "notes"})
_VOCABULARY_KEYS = frozenset({
    "skeleton_pixel_helpers", "skin_pass_helpers",
    "texture_check_sections", "texture_helper_sections", "bone_offset_variable",
    "shapekey_id_variable", "shapekey_value_variable", "notes",
})


class GameProfileError(ValueError):
    """A profile file is unreadable or violates its schema."""


@dataclasses.dataclass(frozen=True)
class TextureNamespace:
    """The authored spelling of one texture namespace."""

    name: str
    emission_role: bool


@dataclasses.dataclass(frozen=True)
class FormatProfile:
    """Validated, immutable framework or texture-API vocabulary."""

    id: str
    label: str
    order: int
    texture_namespace: TextureNamespace | None
    runtime_markers: tuple  # tuple[re.Pattern, ...]
    runtime_evidence: MappingProxyType  # evidence code -> strength
    texture_api_evidence: MappingProxyType  # evidence code -> strength
    texture_check_sections: MappingProxyType  # section name -> tuple of pixel slots
    texture_helper_sections: frozenset
    bone_offset_variable: str | None
    shapekey_id_variable: str | None
    shapekey_value_variable: str | None
    skeleton_pixel_helpers: frozenset = frozenset()
    skin_pass_helpers: frozenset = frozenset()
    handlers: frozenset = frozenset()
    # Blend stride -> skinning encoding for a Blend buffer without a format.
    unformatted_blend: MappingProxyType = MappingProxyType({})
    # Composite detection rules (core.games.detection_rules), in file order.
    detection_rules: tuple = ()


def _fail(source, path, message):
    raise GameProfileError(f"{source}: {path}: {message}")


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _required(data, source, key):
    if key not in data:
        _fail(source, key, "is required")
    return data[key]


def _object(value, source, path, allowed):
    if not isinstance(value, dict):
        _fail(source, path, "must be an object")
    for key in value:
        if key not in allowed:
            _fail(source, f"{path}.{key}", "unknown key")
    return value


def _check_notes(value, source, path):
    """Notes record the evidence behind values; they never change behavior."""
    if value is None:
        return
    if isinstance(value, str) or (
            isinstance(value, list) and all(isinstance(item, str) for item in value)):
        return
    _fail(source, path, "must be a string or a list of strings")


def iter_json_documents(directory):
    """Yield ``(path, data)`` for each ``*.json`` file in ``directory``, ordered by name."""
    for path in sorted(Path(directory).glob("*.json"), key=lambda item: item.name):
        if not path.is_file():
            continue
        try:
            with path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except ValueError as exc:
            raise GameProfileError(f"{path.name}: invalid JSON: {exc}") from exc
        yield path, data


@functools.lru_cache(maxsize=16)
def assignment_re(names, value_pattern):
    """Match ``<one of names> = <value_pattern>``; ``names`` is a tuple, none matches nothing."""
    if not names:
        return re.compile(r"(?!)")
    alternation = "|".join(re.escape(name) for name in names)
    return re.compile(rf"^(?:{alternation})\s*=\s*{value_pattern}\s*$", re.I)


def _parse_namespace(value, source):
    if value is None:
        return None
    _object(value, source, "texture_namespace", ("name", "emission_role", "notes"))
    _check_notes(value.get("notes"), source, "texture_namespace.notes")
    if "name" not in value:
        _fail(source, "texture_namespace.name", "is required")
    name = value["name"]
    if not isinstance(name, str) or not _NAMESPACE_RE.fullmatch(name):
        _fail(source, "texture_namespace.name", "must match ^[A-Za-z][A-Za-z0-9_]*$")
    emission_role = value.get("emission_role", False)
    if not isinstance(emission_role, bool):
        _fail(source, "texture_namespace.emission_role", "must be a boolean")
    return TextureNamespace(name=name, emission_role=emission_role)


def _parse_markers(value, source):
    if not isinstance(value, list):
        _fail(source, "runtime_markers", "must be a list of regex strings")
    patterns = []
    for index, item in enumerate(value):
        path = f"runtime_markers[{index}]"
        if not isinstance(item, str):
            _fail(source, path, "must be a regex string")
        try:
            patterns.append(re.compile(item, re.I))
        except re.error as exc:
            _fail(source, path, f"invalid regex: {exc}")
    return tuple(patterns)


def _parse_evidence(value, source, path):
    if not isinstance(value, dict):
        _fail(source, path, "must be an object")
    strengths = {}
    for code, strength in value.items():
        if not _is_int(strength) or not 1 <= strength <= 100:
            _fail(source, f"{path}.{code}", "must be an integer from 1 to 100")
        strengths[code] = strength
    return MappingProxyType(strengths)


def _parse_variable(vocabulary, key, source):
    value = vocabulary.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        _fail(source, f"vocabulary.{key}", "must be a non-empty string")
    return value


def _parse_texture_checks(value, source):
    if not isinstance(value, dict):
        _fail(source, "vocabulary.texture_check_sections", "must be an object")
    checks = {}
    for name, slots in value.items():
        path = f"vocabulary.texture_check_sections.{name}"
        if not name or name != name.lower():
            _fail(source, path, "section names must be lowercase")
        if not isinstance(slots, list) or not all(
                _is_int(slot) and 0 <= slot <= 127 for slot in slots):
            _fail(source, path, "must be a list of pixel slots from 0 to 127")
        checks[name] = tuple(slots)
    return MappingProxyType(checks)


def _parse_helpers(value, source, field="texture_helper_sections"):
    if not isinstance(value, list) or not all(
            isinstance(name, str) and name and name == name.lower() for name in value):
        _fail(source, f"vocabulary.{field}",
              "must be a list of lowercase section names")
    return frozenset(value)


def _parse_unformatted_blend(value, source):
    """Validate ``skinning.unformatted_blend``: stride text -> known encoding."""
    from ..geometry.skinning import BLEND_ENCODING_LAYOUTS
    path = "skinning.unformatted_blend"
    if not isinstance(value, dict):
        _fail(source, path, "must be an object")
    layouts = {}
    for stride_text, encoding in value.items():
        if not isinstance(stride_text, str) or not stride_text.isdecimal():
            _fail(source, f"{path}.{stride_text}", "key must be a Blend stride in bytes")
        layout = BLEND_ENCODING_LAYOUTS.get(encoding) if isinstance(encoding, str) else None
        if layout is None:
            _fail(source, f"{path}.{stride_text}", f"unknown skinning encoding {encoding!r}")
        if layout[0] != int(stride_text):
            _fail(source, f"{path}.{stride_text}",
                  f"encoding {encoding!r} has stride {layout[0]}")
        layouts[int(stride_text)] = encoding
    return MappingProxyType(layouts)


def parse_format(data, source="<format>", expected_id=None):
    """Validate one decoded format object and return a ``FormatProfile``.

    Detection codes are validated later by ``load_formats``, which knows the
    complete evidence vocabulary of every format.
    """
    if not isinstance(data, dict):
        _fail(source, "format", "must be a JSON object")
    for key in data:
        if key not in _TOP_LEVEL_KEYS:
            _fail(source, key, "unknown key")
    _check_notes(data.get("notes"), source, "notes")

    if "schema" not in data:
        _fail(source, "schema", "is required")
    if not _is_int(data["schema"]) or data["schema"] != 1:
        _fail(source, "schema", "must be the integer 1")

    if "id" not in data:
        _fail(source, "id", "is required")
    format_id = data["id"]
    if not isinstance(format_id, str) or not _ID_RE.fullmatch(format_id):
        _fail(source, "id", "must match ^[a-z][a-z0-9_]*$")
    if format_id in RESERVED_IDS:
        _fail(source, "id", f"{format_id!r} is a reserved id")
    if expected_id is not None and format_id != expected_id:
        _fail(source, "id", f"must equal the file name stem {expected_id!r}")

    if "label" not in data:
        _fail(source, "label", "is required")
    label = data["label"]
    if not isinstance(label, str) or not label.strip():
        _fail(source, "label", "must be a non-empty string")

    order = data.get("order", 100)
    if not _is_int(order):
        _fail(source, "order", "must be an integer")

    namespace = _parse_namespace(data.get("texture_namespace"), source)
    markers = _parse_markers(data.get("runtime_markers", []), source)

    detection = _object(data.get("detection", {}), source, "detection",
                        ("runtime", "texture_api", "rules"))
    detection_rules = parse_rules(
        detection.get("rules", []), source, "detection.rules", _fail, _object,
        _check_notes)
    runtime_evidence = _parse_evidence(
        detection.get("runtime", {}), source, "detection.runtime")
    texture_api_evidence = _parse_evidence(
        detection.get("texture_api", {}), source, "detection.texture_api")

    vocabulary = _object(data.get("vocabulary", {}), source, "vocabulary",
                         _VOCABULARY_KEYS)
    _check_notes(vocabulary.get("notes"), source, "vocabulary.notes")
    shape_id = _parse_variable(vocabulary, "shapekey_id_variable", source)
    shape_value = _parse_variable(vocabulary, "shapekey_value_variable", source)
    if (shape_id is None) != (shape_value is None):
        _fail(source, "vocabulary.shapekey_id_variable",
              "shapekey_id_variable and shapekey_value_variable must be declared together")

    handlers = data.get("handlers", [])
    if not isinstance(handlers, list):
        _fail(source, "handlers", "must be a list of handler ids")
    for index, handler in enumerate(handlers):
        if not isinstance(handler, str) or handler not in HANDLER_IDS:
            _fail(source, f"handlers[{index}]", f"unknown handler {handler!r}")
    if len(set(handlers)) != len(handlers):
        _fail(source, "handlers", "duplicate handler id")

    skinning = _object(data.get("skinning", {}), source, "skinning", _SKINNING_KEYS)
    _check_notes(skinning.get("notes"), source, "skinning.notes")

    return FormatProfile(
        id=format_id,
        handlers=frozenset(handlers),
        unformatted_blend=_parse_unformatted_blend(
            skinning.get("unformatted_blend", {}), source),
        label=label,
        order=order,
        texture_namespace=namespace,
        runtime_markers=markers,
        runtime_evidence=runtime_evidence,
        texture_api_evidence=texture_api_evidence,
        texture_check_sections=_parse_texture_checks(
            vocabulary.get("texture_check_sections", {}), source),
        skeleton_pixel_helpers=_parse_helpers(vocabulary.get("skeleton_pixel_helpers", []), source, "skeleton_pixel_helpers"),
        skin_pass_helpers=_parse_helpers(vocabulary.get("skin_pass_helpers", []), source, "skin_pass_helpers"),
        texture_helper_sections=_parse_helpers(
            vocabulary.get("texture_helper_sections", []), source),
        bone_offset_variable=_parse_variable(vocabulary, "bone_offset_variable", source),
        shapekey_id_variable=shape_id,
        shapekey_value_variable=shape_value,
        detection_rules=detection_rules,
    )


def evidence_codes(formats=None):
    """Return every evidence code a format or game profile may name."""
    if formats is None:
        formats = format_profiles()
    codes = set(FIXED_EVIDENCE_CODES)
    for fmt in formats:
        if fmt.texture_namespace is not None:
            namespace = fmt.texture_namespace.name.casefold()
            codes.update(f"{namespace}_{suffix}" for suffix in NAMESPACE_EVIDENCE_SUFFIXES)
        if fmt.runtime_markers:
            codes.add(f"{fmt.id}_runtime_marker")
        codes.update(rule_codes(fmt.detection_rules))
    return frozenset(codes)


def _check_rule_references(name, fmt, formats):
    """A rule may only name loaded marker formats and declared namespaces."""
    markers = {other.id for other in formats if other.runtime_markers}
    namespaces = {other.texture_namespace.name.casefold() for other in formats
                  if other.texture_namespace is not None}
    for index, rule in enumerate(fmt.detection_rules):
        for condition in rule_conditions(rule):
            if (condition.kind == "runtime_marker"
                    and condition.param("format") not in markers):
                _fail(name, f"detection.rules[{index}]",
                      f"no format {condition.param('format')!r} with runtime markers")
            if (condition.kind == "namespace_texture"
                    and condition.param("namespace") not in namespaces):
                _fail(name, f"detection.rules[{index}]",
                      f"unknown texture namespace {condition.param('namespace')!r}")


def load_formats(directory):
    """Load every ``*.json`` format in ``directory``, ordered by ``(order, id)``."""
    loaded = [(path.name, parse_format(data, source=path.name, expected_id=path.stem))
              for path, data in iter_json_documents(directory)]

    vocabulary = evidence_codes([fmt for _name, fmt in loaded])
    ids, namespaces = {}, {}
    for name, fmt in loaded:
        _check_rule_references(name, fmt, [other for _other, other in loaded])
        if fmt.id in ids:
            raise GameProfileError(f"{ids[fmt.id]} and {name}: duplicate id {fmt.id!r}")
        ids[fmt.id] = name
        if fmt.texture_namespace is not None:
            key = fmt.texture_namespace.name.casefold()
            if key in namespaces:
                raise GameProfileError(
                    f"{namespaces[key]} and {name}: duplicate texture namespace "
                    f"{fmt.texture_namespace.name!r}")
            namespaces[key] = name
        for axis, evidence in (("runtime", fmt.runtime_evidence),
                               ("texture_api", fmt.texture_api_evidence)):
            for code in evidence:
                if code not in vocabulary:
                    _fail(name, f"detection.{axis}.{code}", "unknown evidence code")
    return tuple(sorted(
        (fmt for _name, fmt in loaded), key=lambda fmt: (fmt.order, fmt.id)))


_active_directory = FORMAT_DIRECTORY
_cache = None
# Vocabularies derived from ``format_profiles()``; cleared wherever ``_cache`` is.
_derived = {}


def _memo(key, build):
    if key not in _derived:
        _derived[key] = build()
    return _derived[key]


def format_profiles():
    """Return the validated formats of the active directory, loaded once."""
    global _cache
    if _cache is None:
        _cache = load_formats(_active_directory)
    return _cache


@contextlib.contextmanager
def use_format_directory(directory=None):
    """Temporarily load formats from ``directory``; None keeps the bundled ones."""
    global _active_directory, _cache
    previous = _active_directory
    _active_directory = FORMAT_DIRECTORY if directory is None else Path(directory)
    _cache = None
    _derived.clear()
    try:
        yield
    finally:
        _active_directory = previous
        _cache = None
        _derived.clear()


def has_emission_role(namespace):
    """Whether the texture namespace's format declares GlowMap as an emission role."""
    if not isinstance(namespace, str):
        return False
    return any(ns.emission_role and ns.name.casefold() == namespace.casefold()
               for ns in texture_namespaces())


def _detected_format_ids(detection):
    """The detected game's format ids plus the detected runtime format, in order."""
    from .registry import game_profile
    format_ids = list(getattr(game_profile(detection.game), "formats", ()) or ())
    runtime = format_profile(getattr(detection, "runtime", None))
    if runtime is not None:
        format_ids.append(runtime.id)
    return list(dict.fromkeys(format_ids))


def enabled_handlers(detection):
    """Handlers of the detected game's formats plus the detected runtime format.

    Nothing detected enables every handler, since no format can be excluded.
    """
    format_ids = _detected_format_ids(detection)
    if not format_ids:
        return HANDLER_IDS
    return frozenset(handler for format_id in format_ids
                     for handler in format_profile(format_id).handlers)


def enabled_unformatted_blend(detection):
    """Blend stride -> encoding declared for format-less Blend buffers.

    Merges the detected game's formats and the detected runtime format. Nothing
    detected declares nothing, and a stride that two formats map differently is
    ambiguous, so it keeps the stride-derived default.
    """
    merged, conflicted = {}, set()
    for format_id in _detected_format_ids(detection):
        for stride, encoding in format_profile(format_id).unformatted_blend.items():
            if merged.setdefault(stride, encoding) != encoding:
                conflicted.add(stride)
    return MappingProxyType({stride: encoding for stride, encoding in merged.items()
                             if stride not in conflicted})


def format_profile(format_id):
    """Return the format with ``format_id``, or None."""
    for fmt in format_profiles():
        if fmt.id == format_id:
            return fmt
    return None


def texture_namespaces():
    """Return the declared texture namespaces in format order."""
    return _memo("texture_namespaces", lambda: tuple(
        fmt.texture_namespace for fmt in format_profiles()
        if fmt.texture_namespace is not None))


def texture_check_sections():
    """Return entry-point section name -> pixel slots; earlier formats win ties."""
    def build():
        merged = {}
        for fmt in format_profiles():
            for name, slots in fmt.texture_check_sections.items():
                merged.setdefault(name, slots)
        return MappingProxyType(merged)
    return _memo("texture_check_sections", build)


def skeleton_pixel_helpers():
    return _memo("skeleton_pixel_helpers", lambda: frozenset().union(
        *(fmt.skeleton_pixel_helpers for fmt in format_profiles())))


def skin_pass_helpers():
    return _memo("skin_pass_helpers", lambda: frozenset().union(
        *(fmt.skin_pass_helpers for fmt in format_profiles())))


def texture_helper_sections():
    """Return the section names that only bind textures."""
    return _memo("texture_helper_sections", lambda: frozenset().union(
        skeleton_pixel_helpers(), *(fmt.texture_helper_sections for fmt in format_profiles())))


def bone_offset_variables():
    """Return every declared bone-offset variable, in format order."""
    return _memo("bone_offset_variables", lambda: tuple(dict.fromkeys(
        fmt.bone_offset_variable for fmt in format_profiles()
        if fmt.bone_offset_variable)))


def shapekey_variables():
    """Return ``(id variable, value variable)`` pairs, in format order."""
    return _memo("shapekey_variables", lambda: tuple(dict.fromkeys(
        (fmt.shapekey_id_variable, fmt.shapekey_value_variable)
        for fmt in format_profiles() if fmt.shapekey_id_variable)))
