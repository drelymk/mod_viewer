import json
from pathlib import Path

import pytest

from app.assets import index as asset_index
from app.assets.game_extract import archive_index, nte
from app.settings import paths

CHARACTERS = [{"id": "synthetic_a", "meshes": ["Client/Content/Characters/Player/synthetic_a/skin"]}]


def _isolate_config(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"version": 1, "modFolders": []}), encoding="utf-8")
    monkeypatch.setattr(paths, "config_path", lambda: str(config))
    root = tmp_path / "assets"
    root.mkdir()
    return str(root)


def test_rebuild_drops_legacy_picker_snapshot(tmp_path, monkeypatch):
    root = _isolate_config(tmp_path, monkeypatch)
    index = asset_index.build_index("NTE", root, allow_empty=True)
    asset_index.save_index(index)
    file = Path(asset_index.index_path("NTE", root))
    file.write_text(json.dumps(dict(index, characters=CHARACTERS)), encoding="utf8")
    assert "characters" not in asset_index.load_index("NTE", root)
    assert "characterCount" not in asset_index.index_status("NTE", root)
    asset_index.save_index(asset_index.build_index("NTE", root, allow_empty=True))
    assert "characters" not in json.loads(file.read_bytes())


@pytest.mark.parametrize("characters", [
    "synthetic",
    ["synthetic"],
    [{"id": "", "meshes": ["m"]}],
    [{"id": "x" * 201, "meshes": ["m"]}],
    [{"meshes": ["m"]}],
    [{"id": "a", "meshes": []}],
    [{"id": "a", "meshes": [1]}],
    [{"id": "a", "meshes": ["m"] * 65}],
    [{"id": "a", "meshes": ["m"]}] * 2001,
])
def test_invalid_character_lists_are_rejected(tmp_path, characters):
    file = tmp_path / "catalog.json"
    file.write_text(json.dumps(dict(characters=characters)), encoding="utf8")
    assert archive_index._read(file, nte._catalog.spec) is None
