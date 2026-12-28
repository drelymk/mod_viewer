"""The explicit JavaScript facade for the Mod Viewer application.

Every public method here is callable from the UI. Domain state and
orchestration live in underscore-private collaborators so pywebview exposes
only this class's deliberate bridge contract.
"""

import json
import logging
import os
import threading
import traceback

import webview

from app.assets.game_extract import backends
from app.runtime import instance
from app.runtime.update_check import UpdateCheck
from app.settings import game_folders
from core.games.registry import asset_spec, game_profiles
from app.bridge.access import FolderAccess
from app.bridge.asset_preview import AssetPreview
from app.bridge import ini as ini_api
from app.bridge.condition_table import intern_variant_conditions
from app.bridge import present as present_api
from app.bridge.mod_preview import ModPreview
from app.bridge.registry import AssetFolderRegistry, ModFolderRegistry
from app.bridge import toggle as toggle_api
from app.bridge.model_export import ModelExport
from app.bridge.package_mod_preview import PackageModPreview
from app.bridge.rig_extraction import RigExtraction


_LOGGER = logging.getLogger(__name__)


# Wire names of the settings `set_game_settings` accepts, mapped to the profile settings fields.
_GAME_SETTING_FIELDS = {"defaultAnimation": "default_animation", "aesKey": "aes_key", "mappingsToken": "mappings",
                        "keyManifestToken": "key_manifest"}


class ModViewerAPI:
    def __init__(self, startup_mod=None, startup_disabled_ini=False):
        # Underscore-private on purpose: pywebview reflects over the js_api
        # object's public attributes to expose them to JavaScript, and the
        # native window is a deeply self-referential COM object. Exposing it
        # sends that reflection into infinite recursion.
        self._window = None
        self._fullscreen = False
        self._access = FolderAccess()
        self._model_export = ModelExport(self._access)
        self._startup_request = None
        self._startup_consumed = False
        self._launch_lock = threading.Lock()
        if startup_mod is not None:
            try:
                path = self._access.remember_mod_launch_selection(startup_mod)
            except (OSError, TypeError, ValueError) as error:
                self._startup_request = {"error": str(error)}
            else:
                self._startup_request = {
                    "path": path,
                    "disabled_ini": bool(startup_disabled_ini),
                }
        self._update_check = UpdateCheck()
        self._mod_preview = ModPreview(self._access)
        self._asset_preview = AssetPreview(self._access)
        self._package_mods = PackageModPreview(
            self._access, self._asset_preview,
            announce=lambda: self._emit_ui_event("mod-viewer-load-message", {"key": "status.buildingPackageMod"}))
        self._rig_extraction = RigExtraction(self._asset_preview._asset_selection)
        self._mod_registry = ModFolderRegistry(self._access)
        self._asset_registry = AssetFolderRegistry(
            self._access,
            on_changed=self._asset_preview.invalidate_plan_cache,
            rig_extraction=self._rig_extraction)

    def _shutdown(self):
        self._package_mods.clear_loaded_model()

    def consume_startup_request(self):
        with self._launch_lock:
            request, self._startup_request = self._startup_request, None
            self._startup_consumed = True
        return request

    def _receive_launch_request(self, request):
        """Authorize a launch forwarded by another viewer; return its apply callable.

        The forwarded path is only a candidate and goes through the same rule as
        the startup mod. Until the page consumes its startup request, the latest
        launch replaces it; afterwards it is pushed to the page.
        """
        launch = None
        if request["path"] is not None:
            try:
                path = self._access.remember_mod_launch_selection(request["path"])
            except (OSError, TypeError, ValueError):
                return None
            launch = {"path": path, "disabled_ini": request["disabled_ini"]}
        with self._launch_lock:
            push = launch is not None and self._startup_consumed
            if launch is not None and not push:
                self._startup_request = launch

        def apply():
            if push:
                self._emit_ui_event("mod-viewer-launch-request", launch)
            instance.focus_window(self._window)

        return apply

    # -- startup update check ----------------------------------------------

    def check_for_update(self):
        return self._update_check.check()

    def open_update_page(self):
        return self._update_check.open_page()

    def skip_update_version(self):
        return self._update_check.skip()

    # -- native window -----------------------------------------------------

    def set_fullscreen(self, enabled):
        """Put the native window in or out of fullscreen; returns the resulting state."""
        enabled = bool(enabled)
        if self._window is None:
            return {"error": "No window", "value": self._fullscreen}
        if enabled != self._fullscreen:
            try:
                self._window.toggle_fullscreen()
            except Exception as error:
                _LOGGER.debug("Fullscreen toggle failed", exc_info=True)
                return {"error": str(error), "value": self._fullscreen}
            self._fullscreen = enabled
        return {"value": self._fullscreen}

    # -- native folder pickers ---------------------------------------------

    def select_folder(self):
        """Open a native folder-picker dialog. Returns None if cancelled."""
        result = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        if not result:
            return None
        return self._access.remember_mod_picker_selection(result[0])

    def select_archive_mod(self):
        """Open a native archive picker and authorize its exact selection."""
        result = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            file_types=("Compressed mods (*.zip;*.7z;*.rar)",))
        if not result:
            return None
        return self._access.remember_mod_picker_selection(result[0])

    def export_model_glb(self, folder_path, data):
        """Save a viewer snapshot without committing staged mod edits."""
        return self._model_export.save(self._window, folder_path, data)

    def select_asset_folder(self):
        """Pick an Asset Folder without granting mod-folder access."""
        result = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        if not result:
            return None
        return self._access.remember_asset_picker_selection(result[0])

    def select_asset_dump_folder(self):
        return self.select_asset_folder()

    def select_game_folder(self, kind):
        try:
            return self._rig_extraction.pick_game(self._window, kind)
        except (OSError, ValueError) as error:
            return {"error": str(error)}

    def get_saved_game_folder(self, kind):
        """Grant only this game's native-picked Settings folder."""
        return self._rig_extraction.saved_game(kind)

    def select_game_source_folder(self, kind):
        """Pick a game folder for an Asset Folder form; nothing is saved until that Add/Edit succeeds."""
        try:
            return self._rig_extraction.pick_game(self._window, kind, persist=False)
        except (OSError, ValueError) as error:
            return {"error": str(error)}

    def select_game_mappings(self, kind):
        try:
            return self._rig_extraction.pick_mappings(self._window, kind)
        except (OSError, ValueError) as error:
            return {"error": str(error)}

    def get_game_source(self, kind):
        """Grants for this game's saved folder and mappings, with the saved AES key."""
        try:
            return self._rig_extraction.saved_source(kind)
        except (OSError, ValueError) as error:
            return {"error": str(error)}

    def select_game_key_manifest(self, kind):
        try:
            return self._rig_extraction.pick_key_manifest(self._window, kind)
        except (OSError, ValueError) as error:
            return {"error": str(error)}

    def get_game_extraction_support(self):
        return backends.capabilities()

    def get_game_profiles(self):
        """Read-only game list from the game profiles, in profile order."""
        return {"games": [
            {"id": profile.id, "label": profile.label, "assetType": profile.asset_type,
             "addAssetFields": list(profile.asset.add_fields) if profile.asset else [],
             "folderFields": list(profile.asset.folder_fields) if profile.asset else [],
             "settingsFields": list(profile.asset.settings_fields) if profile.asset else [],
             "optionalFields": list(profile.asset.optional_fields) if profile.asset else [],
             "view": {"uprightRotation": profile.view.upright_rotation,
                      "initialRotationYDeg": profile.view.initial_rotation_y_deg}}
            for profile in game_profiles()]}

    def get_game_folders(self):
        try:
            return {"value": game_folders.load_game_folders()}
        except ValueError as error:
            return {"error": str(error), "value": {}}

    def select_game_directory(self, kind):
        """Pick and persist the game folder of one game kind from the game profiles."""
        try:
            if kind not in game_folders.GAME_KINDS:
                raise ValueError("Unknown game folder.")
            result = self._window.create_file_dialog(webview.FileDialog.FOLDER)
            if not result:
                return {"value": game_folders.load_game_folders()}
            folder = os.path.realpath(result[0])
            backends.validate_folder(kind, folder)
            return {"value": game_folders.save_game_folder(kind, folder)}
        except (OSError, ValueError) as error:
            return {"error": str(error)}

    def clear_game_directory(self, kind):
        try:
            backend = backends.backend_for(kind)
            if backend is not None:
                folder = game_folders.load_game_folders().get(kind)
                if folder:
                    backend.remove_index(folder)
            return {"value": game_folders.save_game_folder(kind, None)}
        except (OSError, ValueError) as error:
            return {"error": str(error)}

    def get_game_default_animations(self):
        try:
            return {"value": game_folders.load_default_animations()}
        except ValueError as error:
            return {"error": str(error), "value": {}}

    def set_game_settings(self, kind, values):
        """Save the settings the game profile lists, atomically; returns the default animations.

        ``defaultAnimation`` and ``aesKey`` clear when blank. ``mappingsToken`` and ``keyManifestToken``
        are native-picker grants (``None`` clears). Settings the profile does not list are rejected."""
        try:
            spec = asset_spec(kind)
            if spec is None or not isinstance(values, dict) or not set(values) <= set(_GAME_SETTING_FIELDS):
                raise ValueError("Invalid game settings.")
            if any(_GAME_SETTING_FIELDS[name] not in spec.settings_fields for name in values):
                raise ValueError("This game does not have that setting.")
            changes = {_GAME_SETTING_FIELDS[name]: value for name, value in values.items()}
            token = changes.get("mappings")
            if token is not None:
                changes["mappings"] = self._rig_extraction.mappings_path(kind, token)
            token = changes.get("key_manifest")
            if token is not None:
                changes["key_manifest"] = self._rig_extraction.key_manifest_path(kind, token)
            return {"value": game_folders.save_game_settings(kind, **changes)}
        except (OSError, ValueError) as error:
            return {"error": str(error)}

    def get_game_index_status(self, kind):
        return self._rig_extraction.index_status(kind)

    def start_game_index(self, kind):
        return self._rig_extraction.start_index(kind)

    def get_game_index_job(self, job_id):
        return self._rig_extraction.status(job_id)

    def cancel_game_index(self, job_id):
        return self._rig_extraction.cancel(job_id)

    def start_asset_rig_extraction(self, folder_path, game_token, query=None):
        return self._rig_extraction.start(folder_path, game_token, query)

    def get_asset_rig_extraction(self, job_id):
        return self._rig_extraction.status(job_id)

    def cancel_asset_rig_extraction(self, job_id):
        return self._rig_extraction.cancel(job_id)

    def extract_asset(self, folder_path, name, dump_path, original_path=None):
        return self._asset_registry.extract_asset(
            folder_path, name, dump_path, original_path)

    # -- persistent Mod Folders registry -----------------------------------

    def get_mod_folders(self):
        return self._mod_registry.get_mod_folders()

    def get_viewer_preferences(self):
        return self._mod_registry.get_viewer_preferences()

    def set_viewer_preferences(self, changes):
        return self._mod_registry.set_viewer_preferences(changes)

    def add_mod_folder(self, name, folder_path):
        return self._mod_registry.add_mod_folder(name, folder_path)

    def edit_mod_folder(self, original_path, name, folder_path):
        return self._mod_registry.edit_mod_folder(
            original_path, name, folder_path)

    def delete_mod_folder(self, folder_path):
        return self._mod_registry.delete_mod_folder(folder_path)

    def list_subfolders(self, folder_path):
        return self._mod_registry.list_subfolders(folder_path)

    def open_mod_folder(self, folder_path):
        return self._mod_registry.open_folder(folder_path)

    # -- persistent Asset Folders registry ---------------------------------

    def get_asset_folders(self):
        return self._asset_registry.get_asset_folders()

    def add_asset_folder(self, asset_type, folder_path, game=None):
        return self._asset_registry.add_asset_folder(asset_type, folder_path, game)

    def edit_asset_folder(self, original_path, asset_type, folder_path, game=None):
        return self._asset_registry.edit_asset_folder(
            original_path, asset_type, folder_path, game)

    def list_game_characters(self, folder_path):
        return self._asset_registry.list_game_characters(folder_path)

    def extract_game_asset(self, folder_path, name, character_id, original_path=None):
        return self._asset_registry.extract_game_asset(
            folder_path, name, character_id, original_path)

    def delete_asset_folder(self, folder_path):
        return self._asset_registry.delete_asset_folder(folder_path)

    def set_asset_folder_enabled(self, folder_path, enabled):
        return self._asset_registry.set_asset_folder_enabled(folder_path, enabled)

    def rebuild_asset_index(self, folder_path):
        return self._asset_registry.rebuild_asset_index(folder_path)

    def list_asset_subfolders(self, folder_path):
        return self._asset_registry.list_asset_subfolders(folder_path)

    def open_asset_folder(self, folder_path):
        return self._asset_registry.open_folder(folder_path)

    # -- Asset preview and fill --------------------------------------------

    def load_asset(self, folder_path):
        self._mod_preview.clear_loaded_model()
        self._package_mods.clear_loaded_model()
        return self._asset_preview.load_asset(folder_path)

    def pick_asset_texture_file(self, folder_path, texture_role=None):
        return self._asset_preview.pick_asset_texture_file(
            self._window, folder_path, texture_role)

    def export_asset_textures(self, folder_path, token, textures, removed_sections=None):
        return self._asset_preview.export_asset_textures(folder_path, token, textures, removed_sections)

    def load_missing_asset_parts(self, folder_path):
        """Append original Asset parts not covered by the current mod INIs."""
        try:
            folder_path, _pending, context = \
                self._mod_preview.authoritative_context(folder_path)
            return self._asset_preview.load_missing_asset_parts(
                folder_path, context)
        except PermissionError as error:
            return {"status": "error", "error": str(error)}
        except Exception:
            traceback.print_exc()
            return {
                "status": "error",
                "error": "Could not load missing Asset parts. See the application log for details.",
            }

    def remove_missing_asset_parts(self, folder_path, fill_id=None):
        return self._asset_preview.remove_missing_asset_parts(
            folder_path, fill_id)

    # -- Mod preview --------------------------------------------------------

    def load_mod(self, folder_path, disabled_ini=False, progressive=False):
        self._asset_preview.clear_preview()
        self._asset_preview.clear_fill()
        self._package_mods.clear_loaded_model()
        try:
            package = self._package_mods.load_if_package(folder_path, disabled_ini, progressive=progressive)
        except PermissionError:
            package = None  # the ordinary load path reports the authorization failure as before
        except ValueError as error:
            return {"error": str(error)}
        if package is not None:
            self._mod_preview.clear_loaded_model()
            return package
        return intern_variant_conditions(self._mod_preview.load_mod(folder_path, disabled_ini))

    def load_package_mod_character(self, folder_path, character, disabled_ini=False, progressive=False):
        """Show another character of the open package mod (same folder authorization as ``load_mod``)."""
        self._mod_preview.clear_loaded_model()
        try:
            return self._package_mods.load_character(folder_path, character, disabled_ini, progressive=progressive)
        except (PermissionError, ValueError) as error:
            return {"error": str(error)}

    def get_package_preview(self, session, revision):
        return self._package_mods.status(session, revision)

    def save_package_texture(self, session, section, role, key):
        return self._package_mods.save_texture(session, section, role, key)

    def cancel_package_preview(self, session):
        return isinstance(session, str) and self._package_mods.clear_loaded_model(session)

    def import_mod(self, folder_path, disabled_ini=False):
        self._package_mods.clear_loaded_model()
        self._asset_preview.clear_preview()
        self._asset_preview.clear_fill()
        return intern_variant_conditions(self._mod_preview.import_mod(folder_path, disabled_ini))

    def get_present_state(self, folder_path):
        return self._mod_preview.get_present_state(folder_path)

    def get_control_state(self, folder_path):
        return self._mod_preview.get_control_state(folder_path)

    def get_mesh_semantics(self, folder_path):
        return intern_variant_conditions(self._mod_preview.get_mesh_semantics(folder_path))

    def get_semantic_state(self, folder_path):
        return intern_variant_conditions(self._mod_preview.get_semantic_state(folder_path))

    def _emit_ui_event(self, name, detail):
        """Push one structured event to the current WebView, if available."""
        if self._window is None:
            return
        try:
            event_name = json.dumps(name)
            payload = json.dumps(detail, separators=(",", ":"))
            self._window.run_js(
                "window.dispatchEvent(new CustomEvent(%s, {detail: %s}));"
                % (event_name, payload))
        except Exception:
            _LOGGER.debug("UI event dispatch failed", exc_info=True)

    def save_texture_color(
            self, folder_path, tex_key, targets, texture_usage,
            request_id=None):
        def progress(event):
            self._emit_ui_event(
                "mod-viewer-texture-save-progress",
                {"request_id": request_id, **event})

        return self._mod_preview.save_texture_color(
            folder_path, tex_key, targets, texture_usage,
            progress_callback=progress)

    def get_model_skinning_preview(self, folder_path):
        return self._mod_preview.get_model_skinning_preview(folder_path)

    def get_asset_skinning_preview(self, token, metadata_only=False):
        return self._asset_preview.get_skinning_preview(token, metadata_only=metadata_only)

    def get_asset_animation(self, token, clip_id):
        return self._asset_preview.get_animation(token, clip_id)

    def get_model_animation(self, token, clip_id):
        return self._mod_preview.get_animation(token, clip_id)

    def get_asset_animation_props(self, token, clips=None, loaded=None):
        return self._asset_preview.get_animation_props(token, clips, loaded)

    def get_model_animation_props(self, token, clips=None, loaded=None):
        return self._mod_preview.get_animation_props(token, clips, loaded)

    def get_memory_diagnostics(self):
        return self._mod_preview.get_memory_diagnostics()

    def get_diagnostics(self, folder_path):
        return self._mod_preview.get_diagnostics(folder_path)

    def save_mesh_names(self, folder_path, names):
        return self._mod_preview.save_mesh_names(folder_path, names)

    def save_mesh_textures(self, folder_path, textures):
        return self._mod_preview.save_mesh_textures(folder_path, textures)

    def save_mesh_color_adjustment(self, folder_path, mesh_key, adjustment):
        return self._mod_preview.save_mesh_color_adjustment(
            folder_path, mesh_key, adjustment)

    def save_weight_selection(self, folder_path, bones):
        return self._mod_preview.save_weight_selection(folder_path, bones)

    def save_rig_pose_preset(self, folder_path, preset):
        return self._mod_preview.save_rig_pose_preset(folder_path, preset)

    def rename_rig_pose_preset(self, folder_path, preset_id, name):
        return self._mod_preview.rename_rig_pose_preset(
            folder_path, preset_id, name)

    def delete_rig_pose_preset(self, folder_path, preset_id):
        return self._mod_preview.delete_rig_pose_preset(folder_path, preset_id)

    def save_humanoid_control_rig(self, folder_path, control_rig):
        return self._mod_preview.save_humanoid_control_rig(
            folder_path, control_rig)

    def clear_humanoid_control_rig(self, folder_path):
        return self._mod_preview.clear_humanoid_control_rig(folder_path)

    def save_component_material_kind(self, folder_path, source, component,
                                     material_kind):
        return self._mod_preview.save_component_material_kind(
            folder_path, source, component, material_kind)

    def pick_texture_file(self, folder_path, texture_role=None):
        return self._mod_preview.pick_texture_file(
            self._window, folder_path, texture_role)

    # -- in-memory INI viewer/editor ----------------------------------------

    def list_ini_files(self, folder_path):
        return ini_api.list_inis(self._access.mod_folder(folder_path))

    def remove_ini(self, folder_path, ini_name):
        return self._mod_preview.remove_ini(folder_path, ini_name)

    def get_ini_text(self, folder_path, ini_name):
        return ini_api.get_text(self._access.mod_folder(folder_path), ini_name)

    def update_ini_text(self, folder_path, ini_name, text):
        return ini_api.update_text(
            self._access.mod_folder(folder_path), ini_name, text)

    # -- toggle authoring ---------------------------------------------------
    #
    # Each call stages its change in memory only (app/session/edit.py) --
    # nothing reaches the real ini file until export_changes() is called.

    def list_toggle_source_inis(self, folder_path):
        return toggle_api.list_source_inis(
            self._access.mod_folder(folder_path))

    def get_toggle_details(self, folder_path, ini_rel, section_name):
        return toggle_api.get_toggle_details(
            self._access.mod_folder(folder_path), ini_rel, section_name)

    def next_toggle_key(self, folder_path):
        return toggle_api.next_toggle_key(self._access.mod_folder(folder_path))

    def add_toggle(self, folder_path, ini_rel, name, key_combo, var, values,
                   options=None):
        return toggle_api.add_toggle(
            self._access.mod_folder(folder_path), ini_rel, name, key_combo,
            var, values, options)

    def edit_toggle(self, folder_path, ini_rel, section_name, changes=None):
        return toggle_api.edit_toggle(
            self._access.mod_folder(folder_path), ini_rel, section_name,
            changes)

    def delete_toggle(self, folder_path, ini_rel, section_name):
        return toggle_api.delete_toggle(
            self._access.mod_folder(folder_path), ini_rel, section_name)

    def delete_menu_toggles(self, folder_path):
        return toggle_api.delete_menu_toggles(self._access.mod_folder(folder_path))

    # -- PRESENT preset cycle ----------------------------------------------

    def add_present(self, folder_path, key_combo, back_combo, snapshots):
        return present_api.add_present(
            self._access.mod_folder(folder_path), key_combo, back_combo,
            snapshots)

    def edit_present(self, folder_path, key_combo, back_combo):
        return present_api.edit_present(
            self._access.mod_folder(folder_path), key_combo, back_combo)

    def delete_present(self, folder_path):
        return present_api.delete_present(self._access.mod_folder(folder_path))

    def capture_present(self, folder_path, snapshots, name, position=None,
                        allow_duplicate=False):
        return present_api.capture_present(
            self._access.mod_folder(folder_path), snapshots, name, position,
            allow_duplicate)

    def delete_present_position(self, folder_path, position):
        return present_api.delete_present_position(
            self._access.mod_folder(folder_path), position)

    # -- export / discard ---------------------------------------------------

    def has_pending_changes(self, folder_path):
        return toggle_api.has_pending_changes(
            self._access.mod_folder(folder_path))

    def apply_component_mesh_changes(self, folder_path, request):
        return self._mod_preview.apply_component_mesh_changes(
            self._access.mod_folder(folder_path), request)

    def export_changes(self, folder_path):
        return toggle_api.export_changes(
            self._access.mod_folder(folder_path))

    def discard_changes(self, folder_path):
        return toggle_api.discard_changes(
            self._access.mod_folder(folder_path))

    # -- record mode --------------------------------------------------------

    def get_record_positions(self, folder_path, ini_rel, section_name):
        return toggle_api.get_record_positions(
            self._access.mod_folder(folder_path), ini_rel, section_name)

    def record_toggle(self, folder_path, ini_rel, section_name,
                      position_lines, target_lines):
        return toggle_api.record_toggle(
            self._access.mod_folder(folder_path), ini_rel, section_name,
            position_lines, target_lines)
