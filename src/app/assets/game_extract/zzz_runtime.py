"""ZZZ archive validation on top of the shared Unity native extraction runtime."""

from pathlib import Path

from core.games.registry import extraction_profile
from . import unity_runtime

EXTRACTION = "zzz"  # game-folder extraction id; also the persisted report `game`
# Runtime clip decoding can change without changing cached discovery metadata.
INDEX_VERSION = "zzz-4-" + unity_runtime.PARSER_COMMIT[:12]
_ASSET = extraction_profile(EXTRACTION).asset
PATHS = _ASSET.extraction_paths
MATERIALS = _ASSET.extraction_materials
BLOCK_DIRS = PATHS["block_dirs"]


def label():
    return extraction_profile(EXTRACTION).label


def validate_folder(folder):
    return inventory(folder)[0]


def inventory(folder):
    requested = Path(folder).absolute()
    root = requested.resolve()
    if root != requested or not (root / BLOCK_DIRS[0]).is_dir():
        raise ValueError(f"Choose the {label()} game folder containing {BLOCK_DIRS[0]}.")
    return root, archives(root)


def archives(root):
    root = Path(root).resolve()
    files = []
    for directory in unity_runtime.block_directories(root, BLOCK_DIRS):
        for file in directory.glob("*.blk"):
            if file.is_symlink() or not file.resolve().is_relative_to(root) or not file.is_file():
                raise ValueError("Game archives must remain inside the selected game folder.")
            files.append(file)
    if not files:
        raise ValueError(f"The selected {label()} installation contains no block archives.")
    return sorted(files)


class Client(unity_runtime.Client):
    game_flag = "--zzz"
    validate_folder = staticmethod(validate_folder)
