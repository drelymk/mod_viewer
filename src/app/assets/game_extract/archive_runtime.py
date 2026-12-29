"""Helper sessions for profile-driven Unreal archive games (a game profile's ``asset.unreal_archive``).

The profile names the engine version, the archive folders below the game folder and the content
root the helper maps to the virtual ``Client/Content/`` namespace. The helper receives that layout,
then the user-supplied AES key, in its first protocol requests: never on the command line.
"""

from dataclasses import asdict
import hashlib
import json
from pathlib import Path
from uuid import UUID

from app.settings.game_folders import AES_KEY_PATTERN
from core.games.asset_profiles import PreviewLimits
from core.games.registry import extraction_profile
from . import runtime


ARCHIVE_SUFFIXES = (".pak", ".utoc", ".ucas")
MAX_ARCHIVE_FILES = 20000
MAX_MAPPINGS_BYTES = 128 * 1024 * 1024
# Unreal mappings files start with this little-endian magic.
MAPPINGS_MAGIC = b"\xc4\x30"
MAX_KEY_MANIFEST_BYTES = 512 * 1024
MAX_DYNAMIC_KEYS = 2048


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
        main_key = validate_key(document["mainKey"])
        keys = {}
        for entry in entries:
            guid = UUID(entry["guid"])
            if not guid.int or guid.hex in keys:
                raise ValueError
            keys[guid.hex] = validate_key(entry["key"])
    except (OSError, ValueError, AttributeError, TypeError, KeyError, RecursionError):
        raise ValueError("The archive key manifest needs a valid main key and unique container keys.") from None
    return main_key, [{"guid": guid, "key": key} for guid, key in keys.items()]


def archive_inventory(root, folder, recursive):
    if not folder.is_dir():
        return {}
    if not folder.resolve().is_relative_to(root):
        raise ValueError("Game archives must remain inside the selected game folder.")
    archives = {}
    for directory, directories, files in folder.walk():
        for name in directories + files:
            path = directory / name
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
        candidates.extend(path for path in root.iterdir() if path.is_dir())
    first = spec.archive_folders[0]
    matches = []
    for candidate in candidates:
        canonical = candidate.resolve()
        if not canonical.is_relative_to(root):
            continue
        archives = archive_inventory(canonical, canonical / first, spec.recursive_for(first))
        if any(not name.lower().endswith(".ucas") for name in archives):
            matches.append((canonical, archives))
            if len(matches) > 1:
                break
    if len(matches) != 1:
        raise ValueError(f"Choose the {label} installation folder (the one containing {spec.archive_folders[0]}).")
    found, archives = matches[0]
    for relative in spec.archive_folders[1:]:
        archives.update(archive_inventory(found, found / relative, spec.recursive_for(relative)))
    return found, archives


def find_root(game_folder, spec, label):
    return installation(game_folder, spec, label)[0]


MAX_OVERLAY_CONTAINERS = 32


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


class BaseArchiveClient(runtime.Client):
    """Archive assets use the stored top mip from the main archives."""

    def command(self):
        return [str(self.executable), "--game", "archive", "--root", str(self.root), "--work", str(self.work)]

    def texture(self, package, destination, *, reference=None):
        return self._export_texture(package, destination, "base", reference)

    def preview_mesh(self, package, *, limits=PreviewLimits(), materials=()):
        """Consume the helper's single-use buffer before the next command."""
        from . import native, preview_mesh

        output = self.work / "preview.bin"
        try:
            result = self.call("previewMesh", path=package, limits=asdict(limits),
                               **({"materials": materials} if materials else {}))
            data = native.read_limited(output, limits.buffer_bytes, "Preview mesh")
            mesh = preview_mesh.decode(package, result, data, limits)
            imports = result.get("materialImports", [])
            if not isinstance(imports, list) or len(imports) > 4096 or any(
                    name is not None and name not in materials for name in imports):
                raise ValueError("Invalid material references.")
            if materials:
                mesh["material_imports"] = imports
            return mesh
        finally:
            output.unlink(missing_ok=True)


class PackageClient(BaseArchiveClient):
    keep_session_on_request_error = True

    def __init__(self, root, files, work, cancel):
        self.executable = runtime.ensure_runtime(cancel)
        self.root, self.work, self.cancel = root, work, cancel
        self.serial, self.process = 0, None
        self.files = files

    def mount(self, engine, *, mappings=None, soft_references=True, resolved=None):
        self.mappings = mappings
        self.call("standalone", files=self.files, engine=engine, mappings=mappings,
                  readContainerSoftReferences=soft_references, **({"resolvedPackages": resolved} if resolved else {}))


class PackageView:
    """A profile's package reader and the adapter that selects its character meshes and materials."""

    def __init__(self, extraction, assets, player_roots):
        self.extraction = extraction
        self.assets = assets
        self.player_roots = player_roots

    @property
    def spec(self):
        return extraction_profile(self.extraction).asset

    def signature(self, source, cancel):
        manifest = runtime.ensure_runtime(cancel).parent / "runtime.json"
        return {"layout": repr((self.spec.unreal_archive, self.spec.package_mods)), "helper": hashlib.sha256(manifest.read_bytes()).hexdigest()}

    def open_client(self, source, containers, work, cancel):
        spec = self.spec.package_mods
        client = PackageClient(Path(source["path"]), validate_overlay(containers), work, cancel)
        try:
            client.mount(spec.engine, mappings=source.get("mappings"),
                         soft_references=spec.read_container_soft_references, resolved=source.get("resolved_packages"))
            return client
        except BaseException:
            client.close()
            raise

    @staticmethod
    def direct_current(rig):
        from .package_rig import libraries_current
        return libraries_current(rig)

    def direct(self, client, plan, character, job):
        from .package_preview import preview
        preview(client, plan, character, job, self.assets)


class Client(BaseArchiveClient):
    """A helper session for one archive game installation, its key and optional mappings file."""

    def __init__(self, executable, game_folder, spec, label, key, mappings, work, cancel, *, key_manifest=None):
        self.executable, self.work, self.cancel = Path(executable), Path(work), cancel
        self.spec, self.label = spec, label
        self.root, self.archives = installation(game_folder, spec, label)
        self.mappings = validate_mappings(mappings) if mappings else None
        self._key, self._dynamic_keys = (
            read_key_manifest(key_manifest) if key_manifest else (validate_key(key), []))
        self.serial = 0
        self.process = None
        self._archive_options = {}
        self.rig_source = None

    def configure_archives(self, observed=None, *, trace=False):
        """Trace a full extraction or restrict a fresh helper to an indexed archive set."""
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
                recursive = [self.spec.recursive_for(folder) for folder in self.spec.archive_folders]
                super().call("layout", timeout=60, engine=self.spec.engine, contentRoot=self.spec.content_root,
                             folders=list(self.spec.archive_folders), recursive=recursive, mappings=self.mappings,
                             readContainerSoftReferences=self.spec.read_container_soft_references, **self._archive_options)
                key_request = {"key": self._key}
                if self._dynamic_keys:
                    key_request["dynamicKeys"] = self._dynamic_keys
                super().call("key", timeout=60, **key_request)
            return super().call(operation, timeout=timeout, **arguments)
        except runtime.ExtractionCancelled:
            raise
        except ValueError as error:
            if str(error).startswith("Game data could not be extracted."):
                raise ValueError(f"{self.label} data could not be read. Check the AES key and that the installation "
                                 "is complete.") from error
            raise
