"""Animated Wuthering Waves blueprint props, shown while their paired clips play.

A character blueprint can declare extra skeletal mesh components on its construction
script (an ``SCS_Node`` whose parent is ``CharacterMesh0`` and whose ``AttachToName``
names a socket); the character's notifies show them while the game plays the prop's
own animation, such as a character's scissors during attacks. A derived blueprint may
override a component's template (its mesh). Weapon cases are excluded: they hold the
regular weapon, which is not exported. Only components without their own relative offset
(beyond float noise) are supported.

The prop's animation for a clip is the prop sequence in the prop mesh's folder, on the
prop's own skeleton, named after the clip exactly or with a ``_<suffix>`` (the longest
matching clip name wins), sampled at the same frame interval (it may outlast the
clip), since the prop plays from the clip's start. A clip paired with two sequences is
never guessed between, except by the component's own animation blueprint: the
template's ``AnimClass`` lists the sequences it plays in keyed maps (clip name ->
sequence). When exactly one of the clip's candidates is among them it is the pair,
provided the clip's own submesh control notify shows that component (``MeshName``),
since sibling components of one mesh (left and right hand) each play their own side. A
sequence only a sibling component's blueprint lists is never this component's, and a
clip no sequence pairs with by name pairs through the exact key it is listed under
(``SpDodge_2`` -> ``SpDodge2``) unless a sibling lists the same key and the notifies do
not name this component. Components without a readable map pair by name alone. A
sequence one of the clip's own effects plays belongs to that effect (see
wuwa_effect_props), never to the component. Intentional exception to name-free proof,
like ribbon layers' ``Rib_`` names: the game pairs them in its animation blueprints.
Each pair is baked
into per-frame prop bone transforms relative to the socket (``prop-track-v1``, or
``prop-track-v2`` affine rows when the prop scales: the game hides props by scaling a bone
to zero), and a prop shows only while its paired animation runs. A sequence authored in
the character's space, already on the socket's own clip world at every frame, carries the
socket's motion itself: it is baked in that space and written as a second prop without a
socket, since playing it on top of the socket would apply the motion twice.
A one-bone component no animation pairs with is still shown, held at its rest pose, in the
windows where a clip's slot and hide notifies attach it to its socket and show it. Any
component (whatever its bone count) that the game shows in a clip, with no prop sequence named
for the clip and no key for it in the component's animation blueprint, is likewise held at its
rest pose inside each show window (a scabbard that only moves in one clip is still drawn in the
others).

Visibility follows the game's show windows: a component is hidden by default and shown by the
clip's (and its montages') ``TsAnimNotifyStateSubMeshControl`` notifies. A prop with windows for
a clip shows only inside them (its track cut to the window's frames, a later window of the same
clip a further prop). A clip whose notifies show other components but never this one hides it; a
clip with no windows at all leaves the whole track playing, unless the clip keeps the socket on its
rest transform relative to the root bone throughout (a parked socket places nothing) or the component's
template is hidden in game (``bHiddenInGame``): such a component shows only inside windows.
"""

import numpy as np

from app.assets.animation_conversion import ReferencePoseMismatch, convert_clip, inverse_order
from app.assets.animations import MAX_PROP_BONES, PROP_AFFINE_TRACK_LAYOUT
from .mecanim import qfrom_basis
from .native import read_limited
from .pipeline import MAX_ANIMATION_BYTES, document, exported_file, package_name, rest_worlds, sequence, skeleton_order, source_skeleton
from .runtime import ExtractionCancelled, check_cancelled, list_packages
from .wuwa_props import CHARACTER_ROOT, mesh_parts

MAX_BLUEPRINT_DEPTH = 4
MAX_COMPONENTS = 8
MAX_SEQUENCES = 512
_TEMPLATE = "_GEN_VARIABLE"
_OFFSETS = {"RelativeLocation": (0, 0, 0), "RelativeRotation": (0, 0, 0), "RelativeScale3D": (1, 1, 1)}
# Offsets this small (cm, degrees, scale) are editor float noise and count as none.
_NEGLIGIBLE = 1e-3


def _chain(client, blueprint, cache, cancel):
    """(package, exports) of a blueprint and its character blueprint ancestors, most derived first."""
    chain, package = [], blueprint
    while package and len(chain) <= MAX_BLUEPRINT_DEPTH and all(package != row[0] for row in chain):
        check_cancelled(cancel)
        if package not in cache:
            try:
                cache[package] = document(client.export("json", package, client.work / "blueprints")[0], 16 * 1024 * 1024)
            except ExtractionCancelled:
                raise
            except (ValueError, KeyError, TypeError, IndexError, OSError):
                cache[package] = None
        exports = cache[package]
        if not isinstance(exports, list):
            break
        chain.append((package, exports))
        parents = {package_name(item["SuperStruct"].get("ObjectPath")) for item in exports
                   if isinstance(item, dict) and item.get("Type") == "BlueprintGeneratedClass"
                   and isinstance(item.get("SuperStruct"), dict)}
        package = next(iter(parents)) if len(parents) == 1 else ""
        if not package.startswith(CHARACTER_ROOT):
            package = ""
    return chain


def _identity(template):
    """Whether a component template keeps its socket transform (no relative offset beyond float noise)."""
    for key, neutral in _OFFSETS.items():
        value = template.get(key)
        if value is None:
            continue
        if not isinstance(value, dict):
            return False
        numbers = [value.get(axis) for axis in (("Pitch", "Yaw", "Roll") if key == "RelativeRotation" else ("X", "Y", "Z"))]
        if any(type(number) not in (int, float) for number in numbers) or \
                any(abs(number - expected) > _NEGLIGIBLE for number, expected in zip(numbers, neutral)):
            return False
    return True


def components(client, blueprints, cancel, anims=None, hidden=None):
    """Socket-attached prop components of the blueprints: variable -> {(mesh, socket)}.

    Components with a relative offset are returned with mesh None so they are reported.
    When ``anims`` is a dict it receives variable -> {animation blueprint package} (the
    template's most derived ``AnimClass``, absent when none), kept apart from the choices
    so a differing animation blueprint never makes a component ambiguous. When ``hidden`` is
    a dict it receives variable -> {whether a declaring blueprint's template is hidden in
    game (``bHiddenInGame``)}, one value per blueprint.
    """
    found, cache = {}, {}
    for blueprint in sorted(blueprints):
        nodes, templates = {}, {}
        # Base first, so derived templates override the meshes they inherit.
        for _package, exports in reversed(_chain(client, blueprint, cache, cancel)):
            for item in exports:
                if not isinstance(item, dict):
                    continue
                properties = item.get("Properties") if isinstance(item.get("Properties"), dict) else {}
                name = item.get("Name")
                if item.get("Type") == "SCS_Node" and isinstance(properties.get("InternalVariableName"), str):
                    nodes[properties["InternalVariableName"]] = properties
                elif item.get("Type") == "SkeletalMeshComponent" and isinstance(name, str) and name.endswith(_TEMPLATE):
                    templates.setdefault(name[:-len(_TEMPLATE)], {}).update(properties)
        for variable, node in nodes.items():
            socket = node.get("AttachToName")
            template = templates.get(variable)
            if (variable.startswith("WeaponCase") or template is None or node.get("ParentComponentOrVariableName") != "CharacterMesh0"
                    or not isinstance(socket, str) or socket in ("", "None")):
                continue
            mesh = template.get("SkeletalMesh")
            mesh = package_name(mesh.get("ObjectPath")) if isinstance(mesh, dict) else ""
            if mesh.startswith(CHARACTER_ROOT):
                found.setdefault(variable, set()).add((mesh if _identity(template) else None, socket))
                if hidden is not None:
                    hidden.setdefault(variable, set()).add(template.get("bHiddenInGame") is True)
                anim = template.get("AnimClass")
                anim = package_name(anim.get("ObjectPath")) if isinstance(anim, dict) else ""
                if anims is not None and anim.startswith(CHARACTER_ROOT):
                    anims.setdefault(variable, set()).add(anim)
    return found


def animation_map(client, package, cache, cancel):
    """{key: sequence packages} an animation blueprint lists in its keyed maps, or None.

    The game's animation blueprints map a clip name (or a state name) to the
    ``AnimSequence`` the prop plays for it (``{"Key": name, "Value": AnimSequence}``).
    Nothing here is validated against the Asset's clips. An unreadable blueprint or one
    without such a map gives None.
    """
    check_cancelled(cancel)
    if package not in cache:
        try:
            exports = document(client.export("json", package, client.work / "blueprints")[0], 16 * 1024 * 1024)
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, IndexError, OSError):
            exports = None
        found = {}

        def walk(node, depth=0):
            if depth > 64:
                return
            if isinstance(node, dict):
                value = node.get("Value")
                if (isinstance(node.get("Key"), str) and isinstance(value, dict)
                        and str(value.get("ObjectName", "")).startswith("AnimSequence'")):
                    path = package_name(value.get("ObjectPath"))
                    if path:
                        found.setdefault(node["Key"], set()).add(path)
                for child in node.values():
                    walk(child, depth + 1)
            elif isinstance(node, list):
                for child in node:
                    walk(child, depth + 1)

        walk(exports)
        cache[package] = {key: frozenset(packages) for key, packages in found.items()} or None
    return cache[package]


def _fits(frames, length, clip_frames, clip_length):
    """Whether a prop sequence plays from a clip's start on its frame interval. A longer
    sequence fits: the clip ends before its extra frames."""
    return (frames > 1 and length > 0 and clip_frames > 1
            and abs(length / (frames - 1) - clip_length / (clip_frames - 1)) <= 1e-4)


def pairs(sequences, clips, preferred=None):
    """Clip id -> prop sequence package for exactly named sequences on the clip's timing.

    ``sequences`` maps packages to (name, frame count, length); ``clips`` maps the
    Asset's clip names to every converted (id, frame count, length) of that name. A
    sequence pairs with each same-named clip it fits: the same frame interval,
    whatever its length. A clip several sequences fit pairs only when exactly one
    of them is in ``preferred`` (the sequences the component's own animation blueprint
    plays, so the name rule still decides everything it decided without it).
    """
    found = {}
    for package, (name, frames, length) in sorted(sequences.items()):
        matches = [clip for clip in clips if name == clip or name.startswith(clip + "_")]
        if not matches:
            continue
        for clip_id, clip_frames, clip_length in clips[max(matches, key=len)]:
            if _fits(frames, length, clip_frames, clip_length):
                found.setdefault(clip_id, []).append(package)
    if preferred:
        found = {clip_id: [package for package in packages if package in preferred] if len(packages) > 1 else packages
                 for clip_id, packages in found.items()}
    return {clip_id: packages[0] for clip_id, packages in found.items() if len(packages) == 1}


def poses(locals_, bones):
    """(frame, bone) component-space matrices of frame-major local transforms
    (xyz translation, xyzw quaternion, optionally xyz scale; otherwise each bone's rest
    scale) on ``bones``, whose parents precede them."""
    q = locals_[..., 3:7] / np.linalg.norm(locals_[..., 3:7], axis=-1, keepdims=True)
    x, y, z, w = np.moveaxis(q, -1, 0)
    local = np.zeros(q.shape[:-1] + (4, 4))
    local[..., 0, :3] = np.stack([1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)], -1)
    local[..., 1, :3] = np.stack([2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)], -1)
    local[..., 2, :3] = np.stack([2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)], -1)
    local[..., :3, :3] *= (locals_[..., None, 7:10] if locals_.shape[-1] == 10
                           else np.asarray([bone["scale"] for bone in bones], dtype=float)[:, None, :])
    local[..., :3, 3] = locals_[..., :3]
    local[..., 3, 3] = 1
    world = np.zeros_like(local)
    for index, bone in enumerate(bones):
        if not bone["parent"] < index:
            raise ValueError("The prop skeleton lists a bone before its parent.")
        world[:, index] = local[:, index] if bone["parent"] < 0 else world[:, bone["parent"]] @ local[:, index]
    return world


def convert(client, package, item, bones, cache):
    """(frames, frame-major local transforms with xyz scale, 10 floats per bone) of one prop
    sequence on the prop mesh's bones.

    A sequence whose skeleton keeps another reference pose plays its authored tracks as
    absolute locals over that skeleton's reference (the pipeline's Animation mode).
    """
    directory = client.work / "prop-animations"
    file = exported_file(client.batch("anim", [package], directory, "psa").get(package), directory, ".psa")
    if file is None:
        raise ValueError("The native tool could not export the prop animation.")
    properties = item["Properties"]
    data = read_limited(file, MAX_ANIMATION_BYTES, "Native animation")
    try:
        frames, binary = convert_clip(data, dict(bones=bones), properties["SequenceLength"], scales=True)
    except ReferencePoseMismatch:
        skeleton = package_name(properties.get("Skeleton", {}).get("ObjectPath"))
        if skeleton not in cache:
            cache[skeleton] = dict(bones=source_skeleton(client, skeleton))
        source = cache[skeleton]["bones"]
        authored = [row["BoneTreeIndex"] for row in properties["TrackToSkeletonMapTable"]]
        # A Skeleton may list the mesh's bones in another order (proven by name, as for character clips):
        # the reference and the track map are then read in mesh order.
        order = skeleton_order(source, bones)
        if order is not None:
            inverse = inverse_order(order, len(bones), len(source))
            if any(type(bone) is not int or not 0 <= bone < len(inverse) or inverse[bone] is None for bone in authored):
                raise ValueError("The prop animation tracks a bone its mesh lacks.")
            source = [{**source[row], "parent": bone["parent"]} for bone, row in zip(bones, order)]
            authored = [inverse[bone] for bone in authored]
        frames, binary = convert_clip(data, dict(bones=bones), properties["SequenceLength"], reference=dict(bones=source),
                                      authored_bones=authored, scales=True, order=order,
                                      file_bones=None if order is None else len(cache[skeleton]["bones"]))
    if frames != properties["NumFrames"]:
        raise ValueError("Prop animation frame count differs from its sequence metadata.")
    return frames, binary


def _locals(binary, frames, bones):
    """(frames, bones, 10) float locals of a converted prop sequence."""
    data = np.frombuffer(binary, "<f4", count=frames * len(bones) * 10).reshape(frames, len(bones), 10).astype(float)
    if not np.isfinite(data).all():
        raise ValueError("The prop animation is invalid.")
    return data


def _deltas(binary, frames, bones, anchor, offsets=None, component=False):
    """(frames, bones, 4, 4) asset-space transforms that move each prop bone's rest skin to its
    pose, relative to the prop's placement ``anchor``; ``offsets`` ((frames, 4, 4) matrices in
    the placement's frame) move the whole pose first. A socket's own clip motion is applied
    on top during playback. With ``component`` the pose is already in the character's space
    (the sequence carries the socket's motion itself), so the transforms stay unconjugated
    and the prop is played without a socket."""
    rest = np.asarray(rest_worlds(bones, affine=True))
    pose = poses(_locals(binary, frames, bones), bones)
    if offsets is not None:
        pose = np.asarray(offsets, dtype=float)[:, None] @ pose
    delta = pose @ np.linalg.inv(rest) @ np.linalg.inv(anchor)
    if not component:
        delta = anchor @ delta
    if not (np.isfinite(delta).all() and np.abs(delta).max() <= 1e6):
        raise ValueError("The prop animation is invalid.")
    return delta


def _rigid(delta):
    """Whether every transform only rotates and moves, so a ``prop-track-v1`` track keeps it."""
    rotation = delta[..., :3, :3]
    error = np.abs(np.swapaxes(rotation, -1, -2) @ rotation - np.eye(3)).max() if delta.size else 0
    return bool(error <= 1e-3 and (np.linalg.det(rotation) > 0).all())


def _pack(delta, affine):
    """Track bytes of :func:`_deltas` output: rigid ``PROP_TRACK_LAYOUT`` records (xyz translation,
    xyzw quaternion), or with ``affine`` ``PROP_AFFINE_TRACK_LAYOUT`` 3x4 rows, which may scale."""
    if affine:
        return delta[..., :3, :].astype("<f4").tobytes()
    if not _rigid(delta):
        raise ValueError("The prop animation is not rigid in the viewer's space.")
    rotation = delta[..., :3, :3]
    track = np.concatenate([delta[..., :3, 3], qfrom_basis(rotation[..., 0], rotation[..., 1], rotation[..., 2])], -1)
    if not np.isfinite(track).all():
        raise ValueError("The prop animation is invalid.")
    return track.astype("<f4").tobytes()


def bake(binary, frames, bones, anchor, affine=False, offsets=None, component=False):
    """Track bytes of one converted prop sequence (see :func:`_deltas` and :func:`_pack`)."""
    return _pack(_deltas(binary, frames, bones, anchor, offsets, component), affine)


# A sequence whose root poses sit on the socket's own world this closely (cm, degrees)
# at every frame carries the socket's motion itself.
_ON_SOCKET_DISTANCE = 5.0
_ON_SOCKET_ANGLE = 5.0


def _separation(a, b):
    """(translation distance, rotation angle in degrees) between matching 4x4 transforms."""
    def basis(matrix):
        rotation = matrix[..., :3, :3]
        return rotation / np.maximum(np.linalg.norm(rotation, axis=-2, keepdims=True), 1e-12)
    relative = np.swapaxes(basis(a), -1, -2) @ basis(b)
    cosine = np.clip((np.trace(relative, axis1=-2, axis2=-1) - 1) / 2, -1, 1)
    return np.linalg.norm(a[..., :3, 3] - b[..., :3, 3], axis=-1), np.degrees(np.arccos(cosine))


def in_component_space(binary, frames, bones, socket_worlds):
    """Whether a prop sequence stores its root bones in the character's space, on the socket.

    A socket-relative sequence keeps its roots at their rest pose while the socket moves
    them, so each root's ``pose * rest^-1`` stays near the identity. Some sequences are
    authored in character space instead: ``pose * rest^-1`` equals the socket's own clip
    world at every frame, so playing it on top of the socket would apply the socket's
    motion twice. ``socket_worlds`` are the socket's asset-space clip worlds per frame.
    Only a socket that actually moves away from the origin tells the two readings apart;
    otherwise (and for a short or unreadable clip) the sequence reads as socket-relative.
    """
    count = min(frames, len(socket_worlds))
    roots = [index for index, bone in enumerate(bones) if bone["parent"] < 0]
    if count < 2 or not roots:
        return False
    rest = np.asarray(rest_worlds(bones, affine=True))[roots]
    placed = poses(_locals(binary, frames, bones)[:count], bones)[:, roots] @ np.linalg.inv(rest)
    world = np.asarray(socket_worlds, dtype=float)[:count]
    distance, angle = _separation(placed, world[:, None])
    away_distance, away_angle = _separation(world, np.eye(4))
    return bool((distance <= _ON_SOCKET_DISTANCE).all() and (angle <= _ON_SOCKET_ANGLE).all()
                and ((away_distance > _ON_SOCKET_DISTANCE) | (away_angle > _ON_SOCKET_ANGLE)).any())


def sequence_items(client, packages, cancel):
    """Package -> slim metadata of each readable, timed prop sequence."""
    directory = client.work / "prop-animation-metadata"
    files = client.batch("json", sorted(packages), directory) if packages else {}
    items = {}
    for package in sorted(packages):
        check_cancelled(cancel)
        file = exported_file(files.get(package), directory, ".json")
        item = sequence(file) if file else None
        properties = item.get("Properties", {}) if item else {}
        if item and type(properties.get("NumFrames")) is int and type(properties.get("SequenceLength")) in (int, float):
            items[package] = item
    return items


def prepare(client, package, item, bones, references):
    """(frames, local transforms with scale, duration) of one prop sequence."""
    frames, binary = convert(client, package, item, bones, references)
    return frames, binary, float(item["Properties"]["SequenceLength"])


def write_tracks(writer, prepared, bones, anchor, component=False, spans=None):
    """(track entry, package -> reason it failed, extra prop manifest fields) of one prop's
    prepared sequences, each (frames, local transforms, duration, offsets or None). A prop any
    of whose tracks scales (bone scale keys or offsets) bakes every track as ``prop-track-v2``
    affine rows (the viewer reads one layout per prop); others stay rigid. ``component`` bakes
    character-space sequences (see :func:`_deltas`).

    Entries are keyed by package, one whole-sequence track each. ``spans`` maps a package to
    the spans it is wanted in instead: None for the whole sequence, or ``(first, last)``
    frame indexes (``last`` after ``first``) for the frames in between, keyed
    ``(package, first, last)``."""
    deltas, failures = {}, {}
    for package, (frames, binary, _duration, offsets) in sorted(prepared.items()):
        try:
            deltas[package] = _deltas(binary, frames, bones, anchor, offsets, component)
        except ValueError as error:
            failures[package] = str(error)
    affine = not all(_rigid(delta) for delta in deltas.values())
    entries = {}
    for package, delta in deltas.items():
        frames, _binary, duration, _offsets = prepared[package]
        for span in (spans or {}).get(package, (None,)):
            part = delta if span is None else delta[span[0]:span[1] + 1]
            try:
                path, digest = writer.write(_pack(part, affine), track=True)
            except ValueError as error:
                failures[package] = str(error)
                continue
            entries[package if span is None else (package, *span)] = dict(
                file=path, sha256=digest, frame_count=len(part),
                duration=duration if span is None else (span[1] - span[0]) * duration / (frames - 1))
    return entries, failures, (dict(track_layout=PROP_AFFINE_TRACK_LAYOUT) if affine else {})


def skeleton_of(exports):
    """The skeleton package an exported skeletal mesh document declares."""
    meshes = [item for item in exports if isinstance(item, dict) and item.get("Type") == "SkeletalMesh"] \
        if isinstance(exports, list) else []
    properties = meshes[0].get("Properties") if len(meshes) == 1 and isinstance(meshes[0].get("Properties"), dict) else {}
    skeleton = properties.get("Skeleton")
    return package_name(skeleton.get("ObjectPath")) if isinstance(skeleton, dict) else ""


def prop_folder(mesh):
    """The folder holding a prop mesh's animation sequences."""
    return mesh.split("/Model/", 1)[0] if "/Model/" in mesh else mesh.rsplit("/", 1)[0]


def ownership(variable, folders, maps):
    """What one component's animation blueprint says about its prop folder's sequences.

    ``folders`` maps components to their prop folder and ``maps`` to their
    ``animation_map`` (None without one). Returns None when the component has no map,
    else ``plays`` (its own key map), ``foreign`` (sequences a sibling component of the
    same folder lists and this one does not: they belong to the sibling) and
    ``rivals`` (the keys siblings list).
    """
    plays = maps.get(variable)
    if not plays:
        return None
    siblings = [maps[other] for other in maps if other != variable and maps[other] and folders.get(other) == folders.get(variable)]
    own = frozenset().union(*plays.values())
    return dict(plays=plays, foreign=frozenset().union(*(frozenset().union(*sibling.values()) for sibling in siblings)) - own,
                rivals=frozenset().union(*(frozenset(sibling) for sibling in siblings)))


def _spans(windows, frames, duration):
    """Frame spans of a track (``frames`` frames over ``duration`` seconds, played from clip time
    0) that show the clip windows ``windows`` ([(start, end)] clip seconds): [None] (the whole
    track) without windows, else ``(first, last, end)`` for each window: the frame indexes
    snapped to frames and clamped to the track, and the window's end in seconds (a track that
    ends inside its window holds its last frame); a window shorter than a frame shows nothing."""
    if windows is None:
        return [None]
    rate = (frames - 1) / duration
    spans = []
    for start, end in windows:
        first, last = round(start * rate), min(round(end * rate), frames - 1)
        if last > first:
            spans.append((first, last, end))
    return spans


def _component_windows(windows, clip_id, component):
    """The clip seconds the game shows ``component`` in clip ``clip_id``: None when the clip has
    no window data at all (the whole track plays), else its windows, empty when the clip's
    notifies show other components but never this one (a component is hidden by default)."""
    found = (windows or {}).get(clip_id)
    return None if not found else found.get(component, [])


# A socket that stays this close (cm, degrees) to its rest transform in the character's space (relative
# to the skeleton's root bone, so root motion does not count) on every frame is not placed by the clip:
# the character skeletons park their spare prop sockets at fixed rest spots.
_PARKED_DISTANCE = 0.05
_PARKED_ANGLE = 0.5


def _parked(poses_of, clip_id, socket):
    """Whether the clip leaves the socket on its rest transform relative to the root bone for its
    whole length; an unreadable clip pose says no."""
    bones = poses_of.bones
    root = socket
    while bones[root]["parent"] >= 0:
        root = bones[root]["parent"]
    try:
        data, indices = poses_of.frames(clip_id, 0.0, 3600.0)
        worlds = poses(data[indices], bones)
    except (ValueError, KeyError, TypeError, IndexError):
        return False
    rest = np.asarray(rest_worlds(bones, affine=True))
    distance, angle = _separation(np.linalg.inv(worlds[:, root]) @ worlds[:, socket], np.linalg.inv(rest[root]) @ rest[socket])
    return bool((distance <= _PARKED_DISTANCE).all() and (angle <= _PARKED_ANGLE).all())


def _tracks(client, mesh, skeleton, packages, clips, anchor, writer, cancel, claimed=frozenset(), owner=None,
            component=None, shown=None, poses_of=None, socket=None, windows=None, hidden_in_game=False):
    """(clip id -> written track entry, manifest fields, the same for clips played without
    the socket, further track sets) for every paired prop sequence among the prop folder's
    AnimSequence ``packages``. Sequences are prepared once each, then written together with
    one layout.

    A (clip id, sequence) pair in ``claimed`` is played by one of the clip's effects instead.
    ``owner`` (see ``ownership``) and ``shown`` (clip id -> component names its notifies
    show) apply the animation blueprint rules of the module docstring to ``component``.
    With the Asset's clip poses ``poses_of`` and the ``socket`` bone index, a pair whose
    sequence is authored in character space on the socket moves to the socketless result.
    ``windows`` (clip id -> {component: [(start, end)]}) are the clip seconds the game shows
    ``component`` in: its track shows only there (its frames in that window); a clip with
    windows for other components but none for it hides it, and a clip with no windows at all
    keeps the whole track unless the clip never moves the socket off its rest transform relative
    to the root bone (a parked socket places nothing), which hides it too. A component ``hidden_in_game``
    (its template's ``bHiddenInGame``) shows only inside windows: a clip with no window data hides it.
    A clip's later windows cannot share the track of its
    first, so they are returned as further sets ``(character space, manifest fields,
    {clip id: track})``.
    """
    items = {package: item for package, item in sequence_items(client, packages, cancel).items()
        if package_name(item["Properties"].get("Skeleton", {}).get("ObjectPath")) == skeleton}
    sequences = {package: (package.rsplit("/", 1)[-1], item["Properties"]["NumFrames"],
                           float(item["Properties"]["SequenceLength"])) for package, item in items.items()}
    owner = owner or {}
    plays, shown = owner.get("plays") or {}, shown or {}
    preferred = frozenset().union(*plays.values()) if plays else None
    by_name = pairs(sequences, clips)
    chosen = pairs(sequences, clips, preferred) if preferred else by_name
    paired = {clip_id: package for clip_id, package in chosen.items()
              if (clip_id, package) not in claimed
              and (clip_id in by_name or component in shown.get(clip_id, ()))}
    for name, entries in sorted(clips.items()):
        keyed = plays.get(name, ())
        package = next(iter(keyed)) if len(keyed) == 1 else None
        if package not in sequences:
            continue
        _name, frames, length = sequences[package]
        for clip_id, clip_frames, clip_length in entries:
            visible = shown.get(clip_id, ())
            if (clip_id not in chosen and (clip_id, package) not in claimed
                    and _fits(frames, length, clip_frames, clip_length)
                    and (component in visible or (not visible and name not in owner.get("rivals", ())))):
                paired[clip_id] = package
    paired = {clip_id: package for clip_id, package in paired.items() if package not in owner.get("foreign", ())}
    references, prepared, attempted = {}, {}, set()
    for clip_id, package in sorted(paired.items()):
        check_cancelled(cancel)
        # A sequence paired with several same-named clips is converted once, and a failure is reported once.
        if package in attempted:
            continue
        attempted.add(package)
        try:
            prepared[package] = prepare(client, package, items[package], mesh["bones"], references) + (None,)
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError) as error:
            writer.skipped.append(dict(source=package, reason=str(error) if isinstance(error, ValueError)
                                       else "The prop animation is incomplete."))
    # A pair whose sequence carries the socket's own motion plays without the socket.
    fixed = {clip_id: package for clip_id, package in paired.items()
             if package in prepared and poses_of is not None and socket is not None
             and _carries_socket(poses_of, clip_id, prepared[package], mesh["bones"], socket)}

    def written(pairs_, in_space):
        wanted = {package: prepared[package] for package in set(pairs_.values()) if package in prepared}
        def clip_windows(clip_id):
            found = _component_windows(windows, clip_id, component)
            # Hidden in game, the component shows only where a clip's notifies show it.
            if found is None and hidden_in_game:
                return []
            # No window data and a socket the clip never moves off its rest in character space: nothing places the prop.
            if found is None and poses_of is not None and socket is not None and _parked(poses_of, clip_id, socket):
                return []
            return found

        plan = {clip_id: _spans(clip_windows(clip_id), wanted[package][0], wanted[package][2])
                for clip_id, package in pairs_.items() if package in wanted}
        spans = {}
        for clip_id, found in plan.items():
            spans.setdefault(pairs_[clip_id], set()).update(None if span is None else span[:2] for span in found)
        entries, failures, extra = write_tracks(writer, wanted, mesh["bones"], anchor, in_space, {
            package: sorted(found, key=lambda span: (span is not None, span or ())) for package, found in spans.items()})
        for package, reason in sorted(failures.items()):
            writer.skipped.append(dict(source=package, reason=reason))
        # The prop shows while its animation plays: from the clip's start, or inside a game window.
        sets = []
        for clip_id, found in sorted(plan.items()):
            package = pairs_[clip_id]
            frames, _binary, duration, _offsets = wanted[package]
            for number, span in enumerate(found):
                entry = entries.get(package if span is None else (package, *span[:2]))
                if entry is None:
                    continue
                while len(sets) <= number:
                    sets.append({})
                start, end = (0.0, entry["duration"]) if span is None else (span[0] * duration / (frames - 1), span[2])
                sets[number][clip_id] = dict(entry, start=start, end=end)
        return (sets[0] if sets else {}), extra, sets[1:]

    tracks, extra, more = written({clip_id: package for clip_id, package in paired.items() if clip_id not in fixed}, False)
    loose, loose_extra, loose_more = written(fixed, True)
    return tracks, extra, (loose, loose_extra), [
        *((False, extra, entry) for entry in more), *((True, loose_extra, entry) for entry in loose_more)]


def _carries_socket(poses_of, clip_id, sequence, bones, socket):
    """Whether the sequence prepared for a clip is in the character's space on the socket
    (see :func:`in_component_space`); an unreadable clip pose says no."""
    frames, binary, *_ = sequence
    try:
        # Every frame: an end past the clip's duration clamps to its last frame.
        data, indices = poses_of.frames(clip_id, 0.0, 3600.0)
        worlds = poses(data[indices], poses_of.bones)[:, socket]
    except (ValueError, KeyError, TypeError, IndexError):
        return False
    return in_component_space(binary, frames, bones, worlds)


def _still_sets(writer, bone_count, shown):
    """``[{clip id: track}]`` holding a prop at its rest pose inside each clip's ``shown``
    windows (clip id -> [(start, end)]): the n-th set holds each clip's n-th window, as a
    still two-frame track that plays only inside it."""
    sets, still = [], None
    for clip_id, windows in sorted(shown.items()):
        for number, (start, end) in enumerate(windows):
            if still is None:
                identity = np.zeros((2, bone_count, 7), "<f4")
                identity[..., 6] = 1
                still = writer.write(identity.tobytes(), track=True)
            if number == len(sets):
                sets.append({})
            sets[number][clip_id] = dict(file=still[0], sha256=still[1], frame_count=2, duration=end - start, start=start, end=end)
    return sets


def _placed_tracks(writer, placed, component, socket, taken):
    """Window track sets of a one-bone prop held at its rest pose where clips place it.

    ``placed`` maps clip ids to the (component, socket, start, end) windows in which their
    notifies attach a component to a socket and show it; clips in ``taken`` already pair
    with a prop animation. Returns ``[{clip id: track}]``: the n-th set holds each clip's
    n-th window of ``component`` on ``socket``, as a still two-frame track that plays only
    inside the window. A window on another socket would move the prop off its placement
    and is reported instead.
    """
    shown = {}
    for clip_id, windows in sorted(placed.items()):
        if clip_id in taken:
            continue
        shown[clip_id] = sorted((start, end) for name, slot, start, end in windows if name == component and slot == socket)
        if any(name == component and slot != socket for name, slot, _start, _end in windows):
            writer.skipped.append(dict(kind="blueprint", source=component, clips=[clip_id],
                                       reason="The clip attaches the prop to a socket other than its own."))
    return _still_sets(writer, 1, shown)


def _rest_tracks(writer, bone_count, clips, component, windows, sequence_names, taken, plays=()):
    """Still track sets of a component the game shows in a clip with nothing to play.

    A clip qualifies when ``windows`` (clip id -> {component: [(start, end)]}, from the clip's
    own and its montages' submesh control notifies) show ``component``, the prop folder holds
    no sequence named for the clip (exactly or ``<clip>_<suffix>``, whatever its timing) and
    the component's animation blueprint lists no key for the clip name (``plays``), so the game
    has no prop animation for it: the prop is held at its rest pose inside each window. Clips
    in ``taken`` already have a prop animation. Returns ``[{clip id: track}]``: the n-th set
    holds each clip's n-th window."""
    return _still_sets(writer, bone_count, {
        clip_id: windows.get(clip_id, {}).get(component, ()) for name, entries in clips.items()
        if name not in plays and not any(other == name or other.startswith(name + "_") for other in sequence_names)
        for clip_id, _frames, _length in entries if clip_id not in taken})


def extract(client, own, names, worlds, clips, writer, cancel, claimed=frozenset(), shown=None, poses_of=None, placed=None,
            windows=None):
    """Add the blueprint props of the verified mesh's model rows (``own``) to ``writer``.

    ``claimed`` (clip id, sequence) pairs belong to the clips' effects and never pair.
    ``shown`` maps clip ids to the component names their submesh notifies show, and ``windows``
    to {component: [(start, end)]} for the clip seconds the game shows each in (the clip's own
    notifies and its montages'): props show only there, whole clips only where there is no
    such data.
    ``poses_of`` gives the Asset's clip poses, which tell sequences authored in character
    space (written as a second, socketless prop) from socket-relative ones.
    ``placed`` maps clip ids to the windows their slot and hide notifies attach and show a
    component in; a one-bone component with no paired animation in such a clip shows at its
    rest pose in those windows (see :func:`_placed_tracks`).
    """
    anims, hidden, abp_cache = {}, {}, {}
    found = components(client, {row["blueprint"] for row in own.values() if row["blueprint"]}, cancel, anims, hidden)
    # What each component's animation blueprint plays (only a component with exactly one
    # can say), and its prop folder, so siblings on one mesh can tell their sides apart.
    folders, maps = {}, {}
    for variable, choices in sorted(found.items())[:MAX_COMPONENTS]:
        package = next(iter(choices))[0] if len(choices) == 1 else None
        blueprints = anims.get(variable, ())
        if package and len(blueprints) == 1:
            folders[variable] = prop_folder(package)
            maps[variable] = animation_map(client, next(iter(blueprints)), abp_cache, cancel)
    for variable, choices in sorted(found.items())[:MAX_COMPONENTS]:
        check_cancelled(cancel)
        if len(choices) != 1:
            writer.skipped.append(dict(kind="blueprint", source=variable, reason="Different blueprints declare the component differently."))
            continue
        package, socket = next(iter(choices))
        try:
            if package is None:
                raise ValueError("Components with their own offset from the socket are not supported.")
            if names.count(socket) != 1:
                raise ValueError("The prop socket is not a unique bone of the verified rig.")
            anchor = worlds[names.index(socket)]
            mesh, exports, parts = mesh_parts(client, package, anchor)
            if not 0 < len(mesh["bones"]) <= MAX_PROP_BONES:
                raise ValueError("The prop skeleton is unsupported.")
            packages = list_packages(client, "AnimSequence", prop_folder(package), cancel)[:MAX_SEQUENCES]
            owner = ownership(variable, folders, maps)
            tracks, extra, (loose, loose_extra), spill = _tracks(
                client, mesh, skeleton_of(exports), packages, clips, anchor, writer, cancel, claimed,
                owner, variable, shown, poses_of, names.index(socket), windows, hidden.get(variable) == {True})
            # A one-bone mesh has no pose but its placement: where a clip's notifies place and
            # show it with no animation paired, it is held at its rest pose.
            held_sets = _placed_tracks(writer, placed or {}, variable, socket, {*tracks, *loose}) \
                if len(mesh["bones"]) == 1 else []
            # Any component the game shows in a clip with no prop animation of that name stays at rest.
            windowed = {clip_id for held in held_sets for clip_id in held}
            rest = _rest_tracks(
                writer, len(mesh["bones"]), clips, variable, windows or {},
                {path.rsplit("/", 1)[-1] for path in packages}, {*tracks, *loose, *windowed}, (owner or {}).get("plays", ()))
            if not tracks and not loose and not held_sets and not rest:
                raise ValueError("No clip shows the prop, which is hidden in game." if hidden.get(variable) == {True}
                                 else "No clip has a paired animation for the prop.")
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
            writer.skipped.append(dict(kind="blueprint", source=package or variable,
                                       reason=str(error) if isinstance(error, ValueError) else "The prop could not be read."))
            continue
        if tracks:
            writer.add(package, parts, socket=names.index(socket), bone_count=len(mesh["bones"]), tracks=tracks, **extra)
        if loose:
            writer.add(package, parts, socket=None, bone_count=len(mesh["bones"]), tracks=loose, **loose_extra)
        for in_space, spill_extra, later in spill:
            writer.add(package, parts, socket=None if in_space else names.index(socket), bone_count=len(mesh["bones"]),
                       tracks=later, **spill_extra)
        for held in held_sets:
            writer.add(package, parts, socket=names.index(socket), bone_count=1, tracks=held)
        for still in rest:
            writer.add(package, parts, socket=names.index(socket), bone_count=len(mesh["bones"]), tracks=still)
