"""Neverness To Everness props a clip's spawn notify puts on a socket.

A clip (or a montage that plays one clip as it is) can carry a ``BP_SpawnClientActorNS_C``
notify state: it spawns a Blueprint on a socket of the character, which lives until the notify ends
or its life span runs out. Everything is read from the game data:

- Window: the window runs from the notify's trigger to the earliest of the notify end (when
  ``EndNotifyDestroy`` is on), the trigger plus ``SpanLife`` (the spawned actor's life span; 0 means
  none), and the clip end. A prop is exported only when the notify is timed in absolute seconds and
  something ends it. Rows omit settings equal to the class default: an omitted ``SpanLife`` is 0 and an
  omitted ``EndNotifyDestroy`` false (the game only ever stores them non-zero and true).
- Placement: the notify's socket is a ``SkeletalMeshSocket`` of the character's Skeleton (bone plus
  relative transform), or a bone; the notify's ``OffsetTransform`` composes on top.
- Geometry: the Blueprint's single skeletal- or static-mesh component (construction script, no
  relative offset, visible by default), including the Blueprint's material overrides. A static mesh
  is a still, one-bone prop.
- Animation, only when proven: a one-bone mesh with no animation is a still prop; otherwise the
  notify's own ``MontageToPlay`` (or the Blueprint's ``WeaponSkillMontageMap`` entry for the notify's
  ``WeaponMeshTag``) on the mesh's skeleton, one segment from its start, or an animation
  Blueprint that is just one sequence player into the default slot. The animation must cover the
  whole window: what follows an animation's end (loop or hold) is not readable.
  Montages listed by the Blueprint on the mesh's own skeleton that the notify does not select make
  the animation ambiguous, so the prop is refused.

The character's equipped weapon is also a spawn, shown only in clips whose weapon notifies prove it (``weapon_spawns``).

Props are written like the other games' props (rigid ``prop-track-v1`` tracks relative to the
socket's rest, textures from each material's ``BaseColor``). Anything not proven is reported in
``skipped_props`` with its reason (kind ``spawn``), never approximated.
"""

import collections
import hashlib
import json
import re

import numpy as np

from app.assets.animation_conversion import keys_hold_pose
from app.assets.animations import MAX_PROP_BONES
from . import wuwa_effect_settings as transforms
from .native import read_limited, read_mesh
from .nte_assets import DIFFUSE_PARAMETER, preview_state
from .pipeline import MAX_ANIMATION_BYTES, document, exported_file, package_name, rest_worlds
from . import nte_runtime, runtime
from .runtime import ExtractionCancelled, check_cancelled, list_packages
from .wuwa_blueprint_props import _identity, _still_sets, in_component_space, prepare, sequence_items, skeleton_of, write_tracks
from .wuwa_effect_props import ClipPoses
from .unreal_textures import texture_dds
from .wuwa_props import Writer, _geometry, mesh_parts

MAX_USES = 512
MAX_BLUEPRINT_DEPTH = 4
MAX_MONTAGES = 8
WEAPON_FOLDER = runtime.package_root(nte_runtime.EXTRACTION, "weapon_root") + "/"
CHARACTER_BLUEPRINTS = runtime.package_root(nte_runtime.EXTRACTION, "blueprint_root") + "/"
SOCKET_ROW = "SkeletalMeshSocket"
COMPONENTS = ("SkeletalMeshComponent", "StaticMeshComponent")
VARIABLE_SUFFIX = "_GEN_VARIABLE"
# Times (seconds) closer than this are the same moment; coverage and span checks use it.
TOLERANCE = 1e-3
# Two spawn windows whose bounds differ by no more than this (seconds) are the same spawn.
AGREEMENT = 0.05
_FOLDER = "nte-props"


def _rows(client, package, cache, cancel):
    """The exported rows of ``package`` (cached), or None when it cannot be read."""
    check_cancelled(cancel)
    if package not in cache:
        try:
            cache[package] = document(client.export("json", package, client.work / _FOLDER)[0], 16 * 1024 * 1024)
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, IndexError, OSError):
            cache[package] = None
    rows = cache[package]
    return rows if isinstance(rows, list) else None


def _properties(row):
    value = row.get("Properties") if isinstance(row, dict) else None
    return value if isinstance(value, dict) else {}


def _number(value, default=0.0):
    if value is None:
        return default
    if type(value) not in (int, float) or not np.isfinite(value):
        raise ValueError("The prop transform is malformed.")
    return float(value)


def _axes(value, names, defaults):
    if value is not None and not isinstance(value, dict):
        raise ValueError("The prop transform is malformed.")
    return [_number((value or {}).get(name), default) for name, default in zip(names, defaults)]


def socket_table(client, skeleton, cache, cancel):
    """Lower-cased socket name -> [(bone name, asset-space local matrix)] of the Skeleton's sockets."""
    rows = _rows(client, skeleton, cache, cancel)
    if rows is None:
        raise ValueError("The character skeleton could not be read.")
    table = collections.defaultdict(list)
    for row in rows:
        if not isinstance(row, dict) or row.get("Type") != SOCKET_ROW:
            continue
        properties = _properties(row)
        name, bone = properties.get("SocketName"), properties.get("BoneName")
        if not isinstance(name, str) or not isinstance(bone, str):
            continue
        try:
            location = _axes(properties.get("RelativeLocation"), ("X", "Y", "Z"), (0, 0, 0))
            pitch, yaw, roll = _axes(properties.get("RelativeRotation"), ("Pitch", "Yaw", "Roll"), (0, 0, 0))
            scale = _axes(properties.get("RelativeScale"), ("X", "Y", "Z"), (1, 1, 1))
        except ValueError:
            table[name.lower()].append((bone, None))
            continue
        table[name.lower()].append((bone, transforms._to_asset(transforms._ue_matrix(location, pitch, yaw, roll, scale))))
    return table


def resolve_socket(name, sockets, names):
    """(rig bone index, asset-space local matrix) of a notify's socket name.

    A Skeleton socket wins over a bone of the same name (the engine looks sockets up first); names compare
    case-insensitively like Unreal names. A socket that is ambiguous, malformed or on a bone the rig lacks
    is refused."""
    lowered = [bone.lower() for bone in names]

    def bone_index(bone):
        if lowered.count(bone.lower()) != 1:
            raise ValueError("The socket's bone is not a unique bone of the verified rig.")
        return lowered.index(bone.lower())

    found = sockets.get(name.lower(), [])
    if len(found) > 1:
        raise ValueError("The socket name is listed more than once in the character skeleton.")
    if found:
        bone, matrix = found[0]
        if matrix is None:
            raise ValueError("The socket transform is malformed.")
        return bone_index(bone), matrix
    if lowered.count(name.lower()) == 1:
        return lowered.index(name.lower()), np.eye(4)
    raise ValueError("The socket is neither a skeleton socket nor a unique bone of the verified rig.")


def offset_matrix(offset):
    """The asset-space matrix of a notify's ``OffsetTransform`` (identity when absent)."""
    if offset is None:
        return np.eye(4)
    if not isinstance(offset, dict):
        raise ValueError("The spawn offset is malformed.")
    x, y, z, w = _axes(offset.get("Rotation"), ("X", "Y", "Z", "W"), (0, 0, 0, 1))
    length = np.sqrt(x * x + y * y + z * z + w * w)
    if length < 1e-9:
        raise ValueError("The spawn offset is malformed.")
    x, y, z, w = x / length, y / length, z / length, w / length
    scale = _axes(offset.get("Scale3D"), ("X", "Y", "Z"), (1, 1, 1))
    matrix = np.eye(4)
    matrix[:3, :3] = np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]) * np.asarray(scale)
    matrix[:3, 3] = _axes(offset.get("Translation"), ("X", "Y", "Z"), (0, 0, 0))
    return transforms._to_asset(matrix)


def _chain(client, package, cache, cancel):
    """Row lists of a Blueprint and its Blueprint ancestors, most derived first."""
    chain, seen = [], set()
    while package and len(chain) <= MAX_BLUEPRINT_DEPTH and package not in seen:
        seen.add(package)
        rows = _rows(client, package, cache, cancel)
        if rows is None:
            break
        chain.append(rows)
        parents = {package_name(parent.get("ObjectPath")) for row in rows
                   if isinstance(row, dict) and row.get("Type") == "BlueprintGeneratedClass"
                   for parent in (row.get("Super"), row.get("SuperStruct")) if isinstance(parent, dict)}
        parents.discard("")
        package = next(iter(parents)) if len(parents) == 1 else ""
    return chain


def _default(chain, key):
    """``key`` of the most derived class default object of a Blueprint chain that sets it, else None."""
    for rows in chain:
        for row in rows:
            if isinstance(row, dict) and str(row.get("Name", "")).startswith("Default__") and key in _properties(row):
                return _properties(row)[key]
    return None


def _name_map(value):
    """{key: value} of an exported name-keyed map (a list of Key/Value pairs); other shapes give {}."""
    if not isinstance(value, list):
        return {}
    return {item["Key"]: item.get("Value") for item in value if isinstance(item, dict) and isinstance(item.get("Key"), str)}


def _component(node, template, roots, hidden_ok=False):
    """``{mesh, static, anim_class, overrides, tags, single_node, hidden}`` of one mesh component; a ValueError says why
    not. A component hidden by default is refused unless ``hidden_ok``."""
    parent = node.get("ParentComponentOrVariableName")
    if template is None or parent not in (None, "DefaultSceneRoot") or not _identity(template) or not _identity(roots.get(parent or "", {})):
        raise ValueError("The prop component has its own offset or an unsupported parent.")
    hidden = template.get("bVisible") is False or template.get("bHiddenInGame") is True
    if hidden and not hidden_ok:
        raise ValueError("The prop component is hidden by default.")
    static = "StaticMeshComponent" in str(node["ComponentClass"].get("ObjectName", ""))
    mesh = template.get("StaticMesh" if static else "SkeletalMesh")
    mesh = package_name(mesh.get("ObjectPath")) if isinstance(mesh, dict) else ""
    if not mesh:
        raise ValueError("The prop component names no readable mesh.")
    anim = template.get("AnimClass")
    anim = package_name(anim.get("ObjectPath")) if isinstance(anim, dict) else ""
    mode = template.get("AnimationMode")
    single = None
    if mode == "EAnimationMode::AnimationSingleNode":
        data = template.get("AnimationData")
        data = data if isinstance(data, dict) else {}
        played = data.get("AnimToPlay")
        single = package_name(played.get("ObjectPath")) if isinstance(played, dict) else ""
        if data.get("SavedPosition", 0.0) != 0 or data.get("SavedPlayRate", 1.0) != 1 or data.get("bSavedPlaying") is False:
            raise ValueError("The prop's single animation does not play from its start at normal speed.")
    elif mode not in (None, "EAnimationMode::AnimationBlueprint"):
        raise ValueError("The prop component uses an animation mode extraction cannot reproduce.")
    overrides = [package_name(item.get("ObjectPath")) if isinstance(item, dict) else "" for item in template.get("OverrideMaterials") or []]
    tags = template.get("ComponentTags")
    return dict(mesh=mesh, static=static, anim_class=anim, overrides=overrides,
                tags=[tag for tag in tags if isinstance(tag, str)] if isinstance(tags, list) else [], single_node=single, hidden=hidden)


def blueprint(client, package, cache, cancel, *, several=False):
    """``{mesh, static, anim_class, overrides, montages, tags, sockets, equippable, single_node}`` of a spawn Blueprint;
    a ValueError says why not.

    The Blueprint (with its ancestors) must declare exactly one skeletal- or static-mesh component, attached to
    the default scene root, without a relative offset, visible by default. ``montages`` maps the
    Blueprint's ``WeaponSkillMontageMap`` keys to montage packages; ``tags`` are its mesh component's tags,
    ``sockets`` its ``ParentSocketMap``, ``equippable`` whether it has an ``UnEquipSocketMap``, and ``single_node``
    the component's animation: None in animation Blueprint mode, "" in single-node mode with no sequence, else the
    single-node sequence package (played from its start at normal speed). With ``several`` the Blueprint may
    declare any number of such components (at least one), hidden by default or not (``hidden``): they are listed under
    ``components`` instead."""
    chain = _chain(client, package, cache, cancel)
    if not chain:
        raise ValueError("The prop blueprint could not be read.")
    nodes, templates, roots = {}, {}, {}
    for rows in reversed(chain):
        for row in rows:
            if not isinstance(row, dict):
                continue
            properties, name, kind = _properties(row), row.get("Name"), str(row.get("Type"))
            variable = properties.get("InternalVariableName")
            component = properties.get("ComponentClass")
            if (kind == "SCS_Node" and isinstance(variable, str) and isinstance(component, dict)
                    and any(item in str(component.get("ObjectName", "")) for item in COMPONENTS)):
                nodes[variable] = properties
            elif any(item in kind for item in COMPONENTS) and isinstance(name, str) and name.endswith(VARIABLE_SUFFIX):
                templates.setdefault(name[:-len(VARIABLE_SUFFIX)], {}).update(properties)
            elif kind == "SceneComponent" and isinstance(name, str) and name.endswith(VARIABLE_SUFFIX):
                roots[name[:-len(VARIABLE_SUFFIX)]] = properties
    montages, sockets, unequip = (_default(chain, key) for key in ("WeaponSkillMontageMap", "ParentSocketMap", "UnEquipSocketMap"))
    if not nodes or (len(nodes) != 1 and not several):
        raise ValueError("The prop blueprint does not have exactly one mesh component.")
    parts = [_component(node, templates.get(variable), roots, several) for variable, node in sorted(nodes.items())]
    keyed = {key: package_name(value.get("ObjectPath")) for key, value in _name_map(montages).items() if isinstance(value, dict)}
    common = dict(montages=keyed, sockets=_name_map(sockets), equippable=bool(_name_map(unequip)))
    return dict(common, components=parts) if several else dict(parts[0], **common)


def character_blueprint(character):
    """The character Blueprint package of a character folder ``.../<number>_<name>`` (the game names it ``player_<folder>``)."""
    folder = character.rsplit("/", 1)[-1]
    return f"{CHARACTER_BLUEPRINTS}player_{folder}" if re.fullmatch(r"\d+_[A-Za-z0-9_]+", folder) else ""


def weapon_package(names):
    """The one weapon Blueprint a character Blueprint's name table references, or "".

    The character Blueprint's class defaults hold the weapon as a soft class reference (their other fields do not
    parse), so its name table keeps the weapon's package path and class name. A class ``<name>_C`` counts when the
    table also holds ``/Game/<weapon folder>/<name>``, or that path without a trailing ``_<number>`` (Unreal stores
    an FName's number apart from its string, so ``Weapon_Player_Mint_2`` is ``Weapon_Player_Mint`` plus 2)."""
    folder = "/Game/" + WEAPON_FOLDER.removeprefix(runtime.VIRTUAL_PREFIX)
    paths = {name[len(folder):].casefold() for name in names if name.startswith(folder) and "/" not in name[len(folder):]}
    found = set()
    for name in names:
        if not name.endswith("_C") or "/" in name:
            continue
        base = name[:-2]
        numbered = re.fullmatch(r"(.+)_(0|[1-9]\d*)", base)
        if base.casefold() in paths or (numbered and numbered.group(1).casefold() in paths):
            found.add(WEAPON_FOLDER + base)
    return found.pop() if len(found) == 1 else ""


def equipped_weapon(client, character, cache, cancel):
    """``(blueprint, [{tag, socket, mesh, montage, part}])`` of the character's equipped weapon, one entry per mesh
    component, or a ValueError saying why not.

    The Blueprint is the one weapon class the character Blueprint references (``weapon_package``). Each of its mesh
    components must carry exactly one tag of its ``ParentSocketMap``; that entry is the socket the piece is held on
    (dual weapons are two pieces, one per hand). A piece's mesh is the component's own when it lies in the character's
    folder, else the character folder's one weapon mesh on the skeleton the component's animation Blueprint targets.
    ``hidden`` marks a piece hidden by default (shown only where notifies show it)."""
    owner = character_blueprint(character)
    if not owner:
        raise ValueError("The character folder names no character blueprint.")
    try:
        names = client.names(owner)
    except ExtractionCancelled:
        raise
    except (ValueError, OSError) as error:
        raise ValueError("The character blueprint could not be read.") from error
    package = weapon_package(names)
    if not package:
        raise ValueError("The character blueprint does not name one weapon blueprint.")
    weapon = blueprint(client, package, cache, cancel, several=True)
    pieces = []
    for part in weapon["components"]:
        tags = [tag for tag in part["tags"] if tag in weapon["sockets"]]
        if len(tags) != 1 or not weapon["sockets"][tags[0]]:
            raise ValueError("A weapon component is not held on exactly one socket.")
        mesh = part["mesh"]
        if not mesh.startswith(character + "/"):
            rows = _rows(client, part["anim_class"], cache, cancel) if part["anim_class"] else None
            targets = {package_name((_properties(row).get("TargetSkeleton") or {}).get("ObjectPath"))
                       for row in rows or [] if isinstance(row, dict) and row.get("Type") == "AnimBlueprintGeneratedClass"}
            meshes = [candidate for candidate in list_packages(client, "SkeletalMesh", character, cancel)
                      if "weapon" in candidate.removeprefix(character + "/").casefold()
                      and skeleton_of(_rows(client, candidate, cache, cancel) or []) in targets - {""}]
            if len(meshes) != 1:
                raise ValueError("The weapon mesh is not in the character's folder.")
            # The Blueprint's material overrides belong to its own mesh.
            part = dict(part, mesh=meshes[0], overrides=[])
        pieces.append(dict(tag=tags[0], socket=weapon["sockets"][tags[0]], mesh=part["mesh"], hidden=part["hidden"],
                           montage=weapon["montages"].get(tags[0], ""), part=dict(part, montages={}, sockets={}, equippable=False)))
    if len({piece["tag"] for piece in pieces}) != len(pieces):
        raise ValueError("Two weapon components share a tag.")
    return package, pieces


def _segments(properties):
    """The segments of a montage's only slot track, or None."""
    tracks = properties.get("SlotAnimTracks")
    return (tracks[0].get("AnimTrack") or {}).get("AnimSegments") if isinstance(tracks, list) and len(tracks) == 1 and isinstance(tracks[0], dict) else None


def montage_section(client, package, section, cache, cancel):
    """(sequence package, seconds) a weapon montage plays from the start of ``section``; a ValueError says why not.

    The section must link one sequence, and a segment of the montage's slot track must play exactly that
    sequence at rate 1, once, from the section's time and the sequence's start."""
    rows = _rows(client, package, cache, cancel)
    found = [row for row in rows or [] if isinstance(row, dict) and row.get("Type") == "AnimMontage"]
    if len(found) != 1:
        raise ValueError("The weapon montage could not be read.")
    properties = _properties(found[0])
    sections = [item for item in properties.get("CompositeSections") or [] if isinstance(item, dict) and item.get("SectionName") == section]
    if len(sections) != 1:
        raise ValueError("The weapon montage has no unique section named " + section + ".")
    start, length, linked = sections[0].get("LinkValue"), sections[0].get("SegmentLength"), sections[0].get("LinkedSequence")
    sequence = package_name(linked.get("ObjectPath")) if isinstance(linked, dict) else ""
    plain = [item for item in _segments(properties) or [] if isinstance(item, dict)
             and package_name((item.get("AnimReference") or {}).get("ObjectPath")) == sequence
             and type(start) in (int, float) and abs(item.get("StartPos", -1) - start) <= TOLERANCE
             and item.get("AnimStartTime", 0.0) == 0 and item.get("AnimPlayRate", 1.0) == 1 and item.get("LoopingCount", 1) == 1]
    if (not sequence or sections[0].get("LinkMethod") != "EAnimLinkMethod::Absolute" or type(length) not in (int, float) or length <= 0
            or len(plain) != 1):
        raise ValueError("The weapon montage section is not one plain segment.")
    return sequence, float(length)


def _cut(windows, cuts):
    """``windows`` (start, end) with every span in ``cuts`` removed; pieces of at most TOLERANCE are dropped."""
    for low, high in cuts:
        pieces = []
        for start, end in windows:
            pieces += [(start, min(end, low)), (max(start, high), end)] if low < end and high > start else [(start, end)]
        windows = [(start, end) for start, end in pieces if end - start > TOLERANCE]
    return windows


def weapon_spawns(client, character, clip_weapon, unmapped, cache, cancel):
    """``({clip: [spawn]}, [(source, clip, reason)])``: the equipped weapon as spawn facts for ``extract``.
    ``unmapped`` lists ``(montage, [clip ids])`` of montages with weapon notifies that map to no single clip.

    Each weapon piece (``equipped_weapon``) is its own spawn. Only a clip with a weapon notify for one of the pieces'
    tags (or for every weapon) shows the weapon; nothing else says it is drawn. Then every piece is held for the whole
    clip (a piece hidden by default only inside the windows whose hidden map shows its tag) except where such a notify
    hides it (every window of ``bHideWeapon``, or of a hidden-map entry for the piece's tag; an entry the notify never
    reverts lasts to the clip end, and is refused unless the window reaches that end). A
    notify that plays a weapon montage section for the piece's tag animates it for the section's length (at most its
    window); the rest is the piece at rest on its socket. A clip with a weapon notify that is unreadable, untimed, has
    settings this reader does not know, or plays a section that cannot be proven is left without the weapon."""
    skipped, spawns = [], {}
    try:
        package, pieces = equipped_weapon(client, character, cache, cancel)
    except ExtractionCancelled:
        raise
    except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
        reason = str(error) if isinstance(error, ValueError) else "The weapon could not be read."
        return {}, [(character_blueprint(character) or character, clip, reason) for clip in sorted(clip_weapon)]
    # A montage that plays several clips, or one among others, times the weapon in montage seconds; the
    # windows cannot be placed on a clip, so those clips get no weapon rather than a wrong one.
    blocked = {}
    for source, clips in unmapped:
        for clip in clips:
            blocked.setdefault(clip, source)
    skipped += [(source, clip, "A montage with weapon notifies plays this clip among others, so its windows cannot be placed.")
                for clip, source in sorted(blocked.items())]
    tags = {piece["tag"] for piece in pieces}
    for clip, (duration, facts) in sorted(clip_weapon.items()):
        check_cancelled(cancel)
        if clip in blocked:
            continue
        found, reason = [], ""
        # A notify for any piece's tag (or every weapon) shows the weapon actor is drawn: every piece is held.
        if not any("*" in fact["hides"] or tags & set(fact["hides"] + fact["holds"] + fact["shows"] + fact["reveals"])
                   or (fact["plays"] and fact["plays"][0] in tags)
                   or fact["unreadable"] or fact["blocked"] or fact["start"] is None or fact["end"] is None for fact in facts):
            continue
        unverified = sorted({name for fact in facts for name in fact["unverified"]})
        for piece in pieces:
            base = dict(unreadable=False, unverified=unverified,
                        attach=None, blueprint=package, socket=piece["socket"], offset=None, tag=None, montage="",
                        section=None, end_destroy=True, span_life=0.0, mesh=piece["mesh"], part=piece["part"])
            hides, plays, visible = [], [], [] if piece.get("hidden") else [(0.0, duration)]
            for fact in facts:
                if fact["unreadable"] or fact["start"] is None or fact["end"] is None:
                    reason = "A weapon notify is unreadable or untimed."
                    break
                if fact["blocked"]:
                    reason = "A weapon notify has settings extraction cannot reproduce: " + ", ".join(fact["blocked"]) + "."
                    break
                window = (fact["start"], min(fact["end"], duration))
                if "*" in fact["hides"] or piece["tag"] in fact["hides"]:
                    hides.append(window)
                if piece["tag"] in fact["holds"]:
                    # Hidden from the window's start and not shown again: readable only when the window reaches the clip end.
                    if window[1] < duration - AGREEMENT:
                        reason = "A weapon notify hides a weapon piece without showing it again before the clip ends."
                        break
                    hides.append((window[0], duration))
                if piece["tag"] in fact["shows"]:
                    visible.append(window)
                if piece.get("hidden") and piece["tag"] in fact["reveals"]:
                    # Shown from the window's start and not hidden again: the same rule as a lasting hide.
                    if window[1] < duration - AGREEMENT:
                        reason = "A weapon notify shows a hidden weapon piece without hiding it again before the clip ends."
                        break
                    visible.append((window[0], duration))
                if fact["plays"] and fact["plays"][0] == piece["tag"] and window[1] - window[0] > TOLERANCE:
                    if fact.get("rate", 1.0) != 1.0:
                        reason = "The weapon montage plays at another rate than its clip."
                        break
                    try:
                        if not piece["montage"]:
                            raise ValueError("The weapon blueprint names no montage for its tag.")
                        sequence, length = montage_section(client, piece["montage"], fact["plays"][1], cache, cancel)
                    except ExtractionCancelled:
                        raise
                    except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
                        reason = str(error) if isinstance(error, ValueError) else "The weapon montage could not be read."
                        break
                    plays.append((window[0], min(window[1], window[0] + length, duration), sequence, length))
            if reason:
                break
            if not visible:
                continue
            # Outside the piece's visible windows it is hidden as if by a notify.
            hides = sorted(set(hides + _cut([(0.0, duration)], sorted(visible))))
            # A clip's own notify and its montage's for one play agree within AGREEMENT: one animated window.
            animated = []
            for start, end, sequence, length in sorted(plays):
                if not any(sequence == other and abs(start - low) <= AGREEMENT and abs(end - high) <= AGREEMENT
                           for low, high, other, _length in animated):
                    animated.append((start, end, sequence, length))
            rest = _cut(_cut([(0.0, duration)], hides), [(start, end) for start, end, _sequence, _length in animated])
            found += [dict(base, start=start, end=end, pose="rest") for start, end in rest]
            for start, end, sequence, length in animated:
                found += [dict(base, start=low, end=high, pose=("sequence", sequence, length)) for low, high in _cut([(start, end)], hides)]
        if reason:
            skipped.append((package, clip, reason))
        elif found:
            spawns[clip] = found
    return spawns, skipped


def montage_play(client, package, skeleton, section, cache, cancel):
    """(sequence package, montage seconds) a montage plays from the start of ``section``, or None
    when it is for another skeleton; a ValueError when it cannot be read as one plain segment.

    One slot track with one segment at rate 1 from time 0 of its sequence, played once, and the
    named section (if any) starting at 0."""
    rows = _rows(client, package, cache, cancel)
    found = [row for row in rows or [] if isinstance(row, dict) and row.get("Type") == "AnimMontage"]
    if len(found) != 1:
        raise ValueError("The prop montage could not be read.")
    properties = _properties(found[0])
    if package_name((properties.get("Skeleton") or {}).get("ObjectPath")) != skeleton:
        return None
    segments = _segments(properties)
    segment = segments[0] if isinstance(segments, list) and len(segments) == 1 and isinstance(segments[0], dict) else None
    reference = segment.get("AnimReference") if segment else None
    sequence = package_name(reference.get("ObjectPath")) if isinstance(reference, dict) else ""
    length = properties.get("SequenceLength")
    if (not sequence or type(length) not in (int, float) or segment.get("StartPos", 0.0) != 0 or segment.get("AnimStartTime", 0.0) != 0
            or segment.get("AnimPlayRate", 1.0) != 1 or segment.get("LoopingCount", 1) != 1):
        raise ValueError("The prop montage is not one plain segment played from its start.")
    if isinstance(section, str) and section not in ("", "None"):
        sections = [item for item in properties.get("CompositeSections") or []
                    if isinstance(item, dict) and item.get("SectionName") == section]
        starts = [item.get("LinkValue") for item in sections]
        if len(sections) != 1 or type(starts[0]) not in (int, float) or abs(starts[0]) > TOLERANCE:
            raise ValueError("The prop montage does not start from the named section's beginning.")
    return sequence, float(length)


def single_sequence(client, anim_class, cache, cancel):
    """The one sequence an animation Blueprint plays: its graph must be exactly root <- (default) slot <-
    one sequence player, with that player's sequence set. A ValueError says why not."""
    rows = _rows(client, anim_class, cache, cancel)
    defaults = [row for row in rows or [] if isinstance(row, dict) and str(row.get("Name", "")).startswith("Default__")]
    graph = {key: value for row in defaults for key, value in _properties(row).items() if key.startswith("AnimGraphNode_")}
    allowed = {"AnimGraphNode_Root", "AnimGraphNode_SequencePlayer", "AnimGraphNode_Slot"}
    player = graph.get("AnimGraphNode_SequencePlayer")
    sequence = package_name((player.get("Sequence") or {}).get("ObjectPath")) if isinstance(player, dict) and isinstance(player.get("Sequence"), dict) else ""
    if len(defaults) != 1 or not sequence or not {"AnimGraphNode_Root", "AnimGraphNode_SequencePlayer"} <= set(graph) or not set(graph) <= allowed:
        raise ValueError("The prop animation blueprint is not a single sequence player.")
    return sequence


def _window(spawn, duration):
    """(start, end) clip seconds a spawn notify shows its prop, or a ValueError saying why not."""
    if spawn["unreadable"]:
        raise ValueError("The spawn notify could not be read.")
    if spawn.get("attach") not in (None, True, False):
        raise ValueError("The spawn notify's attachment setting is malformed.")
    if spawn.get("rate", 1.0) != 1.0:
        raise ValueError("The montage plays its clip at another rate.")
    if not spawn["blueprint"] or not spawn["socket"]:
        raise ValueError("The spawn notify names no readable blueprint and socket.")
    start, end = spawn["start"], spawn["end"]
    if start is None or end is None:
        raise ValueError("The spawn notify is not timed in absolute seconds.")
    # Cooked rows omit a setting equal to its class default. The game's notifies only ever store
    # EndNotifyDestroy as true, so a bool's omitted default is false; SpanLife is only ever stored
    # non-zero, so an omitted one is the zero-initialized native default.
    life, destroy = spawn["span_life"], spawn["end_destroy"] is True
    life = 0.0 if life is None else life
    if type(life) not in (int, float) or not np.isfinite(life) or life < 0:
        raise ValueError("The prop's life span is malformed.")
    # Unreal: a life span of 0 means the actor is never destroyed by age.
    expires = start + life if life > 0 else None
    ends = [duration]
    if destroy:
        ends.append(end)
    elif expires is None:
        raise ValueError("The prop is not destroyed when its notify ends, so its lifetime is unreadable.")
    if expires is not None:
        ends.append(expires)
    end = min(ends)
    if end - start <= TOLERANCE:
        raise ValueError("The spawn window is empty.")
    return start, end


def _materials(native, exports, parts, overrides):
    """The prop mesh's per-part material packages with the Blueprint's overrides applied.

    ``parts`` are ``mesh_parts`` results in the order of the native mesh's sections that have triangles;
    each section's material slot comes from the exported mesh's section with the same first index."""
    meshes = [row for row in exports if isinstance(row, dict) and row.get("Type") in ("SkeletalMesh", "StaticMesh")]
    mesh = meshes[0] if len(meshes) == 1 else {}
    # A skeletal mesh lists its sections under LODModels (BaseIndex), a static one under RenderData (FirstIndex).
    lods = mesh.get("LODModels") or (mesh.get("RenderData") or {}).get("LODs")
    sections = lods[0].get("Sections") if isinstance(lods, list) and lods and isinstance(lods[0], dict) else None
    slots = {section.get("BaseIndex", section.get("FirstIndex")): section.get("MaterialIndex")
             for section in sections or [] if isinstance(section, dict)}
    firsts = [first for first, count in native["sections"] if count]
    if len(firsts) != len(parts):
        return list(parts)
    result = []
    for first, (material, geometry) in zip(firsts, parts):
        slot = slots.get(first)
        replacement = overrides[slot] if type(slot) is int and 0 <= slot < len(overrides) else ""
        result.append((replacement or material, geometry))
    return result


def static_parts(client, package, world):
    """(native mesh, exports, [(material, geometry)]) of every material section of a static prop mesh."""
    mesh = read_mesh(client.export("mesh", package, client.work / "props", "ueformat")[0], normals=True, static=True)
    exports = document(client.export("json", package, client.work / "prop-metadata")[0])
    rows = [row for row in exports if isinstance(row, dict) and row.get("Type") == "StaticMesh"] if isinstance(exports, list) else []
    properties = rows[0].get("Properties") if len(rows) == 1 and isinstance(rows[0].get("Properties"), dict) else {}
    materials = properties.get("StaticMaterials") if isinstance(properties.get("StaticMaterials"), list) else []
    slots = {}
    for section in (((rows[0].get("RenderData") or {}).get("LODs") or [{}])[0].get("Sections") or []) if rows else []:
        material = materials[section.get("MaterialIndex")] if type(section.get("MaterialIndex")) is int and 0 <= section["MaterialIndex"] < len(materials) else None
        interface = material.get("MaterialInterface") if isinstance(material, dict) else None
        slots[section.get("FirstIndex")] = package_name(interface.get("ObjectPath")) if isinstance(interface, dict) else ""
    return mesh, exports, [(slots.get(first), _geometry(mesh, first, count, world)) for first, count in mesh["sections"] if count]


def _attach_textures(client, library, props, cancel):
    """Give each written (entry, material) its ``BaseColor`` as the diffuse role, or a ``texture_error``."""
    state = preview_state(client, "props", cancel)
    for entry, material in props:
        try:
            if not material:
                raise ValueError("The prop material is unavailable.")
            base = state.reader.facts(material)["params"].get(DIFFUSE_PARAMETER)
            if not base:
                raise ValueError(f"The prop material has no {DIFFUSE_PARAMETER} texture.")
            info = state.texture(base)
            data = texture_dds(info, info["srgb"])
            digest = hashlib.sha256(data).hexdigest()
            file = f"Props/{digest[:32]}.dds"
            (library / file).write_bytes(data)
            entry["textures"] = dict(diffuse=dict(file=file, sha256=digest))
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, OSError) as error:
            entry["texture_error"] = str(error) if isinstance(error, ValueError) else "The prop texture could not be read."


def extract(client, rig, skeleton, clip_spawns, library, cancel, weapon=None):
    """Write the props the clips' spawn notifies show under ``library/Props``; returns (entries, skipped).

    ``clip_spawns`` maps each clip id to (clip seconds, spawn facts from ``pipeline.spawn_notifies``,
    montage ones scaled to clip seconds with their ``rate``). ``weapon`` is ``(clip_weapon, unmapped)``: the
    clips' weapon notify facts and the montages whose weapon notifies map to no clip (see ``weapon_spawns``)."""
    names = [bone["name"] for bone in rig["bones"]]
    worlds = rest_worlds(rig["bones"], affine=True)
    poses = ClipPoses(library, rig)
    writer, skipped, cache = Writer(library), {}, {}
    sockets = None
    # Track sets per prop: one mesh at one placement with one track layout is one prop for every clip it plays in.
    instances = {}

    def place(mesh, parts, bone, anchor, bone_count, extra, sets, unverified):
        key = (mesh, bone, np.asarray(anchor, dtype=float).tobytes(), json.dumps([material for material, _geometry in parts], sort_keys=True, default=str), bone_count,
               json.dumps(extra, sort_keys=True))
        group = instances.setdefault(key, dict(mesh=mesh, parts=parts, bone=bone, bone_count=bone_count, extra=extra, sets=[], unverified=[]))
        for tracks in sets:
            # Each instance plays at most one window per clip: a set joins the first instance with none of its clips.
            number = next((number for number, held in enumerate(group["sets"]) if not held.keys() & tracks.keys()), None)
            if number is None:
                number = len(group["sets"])
                group["sets"].append({})
                group["unverified"].append(set())
            group["sets"][number].update(tracks)
            # Settings to report are those of the notifies this very prop plays for.
            group["unverified"][number].update(name for clip in tracks for name in unverified.get(clip, ()))

    def skip(source, clip, reason):
        skipped.setdefault((source, reason), set()).add(clip)

    if weapon and weapon[0]:
        held, refused = weapon_spawns(client, skeleton.rsplit("/", 1)[0], weapon[0], weapon[1], cache, cancel)
        clip_spawns = {clip: (duration, list(spawns) + held.get(clip, [])) for clip, (duration, spawns) in clip_spawns.items()}
        for source, clip, reason in refused:
            skip(source, clip, reason)

    # One resolved use per spawn: everything but the animation bake.
    plans = {}
    count = 0
    for clip, (duration, spawns) in sorted(clip_spawns.items()):
        for spawn in spawns:
            check_cancelled(cancel)
            count += 1
            source = spawn["blueprint"] or spawn.get("source", clip)
            if count > MAX_USES:
                skip(source, clip, "Too many spawn notifies.")
                continue
            try:
                start, end = _window(spawn, duration)
                if sockets is None:
                    sockets = socket_table(client, skeleton, cache, cancel)
                bone, local = resolve_socket(spawn["socket"], sockets, names)
                anchor = worlds[bone] @ local @ offset_matrix(spawn["offset"])
                attached, loose = bone, None
                if spawn.get("attach") is False:
                    # Not attached: the actor is placed once at the socket's pose at spawn and stays in the world. While
                    # the socket holds still for the window that is the attached prop; else the prop is placed for this
                    # clip alone, at the socket's clip pose at spawn, without a socket.
                    world, still = poses.socket(clip, bone, start, end)
                    if not still:
                        # Each spawn time is its own placement.
                        attached, loose = None, (clip, start)
                        anchor = world @ local @ offset_matrix(spawn["offset"])
                # A weapon piece brings its own component; any other spawn reads its Blueprint's one component.
                part = spawn.get("part") or blueprint(client, spawn["blueprint"], cache, cancel)
                key = (spawn["blueprint"], attached, loose, json.dumps(spawn["offset"], sort_keys=True), spawn["tag"], spawn["montage"],
                       spawn["section"], spawn.get("mesh"), json.dumps(spawn.get("pose")))
                plan = plans.setdefault(key, dict(spawn=spawn, bone=attached, anchor=anchor, part=part, windows={}, unverified={}))
                plan["unverified"].setdefault(clip, set()).update(spawn.get("unverified") or [])
                windows = plan["windows"].setdefault(clip, [])
                # A clip's notify and its montage's notify for one spawn agree on their window: one prop.
                if not any(abs(start - other) <= AGREEMENT and abs(end - stop) <= AGREEMENT for other, stop in windows):
                    windows.append((start, end))
            except ExtractionCancelled:
                raise
            except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
                skip(source, clip, str(error) if isinstance(error, ValueError) else "The spawn notify could not be resolved.")

    for plan in plans.values():
        check_cancelled(cancel)
        spawn, bone, anchor, part = plan["spawn"], plan["bone"], plan["anchor"], plan["part"]
        clips = sorted(plan["windows"])
        try:
            native, exports, parts = (static_parts if part["static"] else mesh_parts)(client, part["mesh"], anchor)
            if not 0 < len(native["bones"]) <= MAX_PROP_BONES:
                raise ValueError("The prop skeleton is unsupported.")
            parts = _materials(native, exports, parts, part["overrides"])
            # A static mesh has nothing to play: it stays at its socket.
            pose = spawn.get("pose")
            animation = (None if part["static"] or pose == "rest" else pose[1:] if pose
                         else _animation(client, spawn, part, skeleton_of(exports), len(native["bones"]), cache, cancel))
            if animation is not None and not pose and rest_only(client, animation[0], native["bones"]):
                # The sequence holds the mesh as built: a still prop, even when its Skeleton's reference pose differs.
                animation = None
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
            reason = str(error) if isinstance(error, ValueError) else "The prop could not be read."
            for clip in clips:
                skip(part["mesh"], clip, reason)
            continue
        if animation is None:
            # Still prop: the n-th window of each clip is the n-th instance.
            place(part["mesh"], parts, bone, anchor, len(native["bones"]), {},
                  _still_sets(writer, len(native["bones"]), {clip: sorted(plan["windows"][clip]) for clip in clips}), plan["unverified"])
            continue
        sequence, covers = animation
        try:
            items = sequence_items(client, {sequence}, cancel)
            if sequence not in items:
                raise ValueError("The prop animation is unreadable.")
            if differs(items[sequence], skeleton_of(exports)):
                raise ValueError("The prop animation is for another skeleton.")
            frames, binary, length = prepare(client, sequence, items[sequence], native["bones"], {})
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
            reason = str(error) if isinstance(error, ValueError) else "The prop animation could not be converted."
            for clip in clips:
                skip(sequence, clip, reason)
            continue
        reach = min(covers, length) + TOLERANCE
        for clip in clips:
            ordered = sorted(plan["windows"][clip])
            if any(end - start > reach for start, end in ordered):
                skip(sequence, clip, "The prop animation ends before the prop does.")
        placed = {clip: sorted(plan["windows"][clip]) for clip in clips
                  if all(end - start <= reach for start, end in plan["windows"][clip])}
        spaces = {False: {}, True: {}}
        try:
            local = np.linalg.inv(worlds[bone]) @ anchor if bone is not None else None
        except ValueError:
            for clip in placed:
                skip(sequence, clip, "The prop's socket transform is not invertible.")
            continue
        for clip, windows in placed.items():
            matches = [in_space(poses, clip, bone, frames, binary, native["bones"], start, end, length, local)
                       if bone is not None else False for start, end in windows]
            if any(matches) and not all(matches):
                skip(sequence, clip, "The prop's attachment space differs between spawn windows.")
                continue
            spaces[all(matches)][clip] = windows
        for component, windows_by_clip in spaces.items():
            if not windows_by_clip:
                continue
            try:
                placement = np.eye(4) if component else anchor
                placed_parts = parts
                if component:
                    # Character-space tracks already contain the socket motion.
                    # Bake geometry at the origin and omit the playback socket.
                    _, _, placed_parts = mesh_parts(client, part["mesh"], placement)
                    placed_parts = _materials(native, exports, placed_parts, part["overrides"])
                entries, failures, extra = write_tracks(writer, {sequence: (frames, binary, length, None)},
                                                       native["bones"], placement, component=component)
                if sequence in failures:
                    raise ValueError(failures[sequence])
                entry = entries[sequence]
                # The n-th window of each clip is the n-th instance of the prop.
                place(part["mesh"], placed_parts, None if component else bone, placement, len(native["bones"]), extra,
                      [{clip: dict(entry, start=windows[number][0], end=windows[number][1])
                        for clip, windows in windows_by_clip.items() if number < len(windows)}
                       for number in range(max(map(len, windows_by_clip.values()), default=0))], plan["unverified"])
            except ExtractionCancelled:
                raise
            except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
                for clip in windows_by_clip:
                    skip(sequence, clip, str(error) if isinstance(error, ValueError) else "The prop animation could not be baked.")
    for group in instances.values():
        for tracks, unverified in zip(group["sets"], group["unverified"], strict=True):
            writer.add(group["mesh"], group["parts"], socket=group["bone"], bone_count=group["bone_count"], tracks=tracks, **group["extra"],
                       **({"unverified_settings": sorted(unverified)} if unverified else {}))
    if writer.materials:
        _attach_textures(client, library, writer.materials, cancel)
    for (source, reason), clips in sorted(skipped.items()):
        writer.skipped.append(dict(kind="spawn", source=source, clips=sorted(clips), reason=reason))
    return writer.entries, writer.skipped


def differs(item, skeleton):
    """Whether a sequence's declared skeleton differs from the mesh's."""
    declared = package_name(((item.get("Properties") or {}).get("Skeleton") or {}).get("ObjectPath"))
    return not skeleton or declared != skeleton


def in_space(poses, clip, bone, frames, binary, bones, start, end, duration, local):
    """Whether aligned prop samples already contain the socket and spawn offset motion."""
    try:
        samples, sockets = poses.socket_samples(clip, bone, start, end, frames, duration)
        data = np.frombuffer(binary, "<f4").reshape(frames, len(bones), 10)[samples].tobytes()
        return in_component_space(data, len(samples), bones, sockets @ local)
    except (ValueError, KeyError, TypeError, IndexError):
        return False


def rest_only(client, sequence, bones):
    """Whether every key of a prop sequence equals the prop mesh's own rest pose, so it moves nothing.

    Unreal applies a sequence's keys as absolute bone locals (scale included), so a sequence that keys
    each bone at the mesh's rest leaves the mesh as built, whatever reference pose its Skeleton keeps.
    An unexported sequence or a bone the mesh lacks is not proven still."""
    directory = client.work / "prop-animations"
    file = exported_file(client.batch("anim", [sequence], directory, "psa").get(sequence), directory, ".psa")
    if file is None:
        return False
    return keys_hold_pose(read_limited(file, MAX_ANIMATION_BYTES, "Native animation"), bones)


def _animation(client, spawn, part, skeleton, bones, cache, cancel):
    """None for a still prop, else (sequence package, seconds the animation covers); a ValueError says why not.

    The notify's own ``MontageToPlay`` wins; else the Blueprint's montage for the notify's tag when it is on the
    mesh's skeleton (a montage for another skeleton cannot play); else the component's single-node sequence
    (Unreal ignores the animation Blueprint in that mode); else the animation Blueprint's one sequence."""
    chosen, keyed = spawn["montage"], part["montages"]
    if not chosen and isinstance(spawn["tag"], str):
        chosen = keyed.get(spawn["tag"], "")
    unselected = [package for package in keyed.values() if package and package != chosen][:MAX_MONTAGES]
    for package in unselected:
        if montage_play_or_none(client, package, skeleton, cache, cancel):
            raise ValueError("The blueprint lists a montage for the prop's skeleton that the notify does not select.")
    if chosen:
        played = montage_play(client, chosen, skeleton, spawn["section"], cache, cancel)
        if played is not None:
            return played
        if spawn["montage"]:
            raise ValueError("The notify's montage is for another skeleton.")
    single = part.get("single_node")
    if single is not None:
        # Single-node mode plays AnimToPlay from the spawn and ignores the animation Blueprint.
        if single:
            return single, float("inf")
    elif part["anim_class"]:
        sequence = single_sequence(client, part["anim_class"], cache, cancel)
        return sequence, float("inf")
    if bones == 1:
        return None
    raise ValueError("The prop has several bones but no readable animation.")


def montage_play_or_none(client, package, skeleton, cache, cancel):
    """Whether a montage is for ``skeleton`` (unreadable ones count as not)."""
    rows = _rows(client, package, cache, cancel)
    found = [row for row in rows or [] if isinstance(row, dict) and row.get("Type") == "AnimMontage"]
    return len(found) == 1 and package_name((_properties(found[0]).get("Skeleton") or {}).get("ObjectPath")) == skeleton
