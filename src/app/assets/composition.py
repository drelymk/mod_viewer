"""Plan explicit, session-only filling of missing original Asset parts."""

from dataclasses import dataclass
import os

from core.geometry.component_coverage import (
    AuthoredComponentOverride, ComponentCoverageKey,
    collect_component_overrides,
)
from core.materials.game_profile import collect_game_evidence, resolve_game_detection
from core.games.registry import asset_type_for_game, asset_types
from core.ini.sections import ResourceTable, extract_resources
from core.textures.pipeline import texture_key

from . import folders as asset_folders
from . import index as asset_index
from .loader.models import AssetTexture


@dataclass(frozen=True, slots=True)
class AssetCoveragePart:
    """One metadata-only original Asset geometry range."""

    asset_type: str
    root: str
    asset_path: str
    geometry_hash: str
    first_index: int | None
    index_count: int | None
    component_name: str | None = None
    classification: str | None = None
    component_ordinal: int | None = None
    metadata: str | None = None

    @property
    def key(self):
        return ComponentCoverageKey(
            self.geometry_hash, self.first_index, self.index_count)

    def to_dict(self):
        return {
            "geometry_hash": self.geometry_hash,
            "first_index": self.first_index,
            "index_count": self.index_count,
            "component_name": self.component_name,
            "classification": self.classification,
            "component_ordinal": self.component_ordinal,
            "metadata": self.metadata,
        }


@dataclass(frozen=True, slots=True)
class AssetTextureHook:
    """A texture-only mod hook's authored diffuse for one hash/range."""

    geometry_hash: str
    first_index: int | None
    filename: str


@dataclass(frozen=True, slots=True)
class AssetFillPlan:
    """Decision output kept separate from the expensive Asset load."""

    status: str
    asset_type: str | None = None
    root: str | None = None
    asset: dict | None = None
    asset_parts: tuple[AssetCoveragePart, ...] = ()
    covered_parts: tuple[AssetCoveragePart, ...] = ()
    missing_parts: tuple[AssetCoveragePart, ...] = ()
    evidence: tuple[AuthoredComponentOverride, ...] = ()
    index_status: str = "not_configured"
    texture_hooks: tuple[AssetTextureHook, ...] = ()

    def to_dict(self):
        asset = None
        if self.asset is not None:
            asset = {"type": self.asset_type, "path": self.asset.get("path")}
        return {
            "status": self.status,
            "asset": asset,
            "coverage": {
                "asset_parts": len(self.asset_parts),
                "handled_parts": len(self.covered_parts),
                "missing_parts": len(self.missing_parts),
            },
            "index_status": self.index_status,
        }


def _asset_parts(asset_type, root, asset):
    result = []
    for geometry in asset.get("geometry", ()):
        if not isinstance(geometry, dict):
            continue
        geometry_hash = geometry.get("hash")
        if not geometry_hash:
            continue
        ranges = geometry.get("ranges")
        if not isinstance(ranges, list) or not ranges:
            ranges = [{}]
        for item in ranges:
            if not isinstance(item, dict):
                continue
            result.append(AssetCoveragePart(
                asset_type=asset_type,
                root=root,
                asset_path=asset.get("path", ""),
                geometry_hash=geometry_hash,
                first_index=item.get("firstIndex"),
                index_count=item.get("indexCount"),
                component_name=geometry.get("componentName"),
                classification=item.get("classification"),
                component_ordinal=item.get(
                    "componentOrdinal", geometry.get("componentOrdinal")),
                metadata=geometry.get("metadata"),
            ))
    return tuple(result)


def _range_matches(part, geometry_hash, first_index, hash_range_count):
    if part.geometry_hash != geometry_hash:
        return False
    if hash_range_count <= 1:
        return True
    if first_index is None:
        # A hash-only override is intentionally conservative, including when
        # it also contains a count but no match_first_index.
        return True
    # The range start is the stable component identity. Authored
    # match_index_count values can differ from the indexed count after a mod
    # changes the draw while retaining the same original range.
    return part.first_index == first_index


def _part_is_covered(part, override, hash_range_count):
    if not (override.asset_identity_evidence or override.handling_skip):
        return False
    return _range_matches(
        part, override.geometry_hash, override.first_index, hash_range_count)


def _coverage_for_asset(parts, evidence):
    range_counts = {}
    for part in parts:
        range_counts[part.geometry_hash] = (
            range_counts.get(part.geometry_hash, 0) + 1)
    covered = tuple(
        part for part in parts
        if any(_part_is_covered(
            part, item, range_counts.get(part.geometry_hash, 0))
            for item in evidence))
    covered_keys = {part.key for part in covered}
    missing = tuple(part for part in parts if part.key not in covered_keys)
    return covered, missing


def _enabled_asset_entries(asset_type, asset_entries):
    if asset_type is not None:
        return asset_folders.enabled_entries_for_type(
            asset_entries, asset_type)
    return [
        entry
        for candidate_type in asset_types()
        for entry in asset_folders.enabled_entries_for_type(
            asset_entries, candidate_type)
    ]


def _candidate_assets(asset_type, evidence, asset_entries):
    """Return the Asset identities with the strongest authored support.

    A mod can contain auxiliary vertex-buffer hashes and optional components
    from a related variant. Those hashes must not veto the Asset supported by
    the main indexed geometry. When game detection is unknown, all enabled
    Asset types are searched and the same equal-support ambiguity rule applies.
    """
    candidates = {}
    support = {}
    entries = _enabled_asset_entries(asset_type, asset_entries)
    indexes = []
    for entry in entries:
        try:
            index = asset_index.load_index(entry["type"], entry["path"])
        except asset_index.AssetIndexError:
            continue
        if index:
            indexes.append((entry, index))

    unique_evidence = {}
    for item in evidence:
        if item.asset_identity_evidence:
            unique_evidence.setdefault(item.geometry_hash, item)
    for item in unique_evidence.values():
        matches = {}
        for entry, index in indexes:
            for lookup in asset_index.lookup_geometry(index, item.geometry_hash):
                try:
                    asset = index["assets"][lookup["asset"]]
                except (KeyError, IndexError, TypeError):
                    continue
                identity = (entry["type"], entry["path"], asset.get("path"))
                matches[identity] = (entry["path"], index, asset)
        if not matches:
            continue
        for identity, value in matches.items():
            candidates[identity] = value
            support[identity] = support.get(identity, 0) + 1
    if not support:
        return (), candidates
    best_score = max(support.values())
    best = [identity for identity, score in support.items()
            if score == best_score]
    return tuple(sorted(best, key=lambda value: (
        value[1].casefold(), value[1], value[2].casefold(), value[2]))), candidates


def _mod_sections(context):
    return [(record.path, record.sections) for record in context.ini.records]


def plan_missing_asset_parts(context):
    """Resolve one Asset and subtract all authored component coverage."""
    sections_by_ini = _mod_sections(context)
    game_evidence = []
    runtime_evidence = []
    texture_api_evidence = []
    authored = []
    hooks = []
    for ini_path, sections in sections_by_ini:
        resources = extract_resources(sections)
        game, runtime, texture_api = collect_game_evidence(sections, resources)
        game_evidence.extend(game)
        runtime_evidence.extend(runtime)
        texture_api_evidence.extend(texture_api)
        table = ResourceTable.normalize(resources)
        for item in collect_component_overrides(sections, ini_path):
            authored.append(item)
            filename = (table.get_ci(item.diffuse_resource).get("filename")
                        if item.diffuse_resource else None)
            if filename:
                hooks.append(AssetTextureHook(
                    item.geometry_hash, item.first_index, filename))
    detection = resolve_game_detection(
        game_evidence, runtime_evidence, texture_api_evidence)
    asset_type = asset_type_for_game(detection)

    roots = _enabled_asset_entries(asset_type, context.asset_folders)
    if not roots:
        return AssetFillPlan(
            "asset_not_found", asset_type=asset_type,
            evidence=tuple(authored), index_status="not_configured")
    identities, candidates = _candidate_assets(
        asset_type, authored, context.asset_folders)
    if not identities:
        return AssetFillPlan(
            "asset_not_found", asset_type=asset_type,
            evidence=tuple(authored), index_status="ready")
    if len(identities) != 1:
        return AssetFillPlan(
            "asset_ambiguous", asset_type=asset_type,
            evidence=tuple(authored), index_status="ready")

    identity = identities[0]
    root, _index, asset = candidates[identity]
    resolved_asset_type = identity[0]
    parts = _asset_parts(resolved_asset_type, root, asset)
    covered, missing = _coverage_for_asset(parts, authored)
    status = "nothing_missing" if not missing else "ready"
    return AssetFillPlan(
        status=status, asset_type=resolved_asset_type, root=root, asset=asset,
        asset_parts=parts, covered_parts=covered, missing_parts=missing,
        evidence=tuple(authored), index_status="ready",
        texture_hooks=tuple(hooks))


def apply_texture_hooks(parts, plan, source, texture_source):
    """Bind each restored part to the diffuse its texture-only mod hook names.

    A hook claims no geometry, so the original part is restored; the mod still
    authored its texture. Only a unique existing mod file applies: distinct
    files for one part are ambiguous and leave the Asset's own texture.
    """
    if not plan.texture_hooks or source is None or texture_source is None:
        return 0
    range_counts = {}
    for item in plan.asset_parts:
        range_counts[item.geometry_hash] = (
            range_counts.get(item.geometry_hash, 0) + 1)
    applied = 0
    for part in parts:
        paths = {}
        for hook in plan.texture_hooks:
            if not _range_matches(
                    part, hook.geometry_hash, hook.first_index,
                    range_counts.get(part.geometry_hash, 0)):
                continue
            path = source.resolve_resource(hook.filename)
            if path and source.is_file(path):
                paths.setdefault(os.path.normcase(str(path)), path)
        if len(paths) != 1:
            continue
        path = next(iter(paths.values()))
        relative = source.logical_path(path)
        uri = texture_source(path, "diffuse")
        if not uri:
            continue
        part.textures["diffuse"] = AssetTexture(
            "diffuse", relative, texture_key(relative, "diffuse"),
            os.path.splitext(os.path.basename(relative))[0], "mod", uri)
        applied += 1
    return applied


__all__ = [
    "AssetCoveragePart", "AssetFillPlan", "AssetTextureHook",
    "apply_texture_hooks", "plan_missing_asset_parts",
]
