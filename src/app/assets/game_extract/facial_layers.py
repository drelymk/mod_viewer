"""Character-local Unreal additive tracks, kept separate from absolute body clips."""

import hashlib
import json
import struct

import numpy as np

from app.assets.animations import compact_clip, read_clip
from . import pipeline
from .native import read_limited
from .runtime import check_cancelled


SPACES = {"AAT_LocalSpaceBase": "local", "AAT_RotationOffsetMeshSpace": "mesh"}
LIMIT = 128 * 1024 * 1024


def decode(data, frames, rig, inverse, virtual, tracks):
    """Match native Skeleton indices against the independent metadata track map."""
    bones = len(rig["bones"])
    native_count = struct.unpack_from("<I", data)[0] if len(data) >= 4 else None
    if (type(frames) is not int or not 2 <= frames <= 60000 or frames * bones * 40 > LIMIT
            or native_count not in (len(inverse), len(inverse) + virtual)):
        raise ValueError("Invalid additive layer dimensions.")
    expected = [row["BoneTreeIndex"] for row in tracks]
    if any(type(i) is not int for i in expected) or len(set(expected)) != len(expected):
        raise ValueError("Invalid additive track map.")
    if any(not 0 <= index < len(inverse) + virtual for index in expected):
        raise ValueError("Invalid additive bone index.")
    rows = np.zeros((frames, bones, 10), dtype="<f4")
    rows[:, :, 6:] = 1
    offset = 4
    keyed = []
    for source in sorted(expected):
        if source >= native_count:
            continue  # Virtual tracks are absent from the native reference skeleton.
        if offset + 8 > len(data):
            raise ValueError("Invalid additive bone index.")
        index, count = struct.unpack_from("<II", data, offset)
        offset += 8
        if index != source or count != frames or offset + count * 40 > len(data):
            raise ValueError("Additive samples differ from their declared tracks.")
        values = np.frombuffer(data, "<f4", count=count * 10, offset=offset).reshape(count, 10)
        offset += count * 40
        bone = inverse[source] if source < len(inverse) else None
        if bone is None or rig["bones"][bone]["parent"] < 0:
            continue
        # The raw decoder returns Unreal local axes (no ActorX reflection).
        # Additive scale is a difference, stored here as a multiplier.
        rows[:, bone] = values
        rows[:, bone, 7:] += 1
        if np.any(rows[:, bone, :6]) or np.any(values[:, 7:]):
            keyed.append(bone)
    if offset != len(data):
        raise ValueError("Unexpected additive sample data.")
    return rows.tobytes(), sorted(keyed)


def extract(client, sequences, root, rig, inverse, virtual, targets, library, cancel, reject):
    candidates = {path: item for path, item in sequences.items() if "facial_tracks" in item}
    if not candidates:
        return []
    if len(candidates) > 1024:
        raise ValueError("Too many facial layers.")
    directory = client.work / "additive"
    files = client.batch("additive", sorted(candidates), directory)
    entries = []
    validated = set()
    for path, item in sorted(candidates.items()):
        check_cancelled(cancel)
        props = item["Properties"]
        try:
            reference = pipeline.package_name(props["RefPoseSeq"]["ObjectPath"])
            frame = props.get("RefFrameIndex", 0)
            if (props.get("RefPoseType") != "ABPT_AnimFrame" or reference not in sequences or reference == path
                    or type(frame) is not int or not 0 <= frame < sequences[reference]["Properties"]["NumFrames"]):
                raise ValueError("Missing or incompatible character-local reference frame.")
            space = SPACES[props["AdditiveAnimType"]]
            file = pipeline.exported_file(files.get(path), directory, ".layer")
            if not file:
                raise ValueError("Additive tracks are unavailable.")
            frames, duration = props["NumFrames"], props["SequenceLength"]
            binary, keyed = decode(read_limited(file, LIMIT, "Additive layer"), frames, rig, inverse, virtual,
                                   item["facial_tracks"])
            meta = dict(format="mod-viewer-animation", version=2, coordinate_space="asset", layout="frame-major-tqs-f32le",
                        skeleton_id=rig["id"], frame_count=frames, bone_count=len(rig["bones"]), duration=duration,
                        keyed_bones=keyed, source=path, additive=space, reference=reference, reference_frame=frame)
            weights = item.get("MorphWeights")
            if weights and targets:
                binary += weights["data"]
                meta["morphs"] = {**targets, "names": weights["names"]}
            elif not keyed:
                raise ValueError("No mapped additive tracks or facial curves.")
            packed = compact_clip(binary, frames, len(rig["bones"]), keyed)
            if packed:
                meta["storage"] = "keyed"
                binary = packed
            meta["sha256"] = hashlib.sha256(binary).hexdigest()
            key = "face_" + hashlib.sha256(json.dumps(meta, sort_keys=True).encode()).hexdigest()[:32]
            meta["data_file"] = key + ".bin"
            entry = dict(id=key, name=item["Name"][:128], file=key + ".json", duration=duration,
                         group=path[len(root) + 1:].rsplit("/", 1)[0], additive=space)
            for name, payload in ((entry["file"], meta), (meta["data_file"], binary)):
                target = library / name
                if target.exists():
                    if target.stat().st_size > LIMIT or (target.read_bytes() if isinstance(payload, bytes)
                                                         else json.loads(target.read_text(encoding="utf8"))) != payload:
                        raise ValueError("Facial output conflicts with a preserved file.")
                elif isinstance(payload, bytes):
                    target.write_bytes(payload)
                else:
                    pipeline.write_document(target, payload, 1024 * 1024)
            read_clip(str(library), entry, rig, validated_morphs=validated)
            entries.append(entry)
        except (KeyError, TypeError, ValueError) as error:
            reject("facial", path, str(error) if isinstance(error, ValueError) else "Invalid facial metadata.")
    return entries
