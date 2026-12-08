import json
from pathlib import Path

import pytest

from app.assets import index as asset_index
from app.settings import paths

CHARACTERS = [{"id": "synthetic_a", "meshes": ["Client/Content/Characters/Player/synthetic_a/skin"]}]


def _isolate_config(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"version": 1, "modFolders": []}), encoding="utf-8")
    monkeypatch.setattr(paths, "config_path", lambda: str(config))
    root = tmp_path / "assets"
    root.mkdir()
    return str(root)


def test_characters_are_stored_carried_over_on_rebuild_and_replaced(tmp_path, monkeypatch):
    root = _isolate_config(tmp_path, monkeypatch)

    first = asset_index.build_index("NTE", root, allow_empty=True, characters=CHARACTERS)
    asset_index.save_index(first)
    assert first["characters"] == CHARACTERS
    assert asset_index.index_status("NTE", root)["characterCount"] == 1

    rebuilt = asset_index.build_index("NTE", root, allow_empty=True)
    asset_index.save_index(rebuilt)
    assert rebuilt["characters"] == CHARACTERS
    assert asset_index.index_status("NTE", root)["characterCount"] == 1

    replaced = asset_index.build_index("NTE", root, allow_empty=True, characters=[])
    asset_index.save_index(replaced)
    assert replaced["characters"] == []
    assert asset_index.index_status("NTE", root)["characterCount"] == 0


def test_index_without_characters_has_no_character_key(tmp_path, monkeypatch):
    root = _isolate_config(tmp_path, monkeypatch)

    index = asset_index.build_index("NTE", root, allow_empty=True)
    asset_index.save_index(index)

    assert "characters" not in index
    assert "characterCount" not in asset_index.index_status("NTE", root)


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
def test_invalid_character_lists_are_rejected_before_saving(tmp_path, monkeypatch, characters):
    root = _isolate_config(tmp_path, monkeypatch)

    with pytest.raises(asset_index.AssetIndexError):
        asset_index.build_index("NTE", root, allow_empty=True, characters=characters)
    assert asset_index.index_status("NTE", root) == {"status": "missing"}


def test_tampered_character_list_makes_the_saved_index_invalid(tmp_path, monkeypatch):
    root = _isolate_config(tmp_path, monkeypatch)
    asset_index.save_index(asset_index.build_index("NTE", root, allow_empty=True, characters=CHARACTERS))
    filename = Path(asset_index.index_path("NTE", root))
    value = json.loads(filename.read_text(encoding="utf-8"))
    value["characters"] = [{"id": "a", "meshes": []}]
    filename.write_text(json.dumps(value), encoding="utf-8")

    assert asset_index.index_status("NTE", root) == {"status": "invalid"}
