"""Neverness To Everness adapter for the shared extraction registry.

NTE Assets are built from the game archives. The game folder, AES key and mappings file are a
per-game source saved with the Asset Folder; there is no game index, so listing characters is
the only discovery step and it is stored in the Asset Folder's index.
"""

import hashlib
import json
from pathlib import Path
import shutil

from app.assets import index as asset_index
from app.assets import paths
from app.assets.loader.component_metadata import _metadata_paths
from app.settings import game_folders
from core.games.registry import extraction_profile
from . import native, nte_assets, nte_layout, nte_runtime, pipeline, runtime, skin_reuse
from .runtime import ExtractionCancelled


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


def build(client, root, record, output, query, progress, cancel, index=None):
    character = recorded_character(root, record)
    if character:
        # The character folder's own packages (sibling outfit folders share its prefix; the trailing slash
        # excludes them); geometry verification picks the mesh, whether or not its name says "skin".
        query = f"Player/{character}/"
    return pipeline.build(client, root, record, output, query, progress, cancel, index, layout=nte_layout.LAYOUT,
                          originals=lambda: skin_reuse.indexed_assets(root, EXTRACTION))


class _PackageView:
    """View-only builds of mod containers laid over the game archives (see ``app.mods.package_modules``)."""

    player_roots = nte_assets.PLAYER_ROOTS

    @staticmethod
    def direct(client, plan, character, job):
        from .nte_direct import preview
        return preview(client, plan, character, job)

    @staticmethod
    def direct_current(rig):
        from .nte_direct_rig import libraries_current
        return libraries_current(rig)

    @staticmethod
    def signature(source, cancel):
        """What the base archives and the helper are, so a cached build never outlives an update."""
        content = nte_runtime.find_content(source["path"])
        archives = []
        for folder in nte_runtime.PATHS["archive_dirs"]:
            directory = content / folder
            if directory.is_dir():
                for file in sorted(directory.iterdir()):
                    if file.is_file():
                        info = file.stat()
                        archives.append([folder, file.name, info.st_size, info.st_mtime_ns])
        manifest = runtime.ensure_runtime(cancel).parent / "runtime.json"
        return {"archives": archives, "helper": hashlib.sha256(manifest.read_bytes()).hexdigest()}

    @staticmethod
    def open_client(source, containers, work, cancel):
        """A helper session with the mod *containers* (absolute ``.utoc`` paths) mounted above the base game."""
        return nte_runtime.Client(runtime.ensure_runtime(cancel), source["path"], source["mappings"], source["key"],
                                  work, cancel, overlay=containers)

    @staticmethod
    def build(client, character, assets_root, originals_roots, cancel, progress):
        """Build *character* into ``assets_root/<character>``; returns ``(warning rows, original root)``.

        With an extracted original (an Asset of *originals_roots*, tried in order) the rig plays that
        original's clips and physics; without one, or when the rig cannot be proven, the model stays static
        (``original root`` is None)."""
        assets_root = Path(assets_root)
        asset_dir = assets_root / character
        build_asset(client, character, asset_dir, cancel)
        candidates = [(root, assets) for root in originals_roots
                      if (assets := skin_reuse.indexed_assets(root, EXTRACTION))]
        if not candidates:
            return [], None
        index = asset_index.build_index(_asset_type(), str(assets_root))
        record = asset_index.find_asset_by_path(index, character)
        if record is None:
            return [{"code": "rig_error", "character": character, "message": "The built character could not be indexed."}], None
        first_error = None
        stage = assets_root.parent / "rig-stage"
        for root, assets in candidates:
            try:
                pipeline.build(client, str(assets_root), record, stage, f"Player/{character}/", progress, cancel,
                               layout=nte_layout.LAYOUT, originals=lambda assets=assets: assets,
                               originals_root=root, always_reuse=True)
                for item in sorted(stage.iterdir()):
                    shutil.move(str(item), str(asset_dir / item.name))
                return [], root
            except ExtractionCancelled:
                raise
            except (ValueError, OSError, KeyError, TypeError) as error:
                first_error = first_error or (str(error) if isinstance(error, ValueError) else "The rig could not be built.")
            finally:
                shutil.rmtree(stage, ignore_errors=True)
        return [{"code": "rig_error", "character": character, "message": first_error}], None


package_view = _PackageView()
