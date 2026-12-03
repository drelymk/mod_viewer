"""Sibling outfit clips of one ZZZ prefab.

A prefab can draw several outfits through one Avatar, each outfit's renderers skinned to its
own skeleton of the Avatar tree, while a clip family keys only its own outfit's skeleton. The
renderer names discover which sibling outfits the captured skinning reaches and the clip names
discover their clips; neither is proof. The conversion accepts a clip only after its duration,
resolved bones and skinned bones show it complements the body clip
(:func:`unity_animation.companion_mask`).
"""

import re
from collections import Counter

import numpy as np

from . import unity_index
from .pipeline import rest_worlds
from .unity_props import _GROUND_TOLERANCE, _local_matrices

_PREFIX = r"Avatar_(?:(?:Female|Male)_)?(?:Size\d+|Type\d+)_"
# Outfits of one prefab share the Avatar origin; the game draws a sibling beside the body only
# where its character root stands at least this far (metres, along the ground) from the body's.
# Coinciding outfits (dialogue, idle and city clips of a multi-form character) are alternatives.
MIN_SEPARATION = .2


def _stem(family):
    """The character name a family's renderers are named for (``""`` without one)."""
    character = re.sub("^" + _PREFIX, "", family)
    return "" if character == family else character.split("_", 1)[0]


def avatar_families(rows, family_of):
    """``{(CAB casefold, PathID): family}`` of the indexed Avatars that name a family."""
    return {(row["cab"].casefold(), row["path_id"]): family_of(row["name"])
            for row in rows if row["type"] == "Avatar" and family_of(row["name"])}


def sibling_stems(rows, families, family, bone_paths):
    """Character names of the other outfits drawn through ``family``'s Avatar and skinned to ``bone_paths``.

    Only ``bone_paths`` that no renderer of the family's own character uses count, so the
    family's own skeleton never names a sibling.
    """
    own, others = set(), []
    for row in rows:
        renderer = row.get("renderer") if row["type"] == "SkinnedMeshRenderer" else None
        pointer = renderer.get("avatar") if isinstance(renderer, dict) else None
        if (not isinstance(pointer, dict) or not isinstance(pointer.get("cab"), str)
                or families.get((pointer["cab"].casefold(), pointer.get("path_id"))) != family):
            continue
        path = renderer.get("path")
        stem = path.rsplit("/", 1)[-1].split("_", 1)[0] if isinstance(path, str) else ""
        if stem == _stem(family):
            own.update(renderer.get("bone_paths") or ())
        elif stem:
            others.append((stem, renderer.get("bone_paths") or ()))
    extra = set(bone_paths) - own
    return {stem for stem, paths in others if not extra.isdisjoint(paths)}


class Companions:
    """Candidate sibling clips of a family's clips, by the clip name after ``<family>_Ani_``."""

    def __init__(self, rows, families, family, bone_paths):
        self.prefix = family + "_Ani_"
        stems = sibling_stems(rows, families, family, bone_paths) - {_stem(family)}
        # Only a character's base family (no variant suffix) names the outfit's clips.
        self.families = sorted(other for other in set(families.values())
                               if other != family and _stem(other) in stems
                               and re.fullmatch(_PREFIX + re.escape(_stem(other)), other))
        prefixes = tuple(other + "_Ani_" for other in self.families)
        self.clips = {}
        if prefixes:
            for row in rows:
                if row["type"] == "AnimationClip" and row["name"].startswith(prefixes):
                    self.clips.setdefault(row["name"], []).append(row)

    def candidates(self, name):
        """One row per sibling family with exactly one clip object (block copies are one) of the same suffix."""
        if not name.startswith(self.prefix):
            return []
        found = []
        for family in self.families:
            rows = self.clips.get(family + "_Ani_" + name[len(self.prefix):], [])
            if len({(row["cab"].casefold(), row["path_id"]) for row in rows}) == 1:
                found.append(min(rows, key=unity_index.identity))
        return found


def _climb(parents, bone, climb):
    """``bone``'s highest ancestor-or-self reached while ``climb(parent)`` holds."""
    while climb(parents[bone]):
        bone = parents[bone]
    return bone


def _most(tops):
    """The most frequent of ``tops`` (lowest index on ties), or None."""
    counts = Counter(tops)
    return min(counts, key=lambda top: (-counts[top], top)) if counts else None


def stands_apart(rig, binary, frames, body_bones, sibling_bones):
    """Whether a merged sibling's character stands apart from the body clip's character.

    ``binary`` starts with the converted frame-major TQS table (``frames`` x rig bones x 10)
    and ``body_bones``/``sibling_bones`` are the rig bones each clip writes. The sibling's
    character root is the top of its bones heading most of them; the body's is the sibling of
    that root (same parent) heading most body bones. The sibling stands apart when, in some
    frame, its root is above the Avatar ground and at least ``MIN_SEPARATION`` along the ground
    from the body's root. Without a body character beside it there is no evidence, so it stands.
    """
    bones = rig["bones"]
    parents = [int(bone["parent"]) for bone in bones]
    sibling_bones = set(sibling_bones)
    sibling = _most(_climb(parents, bone, sibling_bones.__contains__) for bone in sibling_bones)
    if sibling is None or parents[sibling] < 0:
        return True
    anchor = parents[sibling]
    tops = (_climb(parents, bone, lambda parent: parent >= 0 and parent != anchor)
            for bone in body_bones if bone not in sibling_bones)
    body = _most(top for top in tops if parents[top] == anchor and top != sibling)
    if body is None:
        return True
    chains = []
    for bone in (sibling, body):
        chain = []
        while bone >= 0:
            chain.append(bone)
            bone = parents[bone]
        chains.append(chain[::-1])
    values = np.frombuffer(binary, "<f4", count=frames * len(bones) * 10).reshape(frames, len(bones), 10)
    world = {}
    for bone in dict.fromkeys(chains[0] + chains[1]):
        local = _local_matrices(np.asarray(values[:, bone], dtype=float))
        world[bone] = local if parents[bone] < 0 else world[parents[bone]] @ local
    root = np.asarray(rest_worlds(bones, affine=True)[0], dtype=float)
    normal = np.linalg.inv(root[:3, :3]).T @ np.array([0.0, 1.0, 0.0])
    normal /= np.linalg.norm(normal)
    position, other = world[sibling][:, :3, 3], world[body][:, :3, 3]
    offset = position - other
    along = np.linalg.norm(offset - np.outer(offset @ normal, normal), axis=1)
    height = position @ normal - normal @ root[:3, 3]
    return bool(np.any((height >= _GROUND_TOLERANCE) & (along >= MIN_SEPARATION)))
