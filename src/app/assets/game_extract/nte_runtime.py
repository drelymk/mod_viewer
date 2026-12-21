"""Neverness To Everness installation layout and helper session.

NTE archives are encrypted with a main key the user supplies and hold unversioned packages
that need a mappings (.usmap) file. The bundled helper receives the key only in its first
protocol request, never on the command line, and exposes NTE packages under the same virtual
``Client/Content/`` namespace as every other game.
"""

from pathlib import Path

from core.games.registry import extraction_profile
from . import runtime
from .archive_runtime import BaseArchiveClient, validate_key, validate_mappings


EXTRACTION = "nte"
_ASSET = extraction_profile(EXTRACTION).asset
PATHS = _ASSET.extraction_paths
MATERIALS = _ASSET.extraction_materials
MAX_OVERLAY_CONTAINERS = 32


def _label():
    return extraction_profile(EXTRACTION).label


def _has_archives(folder):
    return folder.is_dir() and any(p.suffix.lower() in (".pak", ".utoc") and p.is_file() for p in folder.iterdir())


def find_content(game_folder):
    """Resolve the content directory from the selected installation or a supported descendant."""
    paths = PATHS["content_candidates"]
    base, patch = PATHS["archive_dirs"]
    for root, candidate in runtime.install_candidates(game_folder, paths):
        paks = candidate / base
        if not paks.resolve().is_relative_to(root):
            raise ValueError("Game archives must remain inside the selected game folder.")
        if not _has_archives(paks):
            continue
        for folder in (paks, candidate / patch):
            if folder.is_dir() and (not folder.resolve().is_relative_to(root)
                                    or any(not p.resolve().is_relative_to(root) for p in folder.iterdir())):
                raise ValueError("Game archives must remain inside the selected game folder.")
        return candidate
    raise ValueError(f"Choose the {_label()} installation folder (the one containing {paths[0]}/{base}).")


def validate_overlay(containers):
    """Absolute ``.utoc`` paths of unencrypted mod containers, each with its ``.ucas`` beside it."""
    paths = tuple(containers)
    if len(paths) > MAX_OVERLAY_CONTAINERS:
        raise ValueError(f"Choose at most {MAX_OVERLAY_CONTAINERS} package mod containers.")
    checked = []
    for value in paths:
        toc = Path(value) if isinstance(value, (str, Path)) else None
        if toc is None or not toc.is_absolute() or toc.suffix.lower() != ".utoc":
            raise ValueError("A package mod container must be an absolute .utoc path.")
        for file in (toc, toc.with_suffix(".ucas")):
            if file.is_symlink() or not file.is_file():
                raise ValueError("A package mod container is missing its files.")
        checked.append(str(toc))
    return tuple(checked)


class Client(BaseArchiveClient):
    """A helper session for one NTE installation, key and mappings file.

    ``overlay`` lists mod containers the helper mounts above every game archive (view-only)."""

    def __init__(self, executable, game_folder, mappings, key, work, cancel, overlay=()):
        self.executable, self.work, self.cancel = Path(executable), Path(work), cancel
        self.paks = find_content(game_folder)
        self.mappings = validate_mappings(mappings)
        self._key = validate_key(key)
        self.overlay = validate_overlay(overlay)
        self.serial = 0
        self.process = None

    def command(self):
        return [str(self.executable), "--game", "nte", "--content", str(self.paks),
                "--mappings", self.mappings, "--work", str(self.work)]

    def call(self, operation, *, timeout=600, **arguments):
        try:
            if self.process is None and operation != "key":
                super().call("key", timeout=60, key=self._key)
                if self.overlay:
                    super().call("overlay", timeout=60, containers=list(self.overlay))
            return super().call(operation, timeout=timeout, **arguments)
        except runtime.ExtractionCancelled:
            raise
        except ValueError as error:
            if str(error).startswith("Game data could not be extracted."):
                raise ValueError(f"{_label()} data could not be read. Check the AES key, that the mappings file matches "
                                 "the installed game version, and that the installation is complete.") from error
            raise

    def preview_mesh(self, package):
        """Consume the helper's single-use buffer before the next command."""
        from . import native, nte_preview_mesh

        output = self.work / "preview.bin"
        result = self.call("previewMesh", path=package)
        try:
            data = native.read_limited(output, native.MAX_MESH_BYTES, "Preview mesh")
            return nte_preview_mesh.decode(package, result, data)
        finally:
            output.unlink(missing_ok=True)
