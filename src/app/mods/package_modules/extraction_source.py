"""``asset_link``: characters a package mod replaces and the extracted Assets that prove them.

A character is nominated by a replaced package below a player root (names only
discover candidates). An extracted Asset links to it only by its recorded game
source: the Asset's ``Metadata.json`` ``source`` names a replaced mesh package or
the character itself. Zero or several links are kept visible and never guessed.
A package whose container id proves a different replaced path is relabeled first.
"""

from app.assets import folders as asset_folders
from app.assets import index as asset_index
from app.assets import paths as asset_paths
from app.assets.game_extract import backends
from app.settings import game_folders
from app.assets.loader.component_metadata import _metadata_paths, read_component_source
from core.games.registry import game_profile

from . import register
from .models import CharacterPlan, LinkedAsset, LinkPlan

MAX_METADATA_FILES = 4096


def _asset_folders(asset_type):
    """``[(root, index)]`` of the game's enabled registered Asset Folders; an unreadable index is empty."""
    folders = []
    for entry in asset_folders.enabled_entries_for_type(asset_folders.load_registry(), asset_type):
        try:
            index = asset_index.load_index(asset_type, entry["path"])
        except (asset_index.AssetIndexError, OSError):
            index = None
        folders.append((entry["path"], index or {}))
    return folders


def _extracted_assets(folders, asset_type, extraction):
    """``(LinkedAsset, sources)`` for every Asset of *folders* with a recorded source, bounded."""
    cache = {}
    budget = MAX_METADATA_FILES
    for root, index in folders:
        for record in index.get("assets", ()):
            sources = []
            for relative in _metadata_paths(record):
                if budget <= 0:
                    break
                budget -= 1
                file = asset_paths.safe_asset_path(root, relative)
                source = read_component_source(file, cache) if file else None
                if source and source["game"] == extraction:
                    sources.append(source)
            if sources:
                yield LinkedAsset(asset_type, root, str(record["path"])), sources


def _listed_characters(backend, asset_type):
    """Use the shared game catalog when available, without launching discovery."""
    try:
        folder = game_folders.load_game_folders().get(asset_type)
        if not folder:
            return set()
        rows = backend.preview_characters(folder)
    except (ValueError, OSError):
        return set()
    return {row["id"].casefold() for row in rows}


def _characters(package_set, roots):
    """``{casefolded id: (id, packages)}`` of the folders below the player roots."""
    found = {}
    for container in package_set.containers:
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
        replaced = _characters(package_set, backend.package_view.player_roots)
        folders = _asset_folders(asset_type)
        assets = list(_extracted_assets(folders, asset_type, profile.asset.extraction))
        # A shared material or texture may live outside every character folder.
        packages_in_mod = {path.casefold() for item in package_set.containers for path in item.packages}
        for _, sources in assets:
            for source in sources:
                name = source["character"]
                if isinstance(name, str) and name and not packages_in_mod.isdisjoint(source["dependencies"]):
                    replaced.setdefault(name.casefold(), (name, set()))
        # When the game's own character list is known, a folder below a
        # player root that it does not list and no Asset names is no character (shared folders sit there too).
        listed = _listed_characters(backend, asset_type)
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
            if listed and not matches and key not in listed:
                continue
            warnings, linked = (), None
            if len(matches) == 1:
                linked = next(iter(matches.values()))
            elif matches:
                warnings = ({"code": "ambiguous_link", "character": name},)
            else:
                warnings = ({"code": "no_asset", "character": name},)
            plans.append(CharacterPlan(name, mesh_replaced, linked, warnings))
        plans.sort(key=lambda plan: (not plan.replaced_mesh, plan.id.casefold()))
        return LinkPlan(game, asset_type, package_set, tuple(plans), tuple(root for root, _index in folders))
