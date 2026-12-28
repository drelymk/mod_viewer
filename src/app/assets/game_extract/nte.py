"""Neverness To Everness adapter for the shared extraction registry.

NTE Assets are built from the game archives. The game folder, AES key and mappings file are a
per-game source saved with the Asset Folder. Character discovery is shared per installation.
"""

from dataclasses import dataclass
from pathlib import Path
import shutil

from app.assets import index as asset_index
from app.settings import game_folders
from core.games.registry import extraction_profile
from . import archive_assets, archive_index, archive_runtime, native, nte_assets, nte_layout, nte_runtime, pipeline, runtime, skin_reuse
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


@dataclass(frozen=True)
class _CharacterSpec:
    character_roots: tuple = nte_assets.PLAYER_ROOTS
    character_meshes: str = "{character}"
    selective_mount_base_folders: tuple = ()

    @staticmethod
    def folder(template, character):
        return template.format(character=character)


class _Catalog(archive_index.CharacterCatalog):
    spec = _CharacterSpec()
    asset_type = _asset_type()
    validate_folder = staticmethod(validate_folder)

    def installation(self, folder):
        root = self.validate_folder(folder)
        archives = {}
        for directory in nte_runtime.PATHS["archive_dirs"]:
            archives.update(archive_runtime.archive_inventory(root, root / directory, False))
        return root, archives

    def open_source_client(self, source, work, cancel):
        return open_source_client(source, work, cancel)

    def list_characters(self, client, cancel):
        return list_characters(client, cancel)


_catalog = _Catalog()
index_status = _catalog.index_status
remove_index = _catalog.remove_index
indexed_characters = _catalog.indexed_characters
cached_characters = _catalog.cached_characters
rebuild_characters = _catalog.rebuild_characters


def preview_characters(folder):
    for relative in (*nte_runtime.PATHS["content_candidates"], ""):
        rows = _catalog.preview_characters(Path(folder) / relative)
        if rows:
            return rows
    return []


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
    return archive_assets.recorded_character(root, record, EXTRACTION)


def build(client, root, record, output, query, progress, cancel, index=None):
    character = recorded_character(root, record)
    if character:
        # The character folder's own packages (sibling outfit folders share its prefix; the trailing slash
        # excludes them); geometry verification picks the mesh, whether or not its name says "skin".
        query = f"Player/{character}/"
    return pipeline.build(client, root, record, output, query, progress, cancel, index, layout=nte_layout.LAYOUT,
                          originals=lambda: skin_reuse.indexed_assets(root, EXTRACTION))


class _PackageView(archive_runtime.PackageView):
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


package_view = _PackageView(EXTRACTION, nte_assets, nte_assets.PLAYER_ROOTS)
