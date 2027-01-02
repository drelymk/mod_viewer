"""Build a detached, verified rig/animation package before touching an Asset."""

import collections
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import shutil
from typing import Callable, Optional

from app.assets.animation_conversion import (ReferencePoseMismatch, convert_clip, convert_partial_clip, inverse_order, merge_reference_layer,
                                             partial_skeleton, reference_layer_timing, reference_pose_bones)
from app.assets import animation_keys, opacity as opacity_sidecar
from app.assets.animations import read_clip
from app.assets.rig import local_transform_matrix, validate_rig
from . import component_textures, facial_layers, montage_sequences, shared_layers, skin_reuse
from .unreal_materials import MaterialExport
from .materials import MaterialReader, blend_mode, mesh_sections, parameter_name, section_material
from .native import capture, float_noise_bound, make_rig, match_components, read_mesh, read_limited
from .runtime import ExtractionCancelled, check_cancelled, list_packages
from .morphs import export_morphs, sample_curves


# ActorX's 32-byte keys plus skeleton headers for the viewer's 128 MiB clip limit.
MAX_ANIMATION_BYTES = 160 * 1024 * 1024
# Libraries written before keyed-only clip storage reach ~2.2 GiB and must stay re-extractable.
MAX_LIBRARY_BYTES = 4 * 1024 ** 3


def document(file, limit=64 * 1024 * 1024):
    file = Path(file)
    if file.stat().st_size > limit:
        raise ValueError("Game metadata exceeds its size limit.")
    return json.loads(file.read_text(encoding="utf-8-sig"))


def write_document(file, value, limit):
    data = (json.dumps(value, indent=2) + "\n").encode("utf-8")
    if len(data) > limit:
        raise ValueError("Generated rig/animation metadata exceeds the viewer's size limit.")
    Path(file).write_bytes(data)


def package_name(value):
    if not isinstance(value, str):
        return ""
    value = value.split("'", 1)[-1].rstrip("'").split(".", 1)[0]
    if value.startswith("/Game/"):
        value = "Client/Content/" + value[6:]
    return value if value.startswith("Client/Content/") and re.fullmatch(r"[A-Za-z0-9_/-]{1,1024}", value) else ""


def exported_file(item, directory, extension):
    if not item or item.get("state") != "completed" or item.get("failures"):
        return None
    files = [Path(file).resolve() for file in item.get("rootFiles", []) if Path(file).suffix.lower() == extension]
    if len(files) != 1 or not files[0].is_relative_to(Path(directory).resolve()) or not files[0].is_file():
        return None
    return files[0]


SEQUENCE_PROPERTIES = ("Skeleton", "AdditiveAnimType", "RefPoseType", "RefPoseSeq", "RefFrameIndex", "NumFrames", "SequenceLength")
# Notify states that spawn an effect (which may be an animated mesh) for their window.
EFFECT_NOTIFY = "AnimNotifyStateEffect_C"
# Core effect notify facts read into each notify's fields: the effect, its socket and
# attachment, its stop, time sync, its replacement slot, its inner notifies and what happens
# when a skill ends (the viewer's clip has no skill). Every other notify property is kept
# in ``settings`` for classification (see wuwa_effect_settings).
EFFECT_SETTINGS = frozenset(("EffectDataAssetRef", "SocketName", "Attached", "FasterStop", "SyncEventTimeToEffectTime",
                             "SyncEventTimeContinuous", "EffectSlotName", "EndInnerAnimNotifyStatesOnStop",
                             "DetachWhenSkillEnd", "WhenSkillEnd", "exportIndex", "CurrentTimeLength"))
MAX_EFFECT_NOTIFIES = 64


def notify_states(row, rows, kind):
    """(notify, exported notify object or None) for each notify state of class ``kind`` on the
    exported sequence ``row``; a name exported twice is never guessed between."""
    objects = {}
    for item in rows:
        if isinstance(item, dict) and item.get("Type") == kind and isinstance(item.get("Name"), str):
            objects[item["Name"]] = None if item["Name"] in objects else item
    notifies = (row.get("Properties") or {}).get("Notifies")
    for notify in notifies if isinstance(notifies, list) else []:
        state = notify.get("NotifyStateClass") if isinstance(notify, dict) else None
        name = state.get("ObjectName") if isinstance(state, dict) else None
        if isinstance(name, str) and name.startswith(kind + "'"):
            yield notify, objects.get(name[len(kind) + 1:].rstrip("'").rsplit(":", 1)[-1])


def effect_notifies(row, rows):
    """The effect notify states of one exported sequence ``row`` as plain facts:
    ``[{effect, socket, attached, faster_stop, start, duration, link, settings}]``.
    Both flags default to on: ``FasterStop`` in the notify class, and ``Attached`` in its
    native base, which cooked notifies only ever turn off (only values differing from the
    default are stored, and no notify stores it on). ``settings`` maps every other property
    of the notify object to its value (``{"(unreadable)": None}`` when the object cannot be
    read). Nothing here is validated."""
    found = []
    for notify, target in notify_states(row, rows, EFFECT_NOTIFY):
        properties = target.get("Properties") if isinstance(target, dict) else None
        properties = properties if isinstance(properties, dict) else {}
        reference, socket = properties.get("EffectDataAssetRef"), properties.get("SocketName")
        found.append(dict(
            effect=package_name(reference.get("AssetPathName")) if isinstance(reference, dict) else "",
            socket=socket if isinstance(socket, str) and socket not in ("", "None") else None,
            attached=properties.get("Attached") is not False, faster_stop=properties.get("FasterStop") is not False,
            start=notify.get("LinkValue"), duration=notify.get("Duration"), link=notify.get("LinkMethod"),
            settings={name: value for name, value in properties.items() if name not in EFFECT_SETTINGS}
            if target else {"(unreadable)": None}))
        if len(found) == MAX_EFFECT_NOTIFIES:
            break
    return found


# NTE: a notify state that spawns a Blueprint actor on a socket for its window.
SPAWN_NOTIFY = "BP_SpawnClientActorNS_C"
# The spawn notify's properties extraction models. Any other one is listed in ``unverified`` and reported on the
# prop instead of refusing it, so a setting a game update adds does not drop every prop that uses it. The game's
# other settings (2026-12 survey of every player clip and montage) touch rendering or outfit choice, not where or
# when the prop shows: ForceNewSpawn (always a new actor, as modeled), ForceMipStreaming, BoundsScale,
# FashionAdaptClassName (an outfit's class swap) and bShowForkWeapon (the equipped weapon, not the prop).
SPAWN_SETTINGS = frozenset(("SpawnSoftDefaultClass", "SocketName", "OffsetTransform", "SpanLife", "EndNotifyDestroy",
                            "MontageToPlay", "WeaponMeshTag", "StartSection", "AttachToOwner"))
MAX_SPAWN_NOTIFIES = 64
ABSOLUTE_LINK = "EAnimLinkMethod::Absolute"


def _soft_package(value):
    return package_name(value.get("AssetPathName")) if isinstance(value, dict) else ""


def _notify_properties(target):
    """(properties, readable) of an exported notify object; an unreadable one gives ({}, False)."""
    properties = target.get("Properties") if isinstance(target, dict) else None
    return (properties, True) if isinstance(properties, dict) else ({}, False)


def spawn_notifies(row, rows):
    """The actor spawn notify states of one exported sequence or montage ``row`` as plain facts:
    ``[{blueprint, socket, offset, span_life, end_destroy, attach, montage, tag, section, start, end,
    unverified, unreadable}]``. ``start``/``end`` are the notify's trigger and end times in the asset's own
    seconds (None unless both ends are timed in absolute seconds); ``attach`` is ``AttachToOwner`` (None when
    omitted); ``unverified`` names the properties this reader does not model; ``unreadable`` is true when the notify object could not be
    parsed (its other fields are then empty). Nothing here is validated."""
    found = []
    for notify, target in notify_states(row, rows, SPAWN_NOTIFY):
        properties, readable = _notify_properties(target)
        start, end = _notify_window(notify)
        socket = properties.get("SocketName")
        found.append(dict(
            blueprint=_soft_package(properties.get("SpawnSoftDefaultClass")),
            socket=socket if isinstance(socket, str) and socket not in ("", "None") else None,
            offset=properties.get("OffsetTransform"), span_life=properties.get("SpanLife"),
            end_destroy=properties.get("EndNotifyDestroy"), attach=properties.get("AttachToOwner"),
            montage=_soft_package(properties.get("MontageToPlay")),
            tag=properties.get("WeaponMeshTag"), section=properties.get("StartSection"),
            start=start, end=end,
            unverified=sorted(name for name in properties if name not in SPAWN_SETTINGS), unreadable=not readable))
        if len(found) == MAX_SPAWN_NOTIFIES:
            break
    return found


def _notify_window(notify):
    """(start, end) seconds of a notify state, or (None, None) unless both ends are timed in absolute seconds."""
    end = notify.get("EndLink")
    begin = notify.get("LinkValue")
    shift = notify.get("TriggerTimeOffset", 0.0)
    end_value, end_shift = (end.get("LinkValue"), notify.get("EndTriggerTimeOffset", 0.0)) if isinstance(end, dict) else (None, 0.0)
    timed = (notify.get("LinkMethod") == ABSOLUTE_LINK and isinstance(end, dict) and end.get("LinkMethod") == ABSOLUTE_LINK
             and all(type(number) in (int, float) for number in (begin, shift, end_value, end_shift)))
    return (max(0.0, float(begin + shift)), float(end_value + end_shift)) if timed else (None, None)


# NTE: a notify state that hides the equipped weapon or plays its animation montage section.
WEAPON_NOTIFY = "BP_PlayWeaponAnimNS_C"
WEAPON_SETTINGS = frozenset(("bHideWeapon", "BeginMeshHiddenMap", "EndMeshHiddenMap", "PlayAnimWeaponTag", "PlaySectionName",
                             "bEndStopWeaponMontage"))
# Weapon settings known to move the animation or the weapon elsewhere (another actor or socket): set at all, they
# refuse the clip. Any other unmodeled one (an opacity fade instead of a cut, saved runtime state) is reported only.
WEAPON_BLOCKING = frozenset(("PlayAnimWeaponType", "WeaponSocketName"))


def weapon_notifies(row, rows):
    """The weapon notify states of one exported sequence or montage ``row`` as plain facts:
    ``[{hides, holds, shows, reveals, plays, start, end, blocked, unverified, unreadable}]``. ``hides`` lists the weapon tags the window hides
    (``"*"`` for ``bHideWeapon``, which names none; a tag in ``BeginMeshHiddenMap`` only when
    ``EndMeshHiddenMap`` shows it again); ``holds`` the tags ``BeginMeshHiddenMap`` hides without showing them
    again (hidden from the window's start on); ``shows`` the tags ``BeginMeshHiddenMap`` shows for the window
    (``EndMeshHiddenMap`` hides them again) and ``reveals`` those it shows without hiding them again (shown from the
    window's start on), which matter for pieces hidden by default; ``plays`` is ``(tag, section)`` when the window plays a weapon
    montage section, else None. ``blocked`` names set ``WEAPON_BLOCKING`` settings and ``unverified`` the other
    properties this reader does not model. Nothing here is validated."""
    found = []
    for notify, target in notify_states(row, rows, WEAPON_NOTIFY):
        properties, readable = _notify_properties(target)
        start, end = _notify_window(notify)
        hides = ["*"] if properties.get("bHideWeapon") is True else []
        begin, after = (_flags(properties.get(key)) for key in ("BeginMeshHiddenMap", "EndMeshHiddenMap"))
        hides += sorted(tag for tag, hidden in begin.items() if hidden and after.get(tag) is False)
        tag, section = properties.get("PlayAnimWeaponTag"), properties.get("PlaySectionName")
        plays = (tag, section) if isinstance(tag, str) and tag not in ("", "None") and isinstance(section, str) and section not in ("", "None") else None
        blocked = sorted(name for name in properties if name in WEAPON_BLOCKING)
        unverified = sorted(name for name in properties if name not in WEAPON_SETTINGS | WEAPON_BLOCKING)
        holds = sorted(tag for tag, hidden in begin.items() if hidden and after.get(tag) is not False)
        shows = sorted(tag for tag, hidden in begin.items() if hidden is False and after.get(tag) is True)
        reveals = sorted(tag for tag, hidden in begin.items() if hidden is False and after.get(tag) is not True)
        found.append(dict(hides=hides, holds=holds, shows=shows, reveals=reveals, plays=plays, start=start, end=end,
                          blocked=blocked, unverified=unverified, unreadable=not readable))
        if len(found) == MAX_SPAWN_NOTIFIES:
            break
    return found


def _flags(value):
    """{key: bool} of an exported ``TMap<name, bool>`` (a list of Key/Value pairs); other shapes give {}."""
    return {item["Key"]: item["Value"] for item in value if isinstance(item, dict) and isinstance(item.get("Key"), str)
            and isinstance(item.get("Value"), bool)} if isinstance(value, list) else {}


SUBMESH_NOTIFY = "TsAnimNotifyStateSubMeshControl_C"
# The notify's "visible at start" flag (the game's own Chinese property name).
SUBMESH_VISIBLE = "开始是否可见"


def shown_components(row, rows):
    """Sorted blueprint component names (``MeshName``) the exported sequence ``row``'s submesh
    control notifies make visible. Only a notify whose visible-at-start flag is on counts;
    notify windows are not read, so a name only says the clip shows that component."""
    shown = set()
    for _notify, target in notify_states(row, rows, SUBMESH_NOTIFY):
        properties = target.get("Properties") if isinstance(target, dict) else None
        properties = properties if isinstance(properties, dict) else {}
        mesh = properties.get("MeshName")
        if isinstance(mesh, str) and mesh and properties.get(SUBMESH_VISIBLE) is True:
            shown.add(mesh)
    return sorted(shown)


SLOT_NOTIFY = "TsAnimNotifyStateChangeSlot_C"
HIDE_NOTIFY = "TsAnimNotifyStateHideMesh_C"


def _absolute_windows(row, rows, kind, length):
    """(properties, start, end) of each notify state of class ``kind`` timed in clip seconds,
    its end clamped to the clip's ``length``; others (and empty windows) are left out."""
    found = []
    for notify, target in notify_states(row, rows, kind):
        properties = target.get("Properties") if isinstance(target, dict) else None
        start, duration = notify.get("LinkValue"), notify.get("Duration")
        if (isinstance(properties, dict) and notify.get("LinkMethod") == "EAnimLinkMethod::Absolute"
                and type(start) in (int, float) and type(duration) in (int, float) and duration > 0):
            end = min(start + duration, length)
            if end - start > 1e-4:
                found.append((properties, float(start), float(end)))
    return found


def placed_components(row, rows):
    """``[(component, socket, start, end)]`` windows (clip seconds) in which the exported sequence
    ``row`` attaches a blueprint component to a socket (``ChangeSlot``) while its ``HideMesh``
    state says ``Hide`` off, explicitly: only the overlap of both counts, since the clip then
    both places and shows the component. Nothing here is validated against the blueprint."""
    length = (row.get("Properties") or {}).get("SequenceLength")
    if type(length) not in (int, float):
        return []
    shown = [(properties.get("ChildMeshName"), start, end)
             for properties, start, end in _absolute_windows(row, rows, HIDE_NOTIFY, length)
             if properties.get("Hide") is False]
    placed = set()
    for properties, start, end in _absolute_windows(row, rows, SLOT_NOTIFY, length):
        component, socket = properties.get("ComponentName"), properties.get("SwitchToSlotName")
        if not (isinstance(component, str) and component and isinstance(socket, str) and socket):
            continue
        for name, shown_start, shown_end in shown:
            low, high = max(start, shown_start), min(end, shown_end)
            if name == component and high - low > 1e-4:
                placed.add((component, socket, round(low, 6), round(high, 6)))
    return sorted(placed)


def submesh_windows(row, rows, length):
    """``[(component, start, end)]`` (clip seconds, end clamped to ``length``) in which the
    exported sequence or montage ``row``'s submesh control notifies make a blueprint component
    visible: only a notify timed in seconds, with its visible-at-start flag on, counts."""
    found = []
    for properties, start, end in _absolute_windows(row, rows, SUBMESH_NOTIFY, length):
        mesh = properties.get("MeshName")
        if isinstance(mesh, str) and mesh and properties.get(SUBMESH_VISIBLE) is True:
            found.append((mesh, round(start, 6), round(end, 6)))
    return sorted(found)


def _segment_source(segment):
    """The package a montage segment plays, or None. Packages are keyed by their virtual name; "/Game/..." references are the same package."""
    reference = segment.get("AnimReference") if isinstance(segment, dict) else None
    path = reference.get("ObjectPath") if isinstance(reference, dict) else None
    return (package_name(path) or path.rsplit(".", 1)[0]) if isinstance(path, str) and "." in path else None


def clip_of(clips, source):
    """``clips[source]`` (``clips`` maps AnimSequence packages to values), or None. Unreal package paths are
    case-insensitive and a montage may spell a folder another way than the clip's package (``skill`` for
    ``Skill``), so a miss falls back to the one key equal ignoring case."""
    if source is None:
        return None
    if source in clips:
        return clips[source]
    folded = [value for key, value in clips.items() if key.casefold() == source.casefold()]
    return folded[0] if len(folded) == 1 else None


def single_clip(row, clips):
    """(clip id, clip duration, play rate) of an exported montage ``row`` that plays exactly one
    converted clip from its start, or None for any other montage. ``clips`` maps an AnimSequence
    package to (clip id, duration)."""
    properties = row.get("Properties") if isinstance(row.get("Properties"), dict) else {}
    tracks = properties.get("SlotAnimTracks")
    track = tracks[0].get("AnimTrack") if isinstance(tracks, list) and len(tracks) == 1 and isinstance(tracks[0], dict) else None
    segments = track.get("AnimSegments") if isinstance(track, dict) else None
    if not isinstance(segments, list) or len(segments) != 1 or not isinstance(segments[0], dict):
        return None
    segment = segments[0]
    played = clip_of(clips, _segment_source(segment))
    numbers = [segment.get(key, default) for key, default in (("StartPos", 0.0), ("AnimStartTime", 0.0), ("AnimPlayRate", 1.0))]
    if (played is None or any(type(number) not in (int, float) for number in numbers)
            or numbers[0] != 0 or numbers[1] != 0 or not 0.1 <= numbers[2] <= 10 or segment.get("LoopingCount", 1) != 1):
        return None
    clip_id, duration = played
    return clip_id, duration, float(numbers[2])


def montage_windows(row, rows, clips):
    """(clip id, ``submesh_windows`` in clip seconds) of an exported montage ``row`` that plays
    exactly one converted clip from its start (notify times are montage seconds, so a play rate
    scales them to clip seconds), or None for any other montage. ``clips`` maps an
    AnimSequence package to (clip id, duration)."""
    played = single_clip(row, clips)
    if played is None:
        return None
    clip_id, duration, rate = played
    return clip_id, [(name, round(start * rate, 6), round(end * rate, 6))
                     for name, start, end in submesh_windows(row, rows, duration / rate)]


def _scaled(facts, rate):
    """``facts`` (notify facts with ``start``/``end`` montage seconds) in clip seconds, each with the play ``rate``."""
    result = []
    for fact in facts:
        scaled = dict(fact, rate=rate)
        for key in ("start", "end"):
            if fact[key] is not None:
                scaled[key] = round(fact[key] * rate, 6)
        result.append(scaled)
    return result


def montage_notifies(row, rows, clips, notifies):
    """(clip id, ``notifies(row, rows)`` facts in clip seconds, each with the montage's play ``rate``) of an
    exported montage ``row`` that plays exactly one converted clip from its start, or None.
    ``notifies`` is ``spawn_notifies`` or ``weapon_notifies``."""
    played = single_clip(row, clips)
    if played is None:
        return None
    return played[0], _scaled(notifies(row, rows), played[2])


def montage_clips(row, clips):
    """Sorted ids of the converted clips any segment of an exported montage ``row`` plays; ``clips`` maps an
    AnimSequence package to (clip id, duration)."""
    properties = row.get("Properties") if isinstance(row.get("Properties"), dict) else {}
    found = set()
    for track in properties.get("SlotAnimTracks") if isinstance(properties.get("SlotAnimTracks"), list) else []:
        segments = (track.get("AnimTrack") or {}).get("AnimSegments") if isinstance(track, dict) else None
        for segment in segments if isinstance(segments, list) else []:
            played = clip_of(clips, _segment_source(segment))
            if played is not None:
                found.add(played[0])
    return sorted(found)


# Montages of one clip that show a component at different times are not guessed between.
WINDOW_AGREEMENT = 0.05


def merge_windows(own, montages, length):
    """{component: [(start, end)]} visible windows of one clip from several independent
    ``submesh_windows`` lists (``own``: the clip's notifies; ``montages``: each montage's). A component's lists
    are each merged where they overlap; the clip's own list and the montages' lists add up,
    but montages that disagree (another count or a bound more than WINDOW_AGREEMENT off) give
    none for that component. A list without the component says nothing. Times clamp to
    ``length``."""
    def merged(windows):
        found = []
        for start, end in sorted((max(0.0, a), min(b, length)) for a, b in windows):
            if end - start <= 1e-4:
                continue
            if found and start <= found[-1][1] + 1e-4:
                found[-1][1] = max(found[-1][1], end)
            else:
                found.append([start, end])
        return [tuple(window) for window in found]

    result = {}
    for component in {name for source in (own, *montages) for name, _start, _end in source}:
        def of(source):
            return merged([(a, b) for name, a, b in source if name == component])
        lists = [windows for windows in (of(source) for source in montages) if windows]
        if lists and any(len(other) != len(lists[0]) or any(
                abs(a - c) > WINDOW_AGREEMENT or abs(b - d) > WINDOW_AGREEMENT
                for (a, b), (c, d) in zip(lists[0], other)) for other in lists[1:]):
            lists = []
        combined = merged(of(own) + (lists[0] if lists else []))
        if combined:
            result[component] = combined
    return result


def sequence(file, morph_names=(), *, skeleton=None, additive=False):
    # Long clips carry very large per-track curve data; keep only the fields extraction uses.
    rows = document(file, 256 * 1024 * 1024)
    matches = [row for row in rows if row.get("Type") == "AnimSequence"]
    if len(matches) != 1:
        return None
    properties = matches[0].get("Properties") or {}
    if "Skeleton" in properties and not isinstance(properties["Skeleton"], dict):
        raise ValueError("An animation Skeleton reference could not be resolved. Check the game files and rebuild the index.")
    if ((not additive and properties.get("AdditiveAnimType") not in (None, "AAT_None"))
            or (skeleton is not None and package_name(properties.get("Skeleton", {}).get("ObjectPath")) != skeleton)):
        morph_names = ()
    slim = {key: properties[key] for key in SEQUENCE_PROPERTIES if key in properties}
    # Unreal 5 cooked sequences keep the frame count and track map at the top level.
    compressed = matches[0].get("CompressedDataStructure")
    frames = compressed.get("CompressedNumberOfFrames") if isinstance(compressed, dict) else None
    if "NumFrames" not in slim and type(frames) is int:
        slim["NumFrames"] = frames
    table = properties.get("TrackToSkeletonMapTable")
    compressed_table = matches[0].get("CompressedTrackToSkeletonMapTable")
    if isinstance(table, list):
        slim["TrackToSkeletonMapTable"] = [dict(BoneTreeIndex=row["BoneTreeIndex"]) for row in table
                                           if isinstance(row, dict) and "BoneTreeIndex" in row]
    elif isinstance(compressed_table, list) and all(type(index) is int for index in compressed_table):
        slim["TrackToSkeletonMapTable"] = [dict(BoneTreeIndex=index) for index in compressed_table]
    try:
        morphs = sample_curves(matches[0], morph_names, slim.get("NumFrames"))
    except ValueError:
        # Morph curves are optional: a clip keeps its pose without them.
        morphs = None
    return dict(Type="AnimSequence", Name=matches[0].get("Name"), Properties=slim,
                MorphWeights=morphs, Effects=effect_notifies(matches[0], rows), Spawns=spawn_notifies(matches[0], rows),
                Weapon=weapon_notifies(matches[0], rows),
                Shown=shown_components(matches[0], rows), Placed=placed_components(matches[0], rows),
                Windows=submesh_windows(matches[0], rows, properties.get("SequenceLength")) if type(properties.get("SequenceLength")) in (int, float) else [])


def skeleton_order(source, bones, *, allow_extra_chains=False):
    """Each rig bone's row in ``source`` when it lists the rig's bones, each name once and
    under the same parent name, in a different order (Unreal links animation tracks to mesh bones
    by name through the Skeleton, whose names Unreal compares case-insensitively: a Skeleton may spell a
    bone ``Mouth`` where the mesh says ``mouth``) or with extra bones; None for the same order or any
    other difference. An extra Skeleton bone must be a leaf (nothing has it as a parent): the mesh does
    not skin it. Profiles may also allow omitted branches when every retained parent matches."""
    names, target = [bone["name"].casefold() for bone in source], [bone["name"].casefold() for bone in bones]
    if names == target or len(set(names)) != len(names) or len(set(target)) != len(target) or not set(target) <= set(names):
        return None
    known, parents = set(target), {bone["parent"] for bone in source if type(bone["parent"]) is int}
    if not allow_extra_chains and any(name not in known and index in parents for index, name in enumerate(names)):
        return None
    row = {name: index for index, name in enumerate(names)}
    order = [row[name] for name in target]
    for bone, file_row in zip(bones, order):
        parent, expected = source[file_row]["parent"], bone["parent"]
        if (type(parent) is not int or not -1 <= parent < len(names)
                or (names[parent] if parent >= 0 else None) != (target[expected] if expected >= 0 else None)):
            return None
    return order


def animation_reference(bones, rig, *, allow_extra_chains=False):
    """Check the mesh's declared skeleton (``source_skeleton`` bones) for conservative absolute-local playback.

    This fallback is only for Animation mode with the rig's own hierarchy, in the rig's
    order or, proven by name (``skeleton_order``), a different one: the reference is then
    returned in rig order together with that order. The native converter does no
    retargeting beyond a short BoneTree table, so absent trailing entries have the same
    absolute-local behavior as Animation. Explicit other modes require native
    mesh-targeted conversion first.
    """
    order = skeleton_order(bones, rig["bones"], allow_extra_chains=allow_extra_chains)
    if order is None and len(bones) != len(rig["bones"]):
        raise ValueError("The animation source skeleton requires unsupported retargeting.")
    if order is not None:
        bones = [{**bones[row], "parent": bone["parent"]} for bone, row in zip(rig["bones"], order)]
    return validate_rig({**rig, "bones": bones})


def source_skeleton(client, skeleton):
    """Reference bones of a game Skeleton whose BoneTree uses only Animation retargeting.

    A BoneTree longer than the reference skeleton (stale entries left by removed bones)
    is accepted: every entry must still use Animation retargeting, so no alignment of
    the extra entries can change a bone's mode, and the converter verifies every
    exported bone against this reference.
    """
    return skeleton_and_virtual_bones(client, skeleton)[0]


def skeleton_and_virtual_bones(client, skeleton):
    """``source_skeleton`` bones with the number of virtual bones the Skeleton declares.

    Unreal appends virtual bones after the real ones, so an authored track index from the real bone
    count up to that many more addresses a virtual bone: derived at runtime, not a rig bone."""
    rows = document(client.export("json", skeleton, client.work / "source-skeleton")[0])
    sources = [row for row in rows if row.get("Type") == "Skeleton"]
    if len(sources) != 1:
        raise ValueError("The animation source skeleton is unavailable.")
    source = sources[0]
    reference = source.get("ReferenceSkeleton", {})
    infos, poses = reference.get("FinalRefBoneInfo"), reference.get("FinalRefBonePose")
    modes = source.get("Properties", {}).get("BoneTree")
    if (not isinstance(infos, list) or not isinstance(poses, list) or not isinstance(modes, list)
            or len(poses) != len(infos)
            or any(not isinstance(mode, dict) or mode.get("TranslationRetargetingMode") != "EBoneTranslationRetargetingMode::Animation"
                   for mode in modes)):
        raise ValueError("The animation source skeleton requires unsupported retargeting.")
    virtual = source.get("Properties", {}).get("VirtualBones")
    return [dict(name=info["Name"], parent=info["ParentIndex"],
                 translation=[pose["Translation"][axis] for axis in ("X", "Y", "Z")],
                 rotation=[pose["Rotation"][axis] for axis in ("X", "Y", "Z", "W")],
                 scale=[pose["Scale3D"][axis] for axis in ("X", "Y", "Z")])
            for info, pose in zip(infos, poses)], len(virtual) if isinstance(virtual, list) else 0


def folded_paths(paths):
    """Package paths grouped case-insensitively, as Unreal resolves package names."""
    groups = collections.defaultdict(list)
    for path in paths:
        groups[path.casefold()].append(path)
    return groups


def is_base_clip(item):
    """A complete, non-additive clip within the viewer's frame and duration limits."""
    properties = item["Properties"]
    return (properties.get("AdditiveAnimType") in (None, "AAT_None")
            and bool(properties.get("TrackToSkeletonMapTable"))
            and type(properties.get("NumFrames")) is int
            and 2 <= properties["NumFrames"] <= 60000
            and type(properties.get("SequenceLength")) in (int, float)
            and 0 < properties["SequenceLength"] <= 3600)


def clip_id(name, package, used):
    result = _available_id(name, package, {key.casefold() for key in used})
    used.add(result)
    return result


def _available_id(name, package, occupied):
    stem = re.sub(r"[^A-Za-z0-9_-]", "_", name)[:48].strip("_") or "clip"
    result = stem
    if result.casefold() in occupied:
        result = stem + "_" + hashlib.sha256(package.encode()).hexdigest()[:12]
    if result.casefold() in occupied:
        raise ValueError("Game clip identities are ambiguous.")
    return result


def preserve_library(asset, output, rig, previous=None, *, validated_morphs=None):
    original = asset / "Animation"
    if original.exists():
        if original.is_symlink() or not original.is_dir():
            raise ValueError("The existing Animation path must be an ordinary directory.")
        files = list(original.rglob("*"))
        if (len(files) > 4096 or any(file.is_symlink() for file in files)
                or sum(file.stat().st_size for file in files if file.is_file()) > MAX_LIBRARY_BYTES):
            raise ValueError("The existing Animation directory contains linked or oversized resources.")
        # Preserve original exports and other user files as well as catalog clips.
        shutil.copytree(original, output, dirs_exist_ok=True)
    catalog = original / "manifest.json"
    if not catalog.is_file():
        return {}
    manifest = document(catalog)
    # The same skeleton can gain semantics (and so a new fingerprint); its clips stay valid.
    old_id = manifest.get("skeleton_id")
    same_skeleton = (previous is not None and old_id == previous["id"]
                     and previous["bones"] == rig["bones"])
    if (manifest.get("format") != "mod-viewer-animations" or manifest.get("version") != 1
            or (old_id != rig["id"] and not same_skeleton)):
        return {}
    check = rig if old_id == rig["id"] else {**rig, "id": old_id}
    entries = manifest.get("clips", [])
    if not isinstance(entries, list) or len(entries) > 1024:
        raise ValueError("Existing animation catalog is invalid.")
    result = {}
    total = 0
    for entry in entries:
        key = entry.get("id")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key) or key in result:
            raise ValueError("Existing animation IDs are invalid.")
        metadata, _data = read_clip(str(catalog.parent), entry, check, validated_morphs=validated_morphs)
        total += (catalog.parent / metadata["data_file"]).stat().st_size
        if total > MAX_LIBRARY_BYTES:
            raise ValueError("Animation library exceeds its size limit.")
        if check is not rig:
            write_document(output / entry["file"], {**metadata, "skeleton_id": rig["id"]}, 1024 * 1024)
        result[key] = entry
    return result


def check_library(library):
    if sum(file.stat().st_size for file in library.rglob("*") if file.is_file()) > MAX_LIBRARY_BYTES:
        raise ValueError("The extracted animation library exceeds its size limit.")


class ClipWriter:
    """Job-local ownership and byte accounting for the verified staging directory."""

    def __init__(self, library, entries, existing):
        self.library, self.entries, self.existing = library, entries, existing
        self.owners = collections.defaultdict(set)
        self.sources = collections.defaultdict(dict)
        self.used = set()
        self.sizes = {file.relative_to(library).as_posix().casefold(): file.stat().st_size
                      for file in library.rglob("*") if file.is_file()}
        self.total = sum(self.sizes.values())
        for key in entries:
            self._index(key)

    def _files(self, key):
        return [name.replace("\\", "/").casefold() for name in
                (self.entries[key]["file"], self.existing[key]["data_file"])]

    def _source(self, key):
        source = self.existing.get(key, {}).get("source")
        return source if isinstance(source, str) else None

    def _index(self, key):
        self.used.add(key.casefold())
        if source := self._source(key):
            self.sources[source][key] = None
        for file in self._files(key):
            self.owners[file].add(key)

    def discard(self, source):
        for key in self.sources.pop(source, {}):
            names = (self.entries[key]["file"], self.existing[key]["data_file"])
            for file, name in zip(self._files(key), names):
                self.owners[file].discard(key)
                if not self.owners[file]:
                    (self.library / name).unlink(missing_ok=True)
                    self.total -= self.sizes.pop(file, 0)
            del self.entries[key], self.existing[key]
            self.used.discard(key.casefold())

    def key(self, source, name, hashes, *, retry=False):
        preferred = clip_id(name, source, set())
        legacy = self.existing.get(preferred)
        candidates = list(self.sources.get(source, ()))
        if legacy and not legacy.get("source") and self.entries[preferred]["name"] == name and legacy["sha256"] in hashes:
            candidates.append(preferred)
        for key in candidates:
            if (self.entries[key]["file"] == key + ".json" and self.existing[key]["data_file"] == key + ".bin"
                    and all(self.owners[file] == {key} for file in self._files(key))):
                return key
        for _ in range(2 if retry else 1):
            key = _available_id(name, source, self.used)
            self.used.add(key.casefold())
            if not any(key.casefold() + suffix in self.sizes for suffix in (".json", ".bin")):
                return key
        raise ValueError("Extracted clips conflict with preserved user files.")

    def write(self, key, name, duration, binary, metadata, rig, validated_morphs):
        entry = dict(id=key, name=name[:128], file=key + ".json", duration=duration)
        (self.library / metadata["data_file"]).write_bytes(binary)
        write_document(self.library / entry["file"], metadata, 1024 * 1024)
        for name in (entry["file"], metadata["data_file"], metadata.get("morphs", {}).get("file")):
            if name:
                size = (self.library / name).stat().st_size
                self.total += size - self.sizes.get(name.casefold(), 0)
                self.sizes[name.casefold()] = size
        if self.total > MAX_LIBRARY_BYTES or (len(self.entries) >= 1024 and key not in self.entries):
            raise ValueError("The extracted animation library exceeds its size limit.")
        read_clip(str(self.library), entry, rig, validated_morphs=validated_morphs)
        if previous := self._source(key):
            self.sources[previous].pop(key, None)
        self.entries[key], self.existing[key] = entry, metadata
        self._index(key)


@dataclass(frozen=True)
class Layout:
    """Where one game's skeletal meshes, animations and optional stages live in the virtual package tree."""
    game: str
    search_root: str
    character_root: Callable[[str], str]
    # Skeleton package -> animation folder; None means the character folder.
    animation_root: Optional[Callable[[str], str]]
    shared_layers: bool
    structural_fallback: Optional[Callable] = None
    common_prefix: Optional[Callable] = None
    local_layer: Optional[Callable] = None
    # Reads the bones a game's outfit physics simulates: (client, skeleton, rig, cancel) -> found | None.
    physics_bones: Optional[Callable] = None
    # Reads the game's props from build's keyword arguments (see build): returns (props, skipped_props).
    extract_props: Optional[Callable] = None
    # Props the game spawns on a socket from a clip notify (NTE; see nte_props).
    spawn_props: bool = False
    # Further folders searched like search_root when there is no game index (NTE ships outfits in a second tree).
    extra_search_roots: tuple = ()
    # Whether morph targets carry the game's normal deltas (NTE's lip-corner pairs make them swing; see game-extract-nte.md).
    morph_normals: bool = True
    # The material scalar holding a section's opacity; set when rig extraction writes Materials.json (NTE writes it with its Asset).
    opacity_scalar: Optional[str] = None
    ramp: Optional[Callable] = None
    # The material texture parameter holding a translucent section's base color, extracted from the game as its Diffuse.
    diffuse_parameter: Optional[str] = None
    masked_diffuse_parameter: Optional[str] = None
    masked_diffuse_parent: Optional[str] = None
    # Optional packed normal texture parameter, resolved through the section's material parents.
    normal_parameter: Optional[str] = None
    # Compare captured slots with the section's game texture parameters during extraction.
    texture_slot_labels: Optional[dict] = None
    # The game's own static switch for a see-through garment: a masked section with it on records its see-through mask.
    translucent_switch: Optional[str] = None
    effect_mask: Optional[Callable] = None
    compare_uhd: bool = False
    # The TypeMask texture whose red channel is a switched garment's see-through mask.
    translucent_mask_parameter: Optional[str] = None
    # The character shader's remap (offset, width) of that red channel: multiplier 1, range 0..1, proven from its pixel shader.
    translucent_mask_range: tuple = (0.0, 1.0)
    # (client, character root) -> candidate packages for leftover components.
    companions: Optional[Callable] = None
    # Whether a companion's rest pose must equal the rig's on all its bones ("all") or on its skinned bones ("skinned").
    companion_rest: str = "all"
    # Allow whole unskinned Skeleton branches outside the mesh's parent-closed bone set.
    allow_extra_chains: bool = False
    # An exact package selected by the adapter still needs geometry verification.
    rig_package: Optional[str] = None
    # Complete native discovery already verified against a selective archive index.
    animation_packages: Optional[dict] = None
    facial_folders: tuple = ()


def section_shapes(file):
    rows = [row for row in document(file) if isinstance(row, dict) and row.get("Type") == "SkeletalMesh"]
    lods = rows[0].get("LODModels") if len(rows) == 1 else None
    if not isinstance(lods, list) or not lods or not isinstance(lods[0].get("Sections"), list):
        return None
    return {(section.get("NumVertices"), section.get("NumTriangles", 0) * 3) for section in lods[0]["Sections"]}


def verify_candidates(client, captured, candidates, cancel):
    """Return (package, mesh, palettes, matched_components) for meshes proven against captured geometry.

    Only the meshes proving the most components compete, so props in other meshes do not block the body.
    """
    matches = []
    for number, candidate in enumerate(candidates):
        check_cancelled(cancel)
        native_file = client.export("mesh", candidate, client.work / "meshes", "ueformat")[0]
        try:
            mesh = read_mesh(native_file)
        except (ValueError, KeyError, IndexError):
            continue
        proven = []
        for index, component in enumerate(captured):
            try:
                proven.append((index, match_components([component], mesh)[0]))
            except (ValueError, KeyError, IndexError):
                continue
        if proven:
            matches.append((candidate, mesh, [row[1] for row in proven], [row[0] for row in proven]))
    best = max((len(row[3]) for row in matches), default=0)
    return [row for row in matches if len(row[3]) == best]


def manifest_props(props):
    """Manifest prop entries: everything but the report-only ``source``, ``section``, ``placed``,
    ``texture_error`` and ``unverified_settings``."""
    return [{key: value for key, value in prop.items()
             if key not in ("source", "section", "placed", "texture_error", "unverified_settings")} for prop in props]


def report_props(props):
    """Extraction report summaries of the written props."""
    return [dict(id=prop["id"], name=prop["name"], source=prop["source"], textures=sorted(prop.get("textures", {})),
                 **({"texture_error": prop["texture_error"]} if "texture_error" in prop else {}),
                 **({"unverified_settings": prop["unverified_settings"]} if "unverified_settings" in prop else {}))
            for prop in props]


def rest_worlds(bones, *, affine=False):
    """Compose validated reference transforms, rejecting malformed or cyclic hierarchies."""
    import numpy as np

    local, parents = [], []
    for bone in bones:
        parent = bone["parent"]
        if type(parent) is not int or not -1 <= parent < len(bones):
            raise ValueError("Invalid companion skeleton parent.")
        translation, rotation, scale = [np.asarray(bone[key], dtype=float) for key in ("translation", "rotation", "scale")]
        if (translation.shape != (3,) or rotation.shape != (4,) or scale.shape != (3,)
                or any(not np.isfinite(value).all() or (np.abs(value) > 1e6).any() for value in (translation, rotation, scale))):
            raise ValueError("Invalid companion reference transform.")
        length = np.linalg.norm(rotation)
        if (abs(length - 1) > .001 or np.min(np.abs(scale)) < 1e-6
                or (not affine and np.any(np.abs(scale - scale[0]) > .002 * abs(scale[0])))):
            raise ValueError("Invalid companion reference rotation or scale.")
        local.append(local_transform_matrix(translation, rotation / length, scale))
        parents.append(parent)
    worlds = [None] * len(bones)
    for index in range(len(bones)):
        chain, visiting = [], set()
        current = index
        while current >= 0 and worlds[current] is None:
            if current in visiting:
                raise ValueError("Cyclic companion skeleton.")
            visiting.add(current)
            chain.append(current)
            current = parents[current]
        for current in reversed(chain):
            parent = parents[current]
            worlds[current] = local[current] if parent < 0 else worlds[parent] @ local[current]
            if not np.isfinite(worlds[current]).all():
                raise ValueError("Invalid companion world reference transform.")
    return worlds


def sub_skeleton_map(primary, mesh, *, affine=False, worlds_for=None):
    """Prove named bones, the induced parent hierarchy and identical world reference transforms.

    ``worlds_for`` limits the reference-world comparison to those ``mesh`` bone ordinals;
    names and hierarchy are always proven for every bone.
    """
    import numpy as np

    index = {bone["name"]: number for number, bone in enumerate(primary["bones"])}
    names = {bone["name"] for bone in mesh["bones"]}
    if not names or len(index) != len(primary["bones"]) or len(names) != len(mesh["bones"]):
        return None
    try:
        primary_worlds, mesh_worlds = rest_worlds(primary["bones"], affine=affine), rest_worlds(mesh["bones"], affine=affine)
    except (ValueError, TypeError, KeyError):
        return None
    # Two meshes of one skeleton may store reference poses that differ by float rounding noise,
    # which grows with the skeleton's extent: translations tolerate that noise, the rotation/scale
    # block (unit-sized entries) a small fixed bound.
    translation_bound = float_noise_bound(max((float(np.abs(world[:3, 3]).max()) for world in mesh_worlds), default=0), floor=1e-4)
    result = []
    for ordinal, bone in enumerate(mesh["bones"]):
        target = index.get(bone["name"])
        if target is None:
            return None
        parent = mesh["bones"][bone["parent"]]["name"] if bone["parent"] >= 0 else None
        ancestor = primary["bones"][target]["parent"]
        while ancestor >= 0 and primary["bones"][ancestor]["name"] not in names:
            ancestor = primary["bones"][ancestor]["parent"]
        expected = primary["bones"][ancestor]["name"] if ancestor >= 0 else None
        if parent != expected:
            return None
        if worlds_for is None or ordinal in worlds_for:
            ours, theirs = primary_worlds[target], mesh_worlds[ordinal]
            if (np.abs(ours[:3, 3] - theirs[:3, 3]).max() > translation_bound
                    or not np.allclose(ours[:3, :3], theirs[:3, :3], rtol=1e-5, atol=5e-4)):
                return None
        result.append(target)
    return result


def skinned_bones(mesh):
    """The ordinals of the bones that carry a positive weight in *mesh*."""
    return {bone for vertex in mesh["weights"] for bone, weight in vertex if weight}


def adopt_companions(client, captured, primary, primary_package, proven, character_root, cancel, layout, *, morph_meshes=None):
    """Prove leftover components (props) against compatible sub-skeletons of the primary rig.

    Companion meshes come from ``layout.companions``; with
    ``layout.companion_rest`` ``skinned``, a companion's rest pose must equal the rig's only on the bones it
    skins. A component is adopted only when exactly one companion mesh proves it; its palette is remapped
    to primary bones.
    """
    remaining = [index for index in range(len(captured)) if index not in proven]
    if not remaining or layout.companions is None:
        return {}
    try:
        # The shape index covers only some character folders. It must never hide
        # accessories elsewhere or a second matching mesh that makes proof ambiguous.
        names = list(dict.fromkeys(layout.companions(client, character_root)))
    except ExtractionCancelled:
        raise
    except ValueError:
        return {}
    if len(names) > 64:
        return {}
    found = {}
    for package in names:
        check_cancelled(cancel)
        if package == primary_package:
            continue
        try:
            mesh = read_mesh(client.export("mesh", package, client.work / "companions", "ueformat")[0])
        except (ValueError, KeyError, IndexError):
            continue
        mapping = sub_skeleton_map(primary, mesh, worlds_for=skinned_bones(mesh) if layout.companion_rest == "skinned" else None)
        if mapping is None:
            continue
        if morph_meshes is not None and mesh.get("morphs"):
            morph_meshes[package] = mesh
        for index in remaining:
            try:
                palette = match_components([captured[index]], mesh)[0]
            except (ValueError, KeyError, IndexError):
                continue
            palette["bone_map"] = [mapping[bone] for bone in palette["bone_map"]]
            found.setdefault(index, []).append((package, palette))
    return {index: rows[0] for index, rows in found.items() if len(rows) == 1}


MAX_GAME_TEXTURES = 32
MAX_GAME_TEXTURE_BYTES = 64 * 1024 * 1024


def component_opacity(client, captured, sources, mesh_rows, scalar, cancel, *, diffuse=None, read_texture=None, switch=None,
                      mask_parameter=None, mask_range=(0.0, 1.0), has_diffuse=frozenset(), materials=None, ramp=None, portrait=None,
                      normal_parameter=None, slot_label_inputs=None, auxiliary=None, diagnostics=None,
                      masked_diffuse_parameter=None, masked_diffuse_parent=None, effect_mask=None):
    """The blend mode and opacity of each proven captured component, read from its game section's material.

    *sources* maps a captured component index to ``(mesh package, native first index)`` and *mesh_rows* holds
    the already exported rows of the primary mesh. A translucent section whose material has the *diffuse*
    texture parameter offers that texture as its Diffuse (read only for a captured index not in *has_diffuse*,
    whose Asset component names none yet): ``read_texture(package)`` returns its DDS bytes.
    A masked section whose material turns the static *switch* on keeps its blend family and records its
    see-through mask, remapped by *mask_range* (offset, width): the red channel of the *mask_parameter*
    texture, offered as its light map (WWMI's light-map slot is that texture), or the diffuse alpha when the
    material sets no such texture.
    Returns ``(objects, unread, roles)``: ``{object key: [entries]}``, the components or textures that could
    not be read with their reasons, and ``{captured index: {role: (file name, DDS bytes)}}`` of the game
    textures offered as the components' ``diffuse`` and ``light_map`` roles."""
    work = client.work / "materials"

    def rows(package, folder):
        check_cancelled(cancel)
        value = document(client.export("json", package, folder)[0])
        if not isinstance(value, list):
            raise ValueError("The game metadata is incomplete.")
        return value

    # The switch and its texture parameters can be supplied by different
    # instances in the same material chain.
    reader = MaterialReader(rows, work, scalar, switch, inherit_textures=True,
                            surface_parameters=materials.surface_parameters if materials else None)
    meshes, objects, unread, roles, stored, total = {}, {}, [], {}, {}, 0

    def stored_name(texture):
        """``(file name, DDS bytes)`` of a game texture, read once; raises ValueError past the extraction limits."""
        nonlocal total
        if texture not in stored:
            if len(stored) >= MAX_GAME_TEXTURES or total >= MAX_GAME_TEXTURE_BYTES:
                raise ValueError("The game material textures exceed the extraction limit.")
            data = read_texture(texture)
            stored[texture] = f"{texture.rsplit('/', 1)[-1][:64]}-{hashlib.sha256(data).hexdigest()[:8]}.dds", data
            total += len(data)
        return stored[texture]

    def stored_texture(component, texture, failure):
        """:func:`stored_name` of *texture*, or None when there is none to read or it cannot be read (recorded)."""
        if not texture or read_texture is None:
            return None
        try:
            return stored_name(texture)
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, OSError) as error:
            unread.append(dict(object=component["object"], index_offset=component["first_index"], texture=texture,
                               reason=str(error) if isinstance(error, ValueError) else failure))
            return None

    pending_ramps = []
    pending_portraits = []
    pending_normals = []
    pending_maps = []
    for index in sorted(sources):
        package, first = sources[index]
        component = captured[index]
        try:
            if package not in meshes:
                meshes[package] = mesh_sections(mesh_rows[package] if package in mesh_rows else rows(
                    package, work / "meshes" / hashlib.sha256(package.encode("utf-8")).hexdigest()[:12]))
            material = section_material(*meshes[package], first)
            if material is None:
                raise ValueError("The mesh section's material slot is empty.")
            facts = reader.facts(material)
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as error:
            unread.append(dict(object=component["object"], index_offset=component["first_index"],
                               reason=str(error) if isinstance(error, ValueError) else "The material could not be read."))
            continue
        if materials is not None:
            materials.add(component, package, first, facts)
        if slot_label_inputs is not None:
            slot_label_inputs[index] = facts["params"]
        mode = blend_mode(facts["blend"])
        texture = (facts["params"].get(diffuse)
                   if diffuse and mode == "translucent" and index not in has_diffuse else None)
        switched = mode == "masked" and bool(facts["switch"])
        cutoff = None
        parent = (facts.get("native") or {}).get("parent")
        if (mode == "masked" and not switched and parent and masked_diffuse_parent
                and parent.rsplit("/", 1)[-1] == masked_diffuse_parent):
            parameter = parameter_name(facts["params"], masked_diffuse_parameter)
            if parameter and facts["params"][parameter]:
                cutoff = facts["clip"]
                if index not in has_diffuse:
                    texture = facts["params"][parameter]
                # Preserve an existing diffuse assignment on subsequent label discovery.
                if slot_label_inputs is not None:
                    slot_label_inputs[index] = {k: v for k, v in facts["params"].items() if k != parameter}
        effect = mode == "masked" and not switched and cutoff is None and effect_mask and effect_mask(facts)
        mask_texture = facts["params"].get(mask_parameter) if (switched or effect) and mask_parameter else None
        base = stored_texture(component, texture, "The material texture could not be read.")
        if base:
            roles.setdefault(index, {})["diffuse"] = base
        mask = stored_texture(component, mask_texture, "The translucent mask texture could not be read.")
        if mask:
            roles.setdefault(index, {})["light_map"] = mask
        # A switched section whose material sets no TypeMask of its own (the base default is black) takes its
        # see-through from the base color alpha instead.
        alpha_mask = switched and bool(mask_parameter) and not mask_texture
        remapped = bool(mask or alpha_mask)
        # The mask alone controls a see-through garment's intensity, so its opacity scalar is not recorded.
        opacity = None if remapped else facts["opacity"]
        row = opacity_sidecar.entry(
            component["first_index"], component["index_count"], mode, opacity,
            material.rsplit("/", 1)[-1], light_map_mask=bool(mask), diffuse_alpha_mask=alpha_mask, alpha_cutoff=cutoff,
            mask_offset=mask_range[0] if remapped else None, mask_width=mask_range[1] if remapped else None)
        objects.setdefault(component["object"], []).append(row)
        if portrait:
            pending_portraits.append((index, component, facts))
        if ramp:
            pending_ramps.append((component, facts, row))
        if normal_parameter:
            pending_normals.append((index, component, facts["params"].get(normal_parameter)))
        for slot, binding in (auxiliary or {}).items():
            params = facts["params"]
            texture = parameter_name(params, binding["parameter"])
            record = dict(component=index, slot=slot, parameter=binding["parameter"], status="disabled")
            if binding.get("observe_only"):
                if diagnostics is not None and texture and params[texture]:
                    diagnostics.append(dict(record, status="unsupported"))
                continue
            switches = (facts.get("effective") or {}).get("switches", {})
            switch = parameter_name(switches, binding["switch"])
            if diagnostics is not None:
                diagnostics.append(record)
            if switch and switches[switch] is True:
                record["status"] = "missing"
                if texture and params[texture]:
                    record["status"] = "unmatched"
                    if binding.get("stage_if_missing"):
                        pending_maps.append((index, component, binding["parameter"], params[texture], record))
    # Preserve priority for coverage and base color under the shared texture budget.
    for index, component, package in pending_normals:
        normal = stored_texture(component, package, "The normal texture could not be read.")
        if normal:
            roles.setdefault(index, {})["normal_map"] = normal
    # Give masks and missing base colors first use of the shared texture budget.
    for component, facts, row in pending_ramps:
        curve = ramp(facts, lambda package: stored_texture(component, package, "The shading ramp could not be read."))
        if curve:
            row["shading_ramp"] = curve
    for index, component, facts in pending_portraits:
        def fetch(package, component=component):
            return stored_texture(component, package, "The portrait texture could not be read.")

        item = component_textures.portrait_inputs(portrait, facts, diffuse, fetch)
        roles.setdefault(index, {})["portrait"] = item
    for index, component, label, package, record in pending_maps:
        texture = stored_texture(component, package, "The auxiliary texture could not be read.")
        if texture:
            roles.setdefault(index, {}).setdefault("surface", {})[label] = texture
        else:
            record["status"] = "unreadable"
    return objects, unread, roles


def _physics_fields(physics):
    """Manifest fields for the outfit's game physics chains: bones and, when read, their settings."""
    if not physics:
        return {}
    bones, settings = physics
    return dict(physics_bones=bones, **({"physics_settings": settings} if settings else {}))


def _reuse_original(root, asset, output, rig, previous, validated_morphs, skeleton, originals, head, physics, export_targets, name,
                    by_name=False):
    """Install a skin's rig and a pointer to the extracted original on its Skeleton; the clips stay there.

    The face morph weights come with the original's clips, but a skin is its own mesh with its own capture, so
    its morph targets are extracted from that mesh (``export_targets(directory)``) and bind to its own vertices."""
    link, offered = skin_reuse.find_original(root, originals(), skeleton, rig, name, by_name=by_name)
    output.mkdir(parents=True, exist_ok=True)
    library = output / "Animation"
    library.mkdir()
    entries = preserve_library(asset, library, rig, previous, validated_morphs=validated_morphs)
    # Keep binaries shared with user clips when replacing the skin's game clips.
    existing = {key: document(library / entry["file"]) for key, entry in entries.items()}
    writer = ClipWriter(library, entries, existing)
    for source in list(writer.sources):
        writer.discard(source)
    targets = export_targets(library)
    manifest = dict(
        format="mod-viewer-animations", version=1, skeleton_id=rig["id"], clips=list(entries.values()), sequences=[],
        runtime_bones=[], shared_layers=[], shared_layer_masks=[], layer_bones=[], original=link, **_physics_fields(physics),
        **({"morph_targets": targets} if targets else {}))
    write_document(library / "manifest.json", manifest, 1024 * 1024)
    check_library(library)
    write_document(output / "Rig.json", {key: value for key, value in rig.items() if key != "id"}, 2 * 1024 * 1024)
    report = dict(head, reused_from=link["asset"], bones=len(rig["bones"]), clips=len(offered["clips"]), imported=0,
                  secondary=0, skipped=0, rest_adjusted_bones=len(offered["moved"]),
                  morph_components=len(targets["components"]) if targets else 0)
    (output / "RigExtraction.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


@dataclass(frozen=True)
class _MotionCatalog:
    anim_root: str
    discover: Callable
    sequences: dict
    skipped_items: dict
    source_bones: list | None
    virtual: int
    order: list | None
    inverse: list | None
    reference_failure: str | None
    reject: Callable
    bases: dict
    common: str | None
    original: tuple | None
    pairs: dict


@dataclass(frozen=True)
class _ConvertedClips:
    library: Path
    entries: dict
    existing: dict
    morph_targets: dict | None
    provenance: list
    imported: int
    secondary: int
    convert: Callable


@dataclass(frozen=True)
class _Composition:
    sequences: list
    name_sequences: int
    skipped_sequences: list
    sequence_error: str | None
    props: list
    skipped_props: list
    prop_error: str | None


def _discover_motion(
        client, layout, root, character_root, skin_root, skeleton, mesh, facial_names, rig, originals,
        cancel):
    anim_root = character_root if layout.animation_root is None else layout.animation_root(skeleton)
    discovered = {}

    def discover(kind):
        if layout.animation_packages is not None:
            return layout.animation_packages[kind]
        if kind not in discovered:
            discovered[kind] = list_packages(client, kind, anim_root, cancel)
        return discovered[kind]

    packages = discover("AnimSequence")
    if not packages:
        raise ValueError("No character animation sequences were found.")
    metadata_dir = client.work / "animation-metadata"
    metadata_files = client.batch("json", packages, metadata_dir)
    sequences, skipped_items = {}, {}
    other_skeletons = {}

    # The declared Skeleton is read once: its order decides how authored track maps are read, and
    # an unusable one is reported only when a clip needs it.
    order = source_bones = reference_failure = None
    virtual = 0
    try:
        source_bones, virtual = skeleton_and_virtual_bones(client, skeleton)
        order = skeleton_order(source_bones, rig["bones"], allow_extra_chains=layout.allow_extra_chains)
    except ExtractionCancelled:
        raise
    except (ValueError, KeyError, TypeError) as error:
        reference_failure = str(error) if isinstance(error, ValueError) else "Animation source skeleton metadata is incomplete."
    inverse = None if order is None else inverse_order(order, len(rig["bones"]), len(source_bones))

    def reject(kind, source, reason, base=None):
        item = dict(kind=kind, source=source, reason=reason)
        if base is not None:
            item["base"] = base
        skipped_items[source] = item

    for package in packages:
        check_cancelled(cancel)
        file = exported_file(metadata_files.get(package), metadata_dir, ".json")
        if file is None:
            reject("metadata", package, "The native tool could not export sequence metadata.")
            continue
        facial = any(package.startswith(f"{anim_root}/{folder}/") for folder in layout.facial_folders)
        item = sequence(file, facial_names if facial else mesh.get("morphs", {}), skeleton=skeleton, additive=facial)
        if not item:
            reject("metadata", package, "The exported package does not contain one animation sequence.")
            continue
        properties = item.get("Properties", {})
        owner = package_name(properties.get("Skeleton", {}).get("ObjectPath"))
        if owner != skeleton:
            other_skeletons[package] = owner
            continue
        if facial and properties.get("AdditiveAnimType") not in (None, "AAT_None"):
            item["facial_tracks"] = properties.get("TrackToSkeletonMapTable")
        if source_bones and virtual and isinstance(properties.get("TrackToSkeletonMapTable"), list):
            # Tracks on the Skeleton's virtual bones are not rig bones; any other index stays and is validated later.
            real = len(source_bones)
            properties["TrackToSkeletonMapTable"] = [
                row for row in properties["TrackToSkeletonMapTable"]
                if not (type(row["BoneTreeIndex"]) is int and real <= row["BoneTreeIndex"] < real + virtual)]
        if inverse is not None and isinstance(properties.get("TrackToSkeletonMapTable"), list):
            # Authored track maps index the Skeleton; every later stage works in rig order.
            rig_tracks = []
            for row in properties["TrackToSkeletonMapTable"]:
                bone = row["BoneTreeIndex"]
                if type(bone) is int and 0 <= bone < len(inverse):
                    if inverse[bone] is None:
                        continue  # an omitted Skeleton branch moves nothing in this rig
                    bone = inverse[bone]
                rig_tracks.append(dict(BoneTreeIndex=bone))
            properties["TrackToSkeletonMapTable"] = rig_tracks
        sequences[package] = item
    bases = {path: item for path, item in sequences.items() if is_base_clip(item)}
    # An outfit with a Skeleton of its own plays the character-level clips (shared by every outfit) that sit on
    # another outfit's Skeleton: none of them is on this one, and they all sit on a single other Skeleton. Those
    # clips stay with the extracted original, whose rig must map onto this one; only the outfit's own clips and
    # its own ribbon layers (baked against the original's clips below) are extracted here.
    common = layout.common_prefix(character_root) if layout.common_prefix else None
    original = None
    if originals is not None and layout.shared_layers and common:
        owners = {other for package, other in other_skeletons.items() if package.startswith(common)}
        if len(owners) == 1 and not any(package.startswith(common) for package in sequences):
            original = skin_reuse.find_original(root, originals(), owners.pop(), rig, character_root.rsplit("/", 1)[-1])
    if not bases and original is None:
        raise ValueError("No compatible skeletal animation clips were found for the verified rig.")
    pairs = {}
    named_packages = folded_paths(packages)
    for package, item in bases.items():
        if not common or not layout.local_layer or not package.startswith(common):
            continue
        layer_path = layout.local_layer(skin_root, item)
        named = named_packages.get(layer_path.casefold(), [])
        if len(named) > 1:
            reject("layer", named[0], "Several secondary clips differ only in letter case.", package)
            continue
        layer_path = named[0] if named else layer_path
        layer = sequences.get(layer_path)
        if layer is None:
            if layer_path in packages:
                reason = ("Secondary clip skeleton differs from the verified body skeleton." if layer_path in other_skeletons
                          else skipped_items.get(layer_path, {}).get("reason", "Secondary clip metadata is unavailable."))
                reject("layer", layer_path, reason, package)
            continue
        base, extra = item["Properties"], layer["Properties"]
        try:
            if extra.get("AdditiveAnimType") != "AAT_LocalSpaceBase" or extra.get("RefPoseType") != "ABPT_RefPose":
                raise ValueError("Secondary clip is not a reference-pose local additive layer.")
            timing = reference_layer_timing(base["NumFrames"], base["SequenceLength"],
                                            extra.get("NumFrames"), extra.get("SequenceLength"))
            for table in (base["TrackToSkeletonMapTable"], extra["TrackToSkeletonMapTable"]):
                ids = [row["BoneTreeIndex"] for row in table]
                if not ids or any(type(i) is not int or not 0 <= i < len(rig["bones"]) for i in ids) or len(set(ids)) != len(ids):
                    raise ValueError("Secondary clip authored bone mask is invalid.")
            body_ids = {row["BoneTreeIndex"] for row in base["TrackToSkeletonMapTable"]}
            layer_ids = {row["BoneTreeIndex"] for row in extra["TrackToSkeletonMapTable"]}
            # Layer tracks the body also lists are only candidates: they join the mask later,
            # when the converted body proves them unmoved at the reference pose.
            mask, shared = sorted(layer_ids - body_ids), sorted(layer_ids & body_ids)
            if not layer_ids:
                raise ValueError("Secondary clip has no body-omitted authored tracks.")
            pairs[package] = layer_path, mask, shared, timing
        except (ValueError, KeyError, TypeError) as error:
            reject("layer", layer_path, str(error) if isinstance(error, ValueError) else "Secondary clip metadata is incomplete.", package)
    return _MotionCatalog(
        anim_root, discover, sequences, skipped_items, source_bones, virtual, order, inverse,
        reference_failure, reject, bases, common, original, pairs)


def _convert_motion(client, layout, output, asset, previous, rig, validated_morphs, export_targets, progress, cancel, motion):
    reference_failure = motion.reference_failure
    reasons = collections.Counter()
    animation_dir = client.work / "animations"
    tracks = client.batch("anim", sorted(set(motion.bases) | {row[0] for row in motion.pairs.values()}), animation_dir, "psa")
    output.mkdir(parents=True, exist_ok=True)
    library = output / "Animation"
    library.mkdir()
    entries = preserve_library(asset, library, rig, previous, validated_morphs=validated_morphs)
    morph_targets = export_targets(library)
    existing = {key: document(library / entry["file"]) for key, entry in entries.items()}
    writer = ClipWriter(library, entries, existing)
    imported, secondary = 0, 0
    reference = None

    def convert_partial(data, item, duration):
        """``(frames, binary, keyed)`` for a clip stored on the first bones of the declared Skeleton, else None.

        The game tool may write an older revision of that Skeleton that lacks bones appended since; its rows
        map by name. Track maps were put in rig order above: turn them back into the Skeleton's indices."""
        tracks = item["Properties"].get("TrackToSkeletonMapTable")
        if not (motion.source_bones and reference_failure is None and isinstance(tracks, list) and partial_skeleton(data, rig)):
            return None
        indices = [motion.order[row["BoneTreeIndex"]] if motion.order is not None and type(row["BoneTreeIndex"]) is int
                   and 0 <= row["BoneTreeIndex"] < len(motion.order) else row["BoneTreeIndex"] for row in tracks]
        return convert_partial_clip(data, rig, duration, indices, [bone["name"] for bone in motion.source_bones])

    def convert(data, item, duration):
        nonlocal reference, reference_failure
        if reference is None:
            if motion.order is None:
                try:
                    return convert_clip(data, rig, duration)
                except ReferencePoseMismatch:
                    pass
            if reference_failure is not None:
                raise ValueError(reference_failure)
            try:
                reference = animation_reference(motion.source_bones, rig, allow_extra_chains=layout.allow_extra_chains)
            except (ValueError, KeyError, TypeError) as error:
                reference_failure = str(error) if isinstance(error, ValueError) else "Animation source skeleton metadata is incomplete."
                raise ValueError(reference_failure) from error
        tracks = item["Properties"]["TrackToSkeletonMapTable"]
        return convert_clip(data, rig, duration, reference=reference, authored_bones=[row["BoneTreeIndex"] for row in tracks], order=motion.order,
                            file_bones=len(motion.source_bones))

    provenance = []
    ordered = sorted(motion.bases, key=lambda package: (not (motion.common and package.startswith(motion.common)), package))
    for number, package in enumerate(ordered):
        check_cancelled(cancel)
        progress("convert", number, len(ordered))
        item = motion.bases[package]
        file = exported_file(tracks.get(package), animation_dir, ".psa")
        if file is None:
            reason = "The native tool could not export the animation tracks."
            motion.reject("clip", package, reason)
            reasons[reason] += 1
            continue
        duration = item["Properties"]["SequenceLength"]
        try:
            data = read_limited(file, MAX_ANIMATION_BYTES, "Native animation")
            frames, binary, partial_keyed = convert_partial(data, item, duration) or (*convert(data, item, duration), None)
            if frames != item["Properties"]["NumFrames"]:
                raise ValueError("Animation frame count differs from its sequence metadata.")
        except (ValueError, KeyError) as error:
            reason = str(error) if isinstance(error, ValueError) else "Animation data is missing a required chunk."
            motion.reject("clip", package, reason)
            reasons[reason] += 1
            continue
        base_hash = hashlib.sha256(binary).hexdigest()
        # Bones the authored body track table keys; unknown tables record no evidence.
        table = item["Properties"].get("TrackToSkeletonMapTable")
        keyed = partial_keyed
        if keyed is None and isinstance(table, list) and all(isinstance(row, dict) for row in table):
            ids = [row.get("BoneTreeIndex") for row in table]
            if all(type(i) is int and 0 <= i < len(rig["bones"]) for i in ids):
                keyed = set(ids)
        layer_info = None
        if package in motion.pairs:
            layer_path, mask, shared, timing = motion.pairs[package]
            layer_file = exported_file(tracks.get(layer_path), animation_dir, ".psa")
            try:
                if layer_file is None:
                    raise ValueError("Secondary clip is unavailable.")
                mask = sorted({*mask, *reference_pose_bones(binary, rig, shared)})
                if not mask:
                    raise ValueError("Secondary clip has no body-omitted authored tracks.")
                layer_duration = timing["layer_duration"]
                layer_data = read_limited(layer_file, MAX_ANIMATION_BYTES, "Native animation")
                layer_frames, layer_binary = convert(layer_data, motion.sequences[layer_path], layer_duration)
                if layer_frames != timing["layer_frames"]:
                    raise ValueError("Secondary clip frame count differs from its sequence metadata.")
                binary = merge_reference_layer(binary, layer_binary, rig, mask, duration=duration, layer_duration=layer_duration)
                layer_info = dict(source=layer_path, sha256=hashlib.sha256(layer_data).hexdigest(), bone_ids=mask, timing=timing)
                if keyed is not None:
                    keyed.update(mask)
                secondary += 1
            except (ValueError, KeyError) as error:
                motion.reject("layer", layer_path, str(error) if isinstance(error, ValueError) else "Secondary clip data is incomplete.", package)
        binary_hash = hashlib.sha256(binary).hexdigest()
        key = writer.key(package, item["Name"], {base_hash, binary_hash}, retry=True)
        metadata = dict(format="mod-viewer-animation", version=1, coordinate_space="asset", layout="frame-major-tq-f32le",
                        skeleton_id=rig["id"], frame_count=frames, bone_count=len(rig["bones"]), duration=duration,
                        data_file=key + ".bin", sha256=binary_hash, source=package)
        if morph_targets and item.get("MorphWeights"):
            morph_weights = item["MorphWeights"]
            binary += morph_weights["data"]
            metadata["sha256"] = hashlib.sha256(binary).hexdigest()
            metadata["morphs"] = {**morph_targets, "names": morph_weights["names"]}
        if layer_info:
            metadata["reference_layer"] = layer_info
        if keyed is not None:
            metadata["keyed_bones"] = sorted(keyed)
        label = item["Name"]
        if key != clip_id(item["Name"], package, set()):
            label += " (" + package.removeprefix(motion.anim_root + "/").rsplit("/", 1)[0] + ")"
        writer.write(key, label, duration, binary, metadata, rig, validated_morphs)
        provenance.append(dict(id=key, source=package, secondary=layer_info))
        imported += 1
    if (not imported and motion.original is None) or len(entries) > 1024:
        detail = f" Most common skip reason ({reasons.most_common(1)[0][1]} of {len(ordered)} clips): {reasons.most_common(1)[0][0]}" if reasons else ""
        raise ValueError("No usable animation library could be produced within the viewer limits." + detail)
    return _ConvertedClips(
        library, entries, existing, morph_targets, provenance, imported, secondary, convert)


def _compose_motion(client, layout, root, record, captured, proven, palette_by_component, companions,
                    mesh_package, mesh_document, skeleton, rig, clips, motion, cancel):
    converted = {item["source"]: (item["id"], clips.entries[item["id"]]["duration"]) for item in clips.provenance}
    # Each clip's own effect notify windows, for props the game spawns while they run.
    clip_effects = {item["id"]: (clips.entries[item["id"]]["duration"], motion.bases[item["source"]].get("Effects") or [])
                    for item in clips.provenance}
    # The blueprint components each clip's own notifies show.
    clip_shown = {item["id"]: frozenset(motion.bases[item["source"]].get("Shown") or []) for item in clips.provenance}
    # And the windows in which they are attached to a socket and shown.
    clip_placed = {item["id"]: motion.bases[item["source"]].get("Placed") or [] for item in clips.provenance}
    sequences, skipped_sequences, sequence_error = [], [], None
    # Component show windows of the montages that play one clip as it is, per clip id.
    montage_lists = collections.defaultdict(list)
    # Spawn notifies of the montages that play one clip as it is, per clip id.
    montage_spawn_lists = collections.defaultdict(list)
    # Weapon notifies of those montages, and the montages with some that map to no single clip.
    montage_weapon_lists, unmapped_weapon = collections.defaultdict(list), []
    try:
        montages = sorted(motion.discover("AnimMontage"))[:montage_sequences.MAX_MONTAGES]
        montage_dir = client.work / "montage-metadata"
        files = client.batch("json", montages, montage_dir) if montages else {}
        loaded = []
        for package in montages:
            check_cancelled(cancel)
            file = exported_file(files.get(package), montage_dir, ".json")
            exports = document(file, 4 * 1024 * 1024) if file else None
            found = [item for item in exports if isinstance(item, dict) and item.get("Type") == "AnimMontage"] if isinstance(exports, list) else []
            properties = found[0].get("Properties") if len(found) == 1 else None
            if not isinstance(properties, dict) or package_name((properties.get("Skeleton") or {}).get("ObjectPath")) != skeleton:
                skipped_sequences.append(dict(source=package, reason="The montage metadata is unavailable or uses another skeleton."))
                continue
            loaded.append((package, properties))
            mapped = montage_windows(found[0], exports, converted)
            if mapped and mapped[1]:
                montage_lists[mapped[0]].append(mapped[1])
            if layout.spawn_props:
                for notifies, lists in ((spawn_notifies, montage_spawn_lists), (weapon_notifies, montage_weapon_lists)):
                    mapped = montage_notifies(found[0], exports, converted, notifies)
                    if mapped:
                        lists[mapped[0]].extend(dict(fact, source=package) for fact in mapped[1])
                    elif mapped is None and notifies is weapon_notifies and weapon_notifies(found[0], exports):
                        unmapped_weapon.append((package, montage_clips(found[0], converted)))
        sequences, rejected = montage_sequences.sequences(loaded, converted, motion.anim_root)
        skipped_sequences += rejected
    except ExtractionCancelled:
        raise
    except (ValueError, KeyError, TypeError) as error:
        # Sequences are optional: discovery failures never block the clips.
        sequences, sequence_error = [], str(error) if isinstance(error, ValueError) else "Montage metadata is incomplete."
    # Start/Loop/End clip sets chained by gameplay code get labeled name-ordered previews
    # after the authored montage timelines, within the same sequence bounds.
    named = montage_sequences.name_sequences(converted, {item["id"] for item in sequences})
    total, name_sequences = sum(len(item["steps"]) for item in sequences), 0
    for item in named:
        if len(sequences) == montage_sequences.MAX_SEQUENCES or total + len(item["steps"]) > montage_sequences.MAX_SEQUENCE_TOTAL_STEPS:
            break
        sequences.append(item)
        total += len(item["steps"])
        name_sequences += 1
    # When each clip shows each blueprint component: its own notifies plus its montages'.
    clip_windows = {}
    for item in clips.provenance:
        merged = merge_windows(motion.bases[item["source"]].get("Windows") or [], montage_lists.get(item["id"], []),
                               clips.entries[item["id"]]["duration"])
        if merged:
            clip_windows[item["id"]] = merged
    # Props the capture never drew, shown only while the clips that attach and time them play.
    props, skipped_props, prop_error = [], [], None
    # The Asset's own clips by source name (a skin folder may convert a name again), for
    # props whose animations pair with them.
    own_clips = collections.defaultdict(list)
    for item in clips.provenance:
        own_clips[item["source"].rsplit("/", 1)[-1]].append(
            (item["id"], clips.existing[item["id"]]["frame_count"], clips.entries[item["id"]]["duration"]))
    clip_spawns, clip_weapon = {}, {}
    if layout.spawn_props:
        # The clips' own spawn notifies plus those of the single-clip montages that play them.
        clip_spawns = {item["id"]: (clips.entries[item["id"]]["duration"],
                                    [dict(spawn, source=item["source"]) for spawn in motion.bases[item["source"]].get("Spawns") or []]
                                    + montage_spawn_lists.get(item["id"], []))
                       for item in clips.provenance}
        # The equipped weapon: each clip's weapon notifies (their own plus their montages'); a clip without
        # any cannot show it.
        for item in clips.provenance:
            facts = ([dict(fact, source=item["source"]) for fact in motion.bases[item["source"]].get("Weapon") or []]
                     + montage_weapon_lists.get(item["id"], []))
            if facts:
                clip_weapon[item["id"]] = (clips.entries[item["id"]]["duration"], facts)
    if layout.extract_props:
        try:
            # palettes: components the capture proved that have no companion mesh. clip_spawns and
            # weapon stay empty unless the layout spawns props.
            props, skipped_props = layout.extract_props(
                client=client, root=Path(root), record=record, captured=captured,
                palettes={index: palette_by_component[index] for index in proven if index not in companions},
                mesh_package=mesh_package, mesh_document=mesh_document, rig=rig, skeleton=skeleton,
                own_clips=own_clips, clip_effects=clip_effects, library=clips.library, cancel=cancel,
                game=layout.game, prop_packages=motion.discover("AnimSequence"),
                prop_clips={item["id"]: (item["source"], clips.existing[item["id"]]["frame_count"],
                                         clips.entries[item["id"]]["duration"]) for item in clips.provenance},
                shown=clip_shown, placed=clip_placed, windows=clip_windows,
                clip_spawns=clip_spawns, weapon=(clip_weapon, unmapped_weapon))
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
            prop_error = str(error) if isinstance(error, ValueError) else "The props could not be extracted."
    return _Composition(
        sequences, name_sequences, skipped_sequences, sequence_error, props, skipped_props, prop_error)


def build(client, root, record, output, query, progress, cancel, index=None, *, layout, originals=None,
          originals_root=None, always_reuse=False):
    """Rig and animations for the Asset *record* of *root*.

    ``originals_root`` is the Asset Folder holding the extracted originals (default *root*); ``always_reuse`` plays
    the original's clips even for a mesh on its own Skeleton (a modded original mesh converts nothing)."""
    validated_morphs = set()
    asset = Path(root) / record["path"]
    captured, fingerprints = capture(root, record)
    progress("search", 0, 0)
    # The character name is tried first; captured geometry is the fallback.
    named = []
    if layout.rig_package is not None:
        named = [layout.rig_package]
    elif query:
        try:
            named = (index.search(query, layout.search_root) if index is not None
                     else [package for root in (layout.search_root, *layout.extra_search_roots)
                           for package in client.search(query, "SkeletalMesh", root)])
        except ExtractionCancelled:
            raise
        except ValueError:
            named = []
    matches = verify_candidates(client, captured, named, cancel) if 0 < len(named) <= 32 else []
    tried = bool(matches) or 0 < len(named) <= 32
    if not matches:
        candidates = []
        if layout.structural_fallback:
            candidates = [row for row in layout.structural_fallback(client, captured, cancel, index)
                          if row not in named]
            if len(candidates) > 32:
                candidates = []
        tried = tried or bool(candidates)
        matches = verify_candidates(client, captured, candidates, cancel)
    if not tried:
        raise ValueError("No specific game mesh candidates were found. Enter the character's game name and retry.")
    previous = None
    if (asset / "Rig.json").is_file():
        try:
            previous = validate_rig(document(asset / "Rig.json"))
        except (ValueError, KeyError, TypeError):
            pass
    progress("rig", 0, 1)
    if len(matches) != 1:
        raise ValueError("A unique matching game mesh could not be verified against this Asset's positions, UVs and weights.")
    mesh_package, mesh, palettes, proven = matches[0]
    character_root = layout.character_root(mesh_package)
    skin_root = mesh_package.rsplit("/", 2)[0]
    palette_by_component = dict(zip(proven, palettes))
    morph_meshes = {}
    companions = adopt_companions(client, captured, mesh, mesh_package, set(proven), character_root, cancel, layout,
                                  morph_meshes=morph_meshes)
    for index, (_package, palette) in companions.items():
        palette_by_component[index] = palette
    proven = sorted(palette_by_component)
    rig = make_rig(mesh, [palette_by_component[index] for index in proven], previous)
    mesh_document = document(client.export("json", mesh_package, client.work / "metadata")[0])
    meshes = [row for row in mesh_document if row.get("Type") == "SkeletalMesh"]
    skeleton = package_name(meshes[0].get("Properties", {}).get("Skeleton", {}).get("ObjectPath")) if len(meshes) == 1 else ""
    if not skeleton:
        raise ValueError("The matching mesh does not declare a usable source skeleton.")
    head = dict(format="mod-viewer-rig-extraction", version=1, game=layout.game, mesh=mesh_package,
                skeleton=skeleton, skeleton_id=rig["id"], proven_components=len(proven), unmatched_components=len(captured) - len(proven),
                companion_meshes=sorted({package for package, _ in companions.values()}))
    physics = None
    if layout.physics_bones:
        try:
            found = layout.physics_bones(client, skeleton, rig, cancel)
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as error:
            found, head["physics_error"] = None, str(error) if isinstance(error, ValueError) else "The physics layers could not be read."
        if found:
            head["physics_layer"], bones, settings = found
            physics = bones, settings
            head["physics_settings"] = settings is not None
        head["physics_bones"] = len(physics[0]) if physics else 0
    opacity_objects, opacity_unread, opacity_roles, opacity_error = {}, [], {}, None
    from core.games.registry import extraction_profile
    from core.games.surface_effects import surface_parameters

    try:
        surface_spec = extraction_profile(layout.game).asset
        surface = surface_parameters(surface_spec)
    except LookupError:
        surface_spec = None
        surface = None
    materials = MaterialExport(surface)
    if layout.opacity_scalar:
        from app.assets.portrait import extraction_settings

        from .unreal_textures import TextureReader

        texture_reader = TextureReader(client, cancel)
        diagnostics = []
        auxiliary = (surface_spec.surface_effects or {}).get("auxiliary_textures", {}) if surface_spec else {}
        slot_label_inputs = {} if layout.texture_slot_labels is not None else None
        # A failed material read never blocks clips: the viewer then draws every component as opaque.
        try:
            sources = {index: (companions[index][0] if index in companions else mesh_package,
                               palette_by_component[index]["native_first_index"]) for index in proven}
            opacity_objects, opacity_unread, opacity_roles = component_opacity(
                client, captured, sources, {mesh_package: mesh_document}, layout.opacity_scalar, cancel,
                diffuse=layout.diffuse_parameter, read_texture=texture_reader.read_dds,
                masked_diffuse_parameter=layout.masked_diffuse_parameter, masked_diffuse_parent=layout.masked_diffuse_parent,
                normal_parameter=layout.normal_parameter,
                auxiliary=auxiliary,
                diagnostics=diagnostics,
                slot_label_inputs=slot_label_inputs,
                switch=layout.translucent_switch, mask_parameter=layout.translucent_mask_parameter, effect_mask=layout.effect_mask,
                mask_range=layout.translucent_mask_range,
                has_diffuse=component_textures.with_role(asset, captured, "diffuse"), materials=materials, ramp=layout.ramp,
                portrait=extraction_settings(layout.game))
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, OSError) as error:
            opacity_error = str(error) if isinstance(error, ValueError) else "The component materials could not be read."
        # A skin that reuses another rig's clips still owns its section materials.
        game_textures = []
        if opacity_objects:
            output.mkdir(parents=True, exist_ok=True)
            head.update(materials.write(output, opacity_objects, layout.game))
            slot_labels = None
            if slot_label_inputs:
                from . import unreal_slot_labels

                try:
                    slot_labels, label_warnings = unreal_slot_labels.collect(
                        client, asset, captured, fingerprints, slot_label_inputs, cancel, reader=texture_reader,
                        compare_uhd=layout.compare_uhd)
                    head.update(texture_slot_labels=sum(len(rows) for rows in slot_labels.values()),
                                texture_slot_label_warnings=label_warnings)
                except ExtractionCancelled:
                    raise
                except (ValueError, KeyError, TypeError, OSError) as error:
                    head["texture_slot_label_warnings"] = [str(error) if isinstance(error, ValueError)
                                                           else "Texture slot labels could not be read."]
            game_textures = component_textures.stage(asset, captured, fingerprints, opacity_roles, output,
                                                      slot_labels=slot_labels, label_names=layout.texture_slot_labels,
                                                      role_parameters=dict(normal_map=layout.normal_parameter,
                                                                           light_map=layout.translucent_mask_parameter,
                                                                           diffuse=layout.diffuse_parameter) if layout.compare_uhd else None,
                                                      diagnostics=diagnostics,
                                                      legacy_srgb={item["parameter"] for item in auxiliary.values()
                                                                   if item.get("legacy_srgb")})
            if diagnostics:
                head["auxiliary_textures"] = diagnostics
        texture_reader.cache.clear()
        head.update(opacity_components=sum(len(rows) for rows in opacity_objects.values()), unread_opacity=opacity_unread,
                    game_textures=sorted(game_textures), **({"opacity_error": opacity_error} if opacity_error else {}))
    progress("animations", 0, 0)

    facial_meshes = {index: morph_meshes[package] for index, (package, _) in companions.items() if package in morph_meshes}
    facial_names = {name for source in facial_meshes.values() for name in source["morphs"]}

    def export_targets(directory):
        return export_morphs(mesh, [{**captured[index], "first_index": palette_by_component[index]["native_first_index"]}
                                    for index in proven if index not in companions], directory,
                             normals=layout.morph_normals)

    # A game that offers extracted originals reuses them for a mesh on another character folder's Skeleton.
    if originals is not None and (always_reuse or skin_reuse.borrows(skeleton, mesh_package)):
        # Named for the character whose Skeleton it is: the Skeleton's own folder may be a generic "Model".
        return _reuse_original(originals_root or root, asset, output, rig, previous, validated_morphs, skeleton, originals, head, physics,
                               export_targets, layout.character_root(skeleton).rsplit("/", 1)[-1], by_name=always_reuse), fingerprints

    motion = _discover_motion(client, layout, root, character_root, skin_root, skeleton, mesh, facial_names,
                              rig, originals, cancel)
    clips = _convert_motion(client, layout, output, asset, previous, rig, validated_morphs,
                            export_targets, progress, cancel, motion)
    facial_entries = []
    facial_inverse = motion.inverse
    if layout.facial_folders and motion.source_bones and motion.inverse is None and len(motion.source_bones) == len(rig["bones"]):
        if all(a["name"].casefold() == b["name"].casefold() and a["parent"] == b["parent"]
               for a, b in zip(motion.source_bones, rig["bones"])):
            facial_inverse = list(range(len(motion.source_bones)))
    if layout.facial_folders and facial_inverse is not None:
        targets = export_morphs(None, [{**captured[i], "first_index": palette_by_component[i]["native_first_index"],
                                       "morph_mesh": source} for i, source in facial_meshes.items()],
                                clips.library, normals=layout.morph_normals)
        facial_entries = facial_layers.extract(client, motion.sequences, motion.anim_root, rig, facial_inverse, motion.virtual, targets, clips.library,
                                              cancel, motion.reject)
    # The character's own ribbon layers for the shared body-type clips it can play.
    layers, layer_masks, shared_layer_bones = ([], [], set()) if not layout.shared_layers else shared_layers.extract(
        client, Path(root), rig, motion.sequences, skin_root, clips.convert, clips.library, motion.reject, cancel,
        original=motion.original[1] if motion.original else None)
    layer_bones = set(shared_layer_bones)
    for item in clips.provenance:
        if item["secondary"]:
            layer_bones.update(item["secondary"]["bone_ids"])
    check_library(clips.library)
    composition = _compose_motion(client, layout, root, record, captured, proven, palette_by_component, companions,
                                  mesh_package, mesh_document, skeleton, rig, clips, motion, cancel)
    manifest = dict(format="mod-viewer-animations", version=1, skeleton_id=rig["id"], clips=list(clips.entries.values()), sequences=composition.sequences,
                    runtime_bones=animation_keys.runtime_bones(rig, clips.existing.values()),
                    shared_layers=layers, shared_layer_masks=layer_masks, layer_bones=sorted(layer_bones))
    if facial_entries:
        manifest["facial_layers"] = facial_entries
        head["facial_layers"] = len(facial_entries)
    if composition.props:
        manifest["props"] = manifest_props(composition.props)
    if motion.original:
        manifest["original"] = motion.original[0]
        # Face morph targets come from this skin's own mesh, as for a skin on the original's Skeleton.
        if clips.morph_targets:
            manifest["morph_targets"] = clips.morph_targets
    manifest.update(_physics_fields(physics))
    write_document(clips.library / "manifest.json", manifest, 1024 * 1024)
    check_library(clips.library)
    write_document(output / "Rig.json", {key: value for key, value in rig.items() if key != "id"}, 2 * 1024 * 1024)
    report = dict(head, animations=clips.provenance,
                  bones=len(rig["bones"]), clips=len(clips.entries), imported=clips.imported, secondary=clips.secondary,
                  skipped=len(motion.skipped_items), skipped_layers=sum(item["kind"] == "layer" for item in motion.skipped_items.values()),
                  skipped_details=list(motion.skipped_items.values()),
                  sequences=len(composition.sequences), name_sequences=composition.name_sequences, skipped_sequences=len(composition.skipped_sequences),
                  skipped_sequence_details=composition.skipped_sequences, sequence_error=composition.sequence_error,
                  shared_layers=len(layers),
                  **({"shared_from": motion.original[0]["asset"], "shared_clips": len(motion.original[1]["clips"])} if motion.original else {}),
                  props=report_props(composition.props), skipped_props=composition.skipped_props, **({"prop_error": composition.prop_error} if composition.prop_error else {}))
    (output / "RigExtraction.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report, fingerprints
