"""Sibling outfit clips of one ZZZ prefab.

A prefab can draw several outfits through one Avatar, each outfit's renderers skinned to its
own skeleton of the Avatar tree, while a clip family keys only its own outfit's skeleton. The
renderer names discover which sibling outfits the captured skinning reaches and the clip names
discover their clips; neither is proof. The conversion accepts a clip only after its duration,
resolved bones and skinned bones show it complements the body clip
(:func:`zzz_animation.companion_mask`).
"""

import re

from . import zzz_index

_PREFIX = r"Avatar_(?:(?:Female|Male)_)?(?:Size\d+|Type\d+)_"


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
                found.append(min(rows, key=zzz_index.identity))
        return found
