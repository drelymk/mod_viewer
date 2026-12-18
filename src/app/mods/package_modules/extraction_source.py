"""``asset_link``: characters a package mod replaces and the extracted Assets that prove them.

A character is nominated by a replaced package below a player root (names only
discover candidates). An extracted Asset links to it only by its recorded game
source: the Asset's ``Metadata.json`` ``source`` names a replaced mesh package or
the character itself. Zero or several links are kept visible and never guessed.
"""

import json
import os

from app.assets import folders as asset_folders
from app.assets import index as asset_index
from app.assets import paths as asset_paths
from app.assets.game_extract import backends
from app.assets.loader.component_metadata import _metadata_paths
from core.games.registry import game_profile

from . import register
from .models import CharacterPlan, LinkedAsset, LinkPlan

MAX_METADATA_FILES = 4096
MAX_METADATA_BYTES = 8 * 1024 * 1024
_sources = {}  # (file, mtime_ns, size) -> {"game", "character", "mesh"} or None


def _source_of(file):
    """The recorded ``source`` object of one Metadata.json, memoized by file identity."""
    try:
        info = os.stat(file)
        key = (file, info.st_mtime_ns, info.st_size)
        if key in _sources:
            return _sources[key]
        source = None
        if info.st_size <= MAX_METADATA_BYTES:
            with open(file, "r", encoding="utf-8-sig") as stream:
                data = json.load(stream)
            raw = data.get("source") if isinstance(data, dict) else None
            if isinstance(raw, dict):
                source = {name: raw.get(name) for name in ("game", "character", "mesh")}
        if len(_sources) > 8192:
            _sources.clear()
        _sources[key] = source
        return source
    except (OSError, ValueError, UnicodeError):
        return None


def _extracted_assets(asset_type, extraction):
    """``(LinkedAsset, sources)`` for every enabled registered Asset of the game, bounded."""
    budget = MAX_METADATA_FILES
    for entry in asset_folders.enabled_entries_for_type(asset_folders.load_registry(), asset_type):
        try:
            index = asset_index.load_index(asset_type, entry["path"])
        except (asset_index.AssetIndexError, OSError):
            continue
        for record in (index or {}).get("assets", ()):
            sources = []
            for relative in _metadata_paths(record):
                if budget <= 0:
                    break
                budget -= 1
                file = asset_paths.safe_asset_path(entry["path"], relative)
                source = _source_of(file) if file else None
                if source and source["game"] == extraction:
                    sources.append(source)
            if sources:
                yield LinkedAsset(asset_type, entry["path"], str(record["path"])), sources


def _listed_characters(asset_type):
    """Casefolded character ids the game listed when its enabled Asset Folders were indexed."""
    listed = set()
    for entry in asset_folders.enabled_entries_for_type(asset_folders.load_registry(), asset_type):
        try:
            index = asset_index.load_index(asset_type, entry["path"]) or {}
        except (asset_index.AssetIndexError, OSError):
            continue
        listed.update(item["id"].casefold() for item in index.get("characters") or ()
                      if isinstance(item, dict) and isinstance(item.get("id"), str))
    return listed


def _characters(package_set, roots):
    """``{casefolded id: (id, packages)}`` of the folders below the player roots."""
    found = {}
    for container in package_set.containers:
        if not container.enabled:
            continue
        for package in container.packages:
            for root in roots:
                prefix = root.casefold() + "/"
                if package.casefold().startswith(prefix):
                    rest = package[len(root) + 1:]
                    name = rest.split("/", 1)[0]
                    if "/" in rest and name:
                        found.setdefault(name.casefold(), (name, set()))[1].add(package.casefold())
    return found


@register("asset_link", "extraction_source")
class ExtractionSourceLink:
    def link(self, package_set, game):
        profile = game_profile(game)
        asset_type = profile.asset_type
        backend = backends.require_backend(asset_type)
        roots = backend.package_view.player_roots
        extraction = profile.asset.extraction
        replaced = _characters(package_set, roots)
        assets = list(_extracted_assets(asset_type, extraction))
        plans = []
        for key, (name, packages) in replaced.items():
            matches, mesh_replaced = {}, False
            for linked, sources in assets:
                by_mesh = any(isinstance(item["mesh"], str) and item["mesh"].casefold() in packages for item in sources)
                by_name = any(isinstance(item["character"], str) and item["character"].casefold() == key
                              for item in sources)
                if by_mesh or by_name:
                    matches[(linked.root, linked.path)] = linked
                    mesh_replaced = mesh_replaced or by_mesh
            warnings, linked = (), None
            if len(matches) == 1:
                linked = next(iter(matches.values()))
            elif matches:
                warnings = ({"code": "ambiguous_link", "character": name},)
            else:
                warnings = ({"code": "no_asset", "character": name},)
            plans.append(CharacterPlan(name, mesh_replaced, linked, warnings))
        # When the game's own character list is known (kept in the Asset Folder index), a folder below a
        # player root that it does not list and no Asset names is no character (shared folders sit there too).
        listed = _listed_characters(asset_type)
        if listed:
            plans = [plan for plan in plans if plan.asset is not None or plan.id.casefold() in listed]
        plans.sort(key=lambda plan: (not plan.replaced_mesh, plan.id.casefold()))
        roots = tuple(entry["path"] for entry in
                      asset_folders.enabled_entries_for_type(asset_folders.load_registry(), asset_type))
        return LinkPlan(game, asset_type, package_set, tuple(plans), roots)
