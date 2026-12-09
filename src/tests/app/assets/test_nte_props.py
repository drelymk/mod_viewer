import json
import struct
import threading
from pathlib import Path

import numpy as np
import pytest

from app.assets.game_extract import nte_props, pipeline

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


def test_spawn_notifies_read_times_flags_and_unknown_settings():
    rows = [_state("A", SpanLife=6.0, MontageToPlay=dict(AssetPathName="/Game/Synthetic/Prop/Show.Show"), WeaponMeshTag="Show",
                   StartSection="Start", OffsetTransform=dict(Translation=dict(X=1)), bShowForkWeapon=True),
            dict(Type=KIND, Name="B", Properties=None)]
    sequence = _sequence(_notify("A", start=0.0, end=2.5, shift=-0.0001), _notify("B", method="EAnimLinkMethod::Proportional"))

    first, second = pipeline.spawn_notifies(sequence, [sequence, *rows])

    assert (first["blueprint"], first["socket"], first["start"], first["end"]) == (BLUEPRINT, "HandSocket", 0.0, 2.5)
    assert (first["span_life"], first["end_destroy"], first["montage"], first["tag"], first["section"]) == (
        6.0, True, "Client/Content/Synthetic/Prop/Show", "Show", "Start")
    assert first["extra"] == ["bShowForkWeapon"] and not first["unreadable"]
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
    multiple = dict(montage, Properties=dict(montage["Properties"], SlotAnimTracks=[dict(AnimTrack=dict(AnimSegments=[segment, segment]))]))
    assert pipeline.montage_notifies(multiple, [multiple, *sequence], clips, pipeline.spawn_notifies) is None


@pytest.mark.parametrize("changes, reason", [
    (dict(), None),
    (dict(unreadable=True), "could not be read"),
    (dict(extra=["bShowForkWeapon"]), "bShowForkWeapon"),
    (dict(rate=2.0), "another rate"),
    (dict(socket=None), "no readable blueprint"),
    (dict(start=None), "absolute seconds"),
    (dict(end_destroy=None), "not destroyed"),
    (dict(start=4.0, end=4.5), "empty"),
    (dict(span_life=1.0), "life span"),
    (dict(end=3.0, span_life=2.5), None),
])
def test_spawn_window_needs_proven_timing(changes, reason):
    spawn = dict(unreadable=False, extra=[], blueprint=BLUEPRINT, socket="HandSocket", start=0.5, end=9.0, end_destroy=True, span_life=None)
    spawn.update(changes)

    if reason is None:
        # The window ends with the notify or the clip, whichever comes first.
        assert nte_props._window(spawn, 4.0) == (spawn["start"], min(spawn["end"], 4.0))
    else:
        with pytest.raises(ValueError, match=reason):
            nte_props._window(spawn, 4.0)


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
    documents = {BLUEPRINT: good,
                 "Client/Content/Synthetic/Prop/Moved": _blueprint(RelativeLocation=dict(X=5, Y=0, Z=0)),
                 "Client/Content/Synthetic/Prop/Hidden": _blueprint(bVisible=False),
                 "Client/Content/Synthetic/Prop/Two": _blueprint() + [dict(Type="SCS_Node", Name="Other", Properties=dict(
                     InternalVariableName="Second", ComponentClass=dict(ObjectName="Class'SkeletalMeshComponent'")))]}
    client, cache = _Client(tmp_path, documents), {}

    found = nte_props.blueprint(client, BLUEPRINT, cache, threading.Event())

    assert found == dict(mesh=MESH, static=False, anim_class="Client/Content/Synthetic/Prop/Abp", montages={"Show": "Client/Content/Synthetic/Prop/Show"},
                         overrides=["Client/Content/Synthetic/Prop/Skin", ""], tags=[], sockets={}, equippable=False)
    for name, reason in (("Moved", "offset"), ("Hidden", "hidden"), ("Two", "exactly one"), ("Missing", "could not be read")):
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

    def choose(bones=3, anim="", montages=None, **spawn):
        part = dict(mesh=MESH, anim_class=base + anim if anim else "", montages={key: base + name for key, name in (montages or {}).items()})
        fields = dict(montage="", tag=None, section=None)
        fields.update(spawn)
        return nte_props._animation(client, fields, part, PROP_SKELETON, bones, cache, threading.Event())

    # The notify's own montage, or the blueprint's montage for the notify's tag, played from its first section.
    assert choose(montage=base + "Show", section="Start") == (base + "Seq", 3.0)
    assert choose(montages={"Tag": "Show"}, tag="Tag") == (base + "Seq", 3.0)
    # A montage for another skeleton cannot play: the animation blueprint decides, else a one-bone mesh is still.
    assert choose(montages={"Tag": "Other"}, tag="Tag", anim="Single") == (base + "Only", float("inf"))
    assert choose(bones=1, montages={"Tag": "Other"}, tag="Tag") is None
    for kwargs, reason in (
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
    documents = {SKELETON: [socket], BLUEPRINT: _blueprint()}
    # The prop mesh is one bone, so geometry reading is replaced by a synthetic section.
    native = dict(bones=[dict(name="PropRoot", parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1], scale=[1, 1, 1])], sections=[(0, 3)])
    anchors = []

    def parts(client, package, anchor):
        anchors.append(np.array(anchor))
        return native, [], [("Client/Content/Synthetic/Prop/Material", (b"geometry", 3, 3))]

    monkeypatch.setattr(nte_props, "mesh_parts", parts)
    monkeypatch.setattr(nte_props, "_attach_textures", lambda client, library, props, cancel: [entry.update(textures={}) for entry, _ in props])

    def spawn(**fields):
        return dict(dict(unreadable=False, extra=[], blueprint=BLUEPRINT, socket="HandSocket", offset=None, tag=None, montage="", section=None,
                         start=0.0, end=2.0, end_destroy=True, span_life=None), **fields)

    clip_spawns = {
        "clip-a": (4.0, [spawn(), spawn(start=3.0, end=3.5), spawn(socket="Nowhere")]),
        "clip-b": (4.0, [spawn(end_destroy=None)]),
        "clip-c": (4.0, [spawn(source="montage", rate=1.0), spawn(source="clip", start=0.01, end=1.99)]),
    }
    library = tmp_path / "library"
    library.mkdir()

    entries, skipped = nte_props.extract(_Client(tmp_path, documents), rig, SKELETON, clip_spawns, library, threading.Event())

    # One prop per simultaneous instance: clip-a's two windows and clip-c's agreeing pair of windows (counted once).
    assert len(entries) == 2 and len({entry["id"] for entry in entries}) == 2
    first, second = entries
    assert first["socket"] == 1 and first["bone_count"] == 1
    assert {clip: (track["start"], track["end"]) for clip, track in first["tracks"].items()} == {"clip-a": (0.0, 2.0), "clip-c": (0.0, 2.0)}
    assert {clip: (track["start"], track["end"]) for clip, track in second["tracks"].items()} == {"clip-a": (3.0, 3.5)}
    # The prop sits at the socket's rest world: the Hand bone plus the socket's relative offset (Y mirrored).
    assert np.allclose(anchors[0][:3, 3], [1, -2, 13])
    assert {item["reason"] for item in skipped} == {
        "The socket is neither a skeleton socket nor a unique bone of the verified rig.",
        "The prop is not destroyed when its notify ends, so its lifetime is unreadable."}
    assert all(item["kind"] == "spawn" for item in skipped)
    assert all((library / entry["file"]).is_file() for entry in entries)


def test_nte_layout_enables_spawn_props_only_for_nte():
    assert pipeline.NTE_LAYOUT.spawn_props and not pipeline.WUWA_LAYOUT.spawn_props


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
WEAPON_BLUEPRINT = "Client/Content/Blueprints/Weapon/Player/Weapon_Player_Hero"
WEAPON_MESH = CHARACTER + "/Weapon_Hero/Weapon_Mesh"
WEAPON_SKELETON = CHARACTER + "/Weapon_Hero/Weapon_Skeleton"
WEAPON_ANIM = CHARACTER + "/Weapon_Hero/Weapon_Abp"
WEAPON_MONTAGE = CHARACTER + "/Weapon_Hero/animation/Weapon_Montage"
WEAPON_SEQUENCE = CHARACTER + "/Weapon_Hero/animation/Weapon_Swing"


def _weapon_documents(mesh_path=None):
    """A weapon Blueprint held on a socket, its animation Blueprint, a weapon montage and a weapon mesh."""
    blueprint = _blueprint(mesh=mesh_path or WEAPON_MESH, AnimClass=dict(ObjectPath=_path(WEAPON_ANIM)), ComponentTags=["Hand_R"])
    blueprint.append(dict(Type="Weapon_Player_Hero_C", Name="Default__Weapon_Player_Hero_C", Properties=dict(
        ParentSocketMap=[dict(Key="Hand_R", Value="HandSocket")],
        UnEquipSocketMap=[dict(Key="Hand_R", Value=dict(UnequipSocket="Pelvis"))],
        WeaponSkillMontageMap=[dict(Key="Hand_R", Value=dict(ObjectPath=_path(WEAPON_MONTAGE)))])))
    segment = {"AnimReference": dict(ObjectPath=_path(WEAPON_SEQUENCE)), "StartPos": 1.0, "AnimStartTime": 0.0, "AnimPlayRate": 1.0, "LoopingCount": 1}
    montage = [dict(Type="AnimMontage", Properties=dict(
        CompositeSections=[dict(SectionName="Swing", LinkValue=1.0, SegmentLength=1.5, LinkMethod=ABSOLUTE,
                                LinkedSequence=dict(ObjectPath=_path(WEAPON_SEQUENCE)))],
        SlotAnimTracks=[dict(AnimTrack=dict(AnimSegments=[segment]))]))]
    anim = [dict(Type="AnimBlueprintGeneratedClass", Name="Abp_C", Properties=dict(TargetSkeleton=dict(ObjectPath=_path(WEAPON_SKELETON))))]
    mesh = [dict(Type="SkeletalMesh", Properties=dict(Skeleton=dict(ObjectPath=_path(WEAPON_SKELETON))))]
    return {WEAPON_BLUEPRINT: blueprint, WEAPON_ANIM: anim, WEAPON_MONTAGE: montage, WEAPON_MESH: mesh}


def _fact(start, end, hides=(), plays=None, **fields):
    return dict(dict(hides=list(hides), plays=plays, start=start, end=end, extra=[], unreadable=False), **fields)


def test_weapon_notifies_read_hide_windows_and_played_sections():
    hidden = [dict(Key="Hand_R", Value=True), dict(Key="Other", Value=True), dict(Key="Never", Value=True)]
    restored = [dict(Key="Hand_R", Value=False), dict(Key="Other", Value=False)]
    rows = [dict(Type=pipeline.WEAPON_NOTIFY, Name="A", Properties=dict(bHideWeapon=True)),
            dict(Type=pipeline.WEAPON_NOTIFY, Name="B", Properties=dict(BeginMeshHiddenMap=hidden, EndMeshHiddenMap=restored)),
            dict(Type=pipeline.WEAPON_NOTIFY, Name="C", Properties=dict(PlayAnimWeaponTag="Hand_R", PlaySectionName="Swing", bEndStopWeaponMontage=True)),
            dict(Type=pipeline.WEAPON_NOTIFY, Name="D", Properties=dict(SomethingNew=1)),
            dict(Type=pipeline.WEAPON_NOTIFY, Name="E", Properties=None)]
    names = ["A", "B", "C", "D", "E"]
    sequence = _sequence(*[dict(_notify(name, start=index, end=index + 1), NotifyStateClass=dict(ObjectName=f"{pipeline.WEAPON_NOTIFY}'Clip:{name}'"))
                           for index, name in enumerate(names)])

    first, second, third, fourth, fifth = pipeline.weapon_notifies(sequence, [sequence, *rows])

    assert (first["hides"], first["start"], first["end"]) == (["*"], 0.0, 1.0)
    # A hidden-map entry counts only when the end map shows it again; the one that does not is unreadable to us.
    assert second["hides"] == ["Hand_R", "Other"] and second["extra"] == ["Never"]
    assert third["plays"] == ("Hand_R", "Swing") and not third["hides"] and not third["extra"]
    assert fourth["extra"] == ["SomethingNew"] and fifth["unreadable"]


def test_weapon_montages_map_to_clips_by_their_segments():
    segment = {"AnimReference": dict(ObjectPath="/Game/Synthetic/Clip.0")}
    montage = dict(Type="AnimMontage", Properties=dict(SlotAnimTracks=[dict(AnimTrack=dict(AnimSegments=[segment, segment]))]))

    assert pipeline.montage_clips(montage, {"Client/Content/Synthetic/Clip": ("clip", 4.0)}) == ["clip"]
    assert pipeline.montage_clips(montage, {}) == []


def test_weapon_is_held_only_in_clips_with_weapon_notifies_except_where_hidden(tmp_path):
    client, cache, cancel = _Client(tmp_path, _weapon_documents()), {}, threading.Event()

    weapon = nte_props.equipped_weapon(client, CHARACTER, cache, cancel)
    assert weapon == dict(blueprint=WEAPON_BLUEPRINT, tag="Hand_R", socket="HandSocket", mesh=WEAPON_MESH, montage=WEAPON_MONTAGE)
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
    }
    spawns, refused = nte_props.weapon_spawns(client, CHARACTER, facts, [("Client/Content/Synthetic/Combo", ["blocked"])], cache, cancel)

    def windows(clip):
        return sorted((spawn["start"], spawn["end"], spawn["pose"] if spawn["pose"] == "rest" else spawn["pose"][1]) for spawn in spawns[clip])

    # No weapon notify for this weapon, no weapon: nothing else says it is drawn.
    assert not {"plain", "elsewhere", "other"} & set(spawns)
    assert windows("hidden") == [(0.0, 2.0, "rest"), (3.5, 6.0, "rest")]
    # The played section animates the weapon for its own length (here less than the notify); the rest is at rest.
    assert windows("swing") == [(0.0, 1.0, "rest"), (1.0, 2.5, WEAPON_SEQUENCE), (2.5, 6.0, "rest")]
    assert {spawn["mesh"] for held in spawns.values() for spawn in held} == {WEAPON_MESH}
    expected = {"unreadable": "unreadable, untimed", "section": "no unique section", "rate": "another rate", "blocked": "plays this clip among others"}
    assert {clip: next(text for text in expected.values() if text in reason) for _source, clip, reason in refused} == expected
    assert len(refused) == 4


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

    assert nte_props.equipped_weapon(client, CHARACTER, {}, cancel)["mesh"] == WEAPON_MESH
    client.found = [WEAPON_MESH, CHARACTER + "/Weapon_Other"]
    documents[CHARACTER + "/Weapon_Other"] = documents[WEAPON_MESH]
    with pytest.raises(ValueError, match="not in the character's folder"):
        nte_props.equipped_weapon(client, CHARACTER, {}, cancel)
    # Without an unequip socket map the Blueprint is not an equippable weapon.
    documents[WEAPON_BLUEPRINT][-1]["Properties"].pop("UnEquipSocketMap")
    with pytest.raises(ValueError, match="equippable weapon"):
        nte_props.equipped_weapon(client, CHARACTER, {}, cancel)
