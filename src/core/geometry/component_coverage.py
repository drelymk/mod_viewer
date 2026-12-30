"""Authored geometry ownership extracted independently from render draws."""

from dataclasses import dataclass
import re

from .identity import normalize_geometry_hash
from ..ini.command_phases import parse_command_line
from ..ini.parser import (_reachable_execution_sections,
                          _scan_sections_for_draws)


@dataclass(frozen=True, slots=True)
class ComponentCoverageKey:
    """The smallest identity needed to compare authored and Asset ranges."""

    geometry_hash: str
    first_index: int | None = None
    index_count: int | None = None

    def __post_init__(self):
        normalized = normalize_geometry_hash(self.geometry_hash)
        if normalized is None:
            raise ValueError("Component coverage requires a valid geometry hash.")
        object.__setattr__(self, "geometry_hash", normalized)


@dataclass(frozen=True, slots=True)
class AuthoredComponentOverride:
    """One authored TextureOverride component identity claim."""

    geometry_hash: str
    first_index: int | None
    index_count: int | None
    ini: str
    section: str
    asset_identity_evidence: bool = True
    handling_skip: bool = False

    @property
    def key(self):
        return ComponentCoverageKey(
            self.geometry_hash, self.first_index, self.index_count)


_HASH_RE = re.compile(r"^hash\s*=\s*(\S+)$", re.I)
_FIRST_RE = re.compile(r"^match_first_index\s*=\s*(\d+)$", re.I)
_COUNT_RE = re.compile(r"^match_index_count\s*=\s*(\d+)$", re.I)
_IB_RE = re.compile(
    r"^ib\s*=\s*(?:(?:copy(?:\s+(?:ref|reference))?|ref(?:erence)?)\s+)?"
    r"(?P<resource>\S+)", re.I)
_DRAW_INDEXED_RE = re.compile(r"^drawindexed\s*=\s*\S+", re.I)
_SKIP_RE = re.compile(r"^handling\s*=\s*skip$", re.I)
_AUXILIARY_RE = re.compile(
    r"^(?:draw|vb\d+|override_vertex_count|override_byte_stride)\s*=\s*\S+",
    re.I,
)


def collect_component_overrides(sections, ini_path, *, section_info=None):
    """Return geometry ownership declared by TextureOverride sections.

    Geometry ownership and explicit suppression claim component coverage.
    Texture-only hooks leave the original geometry eligible for filling.
    Auxiliary buffer/compute hashes do not establish component identity.
    Follow the normal scanner's command-list closure for nested declarations.
    """
    sections = sections or {}
    section_lookup = {str(name).casefold(): name for name in sections}
    scanned = (section_info if section_info is not None
               else _scan_sections_for_draws(sections))
    result = []
    for section in sections:
        if not str(section).casefold().startswith("textureoverride"):
            continue
        scope_sections = _reachable_execution_sections(
            sections, section, section_lookup)
        scope_lines = [raw for name in scope_sections
                       for raw in sections[name]]
        hashes = []
        explicit_asset_identity = False
        auxiliary_geometry = False
        handling_skip = False
        missing_ib = False
        resolved_ib = False
        last_first_index = None
        last_index_count = None
        for raw in scope_lines:
            line = parse_command_line(raw).text
            if not line:
                continue
            match = _HASH_RE.match(line)
            if match:
                geometry_hash = normalize_geometry_hash(match.group(1))
                if geometry_hash:
                    hashes.append(geometry_hash)
                continue
            match = _FIRST_RE.match(line)
            if match:
                last_first_index = int(match.group(1))
                continue
            match = _COUNT_RE.match(line)
            if match:
                last_index_count = int(match.group(1))
                continue
            ib = _IB_RE.match(line)
            if ib:
                resource = ib.group("resource")
                if (resource.casefold().startswith("resource")
                        and "\\" not in resource
                        and resource.casefold() not in section_lookup):
                    missing_ib = True
                elif resource.casefold() != "null":
                    resolved_ib = True
            if _DRAW_INDEXED_RE.match(line):
                explicit_asset_identity = True
            if _AUXILIARY_RE.match(line):
                auxiliary_geometry = True
            if _SKIP_RE.match(line):
                handling_skip = True
        # A missing local resource cannot supply an index buffer. Do not
        # let its override claim coverage through the hash-only fallback.
        if missing_ib and not resolved_ib and not handling_skip:
            continue
        explicit_asset_identity |= resolved_ib
        info = scanned.get(section, {})
        texture_only = bool(
            info.get("diffuse_history_at_end") or info.get("aux_maps_at_end")
            or info.get("slot_textures_at_end")
            # Reuse supported check evidence before the scanner's implicit
            # compatibility path can hide texture_checks_at_end. Unknown
            # external execution and local helper definitions retain its rules.
            or (info.get("_texture_checks_seen")
                and not info.get("_texture_checks_unknown")))
        # Even an explicit null IB is a geometry operation, not a texture hook.
        texture_only = texture_only and not info.get("index_binding_history")
        component_identity = explicit_asset_identity or (
            not auxiliary_geometry and (handling_skip or not texture_only))
        draw_matches = [
            item.geometry_match
            for item in info.get("draws", ())
            if item.geometry_match is not None
        ]
        end_match = info.get("geometry_match_at_end")
        if end_match is not None and end_match.first_index is not None:
            # A few generated INIs place match_first_index after their
            # drawindexed line. The scanner records the draw's state before
            # that assignment; the section's final match is the authoritative
            # range for the coverage declaration in that shape.
            draw_matches = [
                match for match in draw_matches
                if not (match.hash == end_match.hash
                        and match.first_index is None)
            ]

        declarations = []
        seen_declarations = set()
        for match in draw_matches:
            key = (match.hash, match.first_index, match.index_count)
            if key in seen_declarations:
                continue
            seen_declarations.add(key)
            declarations.append((match.hash, match.first_index,
                                 match.index_count, True))

        if end_match is not None:
            key = (end_match.hash, end_match.first_index,
                   end_match.index_count)
            if key not in seen_declarations:
                declarations.append((
                    end_match.hash, end_match.first_index,
                    end_match.index_count,
                    component_identity))
                seen_declarations.add(key)

        fallback_first = (end_match.first_index if end_match is not None
                          else last_first_index)
        fallback_count = (end_match.index_count if end_match is not None
                          else last_index_count)
        for geometry_hash in dict.fromkeys(hashes):
            if any(item[0] == geometry_hash for item in declarations):
                continue
            declarations.append((
                geometry_hash, fallback_first, fallback_count,
                component_identity))

        for geometry_hash, first_index, index_count, item_identity in declarations:
            result.append(AuthoredComponentOverride(
                geometry_hash=geometry_hash,
                first_index=first_index,
                index_count=index_count,
                ini=ini_path,
                section=str(section),
                asset_identity_evidence=item_identity,
                handling_skip=handling_skip,
            ))
    return tuple(result)


__all__ = [
    "AuthoredComponentOverride", "ComponentCoverageKey",
    "collect_component_overrides",
]
