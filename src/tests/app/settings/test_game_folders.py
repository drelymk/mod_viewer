import json

import pytest

from app.assets.game_extract import archive_runtime
from app.bridge.api import ModViewerAPI
from app.settings import game_folders, paths


def test_game_folders_persist_without_losing_other_config(tmp_path, monkeypatch):
    filename = tmp_path / "config.json"
    filename.write_text(json.dumps({
        "version": 1, "modFolders": [], "viewerPreferences": {"grid": False}}), encoding="utf-8")
    monkeypatch.setattr(paths, "config_path", lambda: str(filename))
    first, second = str(tmp_path / "one"), str(tmp_path / "two")

    assert game_folders.load_game_folders() == {}
    game_folders.save_game_folder("WWMI", first)
    assert game_folders.save_game_folder("GIMI", second) == {"WWMI": first, "GIMI": second}
    assert game_folders.save_game_folder("WWMI", None) == {"GIMI": second}
    stored = json.loads(filename.read_text(encoding="utf-8"))
    assert stored["viewerPreferences"] == {"grid": False}
    assert stored["gameFolders"] == {"GIMI": {"path": second}}
    game_folders.save_game_folder("GIMI", None)
    assert "gameFolders" not in json.loads(filename.read_text(encoding="utf-8"))


@pytest.mark.parametrize("kind, path", [("Other", "C:/game"), ("WWMI", "relative"), ("WWMI", 5)])
def test_game_folders_reject_unknown_kinds_and_non_absolute_paths(tmp_path, monkeypatch, kind, path):
    monkeypatch.setattr(paths, "config_path", lambda: str(tmp_path / "config.json"))
    with pytest.raises(ValueError):
        game_folders.save_game_folder(kind, path)


def test_default_animation_lives_under_each_game_entry_next_to_its_folder(tmp_path, monkeypatch):
    filename = tmp_path / "config.json"
    legacy = str(tmp_path / "legacy-game")
    filename.write_text(json.dumps({
        "version": 1, "modFolders": [], "viewerPreferences": {"grid": False},
        "gameFolders": {"GIMI": legacy}}), encoding="utf-8")
    monkeypatch.setattr(paths, "config_path", lambda: str(filename))
    api = ModViewerAPI()

    assert api.get_game_folders() == {"value": {"GIMI": legacy}}
    assert api.get_game_default_animations() == {"value": {}}
    assert api.set_game_settings("GIMI", {"defaultAnimation": "  Idle  "}) == {"value": {"GIMI": "Idle"}}
    assert api.set_game_settings("WWMI", {"defaultAnimation": "Run"}) == {"value": {"GIMI": "Idle", "WWMI": "Run"}}
    stored = json.loads(filename.read_text(encoding="utf-8"))
    assert stored["viewerPreferences"] == {"grid": False}
    assert stored["gameFolders"] == {
        "GIMI": {"path": legacy, "Settings": {"DefaultAni": "Idle"}},
        "WWMI": {"Settings": {"DefaultAni": "Run"}}}
    assert api.get_game_folders() == {"value": {"GIMI": legacy}}

    assert api.clear_game_directory("GIMI") == {"value": {}}
    assert api.get_game_default_animations() == {"value": {"GIMI": "Idle", "WWMI": "Run"}}
    assert api.set_game_settings("GIMI", {"defaultAnimation": "   "}) == {"value": {"WWMI": "Run"}}
    assert api.set_game_settings("WWMI", {"defaultAnimation": ""}) == {"value": {}}
    stored = json.loads(filename.read_text(encoding="utf-8"))
    assert stored["viewerPreferences"] == {"grid": False}
    assert "gameFolders" not in stored


@pytest.mark.parametrize("kind, name", [("Other", "Idle"), ("WWMI", 5), ("GIMI", "x" * 501)])
def test_default_animation_rejects_invalid_input_and_persists_nothing(tmp_path, monkeypatch, kind, name):
    filename = tmp_path / "config.json"
    filename.write_text(json.dumps({"version": 1, "modFolders": []}), encoding="utf-8")
    monkeypatch.setattr(paths, "config_path", lambda: str(filename))

    assert "error" in ModViewerAPI().set_game_settings(kind, {"defaultAnimation": name})
    assert "gameFolders" not in json.loads(filename.read_text(encoding="utf-8"))


def test_api_selects_and_clears_game_directories(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "config_path", lambda: str(tmp_path / "config.json"))
    folder = tmp_path / "zzmi-game"
    folder.mkdir()

    class Window:
        def create_file_dialog(self, *_):
            return [str(folder)]

    api = ModViewerAPI()
    api._window = Window()
    assert "error" in api.select_game_directory("ZZMI")
    assert api.get_game_folders() == {"value": {}}
    blocks = folder / "ZenlessZoneZero_Data/StreamingAssets/Blocks"
    blocks.mkdir(parents=True)
    assert "error" in api.select_game_directory("ZZMI")
    assert api.get_game_folders() == {"value": {}}
    (blocks / "archive01.blk").write_bytes(b"synthetic archive")
    assert api.select_game_directory("ZZMI") == {"value": {"ZZMI": str(folder.resolve())}}
    assert api.get_game_folders() == {"value": {"ZZMI": str(folder.resolve())}}
    assert "error" in api.select_game_directory("Other")
    assert api.select_game_directory("WWMI")["error"]
    assert api.get_game_folders() == {"value": {"ZZMI": str(folder.resolve())}}
    assert api.get_saved_game_folder("WWMI") is None
    assert api.clear_game_directory("ZZMI") == {"value": {}}


GAME_KEY = "0x" + "1f" * 32


def test_game_source_saves_together_and_keeps_other_settings(tmp_path, monkeypatch):
    filename = tmp_path / "config.json"
    filename.write_text(json.dumps({"version": 1, "modFolders": []}), encoding="utf-8")
    monkeypatch.setattr(paths, "config_path", lambda: str(filename))
    folder, mappings = str(tmp_path / "game"), str(tmp_path / "game.usmap")

    assert game_folders.load_game_source("NTE") == {"path": None, "key": None, "mappings": None}
    assert game_folders.save_game_source("NTE", folder, GAME_KEY, mappings) == {"NTE": folder}
    assert game_folders.load_game_source("NTE") == {"path": folder, "key": GAME_KEY, "mappings": mappings}
    game_folders.save_game_settings("NTE", default_animation="Idle")
    game_folders.save_game_folder("WWMI", str(tmp_path / "wwmi"))
    stored = json.loads(filename.read_text(encoding="utf-8"))["gameFolders"]
    assert stored["NTE"] == {"path": folder, "Settings": {
        "AesKey": GAME_KEY, "Mappings": mappings, "DefaultAni": "Idle"}}

    game_folders.save_game_settings("NTE", default_animation="  ")
    game_folders.save_game_folder("NTE", None)
    assert game_folders.load_game_source("NTE") == {"path": None, "key": GAME_KEY, "mappings": mappings}
    assert json.loads(filename.read_text(encoding="utf-8"))["gameFolders"]["NTE"] == {
        "Settings": {"AesKey": GAME_KEY, "Mappings": mappings}}


@pytest.mark.parametrize("key, mappings", [
    ("0x" + "1f" * 31, "MAPPINGS"),
    ("1f" * 32, "MAPPINGS"),
    ("0X" + "1f" * 32, "MAPPINGS"),
    (GAME_KEY, "relative.usmap"),
])
def test_game_source_rejects_invalid_values_and_persists_nothing(tmp_path, monkeypatch, key, mappings):
    filename = tmp_path / "config.json"
    filename.write_text(json.dumps({"version": 1, "modFolders": []}), encoding="utf-8")
    monkeypatch.setattr(paths, "config_path", lambda: str(filename))
    if mappings == "MAPPINGS":
        mappings = str(tmp_path / "game.usmap")

    with pytest.raises(ValueError) as error:
        game_folders.save_game_source("NTE", str(tmp_path / "game"), key, mappings)
    assert key not in str(error.value)
    assert "gameFolders" not in json.loads(filename.read_text(encoding="utf-8"))


def test_game_settings_save_only_profile_listed_settings_in_one_write(tmp_path, monkeypatch):
    filename = tmp_path / "config.json"
    filename.write_text(json.dumps({"version": 1, "modFolders": []}), encoding="utf-8")
    monkeypatch.setattr(paths, "config_path", lambda: str(filename))
    mappings = tmp_path / "game.usmap"
    mappings.write_bytes(archive_runtime.MAPPINGS_MAGIC + b"\0" * 8)
    api = ModViewerAPI()
    grant = api._rig_extraction._grant_mappings(str(mappings), "NTE")

    result = api.set_game_settings("NTE", {"defaultAnimation": "Idle", "aesKey": f" {GAME_KEY} ", "mappingsToken": grant["token"]})
    assert result == {"value": {"NTE": "Idle"}}
    assert game_folders.load_game_source("NTE") == {"path": None, "key": GAME_KEY, "mappings": grant["path"]}

    # A game whose profile lists no key or mappings setting rejects them and persists nothing.
    before = filename.read_text(encoding="utf-8")
    assert "error" in api.set_game_settings("GIMI", {"aesKey": GAME_KEY})
    assert "error" in api.set_game_settings("NTE", {"mappingsToken": "forged"})
    assert "error" in api.set_game_settings("NTE", {"unknown": 1})
    bad_key = api.set_game_settings("NTE", {"defaultAnimation": "Run", "aesKey": "0x12"})
    assert "error" in bad_key and "0x12" not in bad_key["error"]
    assert filename.read_text(encoding="utf-8") == before

    api.set_game_settings("NTE", {"aesKey": " ", "mappingsToken": None, "defaultAnimation": ""})
    assert game_folders.load_game_source("NTE") == {"path": None, "key": None, "mappings": None}
