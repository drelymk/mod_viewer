"""Helper sessions for profile-driven Unreal archive games (a game profile's ``asset.unreal_archive``).

The profile names the engine version, the archive folders below the game folder and the content
root the helper maps to the virtual ``Client/Content/`` namespace. The helper receives that layout,
then the user-supplied AES key, in its first protocol requests: never on the command line.
"""

import json
from pathlib import Path
from uuid import UUID

from . import nte_runtime, runtime


ARCHIVE_SUFFIXES = (".pak", ".utoc", ".ucas")
MAX_ARCHIVE_FILES = 20000
MAX_CANDIDATE_FOLDERS = 64
MAX_KEY_MANIFEST_BYTES = 512 * 1024
MAX_DYNAMIC_KEYS = 2048


def read_key_manifest(manifest):
    """Read the main key and normalize the explicitly identified container keys."""
    try:
        file = Path(manifest)
        if file.suffix.casefold() != ".json" or file.resolve(strict=True) != file:
            raise ValueError
        with file.open("rb") as stream:
            data = stream.read(MAX_KEY_MANIFEST_BYTES + 1)
        if len(data) > MAX_KEY_MANIFEST_BYTES:
            raise ValueError
        document = json.loads(data.decode("utf-8-sig"))
        entries = document.get("dynamicKeys") if isinstance(document, dict) else None
        if not isinstance(entries, list) or len(entries) > MAX_DYNAMIC_KEYS:
            raise ValueError
        main_key = nte_runtime.validate_key(document["mainKey"])
        keys = {}
        for entry in entries:
            guid = UUID(entry["guid"])
            if not guid.int or guid.hex in keys:
                raise ValueError
            keys[guid.hex] = nte_runtime.validate_key(entry["key"])
    except (OSError, ValueError, AttributeError, TypeError, KeyError, RecursionError):
        raise ValueError("The archive key manifest needs a valid main key and unique container keys.") from None
    return main_key, [{"guid": guid, "key": key} for guid, key in keys.items()]


def _folder(root, relative):
    return root.joinpath(*relative.split("/"))


def _archives(root, folder, recursive):
    if not folder.is_dir():
        return {}
    if not folder.resolve().is_relative_to(root):
        raise ValueError("Game archives must remain inside the selected game folder.")
    archives = {}
    for directory, _, _ in folder.walk():
        for path in directory.iterdir():
            if recursive and (path.is_symlink() or path.is_junction()) and path.is_dir():
                raise ValueError("Game archive subfolders must not be links.")
            if path.suffix.lower() in ARCHIVE_SUFFIXES and path.is_file():
                if not path.resolve().is_relative_to(root):
                    raise ValueError("Game archives must remain inside the selected game folder.")
                stat = path.stat()
                archives[path.relative_to(root).as_posix()] = (stat.st_size, stat.st_mtime_ns)
                if len(archives) > MAX_ARCHIVE_FILES:
                    raise ValueError("The game folder holds more archives than the extraction supports.")
        if not recursive:
            break
    return archives


def installation(game_folder, spec, label):
    """The installation folder and its archive inventory for *spec*.

    It must hold archives in the profile's first archive folder; every archive in the profile's
    folders must stay inside it (no link may lead elsewhere)."""
    requested = Path(game_folder).absolute()
    root = requested.resolve()
    if requested != root:
        raise ValueError("The selected game folder changed. Choose it again through the native picker.")
    candidates = [root]
    if root.is_dir():
        candidates += sorted(path for path in root.iterdir() if path.is_dir())[:MAX_CANDIDATE_FOLDERS]
    matches = []
    for candidate in candidates:
        canonical = candidate.resolve()
        if not canonical.is_relative_to(root):
            continue
        archives = _archives(canonical, _folder(canonical, spec.archive_folders[0]), spec.recursive_for(spec.archive_folders[0]))
        if any(not name.lower().endswith(".ucas") for name in archives):
            matches.append((canonical, archives))
    if len(matches) != 1:
        raise ValueError(f"Choose the {label} installation folder (the one containing {spec.archive_folders[0]}).")
    found, archives = matches[0]
    for relative in spec.archive_folders[1:]:
        archives.update(_archives(found, _folder(found, relative), spec.recursive_for(relative)))
    return found, archives


def find_root(game_folder, spec, label):
    return installation(game_folder, spec, label)[0]


class Client(runtime.Client):
    """A helper session for one archive game installation, its key and optional mappings file."""

    def __init__(self, executable, game_folder, spec, label, key, mappings, work, cancel, *, key_manifest=None):
        self.executable, self.work, self.cancel = Path(executable), Path(work), cancel
        self.spec, self.label = spec, label
        self.root, self.archives = installation(game_folder, spec, label)
        self.mappings = nte_runtime.validate_mappings(mappings) if mappings else None
        self._key, self._dynamic_keys = (
            read_key_manifest(key_manifest) if key_manifest else (nte_runtime.validate_key(key), []))
        self.serial = 0
        self.process = None
        self._archive_options = {}
        self.rig_source = None

    def command(self):
        return [str(self.executable), "--game", "archive", "--root", str(self.root), "--work", str(self.work)]

    def configure_archives(self, observed=None, *, trace=False):
        """Trace an index build or restrict a fresh helper to an indexed archive set."""
        if self.serial or not self.spec.selective_mount_base_folders:
            raise ValueError("This session cannot configure selective archive mounting.")
        options = {"traceArchives": trace}
        if observed is not None:
            mountable = {name.casefold(): name for name in self.archives if name.lower().endswith((".pak", ".utoc"))}
            if (not isinstance(observed, list) or not observed or len(observed) > 2048
                    or any(not isinstance(name, str) or name.casefold() not in mountable for name in observed)):
                raise ValueError("The archive trace does not match the current installation.")
            required = {name.casefold() for name in observed}
            prefixes = tuple(folder.casefold() + "/" for folder in self.spec.selective_mount_base_folders)
            subset = [name for key, name in mountable.items() if key in required or key.startswith(prefixes)]
            if len(subset) > 2048:
                raise ValueError("The character index does not contain a selective archive set.")
            options["archiveSubset"] = subset
        self.keep_session_on_request_error = True
        self._archive_options = options

    def call(self, operation, *, timeout=600, **arguments):
        try:
            if self.process is None and operation not in ("layout", "key"):
                if self.serial and self._archive_options:
                    raise ValueError("The indexed archive session stopped. Try the operation again.")
                runtime.Client.call(self, "layout", timeout=60, engine=self.spec.engine, contentRoot=self.spec.content_root,
                                    folders=list(self.spec.archive_folders), recursive=(
                                        [self.spec.recursive_for(folder) for folder in self.spec.archive_folders]
                                        if self.spec.non_recursive_archive_folders else self.spec.recursive_archives),
                                    mappings=self.mappings, readContainerSoftReferences=self.spec.read_container_soft_references,
                                    **self._archive_options)
                key_request = {"key": self._key}
                if self._dynamic_keys:
                    key_request["dynamicKeys"] = self._dynamic_keys
                runtime.Client.call(self, "key", timeout=60, **key_request)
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
