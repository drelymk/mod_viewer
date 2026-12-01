"""Unity legacy clips: transform curves keyed by node path strings with Hermite keys.

Humanoid and generic clips of the Genshin Impact helper carry bindings and packed samples;
a legacy clip (no muscle clip, as effect objects use) carries its curves as written. The
helper exports each curve with its path, kind and keys (time, value, in/out tangent); this
module validates that document and evaluates it the way Unity's legacy player does.
"""

import math

import numpy as np

MAX_DURATION = 3600
MAX_CURVES = 4096
MAX_KEYS = 1 << 20
# A tangent this large is Unity's infinite tangent: the value holds until the next key.
STEPPED = 1e30
# An unbound node may animate nothing visible: its curves must stay within this of one value.
STATIC_TOLERANCE = 1e-4
WIDTHS = {"position": 3, "rotation": 4, "scale": 3, "euler": 3, "float": 1}
OFFSETS = {"position": 0, "rotation": 3, "scale": 7}


def switched(clip):
    """Paths of the nodes a legacy clip's activation curves switch (``m_IsActive``)."""
    return {curve["path"] for curve in clip["curves"] if curve["kind"] == "float" and curve["attribute"] == ACTIVE}


def is_legacy(raw):
    return isinstance(raw, dict) and raw.get("legacy") is True


def _finite(values):
    return all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) for value in values)


def prepare(raw):
    """The validated legacy clip document with ``start`` 0 and ``stop`` its last key time."""
    curves, keys, stop = raw.get("curves"), 0, 0.0
    if not isinstance(curves, list) or len(curves) > MAX_CURVES:
        raise ValueError("Native clip curves are unsupported.")
    for curve in curves:
        width = WIDTHS.get(curve.get("kind")) if isinstance(curve, dict) else None
        entries = curve.get("keys") if width else None
        if width is None or not isinstance(curve.get("path"), str) or not isinstance(entries, list) or not entries:
            raise ValueError("Native clip curves are unsupported.")
        keys += len(entries)
        previous = -math.inf
        for entry in entries:
            parts = (entry.get("value"), entry.get("incoming"), entry.get("outgoing")) if isinstance(entry, dict) else ()
            if (len(parts) != 3 or not all(isinstance(part, list) and len(part) == width and _finite(part) for part in parts)
                    or not _finite([entry["time"]]) or entry["time"] <= previous):
                raise ValueError("Native clip keys are invalid.")
            previous = entry["time"]
        stop = max(stop, previous)
    if keys > MAX_KEYS or not 0 < stop <= MAX_DURATION:
        raise ValueError("Native clip timing is unsupported.")
    return {**raw, "start": 0.0, "stop": float(stop)}


def sample(curve, times):
    """Frame-major values (``len(times)`` by the curve's width) of one curve at ``times`` (clip seconds).

    Keys are cubic Hermite segments; before the first key and after the last the value holds."""
    keys, times = curve["keys"], np.asarray(times, dtype=float)
    stamps = np.array([key["time"] for key in keys])
    values, incoming, outgoing = (np.array([key[name] for key in keys], dtype=float) for name in ("value", "incoming", "outgoing"))
    if len(keys) == 1:
        return np.repeat(values, len(times), axis=0)
    index = np.clip(np.searchsorted(stamps, times, side="right") - 1, 0, len(keys) - 2)
    span = (stamps[index + 1] - stamps[index])[:, None]
    s = np.clip((times - stamps[index])[:, None] / span, 0.0, 1.0)
    s2, s3 = s * s, s * s * s
    out_slope, in_slope = outgoing[index], incoming[index + 1]
    result = ((2 * s3 - 3 * s2 + 1) * values[index] + (s3 - 2 * s2 + s) * span * out_slope
              + (-2 * s3 + 3 * s2) * values[index + 1] + (s3 - s2) * span * in_slope)
    result = np.where((np.abs(out_slope) >= STEPPED) | (np.abs(in_slope) >= STEPPED), values[index], result)
    # Past the last key the value holds (the stepped branch would otherwise show the key before it).
    result = np.where((times >= stamps[-1])[:, None], values[-1], result)
    return np.where((times <= stamps[0])[:, None], values[0], result)


def below(path, paths):
    """Whether ``path`` is a node under one of ``paths`` (a leaf the skeleton does not list)."""
    parts = path.split("/")
    return any("/".join(parts[:count]) in paths for count in range(len(parts) - 1, 0, -1))


ACTIVE = "m_IsActive"


def apply(clip, by_path, times, output, *, lenient=False):
    """Write ``clip``'s transform curves over ``output`` (frames, bones, 10: xyz, xyzw, scale xyz) for the
    nodes ``by_path`` names; returns None or the reason the clip cannot be used for this skeleton.

    Curves of nodes outside the skeleton are ignored while they stay still (a mesh's own node) or
    when they lie below a skeleton node (an end node nothing skinned depends on), and all of them when
    ``lenient`` (a prefab's clip may animate its other nodes); a rotation is normalized like Unity's. A
    GameObject activation curve (``m_IsActive``) of a node collapses its scale while it is off, which also
    hides everything below it; other float curves (materials) are ignored."""
    written, active = set(), []
    for curve in clip["curves"]:
        kind = curve["kind"]
        if kind == "float":
            if curve["attribute"] == ACTIVE and curve["path"] in by_path:
                active.append((by_path[curve["path"]], sample(curve, times)[:, 0] >= 0.5))
            continue
        bone = by_path.get(curve["path"])
        if bone is None and lenient:
            continue
        values = sample(curve, times)
        if bone is None:
            if np.ptp(values, axis=0).max() > STATIC_TOLERANCE and not below(curve["path"], by_path):
                return "The object clip animates bones its skeleton does not have."
            continue
        if kind == "euler" or (bone, kind) in written:
            return "The object clip animates bones its skeleton does not have."
        written.add((bone, kind))
        if kind == "rotation":
            lengths = np.linalg.norm(values, axis=1)
            if np.any(lengths < 1e-6):
                return "The object clip contains a zero rotation."
            values = values / lengths[:, None]
        offset = OFFSETS[kind]
        output[:, bone, offset:offset + values.shape[1]] = values
    for bone, on in active:
        output[:, bone, 7:10] *= on[:, None]
    return None
