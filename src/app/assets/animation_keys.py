"""Bones a game drives at runtime, from which bones its clips key."""

import math

RUNTIME_KEY_SHARE = 0.05


def bone_list(value, bone_count):
    """Return a sorted list of unique int bone indices in [0, bone_count), or None if invalid."""
    if (not isinstance(value, list) or len(value) > bone_count or len(set(value)) != len(value)
            or any(type(item) is not int or not 0 <= item < bone_count for item in value)):
        return None
    return sorted(value)


UNIT_SETTINGS = ("damping", "stiffness", "world_damping_location", "world_damping_rotation")


def _finite(value, low, high):
    return type(value) in (int, float) and math.isfinite(value) and low <= value <= high


def _particle(value):
    return (isinstance(value, dict) and all(_finite(value.get(key), 0, 1) for key in ("damping", "stiffness"))
            and _finite(value.get("limit_angle"), 0, 180))


def _vector(value, bound):
    return isinstance(value, list) and len(value) == 3 and all(_finite(item, -bound, bound) for item in value)


def chain_settings(value, bones):
    """Per bone of *bones*, its validated game chain settings (or None), or None when *value* is unusable.

    Each entry holds unit ``damping``, ``stiffness`` and world dampings, ``limit_angle`` degrees in
    [0, 180], a ``gravity`` vector, a positive ``frame_rate`` and, for chain leaves, a ``tip`` whose
    ``offset`` is a local vector with its own damping, stiffness and limit angle."""
    if not isinstance(value, list) or len(value) != len(bones):
        return None
    result = []
    for entry in value:
        if entry is None:
            result.append(None)
            continue
        tip = entry.get("tip") if isinstance(entry, dict) else None
        if (not _particle(entry) or not all(_finite(entry.get(key), 0, 1) for key in UNIT_SETTINGS)
                or not _finite(entry.get("frame_rate"), 1, 1000) or not _vector(entry.get("gravity"), 1e5)
                or tip is not None and not (_particle(tip) and _vector(tip.get("offset"), 1e4) and any(tip["offset"]))):
            return None
        item = {key: entry[key] for key in (*UNIT_SETTINGS, "limit_angle", "frame_rate", "gravity")}
        if tip is not None:
            item["tip"] = {key: tip[key] for key in ("offset", "damping", "stiffness", "limit_angle")}
        result.append(item)
    return result


def skinned_bones(rig):
    """Bone indices any rig component or skin binding deforms."""
    skinned = set()
    for palette in [*rig.get("components", []), *rig.get("skin_bindings", [])]:
        mapping = palette.get("bone_map")
        skinned.update(value for value in (mapping.values() if isinstance(mapping, dict) else mapping or ())
                       if type(value) is int)
    return skinned


def runtime_bones(rig, clips, owned=()):
    """Bones the clips leave to the game runtime (physics chains).

    ``clips`` are clip metadata dicts; those without a valid ``keyed_bones``
    list record no evidence. A bone is runtime-driven when its nearest
    non-runtime ancestor (the anchor) is keyed by at least one clip and the bone
    itself is keyed by at most RUNTIME_KEY_SHARE of the clips that key the
    anchor. ``owned`` bones are runtime-driven whatever the key counts: chains an
    outfit's own skin layer animates, which the body clips it overlays leave to
    the runtime. Only chains that deform skin are kept: a runtime bone survives
    if it, or a runtime descendant, appears in a rig component or skin binding.
    """
    bones = rig["bones"]
    count = len(bones)
    counts = [0] * count
    for clip in clips:
        for bone in bone_list(clip.get("keyed_bones"), count) or ():
            counts[bone] += 1
    runtime = [False] * count
    anchor = [-1] * count
    owned = set(owned)
    for index, bone in enumerate(bones):
        parent = bone["parent"]
        if parent < 0:
            continue
        anchor[index] = anchor[parent] if runtime[parent] else parent
        runtime[index] = index in owned or (counts[anchor[index]] > 0 and counts[index] <= RUNTIME_KEY_SHARE * counts[anchor[index]])
    skinned = skinned_bones(rig)
    keep = [False] * count
    for index in reversed(range(count)):
        keep[index] = keep[index] or (runtime[index] and index in skinned)
        parent = bones[index]["parent"]
        if keep[index] and parent >= 0 and runtime[parent]:
            keep[parent] = True
    return [index for index in range(count) if keep[index]]
