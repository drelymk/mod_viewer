"""Texture-role evidence and condition-aware assignment precedence."""

from dataclasses import dataclass, field, replace
import functools
import re

from ..games.formats import has_emission_role, texture_namespaces
from ..geometry.identity import normalize_geometry_hash
from .dnf import DNF_TRUE, dnf_and, dnf_not, dnf_or, normalize_dnf, parse_condition_dnf
from .sections import ResourceTable
from .command_phases import parse_command_line
from ..textures.dhash import DEFAULT_CONFIDENCE, filter_format_name, parse_dhash


def _freeze_dnf(dnf):
    return tuple(
        tuple((clause["var"], clause["value"], bool(clause["negate"]))
              for clause in group)
        for group in (dnf or ()))


def _thaw_dnf(conditions):
    return [[{"var": var, "value": value, "negate": negate}
             for var, value, negate in group]
            for group in (conditions or ())]


@dataclass(frozen=True, slots=True)
class TextureReplacement:
    """One condition-aware original-hash to replacement-resource binding."""

    original_hash: str
    resource: str
    conditions: tuple = ()
    source_section: str = ""
    file: str | None = None

    @classmethod
    def from_dnf(cls, original_hash, resource, conditions, source_section):
        return cls(original_hash, resource, _freeze_dnf(conditions),
                   source_section)

    @property
    def dnf(self):
        return _thaw_dnf(self.conditions)


@dataclass(frozen=True, slots=True)
class ComponentTextureBinding:
    """Unconditional semantic roles a geometry-free override binds to a component.

    ``roles`` pairs a role with the authored resource's mod-relative file. A
    missing first index covers every range of the hash.
    """

    geometry_hash: str
    first_index: int | None
    roles: tuple[tuple[str, str], ...]

    def matches(self, geometry_hash, first_index):
        return (geometry_hash == self.geometry_hash
                and (self.first_index is None or first_index == self.first_index))


@dataclass(slots=True)
class TextureOverrideIndex:
    """Resource/hash and reverse hash/replacement views from one INI."""

    hashes_by_resource: dict = field(default_factory=dict)
    replacements_by_hash: dict = field(default_factory=dict)

    def with_resource_files(self, resources):
        resources = ResourceTable.normalize(resources)
        replacements = {}
        for texture_hash, items in self.replacements_by_hash.items():
            resolved = []
            for item in items:
                info = resources.get_ci(item.resource)
                resolved.append(replace(
                    item, file=info.get("filename")))
            replacements[texture_hash] = tuple(resolved)
        return TextureOverrideIndex(
            hashes_by_resource=dict(self.hashes_by_resource),
            replacements_by_hash=replacements)


_SEMANTIC_TEXTURE_ROLES = {
    "diffuse": "diffuse",
    "normalmap": "normal_map",
    "lightmap": "light_map",
    "materialmap": "material_map",
    "glowmap": "emission_map",
}
_SEMANTIC_ROLE_NAMES = "Diffuse|NormalMap|LightMap|MaterialMap|GlowMap"


def _texture_namespace_names():
    return tuple(ns.name for ns in texture_namespaces())


@functools.lru_cache(maxsize=8)
def _semantic_resource_pattern(names, assignment):
    """Build the framework-owned semantic resource pattern for a namespace vocabulary."""
    namespaces = "|".join(re.escape(name) for name in names)
    if assignment:
        return re.compile(
            rf"^(Resource[\\/](?:{namespaces})[\\/](?:{_SEMANTIC_ROLE_NAMES}))"
            r"\s*=\s*(?:ref\s+)?(\S+)", re.I)
    return re.compile(
        rf"^Resource[\\/](?P<namespace>{namespaces})[\\/]"
        rf"(?P<role>{_SEMANTIC_ROLE_NAMES})$", re.I)


def semantic_texture_resource_re():
    """Return the pattern for a framework-owned semantic resource name."""
    return _semantic_resource_pattern(_texture_namespace_names(), False)


def semantic_texture_assignment_re():
    """Return the pattern for a semantic resource assignment statement."""
    return _semantic_resource_pattern(_texture_namespace_names(), True)


_LEGACY_TEXTURE_RESOURCE_RE = re.compile(
    r"^Resource.*?(?P<role>Diffuse|NormalMap|LightMap|MaterialMap)"
    r"(?P<variant>.*)$", re.I)


def _collect_texture_override_index(sections, toggle_vars, alias_map,
                                    var_prefix=None, qualified_vars=None):
    """Index TextureOverride hashes and conditional ``this`` assignments."""
    hashes_by_resource = {}
    replacements_by_hash = {}
    for section, lines in sections.items():
        if not str(section).lower().startswith("textureoverride"):
            continue
        hashes = set()
        cond_stack = []
        for raw in lines:
            line = parse_command_line(raw).text
            if not line:
                continue
            match = re.match(r"(?:else\s+if|elif)\s+(.*)$", line, re.I)
            if match:
                if cond_stack:
                    frame = cond_stack[-1]
                    branch = parse_condition_dnf(
                        match.group(1).strip(), alias_map)
                    frame["cur"] = dnf_and(
                        dnf_not(frame["seen"]), branch)
                    frame["seen"] = dnf_or(frame["seen"], branch)
                continue
            if line.lower().startswith("if "):
                branch = parse_condition_dnf(line[3:].strip(), alias_map)
                cond_stack.append({"cur": branch, "seen": branch})
                continue
            if line.lower() == "else":
                if cond_stack:
                    cond_stack[-1]["cur"] = dnf_not(
                        cond_stack[-1]["seen"])
                continue
            if line.lower() == "endif":
                if cond_stack:
                    cond_stack.pop()
                continue
            match = re.match(r"hash\s*=\s*(\S+)", line, re.I)
            if match:
                texture_hash = normalize_geometry_hash(match.group(1))
                if texture_hash:
                    hashes.add(texture_hash)
                continue
            match = re.match(r"this\s*=\s*(?:ref\s+)?(\S+)", line, re.I)
            if not match or not hashes:
                continue
            combined = DNF_TRUE
            for frame in cond_stack:
                combined = dnf_and(combined, frame["cur"])
            conditions = normalize_dnf(
                combined, toggle_vars, var_prefix, qualified_vars)
            resource = match.group(1)
            resource_key = resource.casefold()
            hashes_by_resource.setdefault(resource_key, set()).update(hashes)
            for texture_hash in hashes:
                replacement = TextureReplacement.from_dnf(
                    texture_hash, resource, conditions, str(section))
                replacements_by_hash.setdefault(texture_hash, []).append(
                    replacement)
    return TextureOverrideIndex(
        hashes_by_resource={
            resource: tuple(sorted(hashes))
            for resource, hashes in hashes_by_resource.items()},
        replacements_by_hash={
            texture_hash: tuple(items)
            for texture_hash, items in replacements_by_hash.items()})


def _semantic_texture_role(resource):
    """Return a role only for a framework-owned semantic resource name."""
    match = semantic_texture_resource_re().fullmatch(str(resource or ""))
    if not match:
        return None
    if (match.group("role").casefold() == "glowmap"
            and not has_emission_role(match.group("namespace"))):
        return None
    return _SEMANTIC_TEXTURE_ROLES[match.group("role").casefold()]


def _legacy_texture_evidence(resource, sections, section_lookup):
    """Use the first role marker as the family; any suffix is a variant label."""
    match = _LEGACY_TEXTURE_RESOURCE_RE.fullmatch(str(resource or ""))
    if not match or _semantic_texture_role(resource):
        return None
    section_name = section_lookup.get(str(resource).casefold())
    if section_name is None:
        return None
    if not any(re.match(r"^filename\s*=\s*\S+", raw, re.I)
               for raw in sections[section_name]):
        return None
    role = _SEMANTIC_TEXTURE_ROLES[match.group("role").casefold()]
    family = str(resource)
    if match.group("variant"):
        family = family[:-len(match.group("variant"))]
    return role, family.casefold()


_FILTER_SLOT_ASSIGNMENT_RE = re.compile(
    r"^ps-t\[\s*(?P<name>[^\]\s]+)\s*\]\s*=\s*(?:ref\s+)?(?P<resource>\S+)",
    re.I)
_FILTER_SLOT_ROLE_RE = re.compile(
    r"Filter.*?(?P<role>Diffuse|NormalMap|LightMap|MaterialMap)", re.I)


def _filter_slot_target(line, sections, section_lookup):
    """Parse ``ps-t[FilterName] = resource`` into its declared Filter.

    A named slot is a declared ``[Filter...]`` section that selects the bound
    texture by format/dHash instead of a slot number. Return ``(section name,
    resource, (format name, dhash, confidence), role)`` or None. The selector
    feeds Asset dHash replay; an unknown ``match_format`` stays as raw text no
    Asset texture carries. ``role`` comes only from the name's trailing role
    marker (legacy-name evidence level), else None.
    """
    match = _FILTER_SLOT_ASSIGNMENT_RE.match(line)
    if not match:
        return None
    name = section_lookup.get(match.group("name").casefold())
    if name is None or not name.casefold().startswith("filter"):
        return None
    fields = {}
    for raw in sections[name]:
        field = re.fullmatch(r"(match_format|match_dhash|match_confidence)\s*=\s*(\S+)",
                             parse_command_line(raw).text or "", re.I)
        if field:
            fields[field.group(1).casefold()] = field.group(2)
    raw_format = fields.get("match_format")
    format_name = (filter_format_name(raw_format) or raw_format.casefold()
                   if raw_format else None)
    try:
        confidence = float(fields.get("match_confidence", DEFAULT_CONFIDENCE))
    except ValueError:
        confidence = None
    marker = _FILTER_SLOT_ROLE_RE.fullmatch(name)
    role = _SEMANTIC_TEXTURE_ROLES[marker.group("role").casefold()] if marker else None
    return name, match.group("resource"), (
        format_name, parse_dhash(fields.get("match_dhash")), confidence), role


def _legacy_texture_role(resource, sections, section_lookup):
    """Compatibility view returning only the constrained legacy role."""
    evidence = _legacy_texture_evidence(resource, sections, section_lookup)
    return evidence[0] if evidence else None


def _collect_structural_slot_role_hints(sections):
    """Collect unambiguous ``ps-tN`` roles from semantic resource markers."""
    observations = {}
    for lines in sections.values():
        for raw in lines:
            line = parse_command_line(raw).text
            if not line:
                continue
            slot = re.match(
                r"^ps-t(?P<slot>\d+)\s*=\s*(?:ref\s+)?(?P<resource>\S+)",
                line, re.I)
            if not slot:
                continue
            role = _semantic_texture_role(slot.group("resource"))
            if role:
                observations.setdefault(int(slot.group("slot")), set()).add(role)
    return {slot: next(iter(roles)) for slot, roles in observations.items()
            if len(roles) == 1}


_collect_slot_role_hints = _collect_structural_slot_role_hints


def _condition_group_is_consistent(group):
    """Return whether one DNF conjunction can be satisfied."""
    equal = {}
    not_equal = set()
    for clause in group:
        key = clause["var"]
        value = clause["value"]
        if clause["negate"]:
            not_equal.add((key, value))
            if equal.get(key) == value:
                return False
        else:
            previous = equal.setdefault(key, value)
            if previous != value or (key, value) in not_equal:
                return False
    return True


def _condition_difference(condition, excluded):
    """Return ``condition AND NOT excluded`` in the parser's DNF form."""
    left = condition or DNF_TRUE
    right = excluded or DNF_TRUE
    result = [group for group in dnf_and(left, dnf_not(right))
              if _condition_group_is_consistent(group)]
    if not result:
        return None
    if any(not group for group in result):
        return []
    return result


_TEXTURE_SOURCE_PRIORITY = {
    "semantic": 30,
    "slot": 20,
    "legacy_slot": 10,
}


def _effective_role_assignments(assignments):
    """Apply semantic, structural-slot, then legacy-slot precedence."""
    priorities = [_TEXTURE_SOURCE_PRIORITY.get(item.get("source"), 0)
                  for item in assignments]
    # There are only a few evidence levels. Select their stronger assignments
    # once, rather than rescan the entire execution history for every item.
    higher_by_priority = {
        priority: [item for item, candidate_priority
                   in zip(assignments, priorities)
                   if candidate_priority > priority]
        for priority in set(priorities)
    }
    result = []
    for item, priority in zip(assignments, priorities):
        higher = higher_by_priority[priority]
        if not higher:
            result.append(item)
            continue
        condition = item.get("cond") or []
        for candidate in higher:
            condition = _condition_difference(
                condition, candidate.get("cond") or [])
            if condition is None:
                break
        if condition is not None:
            result.append({**item, "cond": condition})
    return result


__all__ = [
    "ComponentTextureBinding", "TextureReplacement", "TextureOverrideIndex",
]
