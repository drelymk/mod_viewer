"""Game-wide animation libraries stored once at an Asset Folder root.

Body-type locomotion is authored once per game skeleton and played by every
character whose body matches it. Each library keeps its clips in its own source
skeleton's space; playback maps them onto a loaded rig through bones proven to
be the same joint (same name, mapped parent and reference transform), so one
copy serves every compatible character.
"""

import hashlib
import json
import math
import os
import re

import numpy as np

from . import animation_keys, paths
from .animation_conversion import _near, _same_rotation
from .rig import validate_rig


DIRECTORY = "SharedAnimation"
FORMAT = "mod-viewer-shared-animations"
VERSION = 1
LIBRARY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}")
MAX_LIBRARIES = 64
MAX_CLIPS = 1024
MAX_BONES = 4096
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
MAX_RIG_BYTES = 64 * 1024 * 1024
MAX_CLIP_BYTES = 1024 * 1024
# Clip metadata sits directly in its library; loading re-checks real containment.
_CLIP_FILE = re.compile(r"[A-Za-z0-9_-]{1,64}\.json")


def _vector(value, size):
    if (not isinstance(value, list) or len(value) != size
            or any(type(item) not in (int, float) or not math.isfinite(item) or abs(item) > 1e6 for item in value)):
        raise ValueError("Invalid shared animation skeleton.")
    return [float(item) for item in value]


def validate_skeleton(bones):
    """Normalize a bounded, topologically ordered source skeleton."""
    if not isinstance(bones, list) or not 1 <= len(bones) <= MAX_BONES:
        raise ValueError("Invalid shared animation skeleton.")
    names, result = set(), []
    for index, bone in enumerate(bones):
        name = bone.get("name") if isinstance(bone, dict) else None
        parent = bone.get("parent") if isinstance(bone, dict) else None
        if (not isinstance(name, str) or not 1 <= len(name) <= 256 or name in names
                or type(parent) is not int or not -1 <= parent < index or (parent < 0) != (index == 0)):
            raise ValueError("Invalid shared animation skeleton.")
        names.add(name)
        rotation = _vector(bone.get("rotation"), 4)
        scale = _vector(bone.get("scale", [1, 1, 1]), 3)
        if abs(math.sqrt(sum(value * value for value in rotation)) - 1) > 0.001 or min(abs(v) for v in scale) < 1e-6:
            raise ValueError("Invalid shared animation skeleton.")
        result.append(dict(name=name, parent=parent, translation=_vector(bone.get("translation"), 3),
                           rotation=rotation, scale=scale))
    return result


def skeleton_id(bones):
    return hashlib.sha256(json.dumps(bones, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def bone_mapping(source, target):
    """Map source bones to the target bones proven to be the same joint.

    A bone maps only when the target has its name, its parent maps to the
    target's parent (roots map to roots) and its reference rotation,
    translation and scale agree. Character-specific chains that reuse a name
    with another parent or rest pose, and everything below them, stay unmapped.
    """
    index = {bone["name"]: number for number, bone in enumerate(target)}
    mapping = {}
    for number, bone in enumerate(source):
        other = index.get(bone["name"])
        if other is None:
            continue
        right = target[other]
        parent, other_parent = bone["parent"], right["parent"]
        if (parent < 0) != (other_parent < 0) or (parent >= 0 and mapping.get(parent) != other_parent):
            continue
        if (_same_rotation(bone["rotation"], right["rotation"]) and _near(bone["translation"], right["translation"])
                and _near(bone.get("scale", [1, 1, 1]), right.get("scale", [1, 1, 1]))):
            mapping[number] = other
    return mapping


def _json(file, limit):
    if not file:
        raise ValueError("Shared animation metadata is unavailable.")
    with open(file, "rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Shared animation metadata is too large.")
    return json.loads(data)


def read_library(directory):
    """Validate one library manifest; clip binaries stay lazy."""
    raw = _json(paths.safe_asset_path(directory, "manifest.json"), MAX_MANIFEST_BYTES)
    if (not isinstance(raw, dict) or raw.get("format") != FORMAT or type(raw.get("version")) is not int
            or raw["version"] != VERSION or not isinstance(raw.get("label"), str) or not 1 <= len(raw["label"]) <= 64
            or not isinstance(raw.get("clips"), list) or not 1 <= len(raw["clips"]) <= MAX_CLIPS):
        raise ValueError("Invalid shared animation library.")
    bones = validate_skeleton(raw.get("skeleton"))
    if raw.get("skeleton_id") != skeleton_id(bones):
        raise ValueError("Shared animation skeleton fingerprint differs.")
    clips, seen = [], set()
    for entry in raw["clips"]:
        if not isinstance(entry, dict):
            raise ValueError("Invalid shared animation clip.")
        key, name, file, duration, keyed = (entry.get(field) for field in ("id", "name", "file", "duration", "keyed_bones"))
        if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key) or key in seen
                or not isinstance(name, str) or not 1 <= len(name) <= 128
                or type(duration) not in (int, float) or not math.isfinite(duration) or not 0 < duration <= 3600
                or not isinstance(file, str) or not _CLIP_FILE.fullmatch(file)
                or not isinstance(keyed, list) or len(set(keyed)) != len(keyed)
                or any(type(bone) is not int or not 0 <= bone < len(bones) for bone in keyed)):
            raise ValueError("Invalid shared animation clip.")
        seen.add(key)
        clips.append(dict(id=key, name=name, file=file, duration=duration, keyed_bones=sorted(keyed)))
    fingerprint = raw.get("fingerprint")
    return dict(label=raw["label"], skeleton_id=raw["skeleton_id"], bones=bones, clips=clips,
                fingerprint=fingerprint if isinstance(fingerprint, str) and len(fingerprint) <= 128 else None)


def structural_bones(bones, keyed):
    """The root plus every keyed bone that is the parent of another keyed bone.

    These form the animated chain itself. Keyed end bones (corrective helpers,
    weapon props) that a character re-authors or lacks may hold its rest pose.
    """
    keyed = set(keyed)
    return {0} | {bones[bone]["parent"] for bone in keyed if bones[bone]["parent"] in keyed}


def core_bones(library):
    """The structural chain of the bones keyed by more than half of the library's clips.

    This is the body the set animates; accessory chains keyed by a few clips stay
    outside it. A rig without the whole core is another body type.
    """
    counts = {}
    for clip in library["clips"]:
        for bone in clip["keyed_bones"]:
            counts[bone] = counts.get(bone, 0) + 1
    return structural_bones(library["bones"], [bone for bone, count in counts.items() if 2 * count > len(library["clips"])])


def discover(root, rig):
    """Shared clips a loaded rig can play, each with its proven bone mapping.

    A library applies only when its whole core (see ``core_bones``) maps; a clip
    is offered only when its structural chain maps, so no animated chain is
    dropped, while unproven keyed end bones hold the rig's rest pose. Invalid
    libraries are skipped independently.
    """
    shared = paths.safe_asset_dir(root, DIRECTORY) if root else None
    if not shared:
        return []
    try:
        with os.scandir(shared) as entries:
            names = [entry.name for entry in entries
                     if LIBRARY_NAME.fullmatch(entry.name) and entry.is_dir(follow_symlinks=False)]
    except OSError:
        return []
    names = sorted(names, key=lambda value: (value.casefold(), value))[:MAX_LIBRARIES]
    found = []
    for name in names:
        try:
            directory = paths.safe_asset_dir(shared, name)
            library = read_library(directory)
            mapping = bone_mapping(library["bones"], rig["bones"])
            if not core_bones(library) <= set(mapping):
                continue
            clips = [clip for clip in library["clips"]
                     if structural_bones(library["bones"], clip["keyed_bones"]) <= set(mapping)]
            if not clips:
                continue
            ordered = sorted(mapping)
            found.append(dict(name=name, directory=directory, label=library["label"], clips=clips,
                              fingerprint=library["fingerprint"],
                              source=dict(id=library["skeleton_id"], bones=library["bones"]), mapping=mapping,
                              source_bones=np.array(ordered, dtype=np.intp),
                              target_bones=np.array([mapping[bone] for bone in ordered], dtype=np.intp)))
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            continue
    return found


def catalog_id(library, clip):
    """Stable opaque identity of a shared clip, distinct from Asset clip IDs."""
    return "shared-" + hashlib.sha256(f"{library}/{clip}".encode()).hexdigest()[:16]


def rest_row(bone, width=7):
    """A rig bone's rest row: translation and rotation, plus scale for the 10-wide layout."""
    return [*bone["translation"], *bone["rotation"], *bone["scale"]][:width]


def needed_bones(library, keyed):
    """The structural bones a clip's mapping must prove.

    A library read from a partial rig (see ``from_original``) needs only the bones the rig carries: a
    source bone the rig lacks has no descendant in it, so nothing there is left to animate.
    """
    chain = structural_bones(library["source"]["bones"], keyed)
    present = library.get("present")
    return chain if present is None else chain & present


def retarget(data, frames, library, rig, width=7):
    """Frame-major (frames, rig bones, width) rows: source motion on mapped joints, rig rest elsewhere."""
    source = len(library["source"]["bones"])
    rows = np.frombuffer(data, "<f4", count=frames * source * width).reshape(frames, source, width)
    rest = np.array([rest_row(bone, width) for bone in rig["bones"]], dtype="<f4")
    output = np.repeat(rest[np.newaxis], frames, axis=0)
    output[:, library["target_bones"]] = rows[:, library["source_bones"]]
    return output


def same_hierarchy(left, right):
    """Whether two validated bone lists name the same bones, parents and rest scales in the same order."""
    return len(left) == len(right) and all(
        a["name"] == b["name"] and a["parent"] == b["parent"]
        and all(abs(x - y) <= 1e-5 * abs(y) for x, y in zip(a["scale"], b["scale"]))
        for a, b in zip(left, right))


def same_rest(a, b):
    """Whether two bones share a rest translation and rotation (the sign of a quaternion is free)."""
    return (max(abs(x - y) for x, y in zip(a["translation"], b["translation"])) < .0001
            and min(sum((x - sign * y) ** 2 for x, y in zip(a["rotation"], b["rotation"])) for sign in (-1, 1)) < .00000001)


def from_original(root, pointer, rig):
    """Another Asset's own clips as a library mapped onto *rig*, read in place; None when unusable.

    A skin stores only a pointer (``asset`` is the original's folder below *root*, ``label`` its listed
    name). On the original's own Skeleton the rigs have the same bones, so every bone maps by index; a bone
    whose rest pose differs between the meshes holds this rig's rest rows in clips that do not key it (see
    ``animations._read_shared_clip``). A skin with a Skeleton of its own maps by proof instead, like a shared
    library (``bone_mapping``). Each of the original's clips has baked its own ribbon layer into the bones it
    names (``reference_layer``); those rows belong to the original's chains, so they are never taken (a clip's
    ``excluded``, see ``body_targets``): the skin's chains are authored by the skin's own layers, which
    extraction bakes against this library (``fingerprint``). ``runtime`` holds the bones the original's clips
    leave to physics that deform *this* rig: the original's own manifest list is not used, since an outfit
    skins chains (cloth) its original's mesh does not. ``props`` is the original's raw manifest prop list,
    validated and placed by the catalog (``animations._original_props``).

    A ``partial`` pointer (Unity outfits) names an original whose rig carries bones this one lacks: a rig is
    extracted from the meshes the capture proved, so an outfit drops the original's unskinned helpers and adds
    its own chains. The body is then proven by the bones both rigs have: each one in the original's core
    (``core_bones``) must map, and a clip needs only its structural bones the rig carries (``needed_bones``).
    The original's props stay with the original, whose clips carry no prop windows for this outfit.
    """
    try:
        relative, label = (pointer.get("asset"), pointer.get("label")) if isinstance(pointer, dict) else (None, None)
        partial = pointer.get("partial", False) if isinstance(pointer, dict) else False
        if (not isinstance(relative, str) or not isinstance(label, str) or not 1 <= len(label) <= 64
                or type(partial) is not bool):
            return None
        asset = paths.safe_asset_dir(root, relative)
        animation = paths.safe_asset_dir(asset, "Animation") if asset else None
        if not animation:
            return None
        source = validate_rig(_json(paths.safe_asset_path(asset, "Rig.json"), MAX_RIG_BYTES))
        manifest = _json(paths.safe_asset_path(animation, "manifest.json"), MAX_MANIFEST_BYTES)
        if (not isinstance(manifest, dict) or manifest.get("format") != "mod-viewer-animations" or manifest.get("version") != 1
                or manifest.get("skeleton_id") != source["id"] or not isinstance(manifest.get("clips"), list)
                or len(manifest["clips"]) > MAX_CLIPS):
            return None
        identical = same_hierarchy(source["bones"], rig["bones"])
        count, candidates, seen = len(source["bones"]), [], set()
        for entry in manifest["clips"]:
            key, name, file, duration = (entry.get(field) for field in ("id", "name", "file", "duration"))
            if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key) or key in seen
                    or not isinstance(name, str) or not 1 <= len(name) <= 128
                    or type(duration) not in (int, float) or not math.isfinite(duration) or not 0 < duration <= 3600
                    or not isinstance(file, str) or not _CLIP_FILE.fullmatch(file)):
                return None
            seen.add(key)
            metadata = _json(paths.safe_asset_path(animation, file), MAX_CLIP_BYTES)
            keyed = metadata.get("keyed_bones") if isinstance(metadata, dict) else None
            # A clip without key evidence cannot tell which bones hold a rest pose, so it is not offered.
            if (isinstance(keyed, list) and len(set(keyed)) == len(keyed)
                    and all(type(bone) is int and 0 <= bone < count for bone in keyed)):
                layer = metadata.get("reference_layer")
                layer = layer.get("bone_ids") if isinstance(layer, dict) else None
                layer = layer if isinstance(layer, list) and all(type(bone) is int and 0 <= bone < count for bone in layer) else []
                # A root-motion track rides on one bone, which has to exist in this rig for the clip to play.
                motion = metadata.get("root_motion")
                motion = None if motion is None else motion.get("bone") if isinstance(motion, dict) else -1
                candidates.append((dict(id=key, name=name, file=file, duration=duration, keyed_bones=sorted(keyed)),
                                   metadata.get("sha256"), set(layer), motion))
        names = {bone["name"] for bone in rig["bones"]}
        present = {number for number, bone in enumerate(source["bones"]) if bone["name"] in names} if partial else None
        if identical:
            mapping = {bone: bone for bone in range(count)}
            clips = [clip for clip, _, _, motion in candidates if motion is None or motion in mapping]
            moved = [bone for bone, (a, b) in enumerate(zip(source["bones"], rig["bones"])) if not same_rest(a, b)]
            body = [clip["keyed_bones"] for clip in clips]
        else:
            mapping = bone_mapping(source["bones"], rig["bones"])
            bodies = [[bone for bone in clip["keyed_bones"] if bone not in layer] for clip, _, layer, _ in candidates]
            clips, body = [], []
            for (clip, _, layer, motion), keyed in zip(candidates, bodies):
                chain = structural_bones(source["bones"], keyed)
                if (chain if present is None else chain & present) <= set(mapping) and (motion is None or motion in mapping):
                    clips.append(dict(clip, excluded=sorted(layer)))
                    body.append(keyed)
            # A skin that does not carry the original's whole body is another character, not its outfit.
            core = core_bones(dict(bones=source["bones"], clips=[dict(keyed_bones=keyed) for keyed in bodies]))
            if partial and 0 not in mapping or not (core if present is None else core & present) <= set(mapping):
                return None
            moved = []
        if not clips:
            return None
        ordered = sorted(mapping)
        name = "original-" + hashlib.sha256(relative.encode()).hexdigest()[:12]
        shown = {clip["id"] for clip in clips}
        # Layers baked against one build of the original's clips never apply to another.
        fingerprint = hashlib.sha256(json.dumps(
            [source["id"], [[clip["id"], sha] for clip, sha, _, _ in candidates if clip["id"] in shown]]).encode()).hexdigest()
        return dict(name=name, directory=animation, label=label, clips=clips, fingerprint=fingerprint,
                    source=dict(id=source["id"], bones=source["bones"]), mapping=mapping,
                    source_bones=np.array(ordered, dtype=np.intp), target_bones=np.array([mapping[bone] for bone in ordered], dtype=np.intp),
                    moved=moved, props=None if partial else manifest.get("props"), present=present,
                    runtime=None if partial else animation_keys.runtime_bones(
                        rig, [dict(keyed_bones=sorted({mapping[bone] for bone in keyed if bone in mapping})) for keyed in body]),
                    sequences=_renamed_sequences(manifest.get("sequences"), name, shown))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None


def body_targets(library, clip):
    """The rig bones the clip's own motion drives: the mapped ones, less those a layer of the original filled."""
    excluded = set(clip.get("excluded", ()))
    return {other for bone, other in library["mapping"].items() if bone not in excluded}


def _renamed_sequences(sequences, library, known):
    """The montage sequences whose clips are all in *known*, with steps renamed to catalog ids."""
    result = []
    for sequence in sequences if isinstance(sequences, list) else ():
        steps = sequence.get("steps") if isinstance(sequence, dict) else None
        if isinstance(steps, list) and steps and all(isinstance(step, dict) and step.get("clip") in known for step in steps):
            result.append({**sequence, "steps": [{**step, "clip": catalog_id(library, step["clip"])} for step in steps]})
    return result
