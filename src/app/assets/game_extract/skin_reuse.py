"""Find the original character an outfit mesh shares its Skeleton with.

Some games ship alternate outfits as extra skeletal meshes on the original character's Skeleton,
whose clips live beside that Skeleton. Such a skin never converts clips: its Asset stores the rig and
a pointer to the original's extracted Asset, whose clips are read in place and mapped onto the skin's
bones at load (see ``shared_animations.from_original``).
"""

import json
from pathlib import Path

from app.assets import index as asset_index, paths, shared_animations
from core.games.registry import extraction_profile


def borrows(skeleton, mesh_package):
    """Whether a mesh declares a Skeleton that sits in another folder than the mesh itself.

    A character's own mesh and its Skeleton share one folder in both Unreal games; an outfit on
    another outfit's rig keeps its mesh in its own folder and points at the original's. An outfit
    with a Skeleton of its own (WuWa outfits often ship one) is not a skin: it keeps its own clips.
    """
    return skeleton.rsplit("/", 1)[0] != mesh_package.rsplit("/", 1)[0]


def indexed_assets(root, extraction):
    """Every indexed Asset folder of the game using *extraction* below the Asset Folder *root*."""
    try:
        records = (asset_index.load_index(extraction_profile(extraction).asset_type, root) or {}).get("assets", ())
    except (OSError, ValueError):
        return []
    folders = [paths.safe_asset_dir(root, str(record.get("path", ""))) if isinstance(record, dict) else None for record in records]
    return [Path(folder) for folder in folders if folder]


def read_report(asset):
    """An extracted Asset's ``RigExtraction.json`` (bounded), or ``{}`` when it has none."""
    file = paths.safe_asset_path(str(asset), "RigExtraction.json")
    if not file or Path(file).stat().st_size > 4 * 1024 * 1024:
        return {}
    report = json.loads(Path(file).read_text(encoding="utf-8-sig"))
    return report if isinstance(report, dict) else {}


def find_original(root, candidates, skeleton, rig, name):
    """``(pointer, library)`` of an extracted original on *skeleton* that can play on *rig*.

    An original is an Asset below *root* whose own extraction matched a mesh in the Skeleton's folder;
    skins that borrowed the Skeleton are never originals. Raises when the original (called *name* in
    messages) has not been extracted, or its rig or animation library cannot serve this skin.
    """
    folder = skeleton.rsplit("/", 1)[0]
    matched = False
    for asset in candidates:
        try:
            report = read_report(asset)
            relative = Path(asset).resolve().relative_to(Path(root).resolve()).as_posix()
        except (OSError, ValueError):
            continue
        if report.get("skeleton") != skeleton or str(report.get("mesh", "")).rsplit("/", 1)[0] != folder or relative == ".":
            continue
        matched = True
        link = dict(asset=relative, label=Path(asset).name[:64])
        library = shared_animations.from_original(str(root), link, rig)
        if library:
            return link, library
    if matched:
        raise ValueError(f"The extracted '{name}' cannot be used for this skin: its rig or animation library does not match. "
                         f"Re-extract '{name}', then retry.")
    raise ValueError(f"This skin uses the skeleton and animations of '{name}'. "
                     f"Extract the rig and animations of '{name}' first, in this Asset Folder, then extract this skin.")
