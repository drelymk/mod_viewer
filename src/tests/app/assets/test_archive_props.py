"""Separate-skeleton prop discovery, pairing and component-space tracks."""

import json
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from app.assets.game_extract import archive_index, archive_props, wuwa_blueprint_props as tracks
from app.assets import animations
from core.games.archive_extraction import parse_archive
from tests.app.assets.test_unreal_archive import ARCHIVE


def test_prop_folder_is_opt_in_and_validated():
    assert parse_archive(ARCHIVE, "sample").prop_animation_folder is None
    assert parse_archive(dict(ARCHIVE, prop_animation_folder="PropAnim"), "sample").prop_animation_folder == "PropAnim"
    for value in (False, "../Props", "A/B", ""):
        with pytest.raises(ValueError, match="prop_animation_folder"):
            parse_archive(dict(ARCHIVE, prop_animation_folder=value), "sample")
    spec = parse_archive(dict(ARCHIVE, prop_animation_folder="Props", prop_animation_sockets={"Battle/Weapon": "hand_r"}), "sample")
    assert spec.prop_folders == ("Props", "Battle/Weapon")
    for value in ([], {"../Weapon": "hand_r"}, {"Weapon": "../hand"}, {"Weapon": "a", "weapon": "b"}):
        with pytest.raises(ValueError, match="prop_animation_sockets"):
            parse_archive(dict(ARCHIVE, prop_animation_sockets=value), "sample")


def test_pairing_requires_unique_longest_name_and_matching_timing():
    def item(frames=5, duration=2):
        return ("mesh", "skeleton", dict(Properties=dict(NumFrames=frames, SequenceLength=duration)))

    clips = {"short": ("Root/Move", 5, 2), "long": ("Root/Move_Enter", 5, 2),
             "duplicate": ("Other/Move_Enter", 5, 2)}
    found = {"Root/Move_Hand": item(), "Root/Move_Enter_Hand": item(),
             "Root/Move_Enter_Box": item(6), "Root/Move_Book": item()}
    paired, skipped = archive_props.pair(found, clips)
    assert {p: row[3] for p, row in paired.items()} == {"Root/Move_Hand": "short", "Root/Move_Book": "short"}
    assert {row["source"] for row in skipped} == {"Root/Move_Enter_Hand", "Root/Move_Enter_Box"}


def test_related_weapon_names_require_same_action_timing_and_unique_body():
    meta = dict(Properties=dict(NumFrames=25, SequenceLength=0.4))
    found = {"Battle/Weapon/AN_Hero_Revolver_C_P_FireOneShot": ("mesh", "skel", meta)}
    clips = {"fire": ("Role/AN_Hero_RevolverNikkeShoot_C_P_FireOneShot", 25, 0.4),
             "other": ("Role/AN_Hero_RevolverNikkeShoot_C_P_Reload", 25, 0.4)}
    assert list(archive_props.pair(found, clips)[0].values())[0][3] == "fire"
    clips["duplicate"] = ("Other/AN_Hero_RevolverNikkeShoot_C_P_FireOneShot", 25, 0.4)
    assert not archive_props.pair(found, clips)[0]
    clips["duplicate"] = ("Other/AN_Hero_RevolverNikkeShoot_C_P_FireOneShot", 24, 0.4)
    clips["fire"] = ("Role/AN_Hero_RevolverNikkeShoot_C_P_FireOneShot", 24, 0.4)
    assert not archive_props.pair(found, clips)[0]


def test_mesh_resolution_uses_declared_skeleton_and_refuses_duplicates(tmp_path):
    class Client:
        work = tmp_path
        candidates = ["Client/Content/A", "Client/Content/B", "Client/Content/C"]

        def search(self, query, kind, root):
            assert (query, kind, root) == ("Example", "SkeletalMesh", "Client/Content")
            return self.candidates

        def export(self, kind, package, folder):
            path = tmp_path / (package.rsplit("/", 1)[-1] + ".json")
            owner = "Example_Skeleton" if package.endswith(("A", "C")) else "Other_Skeleton"
            path.write_text(json.dumps([dict(Type="SkeletalMesh", Properties=dict(
                Skeleton=dict(ObjectPath=f"/Game/{owner}.0")))]))
            return [path]

    client, cancel = Client(), threading.Event()
    assert archive_props._mesh_for_skeleton(client, "Client/Content/Example_Skeleton", cancel) is None
    client.candidates = client.candidates[:2]
    assert archive_props._mesh_for_skeleton(client, "Client/Content/Example_Skeleton", cancel) == "Client/Content/A"


def test_component_space_tracks_do_not_apply_a_socket_transform():
    bones = [dict(name="root", parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1])]
    local = np.array([[[4, 0, 0, 0, 0, 0, 1, 1, 1, 1]],
                      [[8, 0, 0, 0, 0, 0, 1, 1, 1, 1]]], dtype="<f4")
    anchor = np.eye(4)
    anchor[0, 3] = 100
    result = np.frombuffer(tracks.bake(local.tobytes(), 2, bones, anchor, component=True), "<f4").reshape(2, 1, 7)
    # The baked delta cancels the geometry's placement before applying the authored pose.
    np.testing.assert_allclose(result[:, 0, 0] + anchor[0, 3], [4, 8])


@pytest.mark.parametrize("socket", [False, True])
def test_extract_writes_tracks_in_the_configured_space(tmp_path, monkeypatch, socket):
    bones = [dict(name="root", parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1])]
    local = np.array([[[4, 0, 0, 0, 0, 0, 1, 1, 1, 1]],
                      [[8, 0, 0, 0, 0, 0, 1, 1, 1, 1]]], dtype="<f4").tobytes()
    meta = dict(Properties=dict(NumFrames=2, SequenceLength=1))
    folder = "Battle/Weapon" if socket else "PropAnim"
    found = {f"{folder}/Move_Rifle": ("Mesh", "PropSkeleton", meta),
             f"{folder}/Hold_Rifle": ("Mesh", "PropSkeleton", meta)}
    mesh = dict(bones=bones, positions=[(0, 0, 0), (1, 0, 0), (0, 1, 0)], normals=[(0, 0, 1)] * 3,
                uv=[[(0, 0), (1, 0), (0, 1)]], indices=[0, 1, 2], weights=[[(0, 255)]] * 3)
    part = archive_props.geometry._geometry(mesh, 0, 3, np.eye(4))
    monkeypatch.setattr(archive_props, "discover", lambda *args: (found, []))
    anchors = []
    monkeypatch.setattr(archive_props.geometry, "mesh_parts", lambda client, package, anchor:
                        (anchors.append(anchor.copy()) or (mesh, [], [(None, part)])))
    local_socket = np.eye(4)
    local_socket[0, 3] = 2
    monkeypatch.setattr(archive_props.nte_props, "socket_table", lambda *args: {"hand_r": [("root", local_socket)]})
    monkeypatch.setattr(tracks, "prepare", lambda *args: (2, local, 1))
    monkeypatch.setattr(archive_props.archive_assets, "AssetState", lambda *args, **kwargs: None)
    monkeypatch.setattr(archive_props, "_textures", lambda *args: None)
    clips = {"move": ("Root/Move", 2, 1), "hold": ("Root/Hold", 2, 1)}
    rig = dict(bones=[dict(bones[0], translation=[10, 0, 0])])
    entries, skipped = archive_props.extract(client=SimpleNamespace(work=tmp_path), skeleton="BodySkeleton", rig=rig,
        prop_clips=clips, library=tmp_path, cancel=threading.Event(), prop_packages=[],
        spec=SimpleNamespace(prop_folders=(folder,), prop_animation_sockets=((folder, "hand_r"),) if socket else (),
                             base_color_parameter="BaseMap", opacity_scalar=None), game="sample")
    assert not skipped and len(entries) == 1
    entry = entries[0]
    assert entry["socket"] == (0 if socket else None) and set(entry["tracks"]) == {"move", "hold"}
    assert anchors[0][0, 3] == (12 if socket else 0)
    data = np.frombuffer((tmp_path / entry["tracks"]["move"]["file"]).read_bytes(), "<f4").reshape(2, 1, 7)
    np.testing.assert_allclose(data[:, 0, 0], [4, 8])
    catalog = animations._props(dict(props=entries))
    assert len(catalog) == 1
    prop = next(iter(catalog.values()))
    assert animations._read_prop(str(tmp_path), prop, len(rig["bones"]))
    _, indexes = animations._read_prop_tracks(str(tmp_path), prop, {"move", "hold"})
    assert set(indexes) == {"move", "hold"} and indexes["move"]["end"] == 1


def test_selective_digest_includes_resolved_prop_meshes(monkeypatch):
    spec = SimpleNamespace(prop_folders=("PropAnim",), animation_root="Root/{character}",
                           folder=lambda template, character: template.replace("{character}", character))
    adapter = SimpleNamespace(spec=spec, EXTRACTION="sample")
    monkeypatch.setattr(archive_index.runtime, "list_packages", lambda client, kind, root, cancel: [kind])
    mesh = ["MeshA"]
    monkeypatch.setattr(archive_props, "discover", lambda *args: ({"Prop": (mesh[0], "Skeleton", {})}, []))
    traces = []
    monkeypatch.setattr(archive_props, "trace_dependencies", lambda *args: traces.append(args[1]))
    _, traced = archive_index._animation_packages(adapter, None, "Example", None, trace_props=True)
    _, selective = archive_index._animation_packages(adapter, None, "Example", None)
    assert traced == selective and len(traces) == 1
    mesh[0] = "MeshB"
    assert archive_index._animation_packages(adapter, None, "Example", None)[1] != selective


def test_optional_prop_trace_failure_keeps_full_rig_mount(tmp_path, monkeypatch):
    spec = SimpleNamespace(prop_folders=("Props",), animation_root="Root/{character}",
                           folder=lambda template, character: template.replace("{character}", character))
    adapter = SimpleNamespace(spec=spec, EXTRACTION="sample")
    mounts = []
    client = SimpleNamespace(configure_archives=lambda *args: mounts.append(args))
    monkeypatch.setattr(archive_index, "ensure", lambda *args: dict(plans={"Example": {}}, fingerprint="fingerprint"))
    monkeypatch.setattr(archive_index.runtime, "list_packages", lambda *args: ["body"])
    monkeypatch.setattr(archive_props, "discover", lambda *args: ({}, []))
    def fail(*args):
        raise OSError("Trace unavailable")
    monkeypatch.setattr(archive_props, "trace_dependencies", fail)
    monkeypatch.setattr(archive_index, "_trace_rig", lambda *args: archive_index._animation_packages(
        adapter, client, "Example", None, trace_props=True))
    client.rig_source, client.work = None, tmp_path
    packages, fingerprint = archive_index.rig_packages(adapter, client, "Example", None)
    assert packages == {"AnimSequence": ["body"], "AnimMontage": ["body"]}
    assert fingerprint == "fingerprint" and mounts == [()]


def test_duplicate_prop_tracks_for_one_mesh_and_clip_are_refused(tmp_path, monkeypatch):
    meta = dict(Properties=dict(NumFrames=2, SequenceLength=1))
    found = {"A/Move_Prop": ("Mesh", "Other", meta), "B/Move_Prop": ("Mesh", "Other", meta)}
    monkeypatch.setattr(archive_props, "discover", lambda *args: (found, []))
    entries, skipped = archive_props.extract(client=None, skeleton="Body", rig={}, prop_clips={"move": ("Root/Move", 2, 1)},
        library=tmp_path, cancel=threading.Event(), prop_packages=[],
        spec=SimpleNamespace(prop_folders=("PropAnim",), prop_animation_sockets=()), game="sample")
    assert not entries and len(skipped) == 2
    assert all("Several" in row["reason"] for row in skipped)
