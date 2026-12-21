"""Helper sessions for profile-driven Unreal archive games (a game profile's ``asset.unreal_archive``).

The profile names the engine version, the archive folders below the game folder and the content
root the helper maps to the virtual ``Client/Content/`` namespace. The helper receives that layout,
then the user-supplied AES key, in its first protocol requests: never on the command line.
"""

from pathlib import Path

from . import nte_runtime, runtime


ARCHIVE_SUFFIXES = (".pak", ".utoc", ".ucas")
MAX_ARCHIVE_FILES = 20000
MAX_CANDIDATE_FOLDERS = 64


def _folder(root, relative):
    return root.joinpath(*relative.split("/"))


def _archives(root, folder, recursive):
    if not folder.is_dir():
        return False
    if not folder.resolve().is_relative_to(root):
        raise ValueError("Game archives must remain inside the selected game folder.")
    count = 0
    mountable = False
    for directory, _, _ in folder.walk():
        for path in directory.iterdir():
            if recursive and (path.is_symlink() or path.is_junction()) and path.is_dir():
                raise ValueError("Game archive subfolders must not be links.")
            if path.suffix.lower() in ARCHIVE_SUFFIXES and path.is_file():
                if not path.resolve().is_relative_to(root):
                    raise ValueError("Game archives must remain inside the selected game folder.")
                count += 1
                mountable |= path.suffix.lower() != ".ucas"
                if count > MAX_ARCHIVE_FILES:
                    raise ValueError("The game folder holds more archives than the extraction supports.")
        if not recursive:
            break
    return mountable


def find_root(game_folder, spec, label):
    """The installation folder for *spec*: the chosen folder or one of its child folders.

    It must hold archives in the profile's first archive folder; every archive in the profile's
    folders must stay inside it (no link may lead elsewhere)."""
    requested = Path(game_folder).absolute()
    root = requested.resolve()
    if requested != root:
        raise ValueError("The selected game folder changed. Choose it again through the native picker.")
    candidates = [root]
    if root.is_dir():
        candidates += sorted(path for path in root.iterdir() if path.is_dir())[:MAX_CANDIDATE_FOLDERS]
    matches = [candidate for candidate in candidates if candidate.resolve().is_relative_to(root)
               and _archives(candidate.resolve(), _folder(candidate, spec.archive_folders[0]), spec.recursive_archives)]
    if len(matches) != 1:
        raise ValueError(f"Choose the {label} installation folder (the one containing {spec.archive_folders[0]}).")
    found = matches[0].resolve()
    for relative in spec.archive_folders[1:]:
        _archives(found, _folder(found, relative), spec.recursive_archives)
    return found


class Client(runtime.Client):
    """A helper session for one archive game installation, its key and optional mappings file."""

    def __init__(self, executable, game_folder, spec, label, key, mappings, work, cancel):
        self.executable, self.work, self.cancel = Path(executable), Path(work), cancel
        self.spec, self.label = spec, label
        self.root = find_root(game_folder, spec, label)
        self.mappings = nte_runtime.validate_mappings(mappings) if mappings else None
        self._key = nte_runtime.validate_key(key)
        self.serial = 0
        self.process = None

    def command(self):
        return [str(self.executable), "--game", "archive", "--root", str(self.root), "--work", str(self.work)]

    def call(self, operation, *, timeout=600, **arguments):
        try:
            if self.process is None and operation not in ("layout", "key"):
                runtime.Client.call(self, "layout", timeout=60, engine=self.spec.engine, contentRoot=self.spec.content_root,
                                    folders=list(self.spec.archive_folders), recursive=self.spec.recursive_archives,
                                    mappings=self.mappings)
                runtime.Client.call(self, "key", timeout=60, key=self._key)
            return runtime.Client.call(self, operation, timeout=timeout, **arguments)
        except runtime.ExtractionCancelled:
            raise
        except ValueError as error:
            if str(error).startswith("Game data could not be extracted."):
                raise ValueError(f"{self.label} data could not be read. Check the AES key and that the installation "
                                 "is complete.") from error
            raise

    # Textures live in the main archives (no quality tiers).
    texture = nte_runtime.Client.texture
