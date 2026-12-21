"""Neverness To Everness installation layout and helper session.

NTE archives are encrypted with a main key the user supplies and hold unversioned packages
that need a mappings (.usmap) file. The bundled helper receives the key only in its first
protocol request, never on the command line, and exposes NTE packages under the same virtual
``Client/Content/`` namespace as every other game.
"""

from pathlib import Path

from app.settings.game_folders import AES_KEY_PATTERN
from core.games.registry import extraction_profile
from . import runtime


EXTRACTION = "nte"
_ASSET = extraction_profile(EXTRACTION).asset
PATHS = _ASSET.extraction_paths
MATERIALS = _ASSET.extraction_materials
MAX_MAPPINGS_BYTES = 128 * 1024 * 1024
# Unreal mappings files start with this little-endian magic.
MAPPINGS_MAGIC = b"\xc4\x30"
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


def validate_key(key):
    if not isinstance(key, str) or not AES_KEY_PATTERN.fullmatch(key.strip()):
        raise ValueError("Enter the AES key as 0x followed by 64 hexadecimal digits.")
    return key.strip()


def validate_mappings(path):
    file = Path(path) if isinstance(path, str) and path else None
    if file is None or not file.is_absolute() or file.suffix.lower() != ".usmap":
        raise ValueError("Choose the game's .usmap mappings file.")
    try:
        if not file.is_file() or not 0 < file.stat().st_size <= MAX_MAPPINGS_BYTES:
            raise ValueError("Choose the game's .usmap mappings file.")
        with file.open("rb") as stream:
            if stream.read(2) != MAPPINGS_MAGIC:
                raise ValueError("The selected file is not an Unreal mappings (.usmap) file.")
    except OSError as error:
        raise ValueError("The mappings file could not be read.") from error
    return str(file.resolve())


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


class Client(runtime.Client):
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

    def texture(self, package, destination):
        """One Texture2D's stored top mip from the main archives: (file, description)."""
        result = self.call("export", kind="texture", path=package, outDir=str(destination), tier="base")
        files = self._files(result, destination)
        texture = result.get("texture")
        if (len(files) != 1 or not isinstance(texture, dict) or not isinstance(texture.get("format"), str)
                or not isinstance(texture.get("srgb"), bool)
                or any(type(texture.get(key)) is not int or not 0 < texture[key] <= 16384 for key in ("width", "height"))):
            raise ValueError("The game texture export is incomplete.")
        return files[0], texture
