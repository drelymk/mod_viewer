"""Offline ActorX conversion and verified reference-pose layer composition."""

import hashlib
import json
import math
import struct


# Game skeletons carry authoring noise on bone scales (accumulated along long chains, lost on re-export):
# one fraction bounds it everywhere (rig validation, `game-rig.js`, reference poses, by-name bone matching).
REST_SCALE_NOISE = 1e-2


def _near(left, right):
    # Float32 reference poses of distant bones differ by magnitude-scaled rounding.
    return all(abs(a - b) <= 0.001 + 1e-4 * max(abs(a), abs(b)) for a, b in zip(left, right))


def _near_skeleton(left, right):
    # A Skeleton asset's reference translations can differ from the mesh's (and the exported PSA's) by the
    # authoring noise in bone scales, more than float rounding.
    return all(abs(a - b) <= 0.001 + REST_SCALE_NOISE * max(abs(a), abs(b)) for a, b in zip(left, right))


def _same_rotation(left, right):
    return min(sum((a - sign * b) ** 2 for a, b in zip(left, right)) for sign in (-1, 1)) <= 0.00001


class ReferencePoseMismatch(ValueError):
    """A PSA reference pose needs independent source-skeleton verification."""


def _animation_reference(rig, reference, authored_bones):
    """Admit reference-pose differences with the same ordered skeleton and scales.

    The extraction adapter separately proves the mesh/sequence skeleton link and
    Animation retargeting mode. Authored keys are absolute local transforms;
    omitted tracks must fall back to the mesh's own reference transform.
    """
    source, target = reference["bones"], rig["bones"]
    if len(source) != len(target) or not isinstance(authored_bones, (list, set, frozenset)):
        raise ValueError("Animation source skeleton or authored track map is invalid.")
    if any(type(index) is not int or not 0 <= index < len(target) for index in authored_bones):
        raise ValueError("Animation authored track map is invalid.")
    authored = set(authored_bones)
    if len(authored) != len(authored_bones):
        raise ValueError("Animation authored track map is invalid.")
    fallback = set()
    for index, (left, right) in enumerate(zip(source, target)):
        # Unreal compares bone names case-insensitively.
        if (left["name"].casefold() != right["name"].casefold() or left["parent"] != right["parent"]
                or len(left["translation"]) != 3 or len(left.get("scale", [1, 1, 1])) != 3
                or any(not math.isfinite(value) or abs(value) > 1e6 for value in left["translation"])
                or any(not math.isfinite(a) or abs(a - b) > 1e-5 * max(abs(a), abs(b))
                       for a, b in zip(left.get("scale", [1, 1, 1]), right.get("scale", [1, 1, 1])))
                or len(left["rotation"]) != 4
                or any(not math.isfinite(value) for value in left["rotation"])
                or abs(sum(value * value for value in left["rotation"]) - 1) > 0.002):
            raise ValueError("Animation source skeleton is incompatible with the Asset.")
        if index not in authored and (
            not _same_rotation(left["rotation"], right["rotation"])
            or not _near(left["translation"], right["translation"])
        ):
            fallback.add(index)
    return source, fallback


def _chunk_headers(data):
    """Each ActorX chunk as ``(name, size, count, payload offset)``."""
    offset = 0
    while offset < len(data):
        name, _, size, count = struct.unpack_from("<20siii", data, offset)
        offset += 32
        if size < 0 or count < 0 or offset + size * count > len(data):
            raise ValueError("Incomplete ActorX chunk.")
        yield name.rstrip(b"\0"), size, count, offset
        offset += size * count


def _chunks(data):
    return {name: (size, count, data[offset : offset + size * count]) for name, size, count, offset in _chunk_headers(data)}


def partial_skeleton(data, rig):
    """Whether the clip's skeleton lists fewer bones than the rig, so it needs ``convert_partial_clip``."""
    for name, size, count, _ in _chunk_headers(data):
        if name == b"BONENAMES":
            return size == 120 and 0 < count < len(rig["bones"])
    return False


def _frames(info_chunk, duration, bone_count):
    """The frame count of the one ANIMINFO sequence, checked against the limits and the sequence duration."""
    size, count, info = info_chunk
    if size != 168 or count != 1:
        raise ValueError("Expected one animation sequence.")
    frames = struct.unpack_from("<i", info, 164)[0]
    fps = struct.unpack_from("<f", info, 152)[0]
    if (
        not 2 <= frames <= 60000
        or not math.isfinite(duration)
        or not 0 < duration <= 3600
        or not math.isfinite(fps)
        or fps <= 0
        or frames * bone_count * 28 > 128 * 1024 * 1024
        or abs(frames / fps - duration) > 0.001
    ):
        raise ValueError("Animation timing is inconsistent.")
    return frames


def _key(row, root):
    """One ANIMKEYS row as ``(translation, rotation)``, undoing the CUE4Parse ActorX key conversion
    (the Y flip, and the W flip of a root bone)."""
    x, y, z, qx, qy, qz, qw, _ = row
    if not all(math.isfinite(v) and abs(v) <= 1e6 for v in row):
        raise ValueError("Animation contains invalid transforms.")
    length = math.sqrt(qx * qx + qy * qy + qz * qz + qw * qw)
    if abs(length - 1) > 0.01:
        raise ValueError("Animation rotation is invalid.")
    return (x, -y, z), (qx / length, -qy / length, qz / length, (-qw if root else qw) / length)


def keys_hold_pose(data, bones):
    """Whether every key of a PSA equals ``bones`` (matched by name, case-blind), scale keys compared as stored."""
    chunks = _chunks(data)
    size, count, names = chunks.get(b"BONENAMES", (0, 0, b""))
    lowered = [bone["name"].casefold() for bone in bones]
    rows = [names[index * size:index * size + 64].split(b"\0")[0].decode("utf-8", "replace").casefold() for index in range(count)]
    if size != 120 or not count or any(lowered.count(name) != 1 for name in rows):
        return False
    rest = [bones[lowered.index(name)] for name in rows]
    size, keys_count, keys = chunks.get(b"ANIMKEYS", (0, 0, b""))
    scale_size, scale_count, scales = chunks.get(b"SCALEKEYS", (16, keys_count, None))
    if size != 32 or not keys_count or keys_count % count or scale_size != 16 or scale_count != keys_count:
        return False
    for index, row in enumerate(struct.iter_unpack("<8f", keys)):
        bone = rest[index % count]
        try:
            translation, rotation = _key(row, bone["parent"] < 0)
        except ValueError:
            return False
        scale = struct.unpack_from("<3f", scales, index * 16) if scales is not None else (1.0, 1.0, 1.0)
        if (not _near(translation, bone["translation"]) or not _same_rotation(rotation, bone["rotation"])
                or not _near(scale, bone.get("scale", [1, 1, 1]))):
            return False
    return True


def convert_partial_clip(data, rig, duration, authored_indices, source_names):
    """Convert a PSA whose skeleton lists only the first bones of the clip's declared Skeleton.

    The game tool may write an older revision of that Skeleton, before bones were appended to it
    (outfit cloth). ``source_names`` are the declared Skeleton's bone names in its order; the file's
    rows must be exactly its first bones, so ``authored_indices``, the clip's own track indices into
    that Skeleton, address file rows (a larger index addresses a bone the file does not hold and is
    ignored). Each row maps to the rig bone of the same unique name whose parent has the row
    parent's name. A row without a track must still hold the file's reference pose. A rig bone
    without a row, or a row without a track, keeps the rig's rest pose and is never keyed.

    Returns ``(frames, binary, keyed)`` with ``keyed`` the rig bones the clip authors."""
    bones, bone_count = rig["bones"], len(rig["bones"])
    chunks = _chunks(data)
    size, count, rows = chunks[b"BONENAMES"]
    if size != 120 or not 0 < count < bone_count:
        raise ValueError("Animation skeleton size differs from the Asset.")
    if any(type(row) is not int or row < 0 for row in authored_indices):
        raise ValueError("Animation authored track map is invalid.")
    index = {bone["name"].casefold(): number for number, bone in enumerate(bones)}
    listed = []
    for number in range(count):
        row = rows[number * size : (number + 1) * size]
        listed.append((row[:64].split(b"\0")[0].decode("utf-8"), struct.unpack_from("<i", row, 72)[0],
                       struct.unpack_from("<4f", row, 76), struct.unpack_from("<3f", row, 92)))
    names = [name for name, *_ in listed]
    if names != list(source_names[:count]):
        raise ValueError("Animation skeleton differs from the clip's declared Skeleton.")
    if len({name.casefold() for name in names}) != count or any(name.casefold() not in index for name in names):
        raise ValueError("Animation skeleton lists bones the Asset does not have.")
    for name, parent, _, _ in listed:
        expected = bones[index[name.casefold()]]["parent"]
        # Some ActorX writers use parent zero for the root.
        if (parent not in (-1, 0) if expected < 0
                else not 0 <= parent < count or names[parent].casefold() != bones[expected]["name"].casefold()):
            raise ValueError("Animation skeleton hierarchy differs from the Asset.")
    authored = {row for row in authored_indices if row < count}
    frames = _frames(chunks[b"ANIMINFO"], duration, bone_count)
    size, key_count, keys = chunks[b"ANIMKEYS"]
    if size != 32 or key_count != frames * count:
        raise ValueError("Animation frame keys are incomplete.")
    layout = struct.Struct("<7f")
    rest = b"".join(layout.pack(*bone["translation"], *bone["rotation"]) for bone in bones)
    output = bytearray(rest * frames)
    for position, row in enumerate(struct.iter_unpack("<8f", keys)):
        number = position % count
        bone_index = index[names[number].casefold()]
        translation, rotation = _key(row, bones[bone_index]["parent"] < 0)
        if number not in authored:
            # An untouched track equals the file's own reference pose.
            if not _same_rotation(rotation, listed[number][2]) or not _near(translation, listed[number][3]):
                raise ValueError("An undeclared animation track differs from its source reference pose.")
            continue
        layout.pack_into(output, ((position // count) * bone_count + bone_index) * layout.size, *translation, *rotation)
    return frames, bytes(output), {index[names[number].casefold()] for number in authored}


def inverse_order(order, count, rows=None):
    """Each file row's rig bone for ``order`` (each rig bone's file row); None for a file row no rig bone uses.

    ``rows`` is the file's bone count, ``count`` by default (``order`` is then a permutation); a larger
    file has rows the rig lacks, which the caller has proven are leaf bones."""
    rows = count if rows is None else rows
    if len(order) != count or any(type(row) is not int or not 0 <= row < rows for row in order) or len(set(order)) != count:
        raise ValueError("Animation bone order is invalid.")
    inverse = [None] * rows
    for rig_index, file_index in enumerate(order):
        inverse[file_index] = rig_index
    return inverse


def convert_clip(data, rig, duration, *, reference=None, authored_bones=None, scales=False, order=None, file_bones=None):
    """Convert a PSA to frame-major local transforms; ``scales`` adds each bone's xyz scale (10 floats):
    its SCALEKEYS key times the rig's rest scale, or the rest scale when the chunk is absent.

    ``order`` (the caller proves it by bone name) lists, for each rig bone, its row in the file when
    the clip's skeleton stores the same bones in another order; ``reference`` and ``authored_bones``
    are then in rig order, and the output is always in rig order. ``file_bones`` is the file's bone
    count when its skeleton also stores leaf bones the rig lacks (the caller proves that by name); their
    rows are skipped."""
    expected, fallback = rig["bones"], set()
    near = _near if reference is None else _near_skeleton
    bone_count = len(rig["bones"])
    file_count = bone_count if file_bones is None else file_bones
    # Each rig bone's file row, and each file row's rig bone (None for a bone the rig lacks).
    file_rows = range(bone_count) if order is None else order
    rig_rows = range(bone_count) if order is None else inverse_order(order, bone_count, file_count)
    if reference is not None:
        expected, fallback = _animation_reference(rig, reference, authored_bones)
    chunks = _chunks(data)
    size, count, bones = chunks[b"BONENAMES"]
    if size != 120 or count != file_count:
        raise ValueError("Animation skeleton size differs from the Asset.")
    mismatches = []
    for index, bone in enumerate(expected):
        row = bones[file_rows[index] * size : (file_rows[index] + 1) * size]
        parent = struct.unpack_from("<i", row, 72)[0]
        name = row[:64].split(b"\0")[0].decode("utf-8")
        rotation = struct.unpack_from("<4f", row, 76)
        translation = struct.unpack_from("<3f", row, 92)
        # Some ActorX writers use parent zero for the root. Poses are unconverted.
        if name != bone["name"]:
            field = "name"
        elif parent not in ({-1, 0} if bone["parent"] < 0 else {file_rows[bone["parent"]]}):
            field = "parent"
        elif not near(translation, bone["translation"]):
            field = "translation"
        elif not _same_rotation(rotation, bone["rotation"]):
            field = "rotation"
        else:
            continue
        mismatches.append((field, bone["name"]))
    if mismatches:
        field, name = mismatches[0]
        raise ReferencePoseMismatch(
            f"Animation reference skeleton differs from the Asset: {len(mismatches)} bones, "
            f"first is the {field} of {name}."
        )
    frames = _frames(chunks[b"ANIMINFO"], duration, bone_count)
    size, count, keys = chunks[b"ANIMKEYS"]
    if size != 32 or count != frames * file_count:
        raise ValueError("Animation frame keys are incomplete.")
    scale_rows = None
    if scales and b"SCALEKEYS" in chunks:
        size, count, scale_keys = chunks[b"SCALEKEYS"]
        if size != 16 or count != frames * file_count:
            raise ValueError("Animation scale keys are incomplete.")
        scale_rows = struct.iter_unpack("<4f", scale_keys)
    layout = struct.Struct("<10f" if scales else "<7f")
    output = bytearray(frames * bone_count * layout.size)
    for index, row in enumerate(struct.iter_unpack("<8f", keys)):
        bone_index = rig_rows[index % file_count]
        scale_row = next(scale_rows) if scale_rows is not None else None
        if bone_index is None:
            continue
        translation, rotation = _key(row, rig["bones"][bone_index]["parent"] < 0)
        scale = rig["bones"][bone_index].get("scale", [1, 1, 1])
        if scale_rows is not None:
            # Scale is not mirrored by the Y flip; fallback bones keep their rest scale.
            sx, sy, sz, _time = scale_row
            if bone_index not in fallback:
                if not all(math.isfinite(v) and abs(v) <= 1e6 for v in (sx, sy, sz)):
                    raise ValueError("Animation contains invalid transforms.")
                # Keys are relative to the rest scale: the game draws a key of 1 at the
                # bone's built size, also for a bone whose rest scale is not 1.
                scale = (sx * scale[0], sy * scale[1], sz * scale[2])
        if bone_index in fallback:
            if (not _same_rotation(rotation, expected[bone_index]["rotation"])
                    or not near(translation, expected[bone_index]["translation"])):
                raise ValueError("An undeclared animation track differs from its source reference pose.")
            translation = rig["bones"][bone_index]["translation"]
            rotation = rig["bones"][bone_index]["rotation"]
        values = (*translation, *rotation, *scale) if scales else (*translation, *rotation)
        layout.pack_into(output, (index // file_count * bone_count + bone_index) * layout.size, *values)
    return frames, bytes(output)


def reference_layer_timing(frames, duration, layer_frames, layer_duration):
    """Align zero-based, endpoint-inclusive samples without changing their spacing."""
    if (any(type(count) is not int or not 2 <= count <= 60000 for count in (frames, layer_frames))
            or any(type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= 3600
                   for value in (duration, layer_duration))
            or not math.isclose(duration / (frames - 1), layer_duration / (layer_frames - 1), rel_tol=1e-6, abs_tol=0.0)):
        raise ValueError("Secondary clip sample spacing differs from the body animation.")
    return dict(mode="hold-last" if layer_frames < frames else "trim-end" if layer_frames > frames else "exact",
                body_frames=frames, layer_frames=layer_frames, body_duration=duration, layer_duration=layer_duration,
                held_frames=max(0, frames - layer_frames), trimmed_frames=max(0, layer_frames - frames))


def _unmoved(row, other):
    # Converted keys of an untouched bone differ between frames only by float noise.
    return all(abs(a - b) <= 1e-6 + 1e-7 * abs(a) for a, b in zip(row, other))


def reference_pose_bones(base, rig, bone_ids):
    """The ``bone_ids`` whose base rows hold the rig's reference pose in every frame.

    A body clip may list a bone in its track table yet never move it; such a
    track carries no motion, so a reference-pose layer may still fill it.
    """
    bones = rig["bones"]
    stride = len(bones) * 28
    if not base or len(base) % stride:
        raise ValueError("Layer tracks do not match the base animation.")
    result = []
    for index in bone_ids:
        first, bone = struct.unpack_from("<7f", base, index * 28), bones[index]
        if (
            _near(first[:3], bone["translation"])
            and _same_rotation(first[3:], bone["rotation"])
            and all(
                _unmoved(first, struct.unpack_from("<7f", base, offset + index * 28))
                for offset in range(0, len(base), stride)
            )
        ):
            result.append(index)
    return result


def merge_reference_layer(base, layer, rig, bone_ids, *, duration=None, layer_duration=None):
    """Fill explicitly selected reference-pose tracks with a baked local layer.

    CUE4Parse expands reference-pose additive clips to absolute local transforms.
    Restrict replacement to unchanged reference bones so body motion and existing
    secondary motion cannot be overwritten or have an additive applied twice.
    Explicit durations permit zero-based endpoint alignment at the same sample
    spacing: trim a longer layer or hold its final pose without stretching time.
    """
    bones = rig["bones"]
    stride = len(bones) * 28
    if (
        not isinstance(bone_ids, list)
        or not bone_ids
        or len(set(bone_ids)) != len(bone_ids)
        or any(
            type(index) is not int or not 0 <= index < len(bones) for index in bone_ids
        )
        or not base or not layer or len(base) % stride or len(layer) % stride
    ):
        raise ValueError("Layer tracks do not match the base animation.")
    frames, layer_frames = len(base) // stride, len(layer) // stride
    if duration is not None or layer_duration is not None:
        reference_layer_timing(frames, duration, layer_frames, layer_duration)
    elif frames != layer_frames:
        raise ValueError("Layer tracks do not match the base animation.")
    if len(reference_pose_bones(base, rig, bone_ids)) != len(bone_ids):
        raise ValueError("A selected layer bone already has base motion.")
    output = bytearray(base)
    for frame in range(frames):
        for index in bone_ids:
            offset = frame * stride + index * 28
            source_offset = min(frame, layer_frames - 1) * stride + index * 28
            output[offset : offset + 28] = layer[source_offset : source_offset + 28]
    return bytes(output)


def apply_layer(base, rig, frames, duration, entry, directory):
    def read_file(key):
        file = (directory / entry[key]).resolve()
        if not file.is_relative_to(directory.resolve()):
            raise ValueError(
                "Layer resources must remain inside their manifest directory."
            )
        return file.read_bytes()

    data = read_file("file")
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError("Layer source checksum differs.")
    metadata = json.loads(read_file("metadata_file"))
    sequences = [obj for obj in metadata if obj.get("Type") == "AnimSequence"]
    if len(sequences) != 1:
        raise ValueError("Expected one layer sequence.")
    properties = sequences[0]["Properties"]
    declared = {
        track["BoneTreeIndex"] for track in properties["TrackToSkeletonMapTable"]
    }
    layer_duration = properties.get("SequenceLength")
    if (
        properties.get("AdditiveAnimType") != "AAT_LocalSpaceBase"
        or properties.get("RefPoseType") != "ABPT_RefPose"
        or properties.get("NumFrames") != frames
        or type(layer_duration) not in (int, float)
        or not math.isfinite(layer_duration)
        or abs(layer_duration - duration) > 0.00001
        or not set(entry["bone_ids"]) <= declared
    ):
        raise ValueError(
            "Layer reference, timing or authored bone mask is incompatible."
        )
    layer_frames, layer = convert_clip(data, rig, duration)
    if layer_frames != frames:
        raise ValueError("Layer frame count differs from the base animation.")
    return merge_reference_layer(base, layer, rig, entry["bone_ids"])
