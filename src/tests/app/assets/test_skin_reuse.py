import dataclasses
from copy import deepcopy
import hashlib
import json
import shutil
import struct
import threading

import numpy as np
import pytest

from app.assets import animations, shared_animations
from app.assets.game_extract import native, nte, pipeline
from app.assets.rig import validate_rig
from .test_game_extraction import CHARACTER, SKELETON, attributes, fixture, string

SEQUENCE = dict(id="Sequence01", name="Sequence01", cyclic=False, restart=0, steps=[
    dict(clip="Clip01", start=0, leave=.5, fade=0), dict(clip="Clip01", start=0, leave=1, fade=0)])


def _extract(tmp_path, client, root, record, name, originals=None, layout=pipeline.WUWA_LAYOUT):
    """Extract *name*; any *originals* (even none) enable skin reuse, as NTE does."""
    output = tmp_path / name
    result, _ = pipeline.build(client, str(root), record, output, "Character01", lambda *_: None, threading.Event(),
                               layout=layout, originals=None if originals is None else lambda: list(originals))
    return result, output


def _json(file):
    return json.loads(file.read_text(encoding="utf-8"))


def _edit(file, change):
    value = _json(file)
    change(value)
    file.write_text(json.dumps(value), encoding="utf-8")


def _rename_bone(original):
    _edit(original / "Rig.json", lambda rig: rig["bones"][1].update(name="Renamed01"))


def _drop_library(original):
    shutil.rmtree(original / "Animation")


def _other_skeleton(original):
    _edit(original / "RigExtraction.json", lambda report: report.update(skeleton=SKELETON + "Other"))


def _without_key_evidence(original):
    _edit(original / "Animation/Clip01.json", lambda clip: clip.pop("keyed_bones"))


@pytest.fixture
def published(monkeypatch):
    blobs = []
    monkeypatch.setattr("app.assets.animations.server.publish_geometry", lambda blob, **_: blobs.append(bytes(blob)) or f"/g/{len(blobs)}")
    monkeypatch.setattr("app.assets.animations.server.release_geometry", lambda url: None)
    return blobs


def _play(root, name, rig, published):
    """The one shared clip a catalog lists for *name*, loaded: ``(catalog, frames)``."""
    sessions = animations.AnimationSessions()
    catalog = sessions.catalog(str(root), name, rig, lambda: True)
    clip = catalog["animations"][0]
    published.clear()
    assert sessions.load(catalog["animation_session"], clip["id"])["status"] == "ok"
    return catalog, np.frombuffer(published[0], "<f4").reshape(-1, len(rig["bones"]), 7)


def test_skin_on_another_characters_skeleton_reads_the_original_in_place(tmp_path, published):
    root, _asset, record, client, _rows = fixture(tmp_path)
    with pytest.raises(ValueError, match="Extract the rig and animations of 'Model' first"):
        _extract(tmp_path, client, root, record, "missing", [])
    assert not (tmp_path / "missing").exists()

    base, built = _extract(tmp_path, client, root, record, "built")
    assert base["secondary"] == 1 and "reused_from" not in base
    shutil.copytree(built, root / "Original")
    shutil.copytree(built, tmp_path / "elsewhere")
    with pytest.raises(ValueError, match="Extract the rig and animations of 'Model' first"):  # not in this Asset Folder
        _extract(tmp_path, client, root, record, "outside", [tmp_path / "elsewhere"])

    result, skin = _extract(tmp_path, client, root, record, "skin", [root / "Original"])
    assert (result["reused_from"], result["clips"], result["imported"], result["rest_adjusted_bones"]) == ("Original", 1, 0, 0)
    assert sorted(path.relative_to(skin).as_posix() for path in skin.rglob("*") if path.is_file()) == [
        "Animation/manifest.json", "Rig.json", "RigExtraction.json"]
    rig = validate_rig(_json(skin / "Rig.json"))
    manifest = _json(skin / "Animation/manifest.json")
    assert manifest["skeleton_id"] == rig["id"] and manifest["clips"] == [] and manifest["original"] == dict(asset="Original", label="Original")

    shutil.copytree(skin, root / "Skin")
    catalog, frames = _play(root, "Skin", rig, published)
    assert [clip["name"] for clip in catalog["animations"]] == ["Original / Clip01"] and catalog["animations"][0]["shared"]
    assert catalog["animations"][0]["clip"] == "Clip01"
    stored = np.frombuffer((built / "Animation/Clip01.bin").read_bytes(), "<f4").reshape(frames.shape)
    assert np.array_equal(frames, stored)

    # A mesh on its own character folder extracts normally even when originals are offered.
    own = dataclasses.replace(pipeline.WUWA_LAYOUT, character_root=lambda mesh: SKELETON.rsplit("/", 1)[0],
                              animation_root=lambda skeleton: CHARACTER + "/CommonAnim")
    assert "reused_from" not in _extract(tmp_path, client, root, record, "own", [root / "Original"], own)[0]


@pytest.mark.parametrize("change, message", [
    (_rename_bone, "cannot be used for this skin"),
    (_drop_library, "cannot be used for this skin"),
    (_other_skeleton, "Extract the rig and animations of 'Model' first"),
    (_without_key_evidence, "cannot be used for this skin"),
])
def test_an_unusable_original_is_reported_before_any_output(tmp_path, change, message):
    root, _asset, record, client, _rows = fixture(tmp_path)
    _, built = _extract(tmp_path, client, root, record, "built")
    shutil.copytree(built, root / "Original")
    change(root / "Original")
    with pytest.raises(ValueError, match=message):
        _extract(tmp_path, client, root, record, "skin", [root / "Original"])
    assert not (tmp_path / "skin").exists()


@pytest.mark.parametrize("keyed", [[0], [0, 1]])
def test_moved_bones_hold_the_skins_rest_pose_unless_the_clip_keys_them(tmp_path, published, keyed):
    root, _asset, record, client, _rows = fixture(tmp_path)
    _, built = _extract(tmp_path, client, root, record, "built")
    original = root / "Original"
    shutil.copytree(built, original)
    _edit(original / "Animation/Clip01.json", lambda clip: clip.update(keyed_bones=keyed))
    # The original's manifest lists no runtime bones: the skin's own skinned chains decide.
    _edit(original / "Animation/manifest.json", lambda manifest: manifest.update(runtime_bones=[], sequences=[SEQUENCE, dict(SEQUENCE, id="Broken01", steps=[dict(clip="Unknown01", start=0, leave=1, fade=0)] * 2)]))
    raw = {key: deepcopy(value) for key, value in _json(original / "Rig.json").items()}
    raw["bones"][1]["translation"] = [5, 6, 7]
    skin_rig = validate_rig(raw)
    skin = root / "Skin"
    (skin / "Animation").mkdir(parents=True)
    (skin / "Animation/manifest.json").write_text(json.dumps(dict(
        format="mod-viewer-animations", version=1, skeleton_id=skin_rig["id"], clips=[], original=dict(asset="Original", label="Original"))))

    library = shared_animations.from_original(str(root), dict(asset="Original", label="Original"), skin_rig)
    assert library["moved"] == [1] and library["runtime"] == ([] if 1 in keyed else [1])
    catalog, frames = _play(root, "Skin", skin_rig, published)
    stored = np.frombuffer((built / "Animation/Clip01.bin").read_bytes(), "<f4").reshape(frames.shape)
    assert np.array_equal(frames[:, 0], stored[:, 0])
    if 1 in keyed:
        assert np.array_equal(frames[:, 1], stored[:, 1])
    else:
        rest = np.array([*skin_rig["bones"][1]["translation"], *skin_rig["bones"][1]["rotation"]], "<f4")
        assert np.array_equal(frames[:, 1], np.tile(rest, (len(frames), 1)))
    # Sequences whose clips are all offered are listed with their steps renamed to the catalog ids.
    clip_id = catalog["animations"][0]["id"]
    assert [(item["id"], [step["clip"] for step in item["steps"]]) for item in catalog["animation_sequences"]] == [
        ("Sequence01", [clip_id, clip_id])]


CHAIN = dict(damping=0.3, stiffness=0.05, world_damping_location=0.95, world_damping_rotation=0.5, limit_angle=60,
             frame_rate=60, gravity=[0, 0, 0], tip=dict(offset=[6, 0, 0], damping=0.3, stiffness=0.05, limit_angle=60))


def test_the_physics_layer_bones_reach_original_and_skin_manifests(tmp_path, monkeypatch, published):
    root, _asset, record, client, _rows = fixture(tmp_path)
    layout = dataclasses.replace(pipeline.WUWA_LAYOUT, physics_layers=True)
    found = {}
    monkeypatch.setattr(pipeline.nte_physics, "physics_bones",
                        lambda _client, skeleton, rig, _cancel: found.update(skeleton=skeleton) or ("Layer01", [1], [CHAIN]))
    report, built = _extract(tmp_path, client, root, record, "built", layout=layout)
    assert found["skeleton"] == SKELETON and (report["physics_layer"], report["physics_bones"], report["physics_settings"]) == ("Layer01", 1, True)
    manifest = _json(built / "Animation/manifest.json")
    assert (manifest["physics_bones"], manifest["physics_settings"]) == ([1], [CHAIN])
    shutil.copytree(built, root / "Original")
    report, skin = _extract(tmp_path, client, root, record, "skin", [root / "Original"], layout)
    manifest = _json(skin / "Animation/manifest.json")
    assert report["physics_layer"] == "Layer01" and (manifest["physics_bones"], manifest["physics_settings"]) == ([1], [CHAIN])
    # The skin's own physics bones and their game settings drive the original's clips, keyed or not.
    shutil.copytree(skin, root / "Skin")
    _edit(root / "Original/Animation/Clip01.json", lambda clip: clip.update(keyed_bones=[0, 1]))
    rig = validate_rig(_json(skin / "Rig.json"))

    def load():
        sessions = animations.AnimationSessions()
        catalog = sessions.catalog(str(root), "Skin", rig, lambda: True)
        return sessions.load(catalog["animation_session"], catalog["animations"][0]["id"])["clip"]
    clip = load()
    assert clip["secondary_bones"] == [1] and clip["secondary_chains"] == [CHAIN]
    # Unusable settings fall back to the generic spring for the same bones.
    _edit(root / "Skin/Animation/manifest.json", lambda value: value["physics_settings"][0].update(damping=2))
    clip = load()
    assert clip["secondary_bones"] == [1] and "secondary_chains" not in clip
    # Bones without settings (an unreadable curve) are written without them.
    monkeypatch.setattr(pipeline.nte_physics, "physics_bones", lambda *_args: ("Layer01", [1], None))
    report, unsettled = _extract(tmp_path, client, root, record, "unsettled", layout=layout)
    assert report["physics_settings"] is False and "physics_settings" not in _json(unsettled / "Animation/manifest.json")

    # An unreadable layer is reported and leaves the key-statistics fallback.
    def fail(*_args):
        raise ValueError("The game holds more physics layers than the extractor reads.")
    monkeypatch.setattr(pipeline.nte_physics, "physics_bones", fail)
    report, failed = _extract(tmp_path, client, root, record, "failed", layout=layout)
    assert report["physics_error"].startswith("The game holds") and report["physics_bones"] == 0
    assert "physics_layer" not in report and "physics_bones" not in _json(failed / "Animation/manifest.json")


def test_originals_are_the_indexed_assets_below_the_asset_folder(tmp_path, monkeypatch):
    (tmp_path / "Original").mkdir()
    indexes = {str(tmp_path): {"assets": [{"path": "Original"}, {"path": "../escape"}, {"path": "Missing"}, "invalid"]}}
    monkeypatch.setattr(nte.asset_index, "load_index", lambda asset_type, folder: indexes.get(folder))
    assert nte._originals(str(tmp_path)) == [tmp_path / "Original"]
    assert nte._originals(str(tmp_path / "other")) == []


def test_a_skin_plays_the_originals_face_weights_on_targets_of_its_own_mesh(tmp_path, published):
    root, _asset, record, client, _rows = fixture(tmp_path)
    _, built = _extract(tmp_path, client, root, record, "built")
    original = root / "Original"
    shutil.copytree(built, original)
    # The original's clip drives one facial shape whose targets are bound to the original's own capture.
    frames = _json(original / "Animation/Clip01.json")["frame_count"]
    targets = struct.pack("<I6f", 1, 0, 0, 9, 0, 9, 0)
    (original / "Animation/Morph01.bin").write_bytes(targets)
    binary = (original / "Animation/Clip01.bin").read_bytes() + struct.pack(f"<{frames}f", *range(frames))
    (original / "Animation/Clip01.bin").write_bytes(binary)
    _edit(original / "Animation/Clip01.json", lambda clip: clip.update(sha256=hashlib.sha256(binary).hexdigest(), morphs=dict(
        names=["Shape01"], file="Morph01.bin", sha256=hashlib.sha256(targets).hexdigest(),
        components=[dict(vertex_sha256="b" * 64, index_sha256="c" * 64, vertex_count=3,
                         targets=[dict(name="Shape01", offset=0, count=1)])])))

    # The skin's mesh carries its own morph targets, addressed by that mesh's rows.
    export = client.export

    def with_targets(kind, package, destination, format=None):
        files = export(kind, package, destination, format)
        if kind == "mesh":
            reader = native.Reader(files[0].read_bytes())
            reader.take(8)
            reader.string()
            reader.take(1)
            reader.string()
            reader.string()
            reader.take(1)
            header = reader.getvalue()[:reader.tell()]
            outer = reader.attributes()
            levels = native.Reader(outer["LODS"])
            levels.integer()
            name = levels.string()
            level = levels.attributes()
            level["MORPHTARGETS"] = struct.pack("<i", 1) + string("Shape01") + struct.pack("<i6fI", 1, 0, 0, 2, 0, .5, 0, 2)
            outer["LODS"] = struct.pack("<i", 1) + string(name) + attributes(level)
            files[0].write_bytes(header + attributes(outer))
        return files

    client.export = with_targets
    result, skin = _extract(tmp_path, client, root, record, "skin", [original])
    assert result["morph_components"] == 1
    manifest = _json(skin / "Animation/manifest.json")
    assert [target["name"] for target in manifest["morph_targets"]["components"][0]["targets"]] == ["Shape01"]

    rig = validate_rig(_json(skin / "Rig.json"))
    shutil.copytree(skin, root / "Skin")
    sessions = animations.AnimationSessions()
    catalog = sessions.catalog(str(root), "Skin", rig, lambda: True)
    published.clear()
    clip = sessions.load(catalog["animation_session"], catalog["animations"][0]["id"])["clip"]
    own = manifest["morph_targets"]["components"][0]
    assert clip["morphs"]["names"] == ["Shape01"] and clip["morphs"]["components"] == [own]
    assert own["vertex_sha256"] != "b" * 64
    # Frames (bones only plus weights), then the skin's targets rather than the original's.
    assert published[0][-frames * 4:] == struct.pack(f"<{frames}f", *range(frames))
    assert published[1] == (skin / "Animation" / manifest["morph_targets"]["file"]).read_bytes() != targets

    # A skin extracted without targets of its own plays the clip skeleton-only: the original's never apply.
    bare = _json(root / "Skin/Animation/manifest.json")
    del bare["morph_targets"]
    (root / "Skin/Animation/manifest.json").write_text(json.dumps(bare))
    sessions = animations.AnimationSessions()
    catalog = sessions.catalog(str(root), "Skin", rig, lambda: True)
    assert "morphs" not in sessions.load(catalog["animation_session"], catalog["animations"][0]["id"])["clip"]
