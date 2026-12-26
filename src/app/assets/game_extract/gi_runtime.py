"""Genshin Impact archive validation on top of the shared Unity native extraction runtime."""

from pathlib import Path

from core.games.registry import extraction_profile
from . import unity_runtime

EXTRACTION = "gi"  # game-folder extraction id; also the persisted report `game`
_ASSET = extraction_profile(EXTRACTION).asset
PATHS = _ASSET.extraction_paths
MATERIALS = _ASSET.extraction_materials
BLOCK_DIRS = PATHS["block_dirs"]
DATA = BLOCK_DIRS[0].split("/", 1)[0]
# Discovery metadata has its own version; clip-only helper changes keep a ready index.
# gi-2 adds SkinnedMeshRenderer routes for facial curves; gi-3 keeps only character
# data plus the material and texture files their renderers lead to; gi-4 also keeps
# each family's skill objects for the name-paired preview; gi-5 adds the effect prefabs
# whose Follow component mounts those skill objects on a character point; gi-6 adds the
# static meshes under each such Animator and keeps the family's effect prefabs with them;
# gi-7 adds the meshes and plain effect clips of skill objects shared by name; gi-8 the prefabs named for a character
# token; gi-9 the legacy Animation prefabs; gi-10 keeps every family prefab's controllers and clips.
INDEX_VERSION = "gi-10-" + unity_runtime.PARSER_COMMIT[:12]


def label():
    return extraction_profile(EXTRACTION).label


def validate_folder(folder):
    return inventory(folder)[0]


def inventory(folder):
    requested = Path(folder).absolute()
    root = requested.resolve()
    if root != requested:
        raise ValueError(f"Choose the {label()} game folder containing {BLOCK_DIRS[0]}.")
    if not (root / BLOCK_DIRS[0]).is_dir():
        if (root / PATHS["unsupported_data"]).is_dir():
            raise ValueError(f"Only the global {label()} client layout ({DATA}) is supported.")
        raise ValueError(f"Choose the {label()} game folder containing {BLOCK_DIRS[0]}.")
    return root, archives(root)


def archives(root):
    root = Path(root).resolve()
    effective = {}
    for directory in unity_runtime.block_directories(root, BLOCK_DIRS):
        for sub in sorted(directory.iterdir()):
            if not sub.is_dir():
                continue
            if sub.is_symlink() or sub.is_junction():
                raise ValueError("Game archives must not use linked directories.")
            for file in sorted(sub.glob("*.blk")):
                if file.is_symlink() or not file.resolve().is_relative_to(root) or not file.is_file():
                    raise ValueError("Game archives must remain inside the selected game folder.")
                # Persistent files are processed last and replace StreamingAssets entries with the same relative path.
                effective[file.relative_to(directory).as_posix().casefold()] = file
    if not effective:
        raise ValueError(f"The selected {label()} installation contains no block archives.")
    return sorted(effective.values())


class Client(unity_runtime.Client):
    game_flag = "--gi"
    validate_folder = staticmethod(validate_folder)
