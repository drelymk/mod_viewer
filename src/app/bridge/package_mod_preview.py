"""View-only package mods: containers of replaced game packages opened from a Mod Folder.

The module chain is chosen by the game profile (``core.games.registry.package_mod_profiles``) and
reached only through ``app.mods.package_modules.resolve``; this class orchestrates it, never names a
game. Only explicit texture choices can write viewer metadata in an authorized mod directory.
"""

from dataclasses import replace
import os
import threading
import traceback

from app.assets.game_extract.runtime import ExtractionCancelled, check_cancelled
from app.bridge.direct_preview import DirectPreview
from app.mods import package_modules
from app.mods.package_modules import standalone
from app.mods.package_modules.models import DirectView
from app.mods.package_modules.unreal_iostore import DiscoverySnapshot
from app.mods.package_view_cache import CACHE
from core.games.registry import package_mod_profiles
from core.mod_source import ModSourceError, mod_source_for_path
from core.package_mods.archive import stage_containers


class PackageModPreview:
    def __init__(self, access, asset_preview, announce=None):
        self._access = access
        self._asset_preview = asset_preview
        self._announce = announce  # called when a build from the mod containers begins
        self._lock = threading.Lock()
        self._cancel = None
        self._direct = None
        self._converted = False

    def clear_loaded_model(self, session=None):
        """Stop a build in progress and release the cached model on display."""
        with self._lock:
            if session is not None and (not self._direct or self._direct.session != session):
                return False
            self._clear()
            return True

    def _clear(self):
        if self._cancel is not None:
            self._cancel.set()
            self._cancel = None
        if self._direct:
            self._direct.close()
            self._direct = None
            self._asset_preview.clear_preview()
        if self._converted:
            CACHE.unpin()
            self._converted = False

    def status(self, session, revision):
        with self._lock:
            if not self._direct or self._direct.session != session:
                return {"error": "The package preview is no longer active."}
            try:
                return self._direct.status(revision)
            except (ValueError, OSError):
                return {"error": "Could not update the package preview."}

    def save_texture(self, session, section, role, key):
        with self._lock:
            if not self._direct or self._direct.session != session or not self._direct.choices:
                return {"error": "The package preview is no longer active."}
            try:
                self._direct.check_folder()
                return self._direct.choices.save(section, role, key)
            except (ValueError, OSError):
                return {"error": "Could not save the package texture selection."}

    def _begin(self):
        cancel = threading.Event()
        with self._lock:
            self._clear()
            generation = self._asset_preview.clear_preview()
            self._asset_preview.clear_fill()
            self._cancel = cancel
        return cancel, generation

    def detect(self, folder_path):
        """Authorize first. A unique game profile wins, then try a standalone Unreal folder."""
        folder = self._access.mod_folder(folder_path)
        if not os.path.exists(folder):
            return None
        try:
            source = mod_source_for_path(folder)
        except ModSourceError:
            return None  # The ordinary archive loader reports invalid sources.
        metadata_folder = None if source.virtual else source.source_path
        if source.virtual:
            source = stage_containers(source)
            if source is None:
                return None
        elif not os.path.isdir(folder):
            return None
        source.package_metadata_folder = metadata_folder
        source.package_snapshot = DiscoverySnapshot(source)
        profile = self._profile(source)
        if profile or standalone.detect(source):
            return source, profile
        return None

    @staticmethod
    def _profile(source):
        accepting = [profile for profile in package_mod_profiles()
                     if package_modules.resolve(profile.id, "package_index").detect(
                         source, profile.asset.package_mods)]
        if len(accepting) > 1:
            raise ValueError("These package mod containers match more than one game: "
                             + ", ".join(profile.label for profile in accepting) + ".")
        return accepting[0] if accepting else None

    def load_if_package(self, folder_path, disabled_ini=False, character=None, *, progressive=False):
        """The viewer payload for a package mod folder, or None when it is an ordinary mod folder."""
        found = self.detect(folder_path)
        return None if found is None else self._load(
            *found, character=character, progressive=progressive)

    def load_character(self, folder_path, character, disabled_ini=False, *, progressive=False):
        """Show another character of an open package mod."""
        payload = self.load_if_package(folder_path, disabled_ini, character, progressive=progressive)
        return {"error": "This folder is not a package mod."} if payload is None else payload

    def _load(self, source, profile, *, character, progressive):
        cancel, generation = self._begin()
        if self._announce is not None:
            self._announce()

        def progress(*_arguments):
            check_cancelled(cancel)

        try:
            source.package_snapshot.cancel = cancel
            if source.package_snapshot.needs_headers:
                # Recheck profile ambiguity once optional header reads can be cancelled.
                profile = self._profile(source)
            if profile is None:
                plan = replace(standalone.plan_for(source), staging=source)
                del source.package_snapshot
                built = standalone.Preview(source).build(plan, character, cancel)
            else:
                spec = profile.asset.package_mods
                index = package_modules.resolve(profile.id, "package_index").index(source, spec)
                del source.package_snapshot
                plan = package_modules.resolve(profile.id, "asset_link").link(index, profile.id)
                if not plan.characters:
                    raise ValueError(f"These containers replace no {profile.label} character packages.")
                chosen = next((item for item in plan.characters if item.id == character), None) \
                    if character is not None else plan.characters[0]
                if chosen is None:
                    raise ValueError("Choose a character from this mod.")
                builder = package_modules.resolve(profile.id, "model_build")
                built = builder.build(replace(plan, auto_select=character is None, staging=source), chosen,
                                      cancel=cancel, progress=progress)
            package_set = plan.package_set
            check_cancelled(cancel)
            direct = None
            characters = plan.characters
            if isinstance(built, DirectView):
                chosen, characters = built.character, built.characters
                if not progressive:
                    while not built.job.finished.wait(.05):
                        check_cancelled(cancel)
                with self._lock:
                    check_cancelled(cancel)
                    preview = DirectPreview(self._asset_preview, generation, built.job,
                                            [*package_set.warnings, *chosen.warnings], source.package_metadata_folder,
                                            self._access.mod_folder)
                    try:
                        payload, direct = preview.publish(plan)
                    except Exception:
                        preview.close()
                        self._asset_preview.clear_preview()
                        raise
                    self._direct = preview
                warnings = direct["warnings"]
            else:
                with self._lock:
                    check_cancelled(cancel)
                    self._converted = True
                payload = self._asset_preview.load_built_asset(
                    built.asset_type, built.root, built.record, original_root=built.original_root)
                warnings = [*package_set.warnings, *chosen.warnings, *built.warnings]
            if payload.get("error"):
                return payload
            payload["metadata"]["package_mod"] = {
                "profile": plan.game,
                "character": chosen.id,
                "characters": [
                    {"id": item.id, "replaced_mesh": item.replaced_mesh,
                     "linked_asset": item.asset.path if item.asset else None}
                    for item in characters],
                "containers": [{"name": item.name, "enabled": item.enabled} for item in package_set.containers],
                "warnings": warnings,
                **({"direct": direct} if direct else {}),
            }
            return payload
        except ExtractionCancelled:
            return {"error": "Loading was cancelled."}
        except (PermissionError, ValueError, OSError) as error:
            return {"error": str(error)}
        except Exception:
            traceback.print_exc()
            return {"error": "Could not load the package mod. See the application log for details."}
