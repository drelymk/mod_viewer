import json
from pathlib import Path
import threading

import pytest

from app.assets import folders as asset_folders
from app.assets import index as asset_index
from app.assets.game_extract import archive_runtime, backends, nte
from app.bridge.rig_extraction import RigExtraction
from app.bridge.registry import AssetFolderRegistry
from app.settings import game_folders, paths

KEY = "0x" + "cd" * 32
CHARACTER = {"id": "synthetic_a", "meshes": ["Client/Content/Characters/Player/synthetic_a/skin"]}


class Access:
    def was_picker_selected(self, _path):
        return True

    def refresh_asset_roots(self, _entries):
        pass

    def grant_asset_folder(self, _path):
        pass


class FakeRig:
    """Stands in for the native grants: tokens resolve only to the synthetic game and mappings."""

    def __init__(self, game, mappings):
        self.game, self.mappings = str(game), str(mappings)

    def resolve_source(self, kind, folder_token, mappings_token, key, key_manifest_token=None):
        if folder_token != "folder-token" or mappings_token != "mapping-token":
            raise ValueError("Choose the game folder through the native picker first.")
        return {"path": self.game, "mappings": self.mappings, "key": archive_runtime.validate_key(key)}

    def saved_source_values(self, kind):
        saved = game_folders.load_game_source(kind)
        if not saved["path"] or not saved["mappings"] or not saved["key"]:
            raise ValueError("Choose the game folder, mappings file and AES key for this Asset Folder first.")
        return saved


class FakeClient:
    def __init__(self, source):
        self.source, self.closed = source, False

    def close(self):
        self.closed = True


class FakeBackend:
    game_source = True

    def __init__(self):
        self.characters = [CHARACTER]
        self.clients = []
        self.error = None

    def open_source_client(self, source, work, cancel):
        assert Path(work).is_dir() and isinstance(cancel, threading.Event)
        self.clients.append(FakeClient(source))
        return self.clients[-1]

    def list_characters(self, client, cancel):
        if self.error:
            raise ValueError(self.error)
        return list(self.characters)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"version": 1, "modFolders": []}), encoding="utf-8")
    monkeypatch.setattr(paths, "config_path", lambda: str(config))
    backend = FakeBackend()
    monkeypatch.setattr(nte, "open_source_client", backend.open_source_client)
    monkeypatch.setattr(nte, "list_characters", backend.list_characters)
    game, mappings = tmp_path / "game", tmp_path / "game.usmap"
    (game / "Paks").mkdir(parents=True)
    (game / "Paks" / "base.pak").write_bytes(b"archive")
    mappings.write_bytes(b"\xc4\x30payload")
    folder = tmp_path / "assets"
    folder.mkdir()
    registry = AssetFolderRegistry(Access(), rig_extraction=FakeRig(game, mappings))
    return registry, backend, folder


GAME = {"folder": "folder-token", "mappings": "mapping-token", "key": KEY}


def test_game_folder_shares_discovery_and_only_settings_refreshes_it(setup, monkeypatch):
    registry, backend, folder = setup

    response = registry.add_asset_folder("NTE", str(folder), GAME)

    assert "error" not in response
    assert "characterCount" not in response["folders"][0]["index"]
    assert "characters" not in asset_index.load_index("NTE", str(folder))
    assert registry.list_game_characters(str(folder))["characters"] == [CHARACTER]
    cache, = Path(paths.asset_index_dir()).glob("game-nte-*.json")
    assert KEY not in cache.read_text(encoding="utf8")
    other = folder.parent / "other"
    other.mkdir()
    assert "error" not in registry.add_asset_folder("NTE", str(other), GAME)
    assert len(backend.clients) == 1
    saved = game_folders.load_game_source("NTE")
    assert saved["key"] == KEY and saved["path"] and saved["mappings"]
    assert all(client.closed for client in backend.clients)

    backend.characters = [CHARACTER, {"id": "synthetic_b", "meshes": ["Client/Content/Characters/Player/synthetic_b/skin"]}]
    response = registry.rebuild_asset_index(str(folder))

    assert "error" not in response
    assert len(backend.clients) == 1
    assert registry.list_game_characters(str(folder))["characters"] == [CHARACTER]
    rig = RigExtraction(None)
    assert rig.index_status("NTE") == {"state": "ready", "characters": 1, "meshes": 1}
    assert all(backends.capabilities()[kind]["index"] for kind in ("NTE", "SVP"))
    monkeypatch.setattr(threading.Thread, "start", lambda thread: thread.run())
    job = rig.start_index("NTE")
    assert rig.status(job["job_id"])["status"] == "complete"
    assert len(backend.clients) == 2
    for root in (folder, other):
        assert registry.list_game_characters(str(root))["characters"] == backend.characters
    assert rig.index_status("NTE")["characters"] == 2
    cache.unlink()
    assert rig.index_status("NTE")["state"] == "missing"
    assert "error" not in registry.rebuild_asset_index(str(folder))
    assert not cache.exists()
    assert "Settings" in registry.list_game_characters(str(folder))["error"]


@pytest.mark.parametrize("game, message", [
    (None, "Choose the game folder"),
    ({"folder": "wrong-token", "mappings": "mapping-token", "key": KEY}, "native picker"),
    ({"folder": "folder-token", "mappings": "mapping-token", "key": "0x" + "cd" * 31 + "zz"}, "AES key"),
    ({"folder": "folder-token", "mappings": "mapping-token"}, "Enter the AES key"),
])
def test_rejected_game_sources_persist_nothing_and_never_echo_the_key(setup, game, message):
    registry, _backend, folder = setup

    response = registry.add_asset_folder("NTE", str(folder), game)

    assert message in response["error"]
    assert "cd" * 31 not in response["error"]
    assert asset_folders.load_registry() == []
    assert game_folders.load_game_source("NTE")["key"] is None


def test_character_listing_failure_is_reported_without_the_key(setup):
    registry, backend, folder = setup
    backend.error = "Game data could not be extracted."

    response = registry.add_asset_folder("NTE", str(folder), GAME)

    assert response["error"] == "Game data could not be extracted."
    assert KEY not in json.dumps(response)
    assert asset_folders.load_registry() == []
    assert all(client.closed for client in backend.clients)


def test_extraction_refuses_characters_that_are_not_listed(setup):
    registry, _backend, folder = setup
    assert "error" not in registry.add_asset_folder("NTE", str(folder), GAME)

    response = registry.extract_game_asset(str(folder), "synthetic_a", "missing_character")

    assert response == {"error": "Choose a character from the game list."}
    assert not any(path.name.startswith(".asset-extract-") for path in folder.iterdir())
