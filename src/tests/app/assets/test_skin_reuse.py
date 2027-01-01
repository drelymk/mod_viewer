import dataclasses
from copy import copy, deepcopy
import hashlib
import json
import shutil
import struct
import threading

import numpy as np
import pytest

from app.assets import animations, shared_animations
from app.assets.game_extract import native, nte, pipeline, skin_reuse, wuwa_layout, wwmi
from app.assets.rig import validate_rig
from .test_game_extraction import BASE, CHARACTER, LAYER, MESH, SKELETON, attributes, fixture, psa, string

# A sibling outfit's mesh: its folder differs from the Skeleton's, so it borrows the original's rig.
SKIN_MESH = CHARACTER + "/Skin02/Model/Model02"
# An outfit with a Skeleton of its own: the character-level clips stay on the original's, its ribbon layers are its own.
SKIN_SKELETON = CHARACTER + "/Skin02/Model/Skeleton02"
SKIN_LAYER = CHARACTER + "/Skin02/RibbonAnim/Rib_Clip01"
BONES = [dict(name="Root", parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1]),
         dict(name="Secondary01", parent=0, translation=[1, 2, 3], rotation=[0, 0, 0, 1], scale=[1, 1, 1])]
SKIN_ROWS = [(0, 0, 0, 0, 0, 0, 1), (1, 2, 3, 0, 0, 0, 1), (0, 0, 0, 0, 0, 0, 1), (7, 8, 9, 0, 0, 1, 0)]

SEQUENCE = dict(id="Sequence01", name="Sequence01", cyclic=False, restart=0, steps=[
    dict(clip="Clip01", start=0, leave=.5, fade=0), dict(clip="Clip01", start=0, leave=1, fade=0)])


def _extract(tmp_path, client, root, record, name, originals=None, layout=wuwa_layout.LAYOUT, mesh=None, **options):
    """Extract *name*; any *originals* (even none) enable skin reuse, as both Unreal games do.

    The mesh is the outfit sitting beside the Skeleton unless *originals* are offered: then it is a sibling
    outfit's (override with *mesh*)."""
    output = tmp_path / name
    mesh = mesh or (MESH if originals is None else SKIN_MESH)
    client, search = copy(client), client.search
    client.search = lambda query, kind, under: [mesh] if kind == "SkeletalMesh" else search(query, kind, under)
    result, _ = pipeline.build(client, str(root), record, output, "Character01", lambda *_: None, threading.Event(),
                               layout=layout, originals=None if originals is None else lambda: list(originals),
                               **options)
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
    with pytest.raises(ValueError, match="Extract the rig and animations of 'Character01' first"):
        _extract(tmp_path, client, root, record, "missing", [])
    assert not (tmp_path / "missing").exists()

    base, built = _extract(tmp_path, client, root, record, "built")
    assert base["secondary"] == 1 and "reused_from" not in base
    shutil.copytree(built, root / "Original")
    shutil.copytree(built, tmp_path / "elsewhere")
    with pytest.raises(ValueError, match="Extract the rig and animations of 'Character01' first"):  # not in this Asset Folder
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

    # An outfit beside a Skeleton of its own converts its own clips even when originals are offered.
    own, built_own = _extract(tmp_path, client, root, record, "own", [root / "Original"], mesh=MESH)
    assert "reused_from" not in own and own["clips"] == 1 and (built_own / "Animation/Clip01.bin").is_file()

    # A view-only build always plays the original's clips, found under the Asset Folder it names.
    forced, forced_dir = _extract(tmp_path, client, root, record, "forced", [tmp_path / "elsewhere"], mesh=MESH,
                                  originals_root=tmp_path, always_reuse=True)
    assert forced["reused_from"] == "elsewhere" and not (forced_dir / "Animation/Clip01.bin").exists()
    assert _json(forced_dir / "Animation/manifest.json")["original"]["by_name"] is True
    assert "by_name" not in _json(skin / "Animation/manifest.json")["original"]


@pytest.mark.parametrize("change, message", [
    (_rename_bone, "cannot be used for this skin"),
    (_drop_library, "cannot be used for this skin"),
    (_other_skeleton, "Extract the rig and animations of 'Character01' first"),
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
    found = {}
    layout = dataclasses.replace(wuwa_layout.LAYOUT, physics_bones=lambda _client, skeleton, rig, _cancel: found.update(skeleton=skeleton) or ("Layer01", [1], [CHAIN]))
    report, built = _extract(tmp_path, client, root, record, "built", layout=layout)
    assert found["skeleton"] == SKELETON and (report["physics_layer"], report["physics_bones"], report["physics_settings"]) == ("Layer01", 1, True)
    manifest = _json(built / "Animation/manifest.json")
    assert (manifest["physics_bones"], manifest["physics_settings"]) == ([1], [CHAIN])
    shutil.copytree(built, root / "Original")
    report, skin = _extract(tmp_path, client, root, record, "skin", [root / "Original"], layout)
    manifest = _json(skin / "Animation/manifest.json")
    assert report["physics_layer"] == "Layer01" and (manifest["physics_bones"], manifest["physics_settings"]) == ([1], [CHAIN])
    # The skin's physics settings apply only to held tracks in the original's clips.
    shutil.copytree(skin, root / "Skin")
    _edit(root / "Original/Animation/Clip01.json", lambda clip: clip.update(keyed_bones=[0, 1]))
    rig = validate_rig(_json(skin / "Rig.json"))

    def load():
        sessions = animations.AnimationSessions()
        catalog = sessions.catalog(str(root), "Skin", rig, lambda: True)
        return sessions.load(catalog["animation_session"], catalog["animations"][0]["id"])["clip"]
    clip = load()
    assert "secondary_bones" not in clip
    # Hold the second joint's local track across frames.
    file = root / "Original/Animation/Clip01.bin"
    data = bytearray(file.read_bytes())
    data[3 * 28:4 * 28] = data[28:2 * 28]
    file.write_bytes(data)
    _edit(root / "Original/Animation/Clip01.json", lambda value: value.update(sha256=hashlib.sha256(data).hexdigest()))
    clip = load()
    assert clip["secondary_bones"] == [1] and clip["secondary_chains"] == [CHAIN]
    # Unusable settings fall back to the generic spring for the same bones.
    _edit(root / "Skin/Animation/manifest.json", lambda value: value["physics_settings"][0].update(damping=2))
    clip = load()
    assert clip["secondary_bones"] == [1] and "secondary_chains" not in clip
    # Bones without settings (an unreadable curve) are written without them.
    layout = dataclasses.replace(layout, physics_bones=lambda *_args: ("Layer01", [1], None))
    report, unsettled = _extract(tmp_path, client, root, record, "unsettled", layout=layout)
    assert report["physics_settings"] is False and "physics_settings" not in _json(unsettled / "Animation/manifest.json")

    # An unreadable layer is reported and leaves the key-statistics fallback.
    def fail(*_args):
        raise ValueError("The game holds more physics layers than the extractor reads.")
    layout = dataclasses.replace(layout, physics_bones=fail)
    report, failed = _extract(tmp_path, client, root, record, "failed", layout=layout)
    assert report["physics_error"].startswith("The game holds") and report["physics_bones"] == 0
    assert "physics_layer" not in report and "physics_bones" not in _json(failed / "Animation/manifest.json")


@pytest.mark.parametrize("skeleton, mesh, expected", [
    # A mesh beside its own Skeleton (including an outfit whose Skeleton is its own) is no skin.
    ("Client/Content/Aki/Character/Role/Body01/Name01/Outfit01/Model/Outfit01_Skeleton",
     "Client/Content/Aki/Character/Role/Body01/Name01/Outfit01/Model/Outfit01", False),
    ("Client/Content/Aki/Character/Role/Body01/Name01/Outfit02/Model/Outfit02_Skeleton",
     "Client/Content/Aki/Character/Role/Body01/Name01/Outfit02/Model/Outfit02", False),
    # A sibling outfit pointing at the original's Skeleton is one.
    ("Client/Content/Aki/Character/Role/Body01/Name01/Outfit01/Model/Outfit01_Skeleton",
     "Client/Content/Aki/Character/Role/Body01/Name01/Outfit02/Model/Outfit02", True),
    ("Client/Content/Characters/Player/id01/animation/Rig01", "Client/Content/Characters/Player/id01/Mesh01", True),
    ("Client/Content/Characters/Player/id01/Rig01", "Client/Content/Characters/Player/id01/Mesh01", False),
])
def test_a_mesh_borrows_a_skeleton_that_sits_in_another_folder(skeleton, mesh, expected):
    assert skin_reuse.borrows(skeleton, mesh) is expected


def test_both_unreal_adapters_offer_the_indexed_assets_below_the_asset_folder_as_originals(tmp_path, monkeypatch):
    (tmp_path / "Original").mkdir()
    indexes = {str(tmp_path): {"assets": [{"path": "Original"}, {"path": "../escape"}, {"path": "Missing"}, "invalid"]}}
    monkeypatch.setattr(skin_reuse.asset_index, "load_index", lambda asset_type, folder: indexes.get(folder))
    for extraction in (nte.EXTRACTION, wwmi.EXTRACTION):
        assert skin_reuse.indexed_assets(str(tmp_path), extraction) == [tmp_path / "Original"]
        assert skin_reuse.indexed_assets(str(tmp_path / "other"), extraction) == []
    offered = []
    monkeypatch.setattr(pipeline, "build", lambda *args, originals, **kwargs: offered.append(originals()))
    wwmi.build(None, str(tmp_path), None, None, "", None, None)
    assert offered == [[tmp_path / "Original"]]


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


def _own_skeleton(client):
    """A client whose outfit has its own Skeleton: the character clip sits on the original's, its ribbon layer on its own."""
    client, export, batch, search = copy(client), client.export, client.batch, client.search

    def find(query, kind, under):
        return [SKIN_MESH] if kind == "SkeletalMesh" else [BASE, SKIN_LAYER] if kind == "AnimSequence" else search(query, kind, under)

    def read(kind, package, destination, format=None):
        files = export(kind, package, destination, format)
        if kind == "json" and package == SKIN_MESH:
            files[0].write_bytes(json.dumps([dict(Type="SkeletalMesh", Properties=dict(Skeleton=dict(ObjectPath=SKIN_SKELETON + ".0")))]).encode())
        return files

    def fetch(kind, packages, destination, format=None):
        result = batch(kind, [LAYER if package == SKIN_LAYER else package for package in packages], destination, format)
        if LAYER in result:
            file = destination / ("Rib_Clip01" + (".json" if kind == "json" else ".psa"))
            if kind == "json":
                rows = json.loads(file.read_text())
                rows[0]["Properties"]["Skeleton"]["ObjectPath"] = SKIN_SKELETON + ".0"
                file.write_text(json.dumps(rows))
            else:
                file.write_bytes(psa(BONES, SKIN_ROWS))
            result[SKIN_LAYER] = result.pop(LAYER)
        return result
    client.search, client.export, client.batch = find, read, fetch
    return client


def _rename_original_chain(original):
    """Make the original's second bone another joint than the skin's, keeping its library consistent."""
    raw = _json(original / "Rig.json")
    raw["bones"][1]["name"] = "OriginalChain01"
    (original / "Rig.json").write_text(json.dumps(raw))
    identity = validate_rig(raw)["id"]
    for file in (original / "Animation").glob("*.json"):
        _edit(file, lambda value: value.update(skeleton_id=identity))


def test_a_skin_with_its_own_skeleton_shares_the_originals_body_and_bakes_its_own_ribbon_layer(tmp_path, published):
    root, _asset, record, client, _rows = fixture(tmp_path)
    _, built = _extract(tmp_path, client, root, record, "built")
    original = root / "Original"
    shutil.copytree(built, original)
    _rename_original_chain(original)
    # The original has not been extracted in this Asset Folder: the skin refuses instead of keeping only its own clips.
    with pytest.raises(ValueError, match="Extract the rig and animations of 'Character01' first"):
        _extract(tmp_path, _own_skeleton(client), root, record, "missing", [])

    result, skin = _extract(tmp_path, _own_skeleton(client), root, record, "skin", [original])
    assert (result["shared_from"], result["shared_clips"], result["shared_layers"], result["clips"]) == ("Original", 1, 1, 0)
    assert "reused_from" not in result
    manifest = _json(skin / "Animation/manifest.json")
    assert manifest["original"] == dict(asset="Original", label="Original") and manifest["layer_bones"] == [1]
    assert [layer["library"].startswith("original-") for layer in manifest["shared_layers"]] == [True]

    rig = validate_rig(_json(skin / "Rig.json"))
    shutil.copytree(skin, root / "Skin")
    catalog, frames = _play(root, "Skin", rig, published)
    assert [clip["name"] for clip in catalog["animations"]] == ["Original / Clip01"]
    stored = np.frombuffer((built / "Animation/Clip01.bin").read_bytes(), "<f4").reshape(frames.shape)
    # The body is the original's; the joint only the skin has plays the skin's own layer, never the original's chain motion.
    assert np.array_equal(frames[:, 0], stored[:, 0])
    assert frames[-1, 1].tolist() == [7, 8, 9, 0, 0, 1, 0] and stored[-1, 1].tolist() == [1, 2, 3, 0, 0, 1, 0]
    assert catalog["animations"][0]["shared"] is True

    # Another character's original (its body is not on this rig) cannot serve the skin.
    shutil.rmtree(skin)
    _edit(original / "Rig.json", lambda value: value["bones"][0].update(name="Pelvis01"))
    _rename_original_chain(original)
    with pytest.raises(ValueError, match="cannot be used for this skin"):
        _extract(tmp_path, _own_skeleton(client), root, record, "other", [original])


@pytest.mark.parametrize("moved", [False, True])
def test_a_skin_shows_the_originals_props_on_the_shared_clips(tmp_path, published, moved):
    root, _asset, record, client, _rows = fixture(tmp_path)
    _, built = _extract(tmp_path, client, root, record, "built")
    original = root / "Original"
    shutil.copytree(built, original)
    geometry = animations.pack_prop(np.zeros((3, 3)), np.tile([0, 0, 1], (3, 1)), np.zeros((3, 2)), np.zeros((3, 4)),
                                    np.tile([1, 0, 0, 0], (3, 1)), [0, 1, 2])
    track = np.array([[0, 0, 0, 0, 0, 0, 1]] * 2, "<f4").tobytes()
    (original / "Animation/Props").mkdir()
    files = {}
    for data in (geometry, track):
        files[data] = hashlib.sha256(data).hexdigest()
        (original / f"Animation/Props/{files[data][:32]}.bin").write_bytes(data)

    def prop(name, socket, clip):
        return dict(id=name, name=name, file=f"Props/{files[geometry][:32]}.bin", layout=animations.PROP_LAYOUT,
                    sha256=files[geometry], vertex_count=3, index_count=3, socket=socket, bone_count=1,
                    tracks={clip: dict(file=f"Props/{files[track][:32]}.bin", sha256=files[track], frame_count=2,
                                       duration=1.0, start=0.0, end=1.0)})
    # Only a clip the skin plays and a socket whose rest pose it shares can place an original's prop.
    _edit(original / "Animation/manifest.json", lambda manifest: manifest.update(props=[
        prop("Held", 0, "Clip01"), prop("Hand", 1, "Clip01"), prop("Absent", 0, "Missing01")]))
    raw = _json(original / "Rig.json")
    if moved:
        raw["bones"][1]["translation"] = [5, 6, 7]
    rig = validate_rig(raw)
    (root / "Skin/Animation").mkdir(parents=True)
    (root / "Skin/Animation/manifest.json").write_text(json.dumps(dict(
        format="mod-viewer-animations", version=1, skeleton_id=rig["id"], clips=[], original=dict(asset="Original", label="Original"))))

    sessions = animations.AnimationSessions()
    catalog = sessions.catalog(str(root), "Skin", rig, lambda: True)
    clip_id = catalog["animations"][0]["id"]
    names = [item["name"] for item in catalog["animation_props"]]
    assert names == (["Held"] if moved else ["Held", "Hand"])
    assert all(item["id"].startswith("original-") for item in catalog["animation_props"])
    published.clear()
    served = sessions.load_props(catalog["animation_session"])["props"]
    # Geometry and tracks come from the original's folder, keyed by the shared clip's catalog id.
    assert [item["name"] for item in served] == names and all(item["data"]["length"] == len(geometry) for item in served)
    assert [item["socket"] for item in served] == ([0] if moved else [0, 1])
    assert all(list(item["tracks"]["clips"]) == [clip_id] for item in served)
    assert sessions.load_props(catalog["animation_session"], [])["props"] == []
