import json
import struct
import threading
from pathlib import Path

import numpy as np
import pytest

from app.assets.game_extract import nte_layout, nte_props, pipeline, wuwa_blueprint_props, wuwa_layout

from .test_game_extraction import psa

ABSOLUTE = "EAnimLinkMethod::Absolute"
SKELETON = "Client/Content/Synthetic/Character_Skeleton"
PROP_SKELETON = "Client/Content/Synthetic/Prop/Prop_Skeleton"
BLUEPRINT = "Client/Content/Synthetic/Prop/BP_Prop"
MESH = "Client/Content/Synthetic/Prop/Prop_Mesh"
KIND = pipeline.SPAWN_NOTIFY


def _path(package):
    return "/Game/" + package.removeprefix("Client/Content/") + ".0"


def _notify(name="Spawn_0", start=0.0, end=2.0, shift=0.0, method=ABSOLUTE):
    return dict(NotifyStateClass=dict(ObjectName=f"{KIND}'Clip:{name}'"), LinkValue=start, TriggerTimeOffset=shift,
                EndTriggerTimeOffset=0.0, LinkMethod=method, EndLink=dict(LinkValue=end, LinkMethod=method), duration=end - start)


def _state(name="Spawn_0", **properties):
    base = dict(SpawnSoftDefaultClass=dict(AssetPathName="/Game/Synthetic/Prop/BP_Prop.BP_Prop_C"), SocketName="HandSocket",
                EndNotifyDestroy=True)
    return dict(Type=KIND, Name=name, Properties={**base, **properties})


def _sequence(*notifies):
    return dict(Type="AnimSequence", Properties=dict(SequenceLength=4.0, Notifies=list(notifies)))


def test_prop_textures_use_shared_material_reader(tmp_path):
    material = "Client/Content/Synthetic/Prop/Material"
    texture = "Client/Content/Synthetic/Prop/Texture"

    class Client:
        work = tmp_path / "work"

        def export(self, kind, package, folder):
            assert (kind, package) == ("json", material)
            folder.mkdir(parents=True, exist_ok=True)
            file = folder / "material.json"
            file.write_text(json.dumps([dict(Type="MaterialInstanceConstant", Properties=dict(
                TextureParameterValues=[dict(ParameterInfo=dict(Name=nte_props.DIFFUSE_PARAMETER),
                                             ParameterValue=dict(ObjectPath=_path(texture)))]))]), encoding="utf-8")
            return [file]

        def texture(self, package, folder):
            assert package == texture
            folder.mkdir(parents=True, exist_ok=True)
            file = folder / "texture.bin"
            file.write_bytes(bytes([1, 2, 3, 255]))
            return file, dict(format="PF_B8G8R8A8", width=1, height=1, srgb=True)

    library = tmp_path / "library"
    (library / "Props").mkdir(parents=True)
    entry, missing = {}, {}
    nte_props._attach_textures(Client(), library, [(entry, material), (missing, None)], threading.Event())
    file = library / entry["textures"]["diffuse"]["file"]
    assert file.read_bytes().startswith(b"DDS ")
    assert "texture_error" in missing


def test_spawn_notifies_read_times_flags_and_unknown_settings():
    rows = [_state("A", SpanLife=6.0, MontageToPlay=dict(AssetPathName="/Game/Synthetic/Prop/Show.Show"), WeaponMeshTag="Show",
                   StartSection="Start", OffsetTransform=dict(Translation=dict(X=1)), bShowForkWeapon=True),
            dict(Type=KIND, Name="B", Properties=None)]
    sequence = _sequence(_notify("A", start=0.0, end=2.5, shift=-0.0001), _notify("B", method="EAnimLinkMethod::Proportional"))

    first, second = pipeline.spawn_notifies(sequence, [sequence, *rows])

    assert (first["blueprint"], first["socket"], first["start"], first["end"]) == (BLUEPRINT, "HandSocket", 0.0, 2.5)
    assert (first["span_life"], first["end_destroy"], first["montage"], first["tag"], first["section"]) == (
        6.0, True, "Client/Content/Synthetic/Prop/Show", "Show", "Start")
    # A setting the reader does not model is listed for the report, never a reason to drop the prop.
    assert first["unverified"] == ["bShowForkWeapon"] and first["attach"] is None
    assert not first["unreadable"]
    # An unreadable object and a notify not timed in absolute seconds carry no window.
    assert second["unreadable"] and second["start"] is None and second["end"] is None


def test_montage_notifies_follow_single_clip_montages_and_scale_by_rate():
    sequence = [_state()]
    segment = {"AnimReference": dict(ObjectPath="/Game/Synthetic/Clip.0"), "AnimStartTime": 0.0, "AnimEndTime": 4.0}
    montage = dict(Type="AnimMontage", Properties=dict(
        Notifies=[_notify(start=1.0, end=3.0)], SlotAnimTracks=[dict(AnimTrack=dict(AnimSegments=[{**segment, "AnimPlayRate": 2.0}]))]))
    clips = {"Client/Content/Synthetic/Clip": ("clip", 4.0)}

    clip, spawns = pipeline.montage_notifies(montage, [montage, *sequence], clips, pipeline.spawn_notifies)

    assert clip == "clip" and (spawns[0]["start"], spawns[0]["end"], spawns[0]["rate"]) == (2.0, 6.0, 2.0)
    # Package paths are case-insensitive: a montage may spell a folder another way than the clip's package.
    assert pipeline.montage_notifies(montage, [montage, *sequence], {"Client/Content/SYNTHETIC/clip": ("clip", 4.0)},
                                     pipeline.spawn_notifies)[0] == "clip"
    assert pipeline.montage_clips(montage, {"Client/Content/synthetic/Clip": ("clip", 4.0)}) == ["clip"]
    # Two clips equal but for case are ambiguous: neither is chosen.
    ambiguous = {"Client/Content/synthetic/Clip": ("a", 4.0), "Client/Content/SYNTHETIC/Clip": ("b", 4.0)}
    assert pipeline.montage_notifies(montage, [montage, *sequence], ambiguous, pipeline.spawn_notifies) is None
    multiple = dict(montage, Properties=dict(montage["Properties"], SlotAnimTracks=[dict(AnimTrack=dict(AnimSegments=[segment, segment]))]))
    assert pipeline.montage_notifies(multiple, [multiple, *sequence], clips, pipeline.spawn_notifies) is None


@pytest.mark.parametrize("changes, expected", [
    # The window ends with the earliest of the notify end, the life span and the clip end (duration 4.0).
    (dict(), (0.5, 4.0)),
    (dict(end=3.0), (0.5, 3.0)),
    (dict(end=3.0, span_life=1.0), (0.5, 1.5)),
    (dict(span_life=0.0, end=3.0), (0.5, 3.0)),
    (dict(end_destroy=False, span_life=1.0), (0.5, 1.5)),
    (dict(end_destroy=False, span_life=0.0), "not destroyed"),
    # Omitted settings are the class defaults: no life span, not destroyed with the notify.
    (dict(span_life=None, end=3.0), (0.5, 3.0)),
    (dict(end_destroy=None, end=1.0, span_life=2.0), (0.5, 2.5)),
    (dict(end_destroy=None, span_life=None), "not destroyed"),
    (dict(span_life=-1.0), "malformed"),
    (dict(span_life=True), "malformed"),
    (dict(unreadable=True), "could not be read"),
    (dict(unverified=["SomethingNew"], attach=False), (0.5, 4.0)),
    (dict(attach="yes"), "attachment setting is malformed"),
    (dict(rate=2.0), "another rate"),
    (dict(socket=None), "no readable blueprint"),
    (dict(start=None), "absolute seconds"),
    (dict(start=4.0, end=4.5), "empty"),
])
def test_spawn_window_needs_proven_timing(changes, expected):
    spawn = dict(unreadable=False, unverified=[], blueprint=BLUEPRINT, socket="HandSocket", start=0.5, end=9.0, end_destroy=True,
                 span_life=20.0)
    spawn.update(changes)

    if isinstance(expected, str):
        with pytest.raises(ValueError, match=expected):
            nte_props._window(spawn, 4.0)
    else:
        assert nte_props._window(spawn, 4.0) == expected


def test_sockets_and_offsets_place_the_prop_in_asset_space():
    sockets = {"handsocket": [("Hand", np.eye(4))], "twice": [("Hand", np.eye(4)), ("Hand", np.eye(4))], "orphan": [("Missing", np.eye(4))]}
    names = ["Root", "Hand", "Prop1"]

    assert nte_props.resolve_socket("HandSocket", sockets, names)[0] == 1
    # A bone name is a socket too, case-insensitively; sockets win over bones; ambiguity is refused.
    assert nte_props.resolve_socket("prop1", sockets, names)[0] == 2
    for name in ("Twice", "Orphan", "Nothing"):
        with pytest.raises(ValueError):
            nte_props.resolve_socket(name, sockets, names)
    with pytest.raises(ValueError):
        nte_props.resolve_socket("Hand", sockets, ["Hand", "hand"])

    quarter = dict(Rotation=dict(X=0, Y=0, Z=0.70710678, W=0.70710678), Translation=dict(X=5, Y=2, Z=0))
    matrix = nte_props.offset_matrix(quarter)
    # Unreal space is mirrored in Y: a +90 degree yaw and a +Y translation come out negated in Y.
    assert np.allclose(matrix[:3, 3], [5, -2, 0]) and abs(np.linalg.det(matrix[:3, :3]) - 1) < 1e-6
    assert np.allclose(nte_props.offset_matrix(None), np.eye(4))
    with pytest.raises(ValueError):
        nte_props.offset_matrix(dict(Rotation=dict(X=0, Y=0, Z=0, W=0)))


class _Client:
    def __init__(self, tmp_path, documents):
        self.work, self.documents = Path(tmp_path) / "work", documents

    def export(self, kind, package, folder):
        assert kind == "json"
        if package not in self.documents:
            raise ValueError("The package is not in the synthetic game.")
        file = Path(folder) / (package.replace("/", "_") + ".json")
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(self.documents[package]), encoding="utf-8")
        return [file]

    def names(self, package):
        if ("names", package) not in self.documents:
            raise ValueError("The package is not in the synthetic game.")
        return self.documents[("names", package)]


def _blueprint(mesh=MESH, **template):
    return [
        dict(Type="BlueprintGeneratedClass", Name="BP_Prop_C", Properties={}),
        dict(Type="SCS_Node", Name="Node", Properties=dict(
            InternalVariableName="Mesh", ComponentClass=dict(ObjectName="Class'SkeletalMeshComponent'"), ParentComponentOrVariableName="DefaultSceneRoot")),
        dict(Type="SkeletalMeshComponent", Name="Mesh_GEN_VARIABLE", Properties=dict(SkeletalMesh=dict(ObjectPath=_path(mesh)), **template)),
        dict(Type="SceneComponent", Name="DefaultSceneRoot_GEN_VARIABLE", Properties=None),
    ]


def test_blueprint_needs_one_plain_visible_mesh_component(tmp_path):
    anim = "/Game/Synthetic/Prop/Abp.0"
    good = _blueprint(AnimClass=dict(ObjectPath=anim), OverrideMaterials=[dict(ObjectPath="/Game/Synthetic/Prop/Skin.0"), None])
    good.append(dict(Type="BP_Prop_C", Name="Default__BP_Prop_C", Properties=dict(
        WeaponSkillMontageMap=[dict(Key="Show", Value=dict(ObjectPath="/Game/Synthetic/Prop/Show.0"))])))
    single = "/Game/Synthetic/Prop/Played.0"
    documents = {BLUEPRINT: good,
                 "Client/Content/Synthetic/Prop/Moved": _blueprint(RelativeLocation=dict(X=5, Y=0, Z=0)),
                 "Client/Content/Synthetic/Prop/Hidden": _blueprint(bVisible=False),
                 "Client/Content/Synthetic/Prop/Two": _blueprint() + [dict(Type="SCS_Node", Name="Other", Properties=dict(
                     InternalVariableName="Second", ComponentClass=dict(ObjectName="Class'SkeletalMeshComponent'")))],
                 "Client/Content/Synthetic/Prop/Single": _blueprint(AnimClass=dict(ObjectPath=anim), AnimationMode="EAnimationMode::AnimationSingleNode",
                                                                    AnimationData=dict(AnimToPlay=dict(ObjectPath=single))),
                 "Client/Content/Synthetic/Prop/Offset": _blueprint(AnimationMode="EAnimationMode::AnimationSingleNode", AnimationData=dict(
                     AnimToPlay=dict(ObjectPath=single), SavedPosition=0.5)),
                 "Client/Content/Synthetic/Prop/Custom": _blueprint(AnimationMode="EAnimationMode::AnimationCustomMode"),
                 "Client/Content/Synthetic/Prop/Child": [dict(Type="BlueprintGeneratedClass", Name="Child_C", Super=dict(ObjectPath=_path(BLUEPRINT)),
                                                             Properties={})]}
    client, cache = _Client(tmp_path, documents), {}

    found = nte_props.blueprint(client, BLUEPRINT, cache, threading.Event())

    assert found == dict(mesh=MESH, static=False, anim_class="Client/Content/Synthetic/Prop/Abp", montages={"Show": "Client/Content/Synthetic/Prop/Show"},
                         overrides=["Client/Content/Synthetic/Prop/Skin", ""], tags=[], sockets={}, equippable=False, single_node=None, hidden=False)
    assert nte_props.blueprint(client, "Client/Content/Synthetic/Prop/Single", cache, threading.Event())["single_node"] == "Client/Content/Synthetic/Prop/Played"
    # A class row names its parent under Super; the parent's mesh component is found through it.
    assert nte_props.blueprint(client, "Client/Content/Synthetic/Prop/Child", cache, threading.Event())["mesh"] == MESH
    for name, reason in (("Moved", "offset"), ("Hidden", "hidden"), ("Two", "exactly one"), ("Missing", "could not be read"),
                         ("Offset", "normal speed"), ("Custom", "animation mode")):
        with pytest.raises(ValueError, match=reason):
            nte_props.blueprint(client, f"Client/Content/Synthetic/Prop/{name}", cache, threading.Event())


def _montage(skeleton=PROP_SKELETON, section_start=0.0, rate=1.0, segments=1):
    segment = {"AnimReference": dict(ObjectPath="/Game/Synthetic/Prop/Seq.0"), "AnimPlayRate": rate, "StartPos": 0.0}
    return [dict(Type="AnimMontage", Properties=dict(
        Skeleton=dict(ObjectPath=_path(skeleton)), SequenceLength=3.0,
        SlotAnimTracks=[dict(AnimTrack=dict(AnimSegments=[segment] * segments))],
        CompositeSections=[dict(SectionName="Start", LinkValue=section_start)]))]


def _player(*nodes):
    graph = {name: {} for name in nodes}
    graph.setdefault("AnimGraphNode_SequencePlayer", {})
    graph["AnimGraphNode_SequencePlayer"] = dict(Sequence=dict(ObjectPath="/Game/Synthetic/Prop/Only.0"))
    return [dict(Type="Abp_C", Name="Default__Abp_C", Properties=graph)]


def test_prop_animation_is_chosen_only_with_evidence(tmp_path):
    base = "Client/Content/Synthetic/Prop/"
    documents = {base + "Show": _montage(), base + "Other": _montage(skeleton=SKELETON), base + "Late": _montage(section_start=1.0),
                 base + "Fast": _montage(rate=2.0), base + "Two": _montage(segments=2),
                 base + "Single": _player("AnimGraphNode_Root", "AnimGraphNode_SequencePlayer", "AnimGraphNode_Slot"),
                 base + "Blend": _player("AnimGraphNode_Root", "AnimGraphNode_SequencePlayer", "AnimGraphNode_Blend")}
    client, cache = _Client(tmp_path, documents), {}

    def choose(bones=3, anim="", montages=None, single=None, **spawn):
        single_node = None if single is None else (base + single if single else "")
        part = dict(mesh=MESH, anim_class=base + anim if anim else "", montages={key: base + name for key, name in (montages or {}).items()},
                    single_node=single_node)
        fields = dict(montage="", tag=None, section=None)
        fields.update(spawn)
        return nte_props._animation(client, fields, part, PROP_SKELETON, bones, cache, threading.Event())

    # The notify's own montage, or the blueprint's montage for the notify's tag, played from its first section.
    assert choose(montage=base + "Show", section="Start") == (base + "Seq", 3.0)
    assert choose(montages={"Tag": "Show"}, tag="Tag") == (base + "Seq", 3.0)
    # A montage for another skeleton cannot play: the animation blueprint decides, else a one-bone mesh is still.
    assert choose(montages={"Tag": "Other"}, tag="Tag", anim="Single") == (base + "Only", float("inf"))
    assert choose(bones=1, montages={"Tag": "Other"}, tag="Tag") is None
    # A single-node component plays its own sequence and ignores the animation Blueprint, even an unsupported one.
    assert choose(anim="Blend", single="Played") == (base + "Played", float("inf"))
    assert choose(bones=1, single="") is None
    for kwargs, reason in (
            (dict(single=""), "several bones"),
            (dict(montage=base + "Other"), "another skeleton"),
            (dict(montage=base + "Late", section="Start"), "section"),
            (dict(montage=base + "Fast"), "plain segment"),
            (dict(montage=base + "Two"), "plain segment"),
            (dict(montages={"Tag": "Show"}, tag="Different"), "does not select"),
            (dict(anim="Blend"), "single sequence player"),
            (dict(), "several bones")):
        with pytest.raises(ValueError, match=reason):
            choose(**kwargs)


def test_spawned_props_follow_their_socket_for_the_notify_window(tmp_path, monkeypatch):
    rig = dict(bones=[dict(name="Root", parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1]),
                      dict(name="Hand", parent=0, translation=[0, 0, 10], rotation=[0, 0, 0, 1], scale=[1, 1, 1])])
    socket = dict(Type="SkeletalMeshSocket", Properties=dict(SocketName="HandSocket", BoneName="Hand", RelativeLocation=dict(X=1, Y=2, Z=3)))
    other = dict(socket, Properties=dict(socket["Properties"], SocketName="Other", RelativeLocation=dict(X=5, Y=2, Z=3)))
    documents = {SKELETON: [socket, other], BLUEPRINT: _blueprint()}
    # The prop mesh is one bone, so geometry reading is replaced by a synthetic section.
    native = dict(bones=[dict(name="PropRoot", parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1])], sections=[(0, 3)])
    anchors = []

    def parts(client, package, anchor):
        anchors.append(np.array(anchor))
        return native, [], [("Client/Content/Synthetic/Prop/Material", (anchor.tobytes(), 3, 3))]

    monkeypatch.setattr(nte_props, "mesh_parts", parts)
    monkeypatch.setattr(nte_props, "_attach_textures", lambda client, library, props, cancel: [entry.update(textures={}) for entry, _ in props])

    def spawn(**fields):
        return dict(dict(unreadable=False, unverified=[], blueprint=BLUEPRINT, socket="HandSocket", offset=None, tag=None, montage="", section=None,
                         start=0.0, end=2.0, end_destroy=True, span_life=20.0), **fields)

    clip_spawns = {
        "clip-a": (4.0, [spawn(), spawn(socket="Other"), spawn(start=3.0, end=3.5), spawn(socket="Nowhere")]),
        "clip-b": (4.0, [spawn(end_destroy=None, span_life=0.0)]),
        "clip-c": (4.0, [spawn(source="montage", rate=1.0), spawn(source="clip", start=0.01, end=1.99)]),
        # Another use of the same mesh at the same placement (here a held weapon pose) joins the same props.
        "clip-d": (4.0, [spawn(pose="rest", start=1.0, end=4.0)]),
        # Not attached: while the socket holds still the prop is the attached one, settings it does not model are reported;
        # where the socket moves the prop stays where it spawned, placed for that clip without a socket.
        "clip-e": (4.0, [spawn(attach=False, unverified=["SomethingNew"])]),
        "clip-f": (4.0, [spawn(attach=False), spawn(attach=False, start=2.5, end=3.0)]),
    }

    class Poses:
        def __init__(self, library, rig):
            pass

        def socket(self, clip, bone, start, end):
            world = np.eye(4)
            world[:3, 3] = [0, 0, 10] if clip != "clip-f" else [7 + start, 0, 10]
            return world, clip != "clip-f"

    monkeypatch.setattr(nte_props, "ClipPoses", Poses)
    library = tmp_path / "library"
    library.mkdir()

    entries, skipped = nte_props.extract(_Client(tmp_path, documents), rig, SKELETON, clip_spawns, library, threading.Event())

    # One prop per simultaneous instance: clip-a's two windows and clip-c's agreeing pair of windows (counted once).
    # clip-d's own use resolves apart but shares the mesh and placement, so it rides on the first prop.
    assert len(entries) == 5 and len({entry["id"] for entry in entries}) == 5
    # Two sockets on the same bone retain separate placements even at identical times.
    assert any(np.allclose(anchor[:3, 3], [5, -2, 13]) for anchor in anchors)
    first, other_socket, second, loose, later = sorted(entries, key=lambda entry: (entry["socket"] is None, -len(entry["tracks"]),
                                                                    next(iter(entry["tracks"].values()))["start"]))
    assert other_socket["socket"] == 1 and other_socket["tracks"]["clip-a"]["start"] == 0
    assert first["socket"] == 1 and first["bone_count"] == 1
    assert {clip: (track["start"], track["end"]) for clip, track in first["tracks"].items()} == {
        "clip-a": (0.0, 2.0), "clip-c": (0.0, 2.0), "clip-d": (1.0, 4.0), "clip-e": (0.0, 2.0)}
    assert first["unverified_settings"] == ["SomethingNew"] and "unverified_settings" not in second
    assert loose["socket"] is None and list(loose["tracks"]) == ["clip-f"] and later["socket"] is None
    # Each unattached prop is placed at the socket's clip pose at its own spawn (here moved 7 + start along X) plus the
    # socket offset.
    assert any(np.allclose(anchor[:3, 3], [8, -2, 13]) for anchor in anchors)
    assert any(np.allclose(anchor[:3, 3], [10.5, -2, 13]) for anchor in anchors)
    assert {clip: (track["start"], track["end"]) for clip, track in second["tracks"].items()} == {"clip-a": (3.0, 3.5)}
    # The prop sits at the socket's rest world: the Hand bone plus the socket's relative offset (Y mirrored).
    assert np.allclose(anchors[0][:3, 3], [1, -2, 13])
    assert {item["reason"] for item in skipped} == {
        "The socket is neither a skeleton socket nor a unique bone of the verified rig.",
        "The prop is not destroyed when its notify ends, so its lifetime is unreadable."}
    assert all(item["kind"] == "spawn" for item in skipped)
    assert all((library / entry["file"]).is_file() for entry in entries)


def test_nte_layout_enables_spawn_props_only_for_nte():
    assert nte_layout.LAYOUT.spawn_props and not wuwa_layout.LAYOUT.spawn_props


def test_socket_samples_require_aligned_times_and_bound_pose_work(tmp_path):
    rig = dict(bones=[dict(name="Root", parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1])])
    body = np.zeros((301, 1, 7), dtype="<f4")
    body[..., 6] = 1
    body[:, 0, 0] = np.arange(301)
    (tmp_path / "clip.bin").write_bytes(body.tobytes())
    (tmp_path / "clip.json").write_text(json.dumps(dict(layout="frame-major-tq-f32le", frame_count=301,
                                                         bone_count=1, duration=3, data_file="clip.bin")))
    poses = nte_props.ClipPoses(tmp_path, rig)
    samples, sockets = poses.socket_samples("clip", 0, 0, 3, 301, 3)
    assert len(samples) == 128 and samples[0] == 0 and samples[-1] == 300
    np.testing.assert_allclose(sockets[:, 0, 3], samples)
    with pytest.raises(ValueError, match="align"):
        poses.socket_samples("clip", 0, 0.005, 1, 101, 1)


@pytest.mark.parametrize("component", [False, True])
def test_animated_spawn_uses_proven_space_and_preserves_window(tmp_path, monkeypatch, component):
    identity = [0, 0, 0, 1]
    rig = dict(bones=[dict(name="Root", parent=-1, translation=[0, 0, 0], rotation=identity, scale=[1, 1, 1]),
                      dict(name="Hand", parent=0, translation=[10, 0, 0], rotation=identity, scale=[1, 1, 1])])
    bones = [dict(name="Prop", parent=-1, translation=[0, 0, 0], rotation=identity, scale=[1, 1, 1])]
    body = np.zeros((3, 2, 7), dtype="<f4")
    body[..., 6] = 1
    body[:, 1, 0] = [10, 15, 20]
    (tmp_path / "clip.bin").write_bytes(body.tobytes())
    (tmp_path / "clip.json").write_text(json.dumps(dict(layout="frame-major-tq-f32le", frame_count=3,
                                                         bone_count=2, duration=1, data_file="clip.bin")))
    prop = np.zeros((3, 1, 10), dtype="<f4")
    prop[..., 6:] = 1
    if component:
        prop[:, 0, :3] = [[10, 2, 0], [15, 2, 0], [20, 2, 0]]
    local = np.eye(4)
    local[1, 3] = 2
    anchors = []
    monkeypatch.setattr(nte_props, "socket_table", lambda *args: {"handsocket": [("Hand", local)]})
    monkeypatch.setattr(nte_props, "blueprint", lambda *args: dict(mesh=MESH, static=False, overrides=[]))
    def mesh_parts(client, mesh, anchor):
        anchors.append(anchor.copy())
        return dict(bones=bones), [], [(None, (b"geometry", 3, 3))]
    monkeypatch.setattr(nte_props, "mesh_parts", mesh_parts)
    monkeypatch.setattr(nte_props, "_materials", lambda native, exports, parts, overrides: parts)
    monkeypatch.setattr(nte_props, "_animation", lambda *args: ("sequence", float("inf")))
    monkeypatch.setattr(nte_props, "rest_only", lambda *args: False)
    monkeypatch.setattr(nte_props, "sequence_items", lambda *args: {"sequence": {}})
    monkeypatch.setattr(nte_props, "differs", lambda *args: False)
    monkeypatch.setattr(nte_props, "prepare", lambda *args: (3, prop.tobytes(), 1.0))
    monkeypatch.setattr(nte_props, "_attach_textures", lambda *args: None)
    spawn = dict(unreadable=False, blueprint=BLUEPRINT, socket="HandSocket", offset=None, tag=None, montage="",
                 section=None, start=0.0, end=1.0, end_destroy=True, span_life=0.0)
    entries, skipped = nte_props.extract(None, rig, SKELETON, {"clip": (1.0, [spawn])}, tmp_path, threading.Event())
    assert not skipped and len(entries) == 1
    entry = entries[0]
    assert entry["socket"] == (None if component else 1)
    assert (entry["tracks"]["clip"]["start"], entry["tracks"]["clip"]["end"]) == (0, 1)
    track = np.frombuffer((tmp_path / entry["tracks"]["clip"]["file"]).read_bytes(), "<f4").reshape(3, 1, 7)
    np.testing.assert_allclose(track[:, 0, :3], prop[:, 0, :3], atol=1e-5)
    np.testing.assert_allclose(anchors[-1][:3, 3], [0, 0, 0] if component else [10, 2, 0])


def test_blueprint_material_overrides_replace_the_mesh_materials_by_slot():
    exports = [dict(Type="SkeletalMesh", LODModels=[dict(Sections=[dict(BaseIndex=0, MaterialIndex=1), dict(BaseIndex=3, MaterialIndex=0)])])]
    native = dict(sections=[(0, 3), (3, 3), (6, 0)])
    parts = [("Mesh/A", b"a"), ("Mesh/B", b"b")]

    assert nte_props._materials(native, exports, parts, ["Override/Zero", ""]) == [("Mesh/A", b"a"), ("Override/Zero", b"b")]
    assert nte_props._materials(native, exports, parts, ["", "Override/One"]) == [("Override/One", b"a"), ("Mesh/B", b"b")]
    # Parts that do not line up with the exported sections keep the mesh's own materials.
    assert nte_props._materials(dict(sections=[(0, 3)]), exports, parts, ["Override/Zero"]) == parts


def _string(text):
    data = text.encode()
    return struct.pack("<i", len(data)) + data


def _attributes(items):
    return struct.pack("<i", len(items)) + b"".join(_string(name) + struct.pack("<i", len(data)) + data for name, data in items.items())


def _static_mesh_file(path, skin=False):
    level = dict(
        VERTICES=struct.pack("<i9f", 3, 0, 0, 0, 1, 0, 0, 0, 1, 0),
        NORMALS=struct.pack("<i", 3) + b"".join(struct.pack("<4f", 1, 0, 0, 1) for _ in range(3)),
        INDICES=struct.pack("<i3i", 3, 0, 1, 2),
        TEXCOORDS=struct.pack("<i", 1) + _string("UV0") + struct.pack("<i6f", 3, 0, 0, 1, 0, 0, 1),
        MATERIALS=struct.pack("<i", 1) + _string("M") + _string("M") + struct.pack("<ii", 0, 1))
    if skin:
        level["WEIGHTS"] = struct.pack("<i", 0)
    lods = struct.pack("<i", 1) + _string("LOD0") + _attributes(level)
    path.write_bytes(b"UEFORMAT" + _string("UEMODEL") + b"\x0a" + _string("Mesh") + _string(MESH) + b"\x00" + _attributes(dict(LODS=lods)))


def test_static_prop_meshes_are_still_single_bone_props_with_their_own_materials(tmp_path):
    static = "Client/Content/Synthetic/Prop/Static_Prop"
    component = [
        dict(Type="SCS_Node", Name="Node", Properties=dict(
            InternalVariableName="Mesh", ComponentClass=dict(ObjectName="Class'StaticMeshComponent'"), ParentComponentOrVariableName="DefaultSceneRoot")),
        dict(Type="StaticMeshComponent", Name="Mesh_GEN_VARIABLE", Properties=dict(StaticMesh=dict(ObjectPath=_path(MESH)))),
        dict(Type="SceneComponent", Name="DefaultSceneRoot_GEN_VARIABLE", Properties=None)]
    mesh = [dict(Type="StaticMesh", Name="Mesh", Properties=dict(StaticMaterials=[
        dict(MaterialInterface=dict(ObjectPath="/Game/Synthetic/Prop/Material.0"))]),
        RenderData=dict(LODs=[dict(Sections=[dict(MaterialIndex=0, FirstIndex=0, NumTriangles=1)])]))]

    class Client(_Client):
        def export(self, kind, package, folder, format=None):
            if kind != "mesh":
                return super().export(kind, package, folder)
            folder.mkdir(parents=True, exist_ok=True)
            _static_mesh_file(folder / "mesh.uemodel", skin=self.skin)
            return [folder / "mesh.uemodel"]

    client = Client(tmp_path, {static: component, MESH: mesh})
    client.skin = False

    assert nte_props.blueprint(client, static, {}, threading.Event())["static"] is True
    native, _exports, parts = nte_props.static_parts(client, MESH, np.eye(4))

    assert [bone["name"] for bone in native["bones"]] == ["Root"] and native["weights"] == [[(0, 255)]] * 3
    assert [material for material, _geometry in parts] == ["Client/Content/Synthetic/Prop/Material"]
    assert nte_props._materials(native, _exports, parts, ["Client/Content/Synthetic/Prop/Override"])[0][0] == "Client/Content/Synthetic/Prop/Override"
    # A mesh that carries skin data is not a static mesh.
    client.skin = True
    with pytest.raises(ValueError, match="no skeleton or skin"):
        nte_props.static_parts(client, MESH, np.eye(4))


CHARACTER = "Client/Content/Synthetic/Characters/001_hero"
OWNER = "Client/Content/Blueprints/Character/Player/player_001_hero"
WEAPON_BLUEPRINT = "Client/Content/Blueprints/Weapon/Player/Weapon_Player_Hero_2"
WEAPON_MESH = CHARACTER + "/Weapon_Hero/Weapon_Mesh"
WEAPON_SKELETON = CHARACTER + "/Weapon_Hero/Weapon_Skeleton"
WEAPON_ANIM = CHARACTER + "/Weapon_Hero/Weapon_Abp"
WEAPON_MONTAGE = CHARACTER + "/Weapon_Hero/animation/Weapon_Montage"
WEAPON_SEQUENCE = CHARACTER + "/Weapon_Hero/animation/Weapon_Swing"


def _weapon_documents(mesh_path=None):
    """A dual weapon (one mesh in each hand, on its own socket) the character Blueprint references, its animation
    Blueprint, a weapon montage for the right piece and a weapon mesh."""
    blueprint = _blueprint(mesh=mesh_path or WEAPON_MESH, AnimClass=dict(ObjectPath=_path(WEAPON_ANIM)), ComponentTags=["Hand_R"])
    blueprint += [
        dict(Type="SCS_Node", Name="Left", Properties=dict(InternalVariableName="Left", ComponentClass=dict(ObjectName="Class'SkeletalMeshComponent'"),
                                                           ParentComponentOrVariableName="DefaultSceneRoot")),
        dict(Type="SkeletalMeshComponent", Name="Left_GEN_VARIABLE", Properties=dict(
            SkeletalMesh=dict(ObjectPath=_path(mesh_path or WEAPON_MESH)), AnimClass=dict(ObjectPath=_path(WEAPON_ANIM)), ComponentTags=["Hand_L"])),
        dict(Type="Weapon_Player_Hero_2_C", Name="Default__Weapon_Player_Hero_2_C", Properties=dict(
            ParentSocketMap=[dict(Key="Hand_R", Value="HandSocket"), dict(Key="Hand_L", Value="LeftSocket")],
            WeaponSkillMontageMap=[dict(Key="Hand_R", Value=dict(ObjectPath=_path(WEAPON_MONTAGE)))]))]
    segment = {"AnimReference": dict(ObjectPath=_path(WEAPON_SEQUENCE)), "StartPos": 1.0, "AnimStartTime": 0.0, "AnimPlayRate": 1.0, "LoopingCount": 1}
    montage = [dict(Type="AnimMontage", Properties=dict(
        CompositeSections=[dict(SectionName="Swing", LinkValue=1.0, SegmentLength=1.5, LinkMethod=ABSOLUTE,
                                LinkedSequence=dict(ObjectPath=_path(WEAPON_SEQUENCE)))],
        SlotAnimTracks=[dict(AnimTrack=dict(AnimSegments=[segment]))]))]
    anim = [dict(Type="AnimBlueprintGeneratedClass", Name="Abp_C", Properties=dict(TargetSkeleton=dict(ObjectPath=_path(WEAPON_SKELETON))))]
    mesh = [dict(Type="SkeletalMesh", Properties=dict(Skeleton=dict(ObjectPath=_path(WEAPON_SKELETON))))]
    # The character Blueprint's defaults do not parse; its name table keeps the weapon's soft class reference, the
    # package path without the FName number ``_2`` that the class name keeps.
    names = ["/Game/Blueprints/Weapon/Player/Weapon_Player_Hero", "Weapon_Player_Hero_2_C", "/Script/Engine", "Default__player_001_hero_C"]
    return {WEAPON_BLUEPRINT: blueprint, WEAPON_ANIM: anim, WEAPON_MONTAGE: montage, WEAPON_MESH: mesh, ("names", OWNER): names}


@pytest.mark.parametrize("names, expected", [
    (["/Game/Blueprints/Weapon/Player/Weapon_Player_Hero_001", "Weapon_Player_Hero_001_C"], "Weapon_Player_Hero_001"),
    (["/Game/Blueprints/Weapon/Player/Weapon_Player_Hero", "Weapon_Player_Hero_2_C"], "Weapon_Player_Hero_2"),
    # A class whose package path is absent, or under another folder, is not the weapon; two weapons are ambiguous.
    (["Weapon_Player_Hero_C"], ""),
    (["/Game/Blueprints/Weapon/Player/Fashion/Weapon_Player_Hero", "Weapon_Player_Hero_C"], ""),
    (["/Game/Blueprints/Weapon/Player/A", "A_C", "/Game/Blueprints/Weapon/Player/B", "B_C"], ""),
])
def test_the_weapon_is_the_one_weapon_class_the_character_blueprint_names(names, expected):
    assert nte_props.weapon_package(names) == (nte_props.WEAPON_FOLDER + expected if expected else "")


def _fact(start, end, hides=(), plays=None, holds=(), **fields):
    return dict(dict(hides=list(hides), holds=list(holds), shows=[], reveals=[], plays=plays, start=start, end=end, blocked=[], unverified=[], unreadable=False),
                **fields)


def test_weapon_notifies_read_hide_windows_and_played_sections():
    hidden = [dict(Key="Hand_R", Value=True), dict(Key="Other", Value=True), dict(Key="Never", Value=True),
              dict(Key="Shown", Value=False), dict(Key="Kept", Value=False)]
    restored = [dict(Key="Hand_R", Value=False), dict(Key="Other", Value=False), dict(Key="Shown", Value=True)]
    rows = [dict(Type=pipeline.WEAPON_NOTIFY, Name="A", Properties=dict(bHideWeapon=True)),
            dict(Type=pipeline.WEAPON_NOTIFY, Name="B", Properties=dict(BeginMeshHiddenMap=hidden, EndMeshHiddenMap=restored)),
            dict(Type=pipeline.WEAPON_NOTIFY, Name="C", Properties=dict(PlayAnimWeaponTag="Hand_R", PlaySectionName="Swing", bEndStopWeaponMontage=True)),
            dict(Type=pipeline.WEAPON_NOTIFY, Name="D", Properties=dict(SomethingNew=1)),
            dict(Type=pipeline.WEAPON_NOTIFY, Name="E", Properties=None),
            dict(Type=pipeline.WEAPON_NOTIFY, Name="F", Properties=dict(WeaponSocketName="ElsewhereSocket"))]
    names = ["A", "B", "C", "D", "E", "F"]
    sequence = _sequence(*[dict(_notify(name, start=index, end=index + 1), NotifyStateClass=dict(ObjectName=f"{pipeline.WEAPON_NOTIFY}'Clip:{name}'"))
                           for index, name in enumerate(names)])

    first, second, third, fourth, fifth, sixth = pipeline.weapon_notifies(sequence, [sequence, *rows])

    assert (first["hides"], first["start"], first["end"]) == (["*"], 0.0, 1.0)
    # A hidden-map entry the end map shows again is a hide window; one it does not stays hidden from the start on.
    assert second["hides"] == ["Hand_R", "Other"] and second["holds"] == ["Never"] and not second["unverified"]
    # The reverse: an entry shown for the window (hidden again at its end), or shown from its start on.
    assert second["shows"] == ["Shown"] and second["reveals"] == ["Kept"]
    assert third["plays"] == ("Hand_R", "Swing") and not third["hides"] and not third["unverified"]
    # An unknown setting is only reported; one known to move the weapon elsewhere blocks.
    assert fourth["unverified"] == ["SomethingNew"] and not fourth["blocked"] and fifth["unreadable"]
    assert sixth["blocked"] == ["WeaponSocketName"] and sixth["unverified"] == []


def test_weapon_montages_map_to_clips_by_their_segments():
    segment = {"AnimReference": dict(ObjectPath="/Game/Synthetic/Clip.0")}
    montage = dict(Type="AnimMontage", Properties=dict(SlotAnimTracks=[dict(AnimTrack=dict(AnimSegments=[segment, segment]))]))

    assert pipeline.montage_clips(montage, {"Client/Content/Synthetic/Clip": ("clip", 4.0)}) == ["clip"]
    assert pipeline.montage_clips(montage, {}) == []


def test_weapon_is_held_only_in_clips_with_weapon_notifies_except_where_hidden(tmp_path):
    client, cache, cancel = _Client(tmp_path, _weapon_documents()), {}, threading.Event()

    package, pieces = nte_props.equipped_weapon(client, CHARACTER, cache, cancel)
    assert package == WEAPON_BLUEPRINT
    assert [(piece["tag"], piece["socket"], piece["mesh"], piece["montage"]) for piece in pieces] == [
        ("Hand_L", "LeftSocket", WEAPON_MESH, ""), ("Hand_R", "HandSocket", WEAPON_MESH, WEAPON_MONTAGE)]
    assert nte_props.montage_section(client, WEAPON_MONTAGE, "Swing", cache, cancel) == (WEAPON_SEQUENCE, 1.5)

    facts = {
        "plain": (4.0, []),
        "elsewhere": (4.0, [_fact(0.0, 1.0, hides=["Other"])]),
        "hidden": (6.0, [_fact(2.0, 3.0, hides=["*"]), _fact(2.5, 3.5, hides=["Hand_R"]), _fact(0.0, 9.0, hides=["Other"])]),
        "swing": (6.0, [_fact(1.0, 5.0, plays=("Hand_R", "Swing")), _fact(1.0, 5.0, plays=("Hand_R", "Swing"), source="montage")]),
        "other": (6.0, [_fact(1.0, 5.0, plays=("Other", "Swing"))]),
        "unreadable": (6.0, [_fact(None, None)]),
        "section": (6.0, [_fact(1.0, 2.0, plays=("Hand_R", "Missing"))]),
        "rate": (6.0, [_fact(1.0, 2.0, plays=("Hand_R", "Swing"), rate=2.0)]),
        # Left hidden from 2.0 on and never shown again: fine when the window reaches the clip end, else unreadable.
        "held": (6.0, [_fact(2.0, 6.0, holds=["Hand_L"])]),
        "early": (6.0, [_fact(2.0, 4.0, holds=["Hand_L"])]),
    }
    spawns, refused = nte_props.weapon_spawns(client, CHARACTER, facts, [("Client/Content/Synthetic/Combo", ["blocked"])], cache, cancel)

    def windows(clip, socket):
        return sorted((spawn["start"], spawn["end"], spawn["pose"] if spawn["pose"] == "rest" else spawn["pose"][1])
                      for spawn in spawns[clip] if spawn["socket"] == socket)

    # No weapon notify for this weapon, no weapon: nothing else says it is drawn.
    assert not {"plain", "elsewhere", "other"} & set(spawns)
    # A notify for either hand draws the whole weapon; each piece hides only for its own tag (or every weapon).
    assert windows("hidden", "HandSocket") == [(0.0, 2.0, "rest"), (3.5, 6.0, "rest")]
    assert windows("hidden", "LeftSocket") == [(0.0, 2.0, "rest"), (3.0, 6.0, "rest")]
    # The played section animates its own piece for the section's length (here less than the notify); the rest is at rest.
    assert windows("swing", "HandSocket") == [(0.0, 1.0, "rest"), (1.0, 2.5, WEAPON_SEQUENCE), (2.5, 6.0, "rest")]
    assert windows("swing", "LeftSocket") == [(0.0, 6.0, "rest")]
    assert windows("held", "LeftSocket") == [(0.0, 2.0, "rest")] and windows("held", "HandSocket") == [(0.0, 6.0, "rest")]
    assert {spawn["mesh"] for held in spawns.values() for spawn in held} == {WEAPON_MESH}
    assert all(spawn["part"]["mesh"] == WEAPON_MESH for held in spawns.values() for spawn in held)
    expected = {"unreadable": "unreadable or untimed", "section": "no unique section", "rate": "another rate", "blocked": "plays this clip among others",
                "early": "without showing it again"}
    assert {clip: next(text for text in expected.values() if text in reason) for _source, clip, reason in refused} == expected
    assert len(refused) == 5


def test_a_weapon_piece_hidden_by_default_shows_only_where_a_notify_shows_it(tmp_path):
    documents = _weapon_documents()
    left = next(row for row in documents[WEAPON_BLUEPRINT] if row["Name"] == "Left_GEN_VARIABLE")
    left["Properties"]["bHiddenInGame"] = True
    client, cache, cancel = _Client(tmp_path, documents), {}, threading.Event()
    assert [piece["hidden"] for piece in nte_props.equipped_weapon(client, CHARACTER, cache, cancel)[1]] == [True, False]

    facts = {
        "shown": (6.0, [_fact(1.0, 3.0, shows=["Hand_L"])]),
        "revealed": (6.0, [_fact(1.0, 6.0, reveals=["Hand_L"])]),
        "early": (6.0, [_fact(1.0, 3.0, reveals=["Hand_L"])]),
        "right": (6.0, [_fact(0.0, 1.0, hides=["Hand_R"])]),
    }
    spawns, refused = nte_props.weapon_spawns(client, CHARACTER, facts, [], cache, cancel)

    def windows(clip, socket):
        return sorted((spawn["start"], spawn["end"]) for spawn in spawns.get(clip, []) if spawn["socket"] == socket)

    # The hidden piece shows inside its show windows (a lasting one reaches the clip end); the visible one is held throughout.
    assert windows("shown", "LeftSocket") == [(1.0, 3.0)] and windows("shown", "HandSocket") == [(0.0, 6.0)]
    assert windows("revealed", "LeftSocket") == [(1.0, 6.0)]
    # Without a notify that shows it, the hidden piece stays hidden while the other is drawn.
    assert windows("right", "LeftSocket") == [] and windows("right", "HandSocket") == [(1.0, 6.0)]
    assert [(clip, reason) for _source, clip, reason in refused] == [
        ("early", "A weapon notify shows a hidden weapon piece without hiding it again before the clip ends.")]


def test_weapon_mesh_outside_the_character_folder_needs_a_unique_one_on_its_skeleton(tmp_path):
    outside = "Client/Content/Synthetic/Other/Weapon_Mesh"
    documents = _weapon_documents(mesh_path=outside)

    class Client(_Client):
        def search(self, query, kind, folder, recursive=True):
            assert kind == "SkeletalMesh" and folder == CHARACTER
            return self.found

    client, cancel = Client(tmp_path, documents), threading.Event()
    client.found = [WEAPON_MESH, CHARACTER + "/Body_Skin"]
    documents[CHARACTER + "/Body_Skin"] = [dict(Type="SkeletalMesh", Properties=dict(Skeleton=dict(ObjectPath=_path(CHARACTER + "/Body_Skeleton"))))]

    assert {piece["mesh"] for piece in nte_props.equipped_weapon(client, CHARACTER, {}, cancel)[1]} == {WEAPON_MESH}
    client.found = [WEAPON_MESH, CHARACTER + "/Weapon_Other"]
    documents[CHARACTER + "/Weapon_Other"] = documents[WEAPON_MESH]
    with pytest.raises(ValueError, match="not in the character's folder"):
        nte_props.equipped_weapon(client, CHARACTER, {}, cancel)
    # A component whose tag has no socket, or a character Blueprint that names no weapon, gives no weapon.
    documents[WEAPON_BLUEPRINT][-1]["Properties"]["ParentSocketMap"].pop()
    with pytest.raises(ValueError, match="exactly one socket"):
        nte_props.equipped_weapon(client, CHARACTER, {}, cancel)
    documents[("names", OWNER)] = ["/Script/Engine"]
    with pytest.raises(ValueError, match="one weapon blueprint"):
        nte_props.equipped_weapon(client, CHARACTER, {}, cancel)


def test_a_prop_sequence_holding_the_mesh_rest_pose_is_still(tmp_path):
    # The sequence's own Skeleton keeps another reference pose (the PSA header); the keys are what plays.
    reference = [dict(name="Root", parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1]),
                 dict(name="Fin", parent=0, translation=[0, 0, 6.5], rotation=[0, 0, 0, 1])]
    rest = [dict(name="root", parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1]),
            dict(name="Fin", parent=0, translation=[0, 1, 0], rotation=[0, 0, 0, 1], scale=[0.8, 0.8, 0.8])]
    held = [(0, 0, 0, 0, 0, 0, 1), (0, 1, 0, 0, 0, 0, 1)] * 3
    files = {
        "Held": psa(reference, held, scales=[(1, 1, 1), (0.8, 0.8, 0.8)] * 3),
        "Grows": psa(reference, held, scales=[(1, 1, 1), (1, 1, 1)] * 3),
        "Moves": psa(reference, held[:4] + [(0, 0, 0, 0, 0, 0, 1), (0, 2, 0, 0, 0, 0, 1)], scales=[(1, 1, 1), (0.8, 0.8, 0.8)] * 3),
        "Unscaled": psa(reference, held),
    }

    class Client:
        work = tmp_path / "work"

        def batch(self, kind, packages, directory, format=None):
            assert kind == "anim" and format == "psa"
            (package,) = packages
            if package not in files:
                return {package: dict(state="failed")}
            file = Path(directory) / f"{package}.psa"
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(files[package])
            return {package: dict(state="completed", rootFiles=[str(file)])}

    # Keys are absolute locals: only keys equal to the mesh's own rest (scale included) leave it as built.
    assert {name: nte_props.rest_only(Client(), name, rest) for name in (*files, "Missing")} == {
        "Held": True, "Grows": False, "Moves": False, "Unscaled": False, "Missing": False}


def test_a_prop_sequence_on_a_skeleton_listing_the_mesh_bones_in_another_order_plays_in_mesh_order(tmp_path, monkeypatch):
    mesh = [dict(name="Root", parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1]),
            dict(name="Left", parent=0, translation=[1, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1]),
            dict(name="Right", parent=0, translation=[2, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1])]
    # The Skeleton (and so the clip file and its track map) lists Right before Left.
    skeleton = [mesh[0], dict(mesh[2], parent=0), dict(mesh[1], parent=0)]
    data = psa(skeleton, [(0, 0, 0, 0, 0, 0, 1), (2, 0, 5, 0, 0, 0, 1), (1, 0, 0, 0, 0, 0, 1)] * 2)
    monkeypatch.setattr(wuwa_blueprint_props, "source_skeleton", lambda _client, _package: skeleton)

    class Client:
        work = tmp_path / "work"

        def batch(self, kind, packages, directory, format=None):
            file = Path(directory) / "Clip.psa"
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
            return {packages[0]: dict(state="completed", rootFiles=[str(file)])}

    item = dict(Properties=dict(SequenceLength=1.0, NumFrames=2, Skeleton=dict(ObjectPath="/Game/Synthetic/Skeleton.0"),
                                TrackToSkeletonMapTable=[dict(BoneTreeIndex=1)]))
    frames, binary = wuwa_blueprint_props.convert(Client(), "Client/Content/Synthetic/Clip", item, mesh, {})

    # Output rows follow the mesh: the keyed Right bone (file row 1) is row 2, Left keeps its rest.
    locals_ = np.frombuffer(binary, "<f4").reshape(frames, 3, 10)
    assert frames == 2 and np.allclose(locals_[:, 2, :3], [2, 0, 5]) and np.allclose(locals_[:, 1, :3], [1, 0, 0])
    # A track for a bone the mesh lacks cannot be placed.
    skeleton.append(dict(name="Extra", parent=0, translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1]))
    item["Properties"]["TrackToSkeletonMapTable"] = [dict(BoneTreeIndex=3)]
    with pytest.raises(ValueError, match="bone its mesh lacks"):
        wuwa_blueprint_props.convert(Client(), "Client/Content/Synthetic/Clip", item, mesh, {})
