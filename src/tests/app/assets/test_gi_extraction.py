"""Synthetic Genshin Impact archive, metadata index and pointer contracts."""

from collections import Counter
from copy import deepcopy
import json
import os
import shutil
import threading
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from app.assets import index
from app.assets.game_extract import (gi_index, gi_pipeline, gi_props, gi_runtime, unity_index, unity_native,
                                     unity_prop_textures, unity_rig)
from app.settings import paths


def write_block(folder, relative, data=b"block"):
    path = folder / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def rows_for(block):
    number = int(block.rsplit("/", 1)[-1].split(".", 1)[0])

    def row(name, kind, cab, offset, path_id, **extra):
        return dict(name=name, type=kind, block=block, cab=cab, offset=offset, file_ordinal=0, path_id=path_id, **extra)

    return [
        row("Avatar_Type01_Name01", "AnimatorController", "CAB-04", 0, number * 10 + 1),
        row("Clip01", "AnimationClip", "CAB-02", 8, number * 10 + 2),
        row("Mesh01", "Mesh", "CAB-01", 16, number * 10 + 3, shape=[[3, 3]]),
        row("Avatar_Type01_Name01_ModelAvatar", "Avatar", "CAB-01", 16, number * 10 + 4),
        # Facial routes keep only path and pointers; null-mesh renderers are not indexed.
        row("", "SkinnedMeshRenderer", "CAB-01", 16, number * 10 + 5, materials=["CAB-05"],
            renderer=dict(path="Part01", mesh=dict(cab="cab-01", path_id=number * 10 + 3),
                          avatar=dict(cab="cab-01", path_id=number * 10 + 4), bone_paths=["Root"], blend_shape_count=2)),
        row("", "SkinnedMeshRenderer", "CAB-01", 16, number * 10 + 6, materials=["CAB-08"],
            renderer=dict(path="Part02", mesh=dict(cab="cab-01", path_id=0),
                          avatar=dict(cab="cab-01", path_id=number * 10 + 4), bone_paths=["Root"], blend_shape_count=0)),
        # Material and texture files are kept only where character renderers lead.
        row("", "File", "CAB-05", 40, 0), row("", "File", "CAB-06", 48, 0), row("", "File", "CAB-07", 56, 0),
        row("", "File", "CAB-08", 64, 0),
        row("", "Material", "CAB-05", 40, number * 10 + 7, textures=["CAB-06"]),
        row("", "Material", "CAB-05", 40, number * 10 + 8, textures=None),
        row("", "Material", "CAB-07", 56, number * 10 + 9, textures=["CAB-07"]),
        # World meshes, their renderers and other controllers are dropped; Clip02 stays only
        # because a skill object's controller points to it.
        row("Rock01", "Mesh", "CAB-09", 72, number * 10 + 10, shape=[[3, 3]]),
        row("", "SkinnedMeshRenderer", "CAB-09", 72, number * 10 + 11, materials=["CAB-07"],
            renderer=dict(path="Rock", mesh=dict(cab="cab-09", path_id=number * 10 + 10),
                          avatar=dict(cab="cab-09", path_id=number * 10 + 12), bone_paths=["Root"], blend_shape_count=0)),
        row("Monster01_ModelAvatar", "Avatar", "CAB-09", 72, number * 10 + 12),
        row("Monster01", "AnimatorController", "CAB-09", 72, number * 10 + 13),
        row("Clip02", "AnimationClip", "CAB-03", 80, number * 10 + 14),
        # Skill objects named for the family token stay for the name-paired preview; others do not.
        row("SkillObj_Name01_Chair01_ModelAvatar", "Avatar", "CAB-10", 88, number * 10 + 15),
        row("Chair01_Model", "Mesh", "CAB-10", 88, number * 10 + 16, shape=[[3, 3]]),
        row("Ani_SkillObj_Name01_Chair01_Idle01", "AnimationClip", "CAB-11", 96, number * 10 + 17),
        row("SkillObj_Other01_Cup01_ModelAvatar", "Avatar", "CAB-12", 104, number * 10 + 18),
        row("Cup01_Model", "Mesh", "CAB-12", 104, number * 10 + 19, shape=[[3, 3]]),
        row("Ani_SkillObj_Other01_Cup01_Idle01", "AnimationClip", "CAB-13", 112, number * 10 + 20),
        # A skill object shared by name keeps its bundle's meshes and the plain effect clips named for it
        # or for the family; effect clips of other families are dropped.
        row("SkillObj_Shared01_ModelAvatar", "Avatar", "CAB-17", 144, number * 10 + 26),
        row("Shared01_Model", "Mesh", "CAB-17", 144, number * 10 + 27, shape=[[3, 3]]),
        row("Eff_Ani_SkillObj_Shared01_Idle", "AnimationClip", "CAB-18", 152, number * 10 + 28),
        row("Eff_Ani_Avatar_Type01_Name01_Idle_00", "AnimationClip", "CAB-18", 152, number * 10 + 29),
        row("Eff_Ani_Avatar_Type02_Name02_Idle_00", "AnimationClip", "CAB-18", 152, number * 10 + 30),
        # A prefab named for the character token alone mounts an object too: it, the controller its Animator
        # plays and that controller's clip stay; another token's prefab does not.
        row("Eff_Ani_Name01_Show_Cap", "AnimatorController", "CAB-19", 160, number * 10 + 31),
        row("Eff_Ani_Name01_Show_Cap", "AnimationClip", "CAB-20", 168, number * 10 + 32),
        *(row(name, "Follow", "CAB-14", 120, number * 10 + 33 + offset, follow="CatalystL", enabled=True, animators=[dict(
            avatar=None, controller=dict(cab="cab-19", path_id=number * 10 + 31), path="Object01",
            chain=[dict(translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1])], meshes=[])])
          for offset, name in enumerate(("Eff_Avatar_Name01_Show_Cap", "Eff_Avatar_Other01_Show_Cap"))),
        # An effect prefab whose legacy Animation plays a clip directly over a static mesh keeps the clip and the mesh.
        row("Eff_Ani_Name01_Show01", "AnimationClip", "CAB-21", 176, number * 10 + 34),
        row("Show01_Mesh", "Mesh", "CAB-22", 184, number * 10 + 35, shape=[[3, 3]]),
        row("Eff_Avatar_Type01_Name01_Show01", "Follow", "CAB-14", 120, number * 10 + 36, follow="WeaponR", enabled=True,
            animators=[dict(avatar=None, controller=None, animations=[dict(cab="cab-21", path_id=number * 10 + 34)], path="",
                            chain=[], meshes=[dict(path="Node01", chain=[dict(translation=[0, 0, 0], rotation=[0, 0, 0, 1],
                                                                              scale=[1, 1, 1])],
                                                   mesh=dict(cab="cab-22", path_id=number * 10 + 35),
                                                   renderer=dict(cab="CAB-14", path_id=number * 10 + 37, file_ordinal=0, offset=120),
                                                   materials=[])])]),
        # A prefab with legacy Animations but no meshes of its own plays a skill object's clip: it and the clip stay.
        row("Eff_Ani_Name01_Show02", "AnimationClip", "CAB-23", 192, number * 10 + 38),
        row("Eff_Avatar_Type01_Name01_Show02", "Follow", "CAB-14", 120, number * 10 + 39, follow="CatalystL", enabled=True,
            animators=[dict(avatar=None, controller=None, animations=[dict(cab="cab-23", path_id=number * 10 + 38)], path="Node01",
                            chain=[dict(translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[0, 0, 0])], meshes=[])]),
        # Skill objects' own controllers chain their clips; other families' are dropped.
        row("Ani_SkillObj_Name01_Chair01_Show01", "AnimatorController", "CAB-15", 128, number * 10 + 24),
        row("Ani_SkillObj_Other01_Cup01_Show01", "AnimatorController", "CAB-16", 136, number * 10 + 25),
        # Effect prefabs stay only while they mount a kept skill object: by its Avatar or, for a
        # generic rig without one, by playing its own controller.
        *(row(name, "Follow", "CAB-14", 120, number * 10 + 21 + offset, follow="Point01", enabled=True, animators=[dict(
            avatar=dict(cab=cab, path_id=number * 10 + avatar) if avatar else None,
            controller=dict(cab=cab, path_id=number * 10 + controller) if controller else None, path="Object01",
            chain=[dict(translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1])])])
          for offset, (name, cab, avatar, controller) in enumerate((
              ("Eff_Chair01", "cab-10", 15, None), ("Eff_Cup01", "cab-12", 18, None), ("Eff_Monster01", "cab-09", 12, None),
              ("Eff_Chair01_Generic", "cab-15", None, 24), ("Eff_Cup01_Generic", "cab-16", None, 25)))),
    ]


class Client:
    def __init__(self, folder, mutate=lambda row: row):
        self.root, self.mutate = folder.resolve(), mutate

    def scan_many(self, files):
        return [self.mutate(row) for file in files for row in rows_for(file.relative_to(self.root).as_posix())]

    def read(self, row):
        assert row["type"] == "AnimatorController" and row["name"] in (
            "Avatar_Type01_Name01", "Ani_SkillObj_Name01_Chair01_Show01", "Eff_Ani_Name01_Show_Cap")
        # The object's controller keeps a clip whose name does not carry the object's.
        leaf = (dict(cab="cab-02", path_id=12, node_index=0, threshold=None) if row["name"] == "Avatar_Type01_Name01"
                else dict(cab="cab-20", path_id=row["path_id"] + 1, node_index=0, threshold=None)
                if row["name"] == "Eff_Ani_Name01_Show_Cap" else dict(cab="cab-03", path_id=14, node_index=0, threshold=None))
        return dict(states=[dict(name="Idle", motions=[dict(blend_type=0, leaves=[leaf]), None])])


def test_gi_folder_validation_and_effective_block_set(tmp_path):
    missing = tmp_path / "missing"
    missing.mkdir()
    with pytest.raises(ValueError, match="Choose the Genshin Impact game folder"):
        gi_runtime.validate_folder(missing)
    (missing / "YuanShen_Data").mkdir()
    with pytest.raises(ValueError, match="global Genshin Impact client layout"):
        gi_runtime.validate_folder(missing)

    folder = tmp_path / "game"
    streaming = gi_runtime.BLOCK_DIRS[0]
    persistent = gi_runtime.BLOCK_DIRS[1]
    for relative in (streaming + "/00/1.blk", streaming + "/00/2.blk", streaming + "/01/3.blk", persistent + "/00/2.blk", persistent + "/02/4.blk"):
        write_block(folder, relative)
    write_block(folder, streaming + "/loose.blk")
    root = folder.resolve()
    files = gi_runtime.archives(folder)
    assert len(files) == 4
    relatives = {file.relative_to(root).as_posix() for file in files}
    assert relatives == {streaming + "/00/1.blk", persistent + "/00/2.blk", streaming + "/01/3.blk", persistent + "/02/4.blk"}
    assert streaming + "/loose.blk" not in relatives
    # Persistent overrides the StreamingAssets block with the same relative path.
    assert next(file for file in files if file.name == "2.blk").relative_to(root).as_posix() == persistent + "/00/2.blk"

    # A missing Persistent tree is valid and leaves only StreamingAssets archives.
    shutil.rmtree(folder / gi_runtime.DATA / "Persistent")
    assert len(gi_runtime.archives(folder)) == 3

    empty = tmp_path / "empty"
    (empty / streaming / "00").mkdir(parents=True)
    write_block(empty, streaming + "/loose.blk")
    with pytest.raises(ValueError, match="contains no block archives"):
        gi_runtime.archives(empty)


def test_gi_archives_reject_linked_block_directories(tmp_path):
    folder = tmp_path / "game"
    blocks = folder / gi_runtime.BLOCK_DIRS[0]
    target = tmp_path / "elsewhere"
    write_block(target, "1.blk")
    blocks.mkdir(parents=True)
    try:
        os.symlink(target, blocks / "00", target_is_directory=True)
    except OSError:
        # Junctions need no extra privilege on Windows, unlike symbolic links.
        try:
            import _winapi
            _winapi.CreateJunction(str(target), str(blocks / "00"))
        except (ImportError, OSError):
            pytest.skip("Links are unavailable.")
    with pytest.raises(ValueError, match="linked directories"):
        gi_runtime.archives(folder)


def test_gi_index_lifecycle_identity_and_staleness(tmp_path, monkeypatch):
    folder = tmp_path / "game"
    block = write_block(folder, gi_runtime.BLOCK_DIRS[0] + "/00/1.blk")
    monkeypatch.setattr(paths, "asset_index_dir", lambda: str(tmp_path / "index"))
    assert gi_index.index_path(folder).name.startswith("game-gimi-")
    cancel = threading.Event()
    client = Client(folder)
    assert gi_index.status(folder)["state"] == "missing"
    rows, count = gi_index.build(client, folder, lambda *_: None, cancel)
    assert count == 4 and gi_index.status(folder)["state"] == "ready"
    # Only character data stays: every Avatar, the character bundle's mesh, its renderer,
    # the family controller and the clip it points to.
    assert sorted((row["type"], row["name"]) for row in rows) == [
        ("AnimationClip", "Ani_SkillObj_Name01_Chair01_Idle01"), ("AnimationClip", "Clip01"), ("AnimationClip", "Clip02"),
        ("AnimationClip", "Eff_Ani_Avatar_Type01_Name01_Idle_00"), ("AnimationClip", "Eff_Ani_Name01_Show01"),
        ("AnimationClip", "Eff_Ani_Name01_Show02"), ("AnimationClip", "Eff_Ani_Name01_Show_Cap"),
        ("AnimationClip", "Eff_Ani_SkillObj_Shared01_Idle"),
        ("AnimatorController", "Ani_SkillObj_Name01_Chair01_Show01"), ("AnimatorController", "Avatar_Type01_Name01"),
        ("AnimatorController", "Eff_Ani_Name01_Show_Cap"),
        ("Avatar", "Avatar_Type01_Name01_ModelAvatar"), ("Avatar", "Monster01_ModelAvatar"),
        ("Avatar", "SkillObj_Name01_Chair01_ModelAvatar"), ("Avatar", "SkillObj_Other01_Cup01_ModelAvatar"),
        ("Avatar", "SkillObj_Shared01_ModelAvatar"),
        ("Follow", "Eff_Avatar_Name01_Show_Cap"), ("Follow", "Eff_Avatar_Type01_Name01_Show01"),
        ("Follow", "Eff_Avatar_Type01_Name01_Show02"), ("Follow", "Eff_Chair01"),
        ("Follow", "Eff_Chair01_Generic"), ("Mesh", "Chair01_Model"), ("Mesh", "Mesh01"), ("Mesh", "Shared01_Model"),
        ("Mesh", "Show01_Mesh"), ("SkinnedMeshRenderer", "")]
    (renderer,) = [row for row in rows if row["type"] == "SkinnedMeshRenderer"]
    assert "materials" not in renderer
    assert renderer["renderer"] == dict(path="Part01", mesh=dict(cab="cab-01", path_id=13),
                                        avatar=dict(cab="cab-01", path_id=14), blend_shape_count=2)
    # The renderer's material file and that file's texture files; unreadable materials add nothing.
    assert {cab: [copy[1:] for copy in copies] for cab, copies in rows.files.items()} == {
        "cab-05": [(40, 0, "CAB-05")], "cab-06": [(48, 0, "CAB-06")]}
    assert gi_index.read(folder)[1].files == rows.files
    with patch.object(client, "scan_many", side_effect=AssertionError("A ready index must be reused.")):
        assert gi_index.ensure(client, folder, lambda *_: None, cancel) == rows
    # A schema upgrade needs one completed rebuild; the replacement client reuses that result.
    file = gi_index.index_path(folder)
    previous = json.loads(file.read_bytes())
    previous["format"] = 0
    file.write_text(json.dumps(previous))
    assert gi_index.status(folder)["state"] == "stale"
    assert gi_index.ensure(client, folder, lambda *_: None, cancel) == rows
    replacement = Client(folder)
    with patch.object(replacement, "scan_many", side_effect=AssertionError("The rebuilt index must be reused.")):
        assert gi_index.ensure(replacement, folder, lambda *_: None, cancel) == rows
    # Failed builds must leave the previously published cache untouched.
    before = file.read_bytes()
    with pytest.raises(ValueError, match="incomplete"):
        gi_index.build(Client(folder, lambda row: {**row, "offset": -1} if row["type"] == "Avatar" else row), folder, lambda *_: None, cancel)
    assert file.read_bytes() == before
    with pytest.raises(ValueError, match="incomplete or ambiguous"):
        gi_index.build(Client(folder, lambda row: {**row, "type": "Light"} if row["type"] == "Mesh" else row), folder, lambda *_: None, cancel)
    assert file.read_bytes() == before
    # A kept effect prefab must carry a bounded, finite placement.
    with pytest.raises(ValueError, match="incomplete or ambiguous"):
        gi_index.build(Client(folder, lambda row: {**row, "animators": [dict(row["animators"][0], chain=[dict(
            translation=[float("nan"), 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1])])]} if row["type"] == "Follow" else row),
            folder, lambda *_: None, cancel)
    assert file.read_bytes() == before
    # Changing a block, then adding a Persistent override of it, each makes the cache stale.
    block.write_bytes(b"updated block")
    assert gi_index.status(folder)["state"] == "stale"
    assert gi_index.ensure(client, folder, lambda *_: None, cancel) == rows
    assert gi_index.status(folder)["state"] == "ready"
    write_block(folder, gi_runtime.BLOCK_DIRS[1] + "/00/1.blk", b"override")
    assert gi_index.status(folder)["state"] == "stale"
    gi_index.remove(folder)
    assert gi_index.status(folder)["state"] == "missing"


def test_gi_pointer_resolution_is_case_insensitive_and_rejects_ambiguous_cabs():
    def row(block, cab, kind, path_id):
        return dict(name="", type=kind, block=block, cab=cab, offset=0, file_ordinal=0, path_id=path_id)
    rows = [row("x/1.blk", "CAB-AA", "AnimationClip", 5), row("x/1.blk", "CAB-AA", "AnimatorController", 6),
            row("x/1.blk", "CAB-BB", "AnimationClip", 7), row("x/2.blk", "CAB-BB", "AnimationClip", 7)]
    index = gi_index.by_cab(rows)
    assert gi_index.resolve_pointer(index, "cab-aa", 5) is rows[0]
    assert gi_index.resolve_pointer(index, "cab-aa", 6) is None
    assert gi_index.resolve_pointer(index, "cab-aa", 6, "AnimatorController") is rows[1]
    assert gi_index.resolve_pointer(index, "cab-cc", 5) is None
    assert gi_index.resolve_pointer(index, "cab-bb", 7) is None


def test_gi_client_command_and_folder_validation(tmp_path):
    folder = tmp_path / "game"
    write_block(folder, gi_runtime.BLOCK_DIRS[0] + "/00/1.blk")
    client = gi_runtime.Client("helper.exe", folder, tmp_path / "work", threading.Event())
    assert client.command()[1] == "--gi"
    assert client.command()[2] == str(folder.resolve())
    with pytest.raises(ValueError):
        gi_runtime.Client("helper.exe", tmp_path / "missing", tmp_path / "work", threading.Event())


GI_BLOCK = "GenshinImpact_Data/StreamingAssets/AssetBundles/blocks/00/1.blk"
GI_OTHER_BLOCK = "GenshinImpact_Data/StreamingAssets/AssetBundles/blocks/00/2.blk"


def gi_row(name, kind, path_id, block=GI_BLOCK, offset=0, shape=None):
    row = dict(name=name, type=kind, block=block, cab="CAB-01", offset=offset, file_ordinal=0, path_id=path_id)
    if shape is not None:
        row["shape"] = shape
    return row


def gimi_fixture(tmp_path):
    root = tmp_path / "assets"
    asset = root / "Character01"
    asset.mkdir(parents=True)
    vertices = [[.2, .3, .4], [1.2, .4, .8], [.4, 1.2, .7]]
    uv = [[.1, .2], [.3, .4], [.5, .6]]
    vb = asset / "mesh-vb0=11111111.txt"
    # Real GIMI dumps declare signed integer BLENDINDICES; the parser reads them as plain values.
    lines = ["stride: 52", "vertex count: 3",
             "element[0]: POSITION0, format: R32G32B32_FLOAT",
             "element[1]: TEXCOORD0, format: R32G32_FLOAT",
             "element[2]: BLENDWEIGHTS0, format: R32G32B32A32_FLOAT",
             "element[3]: BLENDINDICES0, format: R32G32B32A32_SINT"]
    for number, (position, texcoord) in enumerate(zip(vertices, uv)):
        for name, values in (("POSITION", position), ("TEXCOORD", texcoord),
                             ("BLENDWEIGHTS", [.75, .25, 0, 0]), ("BLENDINDICES", [8, 12, 0, 0])):
            lines.append(f"vb0[{number}]+000 {name}: " + ", ".join(map(str, values)))
    vb.write_text("\n".join(lines) + "\n")
    ib = asset / "mesh-ib=22222222.txt"
    ib.write_text("first index: 0\nindex count: 3\ntopology: trianglelist\n0 1 2\n")
    (asset / "hash.json").write_text(json.dumps([dict(component_name="Body", position_vb="11111111",
        ib="22222222", object_indexes=[0], object_indexes_count=[3], object_classifications=["A"],
        vb_file=vb.name, ib_files=[ib.name])]))
    record = index.build_index("GIMI", str(root))["assets"][0]
    avatar = dict(name="Avatar_Type01_Name01_ModelAvatar", human=dict(synthetic=True), bones=[
        dict(path="", hash=0, parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1]),
        dict(path="Root/Joint01", hash=100, parent=0, translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 2, 1])])
    mesh = dict(name="Body", vertices=np.array(vertices).ravel().tolist(),
        uv=np.array(uv).ravel().tolist(), indices=[0, 1, 2], weights=[[.75, .25, 0, 0]] * 3,
        bone_indices=[[0, 1, 0, 0]] * 3, bone_hashes=[0, 100],
        bind_poses=[matrix.ravel(order="C").tolist() for matrix in (np.eye(4), np.diag([1, .5, 1, 1]))],
        sections=[dict(first=0, count=3, vertex_first=0, vertex_count=3)])
    shape = [[3, 3]]
    rows = [gi_row(avatar["name"], "Avatar", 1),
            gi_row("Body", "Mesh", 2, shape=shape),
            # Same name and shape in another bundle must never be read for this Avatar.
            gi_row("Body", "Mesh", 3, offset=64, shape=shape),
            gi_row("Body_LOD1", "Mesh", 4, shape=shape)]
    documents = {1: avatar, 2: mesh, 3: deepcopy(mesh), 4: deepcopy(mesh)}

    class Client:
        def __init__(self):
            self.documents, self.reads = documents, Counter()
        def read(self, row):
            self.reads[(row["type"], row["path_id"])] += 1
            return deepcopy(self.documents[row["path_id"]])
    return str(root), asset, record, rows, Client()


def test_gi_rig_proof_uses_colocated_meshes_and_skips_other_bundles(tmp_path):
    root, asset, record, rows, client = gimi_fixture(tmp_path)
    chosen, rig, previous, captured, _fingerprints = gi_pipeline.prove_rig(
        client, root, record, None, lambda *_: None, threading.Event(), rows)
    assert client.reads == Counter({("Avatar", 1): 1, ("Mesh", 2): 1})
    assert chosen["source"] == unity_index.identity(rows[0])
    assert chosen["meshes"] == [unity_index.identity(rows[1])]
    assert list(chosen["matched"]) == [0]
    assert len(captured[0]["blends"]) == 3
    assert previous is None
    assert rig["bones"][0]["name"] == "mesh-space"
    assert len(rig["bones"]) == len(client.documents[1]["bones"]) + 1
    assert rig["skin_bindings"][0]["encoding"] == "gimi_f32_u32_4"


def test_gi_rig_proof_rejects_wrong_weights_and_reports_label(tmp_path):
    root, asset, record, rows, client = gimi_fixture(tmp_path)
    client.documents[2]["weights"] = [[.5, .5, 0, 0]] * 3
    with pytest.raises(ValueError, match="No Genshin Impact mesh could be verified"):
        gi_pipeline.prove_rig(client, root, record, None, lambda *_: None, threading.Event(), rows)


def test_gi_equivalent_avatar_copies_ignore_humanoid_data(tmp_path):
    root, asset, record, rows, client = gimi_fixture(tmp_path)
    copy = gi_row("Avatar_Type01_Name01_ModelAvatar", "Avatar", 5, block=GI_OTHER_BLOCK)
    copy_mesh = gi_row("Body", "Mesh", 6, block=GI_OTHER_BLOCK, shape=[[3, 3]])
    rows += [copy, copy_mesh]
    # Only the Humanoid payload differs; skeleton and palette identity are equal.
    client.documents[5] = {**deepcopy(client.documents[1]), "human": {"synthetic": False}}
    client.documents[6] = deepcopy(client.documents[2])
    chosen, *_ = gi_pipeline.prove_rig(client, root, record, None, lambda *_: None, threading.Event(), rows)
    assert chosen["avatar_sources"] == {unity_index.identity(rows[0]), unity_index.identity(copy)}
    # Equivalent copies are proven once; the other copy's native mesh is not read.
    assert client.reads[("Mesh", 2)] + client.reads[("Mesh", 6)] == 1


def test_gi_placement_tolerates_bind_noise_that_zzz_rejects(tmp_path):
    root, asset, record, rows, client = gimi_fixture(tmp_path)
    noisy = np.asarray(client.documents[2]["bind_poses"][1]).reshape(4, 4)
    noisy[0, 3] += 5e-4  # Sub-millimetre inverse-bind noise on one joint.
    client.documents[2]["bind_poses"][1] = noisy.ravel().tolist()
    avatar = client.documents[1]
    assert unity_native.mesh_placement(client.documents[2], avatar) is None
    assert unity_native.mesh_placement(client.documents[2], avatar, gi_pipeline.PLACEMENT_TOLERANCE) is not None
    chosen, *_ = gi_pipeline.prove_rig(client, root, record, None, lambda *_: None, threading.Event(), rows)
    assert list(chosen["matched"]) == [0]
    noisy[0, 3] += 5e-3  # A real placement disagreement still fails closed.
    client.documents[2]["bind_poses"][1] = noisy.ravel().tolist()
    with pytest.raises(ValueError, match="No Genshin Impact mesh could be verified"):
        gi_pipeline.prove_rig(client, root, record, None, lambda *_: None, threading.Event(), rows)


def test_gi_unproven_name_match_falls_back_to_geometry_but_not_on_cancel(tmp_path):
    from app.assets.game_extract.runtime import ExtractionCancelled

    root, asset, record, rows, client = gimi_fixture(tmp_path)
    # A different character whose name contains the query, with its own unrelated mesh.
    rows += [gi_row("Avatar_Type01_Name01Shadow_ModelAvatar", "Avatar", 7, block=GI_OTHER_BLOCK),
             gi_row("Body", "Mesh", 8, block=GI_OTHER_BLOCK, shape=[[3, 3]])]
    client.documents[7] = deepcopy(client.documents[1])
    client.documents[8] = {**deepcopy(client.documents[2]), "weights": [[.5, .5, 0, 0]] * 3}
    chosen, *_ = gi_pipeline.prove_rig(client, root, record, "Shadow", lambda *_: None, threading.Event(), rows)
    assert chosen["source"] == unity_index.identity(rows[0])
    assert client.reads[("Avatar", 7)] >= 1  # The name attempt read the wrong character first.
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ExtractionCancelled):
        gi_pipeline.prove_rig(client, root, record, "Shadow", lambda *_: None, cancel, rows)


def test_gi_shape_prefilter_compares_index_counts_of_overlapping_sections(tmp_path):

    root, asset, record, rows, client = gimi_fixture(tmp_path)
    # Overlapping submesh vertex ranges report more vertices than the component references.
    for row in rows:
        if row["type"] == "Mesh":
            row["shape"] = [[9, 3]]
    chosen, *_ = gi_pipeline.prove_rig(client, root, record, None, lambda *_: None, threading.Event(), rows)
    assert list(chosen["matched"]) == [0]
    captured, _files = unity_native.capture(root, record, extraction="gi")
    with pytest.raises(ValueError, match="Enter the character's game name"):
        unity_rig.verify_candidates(client, captured, rows, None, threading.Event(),
                                       label="Genshin Impact", mesh_hint=gi_pipeline.colocated,
                                       shape_key=unity_rig.exact_shape)


SHAPE_HASH = 7


def add_attachment_component(root, asset, rows, client, offset=(0, 0, 0)):
    """A weightless capture of one of a native two-bone mesh's triangles, shown with a blend shape at full weight.

    ``offset`` moves the whole capture, as baked face placement noise does.
    """
    vertices = np.array([[2.1, .3, .5], [2.6, .4, .9], [2.3, 1.1, .6], [2.8, 1.3, .2]])
    shape = {1: [0, .01, 0], 3: [0, .02, .01]}
    captured = vertices + offset
    for index_, delta in shape.items():
        captured[index_] += delta
    uv = [[.6, .1], [.7, .2], [.8, .3], [.9, .4]]
    vb = asset / "part-vb0=33333333.txt"
    lines = ["stride: 20", "vertex count: 4",
             "element[0]: POSITION0, format: R32G32B32_FLOAT",
             "element[1]: TEXCOORD0, format: R32G32_FLOAT"]
    for number, (position, texcoord) in enumerate(zip(captured.tolist(), uv)):
        for name, values in (("POSITION", position), ("TEXCOORD", texcoord)):
            lines.append(f"vb0[{number}]+000 {name}: " + ", ".join(map(str, values)))
    vb.write_text("\n".join(lines) + "\n")
    ib = asset / "part-ib=44444444.txt"
    ib.write_text("first index: 0\nindex count: 3\ntopology: trianglelist\n1 3 2\n")
    entries = json.loads((asset / "hash.json").read_text())
    entries.append(dict(component_name="Part02", position_vb="33333333", ib="44444444", object_indexes=[0],
                        object_indexes_count=[3], object_classifications=["A"], vb_file=vb.name, ib_files=[ib.name]))
    (asset / "hash.json").write_text(json.dumps(entries))
    shapes = dict(channels=[dict(name="Shape01", hash=SHAPE_HASH, first=0, count=1)], weights=[100.0],
                  frames=[dict(first=0, count=2, normals=False)],
                  vertices=[dict(index=index_, position=delta, normal=[0, 0, 0]) for index_, delta in shape.items()])
    mesh = dict(name="Part02", vertices=vertices.ravel().tolist(), uv=np.array(uv).ravel().tolist(),
                indices=[0, 1, 2, 1, 2, 3], weights=[[.75, .25, 0, 0]] * 4, bone_indices=[[1, 0, 0, 0]] * 4,
                bone_hashes=[0, 100], bind_poses=deepcopy(client.documents[2]["bind_poses"]), blend_shapes=shapes,
                sections=[dict(first=0, count=6, vertex_first=0, vertex_count=4)])
    rows.append(gi_row("Part02", "Mesh", 9, shape=[[4, 6]]))
    client.documents[9] = mesh
    return index.build_index("GIMI", str(root))["assets"][0]


@pytest.mark.parametrize("offset", [(0, 0, 0), (2e-6, 3e-4, -5e-6)])
def test_gi_weightless_part_adopts_native_weights_and_its_captured_expression(tmp_path, offset):
    root, asset, record, rows, client = gimi_fixture(tmp_path)
    record = add_attachment_component(root, asset, rows, client, offset)
    chosen, rig, _previous, captured, _fingerprints = gi_pipeline.prove_rig(
        client, root, record, None, lambda *_: None, threading.Event(), rows)
    assert [part.get("weightless", False) for part in captured] == [False, True]
    assert sorted(chosen["matched"]) == [0, 1]
    attached = next(component for component in rig["components"] if "attachment" in component)
    assert attached["geometry_hash"] == "44444444"
    # Native slots map to the root and Joint01 after the mesh-space root.
    assert attached["bone_map"] == {"0": 1, "1": 2}
    attachment = attached["attachment"]
    assert attachment["weights"] == pytest.approx([.75, .25, 0, 0] * 3)
    assert attachment["slots"] == [1, 0, 0, 0] * 3
    # The capture shows the native shape at full weight; a placement offset is not an expression.
    assert attachment["expression"] == {str(SHAPE_HASH): pytest.approx(1, abs=1e-4)}
    # Only the skinned part's captured Blend stream is reusable by mods.
    assert len(rig["skin_bindings"]) == 1
    # Without GI's placement allowance (ZZZ) an offset capture stays unproven.
    assert bool(unity_native.match_attachment_candidates(captured[1], client.documents[9])) == (offset == (0, 0, 0))


def test_gi_attachment_joins_asset_weights_only_with_its_proven_rig(tmp_path, monkeypatch):
    from app.assets.game_extract.pipeline import write_document
    from app.bridge.asset_preview import AssetPreview

    root, asset, record, rows, client = gimi_fixture(tmp_path)
    record = add_attachment_component(root, asset, rows, client)
    _chosen, rig, *_ = gi_pipeline.prove_rig(client, root, record, None, lambda *_: None, threading.Event(), rows)
    preview = AssetPreview(object())
    monkeypatch.setattr(preview, "_asset_selection", lambda _: (str(asset), dict(type="GIMI", path=root), {}, record))

    def weights():
        payload = preview.load_asset(str(asset))
        flags = {mesh["component"]: (mesh["skinning_available"], mesh["rig_attachment_available"])
                 for mesh in payload["meshes"].values()}
        assert flags == {"Body": (True, False), "Part02": (False, True)}
        result = preview.get_skinning_preview(payload["metadata"]["asset"]["rig_session"])
        assert result["status"] == "ok"
        return {payload["meshes"][key]["component"]: entry for key, entry in result["meshes"].items()}, result

    try:
        # Without a proven rig the weightless part publishes no weights.
        unproven, _result = weights()
        assert set(unproven) == {"Body"}
        write_document(asset / "Rig.json", {key: value for key, value in rig.items() if key != "id"}, 2 * 1024 * 1024)
        proven, result = weights()
        assert set(proven) == {"Body", "Part02"}
        part = proven["Part02"]
        assert part["encoding"] == "gimi_f32_u32_4" and part["bone_ids"] == [0, 1] and part["vertex_count"] == 3
        assert part["game_bone_map"] == {"0": 1, "1": 2}
        assert part["game_morph_binding"]["vertices"] == [1, 3, 2]
        assert part["game_rig_id"] == proven["Body"]["game_rig_id"] in result["game_rigs"]
    finally:
        preview.clear_preview()


@pytest.mark.parametrize("change", ["unexplained", "excess_expression", "partial_weight", "foreign_triangle", "far_offset"])
def test_gi_attachment_proof_fails_closed(tmp_path, change):
    root, asset, record, rows, client = gimi_fixture(tmp_path)
    # Beyond the placement tolerance a shared offset is not placement noise.
    offset = (0, gi_pipeline.PLACEMENT_TOLERANCE * 1.5, 0) if change == "far_offset" else (0, 0, 0)
    record = add_attachment_component(root, asset, rows, client, offset)
    mesh = client.documents[9]
    if change == "unexplained":
        mesh["vertices"][7] += .01  # Vertex 2 moves in no native shape.
    elif change == "excess_expression":
        for row in mesh["blend_shapes"]["vertices"]:
            row["position"] = [value * .4 for value in row["position"]]  # Would need weight 2.5.
    elif change == "partial_weight":
        mesh["weights"] = [[.6, .3, 0, 0]] * 4
    elif change == "foreign_triangle":
        mesh["indices"] = [0, 1, 2, 0, 2, 3]
    chosen, rig, *_ = gi_pipeline.prove_rig(client, root, record, None, lambda *_: None, threading.Event(), rows)
    assert list(chosen["matched"]) == [0]
    assert not any("attachment" in component for component in rig["components"])


FAMILY = "Avatar_Type01_Name01"
HAIR, ACCESSORY = 100, 101


def clip(name, start, stop, bindings, values):
    """Helper-shaped clip metadata; ``values`` are ACL frames in binding order."""
    rows = [dict(path=path, attribute=attribute, type=kind, custom=custom, pointer=0) for kind, custom, path, attribute in bindings]
    return dict(name=name, start=start, stop=stop, times=[start, stop], acl_count=len(values[0]), streamed_count=0, streamed=[],
                dense=dict(count=0), constant=[], mirror=False, bindings=rows, values=values)


def animated_fixture(tmp_path):
    from tests.support.humanoid_data import humanoid

    root, asset, record, rows, client = gimi_fixture(tmp_path)
    human = humanoid()
    count = len(human["pose"])
    human["skeleton_index"] = list(range(count))
    bones = [dict(path="" if node == 0 else f"Root/Node{node:02d}", hash=0 if node == 0 else 1000 + node, parent=parent,
                  translation=pose["translation"], rotation=pose["rotation"], scale=[1, 1, 1])
             for node, (parent, pose) in enumerate(zip(human["skeleton"]["parent"], human["pose"]))]
    # The mesh's second palette joint, animated only by the streamer layer.
    bones.append(dict(path="Root/Joint01", hash=HAIR, parent=0, translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 2, 1]))
    bones.append(dict(path="Root/Joint02", hash=ACCESSORY, parent=0, translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1]))
    client.documents[1] = dict(name=FAMILY + "_ModelAvatar", human=human, bones=bones)
    hips = 1000 + human["bone_index"][0]
    root_curves = [("Animator", 8, 0, attribute) for attribute in range(14)]
    identity_root = [0, 0, 0, 0, 0, 0, 1, 0, .9, 0, 0, 0, 0, 1]
    body_bindings = root_curves + [("Transform", 0, hips, 2), ("Transform", 0, 999, 1), ("Animator", 8, 0, 150), ("Animator", 5, 0, 0)]
    body_frame = identity_root + [0, 0, 0, 1, 0, 0, 0, 0, 0]
    client.documents[20] = clip("Body01", 0.0, 1.0, body_bindings, [body_frame, body_frame])
    # The same body with a hand IK goal ten metres away cannot be a correct Humanoid conversion.
    goal_bindings = body_bindings + [("Animator", 8, 0, 28 + axis) for axis in range(3)]
    client.documents[23] = clip("Body02", 0.0, 1.0, goal_bindings, [body_frame + [10, 0, 0], body_frame + [10, 0, 0]])
    client.documents[24] = clip("Empty01", 0.0, 1.0, [], [[], []])
    streamer_bindings = [("Transform", 0, HAIR, 1), ("Transform", 0, hips, 1), ("Transform", 0, ACCESSORY, 1), ("Animator", 8, 0, 0)]
    client.documents[21] = clip("Layer01", 0.0, 2.0, streamer_bindings,
                                [[0, 0, 0, 0, 0, 0, 0, 0, 0, 0], [2, 0, 0, 5, 5, 5, 3, 3, 3, 0]])

    def leaf(path_id, cab="CAB-02"):
        return dict(cab=cab.lower(), path_id=path_id, node_index=0, threshold=None)

    def motion(*leaves):
        return dict(blend_type=0, leaves=list(leaves))

    def state(name, motions, mirror=False):
        return dict(name=name, speed=1.0, mirror=mirror, mirror_param=0, ik_on_feet=False, motions=motions)

    client.documents[30] = dict(name=FAMILY, layers=[
        dict(name="Base Layer", state_machine=0, motion_set=0, blend_mode=0, weight=0.0, synced_affects_timing=False, skeleton_mask=[]),
        dict(name="StreamerSyncLayer", state_machine=0, motion_set=1, blend_mode=0, weight=1.0, synced_affects_timing=False,
             skeleton_mask=[dict(path_hash=HAIR, weight=1.0), dict(path_hash=hips, weight=1.0)])],
        states=[state("Tree", [motion(leaf(20), leaf(23)), motion(leaf(21), leaf(21))]),
                state("Idle", [motion(leaf(20)), motion(leaf(21))]),
                state("Mirrored", [motion(leaf(20)), motion(leaf(21))], mirror=True),
                state("Uneven", [motion(leaf(20), leaf(23)), motion(leaf(21))]),
                state("Missing", [motion(leaf(20, "CAB-99")), motion(leaf(21))]),
                state("Empty", [None, motion(leaf(21))]),
                state("Silent", [motion(leaf(24)), motion(leaf(21))])])
    rows += [gi_row(FAMILY, "AnimatorController", 30),
             *({**gi_row(name, "AnimationClip", path_id), "cab": "CAB-02"}
               for name, path_id in (("Body01", 20), ("Layer01", 21), ("Body02", 23), ("Empty01", 24)))]
    client.work = tmp_path / "work"
    client.work.mkdir()
    read = client.read

    def read_with_samples(row):
        document = read(row)
        if row["type"] == "AnimationClip" and "values" in document:
            values = np.asarray(document.pop("values"), dtype="<f4")
            document["file"] = "samples-%d.bin" % row["path_id"]
            (client.work / document["file"]).write_bytes(values.tobytes())
        return document
    client.read = read_with_samples
    return root, asset, record, rows, client


def validate_rig_document(file):
    from app.assets.rig import validate_rig

    return validate_rig(json.loads(file.read_text()))


def test_gi_build_layers_controller_states_and_keeps_clip_identity(tmp_path):
    from app.assets.animations import read_clip

    root, asset, record, rows, client = animated_fixture(tmp_path)
    # A body-only state chained with Idle by authored exit-time edges, entered from Any State.
    controller = client.documents[30]
    controller["states"].append(dict(controller["states"][1], name="Combo", motions=[controller["states"][1]["motions"][0]]))
    controller["states"][1]["transitions"] = [sequence_edge(7, exit_time=0.5, has_exit=True, fade=0.1)]
    controller["states"][7]["transitions"] = [sequence_edge(1, exit_time=1.0, has_exit=True, fade=0.1)]
    controller.update(any_state=[sequence_edge(1, ("Input01", 1, 0))], selectors=[])
    output = tmp_path / "output"
    report, _ = gi_pipeline.build(client, root, record, output, None, lambda *_: None, threading.Event(), rows)
    assert report["game"] == "gi" and report["imported"] == 2 and report["sequences"] == 1
    # A plain state's name wins over a blend-tree leaf that shares the same clips.
    assert [item["state"] for item in report["animations"]] == ["Idle", "Combo"]
    reasons = {item["state"]: item["reason"] for item in report["skipped_details"]}
    assert set(reasons) == {"Tree 2", "Mirrored", "Uneven", "Missing", "Empty", "Silent"}
    assert "no animation curves" in reasons["Silent"]
    assert "IK goals" in reasons["Tree 2"] and "mirrored" in reasons["Mirrored"]
    assert "differ" in reasons["Uneven"] and "pointer" in reasons["Missing"] and "no body motion" in reasons["Empty"]
    rig = validate_rig_document(output / "Rig.json")
    manifest = json.loads((output / "Animation/manifest.json").read_text())
    entry = manifest["clips"][0]
    idle, combo = (item["id"] for item in report["animations"])
    [sequence] = manifest["sequences"]
    assert (sequence["cyclic"], sequence["restart"]) == (True, 0.0)
    assert [(step["clip"], step["start"], step["leave"], step["fade"]) for step in sequence["steps"]] == [
        (idle, 0.0, 0.5, 0.1), (combo, 0.0, 1.0, 0.0)]
    metadata, data = read_clip(str(output / "Animation"), entry, rig)
    layers = metadata["layers"]
    assert layers["omitted"] == dict(non_transform=1, translation_dof=1, humanoid_owned=2, unbound=1, masked=1)
    assert layers["body_duration"] == 1.0 and layers["streamer_duration"] == 2.0
    frames = np.frombuffer(data, dtype="<f4").reshape(metadata["frame_count"], len(rig["bones"]), 10)
    names = [bone["name"] for bone in rig["bones"]]
    hair, accessory = names.index("Root/Joint01"), names.index("Root/Joint02")
    assert isinstance(metadata["keyed_bones"], list) and hair in metadata["keyed_bones"]
    assert isinstance(manifest["runtime_bones"], list)
    # The 2 s streamer follows the 1 s body's normalized time.
    middle = metadata["frame_count"] // 2
    assert np.allclose(frames[[0, middle, -1], hair, 0], [0, 1, 2], atol=1e-5)
    assert np.allclose(frames[:, accessory, :3], 0)
    # The Humanoid owns the hips: neither layer's Transform curve reaches them.
    hips = names.index("Root/Node01")
    assert not np.allclose(frames[-1, hips, :3], 5)
    assert np.allclose(np.linalg.norm(frames[:, hips, 3:7], axis=1), 1, atol=1e-5)
    # Reimporting over the installed library keeps the same clip identity.
    shutil.copytree(output, asset, dirs_exist_ok=True)
    again, _ = gi_pipeline.build(client, root, record, tmp_path / "again", None, lambda *_: None, threading.Event(), rows)
    assert [item["id"] for item in again["animations"]] == [idle, combo] and entry["id"] == idle
    assert json.loads((tmp_path / "again/Animation/manifest.json").read_text())["sequences"] == [sequence]


def test_gi_build_links_a_costume_to_the_original_character_it_proves(tmp_path, monkeypatch):
    root, asset, record, rows, client = animated_fixture(tmp_path)
    asked = []
    link = dict(asset="Original", label="Original", partial=True)
    monkeypatch.setattr(gi_pipeline.unity_original, "find",
                        lambda *args: asked.append(args) or (link, dict(clips=[{}, {}, {}])))
    report, _ = gi_pipeline.build(client, root, record, tmp_path / "linked", None, lambda *_: None, threading.Event(), rows)
    [(folder, game, family, rig)] = asked
    assert (folder, game, family) == (root, "gi", report["family"]) and family and rig["bones"]
    assert (report["shared_from"], report["shared_clips"]) == ("Original", 3)
    assert json.loads((tmp_path / "linked/Animation/manifest.json").read_text())["original"] == link
    monkeypatch.setattr(gi_pipeline.unity_original, "find", lambda *args: None)
    report, _ = gi_pipeline.build(client, root, record, tmp_path / "alone", None, lambda *_: None, threading.Event(), rows)
    assert "shared_from" not in report and "original" not in json.loads((tmp_path / "alone/Animation/manifest.json").read_text())


def sequence_edge(dest, *conditions, exit_time=1.0, has_exit=False, fade=0.0, fixed=False, offset=0.0):
    return dict(dest=dest, duration=fade, offset=offset, exit_time=exit_time, has_exit_time=has_exit,
                fixed_duration=fixed, conditions=[dict(param=param, mode=mode, threshold=value)
                                                  for param, mode, value in conditions])


def sequence_graph(transitions, any_state=(), selectors=()):
    names = ["StateA", "StateB", "StateC", "StateD"]
    return dict(states=[dict(name=names[index], path=f"Base Layer.Root.Group01.{names[index]}", transitions=edges)
                        for index, edges in enumerate(transitions)],
                any_state=list(any_state), selectors=list(selectors))


TRIGGER = (("Input01", 1, 0), ("Choice01", 6, 1))


def window(lower):
    return ("NormalizedTime", 3, lower), ("NormalizedTime", 4, 0.9)


@pytest.mark.parametrize("controller, clips, expected", [
    # A combo repeats its entry input inside each window; other inputs and NormalizedTime
    # misuse never continue it, fades convert to seconds and the closing offset restarts it.
    (sequence_graph([
        [sequence_edge(3, ("Move01", 6, 2), *window(0.05)), sequence_edge(2, ("Input01", 1, 0), ("Choice01", 6, 6), *window(0.1)),
         sequence_edge(1, *TRIGGER, *window(0.25), fade=0.1, offset=0.1)],
        [sequence_edge(2, *TRIGGER, ("NormalizedTime", 6, 0.2)), sequence_edge(2, *TRIGGER, *window(0.5), fade=0.3, fixed=True)],
        [sequence_edge(0, *TRIGGER, *window(0.75), fade=0.1, offset=0.05)],
        []], any_state=[sequence_edge(0, *TRIGGER, ("Gate01", 1, 0))]),
     {0: ("clip-a", 2.0), 1: ("clip-b", 2.0), 2: ("clip-c", 2.0), 3: ("clip-d", 1.0)},
     [("Group01: StateA – StateC", True, 0.1, [("clip-a", 0, 0.5, 0.2), ("clip-b", 0.2, 1.0, 0.3), ("clip-c", 0, 1.5, 0.2)])]),
    # An automatic chain starts where nothing leads; its fade is clamped to the remaining clip.
    (sequence_graph([[sequence_edge(1, exit_time=0.8, has_exit=True, fade=0.25, fixed=True)], []]),
     {0: ("clip-a", 1.0), 1: ("clip-b", 2.0)},
     [("Group01: StateA – StateB", False, 0, [("clip-a", 0, 0.8, 0.2), ("clip-b", 0, 2.0, 0)])]),
    # Reaching a non-head state again stops the chain; that loop is its own cycle, and
    # runs already inside another chain are not repeated.
    (sequence_graph([[sequence_edge(1, has_exit=True)], [sequence_edge(2, has_exit=True)], [sequence_edge(1, has_exit=True)]]),
     {0: ("clip-a", 1.0), 1: ("clip-b", 1.0), 2: ("clip-c", 1.0)},
     [("Group01: StateA – StateC", False, 0, [("clip-a", 0, 1.0, 0), ("clip-b", 0, 1.0, 0), ("clip-c", 0, 1.0, 0)]),
      ("Group01: StateB – StateC", True, 0, [("clip-b", 0, 1.0, 0), ("clip-c", 0, 1.0, 0)])]),
    # An unconverted destination cuts the chain.
    (sequence_graph([[sequence_edge(1, has_exit=True)], [sequence_edge(2, has_exit=True)], []]),
     {0: ("clip-a", 1.0), 1: ("clip-b", 1.0)},
     [("Group01: StateA – StateB", False, 0, [("clip-a", 0, 1.0, 0), ("clip-b", 0, 1.0, 0)])]),
    # A window that closes before the entry offset, an unnamed input and a missing graph yield nothing.
    (sequence_graph([[sequence_edge(1, *TRIGGER, *window(0.5))], []], any_state=[sequence_edge(0, *TRIGGER, offset=0.6)]),
     {0: ("clip-a", 1.0), 1: ("clip-b", 1.0)}, []),
    (sequence_graph([[sequence_edge(1, (None, 1, 0), *window(0.5))], []], any_state=[sequence_edge(0, (None, 1, 0))]),
     {0: ("clip-a", 1.0), 1: ("clip-b", 1.0)}, []),
    ({"states": [dict(name="StateA", transitions=[sequence_edge(1, has_exit=True)]), dict(name="StateB")]},
     {0: ("clip-a", 1.0), 1: ("clip-b", 1.0)}, []),
])
def test_gi_sequences_follow_authored_continuations(controller, clips, expected):
    from app.assets.game_extract import animator_sequences

    result = animator_sequences.derive(controller, clips, animator_sequences.NORMALIZED_TIME)
    # Times are stored rounded to 1e-6, so they compare exactly.
    assert [(item["name"], item["cyclic"], item["restart"],
             [(step["clip"], step["start"], step["leave"], step["fade"]) for step in item["steps"]])
            for item in result] == expected
    assert all(item["id"].startswith("seq-") for item in result) and len({item["id"] for item in result}) == len(result)


def add_facial_renderer(rows, client):
    """Route the attachment's native mesh through a renderer; returns the shape's path hash."""
    import zlib

    path = zlib.crc32(b"Part02")
    client.documents[1]["bones"].append(dict(path="Part02", hash=path, parent=0, translation=[0, 0, 0],
                                             rotation=[0, 0, 0, 1], scale=[1, 1, 1]))
    # External pointers may spell the CAB in lower case.
    rows.append({**gi_row("", "SkinnedMeshRenderer", 40, block=GI_OTHER_BLOCK), "renderer": dict(
        path="Part02", mesh=dict(cab="cab-01", path_id=9), avatar=dict(cab="cab-01", path_id=1), blend_shape_count=1)})
    return path


def add_facial_route(rows, client, values, clamp=True):
    """Route the attachment's native mesh through a renderer and key its shape in the body clip."""
    path = add_facial_renderer(rows, client)
    body = client.documents[20]
    body["bindings"].append(dict(path=path, attribute=SHAPE_HASH, type="SkinnedMeshRenderer", custom=20, pointer=0))
    body["values"] = [frame + [value] for frame, value in zip(body["values"], values)]
    body["acl_count"] += 1
    body["blend_shape_clamp"] = clamp
    return f"{path:08x}:{SHAPE_HASH:08x}:Shape01"


def test_gi_facial_curves_play_relative_to_the_captured_expression(tmp_path):
    from app.assets.animations import read_clip

    root, asset, record, rows, client = animated_fixture(tmp_path)
    record = add_attachment_component(root, asset, rows, client)
    name = add_facial_route(rows, client, [150, 50])
    output = tmp_path / "output"
    report, _ = gi_pipeline.build(client, root, record, output, None, lambda *_: None, threading.Event(), rows)
    assert report["attachments"] == 1 and report["facial_targets"] == 1 and report["facial_error"] is None
    rig = validate_rig_document(output / "Rig.json")
    entry = json.loads((output / "Animation/manifest.json").read_text())["clips"][0]
    metadata, data = read_clip(str(output / "Animation"), entry, rig)
    assert metadata["morphs"]["names"] == [name] and metadata["blend_shape_clamp"] is True
    # The captured weight is recorded for the procedural blink's crossfade.
    assert metadata["morphs"]["rest_weights"] == {name: pytest.approx(1, abs=1e-4)}
    assert metadata["layers"]["facial_targets"] == 1
    # The routed curve is not an omitted channel.
    assert metadata["layers"]["omitted"]["non_transform"] == 1
    frames = metadata["frame_count"]
    weights = np.frombuffer(data, dtype="<f4")[frames * len(rig["bones"]) * 10:]
    # 150% clamps to full weight; the capture already shows full weight, so the clip
    # moves from no change to half of the shape removed.
    assert weights[[0, -1]] == pytest.approx([0, -.5], abs=1e-3)
    (component,) = metadata["morphs"]["components"]
    assert (output / "Animation" / metadata["morphs"]["file"]).is_file()
    assert component["vertex_sha256"] == next(c for c in rig["components"] if "attachment" in c)["vertex_sha256"]


def name_closing_pair(client):
    """Rename the attachment mesh's captured shape to the game's eye-closing pair, adding the unshown right eye."""
    shapes = client.documents[9]["blend_shapes"]
    shapes["channels"] = [dict(name="Eye_WinkB_L", hash=SHAPE_HASH, first=0, count=1),
                          dict(name="Eye_WinkB_R", hash=SHAPE_HASH + 1, first=1, count=1)]
    shapes["weights"] = [100.0, 100.0]
    shapes["frames"].append(dict(first=2, count=2, normals=False))
    shapes["vertices"] += [dict(index=0, position=[0, 0, .03], normal=[0, 0, 0]),
                           dict(index=2, position=[0, .02, 0], normal=[0, 0, 0])]


def build_blink_library(tmp_path, *, pair, keyed):
    """Build an attachment library whose shapes are (or are not) the closing pair and whose clip is (or is not) keyed."""
    root, asset, record, rows, client = animated_fixture(tmp_path)
    record = add_attachment_component(root, asset, rows, client)
    if pair:
        name_closing_pair(client)
    if keyed:
        add_facial_route(rows, client, [150, 50])
    else:
        add_facial_renderer(rows, client)
    output = tmp_path / "output"
    report, _ = gi_pipeline.build(client, root, record, output, None, lambda *_: None, threading.Event(), rows)
    return report, output / "Animation", json.loads((output / "Animation/manifest.json").read_text())


def test_gi_library_without_facial_curves_records_one_shared_blink_face(tmp_path):
    from app.assets.animation_morphs import idle_blink, read_morphs

    report, library, manifest = build_blink_library(tmp_path, pair=True, keyed=False)
    face = manifest["idle_face"]
    assert report["idle_face"] is True and (library / face["file"]).is_file()
    # The pair closes fully; the left eye was captured shut, so its crossfade starts there.
    names, scales = idle_blink(face)
    assert [name.split(":")[-1] for name in names] == ["Eye_WinkB_L", "Eye_WinkB_R"]
    assert scales == pytest.approx([0, 1], abs=1e-3)
    assert read_morphs(str(library), face)


@pytest.mark.parametrize("pair, keyed", [(False, False), (True, True)])
def test_gi_blink_face_needs_a_unique_closing_pair_and_unkeyed_clips(tmp_path, pair, keyed):
    # Only a unique closing pair is a blink, and a library with facial curves needs no shared face.
    report, library, manifest = build_blink_library(tmp_path, pair=pair, keyed=keyed)
    assert "idle_face" not in manifest and report["idle_face"] is False
    assert len(list(library.glob("facial-*.glb"))) == (1 if keyed else 0)


@pytest.mark.parametrize("policies, expected", [
    ([True], [1, 0]), ([False], [2, 0]), ([None], None), ([True, False], None)])
def test_gi_facial_weights_follow_one_known_game_policy(policies, expected):
    from app.assets.game_extract import gi_animation

    facial = dict(offsets={"target": .5})
    if expected is None:
        with pytest.raises(ValueError, match="weight policy"):
            gi_animation._morphs({"target": np.array([2.0, 0.0])}, set(policies), facial)
        return
    morph = gi_animation._morphs({"target": np.array([2.0, 0.0])}, set(policies), facial)
    # Clamping (or not) precedes removing the captured expression.
    assert morph["weights"][:, 0] == pytest.approx(np.array(expected) - .5)
    assert morph["clamp"] is policies[0]


def _remove_controller(rows, client):
    rows[:] = [row for row in rows if row["type"] != "AnimatorController"]


def _duplicate_controller(rows, client):
    controller = next(row for row in rows if row["type"] == "AnimatorController")
    rows.append({**controller, "block": GI_OTHER_BLOCK})


def _break_humanoid_map(rows, client):
    human = client.documents[1]["human"]
    human["skeleton_index"] = [0, *reversed(human["skeleton_index"][1:])]


@pytest.mark.parametrize("change, match", [
    (_remove_controller, "controller is missing or ambiguous"),
    (_duplicate_controller, "controller is missing or ambiguous"),
    (_break_humanoid_map, "does not match the Avatar hierarchy"),
])
def test_gi_build_requires_one_controller_and_a_consistent_humanoid(tmp_path, change, match):
    root, asset, record, rows, client = animated_fixture(tmp_path)
    change(rows, client)
    with pytest.raises(ValueError, match=match):
        gi_pipeline.build(client, root, record, tmp_path / "output", None, lambda *_: None, threading.Event(), rows)


@pytest.mark.parametrize("family, names, expected", [
    ("Avatar_Type01_Name01CostumeSkin", ["Avatar_Type01_Name01"], "Avatar_Type01_Name01"),
    ("Avatar_Type01_Name01CostumeSkin", ["Avatar_Type01_Name01", "Avatar_Type01_Name01CostumeSkin"],
     "Avatar_Type01_Name01CostumeSkin"),
    ("Avatar_Type01_Name01CostumeSkin", ["Avatar_Type01_Name01", "Avatar_Type01_Name01"], None),
    ("Avatar_Type01_Name01CostumeSkin", ["Avatar_Type01_Name02"], None),
    ("Avatar_Type01_Name01", ["Avatar_Type01_Name01CostumeSkin"], None),
])
def test_gi_costume_outfit_plays_its_base_characters_controller(family, names, expected):
    from app.assets.game_extract import gi_animation
    rows = [dict(type="AnimatorController", name=name, block=f"b{number}") for number, name in enumerate(names)]
    if expected is None:
        with pytest.raises(ValueError, match="controller is missing or ambiguous"):
            gi_animation.controller_row(rows, family)
    else:
        assert gi_animation.controller_row(rows, family)["name"] == expected


def test_gi_streamer_layer_follows_its_own_motion_set_after_an_additive_layer(tmp_path):
    root, asset, record, rows, client = animated_fixture(tmp_path)
    controller = client.documents[30]
    base, streamer = controller["layers"]
    additive = dict(name="AdjustLayer", state_machine=0, motion_set=1, blend_mode=1, weight=1.0,
                    synced_affects_timing=False, skeleton_mask=[])
    controller["layers"] = [base, additive, {**streamer, "motion_set": 2}]
    for state in controller["states"]:
        # Motion set 1 now belongs to the additive layer, which is not applied.
        state["motions"] = [state["motions"][0], None, *state["motions"][1:]]
    report, _ = gi_pipeline.build(client, root, record, tmp_path / "output", None, lambda *_: None, threading.Event(), rows)
    assert report["streamer_layer"] == "StreamerSyncLayer" and report["unapplied_layers"] == ["AdjustLayer"]
    assert [item["layers"]["streamer_name"] for item in report["animations"]] == ["Layer01"]


def _drift_fixture(drift, *, outliers=0, noise=0.0, swapped=0, native_noise=None):
    """Captured Blend rows of one part and the native mesh they should prove against."""
    blends, weights, slots = [], [], []
    for number in range(60):
        if number < swapped:
            # Near-equal neighbours trade order between the two streams.
            native, bones, captured, ids = (.509, .491), (7, 6), (.505, .495), (1, 2)
        elif number % 2:
            native, bones, ids = (.6, .4), (6, 7), (1, 2)
            captured = (native[0] + drift, native[1] - drift)
        else:
            native, bones, ids = (.7, .3), (5, 6), (0, 1)
            captured = (native[0] + drift, native[1] - drift)
        if number >= 60 - outliers:
            captured = (native[0] + .3, native[1] - .3)
        blends.append([*captured, noise, 0, *ids, 3, 0])
        # ``native_noise`` names the native bone that carries the same light influence.
        weights.append([*native, noise if native_noise is not None else 0, 0])
        slots.append([*bones, native_noise or 0, 0])
    return dict(blends=blends), dict(weights=weights, bone_indices=slots), {number: number for number in range(60)}


@pytest.mark.parametrize("case, expected", [
    ("exact", {"0": 5, "1": 6, "2": 7}), ("drifting", {"0": 5, "1": 6, "2": 7}),
    ("runtime_noise", {"0": 5, "1": 6, "2": 7, "3": 8}), ("swapped_neighbours", {"0": 5, "1": 6, "2": 7}),
    # The viewer maps every weighted id, so a light id with no native counterpart rejects the palette.
    ("unpaired_noise", None), ("too_many_outliers", None), ("beyond_drift", None),
])
def test_gi_weight_drift_proves_palettes_only_by_clear_majorities(case, expected):
    options = dict(exact=dict(drift=0), drifting=dict(drift=.008),
                   runtime_noise=dict(drift=.004, noise=.001, native_noise=8), unpaired_noise=dict(drift=.004, noise=.001),
                   swapped_neighbours=dict(drift=.004, swapped=4), too_many_outliers=dict(drift=.004, outliers=6),
                   beyond_drift=dict(drift=.05))[case]
    part, mesh, mapping = _drift_fixture(**options)
    assert unity_native._drifted_weight_palette(part, mesh, mapping, gi_pipeline.WEIGHT_DRIFT) == expected
    # Exact proof stays the first choice and never accepts drifting weights on its own.
    if case in ("drifting", "runtime_noise", "unpaired_noise", "too_many_outliers", "beyond_drift"):
        assert unity_native._weight_palette(part, mesh, mapping) is None


def test_gi_build_exports_only_attached_props_every_verified_prefab_draws(tmp_path):
    import zlib

    root, asset, record, rows, client = animated_fixture(tmp_path)
    bones = client.documents[1]["bones"]
    renderer_path = "Root/Prop01"
    bones.append(dict(path=renderer_path, hash=zlib.crc32(renderer_path.encode()), parent=0,
                      translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1]))
    prop = dict(name="Prop01", vertices=[0, 0, 1, 1, 0, 1, 0, 1, 1], normals=[0, 0, 1] * 3, uv=[0, 0, 1, 0, 0, 1],
                indices=[0, 1, 2], weights=[[1, 0, 0, 0]] * 3, bone_indices=[[0, 0, 0, 0]] * 3,
                bone_hashes=[ACCESSORY], bind_poses=[np.eye(4).ravel().tolist()],
                sections=[dict(first=0, count=3, vertex_first=0, vertex_count=3)])
    # Skill objects (hidden by a prefab), unrouted and unprovable meshes are reported; a mesh
    # driven by a captured bone is not a prop, and names never decide.
    # A two-material prop (sections sharing an edge) becomes one prop per material section.
    split = {**deepcopy(prop), "name": "Prop02", "vertices": [0, 0, 2, 1, 0, 2, 0, 1, 2, 1, 1, 2], "normals": [0, 0, 1] * 4,
             "uv": [0, 0, 1, 0, 0, 1, 1, 1], "indices": [0, 1, 2, 1, 3, 2], "weights": [[1, 0, 0, 0]] * 4,
             "bone_indices": [[0, 0, 0, 0]] * 4, "sections": [dict(first=0, count=3, vertex_first=0, vertex_count=3),
                                                             dict(first=3, count=3, vertex_first=1, vertex_count=3)]}
    meshes = {50: prop, 51: {**deepcopy(prop), "name": "SkillObj01", "vertices": [0, 0, 3, 1, 0, 3, 0, 1, 3]}, 52: {**deepcopy(prop), "name": "Unrouted01"},
              53: {**deepcopy(prop), "name": "Unknown01"}, 54: {**deepcopy(prop), "name": "Driven01", "bone_hashes": [HAIR]},
              55: split}
    other_avatar = gi_row("Avatar_Other01", "Avatar", 60, block=GI_OTHER_BLOCK)
    client.documents[60] = deepcopy(client.documents[1])
    rows.append(other_avatar)
    for path_id, mesh in meshes.items():
        client.documents[path_id] = mesh
        rows.append(gi_row(mesh["name"], "Mesh", path_id, shape=[[3, 3]]))

    # The captured body diffuse (found by the GIMI component naming) is a BC1 block; the body
    # material's _MainTex holds the same bytes, which proves that slot's role, so the prop's
    # own _MainTex becomes its diffuse. _OtherTex matches nothing and stays unused.
    body_block, prop_block, other_block, second_block = bytes(range(8)), bytes(range(8, 16)), bytes(8), bytes(range(16, 24))
    metadata = json.loads((asset / "hash.json").read_text())
    metadata[0]["texture_hashes"] = [[["Diffuse", ".dds", "33333333"]]]
    (asset / "hash.json").write_text(json.dumps(metadata))
    (asset / "BodyADiffuse.dds").write_bytes(unity_prop_textures.unity_dds.encode(4, 4, 10, body_block, srgb=True))
    record = index.build_index("GIMI", root)["assets"][0]
    textures = {80: body_block, 81: prop_block, 82: other_block, 83: second_block}

    def material(texture):
        return dict(pointer=dict(cab="CAB-01", path_id=90 + texture, file_ordinal=0, offset=0), name="Material01",
                    textures=[dict(name="_MainTex", texture=dict(cab="cab-textures", path_id=texture)),
                              dict(name="_OtherTex", texture=dict(cab="cab-textures", path_id=82))])

    def renderer(path_id, mesh, visible, avatar=1, texture=(81,), path=renderer_path):
        client.documents[path_id] = dict(materials=[material(number) for number in texture], visible=visible)
        rows.append({**gi_row("", "SkinnedMeshRenderer", path_id, block=GI_OTHER_BLOCK), "renderer": dict(
            path=path, mesh=dict(cab="cab-01", path_id=mesh), avatar=dict(cab="cab-01", path_id=avatar),
            blend_shape_count=0)})

    read = client.read

    def read_texture(row):
        if row["cab"] != "CAB-Textures":
            return read(row)
        (client.work / "texture-1.bin").write_bytes(textures[row["path_id"]])
        return dict(width=4, height=4, format=10, file="texture-1.bin")
    client.read = read_texture
    # The body's own prefab renderer routes through its explicit mesh pointer.
    renderer(69, 2, True, texture=(80,), path="")
    renderer(70, 50, True)
    renderer(71, 50, True)
    # A prefab of a different Avatar does not decide this character's props.
    renderer(72, 50, False, avatar=60)
    renderer(73, 51, True)
    renderer(74, 51, False)
    renderer(75, 53, None)
    renderer(76, 54, True)
    renderer(77, 55, True, texture=(81, 83))
    output = tmp_path / "output"
    files = {"cab-textures": [(GI_OTHER_BLOCK, 4096, 0, "CAB-Textures")]}
    report, _ = gi_pipeline.build(client, root, record, output, None, lambda *_: None, threading.Event(),
                                  unity_index.IndexRows(rows, files))
    assert [(item["name"], item["textures"], item.get("texture_error")) for item in report["props"]] == [
        ("Prop01", ["diffuse"], None), ("Prop02 1", ["diffuse"], None), ("Prop02 2", ["diffuse"], None)]
    assert "prop_error" not in report
    reasons = {item["name"]: item["reason"] for item in report["skipped_props"]}
    assert set(reasons) == {"SkillObj01", "Unrouted01", "Unknown01"}
    # A prop a prefab hides is admitted and timed by the clips; none of these moves its bone.
    assert reasons["SkillObj01"] == "No clip shows the prop." and "No prefab" in reasons["Unrouted01"]
    assert "could not be proven" in reasons["Unknown01"]
    entry, first, second = json.loads((output / "Animation/manifest.json").read_text())["props"]
    assert entry["name"] == "Prop01" and "texture_error" not in entry
    # The prop's own texture, wrapped as a single-mip sRGB BC1 DDS.
    diffuse = (output / "Animation" / entry["textures"]["diffuse"]["file"]).read_bytes()
    assert set(entry["textures"]) == {"diffuse"} and diffuse[-8:] == prop_block
    records = np.frombuffer((output / "Animation" / entry["file"]).read_bytes()[:3 * 32], dtype="<f4").reshape(3, 8)
    np.testing.assert_allclose(records[:, :3], np.reshape(prop["vertices"], (3, 3)), atol=1e-6)
    assert client.reads[("SkinnedMeshRenderer", 72)] == 0
    # Each section keeps only its own vertices and its own material's texture.
    for part, block, positions, triangles in ((first, prop_block, [[0, 0, 2], [1, 0, 2], [0, 1, 2]], [0, 1, 2]),
                                              (second, second_block, [[1, 0, 2], [0, 1, 2], [1, 1, 2]], [0, 2, 1])):
        data = (output / "Animation" / part["file"]).read_bytes()
        assert (part["vertex_count"], part["index_count"], "section" in part) == (3, 3, False)
        np.testing.assert_allclose(np.frombuffer(data[:96], dtype="<f4").reshape(3, 8)[:, :3], positions, atol=1e-6)
        assert np.frombuffer(data[168:], dtype="<u4").tolist() == triangles
        assert (output / "Animation" / part["textures"]["diffuse"]["file"]).read_bytes()[-8:] == block


OPAQUE = {"_SrcBlendMode": 1.0, "_DstBlendMode": 0.0}
BLENDED = {"_SrcBlendMode": 5.0, "_DstBlendMode": 10.0, "_MainAlpha": 0.6}
SHADOW = {"_SrcBlendMode": 0.0, "_DstBlendMode": 3.0}


@pytest.mark.parametrize(("renderers", "entries", "unread"), [
    ([BLENDED], [dict(blend_mode="translucent", opacity=0.6, material="Material01")], None),
    ([BLENDED, BLENDED], [dict(blend_mode="translucent", opacity=0.6, material="Material01")], None),
    ([OPAQUE, OPAQUE], [dict(blend_mode="opaque", material="Material01")], None),
    # A blended material without a usable scalar stays fully opaque in alpha.
    ([{**BLENDED, "_MainAlpha": 3.0}], [dict(blend_mode="translucent", material="Material01")], None),
    ([OPAQUE, BLENDED], [], "disagree"),
    # Extra materials redraw the last section: a multiplying shadow pass is skipped, any other second pass is not modeled.
    ([(SHADOW, BLENDED)], [dict(blend_mode="translucent", opacity=0.6, material="Material01")], None),
    ([(BLENDED, SHADOW)], [dict(blend_mode="translucent", opacity=0.6, material="Material01")], None),
    ([(SHADOW, BLENDED), BLENDED], [dict(blend_mode="translucent", opacity=0.6, material="Material01")], None),
    ([(SHADOW, BLENDED), (SHADOW, OPAQUE)], [], "disagree"),
    ([(BLENDED, BLENDED)], [], "passes are not modeled"),
    ([(OPAQUE, BLENDED)], [], "passes are not modeled"),
    ([SHADOW], [], "passes are not modeled"),
    ([(SHADOW, {"_SrcBlendMode": 2.0, "_DstBlendMode": 3.0})], [], "not modeled"),
    ([{"_SrcBlendMode": 0.0, "_DstBlendMode": 2.0}], [], "not modeled"),
    ([{}], [], "not modeled"),
    ([None], [], "could not be read"),
])
def test_gi_component_blend_comes_from_the_materials_every_renderer_draws_it_with(tmp_path, renderers, entries, unread):
    root, asset, record, rows, client = animated_fixture(tmp_path)
    for number, floats in enumerate(renderers):
        materials = []
        for slot, item in enumerate(floats if isinstance(floats, tuple) else (floats,)):
            materials.append(dict(pointer=dict(cab="CAB-01", path_id=90 + 10 * number + slot, file_ordinal=0, offset=0),
                                  name="Material01", textures=[]))
            if item is not None:
                materials[-1]["floats"] = item
        client.documents[70 + number] = dict(materials=materials, visible=True)
        rows.append({**gi_row("", "SkinnedMeshRenderer", 70 + number, block=GI_OTHER_BLOCK), "renderer": dict(
            path="", mesh=dict(cab="cab-01", path_id=2), avatar=dict(cab="cab-01", path_id=1), blend_shape_count=0)})
    output = tmp_path / "output"
    report, _ = gi_pipeline.build(client, root, record, output, None, lambda *_: None, threading.Event(),
                                  unity_index.IndexRows(rows, {}))
    written = output / "Opacity.json"
    recorded = [{key: value for key, value in row.items() if key not in ("index_offset", "index_count")}
                for rows_ in (json.loads(written.read_text())["objects"].values() if written.exists() else [])
                for row in rows_]
    assert recorded == entries and report["opacity_components"] == len(entries) and "opacity_error" not in report
    assert [unread in item["reason"] for item in report["unread_opacity"]] == ([True] if unread else [])


def test_gi_props_a_prefab_hides_are_admitted_for_clip_windows():
    meshes = {name: gi_row(name, "Mesh", number) for number, name in enumerate(("shown", "hidden", "unproven", "mixed"), 1)}
    renderers = {number: gi_row("", "SkinnedMeshRenderer", number) for number in (1, 2, 3)}
    visible = {1: True, 2: False, 3: None}
    routed = {unity_index.identity(meshes[name]): [renderers[number] for number in numbers]
              for name, numbers in (("shown", (1,)), ("hidden", (1, 2)), ("unproven", (3,)), ("mixed", (2, 3)))}
    client = SimpleNamespace(read=lambda row: dict(visible=visible[row["path_id"]]))
    hidden = set()
    admit = gi_props.admission(client, routed, threading.Event(), hidden)
    reasons = {name: admit(row, None) for name, row in meshes.items()}
    assert reasons["shown"] is None and reasons["hidden"] is None
    assert "could not be proven" in reasons["unproven"] and "could not be proven" in reasons["mixed"]
    # Only the prop a prefab hides needs clip windows; a default-visible one stays always shown.
    assert hidden == {unity_index.identity(meshes["hidden"])}


def test_gi_prop_failures_leave_clips_unaffected(tmp_path):
    root, asset, record, rows, client = animated_fixture(tmp_path)
    with patch.object(gi_props, "extract", side_effect=ValueError("Synthetic prop failure.")):
        report, _ = gi_pipeline.build(client, root, record, tmp_path / "output", None, lambda *_: None,
                                      threading.Event(), rows)
    assert report["imported"] == 1 and report["props"] == [] and report["prop_error"] == "Synthetic prop failure."
    assert "props" not in json.loads((tmp_path / "output/Animation/manifest.json").read_text())


MOTION = [("Animator", 8, 0, attribute) for attribute in range(7)]
STILL = [0, 0, 0, 0, 0, 0, 1]


def add_skill_object(rows, client, thing, path_id, clips):
    """A family skill object (own Avatar, skinned mesh) and its clips, in another bundle."""
    avatar = dict(name=f"SkillObj_Name01_{thing}_ModelAvatar", bones=[
        dict(path="", hash=0, parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1]),
        dict(path="Bone01", hash=501, parent=0, translation=[0, 1, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1])])
    bind = np.eye(4)
    bind[1, 3] = -1
    mesh = dict(name=f"{thing}_Model", vertices=[0, 1, 0, 1, 1, 0, 0, 2, 0], normals=[0, 0, 1] * 3, uv=[0, 0, 1, 0, 0, 1],
                indices=[0, 1, 2], weights=[[1, 0, 0, 0]] * 3, bone_indices=[[0, 0, 0, 0]] * 3, bone_hashes=[501],
                bind_poses=[bind.ravel().tolist()], sections=[dict(first=0, count=3, vertex_first=0, vertex_count=3)])
    offset = path_id * 8
    rows += [gi_row(avatar["name"], "Avatar", path_id, block=GI_OTHER_BLOCK, offset=offset),
             gi_row(mesh["name"], "Mesh", path_id + 1, block=GI_OTHER_BLOCK, offset=offset, shape=[[3, 3]]),
             # Lower-detail copies are never props.
             gi_row(mesh["name"] + "_LOD1", "Mesh", path_id + 2, block=GI_OTHER_BLOCK, offset=offset, shape=[[3, 3]])]
    client.documents.update({path_id: avatar, path_id + 1: mesh, path_id + 2: deepcopy(mesh)})
    for number, (suffix, document) in enumerate(clips.items(), start=path_id + 3):
        rows.append(gi_row(f"Ani_SkillObj_Name01_{thing}_{suffix}", "AnimationClip", number, block=GI_OTHER_BLOCK))
        client.documents[number] = document


def test_gi_skill_objects_pair_loosely_by_name_only_when_unambiguous(tmp_path):
    root, _asset, record, rows, client = animated_fixture(tmp_path)
    next(row for row in rows if row["path_id"] == 20)["name"] = "Ani_Avatar_Type01_Name01_Idle01"
    growing = [("Transform", 0, 501, 1), ("Transform", 0, 501, 3), *MOTION]
    still = [[0, 1, 0, 1, 1, 1, *STILL]] * 2
    # Case, underscores and a Bone marker do not distinguish names.
    add_skill_object(rows, client, "Rope01", 260, {"Idle_01_Bone_02": clip("Rope01", 0.0, 1.0, growing, still)})
    # Identical geometry would be written once, so give the rope its own.
    client.documents[261]["vertices"] = [0, 1, 0, 2, 1, 0, 0, 3, 0]
    # An exact name keeps its clip; a loose second claimant is not chosen between.
    add_skill_object(rows, client, "Pole01", 280, {
        "Idle01": clip("Pole01", 0.0, 1.0, growing, still), "Idle_Bone": clip("Pole01", 0.0, 1.0, growing, still),
        "idle_01": clip("Pole01", 0.0, 1.0, growing, still)})
    # A loose name still needs the same length.
    add_skill_object(rows, client, "Cup01", 300, {"Idle_01": clip("Cup01", 0.0, 2.0, growing, still)})
    report, _ = gi_pipeline.build(client, root, record, tmp_path / "output", None, lambda *_: None, threading.Event(), rows)
    assert "skill_object_error" not in report and "prop_error" not in report
    assert sorted(item["name"] for item in report["props"]) == ["Pole01_Model", "Rope01_Model"]
    assert {(item["name"], item["source"]): item["reason"] for item in report["skipped_props"]} == {
        ("Pole01", "Ani_SkillObj_Name01_Pole01_Idle_Bone"): "No single character clip has this clip's name.",
        ("Pole01", "Ani_SkillObj_Name01_Pole01_idle_01"): "An object clip with a closer name pairs with the character clip.",
        ("Cup01", "Ani_SkillObj_Name01_Cup01_Idle_01"): "The paired character clip lasts a different time."}


ANCHOR = "Eff_Ani_Avatar_Type01_Name01_Anchor_00"
NOT_PAIRED = "No single character clip has this clip's name and length."


def legacy_document(name, length, wrap, path="Bone01"):
    slope = [0, 0, 3 / length]
    return dict(name=name, legacy=True, sample_rate=60.0, wrap_mode=wrap, curves=[
        dict(kind="position", path=path, attribute="", keys=[
            dict(time=0.0, value=[0, 1, 0], incoming=slope, outgoing=slope),
            dict(time=length, value=[0, 1, 3], incoming=slope, outgoing=slope)]),
        # The mesh's own node stays still; an activation flag is no pose.
        dict(kind="position", path="Shared01_Model", attribute="", keys=[
            dict(time=0.0, value=[1, 1, 1], incoming=[0, 0, 0], outgoing=[0, 0, 0])]),
        dict(kind="float", path="Die", attribute="m_IsActive", keys=[
            dict(time=0.0, value=[0.0], incoming=[0.0], outgoing=[0.0])])])


@pytest.mark.parametrize("name, length, wrap, anchored, paired, skipped", [
    # Named for the family, its object found by the nodes it moves, and as long as the character clip.
    ("Eff_Ani_Avatar_Type01_Name01_Idle_00", 1.0, 1, False, True, {}),
    # Named for the object; a looping clip fills the character clip whatever its own period.
    ("Eff_Ani_SkillObj_Shared01_Idle", 2.0, 2, True, True, {ANCHOR: NOT_PAIRED}),
    ("Eff_Ani_SkillObj_Shared01_Idle", 2.0, 1, True, False,
     {ANCHOR: NOT_PAIRED, "Eff_Ani_SkillObj_Shared01_Idle": NOT_PAIRED}),
    ("Eff_Ani_SkillObj_Shared01_Walk", 1.0, 1, True, False,
     {ANCHOR: NOT_PAIRED, "Eff_Ani_SkillObj_Shared01_Walk": NOT_PAIRED}),
    # An object no clip named for the family moves belongs to some other character.
    ("Eff_Ani_SkillObj_Shared01_Idle", 1.0, 1, False, False, {})])
def test_gi_plain_effect_clips_animate_skill_objects_shared_by_name(tmp_path, name, length, wrap, anchored, paired, skipped):
    from app.assets.game_extract.pipeline import rest_worlds

    root, _asset, record, rows, client = animated_fixture(tmp_path)
    next(row for row in rows if row["path_id"] == 20)["name"] = "Ani_Avatar_Type01_Name01_Idle01"
    add_skill_object(rows, client, "Shared01", 200, {})
    next(row for row in rows if row["path_id"] == 200)["name"] = client.documents[200]["name"] = "SkillObj_Shared01_ModelAvatar"
    rows.append(gi_row(name, "AnimationClip", 210, block=GI_OTHER_BLOCK))
    client.documents[210] = legacy_document(name, length, wrap)
    if anchored:
        # A clip named for the family that nothing pairs still shows whose object this is.
        rows.append(gi_row(ANCHOR, "AnimationClip", 211, block=GI_OTHER_BLOCK))
        client.documents[211] = legacy_document(ANCHOR, 1.0, 1)
    output = tmp_path / "output"
    report, _ = gi_pipeline.build(client, root, record, output, None, lambda *_: None, threading.Event(), rows)
    assert "skill_object_error" not in report and "prop_error" not in report
    assert {item["source"]: item["reason"] for item in report["skipped_props"]} == skipped
    if not paired:
        assert report["props"] == []
        return
    assert [item["name"] for item in report["props"]] == ["Shared01_Model"]
    manifest = json.loads((output / "Animation/manifest.json").read_text())
    rig = json.loads((output / "Rig.json").read_text())
    anchor = rest_worlds(rig["bones"], affine=True)[0]
    [idle] = [entry["id"] for entry in manifest["clips"] if entry["name"] == "Idle"]
    [entry] = [prop for prop in manifest["props"] if prop["name"] == "Shared01_Model"]
    track = entry["tracks"][idle]
    deltas = np.frombuffer((output / "Animation" / track["file"]).read_bytes(), "<f4").reshape(track["frame_count"], 2, 4 * 3)
    # The object slides three units along z over the character clip, wherever its own clip ends.
    for frame, offset in ((0, 0), (-1, 3)):
        moved = np.eye(4)
        moved[:3, 3] = (0, 0, offset)
        expected = anchor @ moved @ np.linalg.inv(anchor)
        np.testing.assert_allclose(deltas[frame, 1].reshape(3, 4), expected[:3], atol=1e-5)


@pytest.mark.parametrize("hands, paired", [(None, True), ((0.2, 0.5, 0.75), True), ((0.2, 5.0, 0.0), False)])
def test_gi_plain_effect_objects_must_sit_near_the_hands_when_no_prefab_places_them(tmp_path, hands, paired):
    root, _asset, record, rows, client = animated_fixture(tmp_path)
    next(row for row in rows if row["path_id"] == 20)["name"] = "Ani_Avatar_Type01_Name01_Idle01"
    if hands:
        for side, sign in (("L", -1), ("R", 1)):
            client.documents[1]["bones"].append(dict(path=f"Root/Weapon{side}", hash=2000 + sign, parent=0,
                                                     translation=[sign * hands[0], hands[1], hands[2]],
                                                     rotation=[0, 0, 0, 1], scale=[1, 1, 1]))
    add_skill_object(rows, client, "Shared01", 200, {})
    next(row for row in rows if row["path_id"] == 200)["name"] = client.documents[200]["name"] = "SkillObj_Shared01_ModelAvatar"
    rows.append(gi_row("Eff_Ani_Avatar_Type01_Name01_Idle_00", "AnimationClip", 210, block=GI_OTHER_BLOCK))
    client.documents[210] = legacy_document("Eff_Ani_Avatar_Type01_Name01_Idle_00", 1.0, 1)
    report, _ = gi_pipeline.build(client, root, record, tmp_path / "output", None, lambda *_: None, threading.Event(), rows)
    assert "skill_object_error" not in report and "prop_error" not in report
    assert [item["name"] for item in report["props"]] == (["Shared01_Model"] if paired else [])
    assert [item["reason"] for item in report["skipped_props"]] == ([] if paired else [
        "The object clip is authored relative to a mount point nothing defines."])


@pytest.mark.parametrize("path, extra_bones", [("Elsewhere", 0), ("Bone01", 3)])
def test_gi_family_effect_clips_that_move_no_shared_skeleton_are_ordinary_effects(tmp_path, path, extra_bones):
    root, _asset, record, rows, client = animated_fixture(tmp_path)
    next(row for row in rows if row["path_id"] == 20)["name"] = "Ani_Avatar_Type01_Name01_Idle01"
    add_skill_object(rows, client, "Shared01", 200, {})
    next(row for row in rows if row["path_id"] == 200)["name"] = client.documents[200]["name"] = "SkillObj_Shared01_ModelAvatar"
    # A clip touching one node of a larger skeleton (common names) proves nothing about the object.
    client.documents[200]["bones"] += [dict(path=f"Extra{number}", hash=900 + number, parent=0, translation=[0, 0, 0],
                                            rotation=[0, 0, 0, 1], scale=[1, 1, 1]) for number in range(extra_bones)]
    rows.append(gi_row("Eff_Ani_Avatar_Type01_Name01_Burst", "AnimationClip", 210, block=GI_OTHER_BLOCK))
    client.documents[210] = legacy_document("Eff_Ani_Avatar_Type01_Name01_Burst", 1.0, 1, path=path)
    report, _ = gi_pipeline.build(client, root, record, tmp_path / "output", None, lambda *_: None, threading.Event(), rows)
    assert report["props"] == [] and report["skipped_props"] == []


@pytest.mark.parametrize("path, length, paired", [(501, 0.8, True), (501, 1.0, True), (501, 1.2, False), (999, 0.8, False)])
def test_gi_controller_named_for_no_object_drives_the_object_whose_skeleton_its_clips_animate(tmp_path, path, length, paired):
    root, _asset, record, rows, client = animated_fixture(tmp_path)
    next(row for row in rows if row["path_id"] == 20)["name"] = "Ani_Avatar_Type01_Name01_Idle01"
    add_skill_object(rows, client, "Cam01", 700, {})
    next(row for row in rows if row["path_id"] == 700)["cab"] = "CAB-Cam01"
    # The controller's name begins with a word that is no object ("Lens"); its label is the clip's action.
    rows += [{**gi_row("Ani_SkillObj_Name01_Idle01", "AnimationClip", 710, block=GI_OTHER_BLOCK), "cab": "CAB-LensClips"},
             {**gi_row("Ani_SkillObj_Name01_Lens_Idle01", "AnimatorController", 711, block=GI_OTHER_BLOCK), "cab": "CAB-LensControl"}]
    client.documents[710] = clip("Idle01", 0.0, length, [("Transform", 0, path, 1), *MOTION], [[0, 1, 0, *STILL]] * 2)
    client.documents[711] = dict(name="Ani_SkillObj_Name01_Lens_Idle01", default_state=0,
                                 states=[object_state("Take 001", "cab-lensclips", 710, [])])
    report, _ = gi_pipeline.build(client, root, record, tmp_path / "output", None, lambda *_: None, threading.Event(), rows)
    assert "skill_object_error" not in report and "prop_error" not in report
    # A run named exactly for a character clip may end before it (its last pose holds), never after.
    assert [item["name"] for item in report["props"]] == (["Cam01_Model"] if paired else [])


@pytest.mark.parametrize("path, length, skipped", [
    (501, 1.0, None), (501, 1.2, "The paired character clip lasts a different time."), (999, 1.0, None)])
def test_gi_clip_named_for_no_object_belongs_to_the_object_whose_skeleton_it_animates(tmp_path, path, length, skipped):
    root, _asset, record, rows, client = animated_fixture(tmp_path)
    next(row for row in rows if row["path_id"] == 20)["name"] = "Ani_Avatar_Type01_Name01_Idle01"
    add_skill_object(rows, client, "Cam01", 700, {})
    # The clip's name is a part of the character clip ("Doll" of Idle01), not an object's.
    rows.append({**gi_row("Ani_SkillObj_Name01_Idle01_Doll", "AnimationClip", 710, block=GI_OTHER_BLOCK), "cab": "CAB-DollClip"})
    client.documents[710] = clip("Idle01_Doll", 0.0, length, [("Transform", 0, path, 1), *MOTION], [[0, 1, 0, *STILL]] * 2)
    report, _ = gi_pipeline.build(client, root, record, tmp_path / "output", None, lambda *_: None, threading.Event(), rows)
    assert "skill_object_error" not in report and "prop_error" not in report
    # A clip animating bones no skeleton holds belongs to nothing and is not reported.
    assert [item["name"] for item in report["props"]] == (["Cam01_Model"] if path == 501 and not skipped else [])
    assert [(item["name"], item["reason"]) for item in report["skipped_props"]] == ([("Cam01", skipped)] if skipped else [])


@pytest.mark.parametrize("names, rules, admitted, expected", [
    # The same words, or the character clip's full name.
    (["Show01"], "default", None, "show_01"),
    (["Ani_Avatar_Type01_Name01_Show_02"], "default", None, "show_02"),
    # A part of a clip: its words, then more; the clip with the most words wins.
    (["Show02_Doll"], "default", None, "show_02"),
    (["Show_02_AS_Camera"], "default", None, "show_02_as"),
    # The first rule any name meets decides, and it must find one clip.
    (["Show01_Weapon", "Show02_Doll"], "default", None, None),
    (["Show01", "Show02_Doll"], "default", None, "show_01"),
    # The action word first, with the name's words inside the clip's, only when asked for.
    (["ElementalArt"], "default", None, None),
    (["ElementalArt"], "all", None, "elementalart_holdupstandby"),
    # A clip ending with the name's words, numbers aside; a length filter settles several.
    (["Show_00"], "all", None, None),
    (["Show_00"], "all", 9.5, "show_01"),
    (["HoldupStandby"], "all", None, "elementalart_holdupstandby"),
    (["Kite"], "all", None, None),
])
def test_gi_names_pair_with_one_character_clip_by_the_first_rule_they_meet(names, rules, admitted, expected):
    from app.assets.game_extract import gi_skill_objects as objects

    durations = {"Show_01": 9.5, "Show_02": 13.0, "Show_02_AS": 1.0, "ElementalArt_HoldupStandby": 2.0}
    body_clips = {number: dict(name=f"Ani_Avatar_Type01_Name01_{suffix}", duration=duration)
                  for number, (suffix, duration) in enumerate(durations.items())}
    partners, characters = objects._suffixes("Name01", body_clips)
    chosen = (objects.SAME, objects.QUALIFIED) if rules == "default" else (
        objects.SAME, objects.QUALIFIED, objects.CONTAINED, objects.ENDING)
    partner, _rule = objects._partner(names, partners, characters, chosen, None if admitted is None else (
        lambda candidate, _rule: candidate["duration"] == admitted))
    assert (characters[id(partner)][0] if partner else None) == expected


@pytest.mark.parametrize("names, expected", [
    # Every numbered variant of the action, whatever part the name adds (or none).
    (["Show_Book"], ["show_01", "show_02"]),
    (["Eff_Ani_Alpha_Show_Toy", "Show_Pen"], ["show_01", "show_02"]),
    (["Show"], ["show_01", "show_02"]),
    # A number in any name makes the effect that variant's own; phase or object words are not variants.
    (["Show_Book", "Show_Book_01"], []),
    (["Burst_Book"], []),
    (["ElementalArt_Bullet"], [])])
def test_gi_numberless_effect_names_serve_every_numbered_variant_of_their_action(names, expected):
    from app.assets.game_extract import gi_skill_objects as objects

    body_clips = {number: dict(name=f"Ani_Avatar_Type01_Name01_{suffix}", duration=1.0)
                  for number, suffix in enumerate(["Show_01", "Show_02", "Show_02_AS", "ElementalArt_Hold", "Burst"])}
    partners, characters = objects._suffixes("Name01", body_clips)
    assert [characters[id(partner)][0] for partner in objects._variants(names, partners, characters)] == expected


def test_gi_second_right_hand_point_is_the_right_hand_weapon_bone():
    from app.assets.game_extract import gi_skill_objects

    assert gi_skill_objects._point(dict(follow="WeaponR2")) == "WeaponR"
    assert gi_skill_objects._point(dict(follow="WeaponL")) == "WeaponL"


@pytest.mark.parametrize("path, machine, switched, readable", [
    (501, 0, True, True), (501, 1, True, True), (999, 0, False, True), (501, 0, False, False)])
def test_gi_prefab_that_switches_an_object_on_places_it_and_limits_its_track_to_that_window(tmp_path, path, machine, switched,
                                                                                            readable):
    import zlib

    root, _asset, record, rows, client = animated_fixture(tmp_path)
    next(row for row in rows if row["path_id"] == 20)["name"] = "Ani_Avatar_Type01_Name01_Idle01"
    moving = [("Transform", 0, 501, 1), *MOTION]
    add_skill_object(rows, client, "Cap01", 800, {"Idle01": clip("Cap01", 0.0, 1.0, moving, [[0, 1, 0, *STILL], [0, 1, 3, *STILL]])})
    next(row for row in rows if row["path_id"] == 800)["cab"] = "CAB-Cap01"
    # A prefab named for the character token follows a point; its one-state controller plays a clip that
    # switches a node of the object on at half a second (the curve crosses 0.5 there) until the end.
    # A second curve switches a node that is nobody's object on for the whole clip; it is ignored.
    active = zlib.crc32(b"m_IsActive")
    activation = clip("Switch", 0.0, 1.0, [("GameObject", 0, path, active), ("GameObject", 0, 777, active)],
                      [[0, 1], [0, 1], [1, 1], [1, 1]])
    # An unreadable clip: its sample file does not hold the times it lists.
    activation["times"] = [0.0, 0.4, 0.6, 1.0] if readable else [0.0, 1.0]
    client.documents[811] = activation
    # The clip plays in the controller's first state machine, or in a second one (a layer of its own).
    state = object_state("Born", "cab-actclip", 811, [])
    client.documents[810] = (dict(name="Eff_Ani_Name01_Idle_Cap", default_state=0, states=[state]) if machine == 0 else
                             dict(name="Eff_Ani_Name01_Idle_Cap", default_state=0, states=[],
                                  extra_machines=[dict(states=[dict(name="Born", motions=state["motions"])])]))
    control = {**gi_row("Eff_Ani_Name01_Idle_Cap", "AnimatorController", 810, block=GI_OTHER_BLOCK), "cab": "CAB-ActControl"}
    rows += [control, {**gi_row("Eff_Ani_Name01_Idle_Cap", "AnimationClip", 811, block=GI_OTHER_BLOCK), "cab": "CAB-ActClip"},
             follow_row("Eff_Avatar_Name01_Idle_Cap", "Point01", None, 920, controller_row=control)]
    output = tmp_path / "output"
    report, _ = gi_pipeline.build(client, root, record, output, None, lambda *_: None, threading.Event(), rows)
    assert "skill_object_error" not in report and "prop_error" not in report
    manifest = json.loads((output / "Animation/manifest.json").read_text())
    [idle] = [entry["id"] for entry in manifest["clips"] if entry["name"] == "Idle"]
    [entry] = [prop for prop in manifest["props"] if prop["name"] == "Cap01_Model"]
    track = entry["tracks"][idle]
    full = next(item for item in manifest["clips"] if item["id"] == idle)["duration"]
    if switched:
        # Only the frames of the window stay, and the track says when they play.
        assert 0.45 < track["start"] < 0.55 and track["end"] == pytest.approx(full)
        assert track["duration"] == pytest.approx(track["end"] - track["start"])
        assert 2 <= track["frame_count"] < 0.6 * (round(full * 60) + 1)
    else:
        # A curve on a node no skeleton holds names no object, and a clip that cannot be sampled proves no
        # window: the clip keeps its whole length.
        assert track["start"] == 0 and track["end"] == pytest.approx(full)


@pytest.mark.parametrize("node, made", [("Pack01_Node", True), ("Other_Node", False)])
def test_gi_prefab_whose_animation_plays_an_objects_own_clip_places_and_times_it(tmp_path, node, made):
    import zlib

    root, _asset, record, rows, client = animated_fixture(tmp_path)
    next(row for row in rows if row["path_id"] == 20)["name"] = "Ani_Avatar_Type01_Name01_Idle01"
    add_skill_object(rows, client, "Pack01", 900, {})
    next(row for row in rows if row["path_id"] == 900)["cab"] = "CAB-Pack01"
    # The object's root node is named like the prefab node that holds the Animation.
    client.documents[900]["bones"].append(dict(path="Pack01_Node", hash=zlib.crc32(b"Pack01_Node"), parent=0, translation=[0, 0, 0],
                                               rotation=[0, 0, 0, 1], scale=[1, 1, 1]))
    # Its own clip (named for no character clip) moves its bone up 3 units in 0.8 s; the prefab root's legacy clip is the
    # envelope: the node is off and collapsed, switching on at 0.1 s and growing in until 0.5 s.
    def pointer(row):
        return dict(cab=row["cab"].lower(), path_id=row["path_id"])
    own = {**gi_row("Ani_SkillObj_Name01_Pack01_Show_04", "AnimationClip", 910, block=GI_OTHER_BLOCK), "cab": "CAB-OwnClip"}
    envelope = {**gi_row("Eff_Ani_Avatar_Type01_Name01_Idle01", "AnimationClip", 911, block=GI_OTHER_BLOCK), "cab": "CAB-EnvClip"}
    rows += [own, envelope]
    client.documents[910] = clip("Own", 0.0, 0.8, [("Transform", 0, 501, 1), *MOTION], [[0, 1, 0, *STILL], [0, 1, 3, *STILL]])

    def key(time, value):
        return dict(time=time, value=value, incoming=[0.0] * len(value), outgoing=[0.0] * len(value))
    client.documents[911] = dict(name=envelope["name"], legacy=True, sample_rate=60.0, wrap_mode=1, curves=[
        dict(kind="scale", path="Pack01_Node", attribute="", keys=[key(0.0, [0, 0, 0]), key(0.5, [1, 1, 1])]),
        dict(kind="float", path="Pack01_Node", attribute="m_IsActive", keys=[key(0.0, [0.0]), key(0.2, [1.0])])])
    zero = dict(translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[0, 0, 0])
    rows.append(dict(name="Eff_Avatar_Type01_Name01_Idle01", type="Follow", block=GI_OTHER_BLOCK, cab="CAB-FX", offset=900,
                     file_ordinal=0, path_id=930, follow="Point01", enabled=True, animators=[
                         dict(avatar=None, controller=None, animations=[pointer(envelope)], path="", chain=[], meshes=[]),
                         dict(avatar=None, controller=None, animations=[pointer(own)], path=node, chain=[zero], meshes=[])]))
    output = tmp_path / "output"
    report, _ = gi_pipeline.build(client, root, record, output, None, lambda *_: None, threading.Event(), rows)
    assert "skill_object_error" not in report and "prop_error" not in report
    if not made:
        assert report["props"] == []
        return
    assert [item["name"] for item in report["props"]] == ["Pack01_Model"]
    manifest = json.loads((output / "Animation/manifest.json").read_text())
    [idle] = [entry["id"] for entry in manifest["clips"] if entry["name"] == "Idle"]
    [entry] = manifest["props"]
    track = entry["tracks"][idle]
    frames = track["frame_count"]
    deltas = np.frombuffer((output / "Animation" / track["file"]).read_bytes(), "<f4").reshape(frames, 3, 3, 4)

    def at(seconds):
        return deltas[round(seconds / track["duration"] * (frames - 1))]
    # Off while the envelope is off (the whole object collapses); on and full size later, its own clip played to the
    # end (up 3 units) and held there while the character clip goes on.
    np.testing.assert_allclose(at(0.0)[:, :, :3], np.zeros((3, 3, 3)), atol=1e-6)
    np.testing.assert_allclose(at(0.05)[1, :, :3], np.zeros((3, 3)), atol=1e-6)
    np.testing.assert_allclose(at(0.9)[1, :, :3], np.eye(3), atol=1e-5)
    from app.assets.game_extract.pipeline import rest_worlds
    rig = json.loads((output / "Rig.json").read_text())
    anchor = rest_worlds(rig["bones"], affine=True)[0]
    moved = np.eye(4)
    moved[:3, 3] = (0, 0, 3)
    np.testing.assert_allclose(at(0.95)[1], (anchor @ moved @ np.linalg.inv(anchor))[:3], atol=1e-5)


def test_gi_costume_outfits_show_their_base_characters_objects_unless_the_game_names_their_own():
    from app.assets.game_extract import gi_skill_objects

    def avatar(name):
        return dict(type="Avatar", name=name, block="b", cab="CAB", offset=0, file_ordinal=0, path_id=hash(name) % 1000)

    base, costume = "Avatar_Type01_Name01", "Avatar_Type01_Name01CostumeSkin"
    chosen = dict(family=costume)
    assert gi_skill_objects._owning_family([], {}, chosen) == base
    assert gi_skill_objects._owning_family([avatar("SkillObj_Name01CostumeSkin_Cup01_ModelAvatar")], {}, chosen) == costume
    own = [dict(type="AnimationClip", name=f"Eff_Ani_{costume}_Show_00", block="b")]
    assert gi_skill_objects._owning_family(own, {}, chosen) == costume
    assert gi_skill_objects._owning_family([], {}, dict(family=base)) == base


def test_gi_skill_objects_pair_by_name_and_keep_their_own_scale_and_placement(tmp_path, monkeypatch):
    from app.assets import animations
    from app.assets.rig import validate_rig

    root, asset, record, rows, client = animated_fixture(tmp_path)
    # The Idle state's body clip carries the family token, as Genshin names its clips.
    next(row for row in rows if row["path_id"] == 20)["name"] = "Ani_Avatar_Type01_Name01_Idle01"
    growing = [("Transform", 0, 501, 1), ("Transform", 0, 501, 3), *MOTION]
    # The chair grows in from nothing while it slides one unit forward.
    add_skill_object(rows, client, "Chair01", 200, {
        "Idle01": clip("Chair01", 0.0, 1.0, growing, [[0, 1, 0, 0, 0, 0, *STILL], [0, 1, 1, 1, 1, 1, *STILL]]),
        "Other01": clip("Chair02", 0.0, 1.0, growing, [[0, 1, 0, 1, 1, 1, *STILL]] * 2)})
    # Equal names are not enough: lengths must match, and objects never move by root motion.
    add_skill_object(rows, client, "Cup01", 220, {
        "Idle01": clip("Cup01", 0.0, 2.0, growing, [[0, 1, 0, 1, 1, 1, *STILL]] * 2)})
    add_skill_object(rows, client, "Bot01", 240, {
        "Idle01": clip("Bot01", 0.0, 1.0, growing, [[0, 1, 0, 1, 1, 1, *STILL], [0, 1, 0, 1, 1, 1, 1, 0, 0, 0, 0, 0, 1]])})
    output = tmp_path / "output"
    report, _ = gi_pipeline.build(client, root, record, output, None, lambda *_: None, threading.Event(), rows)
    assert "skill_object_error" not in report and "prop_error" not in report
    assert [(item["name"], item.get("texture_error") is not None) for item in report["props"]] == [("Chair01_Model", True)]
    reasons = {(item["name"], item["source"]): item["reason"] for item in report["skipped_props"]}
    assert reasons == {
        ("Chair01", "Ani_SkillObj_Name01_Chair01_Other01"): "No single character clip has this clip's name.",
        ("Cup01", "Ani_SkillObj_Name01_Cup01_Idle01"): "The paired character clip lasts a different time.",
        ("Bot01", "Ani_SkillObj_Name01_Bot01_Idle01"): "The object moves by root motion, which its paired clip does not."}
    manifest = json.loads((output / "Animation/manifest.json").read_text())
    [entry] = manifest["props"]
    [idle] = [clip_entry["id"] for clip_entry in manifest["clips"] if clip_entry["name"] == "Idle"]
    assert entry["socket"] is None and entry["bone_count"] == 2
    assert entry["track_layout"] == "prop-track-v2" and set(entry["tracks"]) == {idle}
    track = entry["tracks"][idle]
    assert (track["start"], track["end"]) == (0.0, track["duration"])
    deltas = np.frombuffer((output / "Animation" / track["file"]).read_bytes(), "<f4").reshape(track["frame_count"], 2, 3, 4)
    # Placed at the character's origin: scaled to nothing at the start, then moved one unit.
    np.testing.assert_allclose(deltas[0, 1], [[0, 0, 0, 0], [0, 0, 0, 1], [0, 0, 0, 0]], atol=1e-6)
    np.testing.assert_allclose(deltas[-1, 1], [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 1]], atol=1e-6)
    np.testing.assert_allclose(deltas[:, 0], np.broadcast_to(np.eye(4)[:3], (track["frame_count"], 3, 4)), atol=1e-6)
    records = np.frombuffer((output / "Animation" / entry["file"]).read_bytes()[:3 * 32], "<f4").reshape(3, 8)
    np.testing.assert_allclose(records[:, :3], [[0, 1, 0], [1, 1, 0], [0, 2, 0]], atol=1e-6)
    # Serving keeps the affine track layout.
    shutil.copytree(output, asset, dirs_exist_ok=True)
    published = []
    monkeypatch.setattr("app.assets.animations.server.publish_geometry",
                        lambda blob, **_: published.append(blob) or f"/geometry/{len(published)}")
    monkeypatch.setattr("app.assets.animations.server.release_geometry", lambda url: None)
    sessions = animations.AnimationSessions()
    rig = validate_rig(json.loads((output / "Rig.json").read_text()))
    catalog = sessions.catalog(root, record["path"], rig, lambda: True)
    assert catalog["animation_props"] == [dict(id=entry["id"], name="Chair01_Model")]
    [served] = sessions.load_props(catalog["animation_session"])["props"]
    assert served["tracks"]["layout"] == "prop-track-v2"
    assert published[-1] == deltas.tobytes()
    sessions.clear()


def object_state(name, cab, path_id, transitions):
    """A plain object controller state playing one clip."""
    return dict(name=name, speed=1.0, mirror=False, mirror_param=0, loop=False, transitions=transitions,
                motions=[dict(blend_type=0, leaves=[dict(cab=cab, path_id=path_id, node_index=0, threshold=None)])])


def follow_row(name, point, avatar_row, path_id, translation=(0, 0, 0), controller_row=None):
    """An effect prefab whose root Follow component names ``point`` and holds the object's Animator
    (with the object's Avatar, or with none but playing ``controller_row``)."""
    def pointer(row):
        return dict(cab=row["cab"].lower(), path_id=row["path_id"]) if row else None
    return dict(name=name, type="Follow", block=GI_OTHER_BLOCK, cab="CAB-FX", offset=900, file_ordinal=0, path_id=path_id,
                follow=point, enabled=True, animators=[dict(
                    avatar=pointer(avatar_row), controller=pointer(controller_row), path="Object01_Model",
                    chain=[dict(translation=list(translation), rotation=[0, 0, 0, 1], scale=[1, 1, 1])])])


def test_gi_skill_objects_mount_on_the_point_their_effect_prefab_follows(tmp_path):
    import zlib

    from app.assets.game_extract.pipeline import rest_worlds

    root, _asset, record, rows, client = animated_fixture(tmp_path)
    next(row for row in rows if row["path_id"] == 20)["name"] = "Ani_Avatar_Type01_Name01_Idle01"
    # The body clip also animates a character point outside the Avatar (Root/CatalystR), rising 3 units.
    point = zlib.crc32(b"Root/CatalystR")
    body = client.documents[20]
    body["bindings"] += [dict(path=point, attribute=attribute, type="Transform", custom=0, pointer=0) for attribute in (1, 2)]
    body["acl_count"] += 7
    body["values"] = [body["values"][0] + [0, 0, 0, 0, 0, 0, 1], body["values"][1] + [0, 3, 0, 0, 0, 0, 1]]
    still = [("Transform", 0, 501, 1), *MOTION]
    resting = [[0, 1, 0, *STILL]] * 2
    avatars = {}
    for number, thing in enumerate(("Plate01", "Cup01", "Bot01", "Lamp01")):
        path_id = 400 + number * 20
        add_skill_object(rows, client, thing, path_id, {"Idle01": clip(thing, 0.0, 1.0, still, resting)})
        client.documents[path_id + 1]["vertices"] = [0, 1, 0, 1 + number, 1, 0, 0, 2, 0]
        avatars[thing] = next(row for row in rows if row["path_id"] == path_id)
        # Each object Avatar has its own serialized file, so its pointer resolves unambiguously.
        avatars[thing]["cab"] = f"CAB-{thing}"
    rows += [
        # The prefab named for the clip wins over the generic one: it follows a character bone,
        # which the streamer layer moves 2 units along x (its rest scale is not followed).
        follow_row("Eff_Avatar_Type01_Name01_Plate01", "", avatars["Plate01"], 901),
        follow_row("Eff_Avatar_Type01_Name01_Idle_01", "Joint01", avatars["Plate01"], 902, translation=(0, 0, 1)),
        # A point outside the Avatar follows the clip's own Root/<point> track; ShowR follows CatalystR's.
        follow_row("Eff_Avatar_Type01_Name01_Cup01", "ShowR", avatars["Cup01"], 903),
        # Disagreeing prefabs named for other clips decide nothing.
        follow_row("Eff_Avatar_Type01_Name01_Attack01_Bot01", "", avatars["Bot01"], 904),
        follow_row("Eff_Avatar_Type01_Name01_Skill01_Bot01_SkillObj", "Joint01", avatars["Bot01"], 905),
        # A point nothing defines or animates leaves the object at the character's origin.
        follow_row("Eff_Avatar_Type01_Name01_Lamp01", "Point02", avatars["Lamp01"], 906)]
    output = tmp_path / "output"
    report, _ = gi_pipeline.build(client, root, record, output, None, lambda *_: None, threading.Event(), rows)
    assert "skill_object_error" not in report and "prop_error" not in report
    assert sorted(item["name"] for item in report["props"]) == ["Cup01_Model", "Lamp01_Model", "Plate01_Model"]
    assert {(item["name"], item["source"]): item["reason"] for item in report["skipped_props"]} == {
        ("Bot01", "Ani_SkillObj_Name01_Bot01_Idle01"):
            "The object's effect prefabs place it differently and none is named for this clip."}
    manifest = json.loads((output / "Animation/manifest.json").read_text())
    rig = json.loads((output / "Rig.json").read_text())
    anchor = rest_worlds(rig["bones"], affine=True)[0]
    [idle] = [entry["id"] for entry in manifest["clips"] if entry["name"] == "Idle"]
    for name, first, last in (("Plate01_Model", (0, 0, 1), (2, 0, 1)), ("Cup01_Model", (0, 0, 0), (0, 3, 0)),
                              ("Lamp01_Model", (0, 0, 0), (0, 0, 0))):
        [entry] = [prop for prop in manifest["props"] if prop["name"] == name]
        assert set(entry["tracks"]) == {idle}
        track = entry["tracks"][idle]
        deltas = np.frombuffer((output / "Animation" / track["file"]).read_bytes(), "<f4").reshape(track["frame_count"], 2, 4 * 3)
        for frame, offset in ((0, first), (-1, last)):
            moved = np.eye(4)
            moved[:3, 3] = offset
            expected = anchor @ moved @ np.linalg.inv(anchor)
            # Both object bones move rigidly with the mount: no scale from the point's rest.
            np.testing.assert_allclose(deltas[frame].reshape(2, 3, 4), np.broadcast_to(expected[:3], (2, 3, 4)), atol=1e-5)


def test_prop_textures_ignore_renderers_whose_material_lacks_the_slot(tmp_path, monkeypatch):
    same = dict(format=10, width=4, height=4, data=bytes(range(8)))
    other = dict(format=10, width=4, height=4, data=bytes(8))
    textures = {"a": same, "b": other}
    reader = SimpleNamespace(texture=lambda _locator, pointer: textures.get(pointer))
    (tmp_path / "Props").mkdir()

    def described(*materials):
        monkeypatch.setattr(unity_prop_textures, "_materials", lambda *_: [[("locator", dict(textures=item))] for item in materials])
        return unity_prop_textures._prop_textures(reader, None, dict(sections=[1]), "source", {"_MainTex": "diffuse"}, tmp_path, None)

    shown = [dict(name="_MainTex", texture="a")]
    effect = [dict(name="_BaseTex", texture="b")]
    # A renderer with other shader inputs decides nothing; those that have the slot must agree.
    assert set(described(shown, effect, shown)[0]) == {"diffuse"}
    assert described(shown, [dict(name="_MainTex", texture="b")]) == ({}, "The prop materials have no proven textures.")
    assert described(effect) == ({}, "The prop materials have no proven textures.")


def test_gi_generic_rig_renderers_route_only_inside_the_objects_own_prefabs():
    import zlib

    mesh = dict(type="Mesh", block="b", offset=0, cab="CAB-m", file_ordinal=0, path_id=5, name="Model01")
    renderer = dict(type="SkinnedMeshRenderer", block="b", offset=7, cab="CAB-p", file_ordinal=0, path_id=9, name="",
                    renderer=dict(path="Model01", mesh=dict(cab="cab-m", path_id=5),
                                  avatar=dict(cab="CAB-p", path_id=0, file_ordinal=0, offset=7)))
    avatar = dict(bones=[dict(hash=zlib.crc32(b"Model01"))])
    rows = [mesh, renderer]
    # A null Avatar pointer proves nothing alone; inside a prefab that plays the object's controller it routes.
    assert gi_props.routes(rows, set(), avatar) == {}
    assert gi_props.routes(rows, set(), avatar, {("b", 8)}) == {}
    assert gi_props.routes(rows, set(), avatar, {("b", 7)}) == {unity_index.identity(mesh): [renderer]}


@pytest.mark.parametrize("name, expected", [
    ("Eff_Avatar_Type01_Name01_Show02_Cup01", "Show02"), ("Eff_Avatar_Name01_Show02", "Show02"),
    ("Eff_Avatar_Name01_Cup01_SkillObj", ""), ("Eff_Avatar_Name02_Show02", None)])
def test_gi_effect_prefab_labels_accept_the_family_or_its_character_token(name, expected):
    from app.assets.game_extract import gi_skill_objects

    assert gi_skill_objects._label(name, "Avatar_Type01_Name01", "Cup01") == expected


def test_gi_skill_object_runs_chain_their_own_controller_states_with_crossfades(tmp_path):
    root, _asset, record, rows, client = animated_fixture(tmp_path)
    next(row for row in rows if row["path_id"] == 20)["name"] = "Ani_Avatar_Type01_Name01_Idle01"
    moved = [("Transform", 0, 501, 1), *MOTION]
    # Two parts whose names pair with no character clip: 0.4 s holding x=1, then 0.6 s at x=2.
    add_skill_object(rows, client, "Fan01", 500, {"Part01": clip("Part01", 0.0, 0.4, moved, [[1, 1, 0, *STILL]] * 2),
                                                  "Part02": clip("Part02", 0.0, 0.6, moved, [[2, 1, 0, *STILL]] * 2)})
    avatar = next(row for row in rows if row["path_id"] == 500)
    avatar["cab"] = "CAB-Fan01"
    # One-state runs: a state that starts with the character clip's action word names it
    # (Idle for Idle01); a bare phase word does not, whatever the length.
    add_skill_object(rows, client, "Hat01", 520, {"Part03": clip("Part03", 0.0, 1.0, moved, [[3, 1, 0, *STILL]] * 2)})
    add_skill_object(rows, client, "Cap01", 540, {"Part04": clip("Part04", 0.0, 1.0, moved, [[4, 1, 0, *STILL]] * 2)})
    client.documents[521]["vertices"] = [0, 1, 0, 3, 1, 0, 0, 2, 0]
    # A controller named for the clip whose only state and clip are not ("Take 001"), its clip
    # ending one 60 Hz frame before the character's.
    add_skill_object(rows, client, "Lid01", 560, {"Take01": clip("Take01", 0.0, 59 / 60, moved, [[5, 1, 0, *STILL]] * 2)})
    client.documents[561]["vertices"] = [0, 1, 0, 5, 1, 0, 0, 2, 0]
    for row in rows:
        if row["name"].startswith(("Ani_SkillObj_Name01_Fan01_", "Ani_SkillObj_Name01_Hat01_", "Ani_SkillObj_Name01_Cap01_",
                                   "Ani_SkillObj_Name01_Lid01_")):
            row["cab"] = "CAB-FanClips"
        elif row["name"] in ("SkillObj_Name01_Hat01_ModelAvatar", "SkillObj_Name01_Cap01_ModelAvatar", "SkillObj_Name01_Lid01_ModelAvatar"):
            row["cab"] = "CAB-" + row["name"]

    def state(name, path_id, transitions):
        return object_state(name, "cab-fanclips", path_id, transitions)
    client.documents[601] = dict(name="Ani_SkillObj_Name01_Hat01", states=[state("Idle", 523, [])])
    client.documents[602] = dict(name="Ani_SkillObj_Name01_Cap01", states=[state("01", 543, [])])
    client.documents[603] = dict(name="Ani_SkillObj_Name01_Lid01_Idle01", default_state=0, states=[state("Take 001", 563, [])])
    # The first state hands over to the second at its end with a 0.2 s crossfade, needing no input.
    client.documents[600] = dict(name="Ani_SkillObj_Name01_Fan01_Show01", states=[
        state("Idle01", 503, [dict(dest=1, duration=0.2, offset=0.0, exit_time=1.0, has_exit_time=True, fixed_duration=True,
                                   conditions=[])]),
        state("Idle01_02", 504, [])])
    rows += [{**gi_row("Ani_SkillObj_Name01_Fan01_Show01", "AnimatorController", 600, block=GI_OTHER_BLOCK), "cab": "CAB-FanControl"},
             {**gi_row("Ani_SkillObj_Name01_Hat01", "AnimatorController", 601, block=GI_OTHER_BLOCK), "cab": "CAB-HatControl"},
             cap_control := {**gi_row("Ani_SkillObj_Name01_Cap01", "AnimatorController", 602, block=GI_OTHER_BLOCK),
                             "cab": "CAB-CapControl"},
             # An Avatar-less prefab following a named point is known by the controller it plays.
             follow_row("Eff_Avatar_Type01_Name01_Cap01", "Point01", None, 911, controller_row=cap_control),
             lid_control := {**gi_row("Ani_SkillObj_Name01_Lid01_Idle01", "AnimatorController", 603, block=GI_OTHER_BLOCK),
                             "cab": "CAB-LidControl"},
             # Prefabs named for other clips disagree; the one whose Avatar-less Animator plays the
             # run's own controller decides.
             follow_row("Eff_Avatar_Type01_Name01_Attack01_Lid01", "", next(row for row in rows if row["path_id"] == 560), 909),
             follow_row("Eff_Avatar_Type01_Name01_Other01", "", None, 910, translation=(0, 0, 2), controller_row=lid_control),
             # A prefab label that begins the run's name beats the generic prefab.
             follow_row("Eff_Avatar_Type01_Name01_Fan01", "", avatar, 907),
             follow_row("Eff_Avatar_Type01_Name01_Idle_Fan01", "", avatar, 908, translation=(0, 0, 1))]
    output = tmp_path / "output"
    report, _ = gi_pipeline.build(client, root, record, output, None, lambda *_: None, threading.Event(), rows)
    assert "skill_object_error" not in report and "prop_error" not in report
    assert [item["name"] for item in report["props"]] == ["Fan01_Model", "Hat01_Model", "Lid01_Model"]
    # The chained clips pair only through their runs; the bare phase word pairs nothing.
    assert [(item["name"], item["reason"]) for item in report["skipped_props"]] == [
        ("Cap01", "No single character clip has this clip's name.")]
    manifest = json.loads((output / "Animation/manifest.json").read_text())
    [idle] = [entry["id"] for entry in manifest["clips"] if entry["name"] == "Idle"]
    lid = next(prop for prop in manifest["props"] if prop["name"] == "Lid01_Model")["tracks"][idle]
    lid_deltas = np.frombuffer((output / "Animation" / lid["file"]).read_bytes(), "<f4").reshape(lid["frame_count"], 2, 3, 4)
    np.testing.assert_allclose(lid_deltas[[0, -1], 1, :, 3], [[5, 0, 2]] * 2, atol=1e-5)
    track = next(prop for prop in manifest["props"] if prop["name"] == "Fan01_Model")["tracks"][idle]
    deltas = np.frombuffer((output / "Animation" / track["file"]).read_bytes(), "<f4").reshape(track["frame_count"], 2, 3, 4)
    # Before the handover, halfway through the crossfade, and after it (60 Hz frames over 1 s).
    for frame, x in ((12, 1.0), (30, 1.5), (48, 2.0)):
        np.testing.assert_allclose(deltas[frame, 1, :, 3], [x, 0, 1], atol=1e-5)

def test_gi_skill_object_run_spans_the_character_sequence_it_plays_through(tmp_path):
    root, _asset, record, rows, client = animated_fixture(tmp_path)
    next(row for row in rows if row["path_id"] == 20)["name"] = "Ani_Avatar_Type01_Name01_Idle01"
    # The character plays Idle until 0.5 s, then Combo for 1 s (one derived sequence).
    controller = client.documents[30]
    controller["states"].append(dict(controller["states"][1], name="Combo", motions=[controller["states"][1]["motions"][0]]))
    controller["states"][1]["transitions"] = [sequence_edge(7, exit_time=0.5, has_exit=True)]
    controller["states"][7]["transitions"] = [sequence_edge(1, exit_time=1.0, has_exit=True)]
    controller.update(any_state=[sequence_edge(1, ("Input01", 1, 0))], selectors=[])
    moved = [("Transform", 0, 501, 1), *MOTION]
    # The kite's own run lasts both steps: 0.5 s at x=1, then 1 s moving from x=2 to x=3.
    add_skill_object(rows, client, "Kite01", 620, {"Part01": clip("Part01", 0.0, 0.5, moved, [[1, 1, 0, *STILL]] * 2),
                                                   "Part02": clip("Part02", 0.0, 1.0, moved, [[2, 1, 0, *STILL], [3, 1, 0, *STILL]])})
    for row in rows:
        if row["name"].startswith("Ani_SkillObj_Name01_Kite01_"):
            row["cab"] = "CAB-KiteClips"

    def state(name, path_id, transitions):
        return object_state(name, "cab-kiteclips", path_id, transitions)
    client.documents[640] = dict(name="Ani_SkillObj_Name01_Kite01", states=[
        state("Idle01_Up", 623, [dict(dest=1, duration=0.0, offset=0.0, exit_time=1.0, has_exit_time=True, fixed_duration=True,
                                      conditions=[])]),
        state("Idle01_Down", 624, [])])
    rows.append({**gi_row("Ani_SkillObj_Name01_Kite01", "AnimatorController", 640, block=GI_OTHER_BLOCK), "cab": "CAB-KiteControl"})
    output = tmp_path / "output"
    report, _ = gi_pipeline.build(client, root, record, output, None, lambda *_: None, threading.Event(), rows)
    assert "skill_object_error" not in report and "prop_error" not in report and report["sequences"] == 1
    # No single clip lasts the run, but its handover and end fall on the sequence's step ends.
    assert not [item for item in report["skipped_props"] if item["name"] == "Kite01"]
    manifest = json.loads((output / "Animation/manifest.json").read_text())
    [entry] = manifest["props"]
    idle, combo = (item["id"] for item in report["animations"])
    assert set(entry["tracks"]) == {idle, combo}

    def x(key, frame):
        track = entry["tracks"][key]
        deltas = np.frombuffer((output / "Animation" / track["file"]).read_bytes(), "<f4").reshape(track["frame_count"], 2, 3, 4)
        return deltas[frame, 1, 0, 3]
    # Idle shows the run from its start, Combo from the 0.5 s handover on.
    np.testing.assert_allclose([x(idle, 0), x(idle, 29), x(combo, 0), x(combo, 30), x(combo, -1)], [1, 1, 2, 2.5, 3], atol=1e-5)


def effect_prefab(name, path_id, controller_row, mesh_row, point="", scale=(0, 0, 0)):
    """An effect prefab whose root Follow component names ``point`` and whose generic-rig Animator (on the
    root, with no Avatar) plays ``controller_row`` over one static mesh node authored at ``scale``."""
    def pointer(row):
        return dict(cab=row["cab"].lower(), path_id=row["path_id"])
    return dict(name=name, type="Follow", block=GI_OTHER_BLOCK, cab="CAB-FX", offset=900, file_ordinal=0, path_id=path_id,
                follow=point, enabled=True, animators=[dict(
                    avatar=None, controller=pointer(controller_row), path="", chain=[], meshes=[dict(
                        path="Cup01_Node", chain=[dict(translation=[0, 1, 0], rotation=[0, 0, 0, 1], scale=list(scale))],
                        mesh=pointer(mesh_row), renderer=dict(cab="CAB-FX", path_id=path_id + 1, file_ordinal=0, offset=900),
                        materials=[])])])


def add_effect_prop(rows, client, label, path_id, state, visible=True, clip_seconds=0.5):
    """An effect prefab of the family (``Eff_<family>_<label>``) with a static mesh, its controller playing
    one state, that state's clip (a scale curve growing the mesh in) and the renderer's native read."""
    import zlib

    cab = f"CAB-{label}"
    rows += [{**gi_row(f"Eff_Ani_{label}", "AnimatorController", path_id, block=GI_OTHER_BLOCK), "cab": cab + "C"},
             {**gi_row(f"Eff_Ani_{label}", "AnimationClip", path_id + 1, block=GI_OTHER_BLOCK), "cab": cab + "A"},
             {**gi_row(f"{label}_Mesh", "Mesh", path_id + 2, block=GI_OTHER_BLOCK, shape=[[3, 3]]), "cab": cab + "M"}]
    controller, animation, mesh = rows[-3:]
    rows.append(effect_prefab(f"Eff_{FAMILY}_{label}", path_id + 4, controller, mesh))
    client.documents.update({
        path_id: dict(name=controller["name"], default_state=0, states=[object_state(state, animation["cab"], path_id + 1, [])]),
        path_id + 1: clip(label, 0.0, clip_seconds, [("Transform", 0, zlib.crc32(b"Cup01_Node"), 3), *MOTION],
                          [[0, 0, 0, *STILL], [1, 1, 1, *STILL]]),
        # A static model: no skin, bind poses or bone names.
        path_id + 2: dict(name=mesh["name"], vertices=[0, 0, 0, 1, 0, 0, 0, 1, 0], normals=[0, 0, 1] * 3, uv=[0, 0, 1, 0, 0, 1],
                          indices=[0, 1, 2], weights=[], bone_indices=[], bone_hashes=[], bind_poses=[],
                          sections=[dict(first=0, count=3, vertex_first=0, vertex_count=3)]),
        path_id + 5: dict(materials=[], visible=visible, animator=None)})


def test_gi_effect_props_follow_their_prefab_and_play_with_the_state_named_for_the_character_clip(tmp_path):
    root, _asset, record, rows, client = animated_fixture(tmp_path)
    character_clip = "Ani_Avatar_Type01_Name01_Idle01"
    next(row for row in rows if row["path_id"] == 20)["name"] = character_clip
    # A shown mesh whose clip ends before the character clip's; another prefab hides its mesh by default; a state not
    # named for a character clip pairs with nothing and, like every other effect of the family, is not reported.
    for label, path_id, state, visible in (("Cup", 800, character_clip, True), ("Hidden", 820, character_clip, False),
                                           ("Burst", 840, "Unrelated01", True)):
        add_effect_prop(rows, client, label, path_id, state, visible)
    output = tmp_path / "output"
    report, _ = gi_pipeline.build(client, root, record, output, None, lambda *_: None, threading.Event(), rows)
    assert "skill_object_error" not in report and "prop_error" not in report
    assert [item["name"] for item in report["props"]] == ["Cup_Mesh"]
    assert report["skipped_props"] == [dict(
        kind="effect_prefab", name=f"Eff_{FAMILY}_Hidden", source="Hidden_Mesh", reason="The effect prefab hides the mesh by default.")]
    manifest = json.loads((output / "Animation/manifest.json").read_text())
    [entry] = manifest["props"]
    [idle] = [item["id"] for item in manifest["clips"] if item["name"] == "Idle"]
    assert entry["socket"] is None and entry["bone_count"] == 2 and entry["track_layout"] == "prop-track-v2"
    assert set(entry["tracks"]) == {idle}
    track = entry["tracks"][idle]
    assert track["duration"] == pytest.approx(1.0, abs=1e-3)
    frames = track["frame_count"]
    deltas = np.frombuffer((output / "Animation" / track["file"]).read_bytes(), "<f4").reshape(frames, 2, 3, 4)
    # The node binds at scale 1 although the prefab authors it at 0: scaled to nothing at the start, full size from
    # 0.5 s on (the last pose is held), and the Animator's own node never moves.
    np.testing.assert_allclose(deltas[0, 1, :, :3], np.zeros((3, 3)), atol=1e-6)
    np.testing.assert_allclose(deltas[frames // 2:, 1], np.broadcast_to(np.eye(4)[:3], (frames - frames // 2, 3, 4)), atol=1e-5)
    np.testing.assert_allclose(deltas[:, 0], np.broadcast_to(np.eye(4)[:3], (frames, 3, 4)), atol=1e-6)
    # The mesh keeps the node's own rest transform (one unit up) and is skinned rigidly to its node.
    count = entry["vertex_count"]
    data = (output / "Animation" / entry["file"]).read_bytes()
    records = np.frombuffer(data[:count * 32], "<f4").reshape(count, 8)
    np.testing.assert_allclose(records[:, :3], [[0, 1, 0], [1, 1, 0], [0, 2, 0]], atol=1e-6)
    joints = np.frombuffer(data[count * 32:count * 40], "<u2").reshape(count, 4)
    assert (joints[:, 0] == 1).all()


def add_legacy_effect_prop(rows, client, label, path_id, clip_name, point=""):
    """An effect prefab of the family whose legacy Animation (on the root) plays one plain clip over a static mesh node
    that the prefab leaves inactive: the clip grows the node in and switches it on 0.1 s in."""
    cab = f"CAB-{label}"
    rows += [{**gi_row(clip_name, "AnimationClip", path_id, block=GI_OTHER_BLOCK), "cab": cab + "A"},
             {**gi_row(f"{label}_Mesh", "Mesh", path_id + 1, block=GI_OTHER_BLOCK, shape=[[3, 3]]), "cab": cab + "M"}]
    animation, mesh = rows[-2:]
    prefab = effect_prefab(f"Eff_{FAMILY}_{label}", path_id + 3, animation, mesh, point=point)
    item = prefab["animators"][0]
    item["animations"], item["controller"] = [item["controller"]], None
    rows.append(prefab)

    def key(time, value):
        return dict(time=time, value=value, incoming=[0.0] * len(value), outgoing=[0.0] * len(value))
    client.documents.update({
        path_id: dict(name=clip_name, legacy=True, sample_rate=60.0, wrap_mode=1, curves=[
            dict(kind="scale", path="Cup01_Node", attribute="", keys=[key(0.0, [0, 0, 0]), key(0.5, [1, 1, 1])]),
            dict(kind="float", path="Cup01_Node", attribute="m_IsActive", keys=[key(0.0, [0.0]), key(0.2, [1.0])]),
            # Another node of the same clip belongs to another prefab and is ignored here.
            dict(kind="position", path="Elsewhere", attribute="", keys=[key(0.0, [0, 0, 0]), key(0.5, [9, 9, 9])])]),
        path_id + 1: dict(name=mesh["name"], vertices=[0, 0, 0, 1, 0, 0, 0, 1, 0], normals=[0, 0, 1] * 3, uv=[0, 0, 1, 0, 0, 1],
                          indices=[0, 1, 2], weights=[], bone_indices=[], bone_hashes=[], bind_poses=[],
                          sections=[dict(first=0, count=3, vertex_first=0, vertex_count=3)]),
        path_id + 4: dict(materials=[], visible=False, animator=None)})


@pytest.mark.parametrize("clip_name, label, point, made", [
    ("Eff_Ani_Avatar_Type01_Name01_Idle01", "Cup", "", True),
    ("Eff_Ani_Avatar_Type01_Name01_Idle01", "Cup", "Nowhere", False),
    ("Eff_Ani_Avatar_Type01_Name01_Burst", "Cup", "", False),
    # A clip or prefab named for a part of the character clip (``Show01_Weapon``) pairs with it too.
    ("Eff_Ani_Avatar_Type01_Name01_Idle01_Weapon", "Cup", "", True),
    ("Eff_Ani_Avatar_Type01_Name01_Burst", "Idle01_CupL", "", True),
    # A numberless effect (``Show_Book`` for ``Show_01``/``Show_02``) serves the action's numbered variants; a number
    # of its own, or another action, leaves it unpaired.
    ("Eff_Ani_Avatar_Type01_Name01_Burst", "Idle_Cup", "", True),
    ("Eff_Ani_Avatar_Type01_Name01_Burst", "Idle_Cup_02", "", False),
    ("Eff_Ani_Avatar_Type01_Name01_Burst", "Burst_Cup", "", False)])
def test_gi_legacy_clip_effect_props_pair_by_the_clips_words_and_hide_with_their_activation_curve(tmp_path, clip_name, label, point,
                                                                                                   made):
    root, _asset, record, rows, client = animated_fixture(tmp_path)
    next(row for row in rows if row["path_id"] == 20)["name"] = "Ani_Avatar_Type01_Name01_Idle01"
    add_legacy_effect_prop(rows, client, label, 800, clip_name, point)
    output = tmp_path / "output"
    report, _ = gi_pipeline.build(client, root, record, output, None, lambda *_: None, threading.Event(), rows)
    assert "skill_object_error" not in report and "prop_error" not in report
    if not made:
        assert report["props"] == []
        # A point nothing defines is reported; a clip named for no character clip is an ordinary effect.
        assert [item["reason"] for item in report["skipped_props"]] == (
            ["The prefab follows a point nothing on the character defines."] if point else [])
        return
    # The mesh is hidden by default in the prefab, yet the clip switches it on, so it is a prop.
    assert [item["name"] for item in report["props"]] == [f"{label}_Mesh"] and report["skipped_props"] == []
    manifest = json.loads((output / "Animation/manifest.json").read_text())
    [entry] = manifest["props"]
    [idle] = [item["id"] for item in manifest["clips"] if item["name"] == "Idle"]
    track = entry["tracks"][idle]
    frames = track["frame_count"]
    deltas = np.frombuffer((output / "Animation" / track["file"]).read_bytes(), "<f4").reshape(frames, 2, 3, 4)
    def at(seconds):
        return deltas[round(seconds / track["duration"] * (frames - 1)), 1, :, :3]
    # Off (scale collapsed) until the activation curve passes one half, then the scale curve's value, full from 0.5 s.
    np.testing.assert_allclose(at(0.0), np.zeros((3, 3)), atol=1e-6)
    np.testing.assert_allclose(at(0.05), np.zeros((3, 3)), atol=1e-6)
    assert np.linalg.norm(at(0.3)) > 0.5
    np.testing.assert_allclose(at(0.75), np.eye(3), atol=1e-5)


def test_gi_effect_prefab_points_alias_only_the_hand_points_no_file_defines():
    from app.assets.game_extract import gi_skill_objects

    assert [gi_skill_objects._point(dict(follow=point)) for point in ("HandItemL", "HandItemR", "WeaponR", "")] == [
        "WeaponL", "WeaponR", "WeaponR", ""]


def test_gi_index_keeps_family_effect_prefabs_with_their_meshes_controllers_and_material_files():
    def row(name, kind, cab, path_id, **extra):
        return dict(name=name, type=kind, block=GI_BLOCK, cab=cab, offset=0, file_ordinal=0, path_id=path_id, **extra)

    controller, mesh = row("Eff_Ani_Cup", "AnimatorController", "CAB-C", 3), row("Cup_Mesh", "Mesh", "CAB-M", 4, shape=[[3, 3]])
    prefab = {**effect_prefab(f"Eff_{FAMILY}_Cup", 5, controller, mesh), "block": GI_BLOCK}
    prefab["animators"][0]["meshes"][0]["materials"] = ["cab-mat"]
    other = {**effect_prefab("Eff_Other01_Cup", 9, controller, mesh), "block": GI_BLOCK}
    rows = [row(FAMILY + "_ModelAvatar", "Avatar", "CAB-A", 1), row(FAMILY, "AnimatorController", "CAB-F", 2), controller, mesh,
            {**row("Rock", "Mesh", "CAB-R", 6, shape=[[3, 3]]), "offset": 64}, row("Eff_Ani_Rock", "AnimationClip", "CAB-K", 7), prefab, other]
    assert gi_index.valid_rows([item for item in rows if item["type"] != "Follow"] + [prefab])

    class Reader:
        def read(self, locator):
            assert locator["name"] in (FAMILY, "Eff_Ani_Cup")
            return dict(states=[dict(motions=[dict(leaves=[dict(cab="cab-k", path_id=7)])])])

    files = [(GI_BLOCK, 0, 0, "CAB-MAT"), (GI_BLOCK, 0, 0, "CAB-OTHER")]
    kept = gi_index.limit(Reader(), rows, files, {}, threading.Event())
    assert sorted((item["type"], item["name"]) for item in kept) == sorted([
        ("Avatar", FAMILY + "_ModelAvatar"), ("AnimatorController", FAMILY), ("AnimatorController", "Eff_Ani_Cup"),
        ("Mesh", "Cup_Mesh"), ("AnimationClip", "Eff_Ani_Rock"), ("Follow", f"Eff_{FAMILY}_Cup")])
    assert list(kept.files) == ["cab-mat"]
    # Shape errors in the new fields fail validation.
    for change in (lambda item: item.update(meshes="x"), lambda item: item["meshes"][0].update(chain=[]),
                   lambda item: item["meshes"][0]["renderer"].pop("offset")):
        broken = deepcopy(prefab)
        change(broken["animators"][0])
        assert not gi_index.valid_rows([rows[0], broken])


def test_gi_legacy_effect_prefab_with_an_untimed_clip_is_an_ordinary_effect_not_an_error(tmp_path):
    root, _asset, record, rows, client = animated_fixture(tmp_path)
    next(row for row in rows if row["path_id"] == 20)["name"] = "Ani_Avatar_Type01_Name01_Idle01"
    add_legacy_effect_prop(rows, client, "Cup", 800, "Eff_Ani_Avatar_Type01_Name01_Idle01")
    # A clip whose keys all sit at one instant has no duration to play.
    for curve in client.documents[800]["curves"]:
        curve["keys"] = curve["keys"][:1]
    report, _ = gi_pipeline.build(client, root, record, tmp_path / "output", None, lambda *_: None, threading.Event(), rows)
    assert "skill_object_error" not in report and "prop_error" not in report
    assert report["props"] == [] and report["skipped_props"] == []
