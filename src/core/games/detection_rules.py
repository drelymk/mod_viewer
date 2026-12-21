"""Composite detection rules that format profiles declare.

A rule names structural conditions and the evidence codes it emits when they
hold. The detection engine (``core.materials.game_profile``) stays the same for
every game: it evaluates each format's rules in format order, between the
runtime markers and the texture-namespace scans, and weights each emitted code
on the axes the game and format profiles declare.

Rule (one item of a format's ``detection.rules`` list)::

    {"id": "...",
     "require": {"<name>": <condition>, ...},   # all must match
     "optional": {"<name>": <condition>, ...},  # may be absent
     "unless": [<condition>, ...],              # any match suppresses the rule
     "emit": [{"code": "...", "at": "<name>"}, ...],
     "notes": "..."}

Every emit is placed at the line its named condition matched; an emit at an
optional condition that did not match is skipped. Condition kinds are code
(``CONDITION_KINDS``, evaluated in ``core.materials.game_profile``); a new kind
adds an entry here and an evaluator there without changing existing ones.
"""

import dataclasses
import re

# kind -> {parameter: type}; every parameter is required.
#   line: the first statement whose text matches ``pattern`` (case-insensitive search)
#   blend_binding: the last ``vb<slot> = ...`` binding that names a Blend resource
#   section_token: the first statement whose section name contains ``token``
#   namespace_texture: the first texture binding through texture namespace ``namespace``
#   legacy_direct_texture: the first validated classic direct ``ps-t`` texture binding
#   runtime_marker: the runtime-marker observation of format ``format``
CONDITION_KINDS = {
    "line": {"pattern": "regex"},
    "blend_binding": {"slot": "int"},
    "section_token": {"token": "text"},
    "namespace_texture": {"namespace": "namespace"},
    "legacy_direct_texture": {},
    "runtime_marker": {"format": "format"},
}

_RULE_KEYS = frozenset({"id", "require", "optional", "unless", "emit", "notes"})
_EMIT_KEYS = frozenset({"code", "at"})
_NAME_RE = re.compile(r"[a-z][a-z0-9_]*")


@dataclasses.dataclass(frozen=True)
class Condition:
    """One structural condition; ``params`` is a sorted tuple of pairs."""

    kind: str
    params: tuple

    def param(self, name):
        return dict(self.params)[name]


@dataclasses.dataclass(frozen=True)
class DetectionRule:
    id: str
    require: tuple  # tuple[(name, Condition), ...]
    optional: tuple  # tuple[(name, Condition), ...]
    unless: tuple  # tuple[Condition, ...]
    emit: tuple  # tuple[(code, name), ...]


def _parse_condition(value, source, path, fail):
    if not isinstance(value, dict):
        fail(source, path, "must be an object")
    kind = value.get("kind")
    if kind not in CONDITION_KINDS:
        fail(source, f"{path}.kind", f"unknown condition kind {kind!r}")
    spec = CONDITION_KINDS[kind]
    for key in value:
        if key != "kind" and key not in spec:
            fail(source, f"{path}.{key}", "unknown key")
    params = []
    for name, kind_of in spec.items():
        if name not in value:
            fail(source, f"{path}.{name}", "is required")
        param = value[name]
        if kind_of == "int":
            if not isinstance(param, int) or isinstance(param, bool) or param < 0:
                fail(source, f"{path}.{name}", "must be a non-negative integer")
        elif not isinstance(param, str) or not param:
            fail(source, f"{path}.{name}", "must be a non-empty string")
        if kind_of == "regex":
            try:
                param = re.compile(param, re.I)
            except re.error as exc:
                fail(source, f"{path}.{name}", f"invalid regex: {exc}")
        elif kind_of in ("text", "namespace"):
            param = param.casefold()
        params.append((name, param))
    return Condition(kind, tuple(params))


def _parse_named(value, source, path, fail):
    if not isinstance(value, dict):
        fail(source, path, "must be an object")
    named = []
    for name, condition in value.items():
        if not _NAME_RE.fullmatch(name):
            fail(source, f"{path}.{name}", "name must match ^[a-z][a-z0-9_]*$")
        named.append((name, _parse_condition(
            condition, source, f"{path}.{name}", fail)))
    return tuple(named)


def parse_rules(value, source, path, fail, object_check, notes_check):
    """Validate a format's ``detection.rules`` list into ``DetectionRule``s."""
    if not isinstance(value, list):
        fail(source, path, "must be a list")
    rules, ids = [], set()
    for index, item in enumerate(value):
        rule_path = f"{path}[{index}]"
        object_check(item, source, rule_path, _RULE_KEYS)
        notes_check(item.get("notes"), source, f"{rule_path}.notes")
        rule_id = item.get("id")
        if not isinstance(rule_id, str) or not _NAME_RE.fullmatch(rule_id):
            fail(source, f"{rule_path}.id", "must match ^[a-z][a-z0-9_]*$")
        if rule_id in ids:
            fail(source, f"{rule_path}.id", f"duplicate rule id {rule_id!r}")
        ids.add(rule_id)
        require = _parse_named(item.get("require", {}), source,
                               f"{rule_path}.require", fail)
        if not require:
            fail(source, f"{rule_path}.require", "must name at least one condition")
        optional = _parse_named(item.get("optional", {}), source,
                                f"{rule_path}.optional", fail)
        names = [name for name, _condition in require + optional]
        if len(set(names)) != len(names):
            fail(source, rule_path, "require and optional share a condition name")
        unless = item.get("unless", [])
        if not isinstance(unless, list):
            fail(source, f"{rule_path}.unless", "must be a list")
        unless = tuple(_parse_condition(condition, source,
                                        f"{rule_path}.unless[{position}]", fail)
                       for position, condition in enumerate(unless))
        emit = item.get("emit")
        if not isinstance(emit, list) or not emit:
            fail(source, f"{rule_path}.emit", "must be a non-empty list")
        emits = []
        for position, entry in enumerate(emit):
            entry_path = f"{rule_path}.emit[{position}]"
            object_check(entry, source, entry_path, _EMIT_KEYS)
            code, at = entry.get("code"), entry.get("at")
            if not isinstance(code, str) or not _NAME_RE.fullmatch(code):
                fail(source, f"{entry_path}.code", "must match ^[a-z][a-z0-9_]*$")
            if at not in names:
                fail(source, f"{entry_path}.at", f"unknown condition name {at!r}")
            emits.append((code, at))
        rules.append(DetectionRule(
            rule_id, require, optional, unless, tuple(emits)))
    return tuple(rules)


def rule_conditions(rule):
    """Every condition of a rule, for reference checks."""
    return [condition for _name, condition in rule.require + rule.optional] + list(rule.unless)


def rule_codes(rules):
    """The evidence codes a set of rules may emit."""
    return {code for rule in rules for code, _at in rule.emit}


__all__ = ["CONDITION_KINDS", "Condition", "DetectionRule", "parse_rules",
           "rule_codes", "rule_conditions"]
