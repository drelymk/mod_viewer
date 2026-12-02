"""Convert native ZZZ ACL, dense, streamed and constant channels to bounded TQS clips."""

import math
from pathlib import Path

import numpy as np


# Unity's Animator root-motion muscles: MotionT.xyz then MotionQ.xyzw, in the Animator's space.
ROOT_MOTION_ATTRIBUTES = tuple(range(7))
# Largest share of a clip's transform tracks that may name bones the Avatar does not have.
MAX_UNRESOLVED_TRACKS = .1
# A controller plays an outfit family's body clips (authored for the base outfit) on the
# outfit's own skeleton, so a controller-paired body clip may also name the base outfit's
# own bones; a clip authored for another skeleton still resolves almost nothing.
MAX_PAIRED_UNRESOLVED_TRACKS = .5
# A sibling outfit's clip must drive at least this share of its own bones beyond the body clip's.
MIN_COMPANION_NEW_BONES = .5
# Largest clip-duration difference (seconds) between a body clip and its sibling outfit's clip.
COMPANION_DURATION_TOLERANCE = .001


def dimension(binding):
    return {1: 3, 2: 4, 3: 3, 4: 3}.get(binding["attribute"], 1) if binding["type"] == "Transform" else 1


def _sample(times, values, targets, *, quaternion=False, tolerance=.001):
    times, values = np.asarray(times, dtype=float), np.asarray(values, dtype=float)
    if (times.ndim != 1 or len(times) != len(values) or not len(times) or not np.isfinite(times).all()
            or not np.isfinite(values).all() or np.any(np.diff(times) <= 0)):
        raise ValueError("Native animation samples are invalid.")
    if not quaternion:
        return np.column_stack([np.interp(targets, times, values[:, i]) for i in range(values.shape[1])])
    lengths = np.linalg.norm(values, axis=1)
    if np.any(np.abs(lengths - 1) > tolerance):
        raise ValueError("Native animation rotations are not normalized.")
    values = values / lengths[:, None]
    upper = np.clip(np.searchsorted(times, targets, side="right"), 1, max(1, len(times) - 1))
    if len(times) == 1:
        return np.broadcast_to(values[0], (len(targets), 4)).copy()
    lower = upper - 1
    alpha = np.clip((targets - times[lower]) / (times[upper] - times[lower]), 0, 1)
    left, right = values[lower], values[upper].copy()
    dot = np.sum(left * right, axis=1)
    right[dot < 0] *= -1
    dot = np.abs(dot).clip(0, 1)
    theta = np.arccos(dot)
    sine = np.sin(theta)
    curved = sine > 1e-5
    a, b = 1 - alpha, alpha.copy()
    a[curved] = np.sin((1 - alpha[curved]) * theta[curved]) / sine[curved]
    b[curved] = np.sin(alpha[curved] * theta[curved]) / sine[curved]
    result = left * a[:, None] + right * b[:, None]
    return result / np.linalg.norm(result, axis=1)[:, None]


def sample_channels(metadata, work, targets, reserved_bytes, quaternion_tolerance=.001):
    """Sample every native channel family onto the target frame times.

    Rotation samples must be unit length within ``quaternion_tolerance`` before
    they are normalized and interpolated.
    """
    frames = len(targets)
    times = metadata["times"]
    acl_count = metadata["acl_count"]
    filename = metadata["file"]
    file = (Path(work) / filename).resolve()
    if not file.is_relative_to(Path(work).resolve()) or file.stat().st_size != len(times) * acl_count * 4:
        raise ValueError("The native ACL sample file is incomplete.")
    dense = metadata["dense"]
    streamed_count, dense_count = metadata["streamed_count"], dense["count"]
    total = acl_count + streamed_count + dense_count + len(metadata["constant"])
    if total > 65536 or total < 1 or acl_count < 0:
        raise ValueError("The native curve table exceeds its limits.")
    # Bound intermediate Float64 sampling as well as the published TQS data.
    # Constant/scalar channels can vastly outnumber the skeleton's transforms.
    if frames * total * 8 + file.stat().st_size + reserved_bytes > 128 * 1024 * 1024:
        raise ValueError("Native animation exceeds the sampling memory budget.")
    values = np.fromfile(file, dtype="<f4").reshape(len(times), acl_count)
    sampled = np.empty((frames, total), dtype=float)
    if acl_count:
        sampled[:, :acl_count] = _sample(times, values, targets)
    cursor = 0
    for binding in metadata["bindings"]:
        width = dimension(binding)
        if cursor + width > acl_count:
            break
        if binding["type"] == "Transform" and binding["attribute"] == 2:
            sampled[:, cursor:cursor + width] = _sample(times, values[:, cursor:cursor + width], targets, quaternion=True,
                                                         tolerance=quaternion_tolerance)
        cursor += width
    if dense_count:
        if not 0 < dense["rate"] <= 1000:
            raise ValueError("The native dense curve timing is invalid.")
        dense_values = np.asarray(dense["values"]).reshape(dense["frames"], dense_count)
        dense_times = dense["start"] + np.arange(dense["frames"]) / dense["rate"]
        sampled[:, acl_count + streamed_count:acl_count + streamed_count + dense_count] = _sample(dense_times, dense_values, targets)
        cursor = 0
        dense_start = acl_count + streamed_count
        for binding in metadata["bindings"]:
            width = dimension(binding)
            if (binding["type"] == "Transform" and binding["attribute"] == 2
                    and dense_start <= cursor and cursor + width <= dense_start + dense_count):
                offset = cursor - dense_start
                sampled[:, cursor:cursor + width] = _sample(dense_times, dense_values[:, offset:offset + width], targets,
                                                         quaternion=True, tolerance=quaternion_tolerance)
            cursor += width
    curves = [[] for _ in range(streamed_count)]
    for frame in metadata.get("streamed", []):
        for key in frame["keys"]:
            if type(key["index"]) is not int or not 0 <= key["index"] < streamed_count:
                raise ValueError("The native streamed curve index is invalid.")
            if math.isfinite(frame["time"]) and abs(frame["time"]) < 1e10:
                curves[key["index"]].append((frame["time"], key["value"], key["incoming"], key["outgoing"]))
    for index, curve in enumerate(curves):
        if not curve:
            raise ValueError("The native streamed curve is incomplete.")
        keys = np.asarray(curve, dtype=float)
        if not np.isfinite(keys[:, :2]).all() or np.isnan(keys).any() or np.any(np.diff(keys[:, 0]) <= 0):
            raise ValueError("The native streamed curve is invalid.")
        result = np.interp(targets, keys[:, 0], keys[:, 1])
        for left, right in zip(keys, keys[1:]):
            mask = (targets > left[0]) & (targets < right[0])
            span = right[0] - left[0]
            t = (targets[mask] - left[0]) / span
            if not np.isfinite(left[3]) or not np.isfinite(right[2]):
                result[mask] = left[1]
                continue
            result[mask] = ((2*t**3 - 3*t*t + 1)*left[1] + (t**3 - 2*t*t + t)*span*left[3]
                            + (-2*t**3 + 3*t*t)*right[1] + (t**3 - t*t)*span*right[2])
        sampled[:, acl_count + index] = result
    if metadata["constant"]:
        sampled[:, total - len(metadata["constant"]):] = metadata["constant"]
    return sampled


def timing(metadata):
    start, stop = metadata["start"], metadata["stop"]
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (start, stop)) or not 0 < stop - start <= 3600:
        raise ValueError("Native clip timing is unsupported.")
    return float(start), float(stop)


def has_curves(metadata):
    return (metadata["acl_count"] + metadata["streamed_count"] + metadata["dense"].get("count", 0)
            + len(metadata["constant"])) > 0


def _overlay(layer, start, duration, targets, work, hash_to_bone, mask, morphs, output, morph_columns, policies):
    """Write a synced override clip's masked transforms and facial curves over ``output``.

    A synced layer follows the base state's normalized time. Transforms outside the mask,
    scalar and Animator curves belong to the body and are ignored. Returns the written
    ``(bone, attribute)`` identities.
    """
    layer_start, layer_stop = timing(layer)
    layer_targets = layer_start + (targets - start) / duration * (layer_stop - layer_start)
    sampled = sample_channels(layer, work, layer_targets, output.size * 4)
    cursor, written, morph_names = 0, set(), set()
    for binding in layer["bindings"]:
        width = dimension(binding)
        if cursor + width > sampled.shape[1]:
            raise ValueError("The native curve bindings are incomplete.")
        channel = sampled[:, cursor:cursor + width]
        cursor += width
        if binding["type"] != "Transform":
            target = (morphs or {}).get((binding["path"], binding["attribute"]))
            if (target is not None and binding["type"] == "SkinnedMeshRenderer" and binding["custom"] == 20
                    and not binding["pointer"]):
                name, full_weight = target
                if name in morph_names:
                    raise ValueError("The native layer clip has duplicate morph tracks.")
                morph_names.add(name)
                morph_columns[name] = channel[:, 0] / full_weight
                policies.add(layer.get("blend_shape_clamp"))
            continue
        if binding["pointer"] or binding["attribute"] not in (1, 2, 3):
            raise ValueError("The native layer clip has unsupported transform bindings.")
        bone = hash_to_bone.get(binding["path"])
        if bone is None or binding["path"] not in mask:
            continue
        identity = bone, binding["attribute"]
        if identity in written:
            raise ValueError("The native layer clip has duplicate transform tracks.")
        written.add(identity)
        if binding["attribute"] == 2:
            lengths = np.linalg.norm(channel, axis=1)
            if np.any(lengths < 1e-6):
                raise ValueError("The native layer clip contains a zero quaternion.")
            channel = channel / lengths[:, None]
        offset = {1: 0, 2: 3, 3: 7}[binding["attribute"]]
        output[:, bone, offset:offset + width] = channel
    if cursor != sampled.shape[1]:
        raise ValueError("The native curve bindings are incomplete.")
    return written


def hash_bones(avatar):
    """``{path hash: rig bone index}``; rig bone 0 is the mesh-space root, so Avatar bones follow it."""
    return {bone["hash"]: index + 1 for index, bone in enumerate(avatar["bones"])}


def companion_mask(body, layer, mask, companion, hash_to_bone, skinned):
    """Path hashes a sibling outfit's clip may write over ``body``, or None when it is no companion.

    A prefab can hold several outfits, each with its own skeleton and clip family, while an
    outfit's clips key only its own skeleton. A sibling clip qualifies only when it lasts as
    long as the body clip, resolves on the Avatar, mostly drives bones the body clip (and its
    skin layer) leaves unkeyed, and drives at least one bone a captured mesh is skinned to.
    The sibling never overwrites a bone the body clip keys.
    """
    start, stop = timing(body)
    other_start, other_stop = timing(companion)
    if abs((stop - start) - (other_stop - other_start)) > COMPANION_DURATION_TOLERANCE:
        return None
    taken = {binding["path"] for binding in body["bindings"] if binding["type"] == "Transform"}
    if layer is not None:
        taken |= {binding["path"] for binding in layer["bindings"] if binding["type"] == "Transform" and binding["path"] in mask}
    own = {binding["path"] for binding in companion["bindings"] if binding["type"] == "Transform"}
    if not own or sum(path not in hash_to_bone for path in own) > len(own) * MAX_UNRESOLVED_TRACKS:
        return None
    new = frozenset(path for path in own if path in hash_to_bone and path not in taken)
    if len(new) < len(own) * MIN_COMPANION_NEW_BONES or skinned.isdisjoint(hash_to_bone[path] for path in new):
        return None
    return new


def convert(metadata, work, rig, avatar, morphs=None, *, layer=None, mask=frozenset(), max_unresolved=None,
            companions=()):
    """Convert one native clip to version-2 TQS data.

    ``layer`` is an optional synced override clip (an outfit's skin layer) that replaces the
    body's value for the bones whose path hashes are in ``mask`` (and for facial curves it
    animates), following the body's normalized time. ``companions`` are ``(clip, path hashes)``
    pairs of sibling outfit clips (see :func:`companion_mask`), each writing only its own
    path hashes, which must not overlap. Returns ``(binary, frames, duration,
    unsupported, morph, keyed, root_motion)``.
    """
    start, stop = timing(metadata)
    duration = stop - start
    frames = max(2, round(duration * 60) + 1)
    if frames > 60000 or frames * len(rig["bones"]) * 40 > 128 * 1024 * 1024:
        raise ValueError("Native animation exceeds playback limits.")
    targets = np.linspace(start, stop, frames)
    sampled = sample_channels(metadata, work, targets, frames * len(rig["bones"]) * 40)
    total = sampled.shape[1]
    poses = np.array([[*b["translation"], *b["rotation"], *b["scale"]] for b in rig["bones"]], dtype=float)
    output = np.broadcast_to(poses, (frames, *poses.shape)).copy()
    hash_to_bone = hash_bones(avatar)
    cursor, written, unsupported = 0, set(), 0
    # A clip shared across outfits may animate bones this model lacks (for example earrings).
    # Bone hashes cover full paths, so an absent bone has no descendants in the rig and its
    # track drives nothing; a clip for another skeleton leaves most tracks unresolved and fails.
    transforms = [binding["path"] for binding in metadata["bindings"] if binding["type"] == "Transform"]
    unresolved = sum(path not in hash_to_bone for path in transforms)
    if unresolved > len(transforms) * (MAX_UNRESOLVED_TRACKS if max_unresolved is None else max_unresolved):
        raise ValueError("The native clip has unsupported transform bindings.")
    morph_columns, motion_columns = {}, {}
    for binding in metadata["bindings"]:
        width = dimension(binding)
        if cursor + width > total:
            raise ValueError("The native curve bindings are incomplete.")
        channel = sampled[:, cursor:cursor + width]
        cursor += width
        if binding["type"] != "Transform":
            if (binding["type"] == "Animator" and binding["custom"] == 8 and not binding["pointer"]
                    and binding["attribute"] in ROOT_MOTION_ATTRIBUTES):
                if binding["attribute"] in motion_columns:
                    raise ValueError("The native clip has duplicate root-motion tracks.")
                motion_columns[binding["attribute"]] = channel[:, 0]
                continue
            target = (morphs or {}).get((binding["path"], binding["attribute"]))
            if (target is not None and binding["type"] == "SkinnedMeshRenderer"
                    and binding["custom"] == 20 and not binding["pointer"]):
                name, full_weight = target
                if name in morph_columns:
                    raise ValueError("The native clip has duplicate morph tracks.")
                morph_columns[name] = channel[:, 0] / full_weight
            else:
                unsupported += 1
            continue
        bone = hash_to_bone.get(binding["path"])
        if bone is None:
            unsupported += 1
            continue
        attribute = binding["attribute"]
        if attribute not in (1, 2, 3) or binding["pointer"]:
            raise ValueError("The native clip has unsupported transform bindings.")
        identity = bone, attribute
        if identity in written:
            raise ValueError("The native clip has duplicate transform tracks.")
        written.add(identity)
        offset = {1: 0, 2: 3, 3: 7}[attribute]
        # Interpolating sampled ACL quaternion components follows shortest-arc
        # continuity; normalize only rotations, preserving authored float weights.
        if attribute == 2:
            lengths = np.linalg.norm(channel, axis=1)
            if np.any(lengths < 1e-6):
                raise ValueError("The native clip contains a zero quaternion.")
            channel = channel / lengths[:, None]
        output[:, bone, offset:offset + width] = channel
    if cursor != total or not written:
        raise ValueError("The native animation transform table is invalid.")
    policies = {metadata.get("blend_shape_clamp")} if morph_columns else set()
    if layer is not None:
        written |= _overlay(layer, start, duration, targets, work, hash_to_bone, mask, morphs, output, morph_columns, policies)
    if sum(len(paths) for _clip, paths in companions) != len(frozenset().union(*(paths for _clip, paths in companions))):
        raise ValueError("The sibling outfit clips drive the same bones.")
    for clip, paths in companions:
        # The sibling's own face and Animator curves belong to its outfit and are not exported.
        written |= _overlay(clip, start, duration, targets, work, hash_to_bone, paths, None, output, {}, set())
    if not np.isfinite(output).all() or np.any(np.abs(output) > 1e6):
        raise ValueError("The native animation transform table is invalid.")
    root_motion = track = None
    if len(motion_columns) == len(ROOT_MOTION_ATTRIBUTES):
        # Playback carries the character's travel across sequence steps with this track.
        # It lives in the Animator's own space: the Avatar root, after the mesh-space root.
        track = np.column_stack([motion_columns[attribute] for attribute in ROOT_MOTION_ATTRIBUTES])
        lengths = np.linalg.norm(track[:, 3:], axis=1)
        if not np.isfinite(track).all() or np.any(np.abs(track) > 1e6) or np.any(lengths < 1e-6):
            raise ValueError("The native clip has an invalid root-motion track.")
        track[:, 3:] /= lengths[:, None]
        root_motion = dict(bone=hash_to_bone[avatar["bones"][0]["hash"]])
    else:
        unsupported += len(motion_columns)
    morph = None
    binary = output.astype("<f4").tobytes()
    if morph_columns:
        if len(policies) != 1 or type(next(iter(policies))) is not bool:
            raise ValueError("The native blend-shape weight policy is unavailable.")
        clamp = next(iter(policies))
        weights = np.column_stack(list(morph_columns.values())).astype("<f4")
        if not np.isfinite(weights).all() or np.any(np.abs(weights) > 1e6):
            raise ValueError("The native clip has invalid morph weights.")
        if clamp:
            np.clip(weights, 0, 1, out=weights)
        morph = dict(names=list(morph_columns), weights=weights, clamp=clamp)
        binary += weights.tobytes()
    if track is not None:
        binary += track.astype("<f4").tobytes()
    if len(binary) > 128 * 1024 * 1024:
        raise ValueError("Native animation exceeds playback limits.")
    keyed = sorted({bone for bone, _attribute in written})
    return binary, frames, duration, unsupported, morph, keyed, root_motion
