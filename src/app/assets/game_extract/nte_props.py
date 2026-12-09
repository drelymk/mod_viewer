"""Neverness To Everness props a clip's spawn notify puts on a socket.

A clip (or a montage that plays one clip as it is) can carry a ``BP_SpawnClientActorNS_C``
notify state: it spawns a Blueprint on a socket of the character for the notify's window and
destroys it when the notify ends. Everything is read from the game data:

- Window: the notify's trigger and end times. A prop is exported only when the notify is timed in
  absolute seconds and ``EndNotifyDestroy`` is on, and a ``SpanLife`` shorter than the notify (which
  may cut the prop earlier) is refused rather than guessed.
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

from app.assets.animations import MAX_PROP_BONES
from . import wuwa_effect_settings as transforms
from .native import read_mesh
from .nte_assets import _State
from .pipeline import document, package_name, rest_worlds
from .runtime import ExtractionCancelled, check_cancelled, list_packages
from .wuwa_blueprint_props import _identity, _still_sets, in_component_space, prepare, sequence_items, skeleton_of, write_tracks
from .wuwa_effect_props import ClipPoses
from .wuwa_props import Writer, _dds, _geometry, mesh_parts

MAX_USES = 512
MAX_BLUEPRINT_DEPTH = 4
MAX_MONTAGES = 8
WEAPON_FOLDER = "Client/Content/Blueprints/Weapon/Player/"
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
        parents = {package_name(row["SuperStruct"].get("ObjectPath")) for row in rows
                   if isinstance(row, dict) and row.get("Type") == "BlueprintGeneratedClass"
                   and isinstance(row.get("SuperStruct"), dict)}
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


def blueprint(client, package, cache, cancel):
    """``{mesh, static, anim_class, overrides, montages, tags, sockets, equippable}`` of a spawn Blueprint; a ValueError says why not.

    The Blueprint (with its ancestors) must declare exactly one skeletal- or static-mesh component, attached to
    the default scene root, without a relative offset, visible by default. ``montages`` maps the
    Blueprint's ``WeaponSkillMontageMap`` keys to montage packages; ``tags`` are its mesh component's tags,
    ``sockets`` its ``ParentSocketMap`` and ``equippable`` whether it has an ``UnEquipSocketMap``."""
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
    if len(nodes) != 1:
        raise ValueError("The prop blueprint does not have exactly one mesh component.")
    variable, node = next(iter(nodes.items()))
    template = templates.get(variable)
    parent = node.get("ParentComponentOrVariableName")
    if template is None or parent not in (None, "DefaultSceneRoot") or not _identity(template) or not _identity(roots.get(parent or "", {})):
        raise ValueError("The prop component has its own offset or an unsupported parent.")
    if template.get("bVisible") is False or template.get("bHiddenInGame") is True:
        raise ValueError("The prop component is hidden by default.")
    static = "StaticMeshComponent" in str(node["ComponentClass"].get("ObjectName", ""))
    mesh = template.get("StaticMesh" if static else "SkeletalMesh")
    mesh = package_name(mesh.get("ObjectPath")) if isinstance(mesh, dict) else ""
    if not mesh:
        raise ValueError("The prop component names no readable mesh.")
    anim = template.get("AnimClass")
    anim = package_name(anim.get("ObjectPath")) if isinstance(anim, dict) else ""
    overrides = [package_name(item.get("ObjectPath")) if isinstance(item, dict) else "" for item in template.get("OverrideMaterials") or []]
    keyed = {key: package_name(value.get("ObjectPath")) for key, value in _name_map(montages).items() if isinstance(value, dict)}
    tags = template.get("ComponentTags")
    return dict(mesh=mesh, static=static, anim_class=anim, overrides=overrides, montages=keyed,
                tags=[tag for tag in tags if isinstance(tag, str)] if isinstance(tags, list) else [],
                sockets=_name_map(sockets), equippable=bool(_name_map(unequip)))


def weapon_package(character):
    """The equipped weapon Blueprint package named after a character folder ``<number>_<name>``, or ""."""
    name = re.match(r"\d+_([A-Za-z0-9]+)", character.rsplit("/", 1)[-1])
    return f"{WEAPON_FOLDER}Weapon_Player_{name.group(1).capitalize()}" if name else ""


def equipped_weapon(client, character, cache, cancel):
    """``{blueprint, tag, socket, mesh, montage}`` of the character's equipped weapon, or a ValueError saying why not.

    The Blueprint is ``Weapon_Player_<Name>`` for a character folder ``<number>_<name>``. It must be an
    equippable weapon (it has an ``UnEquipSocketMap``) whose one mesh component's tag is in its
    ``ParentSocketMap``; that entry is the socket the weapon is held on. The mesh is the Blueprint's own when
    it lies in the character's folder, else the character folder's one weapon mesh on the skeleton the
    Blueprint's animation Blueprint targets."""
    package = weapon_package(character)
    if not package:
        raise ValueError("The character folder names no weapon blueprint.")
    part = blueprint(client, package, cache, cancel)
    tags = [tag for tag in part["tags"] if tag in part["sockets"]]
    if not part["equippable"] or len(tags) != 1 or not part["sockets"][tags[0]]:
        raise ValueError("The weapon blueprint is not an equippable weapon held on one socket.")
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
        mesh = meshes[0]
    return dict(blueprint=package, tag=tags[0], socket=part["sockets"][tags[0]], mesh=mesh, montage=part["montages"].get(tags[0], ""))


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

    Only a clip with a weapon notify for the weapon's tag (or for every weapon) shows it; nothing else says
    the weapon is drawn. Then it is held for the whole clip except where such a notify hides it (every window of
    ``bHideWeapon``, or of a hidden-map entry for the weapon's tag). A notify that plays a weapon montage
    section animates the weapon for the section's length (at most its window); the rest is the weapon at rest
    on its socket. A clip with a weapon notify that is unreadable, untimed, has settings this reader does not
    know, or plays a section that cannot be proven is left without the weapon."""
    skipped, spawns = [], {}
    package = weapon_package(character) or character
    try:
        weapon = equipped_weapon(client, character, cache, cancel)
    except ExtractionCancelled:
        raise
    except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
        reason = str(error) if isinstance(error, ValueError) else "The weapon could not be read."
        return {}, [(package, clip, reason) for clip in sorted(clip_weapon)]
    # A montage that plays several clips, or one among others, times the weapon in montage seconds; the
    # windows cannot be placed on a clip, so those clips get no weapon rather than a wrong one.
    blocked = {}
    for source, clips in unmapped:
        for clip in clips:
            blocked.setdefault(clip, source)
    base = dict(unreadable=False, extra=[], blueprint=weapon["blueprint"], socket=weapon["socket"], offset=None, tag=None, montage="",
                section=None, end_destroy=True, span_life=None, mesh=weapon["mesh"])
    skipped += [(source, clip, "A montage with weapon notifies plays this clip among others, so its windows cannot be placed.")
                for clip, source in sorted(blocked.items())]
    for clip, (duration, facts) in sorted(clip_weapon.items()):
        check_cancelled(cancel)
        if clip in blocked:
            continue
        hides, plays, reason = [], [], ""
        for fact in facts:
            if fact["unreadable"] or fact["extra"] or fact["start"] is None or fact["end"] is None:
                reason = "A weapon notify is unreadable, untimed or has settings extraction cannot reproduce."
                break
            window = (fact["start"], min(fact["end"], duration))
            if "*" in fact["hides"] or weapon["tag"] in fact["hides"]:
                hides.append(window)
            if fact["plays"] and fact["plays"][0] == weapon["tag"] and window[1] - window[0] > TOLERANCE:
                if fact.get("rate", 1.0) != 1.0:
                    reason = "The weapon montage plays at another rate than its clip."
                    break
                try:
                    if not weapon["montage"]:
                        raise ValueError("The weapon blueprint names no montage for its tag.")
                    sequence, length = montage_section(client, weapon["montage"], fact["plays"][1], cache, cancel)
                except ExtractionCancelled:
                    raise
                except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
                    reason = str(error) if isinstance(error, ValueError) else "The weapon montage could not be read."
                    break
                plays.append((window[0], min(window[1], window[0] + length, duration), sequence, length))
        if reason:
            skipped.append((weapon["blueprint"], clip, reason))
            continue
        if not hides and not plays:
            continue
        hides = sorted(set(hides))
        # A clip's own notify and its montage's for one play agree within AGREEMENT: one animated window.
        animated = []
        for start, end, sequence, length in sorted(plays):
            if not any(sequence == other and abs(start - low) <= AGREEMENT and abs(end - high) <= AGREEMENT for low, high, other, _length in animated):
                animated.append((start, end, sequence, length))
        rest = _cut(_cut([(0.0, duration)], hides), [(start, end) for start, end, _sequence, _length in animated])
        found = [dict(base, start=start, end=end, pose="rest") for start, end in rest]
        for start, end, sequence, length in animated:
            found += [dict(base, start=low, end=high, pose=("sequence", sequence, length)) for low, high in _cut([(start, end)], hides)]
        if found:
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
    if spawn["extra"]:
        raise ValueError("The spawn notify has settings extraction cannot reproduce: " + ", ".join(spawn["extra"]) + ".")
    if spawn.get("rate", 1.0) != 1.0:
        raise ValueError("The montage plays its clip at another rate.")
    if not spawn["blueprint"] or not spawn["socket"]:
        raise ValueError("The spawn notify names no readable blueprint and socket.")
    start, end = spawn["start"], spawn["end"]
    if start is None or end is None:
        raise ValueError("The spawn notify is not timed in absolute seconds.")
    if spawn["end_destroy"] is not True:
        raise ValueError("The prop is not destroyed when its notify ends, so its lifetime is unreadable.")
    end = min(end, duration)
    if end - start <= TOLERANCE:
        raise ValueError("The spawn window is empty.")
    life = spawn["span_life"]
    if life is not None and (type(life) not in (int, float) or life < end - start - TOLERANCE):
        raise ValueError("The prop's life span ends before its notify does.")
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
    state = _State(client, "props", cancel)
    for entry, material in props:
        try:
            if not material:
                raise ValueError("The prop material is unavailable.")
            base = state.material(material)["params"].get("BaseColor")
            if not base:
                raise ValueError("The prop material has no BaseColor texture.")
            info = state.texture(base)
            data = _dds(info, info["srgb"])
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
                part = blueprint(client, spawn["blueprint"], cache, cancel)
                if spawn.get("mesh"):
                    # The held weapon's mesh is the character's own; the Blueprint's overrides belong to its own mesh.
                    part = dict(part, mesh=spawn["mesh"], overrides=[])
                key = (spawn["blueprint"], bone, json.dumps(spawn["offset"], sort_keys=True), spawn["tag"], spawn["montage"], spawn["section"],
                       spawn.get("mesh"), json.dumps(spawn.get("pose")))
                windows = plans.setdefault(key, dict(spawn=spawn, bone=bone, anchor=anchor, part=part, windows={}))["windows"].setdefault(clip, [])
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
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
            reason = str(error) if isinstance(error, ValueError) else "The prop could not be read."
            for clip in clips:
                skip(part["mesh"], clip, reason)
            continue
        if animation is None:
            # Still prop: the n-th window of each clip is the n-th instance.
            for tracks in _still_sets(writer, len(native["bones"]), {clip: sorted(plan["windows"][clip]) for clip in clips}):
                writer.add(part["mesh"], parts, socket=bone, bone_count=len(native["bones"]), tracks=tracks)
            continue
        sequence, covers = animation
        try:
            items = sequence_items(client, {sequence}, cancel)
            if sequence not in items:
                raise ValueError("The prop animation is unreadable.")
            if differs(items[sequence], skeleton_of(exports)):
                raise ValueError("The prop animation is for another skeleton.")
            frames, binary, length = prepare(client, sequence, items[sequence], native["bones"], {})
            if any(in_space(poses, clip, bone, frames, binary, native["bones"], plan["windows"][clip]) for clip in clips):
                raise ValueError("The prop animation is authored in the character's space, which the socket would apply twice.")
            entries, failures, extra = write_tracks(writer, {sequence: (frames, binary, length, None)}, native["bones"], anchor)
            if sequence in failures:
                raise ValueError(failures[sequence])
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
            reason = str(error) if isinstance(error, ValueError) else "The prop animation could not be converted."
            for clip in clips:
                skip(sequence, clip, reason)
            continue
        entry, reach = entries[sequence], min(covers, length) + TOLERANCE
        for clip in clips:
            ordered = sorted(plan["windows"][clip])
            if any(end - start > reach for start, end in ordered):
                skip(sequence, clip, "The prop animation ends before the prop does.")
        placed = {clip: sorted(plan["windows"][clip]) for clip in clips
                  if all(end - start <= reach for start, end in plan["windows"][clip])}
        # The n-th window of each clip is the n-th instance of the prop.
        for number in range(max(map(len, placed.values()), default=0)):
            tracks = {clip: dict(entry, start=windows[number][0], end=windows[number][1])
                      for clip, windows in placed.items() if number < len(windows)}
            writer.add(part["mesh"], parts, socket=bone, bone_count=len(native["bones"]), tracks=tracks, **extra)
    if writer.materials:
        _attach_textures(client, library, writer.materials, cancel)
    for (source, reason), clips in sorted(skipped.items()):
        writer.skipped.append(dict(kind="spawn", source=source, clips=sorted(clips), reason=reason))
    return writer.entries, writer.skipped


def differs(item, skeleton):
    """Whether a sequence's declared skeleton differs from the mesh's."""
    declared = package_name(((item.get("Properties") or {}).get("Skeleton") or {}).get("ObjectPath"))
    return not skeleton or declared != skeleton


def in_space(poses, clip, bone, frames, binary, bones, windows):
    """Whether the animation is authored in the character's space on the socket in this clip."""
    try:
        return in_component_space(binary, frames, bones, poses.socket_from(clip, bone, min(start for start, _end in windows)))
    except (ValueError, KeyError, TypeError, IndexError):
        return False


def _animation(client, spawn, part, skeleton, bones, cache, cancel):
    """None for a still prop, else (sequence package, seconds the animation covers); a ValueError says why not.

    The notify's own ``MontageToPlay`` wins; else the Blueprint's montage for the notify's tag when it is on the
    mesh's skeleton (a montage for another skeleton cannot play); else the animation Blueprint's one sequence."""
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
    if part["anim_class"]:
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
