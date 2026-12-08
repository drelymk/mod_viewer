"""Bridge orchestration for Mod and Asset Folder registries."""

import os
from pathlib import Path
import shutil
import tempfile
import threading

from app.assets import catalog as asset_catalog
from app.assets import folders as asset_folders
from app.assets import index as asset_index
from app.assets import extraction
from app.assets.game_extract import backends
from app.assets.paths import relative_asset_path
from app.settings import config, game_folders, mod_folders, viewer_preferences


def _open_folder(folder_path, authorize):
    """Open an authorized directory through the native Windows shell."""
    try:
        if not isinstance(folder_path, str) or not os.path.isabs(folder_path):
            raise ValueError("Folder path must be absolute.")
        folder = authorize(folder_path)
        if not os.path.isdir(folder):
            raise ValueError("Folder not found or is not a directory.")
        startfile = getattr(os, "startfile", None)
        if startfile is None:
            raise OSError("Opening folders in Explorer requires Windows.")
        startfile(folder, "explore")
    except (OSError, ValueError) as error:
        return {"error": str(error)}
    return {"ok": True}


class ModFolderRegistry:
    def __init__(self, access):
        self._access = access

    @staticmethod
    def _folder_entries(entries):
        return [{**entry, "exists": os.path.isdir(entry["path"])}
                for entry in entries]

    def get_mod_folders(self):
        try:
            entries = mod_folders.load_registry()
        except mod_folders.ModFolderError as error:
            return {"folders": [], "error": str(error)}
        self._access.refresh_mod_roots(entries)
        return {"folders": self._folder_entries(entries)}

    def open_folder(self, folder_path):
        return _open_folder(folder_path, self._access.mod_folder)

    def get_viewer_preferences(self):
        try:
            return {"value": viewer_preferences.load_preferences()}
        except ValueError as error:
            return {"error": str(error), "value": {}}

    def set_viewer_preferences(self, changes):
        try:
            return {"value": viewer_preferences.save_preferences(changes)}
        except ValueError as error:
            return {"error": str(error)}

    def add_mod_folder(self, name, folder_path):
        folder_path = mod_folders.normalize_path(folder_path)
        if not self._access.was_picker_selected(folder_path):
            return {
                "error": "Choose the Mod Folder through the native folder picker first."
            }
        try:
            entries = mod_folders.add_folder(name, folder_path)
        except mod_folders.ModFolderError as error:
            return {"error": str(error)}
        self._access.refresh_mod_roots(entries)
        return {"folders": self._folder_entries(entries)}

    def edit_mod_folder(self, original_path, name, folder_path):
        original_path = mod_folders.normalize_path(original_path)
        folder_path = mod_folders.normalize_path(folder_path)
        try:
            entries = mod_folders.load_registry()
            if not any(item["path"] == original_path for item in entries):
                raise mod_folders.ModFolderError(
                    "That Mod Folder is not registered.")
            if (folder_path != original_path and
                    not self._access.was_picker_selected(folder_path)):
                raise mod_folders.ModFolderError(
                    "Choose the new Mod Folder through the native folder picker first.")
            entries = mod_folders.edit_folder(original_path, name, folder_path)
        except mod_folders.ModFolderError as error:
            return {"error": str(error)}
        self._access.refresh_mod_roots(entries)
        return {"folders": self._folder_entries(entries)}

    def delete_mod_folder(self, folder_path):
        try:
            entries = mod_folders.delete_folder(folder_path)
        except mod_folders.ModFolderError as error:
            return {"error": str(error)}
        self._access.refresh_mod_roots(entries)
        return {"folders": self._folder_entries(entries)}

    def list_subfolders(self, folder_path):
        requested = mod_folders.normalize_path(folder_path)
        try:
            entries = mod_folders.load_registry()
            roots = [entry["path"] for entry in entries
                     if mod_folders.is_within(requested, entry["path"])]
            if not roots:
                raise PermissionError(
                    "That folder is not inside a registered Mod Folder.")
            # The narrowest matching root is the most precise boundary when
            # registered roots are nested.
            root = max(roots, key=len)
            return {"folders": mod_folders.list_subfolders(requested, root)}
        except PermissionError as error:
            return {"error": str(error)}
        except mod_folders.ModFolderError as error:
            return {"error": str(error)}


class AssetFolderRegistry:
    def __init__(self, access, on_changed=None, rig_extraction=None):
        self._access = access
        self._on_changed = on_changed
        self._rig_extraction = rig_extraction

    @staticmethod
    def _game_backend(asset_type):
        """The adapter of a game-source Asset type (its folder, key and mappings come from Settings), or None."""
        backend = backends.backend_for(asset_type)
        return backend if backend is not None and getattr(backend, "game_source", False) else None

    @staticmethod
    def _list_characters(backend, source):
        """Read the character list through a temporary session; the session and its files never outlive the call."""
        work = Path(tempfile.mkdtemp(prefix="mod-viewer-game-"))
        client = None
        try:
            cancel = threading.Event()
            client = backend.open_source_client(source, work, cancel)
            return backend.list_characters(client, cancel)
        finally:
            if client is not None:
                client.close()
            shutil.rmtree(work, ignore_errors=True)

    def _listed_source(self, backend, asset_type, game):
        """Validate a submitted game form and read its character list (outside any config transaction)."""
        if not isinstance(game, dict):
            raise ValueError("Choose the game folder, mappings file and AES key first.")
        source = self._rig_extraction.resolve_source(
            asset_type, game.get("folder"), game.get("mappings"), game.get("key"))
        return source, self._list_characters(backend, source)

    def _indexed_characters(self, entry):
        index = asset_index.load_index(entry["type"], entry["path"])
        return list(index.get("characters") or []) if index else []

    def list_game_characters(self, folder_path):
        requested = asset_folders.normalize_path(folder_path)
        try:
            entries = asset_folders.load_registry()
            roots = [entry for entry in entries
                     if asset_folders.is_within(requested, entry["path"])]
            if not roots:
                raise PermissionError("That folder is not inside a registered Asset Folder.")
            entry = max(roots, key=lambda item: len(item["path"]))
            backend = self._game_backend(entry["type"])
            if backend is None:
                raise ValueError("This Asset Folder has no game characters.")
            index = asset_index.load_index(entry["type"], entry["path"])
            characters = list(index.get("characters") or []) if index else []
            selected = None
            relative = relative_asset_path(entry["path"], requested)
            record = asset_index.find_asset_by_path(index, relative) if relative and relative != "." else None
            if record is not None:
                selected = backend.recorded_character(entry["path"], record)
            return {"characters": characters, "selected": selected}
        except PermissionError as error:
            return {"error": str(error)}
        except (asset_folders.AssetFolderError, asset_index.AssetIndexError, ValueError) as error:
            return {"error": str(error)}

    def open_folder(self, folder_path):
        return _open_folder(folder_path, self._access.asset_folder)

    def extract_asset(self, folder_path, name, dump_path, original_path=None):
        if not self._access.was_picker_selected(dump_path):
            return {"error": "Choose the dump through the native folder picker first."}
        try:
            result = extraction.extract_asset(
                folder_path, name, dump_path, original_path)
        except (OSError, ValueError) as error:
            return {"error": str(error)}
        self._changed(result["entries"])
        return {"folders": self._asset_folder_entries(result["entries"]),
                "path": result["path"], "warnings": result["warnings"],
                "extraction": result["extraction"]}

    @staticmethod
    def _asset_folder_entries(entries):
        result = []
        for entry in entries:
            item = {**entry, "exists": os.path.isdir(entry["path"])}
            item["index"] = asset_index.index_status(
                entry["type"], entry["path"])
            result.append(item)
        return result

    def _changed(self, entries, *, grant=None):
        self._access.refresh_asset_roots(entries)
        if grant is not None:
            self._access.grant_asset_folder(grant)
        if self._on_changed is not None:
            self._on_changed()

    def get_asset_folders(self):
        try:
            entries = asset_folders.load_registry()
        except asset_folders.AssetFolderError as error:
            return {"folders": [], "error": str(error)}
        self._access.refresh_asset_roots(entries)
        return {"folders": self._asset_folder_entries(entries)}

    def add_asset_folder(self, asset_type, folder_path, game=None):
        folder_path = asset_folders.normalize_path(folder_path)
        if not self._access.was_picker_selected(folder_path):
            return {
                "error": "Choose the Asset Folder through the native folder picker first."
            }
        backend = self._game_backend(asset_type)
        try:
            extra, source = {}, None
            if backend is not None:
                source, characters = self._listed_source(backend, asset_type, game)
                extra = dict(characters=characters, allow_empty=True)
            # The registry/index and the game source commit together; the game was read above.
            with config.transaction():
                entries = asset_catalog.add(asset_type, folder_path, **extra)
                if source is not None:
                    game_folders.save_game_source(asset_type, source["path"], source["key"], source["mappings"])
        except (asset_catalog.AssetCatalogError, OSError, ValueError) as error:
            return {"error": str(error)}
        self._changed(entries, grant=folder_path)
        return {"folders": self._asset_folder_entries(entries)}

    def edit_asset_folder(self, original_path, asset_type, folder_path, game=None):
        original_path = asset_folders.normalize_path(original_path)
        folder_path = asset_folders.normalize_path(folder_path)
        if (folder_path != original_path and
                not self._access.was_picker_selected(folder_path)):
            return {
                "error": "Choose the new Asset Folder through the native folder picker first."
            }
        backend = self._game_backend(asset_type)
        try:
            extra, source = {}, None
            if backend is not None:
                source, characters = self._listed_source(backend, asset_type, game)
                extra = dict(characters=characters, allow_empty=True)
            # The registry/index and the game source commit together; the game was read above.
            with config.transaction():
                entries = asset_catalog.edit(original_path, asset_type, folder_path, **extra)
                if source is not None:
                    game_folders.save_game_source(asset_type, source["path"], source["key"], source["mappings"])
        except (asset_catalog.AssetCatalogError, OSError, ValueError) as error:
            return {"error": str(error)}
        self._changed(entries, grant=folder_path)
        return {"folders": self._asset_folder_entries(entries)}

    def extract_game_asset(self, folder_path, name, character_id, original_path=None):
        """Build one character Asset from the game source; the build runs before the config transaction."""
        stage, committed, warnings = None, False, []
        try:
            _, entry, _, _ = extraction._target(folder_path, name, original_path)
            backend = self._game_backend(entry["type"])
            if backend is None:
                raise ValueError("This Asset Folder has no game characters.")
            if not isinstance(character_id, str) or not any(
                    item.get("id") == character_id for item in self._indexed_characters(entry)):
                raise ValueError("Choose a character from the game list.")
            source = self._rig_extraction.saved_source_values(entry["type"])
            stage = Path(tempfile.mkdtemp(prefix=".asset-extract-", dir=entry["path"]))
            work, payload = stage / "work", stage / "payload"
            work.mkdir()
            cancel = threading.Event()
            client = backend.open_source_client(source, work, cancel)
            try:
                report = backend.build_asset(client, character_id, payload, cancel)
            finally:
                client.close()
            with config.transaction():
                entries, entry, destination, original = extraction._target(folder_path, name, original_path)
                warnings.extend(extraction.install_staged(entry, destination, original, payload, stage))
            committed = True
        except (OSError, ValueError) as error:
            return {"error": str(error)}
        finally:
            if stage is not None:
                extraction.discard_stage(stage, committed, warnings)
        self._changed(entries)
        return {"folders": self._asset_folder_entries(entries), "path": str(destination), "warnings": warnings,
                "extraction": {"components": report["components"], "parts": len(report["meshes"]),
                               "partial": False, "skipped": len(report["skipped_sections"]),
                               "unproven_candidates": 0}}

    def delete_asset_folder(self, folder_path):
        folder_path = asset_folders.normalize_path(folder_path)
        try:
            entries = asset_catalog.delete(folder_path)
        except asset_catalog.AssetCatalogError as error:
            return {"error": str(error)}
        self._changed(entries)
        return {"folders": self._asset_folder_entries(entries)}

    def set_asset_folder_enabled(self, folder_path, enabled):
        folder_path = asset_folders.normalize_path(folder_path)
        try:
            entries = asset_catalog.set_enabled(folder_path, enabled)
        except asset_catalog.AssetCatalogError as error:
            return {"error": str(error)}
        self._changed(entries)
        return {"folders": self._asset_folder_entries(entries)}

    def rebuild_asset_index(self, folder_path):
        folder_path = asset_folders.normalize_path(folder_path)
        try:
            entry = next((item for item in asset_folders.load_registry()
                          if item["path"] == folder_path), None)
            backend = self._game_backend(entry["type"]) if entry else None
            extra = {}
            if backend is not None:
                # Re-read the game's character list from the saved game source.
                source = self._rig_extraction.saved_source_values(entry["type"])
                extra = dict(characters=self._list_characters(backend, source), allow_empty=True)
            entries = asset_catalog.rebuild(folder_path, **extra)
        except asset_catalog.AssetCatalogError as error:
            return {
                "error": f"Could not rebuild Asset index: {error}",
                "indexPreserved": error.index_preserved,
            }
        except (asset_folders.AssetFolderError, OSError, ValueError) as error:
            return {"error": str(error)}
        self._changed(entries)
        return {"folders": self._asset_folder_entries(entries)}

    def list_asset_subfolders(self, folder_path):
        requested = asset_folders.normalize_path(folder_path)
        try:
            entries = asset_folders.load_registry()
            roots = [entry for entry in entries
                     if asset_folders.is_within(requested, entry["path"])]
            if not roots:
                raise PermissionError(
                    "That folder is not inside a registered Asset Folder.")
            entry = max(roots, key=lambda item: len(item["path"]))
            index = None
            try:
                index = asset_index.load_index(entry["type"], entry["path"])
            except asset_index.AssetIndexError:
                # The tree remains browsable while the registry panel reports
                # an invalid cache. The index is still the only asset authority.
                index = None
            return {"folders": asset_folders.list_subfolders(
                requested, entry["path"], index=index,
                asset_type=entry["type"])}
        except PermissionError as error:
            return {"error": str(error)}
        except asset_folders.AssetFolderError as error:
            return {"error": str(error)}
