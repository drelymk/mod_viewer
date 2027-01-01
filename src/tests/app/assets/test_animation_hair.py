import json
from types import SimpleNamespace

import numpy as np
import pytest

from app.assets import animation_hair
from app.assets.animations import AnimationSessions
from app.assets.rig import validate_rig


@pytest.fixture
def hair_asset(tmp_path):
    asset = tmp_path / "Asset01"
    bones = [dict(parent=p) for p in (-1, 0, 1, 2, 0, 0)]
    parts = [
        dict(geometry_hash="aaaaaaaa", component_ordinal=0, first_index=0, index_count=3, bone_map=[0, 1, 2, 4]),
        dict(geometry_hash="bbbbbbbb", component_ordinal=0, first_index=0, index_count=3, bone_map=[0, 5]),
    ]
    rig = dict(id="c" * 64, bones=bones, components=parts, skin_bindings=[])
    for part, parents in zip(parts, (["HairMaster"], ["BodyMaster"])):
        directory = asset / part["geometry_hash"]
        directory.mkdir(parents=True)
        metadata = dict(source=dict(game="test"), components=[
            dict(index_offset=0, index_count=3, unreal=dict(parents=parents))])
        (directory / "Metadata.json").write_text(json.dumps(metadata))
    return asset, rig


def test_hair_candidates_require_exact_material_and_component_evidence(hair_asset):
    asset, rig = hair_asset
    assert animation_hair.candidates(str(asset), rig, "HairMaster", "test") == [1, 2, 3, 4]
    assert animation_hair.candidates(str(asset), rig, "HairMaster", "other") == []
    assert animation_hair.candidates(str(asset), rig, None, "test") == []
    rig["components"][0]["metadata_entry"] = 0
    assert animation_hair.candidates(str(asset), rig, "HairMaster", "test") == []
    del rig["components"][0]["metadata_entry"]
    # A bone shared with a different material, and its ancestors, cannot move.
    rig["components"][1]["bone_map"].append(2)
    assert animation_hair.candidates(str(asset), rig, "HairMaster", "test") == [4]


@pytest.mark.parametrize("field, value", [("index_count", 6), ("index_count", 3.0), ("index_offset", False)])
def test_hair_requires_exact_integer_range(hair_asset, field, value):
    asset, rig = hair_asset
    file = asset / "aaaaaaaa/Metadata.json"
    metadata = json.loads(file.read_text())
    metadata["components"][0][field] = value
    file.write_text(json.dumps(metadata))
    assert animation_hair.candidates(str(asset), rig, "HairMaster", "test") == []


@pytest.mark.parametrize("width, change", [(7, "rotation"), (7, "translation"), (10, "rotation"),
                                           (10, "translation"), (10, "scale")])
def test_stationary_tracks_preserve_moving_descendants(hair_asset, width, change):
    asset, rig = hair_asset
    candidates = animation_hair.candidates(str(asset), rig, "HairMaster", "test")
    data = np.zeros((3, len(rig["bones"]), width), dtype="<f4")
    data[:, :, 6] = 1
    if width == 10:
        data[:, :, 7:] = 1
    # Quaternion sign changes describe the same orientation.
    data[1, 4, 6] = -1
    if change == "rotation":
        data[2, 2, 3:7] = [0, 0, np.sin(0.1), np.cos(0.1)]
    elif change == "translation":
        data[2, 2, 0] = 1
    else:
        data[2, 2, 7] = 2
    assert animation_hair.stationary_branches(data.tobytes(), 3, rig, width, candidates) == [3, 4]


def test_invalid_quaternions_and_alternate_skins_are_protected(hair_asset):
    asset, rig = hair_asset
    rig["skin_bindings"] = [dict(bone_map=[2])]
    candidates = animation_hair.candidates(str(asset), rig, "HairMaster", "test")
    assert candidates == [4]
    data = np.zeros((2, len(rig["bones"]), 7), dtype="<f4")
    data[:, :, 6] = 1
    data[1, 4, 6] = 2
    assert animation_hair.stationary_branches(data.tobytes(), 2, rig, 7, candidates) == []


def test_catalog_applies_held_hair_and_dynamic_tracks(hair_asset, monkeypatch):
    asset, rig = hair_asset
    raw = dict(format="mod-viewer-rig", version=1, coordinate_space="asset",
               bones=[dict(name=f"Joint{i}", parent=bone["parent"], translation=[0, 0, 0],
                           rotation=[0, 0, 0, 1]) for i, bone in enumerate(rig["bones"])],
               components=[{**part, "vertex_sha256": "a" * 64, "index_sha256": "b" * 64}
                           for part in rig["components"]])
    raw["bones"][5]["name"] = "dyn_cloth"
    (asset / "Rig.json").write_text(json.dumps(raw))
    captured = validate_rig(raw)
    # The actual preview passes only the skeleton and the current mesh palette.
    rig = dict(id=captured["id"], bones=captured["bones"], bone_map={"0": 0})
    assert animation_hair.asset_motion_candidates(str(asset), {**rig, "id": "wrong"}, "HairMaster", "test") == ([], [])
    directory = asset / "Animation"
    directory.mkdir()
    data = np.zeros((2, len(rig["bones"]), 7), dtype="<f4")
    data[:, :, 6] = 1
    moving = data.copy()
    moving[1, 2, 0] = 1
    entries = []
    for key, values in (("held", data), ("moving", moving)):
        binary = values.tobytes()
        (directory / (key + ".bin")).write_bytes(binary)
        meta = dict(format="mod-viewer-animation", version=1, coordinate_space="asset",
                    layout="frame-major-tq-f32le", skeleton_id=rig["id"], frame_count=2,
                    bone_count=len(rig["bones"]), duration=1, data_file=key + ".bin",
                    keyed_bones=[0, 2, 3, 4, 5])
        (directory / (key + ".json")).write_text(json.dumps(meta))
        entries.append(dict(id=key, name=key, file=key + ".json", duration=1))
    (directory / "manifest.json").write_text(json.dumps(dict(
        format="mod-viewer-animations", version=1, skeleton_id=rig["id"], clips=entries, runtime_bones=[1])))
    spec = SimpleNamespace(archive_effects={"parents": {"hair": "HairMaster"}}, extraction="test", clip_label_pattern=None)
    monkeypatch.setattr("app.assets.animations.asset_spec", lambda _: spec)
    monkeypatch.setattr("app.assets.animations.server.publish_geometry", lambda *_a, **_k: "/geometry/test")
    monkeypatch.setattr("app.assets.animations.server.release_geometry", lambda *_a: None)
    sessions = AnimationSessions()
    catalog = sessions.catalog(str(asset.parent), asset.name, rig, lambda: True, "TEST")
    token = catalog["animation_session"]
    held = sessions.load(token, "held")["clip"]
    moving = sessions.load(token, "moving")["clip"]
    assert held["secondary_bones"] == [1, 2, 3, 4, 5]
    # Runtime joint 1 must also stay fixed above the moving joint 2.
    assert moving["secondary_bones"] == [3, 4, 5]


def test_dynamic_chains_require_skin_and_preserve_authored_descendants():
    bones = [dict(name=n, parent=p) for n, p in (
        ("root", -1), ("dyn_a", 0), ("dyn_b", 1), ("tip", 2),
        ("dyn_c", 0), ("dyn_unused", 0), ("dyn_control", 0))]
    rig = dict(bones=bones, components=[dict(bone_map=[0, 1, 2, 4, 6])],
               humanoid_controls=dict(head=6))
    candidates = animation_hair.dynamic_candidates(rig)
    assert candidates == [1, 2, 4]
    data = np.zeros((2, len(bones), 7), dtype="<f4")
    data[:, :, 6] = 1
    data[1, 3, 0] = 1
    assert animation_hair.stationary_branches(data.tobytes(), 2, rig, 7, candidates) == [4]
