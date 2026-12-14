"""An outfit of a Genshin or ZZZ character plays the clips of the extracted original character."""

import hashlib
import json
import struct

import numpy as np
import pytest

from app.assets import animations, shared_animations
from app.assets.game_extract import skin_reuse, unity_original
from app.assets.rig import validate_rig


def _bone(name, parent, scale=1.0):
    return dict(name=name, parent=parent, translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[scale] * 3)


# The original's rig also carries an eye chain the outfit's meshes never skin; the outfit adds a chain of its own
# before its body bones, so the same joints sit at other indices.
ORIGINAL = [_bone("Root", -1), _bone("Hips", 0), _bone("Spine", 1), _bone("Head", 2), _bone("Eye", 3), _bone("EyeLid", 4)]
OUTFIT = [_bone("Root", -1), _bone("Skirt", 0, scale=2), _bone("Hips", 0), _bone("Spine", 2), _bone("Head", 3)]
FAMILY = "Avatar_Female_Size02_Test"
FRAMES = 2


def _json(file, value):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(value), encoding="utf-8")


def _rig(bones):
    component = dict(geometry_hash="11111111", component_ordinal=0, first_index=0, index_count=3,
                     vertex_sha256="a" * 64, index_sha256="b" * 64, bone_map={"0": 0})
    return dict(format="mod-viewer-rig", version=2, coordinate_space="asset", bones=bones, components=[component])


def _clip(directory, rig_id, key, keyed, motion=None, weights=True):
    """A v2 clip whose bone ``b`` holds translation ``(b, frame, 0)``, with morph weights and a root-motion track."""
    count = len(ORIGINAL)
    directory.mkdir(parents=True, exist_ok=True)
    rows = [[b, frame, 0, 0, 0, 0, 1, 1, 1, 1] for frame in range(FRAMES) for b in range(count)]
    data = np.asarray(rows, "<f4").tobytes()
    metadata = dict(format="mod-viewer-animation", version=2, coordinate_space="asset", layout="frame-major-tqs-f32le",
                    skeleton_id=rig_id, frame_count=FRAMES, bone_count=count, duration=1, data_file=key + ".bin",
                    keyed_bones=keyed)
    if weights:
        data += struct.pack(f"<{FRAMES}f", .25, .75)
        metadata["morphs"] = dict(names=["Blink"], file="facial.glb", sha256="0" * 64, components=[])
    if motion is not None:
        data += np.asarray([[9, frame, 0, 0, 0, 0, 1] for frame in range(FRAMES)], "<f4").tobytes()
        metadata["root_motion"] = dict(bone=motion)
    (directory / (key + ".bin")).write_bytes(data)
    metadata["sha256"] = hashlib.sha256(data).hexdigest()
    _json(directory / (key + ".json"), metadata)
    return dict(id=key, name=key, file=key + ".json", duration=1)


def _original(root, name="Original", family=FAMILY, game="zzz", clips=True, named=False):
    asset = root / name
    _json(asset / "Rig.json", _rig(ORIGINAL))
    rig_id = validate_rig(json.loads((asset / "Rig.json").read_text()))["id"]
    report = dict(game=game)
    if family:
        report["family"] = family
    _json(asset / "RigExtraction.json", report)
    entries = []
    if clips:
        # Every clip keys the eye chain, so it is part of the original's core body; Wave rides its root motion on it.
        keyed = list(range(len(ORIGINAL)))
        entries = [_clip(asset / "Animation", rig_id, "Idle", keyed, motion=1),
                   _clip(asset / "Animation", rig_id, "Wave", keyed, motion=4),
                   _clip(asset / "Animation", rig_id, "Pose", keyed, weights=False)]
        for entry in entries:
            if named:
                entry["name"] = f"{FAMILY}_Ani_{entry['id']}"
    sequence = dict(id="OriginalSequence", name="Original sequence", cyclic=False, restart=0, steps=[
        dict(clip="Idle", start=0, leave=.5, fade=0), dict(clip="Pose", start=0, leave=1, fade=0)])
    _json(asset / "Animation" / "manifest.json", dict(format="mod-viewer-animations", version=1, skeleton_id=rig_id,
                                                      clips=entries, sequences=[sequence]))
    return asset


@pytest.fixture
def published(monkeypatch):
    blobs = []
    monkeypatch.setattr("app.assets.animations.server.publish_geometry", lambda blob, **_: blobs.append(bytes(blob)) or f"/g/{len(blobs)}")
    monkeypatch.setattr("app.assets.animations.server.release_geometry", lambda url: None)
    return blobs


def test_an_outfit_plays_the_originals_clips_on_the_bones_both_rigs_have(tmp_path, published):
    _original(tmp_path)
    rig = validate_rig(_rig(OUTFIT))
    skin = tmp_path / "Skin"
    _json(skin / "Rig.json", _rig(OUTFIT))
    own = dict(id="OwnSequence", name="Own sequence", cyclic=False, restart=0, steps=[
        dict(clip="Idle", start=0, leave=.5, fade=0), dict(clip="Pose", start=0, leave=1, fade=0)])

    def manifest(runtime=(), **pointer):
        # The sequences name the shared clips by the catalog ids the original's library gives them.
        library = shared_animations.from_original(str(tmp_path), dict(asset="Original", label="Original", partial=True), rig)
        ids = {clip["id"]: shared_animations.catalog_id(library["name"], clip["id"]) for clip in library["clips"]}
        sequence = dict(own, steps=[dict(step, clip=ids[step["clip"]]) for step in own["steps"]])
        _json(skin / "Animation" / "manifest.json", dict(format="mod-viewer-animations", version=1, skeleton_id=rig["id"],
                                                         clips=[], sequences=[sequence], runtime_bones=list(runtime), original=dict(asset="Original", label="Original", **pointer)))

    # Without the partial proof the original's whole body is required, which an outfit's own rig never carries.
    manifest()
    assert animations.AnimationSessions().catalog(str(tmp_path), "Skin", rig, lambda: True)["animations"] == []
    manifest(partial=True)
    sessions = animations.AnimationSessions()
    # The outfit's chains the original never keys stay at rest unless the outfit's own manifest names them runtime-driven.
    plain = sessions.catalog(str(tmp_path), "Skin", rig, lambda: True)
    assert "secondary_bones" not in sessions.load(plain["animation_session"], plain["animations"][0]["id"])["clip"]
    manifest(runtime=[1], partial=True)
    sessions = animations.AnimationSessions()
    catalog = sessions.catalog(str(tmp_path), "Skin", rig, lambda: True)
    # Wave rides its root motion on a bone the outfit lacks, so it is not offered; the others are.
    assert [clip["name"] for clip in catalog["animations"]] == ["Original / Idle", "Original / Pose"]
    assert [item["name"] for item in catalog["animation_sequences"]] == ["Own sequence", "Original sequence"]

    result = sessions.load(catalog["animation_session"], catalog["animations"][0]["id"])
    assert result["status"] == "ok"
    clip = result["clip"]
    assert (clip["version"], clip["layout"], clip["bone_count"], clip["root_motion"]) == (2, "frame-major-tqs-f32le", 5, {"bone": 2})
    assert "morphs" not in clip and clip["keyed_bones"] == [0, 2, 3, 4] and clip["secondary_bones"] == [1]
    blob = published[-1]
    table = FRAMES * len(OUTFIT) * 40
    # The original's weight columns are dropped; the root-motion track follows the bone table unchanged.
    assert len(blob) == table + FRAMES * 7 * 4
    rows = np.frombuffer(blob[:table], "<f4").reshape(FRAMES, len(OUTFIT), 10)
    assert rows[1, [0, 2, 3, 4], 1].tolist() == [1, 1, 1, 1] and rows[1, [0, 2, 3, 4], 0].tolist() == [0, 1, 2, 3]
    # The outfit's own chain holds its rest row, scale included.
    assert rows[1, 1].tolist() == [0, 0, 0, 0, 0, 0, 1, 2, 2, 2]
    assert np.frombuffer(blob[table:], "<f4").reshape(FRAMES, 7)[:, :2].tolist() == [[9, 0], [9, 1]]
    # A clip without weights or root motion carries neither.
    pose = sessions.load(catalog["animation_session"], catalog["animations"][1]["id"])["clip"]
    assert "root_motion" not in pose and len(published[-1]) == table


@pytest.mark.parametrize("rig", [
    ([_bone("Root", -1), _bone("Hips", 0, scale=2), _bone("Spine", 1), _bone("Head", 2)]),  # another body's rest scale
    ([_bone("Other", -1), _bone("Hips", 0), _bone("Spine", 1), _bone("Head", 2)]),  # no shared root
])
def test_an_outfit_on_another_body_shares_nothing(tmp_path, rig):
    _original(tmp_path)
    assert shared_animations.from_original(str(tmp_path), dict(asset="Original", label="Original", partial=True),
                                           validate_rig(_rig(rig))) is None


@pytest.mark.parametrize("family, original, expected", [
    ("Avatar_Female_Size02_Belle_Swimwear", "Avatar_Female_Size02_Belle", True),
    ("Avatar_Girl_Bow_AyakaCostumeFlandre", "Avatar_Girl_Bow_Ayaka", True),
    ("Avatar_Female_Size02_Belle", "Avatar_Female_Size02_Belle", False),
    ("Avatar_Female_Size02_Belle2", "Avatar_Female_Size02_Belle", False),  # another name, not an outfit
    ("Avatar_Female_Size02_Belle_", "Avatar_Female_Size02_Belle", False),
    ("Avatar_Female_Size02_Belle", "Avatar_Female_Size02_Belle_Swimwear", False),
    ("Avatar_Female_Size02_Belle_Swimwear", "", False),
])
def test_outfit_families_extend_their_originals_at_a_name_boundary(family, original, expected):
    assert unity_original.is_outfit(family, original) is expected


def test_the_original_is_the_longest_extracted_family_that_proves_the_body(tmp_path, monkeypatch):
    skin = FAMILY + "_Outfit_Summer_Night"
    _original(tmp_path, "Plain", family=None, named=True)  # extracted before families were recorded: its clip names give it
    _original(tmp_path, "Mid", family=FAMILY + "_Outfit")
    _original(tmp_path, "OtherGame", family=FAMILY + "_Outfit_Summer", game="gi")
    _original(tmp_path, "Empty", family=FAMILY + "_Outfit_Summer", clips=False)
    _original(tmp_path, "Stranger", family="Avatar_Female_Size02_Else")
    offered = ["Stranger", "Plain", "OtherGame", "Empty", "Mid", "Missing"]
    monkeypatch.setattr(skin_reuse, "indexed_assets", lambda root, extraction: [tmp_path / name for name in offered])
    rig = validate_rig(_rig(OUTFIT))
    # The longest family wins unless it has no clips for this body or belongs to another game.
    pointer, library = unity_original.find(str(tmp_path), "zzz", skin, rig)
    assert pointer == dict(asset="Mid", label="Mid", partial=True) and [clip["id"] for clip in library["clips"]] == ["Idle", "Pose"]
    offered[:] = ["Plain", "Stranger"]
    assert unity_original.find(str(tmp_path), "zzz", skin, rig)[0]["asset"] == "Plain"
    assert unity_original.find(str(tmp_path), "zzz", "Avatar_Male_Size02_Else_Outfit", rig) is None
