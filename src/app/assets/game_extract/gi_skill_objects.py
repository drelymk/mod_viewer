"""Genshin skill objects paired with the character's clips by name.

Skill objects (``SkillObj_<token>_<object>_ModelAvatar``, where the token is the last
part of the character family's name) are separate models with their own skeleton and
clips; gameplay configuration the viewer cannot read spawns and times them. Nothing in
the game data the viewer reads ties them to the character, so they are paired by name:

- Every name pairs through one rule (:func:`_partner`), comparing words (letter and number runs,
  ignoring case, separators and a ``Bone`` marker) with the suffix of a character clip no other clip
  shares (the name after ``_<token>_``). The first of these that any name meets decides, and it must
  find one clip: the same words; the clip's words and then more naming a part of it (``Show02_Doll``,
  ``Show01_Weapon``; the clip with the most words wins); the clip's action word first with the name's
  words in order inside the clip's; and, for plain effect clips of shared objects only, a clip ending
  with the name's words, numbers aside. Each kind of pair below adds its own length rule.
- An object clip ``Ani_SkillObj_<token>_<object>_<suffix>`` pairs by the first two words rules and then
  needs its clip's length. A clip named for no object (``Ani_SkillObj_<token>_Show02_Doll``) belongs to
  the one object whose skeleton holds every Transform it animates, its whole name after the token being
  its suffix, as a controller named for no object does. An object's clips and runs claiming one
  character clip compete by rule: the closest name wins, and claims tied at a rule pair with nothing
  unless an object clip is named exactly for it.
- An object's own controller plays runs: from each plain state, the states it reaches without
  gameplay input (each state's only exit-time transition without conditions). A run is named
  by its first state, by the controller's name after the object's plus that state, by its
  first clip's name after the object's, by the label of each effect prefab whose Animator plays
  the controller (``Eff_<family>_Show02``) and, from the controller's entry state, by the
  controller's name alone (``…_Chess_Show_01`` plays ``Take 001``). It pairs with the one
  character clip whose length it fills (ending up to one 60 Hz frame early and holding its
  last pose) by the first three words rules, or one it ends before when the name is the clip's or a
  part of it. A run starting at a state another state hands over to on its own is a later step of
  that run and is never the part a qualifying name describes. It plays with the controller's timing and
  crossfades; its clips then pair only through it. Short generic states (``BS``, ``Loop``)
  or unrelated names pair through nothing else, as length alone is often coincidental.
- A run no single clip fits may play through a character sequence's leading steps (one state
  of the object for ``ElementalBurst``, two more for ``ElementalBurst_AS``): every step must end
  where a state of the run hands over or the run ends (within one frame), the run must fill the
  last step, and a name must relate to the first step's clip either way round. Each step's clip
  then shows the part of the run it plays; several such sequences leave the run unpaired.
- Placement comes from the game's effect prefabs that hold the object's Animator (by its
  Avatar or, for generic rigs without one, by playing one of the object's controllers): the
  prefab root's Follow component (``MoleMole.MonoEffectPluginFollow``) names the character
  point it follows, empty for the character itself, and the prefab's own transforms place
  the object below that root. Prefabs whose Animator plays the pair's own controller decide
  first; otherwise prefabs that agree decide, or else the most specific one whose label
  begins the pair's name (``Eff_<family>_<label>[_<object>][_SkillObj]``, ``Show_01``
  naming ``Show_01_BS``) or else the generic ``Eff_<family>_<object>``; prefabs that still
  disagree leave the clip skipped. A point is the character bone with that name or, outside
  the Avatar, the character clip's own ``Root/<point>`` track (``Root`` itself identity unless
  the clip animates it); the mount follows the point's position and rotation, not its scale.
  An object no Follow prefab holds keeps the character's origin, facing the same way. The
  object clip's own curves place it from there.
- The object must not move by root motion, as the character's clips play in place.
- Effect props are the same for static models: an effect prefab of the family (``Eff_<family>_<label>``)
  whose Follow component names a character point and whose generic-rig Animator (on the prefab root or
  below it) plays a controller over meshes with no skin. The prefab itself is the evidence: its nodes
  are the object's skeleton (rest from the prefab's transforms, a node authored at scale 0 binds at
  scale 1, as clips grow it), each mesh is rigid to its node, the Animator's controller (or legacy
  Animation) gives the runs, and a run pairs by the first two words rules through a state's or clip's
  name, or the prefab's label when it plays one run (``Show01_WeaponL``), and may end before the clip,
  holding its last pose. A run none of those pairs, whose every name carries no number (``Show_Book``), plays
  with every numbered variant of the action its name begins with (``Show_01``, ``Show_02``), cut where a
  variant ends (an assumption: the game gives such an effect one name for all of them). Meshes must be proven visible by default or switched on by the prefab's clip.

Geometry keeps the object's own skin (its Avatar's bones, at most 256), placed in asset
space through the rig root; each pair is baked per converted clip into a ``prop-track-v2``
affine track shown for the whole clip, keeping the scale curves objects use to grow in or
shrink away. Textures use the character's learned material slots, routed through the
object's own renderers.
"""

from collections import Counter
from functools import partial
import re
from typing import NamedTuple
import zlib

import numpy as np

from app.assets.animations import MAX_PROP_BONES, MAX_PROP_VERTICES, PROP_AFFINE_TRACK_LAYOUT, read_clip
from . import gi_animation, gi_index, gi_props, legacy_clip, unity_index, unity_prop_textures, unity_props
from .animator_sequences import _fade, _playable
from .pipeline import rest_worlds
from .runtime import ExtractionCancelled, check_cancelled, clear_samples
from .wuwa_blueprint_props import poses
from .wuwa_props import Writer
from .unity_animation import dimension, sample_channels
from .unity_native import mesh_placement

MAX_OBJECTS = 16
MAX_OBJECT_CLIPS = 256
DURATION_TOLERANCE = 1e-3
# A chained run may end up to one 60 Hz frame before its character clip and hold its last pose.
RUN_FRAME = 1 / 60
# Unity's ``WrapMode.Loop``, as a legacy clip records it.
LOOP_WRAP = 2
# A plain effect clip is authored in character space or relative to a mount point nothing defines;
# only the first sits near the character's hands (the points that hold such an object) for most of
# the clip, within this distance.
HELD_RANGE = 0.5
HAND_POINTS = ("WeaponL", "WeaponR")
# Unity's Animator motion curves (MotionT xyz, MotionQ xyzw); the RootT/RootQ curves after
# them repeat the root bone, whose own Transform curves are used instead.
MOTION_ATTRIBUTES = range(7)
# Character points outside the Avatar live under this child of the character's root.
POINT_ROOT = "Root"
# Show points no character prefab or clip defines (Keqing's ``ShowR``, Citlali's ``HandItemL``) are
# mounted on the hand point beside them (the hand's catalyst point or weapon bone), an assumption:
# the game's own fallback is not readable.
POINT_ALIASES = {"ShowR": "CatalystR", "ShowL": "CatalystL", "HandItemR": "WeaponR", "HandItemL": "WeaponL",
                 "WeaponR2": "WeaponR"}
# The mount keeps the point's rotation; a point scaled this close to nothing has none.
MIN_POINT_SCALE = 1e-6
# A ``Bone`` marker (with its number) in clip and prefab names distinguishes nothing.
BONE_MARKER = re.compile(r"_?bone(?:_?\d+)?")


class State(NamedTuple):
    """One state of a run, in run seconds: where it starts, the clip time it enters at, the
    crossfade into it, its clip's length and whether it loops."""
    start: float
    offset: float
    fade: float
    length: float
    loop: bool


def _hash(path):
    return zlib.crc32(path.encode("utf-8"))


def _tokens(name):
    """A clip or prefab label's letter and number runs, case-folded, without a ``Bone`` marker
    (``Show02``, ``Show_02`` and ``Show_02_Bone_01`` all give show, 02)."""
    return re.findall(r"[a-z]+|\d+", BONE_MARKER.sub("", name.casefold()))


def _owner(rest, things):
    """The object whose name begins ``rest`` (the longest), or None."""
    owners = [thing for thing in things if rest == thing or rest.startswith(thing + "_")]
    return max(owners, key=len) if owners else None


def _skeleton_owner(paths, skeletons):
    """The one object whose skeleton (bone path hashes or paths) holds every one of ``paths``, or None."""
    owners = [thing for thing, held in skeletons.items() if paths and set(paths) <= held]
    return owners[0] if len(owners) == 1 else None


def _suffixes(token, body_clips):
    """(partners, characters) of the character clips whose suffix (the name after ``_<token>_``) no
    other clip shares: ``characters`` maps each one's ``id`` to (its suffix, the suffix's tokens)."""
    marker = f"_{token}_"
    names = {}
    for identity, item in body_clips.items():
        name = item["name"]
        if name.startswith("Ani_Avatar_") and name.count(marker) == 1:
            names.setdefault(name.split(marker, 1)[1].casefold(), set()).add(identity)
    partners = {suffix: body_clips[next(iter(found))] for suffix, found in names.items() if len(found) == 1}
    return list(partners.values()), {id(partner): (suffix, _tokens(suffix)) for suffix, partner in partners.items()}


# How a name relates to a character clip's words, strongest first (see :func:`_partner`).
SAME, QUALIFIED, CONTAINED, ENDING = "same", "qualified", "contained", "ending"
# A numberless effect (``Show_Book``) serves every numbered variant of its action (``Show_01``, ``Show_02``).
VARIANTS = "variants"
# Claims on one character clip compete by rule (see :func:`_emit`); 0 is an object clip named exactly for it.
RANKS = {SAME: 1, QUALIFIED: 2, CONTAINED: 3, ENDING: 4, VARIANTS: 5}


def _related(rule, name, words, partner, clip):
    """Whether ``name`` (its ``words``) relates to the character clip ``partner`` (its suffix's ``clip`` words)
    by ``rule``."""
    if rule == SAME:
        return words == clip or name.casefold() == partner["name"].casefold()
    if rule == QUALIFIED:
        # The clip's words and then more, which say what of the clip the name is (``Show02_Doll``).
        return len(words) > len(clip) and words[:len(clip)] == clip
    if rule == CONTAINED:
        return _contains(words, clip)
    plain, own = [word for word in words if not word.isdigit()], [word for word in clip if not word.isdigit()]
    return bool(plain) and own[-len(plain):] == plain


def _partner(names, partners, characters, rules=(SAME, QUALIFIED), admits=None):
    """(character clip, rule) a name pairs with, or (None, None).

    Rules are tried in order and the first that any name meets decides; it must find one clip (among a
    ``QUALIFIED`` rule's, the one with the most words), or nothing pairs. ``admits(partner, rule)`` filters
    clips first, such as by length.

    - ``SAME``: the clip's words or its full name (``Show01`` is ``Show_01``).
    - ``QUALIFIED``: the clip's words, then words naming the part (``Show02_Doll``, ``Show01_Weapon`` and
      ``Show_02_AttachCamera`` are parts of ``Show_02``, ``Show_01`` and ``Show_02``).
    - ``CONTAINED``: the clip's action word first and the name's words in order inside the clip's.
    - ``ENDING``: the clip's words end with the name's, numbers aside (``Show_00`` with ``Show_01``)."""
    for rule in rules:
        found = {}
        for name in names:
            words = _tokens(name)
            for partner in partners:
                clip = characters[id(partner)][1]
                if (admits is None or admits(partner, rule)) and _related(rule, name, words, partner, clip):
                    found[id(partner)] = (len(clip), partner)
        if not found:
            continue
        if rule == QUALIFIED:
            most = max(count for count, _partner_ in found.values())
            found = {key: value for key, value in found.items() if value[0] == most}
        return (next(iter(found.values()))[1], rule) if len(found) == 1 else (None, None)
    return None, None


def _variants(names, partners, characters):
    """The character clips a numberless effect serves (see ``VARIANTS``), in a stable order.

    The game gives a prop shown through a whole action one effect for all the action's numbered variants
    (``Eff_<family>_Show_Book`` for ``Show_01`` and ``Show_02``), so no number can name one of them. Every
    name must carry no number; the clips are those whose words are an action's words and then one number, the
    name's words beginning with those action words."""
    if not names or any(word.isdigit() for name in names for word in _tokens(name)):
        return []
    found = {}
    for partner in partners:
        clip = characters[id(partner)][1]
        action = clip[:-1]
        if (action and clip[-1].isdigit() and not any(word.isdigit() for word in action)
                and any(_tokens(name)[:len(action)] == action for name in names)):
            found[id(partner)] = partner
    return sorted(found.values(), key=lambda partner: characters[id(partner)][0])


def _read(client, row):
    """A clip document; a legacy clip is validated and timed from its keys (see :mod:`legacy_clip`)."""
    document = client.read(row)
    return legacy_clip.prepare(document) if legacy_clip.is_legacy(document) else document


def _loops(document):
    return legacy_clip.is_legacy(document) and document.get("wrap_mode") == LOOP_WRAP


def _legacy_rows(index, family):
    """({object name: its Avatar rows}, [effect clip rows]) of the skill objects shared by name and the
    plain effect clips named for them (``Eff_Ani_SkillObj_<name>_...``) or for the family (``Eff_Ani_<family>_...``)."""
    avatars = {}
    for row in index:
        match = gi_index.BARE_OBJECT.fullmatch(row["name"]) if row["type"] == "Avatar" else None
        if match:
            avatars.setdefault(match["name"], []).append(row)
    prefixes = (f"{gi_index.EFFECT_CLIP}{family}_", *(f"{gi_index.EFFECT_CLIP}SkillObj_{name}_" for name in avatars))
    clips = [row for row in index if row["type"] == "AnimationClip" and row["name"].startswith(prefixes)]
    return avatars, sorted(clips, key=unity_index.identity)[:MAX_OBJECT_CLIPS]


def _moving(document):
    """Paths of the transform curves of a legacy clip that move."""
    return {curve["path"] for curve in document["curves"] if curve["kind"] != "float"
            and np.ptp(np.array([key["value"] for key in curve["keys"]]), axis=0).max() > legacy_clip.STATIC_TOLERANCE}


def _holds(paths, moving):
    """Whether a skeleton's bone ``paths`` hold every node a clip moves, or have it below one of them, and the
    clip moves at least half of the skeleton (common node names alone prove nothing)."""
    return (2 * len(moving & paths) >= len(paths)
            and all(path in paths or legacy_clip.below(path, paths) for path in moving))


def _legacy_objects(client, family, avatars, rows, suffixes, cancel, skip):
    """[(object name, Avatar row, {character suffix: [clip rows]})] of the plain effect clips (legacy
    clips) that animate a skill object shared by name, each paired with one character clip.

    A clip belongs to the object it is named for or, named for the family only, to the one object
    whose skeleton holds every node the clip moves (or has it below one of its bones) and the most of them. It pairs by
    :func:`_partner` with a character clip whose length it has (any length when the clip loops), down to a name
    ending with its words (numbers aside: ``Show_00`` with ``Show_01``, ``HoldupStandby`` with
    ``ElementalArt_HoldupStandby``)."""
    partners, characters = suffixes
    skeletons = {}
    for name, found in avatars.items():
        if len(found) == 1 and (bones := client.read(found[0]).get("bones")):
            skeletons[name] = {bone["path"] for bone in bones}
    entries = []
    for row in rows:
        check_cancelled(cancel)
        try:
            document = _read(client, row)
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError):
            continue
        if not legacy_clip.is_legacy(document) or not (moving := _moving(document)):
            continue
        named, ambiguous = [name for name in avatars if row["name"].startswith(f"{gi_index.EFFECT_CLIP}SkillObj_{name}_")], False
        if named:
            owner, rest = named[0], row["name"][len(f"{gi_index.EFFECT_CLIP}SkillObj_{named[0]}_"):]
        else:
            rest = row["name"][len(f"{gi_index.EFFECT_CLIP}{family}_"):]
            owners = {name: len(moving & paths) for name, paths in skeletons.items() if _holds(paths, moving)}
            best = [name for name, count in owners.items() if count == max(owners.values())]
            owner, ambiguous = (best[0] if len(best) == 1 else None), len(best) > 1
        if owner is not None and not (owner in skeletons and _holds(skeletons[owner], moving)):
            owner = None
        # A family-named effect clip that no shared skeleton alone holds is an ordinary effect.
        if owner is None and not named and not ambiguous:
            continue
        entries.append((row, document, owner, rest, not named))
    # Shared objects belong to every character: only those a clip named for this family moves are its own.
    mine = {owner for _row, _document, owner, _rest, family_named in entries if family_named and owner}
    claims = {}
    for row, document, owner, rest, family_named in entries:
        if owner is None:
            if family_named:
                skip("Effect clips", "No single skill object skeleton holds the nodes the clip moves.", row["name"])
            continue
        if owner not in mine:
            continue
        looped = _loops(document)
        partner, _rule = _partner([rest], partners, characters, (SAME, QUALIFIED, ENDING), lambda candidate, _rule: (
            looped or abs(candidate["duration"] - document["stop"]) <= DURATION_TOLERANCE))
        if partner is None:
            skip(owner, "No single character clip has this clip's name and length.", row["name"])
            continue
        claims.setdefault((owner, characters[id(partner)][0]), []).append(row)
    found = {}
    for (owner, key), claimed in sorted(claims.items()):
        if len(claimed) != 1:
            for row in claimed:
                skip(owner, "Several object clips pair with one character clip.", row["name"])
            continue
        found.setdefault(owner, {})[key] = claimed
    return [(name, avatars[name][0], paired) for name, paired in sorted(found.items())]


def _objects(index, token):
    """(object name, Avatar rows) of the family's skill objects."""
    found = {}
    for row in index:
        match = gi_index.SKILL_OBJECT.fullmatch(row["name"]) if row["type"] == "Avatar" else None
        if match and match["token"] == token:
            found.setdefault(match["thing"], []).append(row)
    return sorted(found.items())


def _transform_paths(client, row):
    """The path hashes of the Transforms a clip animates."""
    return {binding["path"] for binding in client.read(row)["bindings"] if binding["type"] == "Transform"}


def _object_clips(client, index, token, things, skeletons, cancel):
    """Object name -> {suffix (case-folded): [clip rows]}; the longest object name prefix wins. A clip named
    for no object (``Ani_SkillObj_<token>_Show02_Doll``) belongs to the one object whose skeleton holds every
    Transform it animates, and its whole name after the token is its suffix."""
    prefix = f"Ani_SkillObj_{token}_"
    result = {thing: {} for thing in things}
    for row in sorted(index, key=unity_index.identity):
        if row["type"] != "AnimationClip" or not row["name"].startswith(prefix):
            continue
        rest = row["name"][len(prefix):]
        thing = _owner(rest, [thing for thing in things if len(rest) > len(thing) + 1])
        if thing is not None:
            result[thing].setdefault(rest[len(thing) + 1:].casefold(), []).append(row)
            continue
        if _owner(rest, things) is not None or not skeletons:
            continue
        check_cancelled(cancel)
        try:
            thing = _skeleton_owner(_transform_paths(client, row), skeletons)
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError):
            continue
        if thing is not None:
            result[thing].setdefault(rest.casefold(), []).append(row)
    return result


def _token(family):
    """The character's last name token, which also names its skill objects."""
    return family.rsplit("_", 1)[-1]


def _owning_family(index, cabs, chosen):
    """The family whose skill objects and effects the character shows: a costume outfit's own when the
    game names any for it, else the base character's, whose controller and clips it plays."""
    family = chosen["family"]
    base = gi_animation.COSTUME.sub("", family)
    if base == family or _objects(index, _token(family)) or _effect_objects(index, family, cabs):
        return family
    own = f"{gi_index.EFFECT_CLIP}{family}_"
    return family if any(row["type"] == "AnimationClip" and row["name"].startswith(own) for row in index) else base


def _point(row):
    """The character point a Follow row mounts on (see ``POINT_ALIASES``)."""
    return POINT_ALIASES.get(row["follow"], row["follow"])


def _prefixes(family):
    """The name prefixes of the family's effect prefabs: ``Eff_<family>_`` and ``Eff_Avatar_<token>_``."""
    return f"Eff_{family}_", f"Eff_Avatar_{_token(family)}_"


def _mounting_prefabs(follows, family):
    """The family's effect prefabs (see :func:`_prefixes`) that are enabled and follow a known point."""
    return [row for row in follows if row["type"] == "Follow" and row["name"].startswith(_prefixes(family))
            and row["enabled"] and row["follow"] is not None]


def _label(name, family, thing):
    """The clip part of an effect prefab's name, ``Eff_<family>_<label>[_<thing>][_SkillObj]``
    (``Eff_Avatar_<token>_…`` also names the family; "" for the generic ``Eff_<family>_<thing>``),
    or None for prefabs named otherwise."""
    for prefix in _prefixes(family):
        if name.startswith(prefix):
            break
    else:
        return None
    rest = name[len(prefix):]
    if rest.casefold().endswith("_skillobj"):
        rest = rest[:-len("_SkillObj")]
    if rest.casefold() == thing.casefold():
        return ""
    if rest.casefold().endswith("_" + thing.casefold()):
        return rest[:-len(thing) - 1]
    return rest


def _held(cabs, item):
    """(Avatar row, controller row) a Follow row's Animator points to, each None when absent
    or not resolved unambiguously."""
    return tuple(gi_index.resolve_pointer(cabs, item[key]["cab"], item[key]["path_id"], kind) if item[key] else None
                 for key, kind in (("avatar", "Avatar"), ("controller", "AnimatorController")))


def _mount(row, item):
    """(point, transform chain from the prefab root's child down to the Animator ``item``)."""
    return _point(row), tuple((tuple(node["translation"]), tuple(node["rotation"]), tuple(node["scale"]))
                              for node in item["chain"])


def _prefabs(follows, cabs, family, thing, avatar_row, controllers):
    """([(label, placement, controller)], files) of the effect prefabs holding the object's Animator,
    by its Avatar or, without one, by playing a controller of ``controllers`` (row identities). A
    placement is (point, transform chain from the prefab root's child down to the Animator),
    or None when the prefab does not prove one; ``controller`` is the one its Animator plays;
    ``files`` are the (block, offset) files of the prefabs playing one of ``controllers``."""
    found, files = [], set()
    for row in follows:
        held = []
        for item in row["animators"]:
            avatar, target = _held(cabs, item)
            controller = unity_index.identity(target) if target is not None else None
            if avatar is avatar_row or (avatar is None and controller in controllers):
                held.append((item, controller if controller in controllers else None))
        if not held:
            continue
        if any(controller is not None for _item, controller in held):
            files.add((row["block"], row["offset"]))
        placement = _mount(row, held[0][0]) if len(held) == 1 and row["enabled"] and row["follow"] is not None else None
        found.append((_label(row["name"], family, thing), placement, held[0][1] if len(held) == 1 else None))
    return found, frozenset(files)


def _placement(prefabs, *names, controller=None):
    """(placement, None) for a pair named by ``names`` whose clips play in ``controller``, or
    (None, reason)."""
    playing = {placement for _label, placement, own in prefabs if controller is not None and own == controller}
    if len(playing) > 1:
        return None, "The effect prefabs that play the object's controller place it differently."
    distinct = playing or {placement for _label, placement, _own in prefabs}
    if len(distinct) > 1:
        tokens = [_tokens(name) for name in names]
        named = [(len(words), placement) for label, placement, _own in prefabs
                 if label and (words := _tokens(label)) and any(words == own[:len(words)] for own in tokens)]
        longest = max((length for length, _placement in named), default=0)
        named = {placement for length, placement in named if length == longest}
        if not named:
            named = {placement for label, placement, _own in prefabs if label == ""}
        if len(named) != 1:
            return None, "The object's effect prefabs place it differently and none is named for this clip."
        distinct = named
    placement = next(iter(distinct))
    if placement is None:
        return None, "The object's effect prefab does not prove where it is mounted."
    return placement, None


def _effect_objects(index, family, cabs):
    """[(Follow row, Animator item, controller row or [clip rows])] of the family's effect prefabs whose Animator
    (a generic rig without an Avatar) plays a controller, or whose legacy Animation plays clips, over static
    meshes, in a stable order."""
    found = []
    for row in index:
        for item in gi_index.effect_animators(row, [family]):
            if (controller := _held(cabs, item)[1]) is not None:
                found.append((row, item, controller))
            else:
                clips = [gi_index.resolve_pointer(cabs, clip["cab"], clip["path_id"]) for clip in item.get("animations", [])]
                if clips and all(clip is not None for clip in clips):
                    found.append((row, item, clips))
    return sorted(found, key=lambda entry: (entry[0]["name"], entry[1]["path"], unity_index.identity(entry[0])))


def point_hashes(index, chosen):
    """Path hashes of the character points the family's skill objects and effect props may follow
    outside the Avatar (``Root/<point>`` and ``Root``), kept while the character's clips convert."""
    cabs = gi_index.by_cab(index)
    family = _owning_family(index, cabs, chosen)
    token = _token(family)
    # The family's skill-object Avatars and controllers (generic-rig Animators have only the latter).
    owned = {unity_index.identity(row) for _thing, rows in _objects(index, token) for row in rows}
    owned |= {unity_index.identity(row) for row in index if row["type"] == "AnimatorController"
              and row["name"].startswith(f"Ani_SkillObj_{token}_")}
    names = {_point(row) for row in index if row["type"] == "Follow" and row["follow"] and any(
        target is not None and unity_index.identity(target) in owned
        for item in row["animators"] for target in _held(cabs, item))}
    names |= {_point(row) for row, _item, _controller in _effect_objects(index, family, cabs) if row["follow"]}
    # Prefabs that switch an object on (see :func:`_activations`) follow a point too.
    names |= {_point(row) for row in _mounting_prefabs(index, family) if row["follow"]}
    return frozenset({_hash(f"{POINT_ROOT}/{name}") for name in names} | ({_hash(POINT_ROOT)} if names else set()))


def _rigid(worlds, frame):
    """``worlds`` keeping only position and rotation relative to the rig root ``frame``, or
    None when a point collapses to nothing."""
    local = np.linalg.inv(frame) @ worlds
    u, singular, vt = np.linalg.svd(local[..., :3, :3])
    if singular.min() < MIN_POINT_SCALE:
        return None
    local[..., :3, :3] = u @ vt
    return frame @ local


def _bone_worlds(library, rig, key, duration, bone, cache):
    """Frame-major asset-space worlds of one rig bone in a converted clip, kept in ``cache`` by (clip key, bone)."""
    if (key, bone) in cache:
        return cache[key, bone]
    raw, data = read_clip(str(library), dict(id=key, name=key, file=key + ".json", duration=duration), rig)
    frames, count = raw["frame_count"], raw["bone_count"]
    chain = []
    while bone >= 0:
        chain.append(bone)
        bone = rig["bones"][bone]["parent"]
    chain.reverse()
    table = np.frombuffer(data, "<f4", count=frames * count * 10).reshape(frames, count, 10)[:, chain].astype(float)
    cache[key, chain[-1]] = poses(table, [dict(parent=number - 1) for number in range(len(chain))])[:, -1]
    return cache[key, chain[-1]]


def _local(track):
    """Frame-major matrices of (xyz, xyzw) local transforms."""
    return poses(np.hstack([track, np.ones((len(track), 3))])[:, None], [dict(parent=-1)])[:, 0]


def _mounts(placement, keys, library, rig, avatar, anchor, partner, cancel, worlds_of, strict=False):
    """{converted clip key: (frame-major asset-space mount worlds, None) or (None, reason)} of
    ``keys``; ``worlds_of`` caches converted bone worlds by (clip key, bone). A ``strict`` mount refuses a
    point that is neither a character bone nor animated by the clip, instead of leaving it at the origin."""
    point = placement[0] if placement is not None else ""
    at_origin = np.broadcast_to(anchor, (partner["frames"], 4, 4)), None
    if not point:
        return {key: at_origin for key in keys}
    named = [number for number, bone in enumerate(avatar["bones"]) if number and bone["path"].rsplit("/", 1)[-1] == point]
    if len(named) > 1:
        return {key: (None, "Several character bones share the point the effect prefab follows.") for key in keys}

    def bone_worlds(key, bone):
        return _bone_worlds(library, rig, key, partner["duration"], bone, worlds_of)
    result = {}
    for key in keys:
        check_cancelled(cancel)
        if named:
            # Avatar bone n is rig bone n + 1 (the rig root holds the mesh-to-Avatar basis).
            worlds = bone_worlds(key, named[0] + 1)
        else:
            tracks = partner["points"].get(key, {})
            track = tracks.get(_hash(f"{POINT_ROOT}/{point}"))
            if track is None:
                # An undefined point (``PRIVATE_…`` nodes the game makes at run time) leaves the object at the origin.
                result[key] = (None, "The prefab follows a point nothing on the character defines.") if strict else at_origin
                continue
            local = _local(track)
            if (root := tracks.get(_hash(POINT_ROOT))) is not None:
                local = _local(root) @ local
            # Points outside the Avatar sit below the character's root, the Avatar's root bone.
            worlds = bone_worlds(key, 1) @ local
        worlds = _rigid(worlds, anchor)
        result[key] = (worlds, None) if worlds is not None else (None, "The point the effect prefab follows collapses to nothing.")
    return result


def _chains(client, cabs, row, cancel):
    """[(first state's name, [(clip row, state, transition into it or None)], whether the run starts at
    the controller's entry state)]: from each plain state, the states it reaches without gameplay input
    (each state's only exit-time transition without conditions)."""
    check_cancelled(cancel)
    try:
        document = client.read(row)
        states, entry = document.get("states"), document.get("default_state")
    except ExtractionCancelled:
        raise
    except (ValueError, KeyError, TypeError, AttributeError):
        return []
    if not isinstance(states, list) or len(states) > gi_animation.MAX_STATES:
        return []
    clips = {}
    for number, state in enumerate(states):
        motions = state.get("motions") if isinstance(state, dict) else None
        leaves = motions[0].get("leaves") if isinstance(motions, list) and len(motions) == 1 and motions[0] else None
        # Only plain, unmirrored states at normal speed play one clip as authored.
        if (isinstance(leaves, list) and len(leaves) == 1 and _playable(states, number)
                and not state.get("mirror") and not state.get("mirror_param")):
            target = gi_index.resolve_pointer(cabs, leaves[0]["cab"], leaves[0]["path_id"])
            if target is not None:
                clips[number] = target
    found = []
    for first in sorted(clips):
        chain, current = [(clips[first], states[first], None)], first
        while True:
            automatic = [edge for edge in states[current].get("transitions") or []
                         if edge.get("has_exit_time") and not edge.get("conditions")]
            if len(automatic) != 1:
                break
            following = automatic[0].get("dest")
            if following not in clips or any(state is states[following] for _row, state, _edge in chain):
                chain = None
                break
            chain.append((clips[following], states[following], automatic[0]))
            current = following
        name = states[first].get("name")
        if chain and isinstance(name, str) and name:
            found.append((name, chain, first == entry))
    return found


def _driven(client, chains, skeletons, cancel):
    """The one object whose skeleton (bone path hashes) every transform the controller's clips animate
    belongs to, or None: names a controller after something other than an object (``Camera_Show_02``)."""
    paths = set()
    for _name, chain, _entered in chains:
        for row, _state, _edge in chain:
            check_cancelled(cancel)
            try:
                found = _transform_paths(client, row)
            except ExtractionCancelled:
                raise
            except (ValueError, KeyError, TypeError):
                return None
            if not found:
                return None
            paths |= found
    return _skeleton_owner(paths, skeletons)


def _runs(client, index, cabs, token, things, cancel, skeletons=None):
    """{object: [(names, [(clip row, state, transition into it or None)], controller identity)]}
    from each plain state of the objects' own controllers (see the module docstring). A controller named
    for no object drives the one whose ``skeletons`` its clips animate; its name then begins with a word
    that names nothing (``Camera``) and the rest is its label."""
    prefix = f"Ani_SkillObj_{token}_"
    result = {thing: [] for thing in things}
    controllers = [row for row in index if row["type"] == "AnimatorController" and row["name"].startswith(prefix)]
    for row in sorted(controllers, key=unity_index.identity):
        rest = row["name"][len(prefix):]
        thing = _owner(rest, things)
        chains = _chains(client, cabs, row, cancel)
        if thing is not None:
            label, clip_prefix = rest[len(thing) + 1:], f"{prefix}{thing}_"
        else:
            _, _, label = rest.partition("_")
            thing = _driven(client, chains, skeletons, cancel) if skeletons and label else None
            if thing is None:
                continue
            clip_prefix = prefix
        for name, chain, entered in chains:
            first = chain[0][0]["name"]
            names = [name, *([f"{label}_{name}"] if label else []),
                     *([first[len(clip_prefix):]] if first.startswith(clip_prefix) else []),
                     *([label] if label and entered else [])]
            result[thing].append((names, chain, unity_index.identity(row)))
    return result


def _contains(words, within):
    """Whether ``words`` begin with ``within``'s first word (the action, such as ``Show`` or
    ``ElementalArt``) and all appear in order in it, phase words such as ``AS`` aside."""
    remaining = iter(within)
    return bool(words) and bool(within) and words[0] == within[0] and all(word in remaining for word in words)


def _fits(end, timeline, duration):
    """Whether a run (its end, or None when its last state loops) fills a character clip of ``duration``."""
    if end is None:
        return timeline[-1].start < duration
    return duration - RUN_FRAME - DURATION_TOLERANCE <= end <= duration + DURATION_TOLERANCE


def _run_partner(names, timeline, end, characters, partners, effect=False, continued=False):
    """(character clip, rule) of ``partners`` a run pairs with by :func:`_partner`, or (None, None). A run named
    for a clip (``SAME`` or ``QUALIFIED``) may end before it, holding its last pose; a ``CONTAINED`` name
    needs the run to fill the clip. An effect run (static models) pairs only by the first two rules. A
    ``continued`` run starts at a state another state hands over to on its own (``Idle01`` to ``Idle01_02``):
    it is a later step of that run, so a name qualifying a clip's (``Idle01_02``) does not make it the clip's."""
    def admits(partner, rule):
        early = end is not None and end <= partner["duration"] + DURATION_TOLERANCE
        return _fits(end, timeline, partner["duration"]) or (early and rule != CONTAINED)
    rules = (SAME, QUALIFIED) if effect else (SAME, QUALIFIED, CONTAINED)
    return _partner(names, partners, characters, tuple(rule for rule in rules if not (continued and rule == QUALIFIED)),
                    admits)


def _timeline(chain, lengths):
    """The chained states (``lengths`` are their clips' lengths) as :class:`State`, then the
    run's end (None when the last state loops). Unity's exit time and offset are normalized
    state times."""
    timeline, start, offset = [], 0.0, 0.0
    for (_row, state, transition), length in zip(chain, lengths):
        length, fade = float(length), 0.0
        if transition is not None:
            previous = timeline[-1]
            exit_time, duration = float(transition.get("exit_time", 0)), float(transition.get("duration", 0))
            if not (0 < exit_time <= 1e3 and 0 <= duration <= 60):
                raise ValueError("The object controller has an unsupported transition.")
            start = previous.start + exit_time * previous.length - previous.offset
            fade = _fade(transition, previous.length)
            offset = float(transition.get("offset", 0)) * length
        if not 0 < length <= 3600 or not np.isfinite(start):
            raise ValueError("The object controller has unsupported clip timing.")
        timeline.append(State(start, offset, fade, length, bool(state and state.get("loop"))))
    last = timeline[-1]
    return timeline, (None if last.loop else last.start + last.length - last.offset)


def _blend(source, target, weight):
    """Per-frame blend of local transforms (translation and scale linear, rotation normalized)."""
    weight = weight[:, None, None]
    out = source + (target - source) * weight
    q_source, q_target = source[..., 3:7], target[..., 3:7]
    q_target = np.where(np.sum(q_source * q_target, -1, keepdims=True) < 0, -q_target, q_target)
    rotation = q_source + (q_target - q_source) * weight
    out[..., 3:7] = rotation / np.linalg.norm(rotation, axis=-1, keepdims=True)
    return out


def _spans(names, timeline, end, sequences, keyed, characters):
    """[[(character clip, converted clip key, run seconds at the clip's start)]]: the character
    sequences whose leading steps one run plays through (see the module docstring)."""
    handovers = [state.start for state in timeline[1:]] + ([end] if end is not None else [])
    found = {}
    for sequence in sequences:
        steps, elapsed = [], 0.0
        for step in sequence.get("steps") or []:
            partner = keyed.get(step.get("clip"))
            if partner is None or not 0 <= step["start"] < step["leave"]:
                break
            steps.append((partner, step["clip"], elapsed - step["start"]))
            elapsed += step["leave"] - step["start"]
            if not any(abs(elapsed - handover) <= RUN_FRAME + DURATION_TOLERANCE for handover in handovers):
                break
            if len(steps) > 1 and _fits(end, timeline, elapsed):
                head = characters[id(steps[0][0])][1]
                if any((words := _tokens(name)) == head or _contains(words, head) or _contains(head, words)
                       for name in names):
                    found[tuple(key for _partner, key, _offset in steps)] = list(steps)
    return list(found.values())


def _sequence(documents, timeline, work, bones, times, root, lenient=False):
    """Frame-major locals of a run at ``times`` (run seconds; each state from its start,
    crossfading into the next for the transition's duration; a last non-looping state holds
    its end), or (None, reason)."""
    output = None
    for document, state in zip(documents, timeline):
        local = np.maximum(times - state.start + state.offset, 0)
        # A looping state wraps past its end; a state ending exactly there keeps its last frame.
        local = (np.where(local > state.length, np.mod(local, state.length), local) if state.loop
                 else np.minimum(local, state.length))
        locals_, reason = _locals(document, work, bones, document["start"] + local, root, lenient)
        if locals_ is None:
            return None, reason
        if output is None:
            output = locals_
            continue
        weight = (np.clip((times - state.start) / state.fade, 0, 1) if state.fade > 0 else (times >= state.start).astype(float))
        output = _blend(output, locals_, weight)
    return output, None


def _locals(clip, work, bones, times, root=None, lenient=False):
    """Frame-major local (xyz, xyzw, scale xyz) transforms of the object's bones at ``times``
    (clip seconds), or (None, reason). ``root`` replaces the Avatar root's rest with the effect
    prefab's own transform of the Animator, which the clip may still animate. An effect prefab's
    skeleton holds only its meshes' nodes, so a ``lenient`` read ignores curves of other nodes."""
    rest = np.array([[*bone["translation"], *bone["rotation"], *bone["scale"]] for bone in bones], dtype=float)
    if root is not None:
        rest[0] = root
    output = np.repeat(rest[None], len(times), axis=0)
    if legacy_clip.is_legacy(clip):
        reason = legacy_clip.apply(clip, {bone["path"]: number for number, bone in enumerate(bones)}, times, output,
                                   lenient=lenient)
        return (None, reason) if reason else (output, None)
    sampled = sample_channels(clip, work, times, 0)
    by_hash = {bone["hash"]: number for number, bone in enumerate(bones)}
    written, cursor = set(), 0
    for binding in clip["bindings"]:
        width = dimension(binding)
        channel = sampled[:, cursor:cursor + width]
        cursor += width
        if binding["type"] == "Animator":
            if binding["attribute"] in MOTION_ATTRIBUTES and np.ptp(channel) > 1e-4:
                return None, "The object moves by root motion, which its paired clip does not."
            continue
        if binding["type"] != "Transform":
            continue
        bone = by_hash.get(binding["path"])
        attribute = binding["attribute"]
        if bone is None and lenient:
            continue
        if bone is None or attribute not in (1, 2, 3) or (bone, attribute) in written:
            return None, "The object clip animates bones its skeleton does not have."
        written.add((bone, attribute))
        if attribute == 2:
            lengths = np.linalg.norm(channel, axis=1)
            if np.any(lengths < 1e-6):
                return None, "The object clip contains a zero rotation."
            channel = channel / lengths[:, None]
        offset = {1: 0, 2: 3, 3: 7}[attribute]
        output[:, bone, offset:offset + width] = channel
    if cursor != sampled.shape[1]:
        raise ValueError("The native curve bindings are incomplete.")
    return output, None


def _track(locals_, bones, rest, anchor, mount):
    """``prop-track-v2`` bytes: per frame and bone, the asset-space affine delta (3x4 rows)
    from the bone's rest skin to its pose, relative to the placement ``anchor``; ``mount`` is
    the frame-major asset-space world the object's root sits in."""
    delta = mount[:, None] @ poses(locals_, bones) @ np.linalg.inv(rest) @ np.linalg.inv(anchor)
    if not np.isfinite(delta).all() or np.abs(delta).max() > 1e6:
        raise ValueError("The object animation is invalid.")
    return delta[..., :3, :].astype("<f4").tobytes()


def _place(placement):
    """(parent chain matrix, Animator rest) of an effect prefab placement (identity, None without one)."""
    if placement is None or not placement[1]:
        return np.eye(4), None
    nodes = [dict(translation=translation, rotation=rotation, scale=scale, parent=number - 1)
             for number, (translation, rotation, scale) in enumerate(placement[1])]
    parent = rest_worlds(nodes[:-1], affine=True)[-1] if len(nodes) > 1 else np.eye(4)
    # The Animator's own transform becomes the object root's rest.
    translation, rotation, scale = placement[1][-1]
    return parent, [*translation, *rotation, *scale]


def _tracks(client, thing, clips, runs, suffixes, sequences, bones, rest, anchor, cancel, skip, prefabs, mounting,
            effect=False, held=None, windows=None, overlays=None):
    """[(track bytes, paired character clip, converted clip key, whether a prefab placed it, window)] of the object's clips and
    controller runs that pair by name, and of runs that play through a character sequence's
    leading steps; ``mounting(placement, partner, keys)`` gives the mounts (:func:`_mounts`). An ``effect``
    object (static models, see the module docstring) pairs only through its controller's state names."""
    partners, characters = suffixes
    keyed = {key: partner for partner in partners for key in partner["clips"]}
    documents = {}

    def document(row):
        # Each clip is read once per object; its sample buffer lives until the object is done.
        key = unity_index.identity(row)
        if key not in documents:
            documents[key] = _read(client, row)
        return documents[key]

    # Jobs: (chain, steps [(character clip, converted clip keys, run seconds at its start)], rank (see ``RANKS``),
    # placement names, controller, timeline or None for a clip paired on its own).
    jobs, spans, chained = [], [], set()
    try:
        # The controllers whose states play each object clip.
        playing = {}
        for _names, chain, controller in runs:
            for row, _state, _edge in chain:
                playing.setdefault(unity_index.identity(row), set()).add(controller)
        # States another state of the same controller hands over to on its own.
        continued = {(controller, id(state)) for _names, chain, controller in runs for _row, state, _edge in chain[1:]}
        # A controller run pairs by its names and its length, or else spans a character sequence;
        # its clips then pair only through it.
        for names, chain, controller in runs[:MAX_OBJECT_CLIPS]:
            check_cancelled(cancel)
            try:
                timeline, end = _timeline(chain, [document(row)["stop"] - document(row)["start"] for row, _state, _edge in chain])
            except ExtractionCancelled:
                raise
            except (ValueError, KeyError, TypeError):
                continue
            following = chain[0][1] is not None and (controller, id(chain[0][1])) in continued
            partner, rule = _run_partner(names, timeline, end, characters, partners, effect, following)
            if partner is not None:
                jobs.append((chain, [(partner, partner["clips"], 0.0)], RANKS[rule], names[:1], controller, timeline))
            elif effect and (variants := _variants(names, partners, characters)):
                # The effect starts with each variant and is cut where the variant ends.
                jobs += [(chain, [(variant, variant["clips"], 0.0)], RANKS[VARIANTS], names[:1], controller, timeline)
                         for variant in variants]
            elif not effect and len(found := _spans(names, timeline, end, sequences, keyed, characters)) == 1:
                steps = [(partner, [key], offset) for partner, key, offset in found[0]]
                spans.append((chain, steps, 0, names[:1], controller, timeline))
            else:
                continue
            chained.update(unity_index.identity(row) for row, _state, _edge in chain)
        for suffix, rows in sorted(clips.items())[:MAX_OBJECT_CLIPS]:
            name = rows[0]["name"]
            if any(unity_index.identity(row) in chained for row in rows):
                continue
            if len(rows) != 1:
                skip(thing, "Several object clips share one name.", name)
            elif (found := _partner([suffix], partners, characters))[0] is not None:
                # A clip one controller plays is placed like that controller's runs.
                partner, owners = found[0], playing.get(unity_index.identity(rows[0]), set())
                jobs.append(([(rows[0], None, None)], [(partner, partner["clips"], 0.0)],
                             0 if characters[id(partner)][0] == suffix else RANKS[found[1]],
                             [suffix], next(iter(owners)) if len(owners) == 1 else None, None))
            else:
                skip(thing, "No single character clip has this clip's name.", name)
        # Per character clip, the strongest rank claiming it and how many claims have that rank.
        best = {}
        for _chain, steps, rank, *_rest in jobs:
            best[id(steps[0][0])] = min(best.get(id(steps[0][0]), rank), rank)
        claims = (best, Counter(id(steps[0][0]) for _chain, steps, rank, *_rest in jobs if rank == best[id(steps[0][0])]))
        # Clips that pair on their own keep their tracks over sequence spans.
        return _emit(jobs + spans, claims, document, client.work, thing, bones, rest, anchor, cancel, skip, prefabs,
                     characters, mounting, effect, held, windows, overlays)
    finally:
        clear_samples(client.work)


def _emit(jobs, claims, document, work, thing, bones, rest, anchor, cancel, skip, prefabs, characters, mounting,
          effect=False, held=None, windows=None, overlays=None):
    """The tracks of paired jobs (see :func:`_tracks`), first claim of each converted clip winning. ``claims`` are
    (strongest rank per character clip, how many claims have it): a claim by a weaker rule than another gives way,
    and claims tied at a rank other than an exact own name pair with nothing. An ``overlays``
    entry named for a job (``overlay(times, locals)``) poses its object's root over its clip, in the character clip's seconds.

    ``held(partner, key, positions)`` proves that a plain effect clip no prefab places is authored in
    character space: ``positions`` are the object bones' asset-space positions per frame."""
    found, taken = [], set()
    best, counts = claims
    for chain, steps, rank, names, controller, timeline in jobs:
        check_cancelled(cancel)
        name, head = chain[0][0]["name"], id(steps[0][0])
        if rank > best.get(head, rank):
            skip(thing, "An object clip with a closer name pairs with the character clip.", name)
            continue
        if rank and counts[head] > 1:
            skip(thing, "Several object clips pair with one character clip.", name)
            continue
        try:
            head = steps[0][0]
            # A looping plain effect clip fills its character clip, whatever its own period.
            if (timeline is None and abs(document(chain[0][0])["stop"] - document(chain[0][0])["start"]
                                         - head["duration"]) > DURATION_TOLERANCE
                    and not _loops(document(chain[0][0]))):
                skip(thing, "The paired character clip lasts a different time.", name)
                continue
            # Without an effect prefab the object sits at the character's origin, facing the same way.
            placement, reason = (_placement(prefabs, characters[id(head)][0], *names, controller=controller) if prefabs
                                 else (None, None))
            if reason:
                skip(thing, reason, name)
                continue
            parent, root = _place(placement)
            reasons = set()
            for partner, keys, offset in steps:
                if timeline is None:
                    clip = document(chain[0][0])
                    locals_, reason = _locals(clip, work, bones, np.linspace(clip["start"], clip["stop"], partner["frames"]), root,
                                              effect)
                else:
                    locals_, reason = _sequence([document(row) for row, _state, _edge in chain], timeline, work, bones,
                                                offset + np.linspace(0, partner["duration"], partner["frames"]), root,
                                                effect)
                if locals_ is None:
                    reasons.add(reason)
                    continue
                if overlays and names and names[0] in overlays:
                    reason = overlays[names[0]](offset + np.linspace(0, partner["duration"], partner["frames"]), locals_)
                    if reason:
                        reasons.add(reason)
                        continue
                for key, (mount, reason) in mounting(placement, partner, keys).items():
                    if mount is None:
                        reasons.add(reason)
                    elif key not in taken:
                        if held is not None and placement is None and legacy_clip.is_legacy(document(chain[0][0])):
                            positions = ((mount @ parent)[:, None] @ poses(locals_, bones))[..., :3, 3]
                            if not held(partner, key, positions):
                                reasons.add("The object clip is authored relative to a mount point nothing defines.")
                                continue
                        taken.add(key)
                        # A prefab's placement is evidence of where the object is; without one it sits at the origin.
                        found.append((_track(locals_, bones, rest, anchor, mount @ parent), partner, key, placement is not None,
                                      windows(placement) if windows and placement is not None else None))
            for reason in sorted(reasons):
                skip(thing, reason, name)
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError) as error:
            skip(thing, str(error) if isinstance(error, ValueError) else "Unsupported object clip.", name)
    return found


def _geometry(client, index, thing, avatar_row, avatar, anchor, reference, tolerance, cancel, skip):
    """[(mesh row, mesh, encoded parts)] of the object's meshes proven on its own skeleton."""
    rows = sorted((row for row in index if row["type"] == "Mesh" and row["block"] == avatar_row["block"]
                   and row["offset"] == avatar_row["offset"] and not re.search(r"_LOD[1-9]", row["name"], re.I)),
                  key=unity_index.identity)
    found = []
    for row in rows:
        check_cancelled(cancel)
        try:
            mesh = client.read(row)
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError):
            continue
        if not mesh.get("weights") or not mesh.get("bone_hashes"):
            continue
        placed = mesh_placement(mesh, avatar, tolerance)
        encoded, reason = unity_props.encode_parts(mesh, placed[0], anchor @ placed[1], reference) if placed else (None, None)
        if encoded is None:
            skip(thing, reason or "The object mesh has no proven placement on its own skeleton.", row["name"])
            continue
        found.append((row, mesh, encoded))
    return found


def _effect_skeleton(item):
    """(bones, bind bones, {node path: bone number}) of an effect prefab Animator's static meshes: the
    Animator's own node (path "") and every node down to a mesh, with the prefab's local transforms.
    A node authored at scale 0 (a prop its clip grows in) binds at scale 1."""
    bones = [dict(path="", hash=_hash(""), parent=-1, translation=[0.0, 0.0, 0.0], rotation=[0.0, 0.0, 0.0, 1.0],
                  scale=[1.0, 1.0, 1.0])]
    nodes = {"": 0}
    for mesh in item["meshes"]:
        names = mesh["path"].split("/") if mesh["path"] else []
        parent = 0
        for depth, local in enumerate(mesh["chain"]):
            path = "/".join(names[:depth + 1])
            if path not in nodes:
                nodes[path] = len(bones)
                bones.append(dict(path=path, hash=_hash(path), parent=parent, **local))
            elif any(not np.allclose(bones[nodes[path]][key], local[key], atol=1e-6) for key in local):
                raise ValueError("The effect prefab's node transforms disagree.")
            parent = nodes[path]
    if len(bones) > MAX_PROP_BONES:
        raise ValueError("The effect prefab exceeds the prop bone limit.")
    bind = [{**bone, "scale": [value if abs(value) >= MIN_POINT_SCALE else 1.0 for value in bone["scale"]]}
            for bone in bones]
    return bones, bind, nodes


def _effect_geometry(client, prefab, item, cabs, nodes, worlds, anchor, reference, cancel, skip, thing, switched=()):
    """[(mesh row, mesh, encoded parts, renderer row)] of an effect prefab Animator's static meshes
    that are unskinned, drawn by default (or switched on by the prefab's clip: ``switched`` are the node paths its
    activation curves name) and rigid to their nodes (``worlds`` are the bind worlds)."""
    found = []
    for node in item["meshes"]:
        check_cancelled(cancel)
        label = node["path"].rsplit("/", 1)[-1] or thing
        row = gi_index.resolve_pointer(cabs, node["mesh"]["cab"], node["mesh"]["path_id"], "Mesh")
        if row is None:
            skip(thing, "The effect mesh pointer does not resolve to one mesh.", label)
            continue
        renderer = dict(type="MeshRenderer", name="", block=prefab["block"], **node["renderer"])
        try:
            visible = client.read(renderer).get("visible")
            mesh = client.read(row)
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, AttributeError):
            skip(thing, "The effect mesh or its renderer could not be read.", label)
            continue
        path = node["path"]
        if visible is False and any(path == name or path.startswith(name + "/") for name in switched):
            visible = True
        if visible is not True:
            skip(thing, "The effect prefab hides the mesh by default." if visible is False
                 else "The effect mesh's default visibility could not be proven.", row["name"])
            continue
        count = len(mesh.get("vertices") or []) // 3
        if mesh.get("weights") or mesh.get("bone_hashes") or not 0 < count <= MAX_PROP_VERTICES:
            skip(thing, "The effect mesh is skinned or has unsupported geometry.", row["name"])
            continue
        bone = nodes[node["path"]]
        # A static mesh is rigid to its own node: one full-weight influence per vertex.
        rigid = dict(mesh, bone_indices=[[bone, 0, 0, 0]] * count, weights=[[1.0, 0.0, 0.0, 0.0]] * count)
        encoded, reason = unity_props.encode_parts(rigid, list(range(len(worlds))), anchor @ worlds[bone], reference)
        if encoded is None:
            skip(thing, reason or "The effect mesh has no usable geometry.", row["name"])
            continue
        found.append((row, mesh, encoded, renderer))
    return found


# The Unity attribute a clip's GameObject activation curve animates (``m_IsActive``).
ACTIVE_ATTRIBUTE = zlib.crc32(b"m_IsActive")
# Activation curves are read at this many samples per second.
ACTIVE_RATE = 240


def _window(clip, work, binding_index):
    """(start, end) seconds the clip's one activation curve is on, or None unless it is on exactly once (a clip
    that cannot be sampled proves no window)."""
    times = np.linspace(clip["start"], clip["stop"], 2 + int((clip["stop"] - clip["start"]) * ACTIVE_RATE))
    try:
        sampled = sample_channels(clip, work, times, 0)
    except (ValueError, KeyError, TypeError):
        return None
    cursor = sum(dimension(binding) for binding in clip["bindings"][:binding_index])
    on = sampled[:, cursor] >= 0.5
    edges = np.flatnonzero(np.diff(on.astype(int)))
    if not on.any() or len(edges) > 2 or (len(edges) == 2 and not on[edges[0] + 1]):
        return None
    first = int(np.flatnonzero(on)[0])
    last = int(np.flatnonzero(on)[-1])
    if on[first:last + 1].sum() != last - first + 1:
        return None
    return float(times[first] - clip["start"]), float(times[min(last + 1, len(times) - 1)] - clip["start"])


def _controller_clips(client, cabs, row, cancel):
    """The clip rows every state of every state machine of a controller plays (a layer such as ``Eff Layer``
    plays its own machine)."""
    check_cancelled(cancel)
    try:
        document = client.read(row)
    except ExtractionCancelled:
        raise
    except (ValueError, KeyError, TypeError, AttributeError):
        return []
    machines = [document.get("states"), *(machine.get("states") for machine in document.get("extra_machines") or [])]
    found = {}
    for states in machines:
        for state in states if isinstance(states, list) else []:
            for motion in state.get("motions") or []:
                for leaf in (motion or {}).get("leaves") or []:
                    clip = gi_index.resolve_pointer(cabs, leaf["cab"], leaf["path_id"])
                    if clip is not None:
                        found[unity_index.identity(clip)] = clip
    return sorted(found.values(), key=unity_index.identity)[:MAX_OBJECT_CLIPS]


def _activations(client, cabs, follows, family, skeletons, cancel):
    """{object: [(label, placement, (start, end), controller identity, prefab file)]} of the effect prefabs
    (``Eff_<family>_...`` or ``Eff_Avatar_<token>_...``) that mount an object on a character point and time it.

    Such a prefab's Avatar-less Animator plays a controller with a clip that switches a node of one object's
    skeleton on (a GameObject activation curve on a node path hash the skeleton holds; curves on other nodes are
    other things' and ignored): that node is the object and the curve's on-time is when it exists, once. The
    clip starts with the prefab, taken to be with the character clip the object's own clip pairs with."""
    found = {}
    for row in _mounting_prefabs(follows, family):
        for item in row["animators"]:
            controller = _held(cabs, item)[1]
            if item["avatar"] is not None or controller is None:
                continue
            windows = {}
            for clip_row in _controller_clips(client, cabs, controller, cancel):
                try:
                    clip = client.read(clip_row)
                except ExtractionCancelled:
                    raise
                except (ValueError, KeyError, TypeError):
                    continue
                for number, binding in enumerate(clip.get("bindings", [])):
                    if binding["type"] != "GameObject" or binding["attribute"] != ACTIVE_ATTRIBUTE:
                        continue
                    for thing in {thing for thing, hashes in skeletons.items() if binding["path"] in hashes}:
                        windows.setdefault(thing, []).append(_window(clip, client.work, number))
            for thing, found_windows in windows.items():
                if len(found_windows) == 1 and found_windows[0] is not None:
                    found.setdefault(thing, []).append((
                        _label(row["name"], family, thing), _mount(row, item), found_windows[0],
                        unity_index.identity(controller), (row["block"], row["offset"])))
    return found


def _played(client, cabs, follows, family, skeletons, renderers, cancel):
    """{object: [(label, placement, object clip row, [(envelope clip row, node path)], files)]}.

    A prefab (``Eff_<family>_...`` or ``Eff_Avatar_<token>_...``) mounts an object on its follow point when a
    legacy Animation on the object's root node plays the object's own clip: the node is named like the root
    of exactly one skeleton, and exactly one of the Animation's clips animates only that skeleton's nodes.
    A legacy clip of an Animation above the node (the prefab root's) that animates the node's own path is the
    envelope the game plays over it (scale, activation). Both start with the prefab, taken to be with the
    character clip the prefab's name (``Show02``) names. The files that draw the object are the prefab's and, in its
    block, those of renderers with no Avatar whose path begins at the node (the model prefab it instantiates)."""
    found = {}
    for row in _mounting_prefabs(follows, family):
        for item in row["animators"]:
            node = item["path"]
            owners = {thing for thing, hashes in skeletons.items() if zlib.crc32(node.encode("utf-8")) in hashes}
            if not node or not item.get("animations") or len(owners) != 1:
                continue
            thing = next(iter(owners))
            own = []
            for pointer in item["animations"]:
                clip = gi_index.resolve_pointer(cabs, pointer["cab"], pointer["path_id"])
                try:
                    document = client.read(clip) if clip is not None else None
                except ExtractionCancelled:
                    raise
                except (ValueError, KeyError, TypeError):
                    document = None
                paths = {binding["path"] for binding in (document or {}).get("bindings", []) if binding["type"] == "Transform"}
                if document is not None and not legacy_clip.is_legacy(document) and paths and paths <= skeletons[thing]:
                    own.append(clip)
            envelopes = []
            for other in row["animators"]:
                above = other["path"]
                if other is item or not (above == "" or node.startswith(above + "/")):
                    continue
                relative = node[len(above) + 1:] if above else node
                for pointer in other.get("animations", []):
                    clip = gi_index.resolve_pointer(cabs, pointer["cab"], pointer["path_id"])
                    try:
                        document = _read(client, clip) if clip is not None else None
                    except ExtractionCancelled:
                        raise
                    except (ValueError, KeyError, TypeError):
                        document = None
                    if document is not None and legacy_clip.is_legacy(document) and any(
                            curve["path"] == relative for curve in document["curves"]):
                        envelopes.append((clip, relative))
            if len(own) == 1:
                files = {(row["block"], row["offset"]), *((other["block"], other["offset"]) for other in renderers
                                                          if other["block"] == row["block"]
                                                          and (other["renderer"].get("avatar") or {}).get("path_id") == 0
                                                          and other["renderer"]["path"].split("/")[0] == node.rsplit("/", 1)[-1])}
                found.setdefault(thing, []).append((_label(row["name"], family, thing), _mount(row, item), own[0], envelopes, files))
    return found


def extract(client, chosen, rig, index, library, body_clips, cancel, tolerance, captured, payloads, existing, routed, sequences):
    """Add the family's skill objects and effect props to ``library/Props``; returns (entries, skipped).

    ``body_clips`` maps a converted body clip's row identity to its name, duration, frame
    count, converted clip keys and, per key, the point tracks :func:`point_hashes` asked
    for; ``existing`` are props already written there, ``routed`` the character's own
    renderer routes, which teach the texture slots, and ``sequences`` the character's.
    """
    cabs = gi_index.by_cab(index)
    family = _owning_family(index, cabs, chosen)
    token = _token(family)
    objects = _objects(index, token)[:MAX_OBJECTS]
    effects = _effect_objects(index, family, cabs)[:MAX_OBJECTS]
    shared, effect_clips = _legacy_rows(index, family)
    if not objects and not effects and not effect_clips:
        return [], []
    writer = Writer(library, existing)
    skipped = writer.skipped

    def skip(thing, reason, source=None, kind="skill_object"):
        skipped.append(dict(kind=kind, name=thing, **({"source": source} if source else {}), reason=reason))

    suffixes = _suffixes(token, body_clips)
    follows = [row for row in index if row["type"] == "Follow"]
    skeletons = {}
    for thing, rows in objects:
        if len(rows) == 1 and isinstance(bones := client.read(rows[0]).get("bones"), list):
            skeletons[thing] = {bone["hash"] for bone in bones}
    clips = _object_clips(client, index, token, [thing for thing, _rows in objects], skeletons, cancel)
    runs = _runs(client, index, cabs, token, [thing for thing, _rows in objects], cancel, skeletons)
    activations = _activations(client, cabs, follows, family, skeletons, cancel)
    renderers = [row for row in index if row["type"] == "SkinnedMeshRenderer" and isinstance(row.get("renderer"), dict)
                 and isinstance(row["renderer"].get("path"), str)]
    played = _played(client, cabs, follows, family, skeletons, renderers, cancel)

    def overlay(envelopes):
        def apply(times, locals_):
            for clip_row, node in envelopes:
                reason = legacy_clip.apply(_read(client, clip_row), {node: 0}, times, locals_, lenient=True)
                if reason:
                    return reason
            return None
        return apply
    for name, avatar_row, paired in _legacy_objects(client, family, shared, effect_clips, suffixes, cancel, skip):
        objects.append((name, [avatar_row]))
        clips[name], runs[name] = paired, []
    anchor = rest_worlds(rig["bones"], affine=True)[0]
    reference = np.sign(np.prod(next(iter(next(iter(chosen["native"].values()))))["signs"]))
    entries, meshes, routes, worlds_of = [], [], dict(routed), {}

    def mounting(placement, partner, keys, strict=False):
        return _mounts(placement, keys, library, rig, chosen["avatar"], anchor, partner, cancel, worlds_of, strict)

    def held(partner, key, positions):
        """Whether the object sits within :data:`HELD_RANGE` of the midpoint of the character's hand points for
        most of the clip; a character without two such points proves nothing and keeps the origin mount."""
        points = [number for number, bone in enumerate(chosen["avatar"]["bones"])
                  if number and bone["path"].rsplit("/", 1)[-1] in HAND_POINTS]
        if len(points) != 2:
            return True
        hands = sum(_bone_worlds(library, rig, key, partner["duration"], number + 1, worlds_of)[:, :3, 3]
                    for number in points) / 2
        return float(np.median(np.linalg.norm(positions.mean(axis=1) - hands, axis=1))) <= HELD_RANGE

    def publish(tracks, geometry, count):
        """Write the object's tracks (only once a mesh shows them) and one prop per mesh section."""
        written, placed = {}, []
        for data, partner, key, prefab, window in tracks:
            frames, duration = partner["frames"], partner["duration"]
            first, last = 0, frames - 1
            if window is not None:
                # A prefab that switches the object on shows it only inside its window; the track keeps just those frames.
                first = max(0, int(np.ceil(window[0] * (frames - 1) / duration - 1e-9)))
                last = min(frames - 1, int(np.floor(window[1] * (frames - 1) / duration + 1e-9)))
                if last <= first:
                    continue
            size = len(data) // frames
            file, digest = writer.write(data[first * size:(last + 1) * size], track=True)
            written[key] = dict(file=file, sha256=digest, frame_count=last - first + 1,
                                duration=(last - first) * duration / (frames - 1),
                                start=first * duration / (frames - 1), end=last * duration / (frames - 1))
            if prefab:
                placed.append(key)
        for row, mesh, parts in geometry:
            # A multi-material mesh is one prop per material section (the writer's part material).
            before = len(writer.materials)
            writer.add(row["name"], [(number if len(parts) > 1 else None, part) for number, part in enumerate(parts)],
                       socket=None, bone_count=count, tracks=written, track_layout=PROP_AFFINE_TRACK_LAYOUT)
            for entry, section in writer.materials[before:]:
                entry["source"] = unity_index.identity(row)
                entry["placed"] = sorted(placed)
                if section is not None:
                    entry["section"] = section
                entries.append(entry)
                meshes.append(mesh)

    for thing, rows in objects:
        if len(rows) != 1:
            skip(thing, "Several skill object models share this name.")
            continue
        avatar = client.read(rows[0])
        bones = avatar.get("bones")
        if not isinstance(bones, list) or not 0 < len(bones) <= MAX_PROP_BONES:
            skip(thing, "The object skeleton exceeds the prop bone limit.")
            continue
        rest = np.asarray(rest_worlds(bones, affine=True))
        controllers = {controller for *_run, controller in runs[thing]}
        prefabs, files = _prefabs(follows, cabs, family, thing, rows[0], controllers)
        # Prefabs that switch the object on place it on their point and time it.
        active = activations.get(thing, [])
        prefabs += [(label, placement, controller) for label, placement, _window, controller, _file in active]
        files = files | {file for *_rest, file in active}
        times = {}
        for _label_, placement, window, _controller, _file in active:
            times.setdefault(placement, set()).add(window)
        timed = {placement: next(iter(found)) for placement, found in times.items() if len(found) == 1}
        # An effect prefab whose Animator plays a run's controller also names the run (``Show02``).
        labels = {}
        for label, _placement, own in prefabs:
            if label and own is not None:
                labels.setdefault(own, []).append(label)
        named = [([*names, *labels.get(controller, ())], chain, controller) for names, chain, controller in runs[thing]]
        # A prefab whose Animation plays the object's own clip names it (``Show02``) and puts its envelope over it.
        overlays = {}
        for label, placement, clip_row, envelopes, file in played.get(thing, []):
            named.append(([label], [(clip_row, None, None)], None))
            prefabs.append((label, placement, None))
            files = files | file
            overlays[label] = overlay(envelopes)
        tracks = _tracks(client, thing, clips[thing], named, suffixes, sequences, bones, rest, anchor, cancel, skip,
                         prefabs, mounting, held=held, windows=timed.get, overlays=overlays)
        geometry = _geometry(client, index, thing, rows[0], avatar, anchor, reference, tolerance, cancel, skip) if tracks else []
        if not geometry:
            continue
        publish(tracks, geometry, len(bones))
        routes.update(gi_props.routes(index, {unity_index.identity(rows[0])}, avatar, files))

    def skip_effect(name, reason, source=None):
        skip(name, reason, source, "effect_prefab")

    for prefab, item, source in effects:
        thing = prefab["name"] + (f"/{item['path']}" if item["path"] else "")
        try:
            bones, bind, nodes = _effect_skeleton(item)
        except ValueError as error:
            skip_effect(thing, str(error))
            continue
        rest = np.asarray(rest_worlds(bind, affine=True))
        placement = _mount(prefab, item) if prefab["enabled"] and prefab["follow"] is not None else None
        switched = set()
        if isinstance(source, dict):
            # The prefab is the evidence for placement; its controller's states are the runs.
            own = unity_index.identity(source)
            runs_here = [([name], chain, own) for name, chain, _entered in _chains(client, cabs, source, cancel)]
            mount = mounting
        else:
            # A legacy Animation plays each clip once from the prefab's start: a run named by the clip's part after
            # the family (``Eff_Ani_<family>_Show01`` is ``Show01``, the character's ``Show_01``) and by the prefab's
            # label (``Show01_WeaponL``, a part of it).
            own = None
            prefix = f"{gi_index.EFFECT_CLIP}{family}_"
            runs_here = [([row["name"][len(prefix):] if row["name"].startswith(prefix) else row["name"]], [(row, None, None)],
                          unity_index.identity(row)) for row in source]
            try:
                for row in source:
                    document = _read(client, row)
                    if legacy_clip.is_legacy(document):
                        switched |= legacy_clip.switched(document)
            except ExtractionCancelled:
                raise
            except (ValueError, KeyError, TypeError):
                continue  # A clip that cannot be timed makes the prefab an ordinary effect.
            mount = partial(mounting, strict=True)
        # A prefab playing one run also names it by its label (``Show01_WeaponL``).
        if len(runs_here) == 1 and (label := _label(prefab["name"], family, "")):
            runs_here[0][0].append(label)
        tracks = _tracks(client, thing, {}, runs_here, suffixes, sequences, bones, rest, anchor, cancel, skip_effect,
                         [(None, placement, own)], mount, effect=True)
        geometry = _effect_geometry(client, prefab, item, cabs, nodes, rest, anchor, reference, cancel, skip_effect,
                                    thing, switched) if tracks else []
        if not geometry:
            continue
        publish(tracks, [entry[:3] for entry in geometry], len(bones))
        for row, _mesh, _parts, renderer in geometry:
            routes[unity_index.identity(row)] = [*routes.get(unity_index.identity(row), ()), renderer]
    if entries:
        unity_prop_textures.attach(entries, meshes, client, chosen, index, library, cancel, captured, None,
                                 route=lambda _chosen, _mesh, source: sorted(routes.get(source, ()), key=unity_index.identity),
                                 payloads=payloads)
    return entries, skipped
