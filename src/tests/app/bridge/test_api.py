import json
import os
from types import SimpleNamespace

import pytest

import webview

from app.bridge.api import ModViewerAPI
from app.session import edit as edit_session
from app.settings import mod_folders
from app.settings import paths


def test_clear_model_preview_releases_coverage_without_discarding_edits(tmp_path):
    path = tmp_path / "mod.ini"
    path.write_text("[TextureOverridePart]\nhash = aaaaaaaa\n", encoding="utf-8")
    folder, ini = str(tmp_path), str(path)
    edit_session.load_documents(folder, [ini])
    with edit_session.transaction(folder, [ini]) as transaction:
        transaction.document(ini).replace_lines(1, 2, ["hash = bbbbbbbb"])
    token = edit_session.snapshot_token(folder)
    epoch = edit_session.component_coverage_epoch(folder)
    edit_session.cache_component_overrides(folder, token, [ini], (), epoch=epoch)

    ModViewerAPI().clear_model_preview()
    assert edit_session.has_pending(folder)
    assert edit_session.cached_component_overrides(folder, token, [ini]) is None
    edit_session.discard(folder)


EXPECTED_API_METHODS = {
    "extract_asset",
    "select_asset_dump_folder",
    "select_game_folder",
    "start_asset_rig_extraction",
    "get_asset_rig_extraction",
    "cancel_asset_rig_extraction",
    "add_asset_folder",
    "add_mod_folder",
    "add_present",
    "add_toggle",
    "apply_component_mesh_changes",
    "capture_present",
    "consume_startup_request",
    "check_for_update",
    "open_update_page",
    "skip_update_version",
    "delete_asset_folder",
    "delete_mod_folder",
    "delete_present",
    "delete_present_position",
    "delete_rig_pose_preset",
    "clear_humanoid_control_rig",
    "clear_model_preview",
    "delete_toggle",
    "delete_menu_toggles",
    "discard_changes",
    "edit_asset_folder",
    "edit_mod_folder",
    "edit_present",
    "edit_toggle",
    "export_changes",
    "export_asset_textures",
    "export_model_glb",
    "get_asset_folders",
    "get_control_state",
    "get_diagnostics",
    "get_memory_diagnostics",
    "get_ini_text",
    "get_mesh_semantics",
    "save_texture_color",
    "get_mod_folders",
    "get_viewer_preferences",
    "get_saved_game_folder",
    "get_game_extraction_support",
    "get_game_folders",
    "get_game_profiles",
    "select_game_directory",
    "clear_game_directory",
    "get_game_default_animations",
    "set_game_settings",
    "get_game_index_status",
    "get_game_source",
    "list_game_characters",
    "extract_game_asset",
    "select_game_source_folder",
    "select_game_mappings",
    "select_game_key_manifest",
    "start_game_index",
    "get_game_index_job",
    "cancel_game_index",
    "get_present_state",
    "get_semantic_state",
    "get_record_positions",
    "get_model_skinning_preview",
    "get_asset_skinning_preview",
    "get_asset_animation",
    "get_model_animation",
    "get_asset_animation_props",
    "get_model_animation_props",
    "get_toggle_details",
    "has_pending_changes",
    "list_asset_subfolders",
    "list_ini_files",
    "list_subfolders",
    "list_toggle_source_inis",
    "next_toggle_key",
    "load_asset",
    "load_missing_asset_parts",
    "load_mod",
    "load_package_mod_character",
    "get_package_preview",
    "save_package_texture",
    "cancel_package_preview",
    "import_mod",
    "open_mod_folder",
    "open_asset_folder",
    "pick_asset_texture_file",
    "pick_texture_file",
    "rebuild_asset_index",
    "record_toggle",
    "remove_missing_asset_parts",
    "remove_ini",
    "rename_rig_pose_preset",
    "save_component_material_kind",
    "save_mesh_color_adjustment",
    "save_mesh_names",
    "save_mesh_textures",
    "save_rig_pose_preset",
    "save_humanoid_control_rig",
    "save_weight_selection",
    "select_asset_folder",
    "select_folder",
    "select_archive_mod",
    "set_asset_folder_enabled",
    "set_fullscreen",
    "set_viewer_preferences",
    "update_ini_text",
}


def test_mod_viewer_api_surface_is_explicit_and_private_state_stays_private():
    api = ModViewerAPI()

    public = {
        name for name in dir(api)
        if not name.startswith("_") and callable(getattr(api, name))
    }

    assert public == EXPECTED_API_METHODS
    assert all(name.startswith("_") for name in vars(api))


@pytest.mark.parametrize("source", ["mod", "asset"])
def test_open_folder_opens_only_authorized_directories(tmp_path, monkeypatch, source):
    mod_root = tmp_path / "mods"
    asset_root = tmp_path / "assets"
    mod_root.mkdir()
    asset_root.mkdir()
    root = mod_root if source == "mod" else asset_root
    other_root = asset_root if source == "mod" else mod_root
    child = root / "folder-01"
    child.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    file = root / "archive-01.zip"
    file.write_bytes(b"fixture")
    filename = tmp_path / "config.json"
    filename.write_text(json.dumps({
        "version": 1, "modFolders": [{"name": "Library", "path": str(mod_root)}],
        "assetFolders": [{"type": "GIMI", "path": str(asset_root), "enabled": False}],
    }), encoding="utf-8")
    original = filename.read_bytes()
    monkeypatch.setattr(paths, "config_path", lambda: str(filename))
    opened = []
    monkeypatch.setattr(os, "startfile", lambda path, operation: opened.append((path, operation)), raising=False)
    api = ModViewerAPI()
    open_folder = api.open_mod_folder if source == "mod" else api.open_asset_folder
    assert open_folder(str(root)) == {"ok": True}
    assert open_folder(str(child / ".." / "folder-01")) == {"ok": True}
    assert opened == [
        (mod_folders.normalize_path(str(root)), "explore"),
        (mod_folders.normalize_path(str(child)), "explore"),
    ]
    for denied in [outside, other_root, root.parent, root / "missing", file, "relative", None]:
        assert open_folder(str(denied) if denied is not None else denied)["error"]
    assert len(opened) == 2
    assert filename.read_bytes() == original

    def fail_open(_path, _operation):
        raise OSError("fixture failure")

    monkeypatch.setattr(os, "startfile", fail_open)
    assert open_folder(str(child)) == {"error": "fixture failure"}


def test_startup_request_is_consumed_once_and_authorizes_valid_folder(
        tmp_path, monkeypatch):
    root = tmp_path / "unregistered-mod"
    root.mkdir()
    monkeypatch.setattr(paths, "config_path", lambda: str(tmp_path / "config.json"))

    api = ModViewerAPI(startup_mod=str(root))
    normalized = mod_folders.normalize_path(str(root))

    assert api.consume_startup_request() == {
        "path": normalized,
        "disabled_ini": False,
    }
    assert api.consume_startup_request() is None
    assert api._access.was_picker_selected(str(root)) is False
    assert api._access.mod_folder(str(root)) == normalized


def test_startup_request_preserves_disabled_ini_flag(tmp_path, monkeypatch):
    root = tmp_path / "mod"
    root.mkdir()
    monkeypatch.setattr(paths, "config_path", lambda: str(tmp_path / "config.json"))

    api = ModViewerAPI(startup_mod=str(root), startup_disabled_ini=True)

    assert api.consume_startup_request()["disabled_ini"] is True


def test_game_profiles_bridge_is_a_read_only_profile_listing():
    games = ModViewerAPI().get_game_profiles()["games"]
    by_id = {game["id"]: game for game in games}
    assert [game["id"] for game in games] == ["genshin", "zzz", "wuwa", "hsr", "nte", "silver_palace"]
    assert by_id["zzz"] == {"id": "zzz", "label": "Zenless Zone Zero", "assetType": "ZZMI",
                            "addAssetFields": ["dump_folder"], "folderFields": [],
                            "settingsFields": ["default_animation"], "optionalFields": [],
                            "view": {"uprightRotation": True, "initialRotationYDeg": 0.0}}
    assert by_id["hsr"]["assetType"] is None
    assert (by_id["silver_palace"]["assetType"], by_id["silver_palace"]["folderFields"]) == (
        "SVP", ["game_folder", "key_manifest", "mappings"])
    assert by_id["silver_palace"]["settingsFields"] == ["default_animation", "key_manifest", "mappings"]
    assert by_id["silver_palace"]["optionalFields"] == ["mappings"]


def test_viewer_preferences_bridge_round_trip_and_invalid_config(tmp_path, monkeypatch):
    filename = tmp_path / "config.json"
    monkeypatch.setattr(paths, "config_path", lambda: str(filename))
    api = ModViewerAPI()
    assert api.get_viewer_preferences() == {"value": {}}
    assert not filename.exists()
    assert api.set_viewer_preferences({"environment": "studio", "language": "zh-CN", "panelOpacity": 35}) == {
        "value": {"environment": "studio", "language": "zh-CN", "panelOpacity": 35},
    }
    assert api.set_viewer_preferences({"grid": False}) == {
        "value": {"environment": "studio", "language": "zh-CN", "panelOpacity": 35, "grid": False},
    }
    assert api.get_viewer_preferences()["value"]["grid"] is False
    assert api.set_viewer_preferences({"orientation": 90})["error"]
    assert api.set_viewer_preferences({"language": "fr"})["error"]
    original = "{"
    filename.write_text(original, encoding="utf-8")
    assert api.get_viewer_preferences()["error"]
    assert api.set_viewer_preferences({"grid": True})["error"]
    assert filename.read_text(encoding="utf-8") == original


def test_invalid_startup_request_is_reported_without_failing_api(
        tmp_path, monkeypatch):
    missing = tmp_path / "missing-mod"
    monkeypatch.setattr(paths, "config_path", lambda: str(tmp_path / "config.json"))

    api = ModViewerAPI(startup_mod=str(missing))

    request = api.consume_startup_request()
    assert request["error"].startswith("Startup mod folder does not exist:")
    assert api.consume_startup_request() is None


def test_facade_composes_picker_registry_preview_and_editing(tmp_path, monkeypatch):
    root = tmp_path / "mods"
    root.mkdir()
    ini = root / "mod.ini"
    ini.write_text("[Constants]\n$Value = 0\n", encoding="utf-8")
    monkeypatch.setattr(paths, "config_path", lambda: str(tmp_path / "config.json"))

    api = ModViewerAPI()
    api._window = SimpleNamespace(
        create_file_dialog=lambda *_args, **_kwargs: [str(root)])

    try:
        selected = api.select_folder()
        assert api.add_mod_folder("Mods", selected)["folders"]
        assert api.get_present_state(selected).get("error") is None

        changed = api.update_ini_text(selected, "mod.ini",
                                      "[Constants]\n$Value = 1\n")

        assert changed["ok"] is True
        assert "$Value = 1" in api.get_ini_text(selected, "mod.ini")["text"]
        assert "$Value = 0" in ini.read_text(encoding="utf-8")
    finally:
        edit_session.discard(selected)


def test_select_archive_mod_uses_archive_filter_and_authorizes_only_selected_file(
        tmp_path, monkeypatch):
    archive = tmp_path / "packed.7z"
    sibling = tmp_path / "sibling.rar"
    archive.write_bytes(b"archive")
    sibling.write_bytes(b"archive")
    monkeypatch.setattr(paths, "config_path", lambda: str(tmp_path / "config.json"))

    responses = [None, [str(archive)]]
    calls = []
    api = ModViewerAPI()
    api._window = SimpleNamespace(
        create_file_dialog=lambda dialog_type, **kwargs: calls.append(
            (dialog_type, kwargs)) or responses.pop(0))

    assert api.select_archive_mod() is None
    selected = api.select_archive_mod()

    assert selected == mod_folders.normalize_path(str(archive))
    assert all(call[0] == webview.FileDialog.OPEN for call in calls)
    assert all(call[1]["file_types"] == (
        "Compressed mods (*.zip;*.7z;*.rar)",)
               for call in calls)
    assert api._access.was_picker_selected(str(archive))
    assert not api._access.was_picker_selected(str(sibling))


def test_missing_asset_parts_preserves_unauthorized_folder_error(
        tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "config_path", lambda: str(tmp_path / "config.json"))
    api = ModViewerAPI()

    result = api.load_missing_asset_parts(str(tmp_path / "unselected"))

    assert result == {
        "status": "error",
        "error": "This folder was not selected through the native folder picker.",
    }


@pytest.mark.parametrize("action", ["load_mod", "import_mod"])
def test_load_mod_forwards_disabled_ini_flag(monkeypatch, action):
    api = ModViewerAPI()
    calls = []
    monkeypatch.setattr(api._asset_preview, "clear_fill", lambda: None)
    monkeypatch.setattr(
        api._mod_preview, action,
        lambda path, disabled_ini=False: calls.append((path, disabled_ini))
        or {"ok": True},
    )

    assert getattr(api, action)("mod", True) == {"ok": True}
    assert calls == [("mod", True)]


@pytest.mark.parametrize("method", [
    "load_mod", "import_mod", "get_mesh_semantics", "get_semantic_state"])
def test_mesh_payload_routes_send_variant_conditions_through_condition_table(monkeypatch, method):
    api = ModViewerAPI()
    condition = [[{"var": "$fixture_toggle", "value": "1", "negate": False}]]
    payload = {"meshes": {"Mesh": {"texture_variants": [
        {"conditions": condition, "file": "fixture.dds"}]}}}
    monkeypatch.setattr(api._asset_preview, "clear_preview", lambda: None)
    monkeypatch.setattr(api._asset_preview, "clear_fill", lambda: None)
    monkeypatch.setattr(api._mod_preview, method, lambda *args, **kwargs: payload)

    result = getattr(api, method)("mod")

    assert result["condition_table"] == [condition]
    assert result["meshes"]["Mesh"]["texture_variants"][0]["conditions"] == 0


def test_import_rejects_browser_invented_folder_before_reading(monkeypatch, tmp_path):
    api = ModViewerAPI()
    api._access._authorized_roots.clear()
    api._access._authorized_folders.clear()
    monkeypatch.setattr("app.bridge.mod_preview.plan_import", lambda *_: pytest.fail(
        "an unauthorized path reached import planning"))
    result = api.import_mod(str(tmp_path))
    assert "native folder picker" in result["error"]
    assert edit_session.import_summary_for(str(tmp_path)) is None


def test_ini_removal_rejects_unauthorized_mod_before_metadata_write(monkeypatch, tmp_path):
    api = ModViewerAPI()
    api._access._authorized_roots.clear()
    api._access._authorized_folders.clear()
    monkeypatch.setattr("app.mods.metadata.save_removed_ini", lambda *_: pytest.fail(
        "an unauthorized folder reached metadata persistence"))
    assert "native folder picker" in api.remove_ini(str(tmp_path), "Part.ini")["error"]
    assert not (tmp_path / ".mod_viewer.json").exists()


def test_load_asset_clears_loaded_mod_state_before_transition(monkeypatch):
    api = ModViewerAPI()
    calls = []
    monkeypatch.setattr(
        api._mod_preview, "clear_loaded_model",
        lambda: calls.append("clear"))
    monkeypatch.setattr(
        api._asset_preview, "load_asset",
        lambda path: calls.append(("asset", path)) or {"ok": True},
    )

    assert api.load_asset("asset") == {"ok": True}
    assert calls == ["clear", ("asset", "asset")]


def test_texture_save_forwards_targets_and_usage(monkeypatch):
    api = ModViewerAPI()
    calls = []
    monkeypatch.setattr(
        api._mod_preview, "save_texture_color",
        lambda *args, **kwargs: calls.append((args, kwargs))
        or {"status": "ok"},
    )
    targets = [{"semantic_key": "Component01-1", "metadata_key": "Component01::one",
                "adjustment": {"hue": 30}}]
    usage = [{
        "semantic_key": "Component01-1",
        "texture_keys": {
            "diffuse": "diffuse::component01.dds", "normal_map": None,
            "normal_data": None, "light_map": None,
            "material_map": None, "emission_map": None,
        },
    }]

    result = api.save_texture_color(
        "mod", "diffuse::component01.dds", targets, usage)

    assert result == {"status": "ok"}
    assert calls[0][0] == ("mod", "diffuse::component01.dds", targets, usage)
    assert callable(calls[0][1]["progress_callback"])


def test_humanoid_control_rig_methods_forward_through_preview(monkeypatch):
    api = ModViewerAPI()
    calls = []
    monkeypatch.setattr(
        api._mod_preview, "save_humanoid_control_rig",
        lambda *args: calls.append(("save", args)) or {"saved": True})
    monkeypatch.setattr(
        api._mod_preview, "clear_humanoid_control_rig",
        lambda *args: calls.append(("clear", args)) or {"saved": True})

    value = {"version": 1, "controls": {}}
    assert api.save_humanoid_control_rig("mod", value) == {"saved": True}
    assert api.clear_humanoid_control_rig("mod") == {"saved": True}
    assert calls == [("save", ("mod", value)), ("clear", ("mod",))]


def test_texture_save_progress_event_includes_request_id_and_is_best_effort():
    api = ModViewerAPI()
    captured = []

    class Window:
        def run_js(self, script):
            captured.append(script)

    def save(*_args, **kwargs):
        kwargs["progress_callback"]({
            "stage": "processing", "mip": 0, "mip_count": 1,
            "completed_blocks": 3, "total_blocks": 7,
        })
        return {"status": "ok"}

    api._mod_preview.save_texture_color = save
    api._window = Window()
    result = api.save_texture_color(
        "mod", "diffuse::component01.dds", [], [], "request-7")

    assert result == {"status": "ok"}
    assert len(captured) == 1
    assert "mod-viewer-texture-save-progress" in captured[0]
    assert '"request_id":"request-7"' in captured[0]
    assert '"completed_blocks":3' in captured[0]

    class BrokenWindow:
        def run_js(self, _script):
            raise RuntimeError("closed WebView")

    api._window = BrokenWindow()
    assert api.save_texture_color(
        "mod", "diffuse::component01.dds", [], [], "request-8") == {"status": "ok"}


def test_set_fullscreen_toggles_the_native_window_only_on_a_state_change():
    api = ModViewerAPI()
    assert api.set_fullscreen(True) == {"error": "No window", "value": False}

    toggles = []

    class Window:
        def toggle_fullscreen(self):
            toggles.append(len(toggles))

    api._window = Window()
    assert api.set_fullscreen(True) == {"value": True}
    assert api.set_fullscreen(True) == {"value": True}
    assert api.set_fullscreen(False) == {"value": False}
    assert api.set_fullscreen(False) == {"value": False}
    assert len(toggles) == 2

    class BrokenWindow:
        def toggle_fullscreen(self):
            raise RuntimeError("window closed")

    api._window = BrokenWindow()
    assert api.set_fullscreen(True) == {"error": "window closed", "value": False}


def test_menu_delete_requires_native_authorized_mod(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "config_path", lambda: str(tmp_path / "config.json"))
    api = ModViewerAPI()
    calls = []
    monkeypatch.setattr("app.bridge.api.toggle_api.delete_menu_toggles", lambda folder: calls.append(folder) or {"ok": True})
    with pytest.raises(PermissionError):
        api.delete_menu_toggles(str(tmp_path))
    assert calls == []
    authorized = api._access.remember_mod_picker_selection(str(tmp_path))
    assert api.delete_menu_toggles(str(tmp_path)) == {"ok": True}
    assert calls == [authorized]
