"""Direct native skinning, optional original playback and preview ownership."""

from copy import deepcopy
import hashlib
import struct
import threading

import numpy as np
import pytest

from app.assets.game_extract import package_rig as direct
from app.bridge.asset_preview import AssetPreview
from .test_game_extraction import SKELETON, fixture
from .test_skin_reuse import BONES, _edit, _extract, _json


def _mesh():
    return dict(bones=deepcopy(BONES), positions=[(0, 0, 0), (1, 0, 0), (0, 1, 0)],
                weights=[[(1, 255)], [(0, 255)], [(0, 55), (1, 200)]], indices=[0, 1, 2, 1, 2, 0],
                morphs={"Shape01": [(0., 0., 2., 1., 1., 1., 2)]})


def _input(mesh, package="Mesh01"):
    return (package, mesh, SKELETON, [(package + "/0", (2, 1, 0), 0), (package + "/1", (1, 2, 0), 3)])


@pytest.fixture
def blobs(monkeypatch):
    published = {}
    def publish(blob, *, replace):
        assert not replace
        key = str(len(published))
        published[key] = blob
        return key
    monkeypatch.setattr("app.runtime.server.publish_geometry", publish)
    monkeypatch.setattr("app.runtime.server.release_geometry", lambda key: published.pop(key, None))
    return published


@pytest.mark.parametrize("skeleton, change, expected", [
    (SKELETON, {}, 1),
    ("Other", {}, 2),
    (SKELETON, dict(name="Other"), 2),
    (SKELETON, dict(translation=[1.01, 2, 3]), 2),
    (SKELETON, dict(rotation=[0, 0, 1, 0]), 2),
    (SKELETON, dict(scale=[1, 1, 1.001]), 2),
])
def test_reference_round_trip(skeleton, change, expected):
    mesh = _mesh()
    mesh["bones"][1].update(translation=[1.0007, 2, 3], rotation=[0, 0, 0, -1], scale=[1, 1, 1.00001])
    mesh["bones"][1].update(change)
    package, mesh, _, parts = _input(mesh, "Mesh02")
    inputs = [_input(_mesh()), (package, mesh, skeleton, parts)]
    data = direct.build(None, inputs, [], threading.Event(), extraction=None)
    assert len(data["rigs"]) == expected
    assert {part["rig_id"] for part in data["parts"].values()} == set(data["rigs"])
    if expected == 1:
        rig, = data["rigs"].values()
        assert rig["version"] == 2 and len(rig["components"]) == 4


def test_native_parts_without_assets_and_independent_skeletons(blobs):
    preview = AssetPreview(None)
    generation = preview.clear_preview()
    def invalid_layer(*_):
        raise ValueError("No layer.")
    changed, invalid = _mesh(), _mesh()
    changed["bones"][1]["scale"] = [1, 2, 3]
    changed["bones"].extend(dict(BONES[1], name=f"Joint{index}") for index in range(260))
    changed["weights"][0] = [(261, 255)]
    changed["level"] = 3
    invalid["weights"][1] = [(4096, 255)]
    inputs = [_input(_mesh()), _input(_mesh(), "Mesh02"), _input(changed, "Mesh03"), _input(invalid, "Mesh04")]
    data = direct.build(None, inputs, [], threading.Event(), extraction="nte", physics=invalid_layer)
    assert len(data["rigs"]) == 2 and not data["libraries"]
    assert {warning["code"] for warning in data["warnings"]} == {"physics_error", "rig_error"}
    token, keys = preview.install_direct_rig(generation, data)
    assert len(keys) == 6
    payload = preview.get_skinning_preview(token)
    assert payload["status"] == "ok"
    first = payload["meshes"]["Mesh01/0"]
    assert first["game_bone_map"] == {"0": 0, "1": 1}
    assert first["game_rig_id"] == payload["meshes"]["Mesh02/0"]["game_rig_id"]
    assert first["game_rig_id"] != payload["meshes"]["Mesh03/0"]["game_rig_id"]
    wide = payload["meshes"]["Mesh03/0"]
    assert wide["game_bone_map"]["2"] == 261 and "level3" in wide["source"]["file"]
    assert payload["game_rigs"][wide["game_rig_id"]]["version"] == 2
    assert payload["game_rigs"][first["game_rig_id"]]["animations"] == []
    raw = blobs[payload["data"]["url"]]
    rows = [np.frombuffer(raw, dtype, count=24, offset=first["data"][field]["offset"]).reshape(3, 8)
            for field, dtype in (("indices", "<u4"), ("weights", "<f4"))]
    np.testing.assert_allclose(rows[1].sum(axis=1), [1, 1, 1])
    # Translate just the second joint by one unit and blend in final vertex order.
    base = np.array(_mesh()["positions"])[[2, 1, 0]]
    translations = np.array([[0, 0, 0], [0, 0, 1]])
    deformed = ((base[:, None] + translations[rows[0]]) * rows[1][:, :, None]).sum(axis=1)
    np.testing.assert_allclose(deformed, [[0, 1, 200 / 255], [1, 0, 0], [0, 0, 1]])
    preview.clear_preview()
    assert not blobs and preview.get_skinning_preview(token)["status"] == "error"
    cancelled = threading.Event()
    with pytest.raises(direct.runtime.ExtractionCancelled):
        direct.build(None, inputs, [], cancelled, extraction="nte", on_manual=lambda _: cancelled.set())
    with pytest.raises(ValueError):
        preview.install_direct_rig(generation, data)


def test_manual_to_borrowed_animation_with_native_targets(tmp_path, monkeypatch, blobs):
    root, _asset, record, client, _rows = fixture(tmp_path)
    _, original = _extract(root, client, root, record, "Original")
    folder = original / "Animation"
    frames = _json(folder / "Clip01.json")["frame_count"]
    binary = (folder / "Clip01.bin").read_bytes() + struct.pack(f"<{frames}f", *range(frames))
    (folder / "Clip01.bin").write_bytes(binary)
    _edit(folder / "Clip01.json", lambda raw: raw.update(sha256=hashlib.sha256(binary).hexdigest(), keyed_bones=[0],
                                                        morphs=dict(names=["Shape01"])))
    before = {file: file.read_bytes() for file in original.rglob("*") if file.is_file()}
    monkeypatch.setattr(direct.skin_reuse, "indexed_assets", lambda *_: [original])
    preview = AssetPreview(None)
    generation = preview.clear_preview()
    tokens = []
    def ready(manual):
        tokens.append(preview.install_direct_rig(generation, manual)[0])
        early = preview.get_skinning_preview(tokens[0])
        assert not next(iter(early["game_rigs"].values()))["animations"]
    moved = _mesh()
    moved["bones"][1]["translation"] = [7, 8, 9]
    data = direct.build(None, [_input(moved)], [str(root)], threading.Event(), extraction="nte",
                        physics=lambda *_: ("Layer", [1], None), on_manual=ready)
    assert direct.libraries_current(data)
    token, _ = preview.install_direct_rig(generation, data)
    assert tokens == [token]
    payload = preview.get_skinning_preview(token)
    rig = next(iter(payload["game_rigs"].values()))
    result = preview.get_animation(rig["animation_session"], rig["animations"][0]["id"])
    clip = result["clip"]
    output = blobs[clip["data"]["url"]]
    rows = np.frombuffer(output, "<f4", count=frames * 14).reshape(frames, 2, 7)
    expected = np.frombuffer(binary, "<f4", count=frames * 14).reshape(frames, 2, 7)
    np.testing.assert_array_equal(rows[:, 0], expected[:, 0])
    assert (rows[:, 1, :3] == [7, 8, 9]).all()
    assert output[frames * 56:] == binary[frames * 56:]
    assert clip["secondary_bones"] == [1]
    assert blobs[clip["morphs"]["data"]["url"]] == struct.pack("<I6f", 2, 0, 0, 2, 0, 0, 0)
    for key, offset in (("Mesh01/0", 0), ("Mesh01/1", 1)):
        binding = payload["meshes"][key]["game_morph_binding"]
        assert binding["vertices"][offset] == 2
        assert binding["vertex_sha256"] == clip["morphs"]["components"][0]["vertex_sha256"]
    assert before == {file: file.read_bytes() for file in original.rglob("*") if file.is_file()}
    preview.clear_preview()
    assert not blobs
    _edit(original / "RigExtraction.json", lambda raw: raw.update(skeleton="Other"))
    assert not direct.libraries_current(data)
    incompatible = direct.build(None, [_input(_mesh())], [str(root)], threading.Event(), extraction="nte")
    assert incompatible["parts"] and not incompatible["libraries"]
    assert direct.libraries_current(incompatible)
    _edit(original / "RigExtraction.json", lambda raw: raw.update(skeleton=SKELETON))
    assert not direct.libraries_current(incompatible)
