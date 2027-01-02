"""Wuthering Waves meshes a clip's own effect notifies spawn, shown while the game shows them.

A character sequence can carry an effect notify state (``AnimNotifyStateEffect_C``)
whose effect group (``EffectModelGroup_C``) lists effect models; the notify's effect may
also be an ``EffectModelSkeletalMesh_C`` itself, which plays at spawn with only its own
lifetime. An ``EffectModelSkeletalMesh_C`` model names a skeletal mesh and the animation it plays,
such as a book a character reads during an idle action. Everything is read from the game
data and follows the game's own effect scripts; nothing is paired by name, and an
animation a clip's effect plays belongs to that effect: blueprint props never claim it
for that clip, even when the viewer cannot reproduce the effect.

Placement (``AnimNotifyStateEffect``): an attached effect (the default) follows its
socket; one with ``Attached`` off is placed once, at spawn, at its socket's transform and
stays there; one without a socket is placed at the character mesh's origin, which needs
the clip's root at rest at spawn so that origin does not depend on whether the game
moves the character by root motion. Notify, group and model transforms compose with the
socket, and settings are classified (handled, ignored, blocking or unverified), in
``wuwa_effect_settings``.

Timing (``EffectModelGroupSpec``, ``EffectSpec``, ``EffectLifeTime``): the effect spawns
at the notify's start; a group plays each model after its delay (``Value``), and the
mesh model then plays its animation once; an effect without a group has only the model
level. Each level (group, model) has a three-stage
lifetime (``StartTime``/``LoopTime``/``EndTime``): without a loop it ends by itself
after their sum; with one it lives until the notify ends, then plays out its lifetime
(``Start + Loop + End`` minus its time wrapped into the loop) unless the notify stops
it at once (``FasterStop``, the default). A mesh model's ``LoopTime`` of -1 is a loop
with no limit (see ``lifetime``): it lives until the notify ends, then plays out only
``EndTime`` unless stopped at once. The mesh hides when either level ends, and
never later than the clip. ``ContinuousLoop`` only concerns particle groups.

An animation whose skeleton converts onto the mesh's own bones is baked into a
``prop-track-v1`` track per clip, with the clip window it shows in; a shorter animation
holds its last frame, as a non-looping animation does; a prop that scales bakes
``prop-track-v2`` affine tracks instead (see ``wuwa_blueprint_props.write_tracks``).
"""

import json
from pathlib import Path

import numpy as np

from app.assets.animations import MAX_PROP_BONES
from . import wuwa_effect_settings as policy
from .native import read_limited
from .pipeline import MAX_ANIMATION_BYTES, document, exported_file, package_name, rest_worlds
from .runtime import ExtractionCancelled, check_cancelled
from .wuwa_blueprint_props import in_component_space, poses, prepare, sequence_items, write_tracks
from .wuwa_props import CHARACTER_ROOT, mesh_parts

GROUP = "EffectModelGroup_C"
MESH_MODEL = "EffectModelSkeletalMesh_C"
# Transform settings whose offsets are part of a placement's identity.
TRANSFORMS = ("Location", "Rotation", "Scale")
ABSOLUTE = "EAnimLinkMethod::Absolute"
MAX_EFFECTS = 512
BATCH = 250
# EffectLifeTime treats loops this short as no loop at all.
NEAR_ZERO = 0.001
_STILL = 1e-3


def _exports(client, packages, folder, cancel):
    """Package -> exported JSON document (None when unavailable), batched."""
    found, directory = {}, client.work / folder
    packages = sorted(packages)
    for start in range(0, len(packages), BATCH):
        chunk = packages[start:start + BATCH]
        files = client.batch("json", chunk, directory)
        for package in chunk:
            check_cancelled(cancel)
            file = exported_file(files.get(package), directory, ".json")
            try:
                found[package] = document(file, 16 * 1024 * 1024) if file else None
            except (ValueError, OSError):
                found[package] = None
    return found


def _one(exports, kind):
    """The properties of the single export of ``kind``; None otherwise."""
    items = [item for item in exports if isinstance(item, dict) and item.get("Type") == kind] \
        if isinstance(exports, list) else []
    properties = items[0].get("Properties") if len(items) == 1 else None
    return properties if isinstance(properties, dict) else None


def _number(value, default=0.0):
    if value is None:
        return default
    if type(value) not in (int, float) or not np.isfinite(value):
        raise ValueError("The effect timing is unreadable.")
    return float(value)


UNBOUNDED = -1.0


def lifetime(properties, unbounded=False):
    """(StartTime, LoopTime, EndTime) of a group or model, or a ValueError.

    A mesh model (``unbounded``) may set ``LoopTime`` to exactly -1: a loop with no time
    limit, so it lives until its notify ends. The game's own script was not read; the
    reading follows from every such model in the game (65 across the roles, none on a
    group) living in clips whose notify spans the whole clip and whose animation is
    never longer than that window. Any other negative stage is rejected.
    """
    stages = tuple(_number(properties.get(key)) for key in ("StartTime", "LoopTime", "EndTime"))
    if stages[0] < 0 or stages[2] < 0 or (stages[1] < 0 and not (unbounded and stages[1] == UNBOUNDED)):
        raise ValueError("The effect lifetime starts before its spawn.")
    return stages


def mesh_models(exports, package):
    """(mesh models as [(package, delay seconds)], group lifetime or None, reason it cannot
    be exported or None) of one effect.

    An effect that is itself one skeletal mesh model plays at spawn with no group level.
    Other effect assets (no effect group) spawn no mesh; an unreadable effect raises.
    """
    if not isinstance(exports, list):
        raise ValueError("The effect is unreadable.")
    if not any(isinstance(item, dict) and item.get("Type") == GROUP for item in exports):
        if any(isinstance(item, dict) and item.get("Type") == MESH_MODEL for item in exports):
            return [(package, 0.0)], None, None
        return [], None, None
    properties = _one(exports, GROUP)
    data = properties.get("EffectData") if properties else None
    if not isinstance(data, list):
        raise ValueError("The effect group is unreadable.")
    rows = [row for row in data if isinstance(row, dict) and isinstance(row.get("Key"), str)
            and row["Key"].startswith(MESH_MODEL + "'")]
    models = [package_name(row["Key"]) for row in rows]
    if "" in models:
        raise ValueError("The effect group names an unreadable mesh model.")
    reason = stages = None
    try:
        stages = lifetime(properties)
        delays = [_number(row.get("Value")) for row in rows]
        if any(delay < 0 for delay in delays):
            raise ValueError("The effect group delays a mesh by a negative time.")
    except ValueError as error:
        delays, reason = [0.0] * len(models), str(error)
    if not reason:
        blocking, _unverified = policy.classify(policy.GROUP, properties)
        if blocking:
            reason = policy.unsupported(policy.GROUP, blocking)
    if not reason:
        try:
            policy.level_transform(properties)
        except ValueError as error:
            reason = str(error)
    return list(zip(models, delays)), stages, reason


def mesh_model(exports):
    """((mesh package, animation package) or None, model lifetime or None, reason it
    cannot be exported or None) of one skeletal mesh effect model.

    The mesh and animation are read whenever named, so an effect the viewer cannot
    reproduce still claims its animation.
    """
    properties = _one(exports, MESH_MODEL)
    if properties is None:
        return None, None, "The effect mesh model is unreadable."
    mesh, animation = properties.get("SkeletalMeshRef"), properties.get("AnimationRef")
    mesh = package_name(mesh.get("ObjectPath")) if isinstance(mesh, dict) else ""
    animation = package_name(animation.get("ObjectPath")) if isinstance(animation, dict) else ""
    refs = (mesh, animation) if mesh and animation else None
    blocking, _unverified = policy.classify(policy.MODEL, properties)
    if blocking:
        return refs, None, policy.unsupported(policy.MODEL, blocking)
    if properties.get("Looping") not in (None, False):
        return refs, None, "The effect mesh animation loops."
    try:
        stages = lifetime(properties, unbounded=True)
        policy.level_transform(properties)
    except ValueError as error:
        return refs, None, str(error)
    if refs is None or not mesh.startswith(CHARACTER_ROOT):
        return refs, None, "The effect mesh model names no character mesh and animation."
    return refs, stages, None


def window(notify, length):
    """(start, end) seconds of an effect notify in a clip of ``length``, or a ValueError.

    The end may lie past the clip's end; playback shows nothing after it anyway.
    """
    start, duration = notify.get("start"), notify.get("duration")
    if (notify.get("link") != ABSOLUTE or type(start) not in (int, float) or type(duration) not in (int, float)
            or not 0 <= start < length or not 0 < duration <= 3600):
        raise ValueError("The effect notify window does not start inside the clip.")
    return float(start), float(start + duration)


def finish(stages, begin, stop, immediately):
    """When one effect level ends, as ``EffectLifeTime`` runs it: it began at ``begin``
    and its notify stops it at ``stop`` (at once when ``immediately``)."""
    start, loop, end = stages
    if loop < 0:
        # An unbounded loop lives until the stop, then plays out only its end stage.
        return stop if immediately else stop + end
    stamp = start + loop + end
    if loop <= 0:
        # No loop: the lifetime ends by itself, or at the stop when it has none.
        ends = begin + stamp if stamp > 0 else stop
        return min(ends, stop) if immediately else ends
    if immediately:
        return stop
    elapsed = stop - begin
    if elapsed >= start + loop:
        elapsed = start if loop <= NEAR_ZERO else start + np.fmod(elapsed - start, loop)
    return stop + max(0.0, stamp - elapsed)


def visible(notify, length, delay, group, model):
    """(play, hide) clip seconds of one mesh model, or a ValueError.

    The mesh plays its animation after its group's delay and hides when its group (if any)
    or model ends, at the clip's end at the latest.
    """
    spawn, stop = window(notify, length)
    play = spawn + delay
    if play >= stop:
        raise ValueError("The effect stops before its mesh plays.")
    immediately = notify.get("faster_stop", True)
    hide = min(finish(model, play, stop, immediately), length)
    if group is not None:
        hide = min(hide, finish(group, spawn, stop, immediately))
    if not hide > play:
        raise ValueError("The effect mesh ends before it shows.")
    return play, hide


def resolve(client, effects, cancel):
    """The effect meshes the Asset's own clips spawn, before any is checked for export.

    ``effects`` maps clip ids to (clip length, effect notify facts from ``pipeline.sequence``).
    Returns (uses, skipped): ``uses`` lists dicts of clip, length, notify, model, delay,
    refs ((mesh, animation) or None), group and model lifetimes, group and model properties,
    the unverified setting labels (``level:name``) and the reason it cannot be exported or
    None; ``skipped`` maps (source, reason) to clips.
    """
    notified = [(clip, length, notify) for clip, (length, notifies) in sorted(effects.items())
                for notify in notifies if isinstance(notify, dict) and notify.get("effect")][:MAX_EFFECTS]
    skipped, uses = {}, []
    if not notified:
        return uses, skipped
    groups = _exports(client, {notify["effect"] for _clip, _length, notify in notified}, "effect-groups", cancel)
    models = {}
    for clip, length, notify in notified:
        try:
            found, group, reason = mesh_models(groups.get(notify["effect"]), notify["effect"])
        except ValueError as error:
            skipped.setdefault((notify["effect"], str(error)), set()).add(clip)
            continue
        # Groups without meshes are particle and other effects, not props.
        group_properties = _one(groups.get(notify["effect"]), GROUP) or {}
        for model, delay in found:
            uses.append(dict(clip=clip, length=length, notify=notify, model=model, delay=delay, group=group,
                             group_properties=group_properties, reason=reason))
            models[model] = None
    if uses:
        for model, exports in _exports(client, models, "effect-models", cancel).items():
            models[model] = mesh_model(exports) + (_one(exports, MESH_MODEL) or {},)
    for use in uses:
        refs, stages, reason, model_properties = models[use["model"]]
        unverified = [f"{level}:{name}" for level, properties in (
            (policy.NOTIFY, use["notify"]["settings"]), (policy.GROUP, use["group_properties"]),
            (policy.MODEL, model_properties)) for name in policy.classify(level, properties)[1]]
        use.update(refs=refs, stages=stages, reason=use["reason"] or reason, model_properties=model_properties,
                   unverified=sorted(unverified))
    return uses, skipped


def claimed(uses):
    """(clip, animation) pairs the clips' effects play, whether or not the viewer can
    reproduce the effect: no other prop plays them in those clips."""
    return {(use["clip"], use["refs"][1]) for use in uses if use["refs"]}


class ClipPoses:
    """Bone poses of the Asset's own converted clips, read lazily."""

    def __init__(self, library, rig):
        self.library, self.bones, self.cache = Path(library), rig["bones"], {}

    def frames(self, clip, start, end):
        """(frame-major locals, frame indices) of the clip's frames from ``start`` to ``end`` seconds."""
        if clip not in self.cache:
            try:
                metadata = document(self.library / (clip + ".json"), 1024 * 1024)
                frames, count, duration = metadata["frame_count"], metadata["bone_count"], metadata["duration"]
                if metadata.get("layout") != "frame-major-tq-f32le" or count != len(self.bones) or frames < 2:
                    raise ValueError
                data = np.frombuffer(read_limited(self.library / metadata["data_file"], MAX_ANIMATION_BYTES, "Clip"),
                                     "<f4", count=frames * count * 7).reshape(frames, count, 7).astype(float)
                self.cache[clip] = data, float(duration)
            except (OSError, ValueError, KeyError, TypeError):
                self.cache[clip] = None
        if self.cache[clip] is None:
            raise ValueError("The clip pose is unreadable.")
        data, duration = self.cache[clip]
        last = len(data) - 1
        first = min(last, max(0, int(np.floor(start / duration * last + 1e-6))))
        return data, list(range(first, min(last, max(first, int(np.ceil(end / duration * last - 1e-6)))) + 1))

    def root_at_rest(self, clip, time):
        """Whether every root bone is at its rest transform on the frames around ``time``."""
        data, frames = self.frames(clip, time, time)
        for index, bone in enumerate(self.bones):
            values = data[frames, index]
            if bone["parent"] < 0 and (
                    np.abs(values[:, :3] - np.asarray(bone["translation"], dtype=float)).max() > _STILL
                    or (np.abs(values[:, 3:7] @ np.asarray(bone["rotation"], dtype=float)) < 1 - 1e-6).any()):
                return False
        return True

    def socket_from(self, clip, index, start):
        """The socket's world on every frame of the clip from ``start`` seconds."""
        data, frames = self.frames(clip, start, 3600.0)
        return poses(data[frames], self.bones)[:, index]

    def socket_samples(self, clip, index, start, end, frames, duration):
        """Prop sample indexes and socket worlds within one visibility window.

        Refuse unaligned samples instead of comparing unrelated frame indices.
        """
        data, _ = self.frames(clip, start, end)
        clip_duration = self.cache[clip][1]
        if frames < 2 or duration <= 0 or clip_duration <= 0 or not 0 <= start < end <= clip_duration:
            raise ValueError("The socket sample timing is invalid.")
        times = start + np.arange(frames) * duration / (frames - 1)
        times = times[times <= end + 1e-3]
        if len(times) < 3:
            raise ValueError("The socket sample window is too short.")
        indexes = np.rint(times / clip_duration * (len(data) - 1)).astype(int)
        aligned = indexes * clip_duration / (len(data) - 1)
        if np.any(indexes < 0) or np.any(indexes >= len(data)) or np.max(np.abs(aligned - times)) > 1e-3:
            raise ValueError("The socket and prop sample times do not align.")
        # Bound pose assembly for long clips while covering the entire window.
        samples = np.unique(np.rint(np.linspace(0, len(indexes) - 1, min(128, len(indexes)))).astype(int))
        return samples, poses(data[indexes[samples]], self.bones)[:, index]

    def socket(self, clip, index, start, end):
        """The socket's world at ``start`` and whether it stays there until ``end``."""
        data, frames = self.frames(clip, start, end)
        worlds = poses(data[frames], self.bones)[:, index]
        return worlds[0], bool(np.abs(worlds - worlds[0]).max() <= _STILL)


def placement(use, names, poses):
    """("socket", bone index) for a prop following its socket, or ("fixed", asset-space
    world) for one placed once at spawn; a ValueError when the viewer cannot reproduce it."""
    notify = use["notify"]
    blocking, _unverified = policy.classify(policy.NOTIFY, notify["settings"])
    if blocking:
        raise ValueError(policy.unsupported(policy.NOTIFY, blocking))
    spawn = float(notify["start"])
    socket = notify["socket"]
    if socket is None:
        # Placed at the mesh's origin at spawn, which root motion would move.
        if not poses.root_at_rest(use["clip"], spawn):
            raise ValueError("The clip moves its root when the effect spawns.")
        return "fixed", np.eye(4)
    if names.count(socket) != 1:
        raise ValueError("The effect socket is not a unique bone of the verified rig.")
    index = names.index(socket)
    if not notify["attached"]:
        # A socket's world at spawn is the same whether the game moves the character by
        # root motion or by its root bone; between two frames it must not move.
        world, still = poses.socket(use["clip"], index, spawn, spawn)
        if not still:
            raise ValueError("The effect spawns while its socket moves between frames.")
        return "fixed", world
    return "socket", index


def _offset_key(use):
    """The transform inputs and delay that fix a use's offset at every time."""
    inputs = [{name: properties.get(name) for name in TRANSFORMS} for properties in
              (use["notify"]["settings"], use["group_properties"], use["model_properties"])]
    return json.dumps([inputs, use["delay"]], sort_keys=True)


def extract(client, resolved, rig, library, writer, cancel):
    """Add the effect meshes of ``resolve`` that extraction can reproduce to ``writer``."""
    uses, skipped = resolved
    names = [bone["name"] for bone in rig["bones"]]
    worlds = rest_worlds(rig["bones"], affine=True)
    poses = ClipPoses(library, rig)

    def skip(source, clip, reason):
        skipped.setdefault((source, reason), set()).add(clip)

    props = {}
    for use in uses:
        try:
            if use["reason"]:
                raise ValueError(use["reason"])
            play, hide = visible(use["notify"], use["length"], use["delay"], use["group"], use["stages"])
            kind, where = placement(use, names, poses)
            sampler = policy.combined(use["notify"]["settings"], use["group_properties"], use["model_properties"],
                                      use["delay"])
        except ValueError as error:
            skip(use["model"], use["clip"], str(error))
            continue
        mesh, animation = use["refs"]
        # Different offsets of one mesh at one placement are different props; the key is the
        # transform inputs and delay, which fix the offset at every time.
        offset = None if sampler is None else _offset_key(use)
        key = (mesh, kind, where if kind == "socket" else tuple(np.round(where, 4).ravel()), offset)
        prop = props.setdefault(key, dict(where=where, clips={}, sampler=sampler))
        prop["clips"].setdefault(use["clip"], []).append((animation, play, hide, tuple(use["unverified"])))
    # A clip spawning one mesh at one place several times shows several instances: the
    # n-th spawn of each clip (by animation, then window) is the n-th instance.
    instances = {}
    for (mesh, kind, where, offset), prop in sorted(props.items(), key=lambda item: str(item[0])):
        for clip, spawns in prop["clips"].items():
            for number, spawn in enumerate(sorted(set(spawns))):
                instances.setdefault((mesh, kind, where, offset, number),
                                     dict(where=prop["where"], sampler=prop["sampler"], clips={}))["clips"][clip] = spawn
    items = sequence_items(client, {spawn[0] for prop in instances.values() for spawn in prop["clips"].values()}, cancel)
    for (mesh, kind, _where, _offset, _number), prop in instances.items():
        check_cancelled(cancel)
        anchor = worlds[prop["where"]] if kind == "socket" else prop["where"]
        try:
            native, _document, parts = mesh_parts(client, mesh, anchor)
            if not 0 < len(native["bones"]) <= MAX_PROP_BONES:
                raise ValueError("The prop skeleton is unsupported.")
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
            for clip in prop["clips"]:
                skip(mesh, clip, str(error) if isinstance(error, ValueError) else "The prop could not be read.")
            continue
        prepared, failed, wanted, references = {}, {}, {}, {}
        for clip, (animation, play, hide, labels) in sorted(prop["clips"].items()):
            check_cancelled(cancel)
            if animation not in items:
                skip(animation, clip, "The effect mesh animation is unreadable.")
                continue
            if animation not in prepared and animation not in failed:
                try:
                    frames, binary, duration = prepare(client, animation, items[animation], native["bones"], references)
                    # Offsets are sampled at the animation's frame times and hold after its last frame.
                    offsets = (None if prop["sampler"] is None
                               else prop["sampler"](np.arange(frames) * duration / (frames - 1)))
                    prepared[animation] = frames, binary, duration, offsets
                except ExtractionCancelled:
                    raise
                except (ValueError, KeyError, TypeError) as error:
                    failed[animation] = str(error) if isinstance(error, ValueError) else "The effect mesh animation is incomplete."
            if animation in failed:
                skip(animation, clip, failed[animation])
            else:
                wanted[clip] = (animation, play, hide, labels)
        def carries(animation):
            """Whether the animation is authored in the character's space on the socket (see
            ``in_component_space``) in every clip that plays it, so the socket must not move it again."""
            frames, binary, _duration, offsets = prepared[animation]
            if kind != "socket" or offsets is not None:
                return False
            for clip, (used, play, _hide, _labels) in wanted.items():
                try:
                    if used == animation and not in_component_space(
                            binary, frames, native["bones"], poses.socket_from(clip, prop["where"], play)):
                        return False
                except (ValueError, KeyError, TypeError, IndexError):
                    return False
            return True

        in_space = {animation for animation in prepared if carries(animation)}
        for loose in (False, True):
            group = {animation: item for animation, item in prepared.items() if (animation in in_space) == loose}
            if not group:
                continue
            entries, failures, extra = write_tracks(writer, group, native["bones"], anchor, loose)
            tracks, unverified = {}, set()
            for clip, (animation, play, hide, labels) in sorted(wanted.items()):
                if animation not in group:
                    continue
                if animation in failures:
                    skip(animation, clip, failures[animation])
                else:
                    tracks[clip] = dict(entries[animation], start=play, end=hide)
                    unverified.update(labels)
            if tracks:
                # An animation that carries the socket's motion plays at the character's origin instead.
                writer.add(mesh, parts, socket=prop["where"] if kind == "socket" and not loose else None,
                           bone_count=len(native["bones"]), tracks=tracks, **extra,
                           **({"unverified_settings": sorted(unverified)} if unverified else {}))
    for (source, reason), clips in sorted(skipped.items()):
        writer.skipped.append(dict(kind="effect", source=source, clips=sorted(clips), reason=reason))
