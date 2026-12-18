"""View-only package mods: containers of replaced game packages opened from a Mod Folder.

The module chain is chosen by the game profile (``core.games.registry.package_mod_profiles``) and
reached only through ``app.mods.package_modules.resolve``; this class orchestrates it, never names a
game. Nothing is written to the mod folder, the game folder or any Asset Folder: the model is built
in the app's private cache and shown through the read-only Asset preview.
"""

import os
import threading
import traceback

from app.assets.game_extract.runtime import ExtractionCancelled, check_cancelled
from app.mods import package_modules
from app.mods.package_view_cache import CACHE
from core.games.registry import package_mod_profiles
from core.mod_source import DirectoryModSource, is_archive_path


class PackageModPreview:
    def __init__(self, access, asset_preview, announce=None):
        self._access = access
        self._asset_preview = asset_preview
        self._announce = announce  # called when a build from the game archives begins
        self._lock = threading.Lock()
        self._cancel = None

    def clear_loaded_model(self):
        """Stop a build in progress and release the cached model on display."""
        with self._lock:
            cancel, self._cancel = self._cancel, None
        if cancel is not None:
            cancel.set()
        CACHE.unpin()

    def _begin(self):
        cancel = threading.Event()
        with self._lock:
            self._cancel = cancel
        return cancel

    def detect(self, folder_path):
        """``(folder, source, profile)`` when the folder is a package mod of exactly one game, else None.

        The folder is authorized first. Only a directory without any INI qualifies, and only through a
        profile whose package modules recognize its containers; two games recognizing it is an error."""
        folder = self._access.mod_folder(folder_path)
        if is_archive_path(folder) or not os.path.isdir(folder):
            return None
        source = DirectoryModSource(folder)
        accepting = [profile for profile in package_mod_profiles()
                     if package_modules.resolve(profile.id, "package_index").detect(
                         source, profile.asset.package_mods)]
        if len(accepting) > 1:
            raise ValueError("These package mod containers match more than one game: "
                             + ", ".join(profile.label for profile in accepting) + ".")
        return (folder, source, accepting[0]) if accepting else None

    def load_if_package(self, folder_path, disabled_ini=False, character=None):
        """The viewer payload for a package mod folder, or None when it is an ordinary mod folder."""
        found = self.detect(folder_path)
        if found is None:
            return None
        return self._load(*found, disabled_ini=disabled_ini, character=character)

    def load_character(self, folder_path, character, disabled_ini=False):
        """Show another character of an open package mod."""
        found = self.detect(folder_path)
        if found is None:
            return {"error": "This folder is not a package mod."}
        return self._load(*found, disabled_ini=disabled_ini, character=character)

    def _load(self, _folder, source, profile, *, disabled_ini, character):
        self._asset_preview.clear_preview()
        self._asset_preview.clear_fill()
        self.clear_loaded_model()
        cancel = self._begin()
        if self._announce is not None:
            self._announce()

        def progress(*_arguments):
            check_cancelled(cancel)

        try:
            spec = profile.asset.package_mods
            package_set = package_modules.resolve(profile.id, "package_index").index(source, spec, disabled_ini)
            plan = package_modules.resolve(profile.id, "asset_link").link(package_set, profile.id)
            if not plan.characters:
                raise ValueError(f"These containers replace no {profile.label} character packages.")
            chosen = next((item for item in plan.characters if item.id == character), None) \
                if character is not None else plan.characters[0]
            if chosen is None:
                raise ValueError("Choose a character from this mod.")
            built = package_modules.resolve(profile.id, "model_build").build(
                plan, chosen, cancel=cancel, progress=progress)
            check_cancelled(cancel)
            payload = self._asset_preview.load_built_asset(
                built.asset_type, built.root, built.record, original_root=built.original_root)
            if payload.get("error"):
                return payload
            warnings = [*package_set.warnings, *chosen.warnings, *built.warnings]
            payload["metadata"]["package_mod"] = {
                "profile": profile.id,
                "character": chosen.id,
                "characters": [
                    {"id": item.id, "label": item.id, "replaced_mesh": item.replaced_mesh,
                     "linked_asset": item.asset.path if item.asset else None}
                    for item in plan.characters],
                "containers": [{"name": item.name, "enabled": item.enabled} for item in package_set.containers],
                "warnings": warnings,
            }
            return payload
        except ExtractionCancelled:
            return {"error": "Loading was cancelled."}
        except (PermissionError, ValueError, OSError) as error:
            return {"error": str(error)}
        except Exception:
            traceback.print_exc()
            return {"error": "Could not load the package mod. See the application log for details."}
