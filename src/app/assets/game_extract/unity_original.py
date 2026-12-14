"""Find the extracted original character an outfit's Avatar family extends (Genshin and ZZZ).

An outfit is its own Avatar with its own rig, extracted from the meshes its capture proved, and the game
gives it only the clips its own controller reaches. The original character's clips are shared with it the
way an Unreal skin shares them (see ``skin_reuse``): the skin's manifest keeps a ``partial`` pointer to the
extracted original (``shared_animations.from_original``) and the original's clips list beside its own.
"""

import collections
import json
import re
from pathlib import Path

from app.assets import paths, shared_animations
from . import skin_reuse

# ZZZ names clips ``<Avatar family>_Ani_<label>``; a report without a recorded family falls back to them.
_CLIP_FAMILY = re.compile(r"(Avatar_.+?)_Ani_")
# An outfit's family continues its original's after one of these (ZZZ ``<base>_<Outfit>``, Genshin ``<base>Costume<Name>``).
_OUTFIT_JOINS = ("_", "Costume")
MAX_MANIFEST_BYTES = 8 * 1024 * 1024


def _family(asset, report):
    """The Avatar family an extracted Asset was built for: recorded, else the one most of its clip names carry."""
    family = report.get("family")
    if isinstance(family, str):
        return family
    directory = paths.safe_asset_dir(str(asset), "Animation")
    file = paths.safe_asset_path(directory, "manifest.json") if directory else None
    if not file or Path(file).stat().st_size > MAX_MANIFEST_BYTES:
        return ""
    clips = json.loads(Path(file).read_text(encoding="utf-8-sig")).get("clips")
    names = collections.Counter(match.group(1) for clip in clips if isinstance(clip, dict)
                                and isinstance(clip.get("name"), str) and (match := _CLIP_FAMILY.match(clip["name"])))
    return names.most_common(1)[0][0] if names else ""


def is_outfit(family, original):
    """Whether Avatar family *family* is an outfit of the character whose family is *original*."""
    rest = family[len(original):] if original and family.startswith(original) else ""
    return any(rest.startswith(join) and len(rest) > len(join) for join in _OUTFIT_JOINS)


def find(root, extraction, family, rig):
    """``(pointer, library)`` of the extracted original that *family* is an outfit of, or None.

    The names only choose candidates, the longest family first (an outfit of an outfit prefers its parent);
    the bones prove the body: the first original whose clips map onto *rig* wins (``from_original``).
    An original that is missing, extracted without clips or on another body is simply not shared.
    """
    candidates = []
    for asset in skin_reuse.indexed_assets(root, extraction):
        try:
            report = skin_reuse.read_report(asset)
            relative = Path(asset).resolve().relative_to(Path(root).resolve()).as_posix()
            original = _family(asset, report)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        if report.get("game") == extraction and relative != "." and is_outfit(family, original):
            candidates.append((len(original), relative, asset))
    for _length, relative, asset in sorted(candidates, reverse=True):
        link = dict(asset=relative, label=Path(asset).name[:64], partial=True)
        library = shared_animations.from_original(str(root), link, rig)
        if library:
            return link, library
    return None
