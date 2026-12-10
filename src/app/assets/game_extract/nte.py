"""Neverness To Everness adapter for the shared extraction registry.

NTE Assets are built from the game archives. The game folder, AES key and mappings file are a
per-game source saved with the Asset Folder; there is no game index, so listing characters is
the only discovery step and it is stored in the Asset Folder's index.
"""

import json
from pathlib import Path

from app.assets import index as asset_index, paths
from app.assets.loader.component_metadata import _metadata_paths
from app.settings import game_folders
from core.games.registry import extraction_profile
from . import native, nte_assets, nte_runtime, pipeline, runtime


EXTRACTION = nte_runtime.EXTRACTION
game_source = True
validate_folder = nte_runtime.find_content
capture = native.capture
list_characters = nte_assets.list_characters
build_asset = nte_assets.build_asset


def _asset_type():
    """The Asset type this game's profile maps to (the persisted game-source key)."""
    return extraction_profile(EXTRACTION).asset_type


def index_status(folder):
    return {"state": "unsupported", "meshes": 0}


def remove_index(folder):
    return None


def ensure_index(client, folder, progress, cancel):
    return None


def open_client(folder, work, cancel):
    """A session for the game folder *folder* with the key and mappings saved for this game."""
    source = game_folders.load_game_source(_asset_type())
    return open_source_client(dict(source, path=folder), work, cancel)


def open_source_client(source, work, cancel):
    """A session for an explicit, already validated ``{"path", "key", "mappings"}`` source."""
    return nte_runtime.Client(runtime.ensure_runtime(cancel), source["path"], source["mappings"], source["key"], work, cancel)


def recorded_character(root, record):
    """The character id build_asset recorded in this Asset's metadata, or None."""
    for relative in _metadata_paths(record):
        file = paths.safe_asset_path(root, relative)
        if not file:
            continue
        try:
            source = json.loads(Path(file).read_text(encoding="utf-8-sig")).get("source")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(source, dict) and source.get("game") == EXTRACTION and isinstance(source.get("character"), str):
            return source["character"]
    return None


def _originals(root):
    """Every indexed Asset folder of this game below the Asset Folder *root*."""
    try:
        records = (asset_index.load_index(_asset_type(), root) or {}).get("assets", ())
    except (OSError, ValueError):
        return []
    folders = [paths.safe_asset_dir(root, str(record.get("path", ""))) if isinstance(record, dict) else None for record in records]
    return [Path(folder) for folder in folders if folder]


def build(client, root, record, output, query, progress, cancel, index=None):
    character = recorded_character(root, record)
    if character:
        # The character folder's own packages (sibling outfit folders share its prefix; the trailing slash
        # excludes them); geometry verification picks the mesh, whether or not its name says "skin".
        query = f"Player/{character}/"
    return pipeline.build(client, root, record, output, query, progress, cancel, index, layout=pipeline.NTE_LAYOUT,
                          originals=lambda: _originals(root))
