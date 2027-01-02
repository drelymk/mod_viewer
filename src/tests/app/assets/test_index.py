import builtins
import json
import os
from pathlib import Path

import pytest

from app.assets import folders as asset_folders
from app.settings import paths as paths
from app.bridge.api import ModViewerAPI
from app.assets.index import (
    AssetIndexError,
    IndividualAssetError,
    NoValidAssetsError,
    build_index,
    index_path,
    index_status,
    load_index,
    lookup_geometry,
    normalize_geometry_hash,
)
from tests.support.asset_data import gimi_asset_root, wwmi_asset_root, write_json


def _config(tmp_path, asset_entries=None):
    filename = str(tmp_path / "config.json")
    with open(filename, "w", encoding="utf-8") as stream:
        json.dump({"version": 1, "modFolders": [],
                   "assetFolders": asset_entries or []}, stream)
    return filename


@pytest.mark.parametrize("value, expected", [
    ("A1A1A1A1", "a1a1a1a1"), ("0xa1a1a1a1", "a1a1a1a1"),
    ("not-a-hash", None), ("123", None),
])
def test_geometry_hash_normalization(value, expected):
    assert normalize_geometry_hash(value) == expected


@pytest.mark.parametrize("change", ["unmarked", "foreign_format", "position_mismatch", "component_mismatch",
                                 "non_hash_folder", "deeper_folder"])
@pytest.mark.parametrize("asset_type", ["GIMI", "ZZMI"])
def test_hash_object_folders_require_explicit_consistent_metadata(tmp_path, change, asset_type):
    root = tmp_path / "library"
    directory = root / "Sample" / ("ObjectA" if change == "non_hash_folder" else "11111111")
    if change == "deeper_folder":
        directory = root / "Sample" / "nested" / "11111111"
    document = {"format": "mod-viewer", "layout": "geometry-objects", "position_vb": "11111111",
                "components": [{"component_name": "Surface", "position_vb": "11111111", "ib": "22222222",
                                "object_indexes": [0], "object_index_counts": [3]}]}
    if change == "unmarked":
        del document["layout"]
    elif change == "foreign_format":
        document["format"] = "other"
    elif change == "position_mismatch":
        document["position_vb"] = "33333333"
    elif change == "component_mismatch":
        document["components"][0]["position_vb"] = "33333333"
    write_json(directory / "hash.json", document)
    with pytest.raises(NoValidAssetsError):
        build_index(asset_type, str(root))


@pytest.mark.parametrize("asset_type,invalid,group", [
    (asset_type, invalid, group)
    for asset_type in ("GIMI", "ZZMI")
    for invalid, group in (("json", ""), ("layout", "PlayerCharacterData"),
                           ("geometry", ""), ("json", "PlayerCharacterData"))
])
def test_geometry_object_metadata_reads_once_per_build_and_recovers_siblings(tmp_path, monkeypatch, asset_type, invalid, group):
    root = tmp_path / "library"
    asset = root / group / "Sample"
    markers = [asset / identity / "hash.json" for identity in ("11111111", "22222222")]
    document = {"format": "mod-viewer", "layout": "geometry-objects", "position_vb": "11111111",
                "components": [{"component_name": "Surface", "position_vb": "11111111", "ib": "33333333",
                                "object_indexes": [0], "object_index_counts": [3]}]}
    write_json(markers[0], document)
    markers[1].parent.mkdir(parents=True)
    sibling = json.loads(json.dumps(document))
    sibling["position_vb"] = sibling["components"][0]["position_vb"] = "22222222"
    sibling["components"][0]["ib"] = "44444444"
    if invalid == "json":
        markers[1].write_text("{", encoding="utf-8")
    elif invalid == "layout":
        write_json(markers[1], dict(sibling, position_vb="55555555"))
    else:
        broken = json.loads(json.dumps(sibling))
        broken["components"][0]["ib"] = "invalid"
        write_json(markers[1], broken)
    reads = []
    original_open = builtins.open

    def counted(filename, *args, **kwargs):
        if Path(filename) in markers:
            reads.append(Path(filename))
        return original_open(filename, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", counted)
    first = build_index(asset_type, str(root))
    assert first["stats"]["assetCount"] == first["stats"]["geometryHashCount"] == 1
    assert first["stats"]["skippedCount"] == 1
    warning, = first["warnings"]
    assert warning["path"] == markers[1].relative_to(root).as_posix() and warning["reason"]
    assert reads == markers
    document["components"][0]["object_index_counts"] = [6]
    write_json(markers[0], document)
    second = build_index(asset_type, str(root))
    assert second["assets"][0]["geometry"][0]["ranges"] == [{"firstIndex": 0, "indexCount": 6}]
    assert reads == markers * 2
    write_json(markers[1], sibling)
    repaired = build_index(asset_type, str(root))
    assert repaired["stats"]["geometryHashCount"] == 2
    assert repaired["stats"]["skippedCount"] == 0 and not repaired.get("warnings")
    assert reads == markers * 3
    markers[1].write_text("{", encoding="utf-8")
    write_json(root / "Other" / "11111111" / "hash.json", document)
    excluded = build_index(asset_type, str(root), exclude_paths=(str(asset),))
    assert excluded["stats"]["assetCount"] == 1
    assert excluded["assets"][0]["path"] == "Other"
    assert excluded["stats"]["skippedCount"] == 0 and not excluded.get("warnings")


def test_invalid_cache_is_reported_without_rebuilding(tmp_path, monkeypatch):
    root = gimi_asset_root(tmp_path)
    config = _config(tmp_path)
    monkeypatch.setattr(paths, "config_path", lambda: config)
    filename = index_path("GIMI", str(root))
    os.makedirs(os.path.dirname(filename), exist_ok=True)
    write_json(Path(filename), {"version": 1, "type": "GIMI",
                           "root": asset_folders.normalize_path(str(root))})

    assert index_status("GIMI", str(root)) == {"status": "invalid"}


def test_gimi_index_merges_ranges_and_builds_reverse_lookup(tmp_path, monkeypatch):
    root = gimi_asset_root(tmp_path)
    (root / "Notes").mkdir()
    broken = root / "Broken"
    broken.mkdir()
    (broken / "hash.json").write_text("{", encoding="utf-8")

    index = build_index("GIMI", str(root))

    assert index["stats"] == {
        "assetCount": 1,
        "geometryRecordCount": 1,
        "geometryHashCount": 1,
        "skippedCount": 2,
    }
    geometry = index["assets"][0]["geometry"][0]
    assert geometry["hash"] == "a1a1a1a1"
    assert geometry["ranges"] == [
        {"firstIndex": 0, "indexCount": 10},
        {"firstIndex": 20, "indexCount": 5},
        {"firstIndex": 40, "indexCount": None},
    ]
    assert lookup_geometry(index, "0XA1A1A1A1") == [{"asset": 0, "geometry": 0}]
    assert index["warnings"][0]["path"] == "Broken"

    config = _config(tmp_path)
    monkeypatch.setattr(paths, "config_path", lambda: config)
    from app.assets.index import save_index
    save_index(index)
    assert load_index("GIMI", str(root))["stats"] == index["stats"]
    assert index_status("GIMI", str(root))["status"] == "ready"


def test_index_cache_is_isolated_and_tracks_replacement_and_deletion(
        tmp_path, monkeypatch):
    root = gimi_asset_root(tmp_path)
    config = _config(tmp_path)
    monkeypatch.setattr(paths, "config_path", lambda: config)
    index = build_index("GIMI", str(root))
    from app.assets.index import (
        delete_index, restore_index, save_index, snapshot_index,
    )
    filename = save_index(index)
    snapshot = snapshot_index("GIMI", str(root))
    load_calls = 0
    original_load = json.load

    def count_loads(*args, **kwargs):
        nonlocal load_calls
        if getattr(args[0], "name", None) == filename:
            load_calls += 1
        return original_load(*args, **kwargs)

    monkeypatch.setattr(json, "load", count_loads)

    first = load_index("GIMI", str(root))
    first["stats"]["assetCount"] = 999
    assert load_index("GIMI", str(root))["stats"]["assetCount"] == 1
    assert load_calls == 1

    original_stat = os.stat(filename)
    replacement = snapshot.replace(b'"assetCount": 1', b'"assetCount": 2')
    replacement_path = tmp_path / "replacement-index.json"
    replacement_path.write_bytes(replacement)
    os.utime(replacement_path, ns=(original_stat.st_atime_ns,
                                   original_stat.st_mtime_ns))
    os.replace(replacement_path, filename)
    assert load_index("GIMI", str(root))["stats"]["assetCount"] == 2
    assert load_calls == 2

    replacement_path.write_bytes(b"{")
    os.replace(replacement_path, filename)
    with pytest.raises(AssetIndexError):
        load_index("GIMI", str(root))

    delete_index("GIMI", str(root))
    assert load_index("GIMI", str(root)) is None
    restore_index("GIMI", str(root), snapshot)
    assert load_index("GIMI", str(root))["stats"]["assetCount"] == 1
    restore_index("GIMI", str(root), None)
    assert load_index("GIMI", str(root)) is None


def test_index_cache_does_not_fail_a_read_when_file_is_deleted(
        tmp_path, monkeypatch):
    from app.assets.index import save_index

    root = gimi_asset_root(tmp_path)
    config = _config(tmp_path)
    monkeypatch.setattr(paths, "config_path", lambda: config)
    filename = save_index(build_index("GIMI", str(root)))
    original_load = json.load

    def delete_after_read(stream, *args, **kwargs):
        value = original_load(stream, *args, **kwargs)
        if getattr(stream, "name", None) == filename:
            stream.close()
            os.remove(filename)
        return value

    monkeypatch.setattr(json, "load", delete_after_read)
    assert load_index("GIMI", str(root))["stats"]["assetCount"] == 1
    assert load_index("GIMI", str(root)) is None


def test_zzmi_uses_optional_index_counts(tmp_path):
    root = tmp_path / "zzmi"
    asset01 = root / "Asset01"
    asset01.mkdir(parents=True)
    write_json(asset01 / "hash.json", [{
        "ib": "11223344", "object_indexes": [0, 16],
    }])

    index = build_index("ZZMI", str(root))

    assert index["stats"]["assetCount"] == 1
    assert [item["indexCount"] for item in
            index["assets"][0]["geometry"][0]["ranges"]] == [None, None]


def test_gimi_accepts_known_category_and_weapon_layouts(tmp_path):
    root = tmp_path / "full-gimi"
    player = root / "PlayerCharacterData" / "Asset01"
    weapon = root / "WeaponData" / "Bows" / "Bow"
    unknown = root / "WeaponData" / "UnknownType" / "Hidden"
    player.mkdir(parents=True)
    weapon.mkdir(parents=True)
    unknown.mkdir(parents=True)
    payload = [{"ib": "a1a1a1a1", "object_indexes": [0]}]
    write_json(player / "hash.json", payload)
    write_json(weapon / "hash.json", payload)
    write_json(unknown / "hash.json", payload)

    index = build_index("GIMI", str(root))

    assert [item["path"] for item in index["assets"]] == [
        "PlayerCharacterData/Asset01", "WeaponData/Bows/Bow"]


def test_gimi_merges_immediate_nested_hash_metadata_into_parent_asset(tmp_path):
    root = tmp_path / "full-gimi"
    asset = root / "PlayerCharacterData" / "Asset06"
    nested = asset / "Asset06Face"
    nested.mkdir(parents=True)
    write_json(asset / "hash.json", [{
        "ib": "a1a1a1a1", "component_name": "Body",
        "object_indexes": [0],
    }])
    write_json(nested / "hash.json", [{
        "ib": "abcdef12", "component_name": "Eye",
        "object_indexes": [0],
    }])

    index = build_index("GIMI", str(root))

    assert index["stats"]["assetCount"] == 1
    record = index["assets"][0]
    assert record["path"] == "PlayerCharacterData/Asset06"
    assert {(item["hash"], item["metadata"]) for item in record["geometry"]} == {
        ("a1a1a1a1", "PlayerCharacterData/Asset06/hash.json"),
        ("abcdef12",
         "PlayerCharacterData/Asset06/Asset06Face/hash.json"),
    }


def test_gimi_preserves_nested_metadata_for_shared_geometry_hash(tmp_path):
    root = tmp_path / "full-gimi"
    asset = root / "PlayerCharacterData" / "Asset01"
    nested = asset / "Face"
    nested.mkdir(parents=True)
    write_json(asset / "hash.json", [{
        "ib": "abcdef12", "component_name": "Body",
        "object_indexes": [0],
    }])
    write_json(nested / "hash.json", [{
        "ib": "abcdef12", "component_name": "Face",
        "object_indexes": [0],
    }])

    index = build_index("GIMI", str(root))
    geometry = index["assets"][0]["geometry"][0]

    assert geometry["metadataPaths"] == [
        "PlayerCharacterData/Asset01/hash.json",
        "PlayerCharacterData/Asset01/Face/hash.json",
    ]


def test_hash_index_rejects_arbitrary_nested_collection(tmp_path):
    root = tmp_path / "collection"
    asset = root / "UnrecognizedGroup" / "Asset01"
    asset.mkdir(parents=True)
    write_json(asset / "hash.json", [{"ib": "a1a1a1a1"}])

    with pytest.raises(NoValidAssetsError, match="No valid assets"):
        build_index("GIMI", str(root))


def test_wwmi_index_reads_metadata_and_records_detail_path(tmp_path):
    root = wwmi_asset_root(tmp_path)

    index = build_index("WWMI", str(root))

    geometry = index["assets"][0]["geometry"][0]
    assert geometry["hash"] == "abcdef12"
    assert geometry["ranges"] == [
        {"firstIndex": 0, "indexCount": 12, "componentOrdinal": 0},
        {"firstIndex": 12, "indexCount": 8, "componentOrdinal": 1},
    ]
    assert geometry["detailMetadata"] == "Asset01/TextureUsage.json"


def test_wwmi_accepts_known_category_and_rejects_arbitrary_nested_root(
        tmp_path):
    root = tmp_path / "full-wwmi"
    asset01 = root / "PlayerCharacterData" / "Asset01"
    asset01.mkdir(parents=True)
    write_json(asset01 / "Metadata.json", {
        "vb0_hash": "abcdef12", "components": [{"index_offset": 0}]})
    assert build_index("WWMI", str(root))["stats"]["assetCount"] == 1

    invalid = tmp_path / "wwmi-collection" / "UnrecognizedGroup" / "Asset01"
    invalid.mkdir(parents=True)
    write_json(invalid / "Metadata.json", {"vb0_hash": "abcdef12"})
    with pytest.raises(NoValidAssetsError, match="No valid assets"):
        build_index("WWMI", str(invalid.parents[1]))


def test_index_retains_mesh_identity_labels(tmp_path):
    gimi_root = tmp_path / "labeled-gimi" / "PlayerCharacterData"
    gimi_root.mkdir(parents=True)
    write_json(gimi_root / "Asset01" / "hash.json", [
        {"ib": "a1a1a1a1", "component_name": "Body",
         "object_indexes": [0, 12],
         "object_classifications": ["body", "hair"]},
    ])
    gimi = build_index("GIMI", str(gimi_root.parent))
    geometry = gimi["assets"][0]["geometry"][0]
    assert geometry["componentName"] == "Body"
    assert geometry["ranges"] == [
        {"firstIndex": 0, "indexCount": None, "classification": "body"},
        {"firstIndex": 12, "indexCount": None, "classification": "hair"},
    ]

    wwmi_root = tmp_path / "labeled-wwmi"
    asset01 = wwmi_root / "Asset01"
    asset01.mkdir(parents=True)
    write_json(asset01 / "Metadata.json", {
        "vb0_hash": "abcdef12", "components": [
            {"index_offset": 0, "name": "Body"},
            {"index_offset": 10},
        ]})
    wwmi = build_index("WWMI", str(wwmi_root))
    ranges = wwmi["assets"][0]["geometry"][0]["ranges"]
    assert ranges == [
        {"firstIndex": 0, "indexCount": None,
         "classification": "Body", "componentOrdinal": 0},
        {"firstIndex": 10, "indexCount": None, "componentOrdinal": 1},
    ]


def test_wwmi_object_layout_is_supported(tmp_path):
    root = tmp_path / "wwmi-objects"
    object_dir = root / "Asset01" / "a1a1a1a1"
    object_dir.mkdir(parents=True)
    write_json(object_dir / "Metadata.json", {
        "vb0_hash": "A1A1A1A1",
        "components": [{"index_offset": 4, "index_count": 20}],
    })

    index = build_index("WWMI", str(root))

    assert index["assets"][0]["path"] == "Asset01"
    assert index["assets"][0]["geometry"][0]["metadata"] == \
        "Asset01/a1a1a1a1/Metadata.json"


@pytest.mark.parametrize("asset_type, filename, payload", [
    ("GIMI", "hash.json", [{"ib": "a1a1a1a1", "object_indexes": [0]}]),
    ("WWMI", "Metadata.json", {
        "vb0_hash": "a1a1a1a1", "components": [{"index_offset": 0}]}),
])
def test_individual_asset01_folder_gets_specific_error(
        tmp_path, asset_type, filename, payload):
    selected = tmp_path / "Asset01"
    selected.mkdir()
    write_json(selected / filename, payload)

    with pytest.raises(IndividualAssetError, match="individual character asset"):
        build_index(asset_type, str(selected))


def test_index_builder_does_not_open_heavy_asset_files(tmp_path, monkeypatch):
    root = gimi_asset_root(tmp_path)
    for suffix in ("dds", "buf", "vb", "ib", "fmt"):
        (root / "Asset01" / f"payload.{suffix}").write_bytes(b"payload")
    real_open = builtins.open

    def guarded_open(filename, *args, **kwargs):
        if os.fspath(filename).lower().endswith(
                (".dds", ".buf", ".vb", ".ib", ".fmt")):
            raise AssertionError("indexing opened a heavy asset file")
        return real_open(filename, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded_open)
    assert build_index("GIMI", str(root))["stats"]["assetCount"] == 1


def test_api_add_rebuild_and_delete_manage_index_transactionally(
        tmp_path, monkeypatch):
    config = _config(tmp_path)
    root = gimi_asset_root(tmp_path)
    monkeypatch.setattr(paths, "config_path", lambda: config)
    api = ModViewerAPI()
    api._access.remember_asset_picker_selection(str(root))

    added = api.add_asset_folder("GIMI", str(root))
    assert added["folders"][0]["index"]["status"] == "ready"
    cache = index_path("GIMI", str(root))
    original_bytes = open(cache, "rb").read()

    assert api.set_asset_folder_enabled(str(root), False)["folders"][0]["enabled"] is False
    (root / "Asset01" / "hash.json").write_text("{", encoding="utf-8")
    failed = api.rebuild_asset_index(str(root))
    assert failed["indexPreserved"] is True
    assert open(cache, "rb").read() == original_bytes
    assert api.get_asset_folders()["folders"][0]["index"]["status"] == "ready"

    (root / "Asset01" / "hash.json").write_text(
        json.dumps([{"ib": "a1a1a1a1", "object_indexes": [0]}]),
        encoding="utf-8")
    rebuilt = api.rebuild_asset_index(str(root))
    assert rebuilt["folders"][0]["enabled"] is False
    assert rebuilt["folders"][0]["index"]["status"] == "ready"
    assert api.delete_asset_folder(str(root))["folders"] == []
    assert not os.path.exists(cache)


@pytest.mark.parametrize("asset_type, filename, metadata", [
    ("ZZMI", "hash.json", [{"ib": "a1a1a1a1", "object_indexes": [0]}]),
    ("GIMI", "hash.json", [{"ib": "a1a1a1a1", "object_indexes": [0]}]),
    ("WWMI", "Metadata.json", {"vb0_hash": "a1a1a1a1"}),
])
def test_api_registers_empty_asset_folder_and_indexes_assets_added_later(
        tmp_path, monkeypatch, asset_type, filename, metadata):
    config = _config(tmp_path)
    monkeypatch.setattr(paths, "config_path", lambda: config)
    root = tmp_path / "library"
    root.mkdir()
    api = ModViewerAPI()
    assert "native folder picker" in api.add_asset_folder(asset_type, str(root))["error"]
    api._access.remember_asset_picker_selection(str(root))

    added = api.add_asset_folder(asset_type, str(root))["folders"][0]
    assert added["type"] == asset_type
    assert added["path"] == asset_folders.normalize_path(str(root))
    assert added["index"]["status"] == "ready"
    assert added["index"]["assetCount"] == 0
    assert ModViewerAPI().get_asset_folders()["folders"] == [added]
    assert api.list_asset_subfolders(str(root)) == {"folders": []}
    edited = api.edit_asset_folder(str(root), asset_type, str(root))["folders"][0]
    empty_rebuild = api.rebuild_asset_index(str(root))["folders"][0]
    for entry in (edited, empty_rebuild):
        assert entry["index"]["status"] == "ready"
        assert entry["index"]["assetCount"] == 0

    write_json(root / "Asset01" / filename, metadata)
    rebuilt = api.rebuild_asset_index(str(root))["folders"][0]
    assert rebuilt["index"]["assetCount"] == 1
    assert load_index(asset_type, str(root))["assets"][0]["path"] == "Asset01"


def test_api_add_failure_leaves_config_and_index_unchanged(tmp_path, monkeypatch):
    config = _config(tmp_path)
    root = tmp_path / "invalid"
    write_json(root / "Asset01" / "hash.json", [])
    monkeypatch.setattr(paths, "config_path", lambda: config)
    api = ModViewerAPI()
    api._access.remember_asset_picker_selection(str(root))

    result = api.add_asset_folder("GIMI", str(root))

    assert "error" in result
    assert json.loads(open(config, encoding="utf-8").read())["assetFolders"] == []
    assert not os.path.exists(index_path("GIMI", str(root)))


def test_api_config_failure_restores_new_index(tmp_path, monkeypatch):
    config = _config(tmp_path)
    root = gimi_asset_root(tmp_path)
    monkeypatch.setattr(paths, "config_path", lambda: config)
    api = ModViewerAPI()
    normalized = asset_folders.normalize_path(str(root))
    api._access.remember_asset_picker_selection(normalized)

    def fail_write(_entries):
        raise asset_folders.AssetFolderError("config write failed")

    monkeypatch.setattr(asset_folders, "write_entries", fail_write)
    result = api.add_asset_folder("GIMI", str(root))

    assert result["error"] == "config write failed"
    assert json.loads(open(config, encoding="utf-8").read())["assetFolders"] == []
    assert not os.path.exists(index_path("GIMI", str(root)))


def test_api_edit_reindexes_same_root_without_changing_enabled_state(
        tmp_path, monkeypatch):
    config = _config(tmp_path)
    root = gimi_asset_root(tmp_path)
    monkeypatch.setattr(paths, "config_path", lambda: config)
    api = ModViewerAPI()
    normalized = asset_folders.normalize_path(str(root))
    api._access.remember_asset_picker_selection(normalized)

    assert api.add_asset_folder("GIMI", str(root))["folders"]
    assert api.set_asset_folder_enabled(str(root), False)["folders"][0]["enabled"] is False
    edited = api.edit_asset_folder(str(root), "GIMI", str(root))

    assert edited["folders"][0]["enabled"] is False
    assert edited["folders"][0]["index"]["status"] == "ready"


@pytest.mark.parametrize("state", ["missing", "unreadable", "existing"])
def test_rebuild_preservation_does_not_copy_old_index(tmp_path, monkeypatch, state):
    from app.assets import catalog, index
    from app.assets.index import index as storage

    old = tmp_path / "index.json"
    if state != "missing":
        old.write_bytes(b"old")
    monkeypatch.setattr(asset_folders, "load_registry", lambda: [{"type": "SAMPLE", "path": "root"}])
    monkeypatch.setattr(storage, "index_path", lambda *_: old)
    monkeypatch.setattr(index, "build_index", lambda *args, **kwargs: {})
    monkeypatch.setattr(index, "snapshot_index", lambda *_: pytest.fail("unexpected snapshot"))

    def fail(_index):
        raise AssetIndexError("save failed")

    def checked_open(*args):
        if state == "unreadable":
            raise OSError("unreadable")
        stream = builtins.open(*args)
        stream.read = lambda *_: pytest.fail("unexpected read")
        return stream

    monkeypatch.setattr(index, "save_index", fail)
    monkeypatch.setattr(storage, "open", checked_open, raising=False)
    with pytest.raises(catalog.AssetCatalogError) as caught:
        catalog.rebuild("root")
    assert caught.value.index_preserved == (state == "existing")
    assert (old.read_bytes() if old.exists() else None) == (None if state == "missing" else b"old")
