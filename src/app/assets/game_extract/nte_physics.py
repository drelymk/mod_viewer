"""The bones an NTE outfit's own physics layer simulates, and how.

NTE characters link a physics anim layer (an ``HTPlayerPhysicsAnimLayer`` blueprint under
``AnimInterface/Physics``) whose KawaiiPhysics nodes name the spring chains the game simulates over
the animation pose. The character's AnimBP link to that layer is not readable with the shipped
mappings, so the layer is chosen by evidence instead:

* it targets the mesh's own Skeleton (``TargetSkeleton``);
* it is not a platform variant (a ``Mobile`` or ``UI`` name token: those are the same outfit tuned
  for another platform or the UI scene, and skin evidence cannot tell them apart);
* its chain bones overlap the bones this mesh deforms best: the Jaccard index between the layer's
  chain bones and every candidate chain bone this mesh skins, with a unique best.

A chain is its root (or an additional root) and the root's descendants, stopping at excluded bones.
Only enabled nodes count. Bones that deform this mesh, lead to one that does, or end one that does
(the point a deforming bone aims at) are kept.

Each kept bone gets the node's settings as a particle of the chain (see ``settings``): damping,
stiffness, world damping and limit angle scaled by the node's curves at the bone's share of the
chain length, the node's gravity, and for chain leaves the node's dummy tip. NTE rigs keep the
game's component space (centimeters, Z up, bones along their local forward axis), so lengths and
gravity carry over unchanged.
"""

import json
from pathlib import Path

from app.assets import animation_keys
from . import nte_runtime, runtime
from .runtime import check_cancelled, list_packages


PHYSICS_ROOT = runtime.package_root(nte_runtime.EXTRACTION, "physics_root")
LAYER_CLASS = "AnimBlueprintGeneratedClass"
NODE_PREFIX = "AnimGraphNode_KawaiiPhysics"
PLATFORM_VARIANTS = frozenset(("mobile", "ui"))
MAX_LAYERS = 1000
MAX_LAYER_BYTES = 16 * 1024 * 1024
MAX_CURVES = 64
MAX_CURVE_KEYS = 256
# Settings each node scales along its chain by a curve, as the game does.
CURVED = (("damping", "Damping", "DampingCurveData"), ("stiffness", "Stiffness", "StiffnessCurveData"),
          ("world_damping_location", "WorldDampingLocation", "WorldDampingLocationCurveData"),
          ("world_damping_rotation", "WorldDampingRotation", "WorldDampingRotationCurveData"),
          ("limit_angle", "LimitAngle", "LimitAngleCurveData"))
AXES = {"X_Positive": (1, 0, 0), "X_Negative": (-1, 0, 0), "Y_Positive": (0, 1, 0), "Y_Negative": (0, -1, 0),
        "Z_Positive": (0, 0, 1), "Z_Negative": (0, 0, -1)}


def _name(value):
    name = value.get("BoneName") if isinstance(value, dict) else None
    return name if isinstance(name, str) and name and name != "None" else None


def _names(values):
    return {name for name in (_name(value) for value in values if isinstance(value, dict)) if name} if isinstance(values, list) else set()


def _number(value, default=0.0):
    return float(value) if type(value) in (int, float) and abs(value) < 1e30 else default


def _curve(data):
    """``("external", package object path)``, ``("keys", keys)`` or None for a node curve property."""
    if not isinstance(data, dict):
        return None
    external = data.get("ExternalCurve")
    if isinstance(external, dict) and isinstance(external.get("ObjectPath"), str):
        return ("external", external["ObjectPath"])
    keys = (data.get("EditorCurveData") or {}).get("Keys")
    return ("keys", keys) if isinstance(keys, list) and keys else None


def _node(node):
    strategy = node.get("UsedLODStrategy")
    if isinstance(strategy, dict) and strategy.get("bEnableSimulation") is False:
        return None
    excluded = _names(node.get("ExcludeBones"))
    roots = [(root, excluded)] if (root := _name(node.get("RootBone"))) else []
    for extra in node.get("AdditionalRootBones") or ():
        if isinstance(extra, dict) and (root := _name(extra.get("RootBone"))):
            roots.append((root, _names(extra.get("OverrideExcludeBones")) if extra.get("bUseOverrideExcludeBones") is True else excluded))
    physics = node.get("PhysicsSettings") if isinstance(node.get("PhysicsSettings"), dict) else {}
    gravity = node.get("Gravity") if isinstance(node.get("Gravity"), dict) else {}
    axis = str(node.get("BoneForwardAxis", "")).rsplit("::", 1)[-1]
    return dict(roots=roots, settings={key: _number(physics.get(field)) for key, field, _ in CURVED},
                curves={key: curve for key, _, field in CURVED if (curve := _curve(node.get(field)))},
                gravity=[_number(gravity.get(axis_name)) for axis_name in ("X", "Y", "Z")],
                frame_rate=_number(node.get("TargetFrameRate"), 60.0) or 60.0,
                dummy=max(0.0, _number(node.get("DummyBoneLength"))), axis=AXES.get(axis, AXES["X_Positive"]))


def read_layer(rows):
    """``(target skeleton object path, [node, ...])`` of one layer export; disabled nodes are left out."""
    target, nodes = None, []
    for row in rows if isinstance(rows, list) else ():
        properties = row.get("Properties") if isinstance(row, dict) else None
        if not isinstance(properties, dict):
            continue
        if row.get("Type") == LAYER_CLASS:
            skeleton = properties.get("TargetSkeleton")
            target = skeleton.get("ObjectPath") if isinstance(skeleton, dict) else None
        for key, node in properties.items():
            if key.startswith(NODE_PREFIX) and isinstance(node, dict) and "RootBone" in node and (parsed := _node(node)):
                nodes.append(parsed)
    return target if isinstance(target, str) else None, nodes


def _children(bones):
    children = [[] for _ in bones]
    for position, bone in enumerate(bones):
        if bone["parent"] >= 0:
            children[bone["parent"]].append(position)
    return children


def _walk(root, excluded, bones, index, children):
    """Rig indices of one root's chain in parent-first order."""
    order, stack = [], [index[root]] if root in index else []
    while stack:
        bone = stack.pop()
        if bones[bone]["name"] in excluded:
            continue
        order.append(bone)
        stack.extend(reversed(children[bone]))
    return order


def chain_bones(nodes, bones):
    """Rig indices the nodes' chains cover: each root's subtree, stopping at (and leaving out) excluded bones."""
    index, children = {bone["name"]: position for position, bone in enumerate(bones)}, _children(bones)
    return {bone for node in nodes for root, excluded in node["roots"] for bone in _walk(root, excluded, bones, index, children)}


def deforming(rig, bones):
    """The chain bones that deform this rig's skin, lead to one that does, or end one that does."""
    skinned = animation_keys.skinned_bones(rig)
    kept = set()
    for bone in sorted(bones, reverse=True):
        if bone in skinned or bone in kept:
            kept.add(bone)
            parent = rig["bones"][bone]["parent"]
            if parent in bones:
                kept.add(parent)
    # A bone's simulated child is the point it aims at, deforming or not.
    return kept | {bone for bone in bones if rig["bones"][bone]["parent"] in kept and rig["bones"][bone]["parent"] in skinned}


def is_platform_variant(package):
    return any(token.lower() in PLATFORM_VARIANTS for token in package.rsplit("/", 1)[-1].split("_"))


def select(layers, skeleton, rig):
    """``(package, sorted bone indices)`` of the layer chosen for this mesh, or None.

    ``layers`` maps package paths to ``read_layer`` results; ``skeleton`` is the mesh's Skeleton package."""
    from .pipeline import package_name
    candidates = {}
    for package, (target, nodes) in layers.items():
        if package_name(target) != skeleton or is_platform_variant(package):
            continue
        covered = chain_bones(nodes, rig["bones"])
        if deforming(rig, covered):
            candidates[package] = covered
    if not candidates:
        return None
    skinned = deforming(rig, set().union(*candidates.values()))
    scores = {package: len(covered & skinned) / len(covered | skinned) for package, covered in candidates.items()}
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return None
    package = ranked[0][0]
    return package, sorted(deforming(rig, candidates[package]))


def curve_keys(rows):
    """The ``FloatCurve`` keys of a CurveFloat export as ``(time, value, mode, arrive, leave)``."""
    for row in rows if isinstance(rows, list) else ():
        curve = (row.get("Properties") or {}).get("FloatCurve") if isinstance(row, dict) else None
        if isinstance(curve, dict):
            return _keys(curve.get("Keys"))
    raise ValueError("A physics curve has no float curve.")


def _keys(keys):
    if not isinstance(keys, list) or not 0 < len(keys) <= MAX_CURVE_KEYS:
        raise ValueError("A physics curve has unsupported keys.")
    parsed = []
    for key in keys:
        if not isinstance(key, dict) or type(key.get("Time")) not in (int, float) or type(key.get("Value")) not in (int, float):
            raise ValueError("A physics curve has unsupported keys.")
        parsed.append((float(key["Time"]), float(key["Value"]), str(key.get("InterpMode", "")),
                       _number(key.get("ArriveTangent")), _number(key.get("LeaveTangent"))))
    if any(b[0] <= a[0] for a, b in zip(parsed, parsed[1:])):
        raise ValueError("A physics curve has unsupported keys.")
    return parsed


def evaluate(keys, time):
    """An Unreal rich curve at *time*: constant outside its keys, then constant, linear or cubic segments."""
    if time <= keys[0][0]:
        return keys[0][1]
    if time >= keys[-1][0]:
        return keys[-1][1]
    for (t1, v1, mode, _arrive, leave), (t2, v2, _mode, arrive, _leave) in zip(keys, keys[1:]):
        if t1 <= time <= t2:
            alpha, span = (time - t1) / (t2 - t1), t2 - t1
            if mode.endswith("Constant"):
                return v1
            if mode.endswith("Linear"):
                return v1 + (v2 - v1) * alpha
            p1, p2 = v1 + leave * span / 3, v2 - arrive * span / 3
            rest = 1 - alpha
            return rest ** 3 * v1 + 3 * rest * rest * alpha * p1 + 3 * rest * alpha * alpha * p2 + alpha ** 3 * v2
    return keys[-1][1]


def _scaled(node, rate, curves):
    values = {}
    for key, value in node["settings"].items():
        curve = node["curves"].get(key)
        keys = (curves[curve[1]] if curve[0] == "external" else _keys(curve[1])) if curve else None
        values[key] = value * evaluate(keys, rate) if keys else value
    clamped = {key: min(180.0 if key == "limit_angle" else 1.0, max(0.0, value)) for key, value in values.items()}
    return dict(clamped, gravity=node["gravity"], frame_rate=node["frame_rate"])


def settings(nodes, bones, kept, curves):
    """Per kept bone, its node's settings as a chain particle (``tip`` adds a chain leaf's dummy end).

    The game measures each bone's share of its node's chain length from bind lengths, dummy tips
    included; the first node to cover a bone sets it. ``curves`` maps external curve object paths to
    ``curve_keys`` results."""
    index, children = {bone["name"]: position for position, bone in enumerate(bones)}, _children(bones)
    result = {}
    for node in nodes:
        chains = [_walk(root, excluded, bones, index, children) for root, excluded in node["roots"]]
        lengths = {}
        for order in chains:
            for bone in order:
                parent = bones[bone]["parent"]
                lengths[bone] = lengths[parent] + sum(value * value for value in bones[bone]["translation"]) ** 0.5 if parent in lengths and bone != order[0] else 0.0
        members = {bone for order in chains for bone in order}
        leaves = [bone for bone in members if not any(child in members for child in children[bone])]
        total = max([*lengths.values(), *(lengths[leaf] + node["dummy"] for leaf in leaves if node["dummy"] > 0), 0.0])
        for bone in members:
            if bone not in kept or bone in result:
                continue
            entry = _scaled(node, lengths[bone] / total if total > 0 else 0.0, curves)
            if bone in leaves and node["dummy"] > 0:
                tip = _scaled(node, (lengths[bone] + node["dummy"]) / total, curves)
                entry["tip"] = dict(offset=[value * node["dummy"] for value in node["axis"]], damping=tip["damping"],
                                    stiffness=tip["stiffness"], limit_angle=tip["limit_angle"])
            result[bone] = entry
    return [result.get(bone) for bone in sorted(kept)]


def physics_bones(client, skeleton, rig, cancel):
    """``(package, bones, settings)`` of the mesh's physics layer read from the game, or None when none is proven.

    ``settings`` aligns with ``bones``; it is None when a curve the layer scales by cannot be read."""
    from .pipeline import exported_file, package_name
    packages = list_packages(client, LAYER_CLASS, PHYSICS_ROOT, cancel)
    if len(packages) > MAX_LAYERS:
        raise ValueError("The game holds more physics layers than the extractor reads.")
    if not packages:
        return None
    directory = client.work / "physics-layers"
    items = client.batch("json", sorted(set(packages)), directory)
    layers = {}
    for package, item in items.items():
        check_cancelled(cancel)
        file = exported_file(item, directory, ".json")
        if file is None or file.stat().st_size > MAX_LAYER_BYTES:
            continue
        try:
            layers[package] = read_layer(json.loads(Path(file).read_text(encoding="utf-8-sig")))
        except (ValueError, UnicodeDecodeError, RecursionError):
            continue
    chosen = select(layers, skeleton, rig)
    if chosen is None:
        return None
    package, bones = chosen
    nodes = layers[package][1]
    references = sorted({curve[1] for node in nodes for curve in node["curves"].values() if curve[0] == "external"})
    curves = {}
    try:
        paths = {reference: package_name(reference) for reference in references}
        if len(references) > MAX_CURVES or not all(paths.values()):
            raise ValueError("The physics layer references unsupported curves.")
        exported = client.batch("json", sorted(set(paths.values())), client.work / "physics-curves") if paths else {}
        for reference, path in paths.items():
            file = exported_file(exported.get(path), client.work / "physics-curves", ".json")
            if file is None or file.stat().st_size > MAX_LAYER_BYTES:
                raise ValueError("A physics curve could not be read.")
            curves[reference] = curve_keys(json.loads(Path(file).read_text(encoding="utf-8-sig")))
        values = settings(nodes, rig["bones"], set(bones), curves)
    except (ValueError, UnicodeDecodeError, RecursionError, KeyError, TypeError):
        values = None
    return package, bones, values
