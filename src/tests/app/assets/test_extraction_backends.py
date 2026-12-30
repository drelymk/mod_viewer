"""Game capability selection and bundled helper integrity."""

import hashlib
import json
import threading
from types import SimpleNamespace

import pytest

from app.assets.game_extract import runtime
from app.bridge.rig_extraction import RigExtraction
from app.settings import paths
from .test_game_extraction import fixture


@pytest.mark.parametrize("game_kind", ["GIMI"])
def test_game_adapters_scope_grants_and_reject_unavailable_jobs(tmp_path, monkeypatch, game_kind):
    from app.assets.game_extract import backends
    from core.games import registry

    assert set(backends._ADAPTERS) == registry.ASSET_EXTRACTION_BACKENDS
    assert backends.capabilities() == {
        kind: {"extraction": True, "index": True} for kind in registry.asset_types()
    }
    root, asset, record, _, _ = fixture(tmp_path)
    # Every shipped game has an adapter; an unregistered one keeps folder selection only.
    monkeypatch.delitem(backends._ADAPTERS, "gi")
    monkeypatch.setattr(paths, "config_path", lambda: str(tmp_path / "config.json"))
    game = tmp_path / "game"
    game.mkdir()
    (game / "data.pak").write_bytes(b"archive")
    kind = game_kind
    service = RigExtraction(lambda _: (str(asset), dict(type=kind, path=str(root)), {}, record))
    window = SimpleNamespace(create_file_dialog=lambda *_: [str(game)])
    other = service.pick_game(window, game_kind)
    assert other["kind"] == game_kind and service.saved_game(game_kind)["path"] == str(game)
    assert service.saved_game("WWMI") is None
    assert service.index_status(game_kind)["state"] == "unsupported"
    assert service.start_index(game_kind)["error_code"] == "gameExtract.unavailable"
    assert service.start(str(asset), other["token"])["error_code"] == "gameExtract.unavailable"
    assert not service._jobs and not (asset / "Rig.json").exists()
    kind = "WWMI"
    assert "error" in service.start(str(asset), other["token"])
    assert not service._jobs
    # A newly registered adapter routes through the same folder and job lifecycle.
    monkeypatch.setitem(backends._ADAPTERS, "gi", backends.backend_for("WWMI"))
    assert backends.capabilities()[game_kind] == dict(extraction=True, index=True)
    assert service.index_status(game_kind)["state"] == "missing"
    with pytest.raises(ValueError, match="Unknown"):
        service.pick_game(window, "Other")


def test_bundled_runtime_pin_integrity_and_containment(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    required = ("ModViewer.GameExtract.exe", "CUE4Parse.dll", "CUE4Parse-Conversion.dll", "CUE4Parse-Natives.dll",
                "oodle-data-shared.dll", "zlib-ng2.dll", "vcruntime140.dll", "keys.json", "ModViewer.GameExtract.deps.json", "ModViewer.GameExtract.runtimeconfig.json")
    files = {}
    for name in required:
        (bundle / name).write_bytes(b"synthetic runtime")
        files[name] = hashlib.sha256(b"synthetic runtime").hexdigest()
    record = dict(version=runtime.VERSION, parser=runtime.PARSER_COMMIT, files=files)
    manifest = bundle / "runtime.json"
    manifest.write_text(json.dumps(record))
    assert runtime.ensure_runtime(threading.Event(), bundle) == bundle / required[0]
    (bundle / "keys.json").write_bytes(b"modified keys")
    with pytest.raises(ValueError, match="checksum"):
        runtime.ensure_runtime(threading.Event(), bundle)
    (bundle / "keys.json").write_bytes(b"synthetic runtime")
    key_digest = files.pop("keys.json")
    manifest.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="Incomplete"):
        runtime.ensure_runtime(threading.Event(), bundle)
    files["keys.json"] = key_digest
    manifest.write_text(json.dumps(record))
    (bundle / required[0]).write_bytes(b"modified")
    with pytest.raises(ValueError, match="checksum"):
        runtime.ensure_runtime(threading.Event(), bundle)
    (bundle / required[0]).write_bytes(b"synthetic runtime")
    files["../outside.dll"] = files[required[0]]
    manifest.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="Unsafe"):
        runtime.ensure_runtime(threading.Event(), bundle)
    files.pop("../outside.dll")
    record["version"] = "unsupported"
    manifest.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="version"):
        runtime.ensure_runtime(threading.Event(), bundle)
