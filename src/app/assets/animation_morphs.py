"""Validate optional, contained sparse morph targets for skeletal clips."""

import hashlib
import json
import math
import os
import re
import struct

import numpy as np

from . import paths

# One sparse target row: vertex index then position and normal deltas.
_DELTA = np.dtype([("vertex", "<u4"), ("delta", "<f4", (6,))])


def bounded(values):
    """Every value is finite with magnitude at most 1e6; NaN and infinities fail the comparison."""
    return bool((np.abs(values) <= 1e6).all())


def _file_identity(file):
    stat = os.stat(file)
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def morph_names(raw):
    if raw is None:
        return []
    names = raw.get("names") if isinstance(raw, dict) else None
    if (not isinstance(names, list) or not 1 <= len(names) <= 256
            or any(not isinstance(name, str) or not 1 <= len(name) <= 256 for name in names)
            or len(set(names)) != len(names)):
        raise ValueError("Invalid animation morph names.")
    return names


_EYE_CLOSE = r"(?:(?:e|eyes?)[ _-]?(?:close[d]?|blink)|blink|eye[ _-]?blink)"
_BOTH_EYES = re.compile(_EYE_CLOSE, re.IGNORECASE)
_ONE_EYE = re.compile(
    _EYE_CLOSE + r"[ _-]?(?:l|r|left|right)|(?:l|r|left|right)[ _-]?(?:eyes?[ _-]?(?:close[d]?|blink)|blink)",
    re.IGNORECASE,
)


def blink_targets(components):
    """Names of native shapes that close the eyes, for clips without facial curves.

    A shape that closes both eyes wins; otherwise a left and right shape are used
    together so a single eye never winks. Weight 1 is the shape's full closure.
    """
    names = []
    for component in components if isinstance(components, list) else []:
        targets = component.get("targets") if isinstance(component, dict) else None
        for target in targets if isinstance(targets, list) else []:
            name = target.get("name") if isinstance(target, dict) else None
            if isinstance(name, str) and name not in names:
                names.append(name)
    both = [name for name in names if _BOTH_EYES.fullmatch(name)]
    if both:
        return both
    sides = [name for name in names if _ONE_EYE.fullmatch(name)]
    return sides if len(sides) >= 2 else []


# A facial clip whose eye-closing weight moves this much (or more) over its frames blinks by itself.
_AUTHORED_BLINK_RANGE = 0.2


def static_face_blink(morphs, data, offset, frames):
    """Eye-closing columns for a facial clip that never blinks on its own, or None.

    A clip with facial weights but no moving eye-closing shape (a held expression)
    would otherwise stay open-eyed forever. When its own sparse targets include an
    eye-closing shape, return ``(names, data, indices)``: the clip's names plus the
    missing shapes, ``data`` with its frame-major weights at ``offset`` widened by zero
    columns for them, and the blink shapes' indices in those names. Clips with captured ``rest_weights``
    (renderer-specific closed poses) and clips that animate a blink are left alone.
    """
    names = morphs.get("names") if isinstance(morphs, dict) else None
    if not isinstance(names, list) or "rest_weights" in morphs:
        return None
    blink = blink_targets(morphs.get("components"))
    if not blink:
        return None
    weights = np.frombuffer(data, "<f4", count=frames * len(names), offset=offset).reshape(frames, len(names))
    for name in blink:
        if name in names:
            column = weights[:, names.index(name)]
            if float(column.max() - column.min()) >= _AUTHORED_BLINK_RANGE:
                return None
    added = [name for name in blink if name not in names]
    if len(names) + len(added) > 256:
        return None
    columns = np.concatenate([weights, np.zeros((frames, len(added)), "<f4")], axis=1).tobytes()
    data = data[:offset] + columns + data[offset + weights.nbytes:]
    names = names + added
    return names, data, [names.index(name) for name in blink]


# An eye-closing shape, optionally numbered (one of several authored closures), for one or both eyes.
_EYE_CLOSER = re.compile(r"(" + _EYE_CLOSE + r"(?:[ _-]?\d+)?)(?:[ _-]?(l|r|left|right))?", re.IGNORECASE)


def authored_blink(components, layers):
    """The eye-closing shapes the game's own blink layers animate, or None.

    Candidates are the targets' eye-closing shapes grouped as one whole-face shape or one
    left/right pair. ``layers`` yields ``(names, weights)`` per blink layer, weights shaped
    ``(frames, len(names))``. A layer moves a group when every shape in it changes by the
    authored-blink range. The blink is the one group that every layer moving any group moves;
    no group or several leave it unproven, so one eye or a guess is never returned.
    """
    groups = {}
    for component in components if isinstance(components, list) else []:
        for target in (component.get("targets") if isinstance(component, dict) else None) or []:
            name = target.get("name") if isinstance(target, dict) else None
            match = _EYE_CLOSER.fullmatch(name) if isinstance(name, str) else None
            if match:
                sides = groups.setdefault(match.group(1).casefold(), {})
                sides.setdefault((match.group(2) or "")[:1].casefold(), set()).add(name)
    candidates = [tuple(next(iter(sides[side])) for side in sorted(sides)) for sides in groups.values()
                  if set(sides) in ({""}, {"l", "r"}) and all(len(names) == 1 for names in sides.values())]
    proven = None
    for names, weights in layers:
        index = {name: column for column, name in enumerate(names)}
        moved = {group for group in candidates if all(
            name in index and float(np.ptp(weights[:, index[name]])) >= _AUTHORED_BLINK_RANGE for name in group)}
        if moved:
            proven = moved if proven is None else proven & moved
    return list(next(iter(proven))) if proven is not None and len(proven) == 1 else None


# Genshin's closed-eye pose is the Eye_WinkB pair on one renderer; game clips blink with it.
_GENSHIN_BLINK = re.compile(r"([0-9a-f]{8}):[0-9a-f]{8}:Eye_WinkB_([LR])")


def idle_blink(morphs):
    """Shapes and per-shape scales for a procedural blink, or None.

    Without ``rest_weights`` this is ``blink_targets`` at scale 1. Genshin clips
    record the weight each target already shows in the captured geometry; there
    the blink crossfades that renderer's channels from their captured weights to
    the closed-eye pose: the WinkB pair to 1, every other captured channel to 0.
    """
    components = morphs.get("components") if isinstance(morphs, dict) else None
    rest = morphs.get("rest_weights") if isinstance(morphs, dict) else None
    if rest is None:
        names = blink_targets(components)
        return (names, None) if names else None
    if (not isinstance(rest, dict) or len(rest) > 256 or any(
            not isinstance(name, str) or type(weight) not in (int, float) or not math.isfinite(weight) or abs(weight) > 2
            for name, weight in rest.items())):
        raise ValueError("Invalid captured morph weights.")
    available = []
    for component in components if isinstance(components, list) else []:
        for target in (component.get("targets") if isinstance(component, dict) else None) or []:
            name = target.get("name") if isinstance(target, dict) else None
            if isinstance(name, str) and name not in available:
                available.append(name)
    closers = {}
    for name in available:
        match = _GENSHIN_BLINK.fullmatch(name)
        if match:
            closers.setdefault(match.group(1), {})[match.group(2)] = name
    pairs = [sides for sides in closers.values() if set(sides) == {"L", "R"}]
    if len(pairs) != 1:
        return None  # Never one eye, and never guess between renderers.
    renderer = next(iter(pairs[0].values()))[:9]
    names = [pairs[0]["L"], pairs[0]["R"]]
    scales = [1 - rest.get(name, 0) for name in names]
    for name in available:
        if name.startswith(renderer) and name not in names and abs(rest.get(name, 0)) > 1e-3:
            names.append(name)
            scales.append(-rest[name])
    return names, scales


def _glb_targets(data, raw):
    """Read only the embedded runtime view; never resolve GLB URI resources."""
    if len(data) < 28 or struct.unpack_from("<3I", data) != (0x46546C67, 2, len(data)):
        raise ValueError("Invalid facial GLB header.")
    length, kind = struct.unpack_from("<2I", data, 12)
    if kind != 0x4E4F534A or length % 4 or not 0 < length <= 4 * 1024 * 1024 or length + 28 > len(data):
        raise ValueError("Invalid facial GLB metadata.")
    document = json.loads(data[20:20 + length])
    size, kind = struct.unpack_from("<2I", data, 20 + length)
    start = 28 + length
    if kind != 0x004E4942 or size % 4 or size != len(data) - start or not isinstance(document, dict):
        raise ValueError("Invalid facial GLB buffer.")
    try:
        runtime = document["extras"]["mod_viewer_morphs"]
        if (runtime["version"] != 1 or runtime["components"] != raw["components"]
                or runtime["names"] != raw["names"] or type(runtime["buffer_view"]) is not int
                or not 0 <= runtime["buffer_view"] < len(document["bufferViews"])):
            raise ValueError("Facial GLB does not match its clip.")
        buffers = document["buffers"]
        if (len(buffers) != 1 or set(buffers[0]) != {"byteLength"}
                or type(buffers[0]["byteLength"]) is not int or not size - 3 <= buffers[0]["byteLength"] <= size):
            raise ValueError("Invalid facial GLB buffer.")
        view = document["bufferViews"][runtime["buffer_view"]]
        offset, count = view["byteOffset"], view["byteLength"]
        if (view["buffer"] != 0 or type(offset) is not int or type(count) is not int
                or offset < 0 or offset % 4 or count < 1 or offset + count > buffers[0]["byteLength"]):
            raise ValueError("Invalid facial GLB runtime range.")
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError("Invalid facial GLB runtime view.") from error
    return data[start + offset:start + offset + count]


def read_morphs(directory, raw, *, validated=None, full_validation=True):
    """Read targets, or reuse a validation marker during one extraction operation.

    A cache hit returns no bytes; publication callers use fresh bounded reads.
    Playback retains descriptor/range checks; extraction also checks every delta.
    """
    morph_names(raw)
    file = paths.safe_asset_path(directory, raw.get("file")) if isinstance(raw.get("file"), str) else None
    if not file:
        raise ValueError("Animation morph data is unavailable.")
    key = None
    if validated is not None:
        descriptor = json.dumps([raw.get("sha256"), raw.get("components"), raw.get("format"), raw.get("names")], sort_keys=True,
                                separators=(",", ":"), allow_nan=False).encode()
        key = (file, _file_identity(file), hashlib.sha256(descriptor).digest())
        if key in validated:
            return None
    with open(file, "rb") as stream:
        data = stream.read(128 * 1024 * 1024 + 1)
    if len(data) > 128 * 1024 * 1024 or (full_validation and hashlib.sha256(data).hexdigest() != raw.get("sha256")):
        raise ValueError("Animation morph data is incomplete or has changed.")
    if raw.get("format") == "glb":
        data = _glb_targets(data, raw)
    elif raw.get("format") is not None:
        raise ValueError("Unsupported animation morph format.")
    components = raw.get("components")
    if not isinstance(components, list) or not 1 <= len(components) <= 4096:
        raise ValueError("Invalid animation morph components.")
    cursor, identities = 0, set()
    for component in components:
        if not isinstance(component, dict):
            raise ValueError("Invalid animation morph component.")
        identity = tuple(component.get(key) for key in ("vertex_sha256", "index_sha256"))
        if any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in identity):
            raise ValueError("Invalid morph geometry fingerprint.")
        count, targets = component.get("vertex_count"), component.get("targets")
        if (identity in identities or type(count) is not int or not 1 <= count <= 1000000
                or not isinstance(targets, list) or not 1 <= len(targets) <= 256):
            raise ValueError("Invalid morph geometry.")
        identities.add(identity)
        seen = set()
        for target in targets:
            if not isinstance(target, dict):
                raise ValueError("Invalid morph target.")
            name, offset, length = target.get("name"), target.get("offset"), target.get("count")
            if (not isinstance(name, str) or not 1 <= len(name) <= 256 or name in seen
                    or type(offset) is not int or offset != cursor
                    or type(length) is not int or not 1 <= length <= count or cursor + length * 28 > len(data)):
                raise ValueError("Invalid morph target range.")
            seen.add(name)
            if full_validation:
                rows = np.frombuffer(data, _DELTA, count=length, offset=cursor)
                vertices = rows["vertex"]
                if (vertices >= count).any() or len(np.unique(vertices)) != length or not bounded(rows["delta"]):
                    raise ValueError("Invalid morph vertex delta.")
            cursor += length * 28
    if cursor != len(data):
        raise ValueError("Invalid morph data length.")
    if key is not None and _file_identity(file) == key[1] and len(validated) < 1024:
        validated.add(key)
    return data
