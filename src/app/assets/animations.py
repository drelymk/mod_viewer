"""Lazy, contained animation libraries attached to verified Asset skeletons."""

import hashlib
import json
import math
import re
import uuid
from threading import RLock

import numpy as np

from core.games.registry import asset_spec
from app.runtime import server
from . import animation_hair, animation_keys, paths, shared_animations, verified_files
from .animation_morphs import authored_blink, bounded, idle_blink, morph_names, read_morphs, static_face_blink


_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_MAX_BYTES = 128 * 1024 * 1024


_SEQUENCE_SLACK = 1e-6


def _sequence_number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("Invalid animation sequence number.")
    return float(value)


# Libraries extracted before ``by_name`` flagged name-ordered previews in their names.
_LEGACY_BY_NAME = " (by name)"


def _sequences(raw_sequences, entries):
    """Return cleaned sequences, or [] when the key is absent or any sequence is invalid.

    ``by_name`` marks a preview paired by clip names rather than game data.
    """
    try:
        if not isinstance(raw_sequences, list) or len(raw_sequences) > 256:
            return []
        seen = set()
        sequences = []
        for raw in raw_sequences:
            if not isinstance(raw, dict):
                raise ValueError("Invalid animation sequence.")
            key = raw.get("id")
            name, cyclic, steps = raw.get("name"), raw.get("cyclic"), raw.get("steps")
            if (not isinstance(key, str) or not _ID.fullmatch(key) or key in seen or key in entries
                    or not isinstance(name, str) or not 1 <= len(name) <= 128
                    or type(cyclic) is not bool or not isinstance(steps, list) or not 2 <= len(steps) <= 64):
                raise ValueError("Invalid animation sequence.")
            by_name = raw.get("by_name", False)
            if type(by_name) is not bool:
                raise ValueError("Invalid animation sequence flag.")
            if not by_name and name.endswith(_LEGACY_BY_NAME) and len(name) > len(_LEGACY_BY_NAME):
                name, by_name = name[:-len(_LEGACY_BY_NAME)], True
            restart = _sequence_number(raw.get("restart"))
            if restart < 0:
                raise ValueError("Invalid animation sequence restart.")
            cleaned = []
            for step in steps:
                if not isinstance(step, dict):
                    raise ValueError("Invalid animation sequence step.")
                clip = step.get("clip")
                if not isinstance(clip, str) or clip not in entries:
                    raise ValueError("Invalid animation sequence clip.")
                duration = _sequence_number(entries[clip]["duration"])
                start = _sequence_number(step.get("start"))
                leave = _sequence_number(step.get("leave"))
                fade = _sequence_number(step.get("fade"))
                if (not 0 <= start < leave or leave > duration + _SEQUENCE_SLACK
                        or fade < 0 or fade > duration - leave + _SEQUENCE_SLACK):
                    raise ValueError("Invalid animation sequence step timing.")
                cleaned.append({"clip": clip, "start": start, "leave": leave, "fade": fade})
            if restart >= _sequence_number(entries[cleaned[0]["clip"]]["duration"]):
                raise ValueError("Invalid animation sequence restart.")
            # Playback crossfades into the following step (the head after the last step), so a fade
            # may never outlast that step's own leave; a cyclic restart must precede the head's leave.
            for number, step in enumerate(cleaned):
                wraps = number == len(cleaned) - 1
                following = cleaned[0] if wraps else cleaned[number + 1]
                following_start = restart if wraps and cyclic else following["start"]
                if step["fade"] > following["leave"] - following_start + _SEQUENCE_SLACK:
                    raise ValueError("Invalid animation sequence fade.")
            if cyclic and restart >= cleaned[0]["leave"]:
                raise ValueError("Invalid animation sequence restart.")
            seen.add(key)
            sequences.append({"id": key, "name": name, "cyclic": cyclic, "restart": restart, "steps": cleaned,
                              **({"by_name": True} if by_name else {})})
        return sequences
    except (ValueError, TypeError, KeyError):
        return []


def _json(file, limit=1024 * 1024):
    if not file:
        raise ValueError("Animation metadata is unavailable.")
    with open(file, "rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Animation metadata is too large.")
    return json.loads(data)


def _valid_transforms(data, size, width):
    """Bounded rows whose rotation quaternions are unit length within 0.001.

    Summing the squares left to right in float64 matches the scalar check exactly.
    """
    rows = np.frombuffer(data, "<f4", count=size // 4).reshape(-1, width)
    if not bounded(rows):
        return False
    q = rows[:, 3:7].astype(np.float64)
    length = q[:, 0] * q[:, 0] + q[:, 1] * q[:, 1] + q[:, 2] * q[:, 2] + q[:, 3] * q[:, 3]
    return bool((np.abs(length - 1) <= 0.001).all())


def _root_motion_bone(value, bones):
    """The bone whose local space holds a clip's root-motion track, or None without one."""
    if value is None:
        return None
    bone = value.get("bone") if isinstance(value, dict) and set(value) == {"bone"} else None
    if type(bone) is not int or not 0 <= bone < bones:
        raise ValueError("Animation root motion does not match the loaded rig.")
    return bone


def _read_clip(directory, entry, rig, *, validated_morphs=None, full_validation=True, skeletal_only=False):
    """Read bounded playback data, with full validation for extraction.

    ``skeletal_only`` leaves the morph weights unread (``morph_data`` is None): the caller's meshes are not
    the ones the clip's morph targets were captured on."""
    raw = _json(paths.safe_asset_path(directory, entry["file"]))
    if not isinstance(raw, dict):
        raise ValueError("Invalid animation metadata.")
    frames, bones, duration = raw.get("frame_count"), raw.get("bone_count"), raw.get("duration")
    width = {"frame-major-tq-f32le": 7, "frame-major-tqs-f32le": 10}.get(raw.get("layout"))
    if (raw.get("format") != "mod-viewer-animation" or type(raw.get("version")) is not int or raw["version"] not in (1, 2)
            or raw.get("coordinate_space") != "asset" or width != (7 if raw["version"] == 1 else 10)
            or raw.get("skeleton_id") != rig["id"]
            or type(frames) is not int or not 2 <= frames <= 60000
            or type(bones) is not int or bones != len(rig["bones"])
            or duration != entry["duration"] or type(duration) not in (int, float)
            or not math.isfinite(duration) or not 0 < duration <= 3600):
        raise ValueError("Animation does not match the loaded rig.")
    # ``storage: "keyed"`` keeps one full-skeleton rest frame plus per-frame rows of the keyed
    # bones only; every other bone holds its rest row. Readers expand it to the full layout.
    keyed = None
    if raw.get("storage") is not None:
        keyed = animation_keys.bone_list(raw.get("keyed_bones"), bones)
        if raw["storage"] != "keyed" or raw["version"] != 2 or not keyed or len(keyed) == bones:
            raise ValueError("Animation does not match the loaded rig.")
    bone_size = frames * bones * width * 4
    stored_size = bone_size if keyed is None else (bones + frames * len(keyed)) * width * 4
    names = morph_names(raw.get("morphs"))
    morph_size = frames * len(names) * 4
    # An optional per-frame MotionT.xyz/MotionQ.xyzw track follows the morph weights.
    motion = _root_motion_bone(raw.get("root_motion"), bones)
    tail = morph_size + (frames * 7 * 4 if motion is not None else 0)
    if bone_size + tail > _MAX_BYTES:
        raise ValueError("Animation data is too large.")
    size = stored_size + tail
    file = raw.get("data_file")
    path = paths.safe_asset_path(directory, file) if isinstance(file, str) else None
    if not path:
        raise ValueError("Animation data is unavailable.")
    with open(path, "rb") as stream:
        data = stream.read(size + 1)
    if len(data) != size or (full_validation and hashlib.sha256(data).hexdigest() != raw.get("sha256")):
        raise ValueError("Animation data is incomplete or has changed.")
    if full_validation and not _valid_transforms(data, stored_size, width):
        raise ValueError("Animation contains invalid transforms.")
    if full_validation and motion is not None and not _valid_transforms(data[stored_size + morph_size:], frames * 7 * 4, 7):
        raise ValueError("Animation contains an invalid root-motion track.")
    morph_data = None
    if names and not skeletal_only:
        if full_validation and not bounded(np.frombuffer(data, "<f4", count=morph_size // 4, offset=stored_size)):
            raise ValueError("Animation contains invalid morph weights.")
        morph_data = read_morphs(directory, raw["morphs"], validated=validated_morphs, full_validation=full_validation)
    if keyed is not None:
        rest = np.frombuffer(data, "<f4", count=bones * width).reshape(bones, width)
        rows = np.frombuffer(data, "<f4", count=frames * len(keyed) * width,
                             offset=bones * width * 4).reshape(frames, len(keyed), width)
        # Release every writable view before publishing the immutable buffer.
        from io import BytesIO
        with BytesIO() as expanded:
            expanded.seek(bone_size + tail - 1)
            expanded.write(b"\0")
            with expanded.getbuffer() as buffer:
                full = np.frombuffer(buffer, "<f4", count=bone_size // 4).reshape(frames, bones, width)
                full[:] = rest
                full[:, keyed] = rows
                del full
                buffer[bone_size:] = memoryview(data)[stored_size:]
            data = expanded.getvalue()
    return raw, data, morph_data


def compact_clip(data, frames, bones, keyed, width=10):
    """Keyed-only storage of a full frame-major clip, or None when it would not be lossless or smaller.

    Every bone outside ``keyed`` must hold the same row in all frames; ``data`` may carry morph and
    root-motion tracks after the bone table, which are kept unchanged.
    """
    keyed = animation_keys.bone_list(keyed, bones)
    if not keyed or len(keyed) == bones:
        return None
    size = frames * bones * width * 4
    table = np.frombuffer(data, "<f4", count=frames * bones * width).reshape(frames, bones, width)
    others = np.setdiff1d(np.arange(bones), keyed)
    if not np.array_equal(table[:, others], np.broadcast_to(table[:1, others], (frames, len(others), width))):
        return None
    return table[0].tobytes() + np.ascontiguousarray(table[:, keyed]).tobytes() + data[size:]


def read_clip(directory, entry, rig, *, validated_morphs=None, full_validation=True):
    """Validate one contained clip without publishing it; ``full_validation=False`` for clips just validated."""
    raw, data, _morph_data = _read_clip(directory, entry, rig, validated_morphs=validated_morphs,
                                        full_validation=full_validation)
    return raw, data


_LAYER_FILE = re.compile(r"SharedLayers/[0-9a-f]{32}\.bin")


def _shared_layers(raw, bone_count):
    """The Asset's baked ribbon layers for shared clips by (library, clip); invalid data yields none."""
    try:
        masks = raw.get("shared_layer_masks", [])
        layers = raw.get("shared_layers", [])
        if not isinstance(masks, list) or not isinstance(layers, list) or len(masks) > 4096 or len(layers) > 4096:
            return {}
        masks = [animation_keys.bone_list(mask, bone_count) for mask in masks]
        if any(not mask for mask in masks):
            return {}
        result = {}
        for layer in layers:
            library, clip, mask = layer.get("library"), layer.get("clip"), layer.get("mask")
            fingerprint, file, frames = layer.get("fingerprint"), layer.get("file"), layer.get("frame_count")
            if (not isinstance(library, str) or not shared_animations.LIBRARY_NAME.fullmatch(library)
                    or not isinstance(clip, str) or not _ID.fullmatch(clip)
                    or not isinstance(fingerprint, str) or not isinstance(file, str) or not _LAYER_FILE.fullmatch(file)
                    or type(frames) is not int or not 2 <= frames <= 60000
                    or type(mask) is not int or not 0 <= mask < len(masks) or (library, clip) in result):
                return {}
            result[library, clip] = dict(fingerprint=fingerprint, file=file, frame_count=frames, bone_ids=masks[mask])
        return result
    except (AttributeError, TypeError):
        return {}


def _read_shared_clip(library, entry, rig, animation_dir=None):
    """Read a source-skeleton clip, map it onto the loaded rig's proven joints and add the Asset's ribbon layer."""
    # Morph targets belong to one mesh capture, so only targets extracted from this skin's own mesh apply: they
    # bind to its vertices under its own fingerprints, with the weight columns of the original's clip. Any
    # other shared clip (another character's library, or a skin extracted without targets) plays skeletal only.
    own = library.get("skin_morphs")
    raw, data, _ = _read_clip(library["directory"], entry, library["source"], full_validation=False, skeletal_only=True)
    if raw["version"] != 1 or raw.get("root_motion") is not None:
        raise ValueError("Shared animations carry only skeletal tracks.")
    morphs = raw.pop("morphs", None)
    names = morph_names(morphs) if own is not None else []
    if raw["frame_count"] * (len(rig["bones"]) * 28 + len(names) * 4) > _MAX_BYTES:
        raise ValueError("Animation data is too large.")
    layer = entry.get("layer")
    if layer is not None and raw["frame_count"] * len(layer["bone_ids"]) * 28 > _MAX_BYTES:
        raise ValueError("Animation data is too large.")
    morph_data, tail = None, b""
    if names:
        raw["morphs"] = {**own, "names": names}
        if "native_morph_bytes" in library:
            morph_data = library["native_morph_bytes"]
        else:
            morph_data = read_morphs(animation_dir, raw["morphs"], full_validation=False)
        # The weight columns follow the bone table (root motion is refused above).
        tail = data[raw["frame_count"] * raw["bone_count"] * 28:]
    keyed = animation_keys.bone_list(raw.get("keyed_bones"), raw["bone_count"])
    mapping = library["mapping"]
    # Bones an original's clip drives with a ribbon layer of its own belong to its skeleton's chains, never to this rig.
    excluded = entry.get("excluded")
    if keyed is not None and excluded:
        keyed = [bone for bone in keyed if bone not in excluded]
    if keyed is None or not shared_animations.structural_bones(library["source"]["bones"], keyed) <= set(mapping):
        raise ValueError("Shared animation does not match the loaded rig.")
    frames = shared_animations.retarget(data, raw["frame_count"], library, rig)
    held = sorted(mapping[bone] for bone in excluded or () if bone in mapping)
    if held:
        frames[:, held] = [[*rig["bones"][bone]["translation"], *rig["bones"][bone]["rotation"]] for bone in held]
    keyed = {mapping[bone] for bone in keyed if bone in mapping}
    # A bone whose rest pose differs between the two meshes holds this rig's rest in clips that do not key it.
    unkeyed = sorted(set(library.get("moved", ())) - keyed)
    if unkeyed:
        frames[:, unkeyed] = [[*rig["bones"][bone]["translation"], *rig["bones"][bone]["rotation"]] for bone in unkeyed]
    if layer is not None:
        if layer["frame_count"] != raw["frame_count"] or not animation_dir:
            raise ValueError("The ribbon layer does not match its shared animation.")
        bones = layer["bone_ids"]
        size = raw["frame_count"] * len(bones) * 28
        path = paths.safe_asset_path(animation_dir, layer["file"])
        if not path:
            raise ValueError("The ribbon layer is unavailable.")
        with open(path, "rb") as stream:
            rows = stream.read(size + 1)
        if len(rows) != size:
            raise ValueError("The ribbon layer is incomplete or has changed.")
        frames[:, bones] = np.frombuffer(rows, "<f4").reshape(raw["frame_count"], len(bones), 7)
        keyed.update(bones)
    raw = {**raw, "skeleton_id": rig["id"], "bone_count": len(rig["bones"]), "keyed_bones": sorted(keyed)}
    return raw, frames.tobytes() + tail, morph_data


_PROP_FILE = re.compile(r"Props/[0-9a-f]{32}\.bin")
PROP_LAYOUT = "prop-v1"
# Per vertex: f32 position/normal/uv record (32 bytes), u16x4 joints, f32x4 weights; then u32 indices.
_PROP_VERTEX_BYTES = 56
# Each material section is one prop; geometry stays within the extractors' byte budgets.
MAX_PROPS = 64
MAX_PROP_VERTICES = 250000
MAX_PROP_INDICES = 1500000
_PROP_TEXTURE_FILE = re.compile(r"Props/[0-9a-f]{32}\.dds")
# Roles the viewer's game material binds; extraction maps the game's texture slots onto them.
_PROP_TEXTURE_ROLES = ("diffuse", "light_map", "material_map", "normal_map")
_MAX_PROP_TEXTURE_BYTES = 96 * 1024 * 1024
# Animated props carry their own skeleton: per paired clip, frame-major f32 records of
# each prop bone's asset-space transform (xyz translation, xyzw quaternion) relative to
# its placement (a socket's rest pose); the socket's clip motion is applied on top.
# Each track carries the clip window it shows in (``start``/``end`` seconds); its
# animation plays from the window's start and holds its last frame.
PROP_TRACK_LAYOUT = "prop-track-v1"
# Scaling props (objects that grow in or shrink away) store each bone's full asset-space
# affine delta instead: f32 3x4 rows (row-major), the same placement-relative transform.
PROP_AFFINE_TRACK_LAYOUT = "prop-track-v2"
_PROP_TRACK_BYTES = {PROP_TRACK_LAYOUT: 28, PROP_AFFINE_TRACK_LAYOUT: 48}
MAX_PROP_BONES = 256
MAX_PROP_TRACKS = 1024
MAX_PROP_TRACK_BYTES = 128 * 1024 * 1024
# A rigid prop may show only inside clip windows: each clip lists its [start, end] seconds.
MAX_PROP_WINDOWS = 64
_DIGEST = re.compile(r"[0-9a-f]{64}")


def pack_prop(positions, normals, texcoords, joints, weights, triangles):
    """``PROP_LAYOUT`` bytes: per-vertex f32 position/normal/uv records, u16x4 rig joints,
    f32x4 weights, then u32 triangle indices."""
    return b"".join([
        np.hstack([positions, normals, texcoords]).astype("<f4").tobytes(),
        np.asarray(joints).astype("<u2").tobytes(),
        np.asarray(weights).astype("<f4").tobytes(),
        np.asarray(triangles).astype("<u4").tobytes(),
    ])


def _listed_name(asset_type, entry):
    """The dropdown name of a catalog entry; the stored name, clip id and files are unchanged.

    The Asset type's profile ``clip_label_pattern`` selects the listed label from the stored name (ZZZ
    ``<Avatar family>_Ani_<label>``, NTE ``char_<character>_<label>``); other names list as stored. A shared
    clip keeps its library folder: ``<library label> / <clip label>``, the clip part labelled the same way."""
    shared = entry.get("shared")
    clip = _clip_label(asset_type, entry["clip_name"] if shared else entry["name"])
    return f"{shared['label']} / {clip}"[:128] if shared else clip


def _clip_label(asset_type, name):
    spec = asset_spec(asset_type)
    pattern = spec.clip_label_pattern if spec is not None else None
    match = pattern.fullmatch(name) if pattern is not None else None
    return match.group(1) if match else name


def _props(raw):
    """The catalog's game props (shown during clip playback); invalid data yields none."""
    try:
        props = raw.get("props", [])
        if not isinstance(props, list) or len(props) > MAX_PROPS:
            return {}
        result = {}
        for prop in props:
            key, name, file = prop.get("id"), prop.get("name"), prop.get("file")
            vertices, indices, digest = prop.get("vertex_count"), prop.get("index_count"), prop.get("sha256")
            if (not isinstance(key, str) or not _ID.fullmatch(key) or key in result
                    or not isinstance(name, str) or not 1 <= len(name) <= 128
                    or not isinstance(file, str) or not _PROP_FILE.fullmatch(file) or prop.get("layout") != PROP_LAYOUT
                    or type(vertices) is not int or not 0 < vertices <= MAX_PROP_VERTICES
                    or type(indices) is not int or not 0 < indices <= MAX_PROP_INDICES or indices % 3
                    or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
                return {}
            textures = prop.get("textures", {})
            if not isinstance(textures, dict) or any(
                    role not in _PROP_TEXTURE_ROLES or not isinstance(texture, dict)
                    or not isinstance(texture.get("file"), str) or not _PROP_TEXTURE_FILE.fullmatch(texture["file"])
                    or not isinstance(texture.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", texture["sha256"])
                    for role, texture in textures.items()):
                return {}
            animated = _prop_animation(prop)
            if animated is None:
                return {}
            visible = _prop_windows(prop)
            if visible is None:
                return {}
            result[key] = dict(id=key, name=name, file=file, vertex_count=vertices, index_count=indices, sha256=digest,
                               textures={role: dict(file=texture["file"], sha256=texture["sha256"])
                                         for role, texture in textures.items()}, **animated,
                               **({"visible": visible} if visible else {}))
        return result
    except (AttributeError, TypeError):
        return {}


def _original_props(library):
    """The original's animated props on *library*'s clips, read from the original's folder in place.

    A prop's tracks are keyed by the original's clip ids and its socket is a bone of the original's rig:
    a track moves to the catalog id of the shared clip it was baked for and the socket to the bone it
    maps to. A prop whose socket does not map, or whose rest pose differs on this rig (``moved``), is left
    out; so is a rigid prop, whose joints index the original's rig bones.
    """
    shown = {clip["id"] for clip in library["clips"]}
    result = {}
    for prop in _props(dict(props=library.get("props"))).values():
        tracks = {shared_animations.catalog_id(library["name"], clip): track
                  for clip, track in prop.get("tracks", {}).items() if clip in shown}
        socket = prop.get("socket")
        if not tracks or (socket is not None and (socket not in library["mapping"] or library["mapping"][socket] in library.get("moved", ()))):
            continue
        key = f"{library['name']}-{prop['id']}"
        result[key] = dict(prop, id=key, tracks=tracks, directory=library["directory"],
                           **({} if socket is None else {"socket": library["mapping"][socket]}))
    return result


def _prop_windows(prop):
    """A rigid prop's clip windows {clip: [[start, end], ...]}; {} when absent, None when invalid.

    Only a rigid prop has windows: an animated prop (with ``tracks``) never carries them.
    """
    if "visible" not in prop:
        return {}
    raw = prop["visible"]
    if "tracks" in prop or not isinstance(raw, dict) or not 0 < len(raw) <= MAX_PROP_TRACKS:
        return None
    result = {}
    for clip, windows in raw.items():
        if (not isinstance(clip, str) or not _ID.fullmatch(clip) or not isinstance(windows, list)
                or not 1 <= len(windows) <= MAX_PROP_WINDOWS):
            return None
        cleaned = []
        for window in windows:
            if (not isinstance(window, list) or len(window) != 2
                    or any(type(value) not in (int, float) or not math.isfinite(value) for value in window)):
                return None
            start, end = float(window[0]), float(window[1])
            if not 0 <= start <= end <= 3600 or (cleaned and start <= cleaned[-1][1]):
                return None
            cleaned.append([start, end])
        result[clip] = cleaned
    return result


def _prop_animation(prop):
    """An animated prop's socket, skeleton size and clip tracks; {} for a rigid prop, None when invalid.

    An animated prop's socket is a rig bone, or null for the character mesh's origin.
    """
    socket, bones, tracks = prop.get("socket"), prop.get("bone_count"), prop.get("tracks")
    layout = prop.get("track_layout", PROP_TRACK_LAYOUT)
    if tracks is None:
        return {} if socket is None and bones is None and "track_layout" not in prop else None
    if (layout not in _PROP_TRACK_BYTES or (socket is not None and (type(socket) is not int or socket < 0)) or type(bones) is not int or not 0 < bones <= MAX_PROP_BONES
            or not isinstance(tracks, dict) or not 0 < len(tracks) <= MAX_PROP_TRACKS or any(
                not isinstance(clip, str) or not _ID.fullmatch(clip) or not isinstance(track, dict)
                or not isinstance(track.get("file"), str) or not _PROP_FILE.fullmatch(track["file"])
                or not isinstance(track.get("sha256"), str) or not _DIGEST.fullmatch(track["sha256"])
                or type(track.get("frame_count")) is not int or not 1 < track["frame_count"] <= 60000
                or type(track.get("duration")) not in (int, float) or not 0 < track["duration"] <= 3600
                or type(track.get("start")) not in (int, float) or type(track.get("end")) not in (int, float)
                or not 0 <= track["start"] < track["end"] <= 3600
                for clip, track in tracks.items())):
        return None
    return dict(socket=socket, bone_count=bones, track_layout=layout, tracks={
        clip: {key: track[key] for key in ("file", "sha256", "frame_count", "duration", "start", "end")}
        for clip, track in tracks.items()})


def _read_prop_tracks(directory, prop, clips):
    """One blob of the prop's checksummed, bounded tracks for the session's ``clips``,
    and clip id -> {offset, frame_count, duration, start, end} into it."""
    blobs, index, offset = [], {}, 0
    for clip, track in sorted(prop["tracks"].items()):
        if clip not in clips:
            continue
        size = track["frame_count"] * prop["bone_count"] * _PROP_TRACK_BYTES[prop["track_layout"]]
        path = paths.safe_asset_path(directory, track["file"])
        if not path or offset + size > MAX_PROP_TRACK_BYTES:
            raise ValueError("The prop animation is unavailable.")
        with open(path, "rb") as stream:
            data = stream.read(size + 1)
        if len(data) != size or hashlib.sha256(data).hexdigest() != track["sha256"] or not bounded(np.frombuffer(data, "<f4")):
            raise ValueError("The prop animation is incomplete or has changed.")
        blobs.append(data)
        index[clip] = dict(offset=offset, **{key: track[key] for key in ("frame_count", "duration", "start", "end")})
        offset += size
    return b"".join(blobs), index


def _read_prop(directory, prop, bone_count):
    """Bounded, checksummed prop geometry whose joints and triangles stay in range.

    An animated prop's joints index its own skeleton and its socket a ``bone_count`` rig bone.
    """
    if "tracks" in prop and prop["socket"] is not None and prop["socket"] >= bone_count:
        raise ValueError("The prop does not match the loaded rig.")
    vertices, indices = prop["vertex_count"], prop["index_count"]
    size = vertices * _PROP_VERTEX_BYTES + indices * 4
    path = paths.safe_asset_path(directory, prop["file"])
    if not path:
        raise ValueError("The prop geometry is unavailable.")
    with open(path, "rb") as stream:
        data = stream.read(size + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != prop["sha256"]:
        raise ValueError("The prop geometry is incomplete or has changed.")
    records = np.frombuffer(data, "<f4", count=vertices * 8)
    joints = np.frombuffer(data, "<u2", count=vertices * 4, offset=vertices * 32)
    weights = np.frombuffer(data, "<f4", count=vertices * 4, offset=vertices * 40)
    triangles = np.frombuffer(data, "<u4", count=indices, offset=vertices * 56)
    if (not bounded(records) or not bounded(weights) or int(joints.max()) >= prop.get("bone_count", bone_count)
            or int(triangles.max()) >= vertices):
        raise ValueError("The prop geometry does not match the loaded rig.")
    return data


def _prop_textures(directory, prop):
    """Checksummed prop texture paths by role; a changed or missing texture is left out."""
    result = {}
    for role, texture in prop["textures"].items():
        path = paths.safe_asset_path(directory, texture["file"])
        if not path:
            continue
        # Prop textures are large and every model load of the Asset checks them again.
        if verified_files.sha256_matches(path, texture["sha256"], _MAX_PROP_TEXTURE_BYTES):
            result[role] = path
    return result


MAX_CATALOG_CLIPS = 1024


def read_catalog(animation_dir, manifest, rig):
    """Validate a local catalog before playback or publication."""
    raw = _json(manifest)
    if (not isinstance(raw, dict) or raw.get("format") != "mod-viewer-animations" or type(raw.get("version")) is not int or raw["version"] != 1
            or raw.get("skeleton_id") != rig["id"] or not isinstance(raw.get("clips"), list)
            or len(raw["clips"]) > MAX_CATALOG_CLIPS):
        return None, {}, None
    entries = {}
    for entry in raw["clips"]:
        if not isinstance(entry, dict):
            raise ValueError("Invalid animation catalog.")
        if not _valid_entry(entry, str(animation_dir)) or entry["id"] in entries:
            raise ValueError("Invalid animation catalog entry.")
        entries[entry["id"]] = dict(entry)
    return animation_dir, entries, raw


def _valid_entry(entry, directory):
    """Whether a catalog entry has a usable id, name, duration and file."""
    key, name, file, duration = entry.get("id"), entry.get("name"), entry.get("file"), entry.get("duration")
    return bool(isinstance(key, str) and _ID.fullmatch(key)
                and isinstance(name, str) and 1 <= len(name) <= 128
                and type(duration) in (int, float) and math.isfinite(duration) and 0 < duration <= 3600
                and isinstance(file, str) and paths.safe_asset_path(directory, file))


def _facial_layers(raw, directory, entries):
    """The manifest's valid facial layers by id; invalid ones are skipped."""
    layers = raw.get("facial_layers") if raw else None
    if not isinstance(layers, list) or len(layers) > 1024:
        return {}
    facial = {}
    for layer in layers:
        if (isinstance(layer, dict) and _valid_entry(layer, directory)
                and layer["id"] not in entries and layer["id"] not in facial
                and layer.get("additive") in ("local", "mesh")
                and isinstance(layer.get("group"), str) and len(layer["group"]) <= 256):
            facial[layer["id"]] = {k: layer[k] for k in ("id", "name", "group", "file", "duration", "additive")}
    return facial


def _release(session):
    for url in (*session["urls"], *session["face_urls"], *session["prop_urls"]):
        server.release_geometry(url)
    server.release_texture_publication(session["prop_textures"])


def _blink_source(morphs):
    """``(morphs, blink)`` when a ``morphs`` document names a usable eye-closing shape, else None."""
    try:
        blink = idle_blink(morphs)
        if blink:
            morph_names(morphs)
            return morphs, blink
    except (ValueError, TypeError, KeyError):
        pass
    return None


def _layer_blink_source(session):
    """``(morphs, blink)`` from the facial layers the game authored as blinks, else None.

    A ``_Blink`` name only nominates a layer; its weights must move the eye-closing shapes
    (``authored_blink``). Every nominated layer must share one set of sparse targets.
    """
    morphs, samples = None, []
    for layer in session["facial"].values():
        if not layer["name"].casefold().endswith("_blink"):
            continue
        try:
            raw, data, _ = _read_clip(session["directory"], layer, session["rig"], full_validation=False,
                                      skeletal_only=True)
            source = raw.get("morphs")
            names = morph_names(source)
            if not names or raw.get("layout") != "frame-major-tqs-f32le":
                continue
            targets = {key: value for key, value in source.items() if key != "names"}
            if morphs is None:
                morphs = targets
            elif targets != morphs:
                return None
            frames = raw["frame_count"]
            weights = np.frombuffer(data, "<f4", count=frames * len(names), offset=frames * raw["bone_count"] * 40)
            samples.append((names, weights.reshape(frames, len(names))))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    blink = authored_blink(morphs["components"], samples) if morphs else None
    if not blink:
        return None
    morphs = {**morphs, "names": blink}
    morph_names(morphs)
    return morphs, (blink, None)


def _idle_face(session):
    """Blink shapes shared by a library, for clips that carry no facial curves.

    The manifest's ``idle_face`` (a clip ``morphs`` document) wins; otherwise the first catalog
    clip whose sparse targets include an eye-closing shape supplies the shared target data, and
    the clip's own bones and weights are unused. Failing both, the game's own blink facial
    layers prove the eye-closing shapes (``_layer_blink_source``).
    Any problem leaves the clip without an idle face rather than failing it.
    """
    try:
        source = session.get("idle_source")
        if source is None:
            source = _blink_source(session.get("idle_face"))
            if source is None:
                for entry in session["entries"].values():
                    if entry.get("shared"):
                        continue
                    try:
                        source = _blink_source(_json(paths.safe_asset_path(session["directory"], entry["file"]))["morphs"])
                    except (OSError, ValueError, TypeError, KeyError):
                        continue
                    if source:
                        break
            if source is None:
                source = _layer_blink_source(session)
            source = session["idle_source"] = source or False
        if not source:
            return None
        morphs, (names, scales) = source
        data = read_morphs(session["directory"], morphs, full_validation=False)
        descriptor = dict(names=names, components=morphs["components"])
        if scales is not None:
            descriptor["scales"] = scales
        return descriptor, data
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None


def _id_list(value, message, limit):
    """``value`` itself when it is a list or tuple of at most ``limit`` strings, else ValueError."""
    if not isinstance(value, (list, tuple)) or len(value) > limit or not all(isinstance(item, str) for item in value):
        raise ValueError(message)
    return value


class AnimationSessions:
    def __init__(self):
        self._lock = RLock()
        self._props_lock = RLock()
        self._sessions = {}

    def __contains__(self, token):
        with self._lock:
            return token in self._sessions

    def clear(self):
        with self._lock:
            for session in self._sessions.values():
                _release(session)
            self._sessions.clear()

    @staticmethod
    def _asset_catalog(root, asset, rig):
        """The Asset's own clips, or no entries when it has no catalog for this rig."""
        directory = paths.safe_asset_dir(root, asset)
        animation_dir = paths.safe_asset_dir(directory, "Animation") if directory else None
        manifest = paths.safe_asset_path(animation_dir, "manifest.json") if animation_dir else None
        if not manifest:
            return None, {}, None
        return read_catalog(animation_dir, manifest, rig)

    def catalog(self, root, asset, rig, is_current, asset_type=None, *, original_root=None):
        """Issue opaque clip IDs only after the caller proved its loaded rig.

        ``asset_type`` only affects the names listed for the Asset's own clips (see ``_listed_name``).
        ``original_root`` is the registered Asset Folder holding the original a skin's pointer names, for an
        Asset built outside any registered folder (a package mod view); it defaults to *root*."""
        return self._catalog(root, asset, rig, is_current, asset_type, original_root)

    def direct_catalog(self, rig, is_current, library, physics, morphs, asset_type):
        """Attach a verified original library to a native preview without a preview manifest."""
        return self._catalog(None, None, rig, is_current, asset_type, None, direct=(library, physics, morphs))

    def _catalog(self, root, asset, rig, is_current, asset_type, original_root, *, direct=None):
        empty = {"animations": [], "animation_session": None, "animation_sequences": []}
        try:
            if direct is None:
                animation_dir, entries, raw = self._asset_catalog(root, asset, rig)
                libraries = shared_animations.discover(root, rig)
                origin = shared_animations.from_original(original_root or root, raw.get("original"), rig) if raw else None
            else:
                library, physics_fields, morphs = direct
                if not library:
                    return empty
                # Keep all session-specific additions off the cacheable library.
                origin = dict(library)
                animation_dir, entries, raw, libraries = None, {}, dict(physics_fields), []
                if morphs:
                    raw["morph_targets"] = {"components": morphs["components"]}
                    origin["native_morph_bytes"] = morphs["data"]
            runtime = animation_keys.bone_list(raw.get("runtime_bones"), len(rig["bones"])) if raw else None
            # Game physics chains replace the key-statistics guess. Playback also checks
            # the clip's sampled tracks before applying them.
            physics = (animation_keys.bone_list(raw.get("physics_bones"), len(rig["bones"])) or []) if raw else []
            if physics:
                runtime = physics
            # Their per-bone game settings, when every entry is usable; otherwise the generic spring drives them.
            chains = animation_keys.chain_settings(raw.get("physics_settings"), physics) if physics else None
            chains = {bone: entry for bone, entry in zip(physics, chains or ()) if entry is not None}
            layers = _shared_layers(raw, len(rig["bones"])) if raw else {}
            layer_bones = (animation_keys.bone_list(raw.get("layer_bones"), len(rig["bones"])) or []) if raw else []
            props = _props(raw) if raw else {}
            if origin:
                # The skin's own mesh carries the face targets (see ``_read_shared_clip``).
                origin["skin_morphs"] = raw.get("morph_targets")
                libraries.insert(0, origin)
                # The original's props play on its shared clips; all or none, so the cap never drops half.
                shared_props = _original_props(origin)
                if len(props) + len(shared_props) <= MAX_PROPS:
                    props.update(shared_props)
            for library in libraries:
                targets = set(library["mapping"].values())
                # Shared clips drive the Asset's runtime and layer-authored chains with physics where no
                # baked layer covers them; mapped body joints always follow the clip. The original's own clips
                # leave its runtime bones to physics, as they do for the original.
                own = library.get("runtime")
                library["secondary_pool"] = sorted((physics or own) if own is not None
                                                   else (set(runtime or ()) | set(layer_bones)) - targets)
                for clip in library["clips"]:
                    key = shared_animations.catalog_id(library["name"], clip["id"])
                    if key in entries or len(entries) >= 4096:
                        continue
                    entry = dict(id=key, name=f"{library['label']} / {clip['name']}"[:128], file=clip["file"],
                                 duration=clip["duration"], shared=library, clip_name=clip["name"],
                                 excluded=clip.get("excluded", ()))
                    layer = layers.get((library["name"], clip["id"]))
                    # A layer baked against an older library build, or one overlapping the body, never applies.
                    if (layer is not None and layer["fingerprint"] == library["fingerprint"]
                            and not shared_animations.body_targets(library, clip).intersection(layer["bone_ids"])):
                        entry["layer"] = layer
                    entries[key] = entry
            # A skin's own manifest has no sequences; it lists the original's under the shared clip ids.
            sequences = _sequences(origin["sequences"] if origin else raw.get("sequences") if raw else None, entries)
            if not entries or not is_current():
                return empty
            facial = _facial_layers(raw, animation_dir, entries)
            # Some archive games key every hair bone even when the entire local
            # track is held. Prove hair ownership from the captured material
            # ancestry before considering those tracks for procedural motion.
            hair = []
            dynamic = []
            spec = asset_spec(asset_type) if direct is None and isinstance(asset_type, str) else None
            effects = spec.archive_effects if spec else None
            if effects and not physics:
                directory = paths.safe_asset_dir(root, asset)
                hair, dynamic = animation_hair.asset_motion_candidates(
                    directory, rig, effects["parents"].get("hair"), spec.extraction)
            token = uuid.uuid4().hex
            with self._lock:
                if len(self._sessions) >= 32:
                    _release(self._sessions.pop(next(iter(self._sessions))))
                self._sessions[token] = dict(directory=animation_dir, entries=entries, rig=rig,
                                              is_current=is_current, urls=set(), face_urls=set(), facial=facial,
                                              runtime=runtime, physics=physics, chains=chains,
                                              hair=hair, dynamic=dynamic,
                                              props=props, prop_urls=[], prop_textures=None,
                                              idle_face=raw.get("idle_face") if raw else None)
            return {"animation_session": token,
                    "animations": [{"id": e["id"], "name": _listed_name(asset_type, e), "duration": e["duration"],
                                    # ``clip`` is the shared clip's label without its library folder.
                                    **({"shared": True, "clip": _clip_label(asset_type, e["clip_name"])}
                                       if e.get("shared") else {})}
                                   for e in entries.values()],
                    **({"facial_layers": [{k: layer[k] for k in ("id", "name", "group", "duration")}
                                          for layer in facial.values()]} if facial else {}),
                    "animation_sequences": sequences,
                    "animation_props": [{"id": prop["id"], "name": prop["name"]} for prop in props.values()]}
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            return empty

    def load_props(self, token, clips=None, loaded=None):
        """Publish the props that show in the requested clips.

        ``clips`` (at most one ID per session clip) limits the call to those session clips; unknown IDs are
        dropped. ``None`` means every session clip. ``loaded`` (at most 64 prop IDs) names props
        the caller already holds geometry for: those are published with their track and windows
        only, without ``data`` or ``textures``. ``None`` means none are held. Each call publishes
        fresh single-use URLs and releases the previous call's, so calls are serialized. Textures
        go through one session texture publication released with the session. An animated prop
        without a track for any requested clip is left out. A rig prop with clip windows is left
        out when no requested clip shows it."""
        try:
            with self._props_lock:
                with self._lock:
                    session = self._sessions.get(token) if isinstance(token, str) else None
                    if not session or not session["is_current"]():
                        raise ValueError("The animation preview is no longer active.")
                    props = list(session["props"].values())
                    available = set(session["entries"])
                    requested = available if clips is None else set(
                        _id_list(clips, "Choose animations from the current Asset.", len(available))) & available
                    held = set() if loaded is None else {
                        prop_id for prop_id in _id_list(loaded, "Invalid loaded props.", MAX_PROPS)
                        if prop_id in session["props"]}
                items = []
                for prop in props:
                    # A prop shared from an original is read from the original's folder.
                    directory = prop.get("directory", session["directory"])
                    tracks = _read_prop_tracks(directory, prop, requested) if "tracks" in prop else None
                    if tracks is not None and not tracks[1]:
                        continue
                    windows = None
                    if "visible" in prop:
                        windows = {clip: value for clip, value in prop["visible"].items() if clip in requested}
                        if not windows:
                            continue
                    if prop["id"] in held:
                        if tracks is None and windows is None:
                            continue
                        geometry, textures = None, {}
                    else:
                        geometry = _read_prop(directory, prop, len(session["rig"]["bones"]))
                        textures = _prop_textures(directory, prop)
                    items.append((prop, geometry, textures, tracks, windows))
                with self._lock:
                    if self._sessions.get(token) is not session or not session["is_current"]():
                        raise ValueError("The animation preview is no longer active.")
                    if session["prop_textures"] is None and any(textures for _prop, _data, textures, _tracks, _windows in items):
                        publication = server.begin_texture_publication()
                        publication.commit(replace=False)
                        session["prop_textures"] = publication
                    for url in session["prop_urls"]:
                        server.release_geometry(url)
                    session["prop_urls"] = []
                    result = []
                    for prop, geometry, textures, tracks, windows in items:
                        item = {"id": prop["id"], "name": prop["name"], "layout": PROP_LAYOUT,
                                "vertex_count": prop["vertex_count"], "index_count": prop["index_count"]}
                        if geometry is not None:
                            url = server.publish_geometry(geometry, replace=False)
                            session["prop_urls"].append(url)
                            urls = {role: session["prop_textures"].register(path, role) for role, path in textures.items()}
                            item["data"] = {"url": url, "length": len(geometry)}
                            item["textures"] = {role: url for role, url in urls.items() if url}
                        if windows is not None:
                            item["visible"] = windows
                        if tracks is not None:
                            track_url = server.publish_geometry(tracks[0], replace=False)
                            session["prop_urls"].append(track_url)
                            item.update(socket=prop["socket"], bone_count=prop["bone_count"], tracks={
                                "layout": prop["track_layout"], "url": track_url, "length": len(tracks[0]), "clips": tracks[1]})
                        result.append(item)
            return {"status": "ok", "props": result}
        except (OSError, ValueError, TypeError, KeyError) as error:
            return {"status": "error", "error": str(error)}

    def load(self, token, clip_id):
        try:
            with self._lock:
                session = self._sessions.get(token) if isinstance(token, str) else None
                if not session or not session["is_current"]():
                    raise ValueError("The animation preview is no longer active.")
                facial = session["facial"].get(clip_id) if isinstance(clip_id, str) else None
                entry = facial or (session["entries"].get(clip_id) if isinstance(clip_id, str) else None)
                if not entry:
                    raise ValueError("Choose an animation from the current Asset.")
            shared = entry.get("shared")
            if shared:
                raw, data, morph_data = _read_shared_clip(shared, entry, session["rig"], session["directory"])
            else:
                raw, data, morph_data = _read_clip(session["directory"], entry, session["rig"], full_validation=False)
            # Keyed tracks can be held constant, so physics eligibility also uses samples.
            keyed = animation_keys.bone_list(raw.get("keyed_bones"), raw["bone_count"])
            if facial and (raw.get("additive") != facial["additive"] or raw["version"] != 2
                           or raw.get("root_motion") or keyed is None):
                raise ValueError("Invalid facial layer.")
            idle = _idle_face(session) if morph_data is None and not facial else None
            # A held facial expression gets the clip's own eye-closing shape as extra weight columns.
            face_names = blink = None
            if morph_data is not None and not facial:
                bone_bytes = raw["frame_count"] * raw["bone_count"] * (7 if raw["version"] == 1 else 10) * 4
                found = static_face_blink(raw["morphs"], data, bone_bytes, raw["frame_count"])
                if found:
                    face_names, data, blink = found
            with self._lock:
                if self._sessions.get(token) is not session or not session["is_current"]():
                    raise ValueError("The animation preview is no longer active.")
                published = []
                try:
                    for payload in (data, morph_data, idle[1] if idle else None):
                        published.append(server.publish_geometry(payload, replace=False) if payload is not None else None)
                except BaseException:
                    for url in published:
                        if url:
                            server.release_geometry(url)
                    raise
                url, morph_url, idle_url = published
                slot = "face_urls" if facial else "urls"
                for previous in session[slot]:
                    server.release_geometry(previous)
                session[slot] = {item for item in published if item}
            clip = {"id": clip_id, "name": entry["name"], "skeleton_id": raw["skeleton_id"],
                    "version": raw["version"], "layout": raw["layout"],
                    "frame_count": raw["frame_count"], "bone_count": raw["bone_count"], "duration": raw["duration"],
                    "data": {"url": url, "length": len(data)}}
            if facial:
                clip["additive"] = facial["additive"]
            if keyed is not None:
                # The viewer hides the characters whose skeleton the clip never moves.
                clip["keyed_bones"] = keyed
            pool = shared["secondary_pool"] if shared else session["runtime"]
            if not facial and keyed is not None:
                secondary = set(pool or ()) - set(keyed)
                if session["physics"]:
                    # Preserve authored motion, including moving descendants of a
                    # physics joint. Held game joints can still respond to springs.
                    width = 7 if raw["version"] == 1 else 10
                    secondary = set(animation_hair.stationary_branches(
                        data, raw["frame_count"], session["rig"], width, session["physics"]))
                if not shared and not session["physics"]:
                    width = 7 if raw["version"] == 1 else 10
                    candidates = sorted(set(session["hair"]) | set(session["dynamic"]))
                    secondary.update(animation_hair.stationary_branches(
                        data, raw["frame_count"], session["rig"], width, candidates))
                secondary = sorted(secondary)
                if secondary:
                    clip["secondary_bones"] = secondary
                    chains = session["chains"]
                    if any(bone in chains for bone in secondary):
                        clip["secondary_chains"] = [chains.get(bone) for bone in secondary]
            if raw.get("root_motion") is not None:
                clip["root_motion"] = {"bone": raw["root_motion"]["bone"]}
            if morph_data is not None:
                clip["morphs"] = {"names": face_names or raw["morphs"]["names"], "components": raw["morphs"]["components"],
                                  "data": {"url": morph_url, "length": len(morph_data)}}
                if blink:
                    clip["morphs"]["blink"] = blink
            elif idle:
                clip["idle_morphs"] = {**idle[0], "data": {"url": idle_url, "length": len(idle[1])}}
            return {"status": "ok", "clip": clip}
        except (OSError, ValueError, TypeError, KeyError, RecursionError) as error:
            return {"status": "error", "error": str(error)}
