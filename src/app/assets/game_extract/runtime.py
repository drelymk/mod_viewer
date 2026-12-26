"""Bundled, pinned direct CUE4Parse helper and one bounded extraction session."""

import copy
import hashlib
import json
import os
from pathlib import Path
from stat import S_ISREG
import subprocess
import time

from core.games.registry import extraction_profile
from .bundle import runtime_directory


EXTRACTION = "wuwa"  # game-folder extraction id; also the persisted report `game`
PARSER_COMMIT = "cb909733773daea9015a67f6955d6f2ec24d3629"
VERSION = "direct-27-" + PARSER_COMMIT[:12]
# Helper changes that leave discovery metadata unchanged keep existing game indexes valid.
INDEX_VERSION = "direct-4-" + PARSER_COMMIT[:12]
# Every game's packages appear under this virtual prefix, whatever the archive mount root is.
VIRTUAL_PREFIX = "Client/Content/"
MAX_RESPONSE = 32 * 1024 * 1024
MAX_EXPORT_BYTES = 160 * 1024 * 1024
MAX_WORK_BYTES = 4 * 1024 ** 3


class ExtractionCancelled(ValueError):
    pass


class SearchTruncated(ValueError):
    pass


class NativeRequestError(ValueError):
    """The helper answered but could not complete one request."""


def check_cancelled(cancel):
    if cancel.is_set():
        raise ExtractionCancelled("Extraction cancelled; existing Asset files were preserved.")


def clear_samples(work):
    """Remove native sample buffers; bounded jobs must not keep accumulating them."""
    for file in Path(work).glob("samples-*.bin"):
        file.unlink(missing_ok=True)


def list_packages(client, kind, folder, cancel):
    """Collect complete package searches, retaining direct entries on subdivision."""
    check_cancelled(cancel)
    try:
        return client.search("", kind, folder)
    except SearchTruncated:
        try:
            packages = client.search("", kind, folder, recursive=False)
        except SearchTruncated as error:
            raise SearchTruncated("Package discovery is incomplete: a folder exceeds the native search limit.") from error
        for name in client.folders(folder):
            packages += list_packages(client, kind, folder + "/" + name, cancel)
        return packages


def ensure_runtime(cancel, bundle=None):
    root = Path(bundle) if bundle else runtime_directory("game-extract", cancel)
    executable = root / "ModViewer.GameExtract.exe"
    check_cancelled(cancel)
    try:
        record = json.loads((root / "runtime.json").read_text(encoding="utf-8"))
        if record.get("version") != VERSION or record.get("parser") != PARSER_COMMIT:
            raise ValueError("Unsupported extraction runtime version.")
        files = record.get("files", {})
        required = {executable.name, "CUE4Parse.dll", "CUE4Parse-Conversion.dll", "CUE4Parse-Natives.dll",
                    "oodle-data-shared.dll", "zlib-ng2.dll", "vcruntime140.dll", "keys.json", "ModViewer.GameExtract.deps.json", "ModViewer.GameExtract.runtimeconfig.json"}
        if not isinstance(files, dict) or not required.issubset(files) or len(files) > 2000:
            raise ValueError("Incomplete extraction runtime manifest.")
        for relative, digest in files.items():
            check_cancelled(cancel)
            file = (root / relative).resolve()
            if not file.is_relative_to(root.resolve()) or not file.is_file():
                raise ValueError("Unsafe or missing extraction runtime file.")
            with file.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise ValueError("Extraction runtime checksum verification failed.")
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as error:
        raise ValueError("The bundled extraction helper is missing or incomplete. Rebuild it with tools/build_game_extract.py or reinstall the viewer.") from error
    return executable


def package_root(backend, key):
    return VIRTUAL_PREFIX + extraction_profile(backend).asset.extraction_paths[key]


def install_candidates(game_folder, paths):
    """Try profile descendants in order, then the directly selected directory."""
    requested = Path(game_folder).absolute()
    root = requested.resolve()
    if requested != root:
        raise ValueError("The selected game folder changed. Choose it again through the native picker.")
    for path in (*paths, "."):
        candidate = root / path
        if candidate.is_dir() and candidate.resolve().is_relative_to(root):
            yield root, candidate


def find_paks(game_folder):
    profile = extraction_profile(EXTRACTION)
    paths = profile.asset.extraction_paths["paks_candidates"]
    for root, candidate in install_candidates(game_folder, paths):
        archives = [p for p in candidate.iterdir() if p.suffix.lower() in (".pak", ".utoc") and p.is_file()]
        if any(not p.resolve().is_relative_to(root) for p in archives):
            raise ValueError("Game archives must remain inside the selected game folder.")
        if archives:
            return candidate
    raise ValueError(f"Choose the {profile.label} game folder containing {paths[0]}, or the Paks folder itself.")


class Client:
    keep_session_on_request_error = False

    def __init__(self, executable, game_folder, work, cancel):
        self.executable, self.work, self.cancel = Path(executable), Path(work), cancel
        self.paks = find_paks(game_folder)
        self.serial = 0
        self.process = None

    def command(self):
        return [str(self.executable), "--paks", str(self.paks), "--work", str(self.work)]

    def clone(self, work, cancel):
        """Another helper process for the same validated installation, with its own work directory."""
        other = copy.copy(self)
        other.work, other.cancel, other.serial, other.process = Path(work), cancel, 0, None
        return other

    def close(self):
        process, self.process = self.process, None
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait()
            if process.stdin:
                process.stdin.close()

    def _check_output_budget(self):
        total = 0
        # Windows directory entries already carry file sizes. Read fresh entries on every poll.
        pending = [os.fspath(self.work)]
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    check_cancelled(self.cancel)
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                            continue
                        info = entry.stat()
                    except FileNotFoundError:
                        continue  # The helper atomically renames response files while running.
                    if S_ISREG(info.st_mode):
                        total += info.st_size
                        if info.st_size > MAX_EXPORT_BYTES or total > MAX_WORK_BYTES:
                            raise ValueError("Native game exports exceeded the temporary output budget; "
                                             "existing Asset files were preserved.")

    def call(self, operation, *, timeout=600, **arguments):
        check_cancelled(self.cancel)
        self.serial += 1
        output = self.work / f"command-{self.serial}.json"
        try:
            self._check_output_budget()
            if self.process is None:
                self.process = subprocess.Popen(
                    self.command(),
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            request = json.dumps(dict(id=self.serial, op=operation, **arguments)).encode("utf-8") + b"\n"
            if len(request) > 256 * 1024:
                raise ValueError("The game extraction request is too large.")
            self.process.stdin.write(request)
            self.process.stdin.flush()
            deadline = time.monotonic() + timeout
            # Most reads answer in milliseconds; back off to the coarse interval for long exports.
            delay = .001
            while not output.is_file():
                check_cancelled(self.cancel)
                self._check_output_budget()
                if self.process.poll() is not None:
                    raise ValueError("The game extraction helper stopped unexpectedly.")
                if time.monotonic() > deadline:
                    raise ValueError("The game extraction tool timed out.")
                time.sleep(delay)
                delay = min(delay * 2, .05)
            check_cancelled(self.cancel)
            self._check_output_budget()
            if output.stat().st_size > MAX_RESPONSE:
                raise ValueError("The game extraction response is too large.")
            result = json.loads(output.read_text(encoding="utf-8-sig"))
            if not isinstance(result, dict):
                raise ValueError("The game extraction helper returned an invalid response.")
            if result.get("error"):
                raise NativeRequestError("Game data could not be extracted. Check that the installation is complete. A game update may require a newer Mod Viewer release with updated bundled keys or parser support.")
            return result
        except NativeRequestError:
            if operation in ("layout", "key") or not self.keep_session_on_request_error:
                self.close()
            raise
        except (OSError, json.JSONDecodeError) as error:
            self.close()
            raise ValueError("The game extraction helper returned an invalid response.") from error
        except BaseException:
            self.close()
            raise
        finally:
            output.unlink(missing_ok=True)

    def search(self, query, kind, under, *, recursive=True):
        if query and not query[0].isalnum():
            raise ValueError("Use a character name beginning with a letter or number.")
        result = self.call("search", query=query, type=kind, under=under, recursive=recursive)
        if result.get("truncated"):
            raise SearchTruncated("The game search is too broad. Use a more specific character name.")
        packages = [row["path"] for row in result.get("results", [])]
        if any(not isinstance(package, str) or not package.startswith(VIRTUAL_PREFIX) for package in packages):
            raise ValueError("The game search returned unsupported package identities.")
        return packages

    def names(self, package):
        """The strings of a package's name table (bounded)."""
        names = self.call("names", path=package).get("names")
        if not isinstance(names, list) or len(names) > 65536 or any(not isinstance(name, str) or len(name) > 1024 for name in names):
            raise ValueError("The game name table is unsupported.")
        return names

    def folders(self, folder):
        result = self.call("folders", folder=folder)
        names = result.get("folders", [])
        if not isinstance(names, list) or any(not isinstance(name, str) or "/" in name or "\\" in name or name in ("", ".", "..") for name in names):
            raise ValueError("The game folder listing returned unsupported names.")
        return names

    @staticmethod
    def _files(result, destination):
        files = [Path(file).resolve() for file in result.get("rootFiles", [])]
        if not files or any(not p.is_file() or not p.is_relative_to(Path(destination).resolve()) for p in files):
            raise ValueError("The game export did not produce a contained output file.")
        return files

    def export(self, kind, package, destination, format=None):
        self._format(kind, format)
        result = self.call("export", kind=kind, path=package, outDir=str(destination))
        return self._files(result, destination)

    def batch(self, kind, packages, destination, format=None):
        self._format(kind, format)
        files = {}
        for start in range(0, len(packages), 500):
            chunk = packages[start:start + 500]
            result = self.call("batch", kind=kind, paths=chunk, outDir=str(destination))
            items = result.get("items", [])
            if len(items) != len(chunk) or {item.get("path") for item in items} != set(chunk):
                raise ValueError("The game batch returned incomplete package identities.")
            for item in items:
                if item.get("state") == "completed":
                    self._files(item, destination)
                files[item["path"]] = item
        return files

    def texture(self, package, destination, tier):
        """One Texture2D's stored top mip from a quality-tier archive: (file, description)."""
        if tier not in ("HD", "UHD"):
            raise ValueError("Unsupported game texture tier.")
        # An absent tier fails here: a helper error would restart the helper for every texture.
        if not (self.paks.parent / tier).is_dir():
            raise ValueError("The game texture tier is not installed.")
        return self._export_texture(package, destination, tier)

    def _export_texture(self, package, destination, tier, reference=None):
        selector = {} if reference is None else dict(exportIndex=reference[0], exportName=reference[1])
        result = self.call("export", kind="texture", path=package, outDir=str(destination), tier=tier, **selector)
        if result.get("textureError") == "missing":
            raise ValueError("The referenced Texture2D export was not found.")
        if result.get("textureError") == "ambiguous":
            raise ValueError("Multiple Texture2D exports match the material reference.")
        files = self._files(result, destination)
        texture = result.get("texture")
        if (len(files) != 1 or not isinstance(texture, dict) or not isinstance(texture.get("format"), str)
                or not isinstance(texture.get("srgb"), bool)
                or any(type(texture.get(key)) is not int or not 0 < texture[key] <= 16384 for key in ("width", "height"))):
            raise ValueError("The game texture export is incomplete.")
        return files[0], texture

    @staticmethod
    def _format(kind, format):
        if kind not in ("json", "mesh", "anim", "additive") or format not in (None, {"mesh": "ueformat", "anim": "psa"}.get(kind)):
            raise ValueError("Unsupported game extraction format.")
