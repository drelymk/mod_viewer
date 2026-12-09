import json
from pathlib import Path
import threading

import pytest

from app.assets.game_extract import nte_physics

SKELETON = "Client/Content/Characters/Player/Character01/Skeleton01"
CURVE = "/Game/Characters/AnimInterface/Physics/Curve01.0"
# Root, Body, a hair chain whose unskinned leaf only ends it, a cloth chain with an excluded tip
# and an unskinned flower bone the outfit never deforms. Bones run along local +X.
BONES = [("Root01", -1, 0), ("Body01", 0, 1), ("Hair01", 1, 2), ("Hair02", 2, 3), ("HairEnd01", 3, 1),
         ("Cloth01", 1, 2), ("Cloth02", 5, 2), ("ClothTip01", 6, 2), ("Flower01", 1, 1)]
RIG = dict(bones=[dict(name=name, parent=parent, translation=[length, 0, 0]) for name, parent, length in BONES],
           components=[dict(bone_map=[1, 2, 3, 5, 6, 7])])


def _node(root, excluded=(), extra=(), enabled=True, **fields):
    return dict(UsedLODStrategy=dict(bEnableSimulation=enabled), RootBone=dict(BoneName=root),
                ExcludeBones=[dict(BoneName=name) for name in excluded],
                AdditionalRootBones=[dict(RootBone=dict(BoneName=name), OverrideExcludeBones=[dict(BoneName=item) for item in override or ()],
                                          bUseOverrideExcludeBones=override is not None) for name, override in extra], **fields)


def _layer(nodes, skeleton=SKELETON):
    path = "/Game/" + skeleton[len("Client/Content/"):] + ".1"
    return [dict(Type="AnimBlueprintGeneratedClass", Name="Layer_C", Properties=dict(TargetSkeleton=dict(ObjectPath=path))),
            dict(Type="Layer_C", Name="Default__Layer_C",
                 Properties={f"{nte_physics.NODE_PREFIX}_{index}": node for index, node in enumerate(nodes)})]


def _package(name):
    return f"{nte_physics.PHYSICS_ROOT}/{name}"


def _key(time, value, mode="RCIM_Linear", arrive=0.0, leave=0.0):
    return dict(Time=time, Value=value, InterpMode=mode, ArriveTangent=arrive, LeaveTangent=leave)


def test_layer_chains_and_the_skin_evidence_choose_the_outfits_layer():
    target, nodes = nte_physics.read_layer(_layer([
        _node("Hair01"), _node("Cloth01", excluded=["ClothTip01"], extra=[("Flower01", None), ("Missing01", [])]),
        _node("Body01", enabled=False)]))
    assert target.endswith("Skeleton01.1")
    # Disabled nodes are left out; additional roots inherit the node's excludes unless they override them.
    assert [node["roots"] for node in nodes] == [
        [("Hair01", set())], [("Cloth01", {"ClothTip01"}), ("Flower01", {"ClothTip01"}), ("Missing01", set())]]
    assert nte_physics.chain_bones(nodes, RIG["bones"]) == {2, 3, 4, 5, 6, 8}

    outfit = _layer([_node("Hair01"), _node("Cloth01")])
    layers = {
        _package("Layer01"): nte_physics.read_layer(outfit),
        # Another outfit's layer simulates only the hair and a bone this mesh never deforms.
        _package("Layer02"): nte_physics.read_layer(_layer([_node("Hair01"), _node("Flower01")])),
        # A platform variant and a layer on another Skeleton never compete, however well they match.
        _package("Layer01_Mobile"): nte_physics.read_layer(outfit),
        _package("Layer03"): nte_physics.read_layer(_layer([_node("Hair01"), _node("Cloth01")], SKELETON + "Other")),
    }
    # The unskinned hair leaf stays: it is the point its skinned parent aims at.
    assert nte_physics.select(layers, SKELETON, RIG) == (_package("Layer01"), [2, 3, 4, 5, 6, 7])
    # Equal evidence proves no layer.
    layers[_package("Layer04")] = layers[_package("Layer01")]
    assert nte_physics.select(layers, SKELETON, RIG) is None
    # Neither does a layer whose chains deform nothing here.
    assert nte_physics.select({_package("Layer02"): nte_physics.read_layer(_layer([_node("Flower01")]))}, SKELETON, RIG) is None


@pytest.mark.parametrize("keys, time, expected", [
    ([_key(0.1, 0.2), _key(1, 1)], 0, 0.2),  # constant before the first key
    ([_key(0.1, 0.2), _key(1, 1)], 2, 1),  # and after the last
    ([_key(0, 0), _key(1, 1)], 0.25, 0.25),
    ([_key(0, 0, "RCIM_Constant"), _key(1, 1)], 0.75, 0),
    ([_key(0, 0, "RCIM_Cubic"), _key(1, 1)], 0.5, 0.5),  # flat tangents: smoothstep
    ([_key(0, 0, "RCIM_Cubic"), _key(1, 1)], 0.25, 0.15625),
    ([_key(0, 0, "RCIM_Cubic", leave=3), _key(1, 1, arrive=3)], 0.25, 0.4375),
])
def test_physics_curves_evaluate_like_unreal_rich_curves(keys, time, expected):
    assert nte_physics.evaluate(nte_physics._keys(keys), time) == pytest.approx(expected)


def test_chain_settings_scale_along_the_chain_and_give_leaves_a_tip():
    settings = dict(Damping=0.4, Stiffness=0.1, WorldDampingLocation=0.9, WorldDampingRotation=0.5, LimitAngle=60)
    _target, nodes = nte_physics.read_layer(_layer([
        _node("Hair01", PhysicsSettings=settings, DummyBoneLength=4.0, BoneForwardAxis="EBoneForwardAxis::Y_Positive",
              Gravity=dict(X=0, Y=0, Z=-100), TargetFrameRate=30,
              DampingCurveData=dict(ExternalCurve=dict(ObjectPath=CURVE), EditorCurveData=dict(Keys=[])),
              StiffnessCurveData=dict(ExternalCurve=None, EditorCurveData=dict(Keys=[_key(0, 1), _key(1, 0)]))),
        # A later node never overrides a bone an earlier one set.
        _node("Hair02", PhysicsSettings=dict(settings, Damping=1))]))
    curves = {CURVE: nte_physics._keys([_key(0, 0), _key(1, 1)])}
    values = nte_physics.settings(nodes, RIG["bones"], {2, 3, 4}, curves)
    # Lengths from the chain root: Hair02 3, HairEnd01 4, its tip 8 (the chain's total).
    assert [entry["damping"] for entry in values] == pytest.approx([0, 0.4 * 3 / 8, 0.4 * 4 / 8])
    assert [entry["stiffness"] for entry in values] == pytest.approx([0.1, 0.1 * 5 / 8, 0.1 * 4 / 8])
    assert values[2]["tip"] == dict(offset=[0, 4.0, 0], damping=pytest.approx(0.4), stiffness=pytest.approx(0), limit_angle=60)
    assert "tip" not in values[1] and values[0]["gravity"] == [0, 0, -100] and values[0]["frame_rate"] == 30
    assert (values[0]["world_damping_location"], values[0]["world_damping_rotation"], values[0]["limit_angle"]) == (0.9, 0.5, 60)


class FakeClient:
    def __init__(self, work, layers, curves=None):
        self.work, self.layers, self.curves, self.searched = Path(work), layers, curves or {}, []

    def search(self, query, kind, under, *, recursive=True):
        self.searched.append((kind, under))
        return list(self.layers)

    def batch(self, kind, packages, destination):
        assert kind == "json"
        items = {}
        for package in packages:
            rows = self.layers.get(package, self.curves.get(package))
            if rows is None:
                items[package] = dict(path=package, state="failed", rootFiles=[], failures=["Export failed."])
                continue
            file = Path(destination) / (package + ".json")
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(json.dumps(rows), encoding="utf-8")
            items[package] = dict(path=package, state="completed", rootFiles=[str(file)], failures=[])
        return items


def test_physics_bones_reads_every_physics_layer_its_curves_and_skips_failed_exports(tmp_path):
    curved = dict(DampingCurveData=dict(ExternalCurve=dict(ObjectPath=CURVE), EditorCurveData=dict(Keys=[])))
    layers = {_package("Layer01"): _layer([_node("Hair01", **curved), _node("Cloth01")]), _package("Layer02"): None}
    curve = [dict(Type="CurveFloat", Properties=dict(FloatCurve=dict(Keys=[_key(0, 1), _key(1, 1)])))]
    client = FakeClient(tmp_path, layers, {"Client/Content/Characters/AnimInterface/Physics/Curve01": curve})
    package, bones, settings = nte_physics.physics_bones(client, SKELETON, RIG, threading.Event())
    assert (package, bones, len(settings)) == (_package("Layer01"), [2, 3, 4, 5, 6, 7], 6)
    assert client.searched == [(nte_physics.LAYER_CLASS, nte_physics.PHYSICS_ROOT)]
    # An unreadable curve keeps the bones but leaves their settings out.
    assert nte_physics.physics_bones(FakeClient(tmp_path, layers), SKELETON, RIG, threading.Event())[2] is None
    assert nte_physics.physics_bones(FakeClient(tmp_path, {}), SKELETON, RIG, threading.Event()) is None
