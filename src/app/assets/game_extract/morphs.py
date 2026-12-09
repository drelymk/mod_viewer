"""Transfer native morphs only through already verified captured vertices."""

import hashlib
import math
import struct


WEIGHT_MODES = ("RCTWM_WeightedNone", "RCTWM_WeightedArrive", "RCTWM_WeightedLeave", "RCTWM_WeightedBoth")
LEAVE_WEIGHTED, ARRIVE_WEIGHTED = ("RCTWM_WeightedLeave", "RCTWM_WeightedBoth"), ("RCTWM_WeightedArrive", "RCTWM_WeightedBoth")


def _weighted(left, right, alpha):
    """Unreal's weighted cubic segment: a Bezier in time and value. Each handle points along its
    key's tangent; its length is the stored weight on a weighted side, else a third of the
    tangent-scaled span. Like Unreal, take the largest Bezier parameter in [0, 1] at ``alpha``."""
    span = right["Time"] - left["Time"]

    def handle(tangent, weighted, weight):
        angle = math.atan(tangent)
        length = weight if weighted else math.hypot(span, tangent * span) / 3
        return math.cos(angle) * length, math.sin(angle) * length

    dx1, dy1 = handle(left["LeaveTangent"], left["TangentWeightMode"] in LEAVE_WEIGHTED,
                      left.get("LeaveTangentWeight"))
    dx2, dy2 = handle(right["ArriveTangent"], right["TangentWeightMode"] in ARRIVE_WEIGHTED,
                      right.get("ArriveTangentWeight"))
    x1, x2 = dx1 / span, 1 - dx2 / span

    def offset(s):
        return 3 * (1 - s) ** 2 * s * x1 + 3 * (1 - s) * s * s * x2 + s ** 3 - alpha

    # offset(0) <= 0 <= offset(1), so a root exists; overshooting handles can add more.
    root, steps = 0.0, 64
    for step in range(steps, 0, -1):
        low, high = (step - 1) / steps, step / steps
        if offset(high) == 0:
            root = high
            break
        if offset(low) <= 0 < offset(high) or offset(high) < 0 <= offset(low):
            rising = offset(high) > 0
            for _ in range(48):
                middle = (low + high) / 2
                if (offset(middle) > 0) == rising:
                    high = middle
                else:
                    low = middle
            root = (low + high) / 2
            break
    rest = 1 - root
    return (rest ** 3 * left["Value"] + 3 * rest * rest * root * (left["Value"] + dy1)
            + 3 * rest * root * root * (right["Value"] - dy2) + root ** 3 * right["Value"])


def sample_curves(sequence, names, frames=None):
    """Named float curves sampled at ``frames`` evenly spaced times (default: the sequence's
    ``NumFrames``; Unreal 5 cooked sequences keep their count elsewhere, so callers pass it)."""
    if not names:
        return None
    properties = sequence.get("Properties", {})
    if frames is None:
        frames = properties.get("NumFrames")
    duration = properties.get("SequenceLength")
    curves = sequence.get("CompressedCurveData", {}).get("FloatCurves", [])
    labels = sequence.get("CompressedCurveNames", [])
    if not curves:
        return None
    if (len(labels) != len(curves) or type(frames) is not int or not 2 <= frames <= 60000
            or type(duration) not in (int, float) or not 0 < duration <= 3600):
        raise ValueError("Morph curve timing is invalid.")
    sampled, used = [], set()
    for label, curve in zip(labels, curves):
        name = label.get("DisplayName")
        if name not in names:
            continue
        keys = curve.get("FloatCurve", {}).get("Keys", [])
        if not keys or name in used:
            raise ValueError("Morph curve identity is ambiguous.")
        used.add(name)
        for index, key in enumerate(keys):
            if (any(type(key.get(field)) not in (int, float) or not math.isfinite(key[field])
                    or abs(key[field]) > 1e6 for field in ("Time", "Value", "ArriveTangent", "LeaveTangent"))
                    or key["Time"] < 0 or key["Time"] > duration + 1e-4
                    or (index and key["Time"] <= keys[index - 1]["Time"])):
                raise ValueError("Invalid morph curve keys.")
        if any(key.get("InterpMode") not in ("RCIM_Linear", "RCIM_Constant", "RCIM_Cubic")
               or key.get("TangentWeightMode") not in WEIGHT_MODES for key in keys):
            continue
        # Stored weights matter only on weighted sides of cubic segments, as in Unreal.
        weights = [(left, "LeaveTangentWeight") for left in keys[:-1] if left["InterpMode"] == "RCIM_Cubic"
                   and left["TangentWeightMode"] in LEAVE_WEIGHTED]
        weights += [(right, "ArriveTangentWeight") for left, right in zip(keys, keys[1:])
                    if left["InterpMode"] == "RCIM_Cubic" and right["TangentWeightMode"] in ARRIVE_WEIGHTED]
        if any(type(key.get(field)) not in (int, float) or not math.isfinite(key[field]) or abs(key[field]) > 1e6
               for key, field in weights):
            raise ValueError("Invalid morph curve keys.")
        if not any(key["Value"] or key["ArriveTangent"] or key["LeaveTangent"] for key in keys):
            continue
        values, index = [], 0
        for frame in range(frames):
            time = frame * duration / (frames - 1)
            while index + 1 < len(keys) and keys[index + 1]["Time"] <= time:
                index += 1
            left = keys[index]
            value = left["Value"]
            if time > left["Time"] and index + 1 < len(keys):
                right = keys[index + 1]
                span = right["Time"] - left["Time"]
                alpha = (time - left["Time"]) / span
                if left["InterpMode"] == "RCIM_Linear":
                    value += (right["Value"] - value) * alpha
                elif left["InterpMode"] == "RCIM_Cubic" and (left["TangentWeightMode"] in LEAVE_WEIGHTED
                                                             or right["TangentWeightMode"] in ARRIVE_WEIGHTED):
                    value = _weighted(left, right, alpha)
                elif left["InterpMode"] == "RCIM_Cubic":
                    value = ((2 * alpha ** 3 - 3 * alpha ** 2 + 1) * value
                             + (alpha ** 3 - 2 * alpha ** 2 + alpha) * span * left["LeaveTangent"]
                             + (-2 * alpha ** 3 + 3 * alpha ** 2) * right["Value"]
                             + (alpha ** 3 - alpha ** 2) * span * right["ArriveTangent"])
            values.append(value)
        sampled.append((name, values))
    if not sampled:
        return None
    data = bytearray(frames * len(sampled) * 4)
    for index, (_, values) in enumerate(sampled):
        for frame, value in enumerate(values):
            struct.pack_into("<f", data, (frame * len(sampled) + index) * 4, value)
    return dict(names=[name for name, _ in sampled], data=bytes(data))


def export_morphs(mesh, captured, directory):
    if not mesh.get("morphs"):
        return None
    data, components = bytearray(), []
    for component in captured:
        resource = component["resources"]
        kind = {"R16_UINT": "H", "R32_UINT": "I"}[resource["fmt"].index_format.removeprefix("DXGI_FORMAT_")]
        indices = [row[0] for row in struct.iter_unpack("<" + kind, resource["ib"])]
        first, count = component["first_index"], component["index_count"]
        correspondence = dict(zip(indices, mesh["indices"][first:first + count]))
        inverse = {}
        for local, native in correspondence.items():
            inverse.setdefault(native, []).append(local)
        targets = []
        for name, rows in mesh.get("morphs", {}).items():
            offset = len(data)
            for row in rows:
                for local in inverse.get(row[-1], ()):
                    data.extend(struct.pack("<I6f", local, *row[:6]))
                    if len(data) > 128 * 1024 * 1024:
                        raise ValueError("Captured morph data exceeds its size limit.")
            if len(data) > offset:
                targets.append(dict(name=name, offset=offset, count=(len(data) - offset) // 28))
        if targets:
            components.append(dict(vertex_sha256=component["vertex_sha256"], index_sha256=component["index_sha256"],
                                   vertex_count=len(correspondence), targets=targets))
    if not components:
        return None
    digest = hashlib.sha256(data).hexdigest()
    filename = "morphs-" + digest[:24] + ".bin"
    file = directory / filename
    if file.exists() and (file.stat().st_size != len(data) or file.read_bytes() != data):
        raise ValueError("Morph output conflicts with a preserved resource.")
    file.write_bytes(data)
    return dict(file=filename, sha256=digest, components=components)
