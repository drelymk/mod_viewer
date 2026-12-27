"""Native game-folder grants, extraction jobs and atomic Asset sidecar installs."""

import hashlib
from pathlib import Path
import shutil
import tempfile
import threading
import uuid

import webview

from app.assets import opacity as asset_opacity
from app.assets import paths as asset_paths
from app.assets.game_extract import archive_runtime, backends
from core.games.registry import asset_spec
from app.assets.game_extract.component_textures import ASSET_FILES
from app.assets.game_extract.runtime import ExtractionCancelled, check_cancelled
from app.assets.permissions import inherit_directory_permissions
from app.settings import config, game_folders

_OUTPUTS = ("Rig.json", "Animation", "RigExtraction.json")
# Written only by games whose rig extraction reads component materials; an Asset that already has one keeps it otherwise.
_OPTIONAL_OUTPUTS = (asset_opacity.FILENAME,)
_RETIRED = ("GameTextures", asset_opacity.LEGACY_FILENAME)


def sidecar_revision(asset):
    result = {}
    for name in (*_OUTPUTS, *_OPTIONAL_OUTPUTS, *_RETIRED):
        path = Path(asset) / name
        if path.is_symlink():
            raise ValueError("Rig extraction cannot replace linked sidecars.")
        files = list(path.rglob("*")) if path.is_dir() else [path] if path.exists() else []
        if len(files) > 4096:
            raise ValueError("The existing rig/animation library is too large.")
        for file in files:
            if file.is_symlink():
                raise ValueError("Rig extraction cannot replace linked sidecars.")
            if file.is_file():
                with file.open("rb") as stream:
                    result[str(file.relative_to(asset))] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def install_package(asset, output, stage):
    """Install the sidecars and the staged Asset files together, retaining recovery data if rollback fails."""
    asset, output, stage = Path(asset).resolve(), Path(output).resolve(), Path(stage).resolve()
    if not output.is_relative_to(stage) or stage.parent != asset.parent:
        raise ValueError("Rig staging must be beside its Asset on the destination volume.")
    backup = stage / "previous"
    backup.mkdir()
    installed, saved = [], []
    try:
        # An Asset made from a temp-staged directory keeps that owner-only protected ACL, and
        # sidecars published into it would inherit it; restore the Asset's own inheritance first.
        try:
            inherit_directory_permissions(asset, recursive=False)
        except OSError:
            # An Asset folder this account may not reset (owned by another account) keeps its own ACL;
            # the sidecars still inherit it and are reset individually below.
            pass
        names = [*_OUTPUTS, *(name for name in _OPTIONAL_OUTPUTS if (output / name).exists())]
        for name in _RETIRED if asset_opacity.FILENAME in names else ():
            stale = asset / name
            if stale.is_symlink():
                raise ValueError("Rig extraction output changed before installation.")
            if stale.exists():
                stale.rename(backup / name)
                saved.append((stale, backup / name))
        moves = [(output / name, asset / name, backup / name) for name in names]
        files = output / ASSET_FILES
        for source in sorted(files.rglob("*")) if files.is_dir() else ():
            if source.is_dir():
                continue
            relative = source.relative_to(files)
            target = asset / relative
            # A staged file goes into an existing object folder reached without links, never a new one.
            if not target.parent.is_dir() or target.parent.resolve() != asset.joinpath(*relative.parts[:-1]):
                raise ValueError("Rig extraction output changed before installation.")
            moves.append((source, target, backup / ASSET_FILES / relative))
        for source, target, held in moves:
            if target.is_symlink() or source.is_symlink() or not source.exists():
                raise ValueError("Rig extraction output changed before installation.")
            if target.exists():
                held.parent.mkdir(parents=True, exist_ok=True)
                target.rename(held)
                saved.append((target, held))
            source.rename(target)
            installed.append((target, source))
            inherit_directory_permissions(target)
    except BaseException:
        try:
            for target, source in reversed(installed):
                target.rename(source)
            for target, held in reversed(saved):
                held.rename(target)
        except OSError as error:
            raise ValueError(f"Rig installation could not be rolled back. Recovery files were retained in {stage}.") from error
        raise


class RigExtraction:
    def __init__(self, selection):
        self._selection = selection
        self._lock = threading.RLock()
        self._games, self._mappings, self._jobs = {}, {}, {}
        self._key_manifests = {}
        self._active = None

    def _remember(self, grants, path, kind):
        token = uuid.uuid4().hex
        with self._lock:
            if len(grants) >= 16:
                grants.pop(next(iter(grants)))
            grants[token] = {"path": path, "kind": kind}
        return {"token": token, "path": path, "kind": kind}

    def _grant(self, folder, kind):
        folder = Path(folder).resolve()
        backends.validate_folder(kind, folder)
        return self._remember(self._games, str(folder), kind)

    def _grant_mappings(self, path, kind):
        return self._remember(self._mappings, archive_runtime.validate_mappings(path), kind)

    def _grant_key_manifest(self, path, kind):
        archive_runtime.read_key_manifest(path)
        return self._remember(self._key_manifests, path, kind)

    def pick_game(self, window, kind, persist=True):
        backends.backend_for(kind)
        result = window.create_file_dialog(webview.FileDialog.FOLDER)
        if not result:
            return None
        granted = self._grant(result[0], kind)
        if persist:
            try:
                # A folder chosen for extraction becomes the Settings folder, so it is added or updated there.
                game_folders.save_game_folder(kind, granted["path"])
            except (OSError, ValueError):
                pass
        return granted

    def pick_mappings(self, window, kind):
        backends.require_backend(kind)
        result = window.create_file_dialog(webview.FileDialog.OPEN, file_types=("Unreal mappings (*.usmap)",))
        if not result:
            return None
        return self._grant_mappings(result[0], kind)

    def mappings_path(self, kind, token):
        """The validated path of a mappings file the native picker granted for *kind*."""
        with self._lock:
            mappings = self._mappings.get(token) if isinstance(token, str) else None
        if not mappings or mappings["kind"] != kind:
            raise ValueError("Choose the game's mappings file through the native picker first.")
        return archive_runtime.validate_mappings(mappings["path"])

    def pick_key_manifest(self, window, kind):
        backends.require_backend(kind)
        spec = asset_spec(kind)
        if "key_manifest" not in (*spec.folder_fields, *spec.settings_fields):
            raise ValueError("This game does not use an AES key file.")
        result = window.create_file_dialog(webview.FileDialog.OPEN, file_types=("AES key files (*.json)",))
        if not result:
            return None
        return self._grant_key_manifest(str(Path(result[0]).resolve(strict=True)), kind)

    def key_manifest_path(self, kind, token):
        with self._lock:
            grant = self._key_manifests.get(token) if isinstance(token, str) else None
        if not grant or grant["kind"] != kind:
            raise ValueError("Choose the game's AES key file through the native picker first.")
        archive_runtime.read_key_manifest(grant["path"])
        return grant["path"]

    def saved_source(self, kind):
        """Grants for the saved game folder and mappings, plus the saved AES key (None when unavailable)."""
        backends.require_backend(kind)
        try:
            saved = game_folders.load_game_source(kind)
        except (OSError, ValueError):
            saved = dict(path=None, key=None, mappings=None)
        folder = mappings = None
        try:
            folder = self._grant(saved["path"], kind) if saved["path"] else None
        except (OSError, ValueError):
            folder = None
        try:
            mappings = self._grant_mappings(saved["mappings"], kind) if saved["mappings"] else None
        except (OSError, ValueError):
            mappings = None
        source = {"folder": folder, "mappings": mappings, "key": saved["key"]}
        spec = asset_spec(kind)
        if "key_manifest" in (*spec.folder_fields, *spec.settings_fields):
            source.update(key=None, keyManifest=None)
            try:
                if saved.get("key_manifest"):
                    source["keyManifest"] = self._grant_key_manifest(saved["key_manifest"], kind)
            except (OSError, ValueError):
                pass
        return source

    def saved_source_values(self, kind):
        """The validated saved ``{"path", "mappings", "key"}`` of a game source, or a ValueError.

        ``mappings`` is None for a game whose profile does not ask for one or leaves it optional and unset."""
        backends.require_backend(kind)
        saved = game_folders.load_game_source(kind)
        spec = asset_spec(kind)
        fields = spec.folder_fields
        needs_mappings = spec.requires("mappings")
        needs_manifest = "key_manifest" in fields
        if needs_manifest and (not saved["path"] or not saved.get("key_manifest")):
            raise ValueError("Choose the game folder and AES key file for this Asset Folder first.")
        if not saved["path"] or (not needs_manifest and not saved["key"]) or (needs_mappings and not saved["mappings"]):
            raise ValueError("Choose the game folder, mappings file and AES key for this Asset Folder first."
                             if needs_mappings else "Choose the game folder and AES key for this Asset Folder first.")
        backends.validate_folder(kind, saved["path"])
        mappings = saved["mappings"] if "mappings" in fields else None
        source = {"path": saved["path"], "mappings": archive_runtime.validate_mappings(mappings) if mappings else None,
                  "key": None if needs_manifest else archive_runtime.validate_key(saved["key"])}
        if needs_manifest:
            source["key_manifest"] = saved["key_manifest"]
        return source

    def resolve_source(self, kind, folder_token, mappings_token, key, key_manifest_token=None):
        """Validated ``{"path", "mappings", "key"}`` for a game-source form; tokens must match *kind*.

        A game whose profile does not ask for a mappings file, or leaves it optional and unchosen, takes none
        (``mappings`` is None)."""
        backends.require_backend(kind)
        with self._lock:
            folder = self._games.get(folder_token) if isinstance(folder_token, str) else None
        if not folder or folder["kind"] != kind:
            raise ValueError("Choose the game folder through the native picker first.")
        spec = asset_spec(kind)
        fields = spec.folder_fields
        wants_mappings = spec.requires("mappings") or ("mappings" in fields and mappings_token is not None)
        mappings = self.mappings_path(kind, mappings_token) if wants_mappings else None
        backends.validate_folder(kind, folder["path"])
        if "key_manifest" in fields:
            return {"path": folder["path"], "mappings": mappings, "key": None,
                    "key_manifest": self.key_manifest_path(kind, key_manifest_token)}
        return {"path": folder["path"], "mappings": mappings, "key": archive_runtime.validate_key(key)}

    def saved_game(self, kind):
        """Grant the folder saved in Settings, which was chosen through the native picker."""
        try:
            folder = game_folders.load_game_folders().get(kind)
            return self._grant(folder, kind) if folder and Path(folder).is_dir() else None
        except (OSError, ValueError):
            return None

    def index_status(self, kind):
        try:
            backend = backends.backend_for(kind)
            if backend is None:
                return {"state": "unsupported", "meshes": 0}
            folder = game_folders.load_game_folders().get(kind)
            if not folder or not Path(folder).is_dir():
                return {"state": "none", "meshes": 0}
            return backend.index_status(folder)
        except (OSError, ValueError):
            return {"state": "none", "meshes": 0}

    def _begin(self):
        with self._lock:
            if self._active:
                raise ValueError("A game extraction or indexing job is already running.")
            if len(self._jobs) >= 32:
                self._jobs.pop(next(iter(self._jobs)))
            job_id = uuid.uuid4().hex
            self._jobs[job_id] = dict(status="running", phase="prepare", current=0, total=0, cancel=threading.Event())
            self._active = job_id
            return job_id

    def start_index(self, kind):
        """Build the index of the Settings game folder in the background."""
        try:
            backend = backends.require_backend(kind)
            folder = game_folders.load_game_folders().get(kind)
            if not folder or not Path(folder).is_dir():
                raise ValueError("Choose this game's folder in Settings first.")
            game = str(Path(folder).resolve())
            backends.validate_folder(kind, game)
            job_id = self._begin()
            threading.Thread(target=self._run_index, args=(job_id, game, backend, kind), daemon=True).start()
            return {"job_id": job_id, "status": "running"}
        except (OSError, ValueError, TypeError) as error:
            return backends.error_response(error)

    def _run_index(self, job_id, game, backend, kind):
        stage = None
        client = None
        with self._lock:
            cancel = self._jobs[job_id]["cancel"]

        def progress(phase, current=0, total=0):
            with self._lock:
                self._jobs[job_id].update(phase=phase, current=current, total=total)
            check_cancelled(cancel)

        try:
            progress("tools")
            stage = Path(tempfile.mkdtemp(prefix="mod-viewer-index-"))
            if hasattr(backend, "rebuild_characters"):
                source = self.saved_source_values(kind)
                if Path(source["path"]).resolve() != Path(game):
                    raise ValueError("The selected game folder changed. Try again.")
                progress("index")
                characters = backend.rebuild_characters(source, stage, cancel)
                result = {"characters": len(characters), "meshes": sum(len(row["meshes"]) for row in characters)}
            else:
                client = backend.open_client(game, stage, cancel)
                _, count = backend.build_index(client, game, progress, cancel)
                result = {"meshes": count}
            with self._lock:
                self._jobs[job_id].update(status="complete", phase="complete", result=result)
        except ExtractionCancelled as error:
            with self._lock:
                self._jobs[job_id].update(status="cancelled", error=str(error))
        except Exception as error:
            message = str(error) if isinstance(error, ValueError) else "The game index could not be built."
            with self._lock:
                self._jobs[job_id].update(status="error", error=message)
        finally:
            if client is not None:
                client.close()
            if stage is not None:
                shutil.rmtree(stage, ignore_errors=True)
            with self._lock:
                self._active = None

    def start(self, folder, game_token, query=None):
        try:
            selected, entry, _, record = self._selection(folder)
            backend = backends.require_backend(entry["type"])
            target = Path(asset_paths.safe_asset_dir(entry["path"], record["path"]) or "")
            if not target.is_absolute() or not target.is_dir():
                raise ValueError("Select an indexed Asset folder.")
            query = target.name if query is None else query
            if (not isinstance(query, str) or not 1 <= len(query.strip()) <= 100
                    or not query.strip()[0].isalnum() or any(ord(c) < 32 for c in query)):
                raise ValueError("Enter a character name beginning with a letter or number, at most 100 characters long.")
            with self._lock:
                game = self._games.get(game_token) if isinstance(game_token, str) else None
                if not game or game["kind"] != entry["type"]:
                    raise ValueError("Choose the game folder through the native picker first.")
                game = game["path"]
                if target.resolve().is_relative_to(Path(game)) or Path(game).is_relative_to(target.resolve()):
                    raise ValueError("The Asset and game installation must be separate folders.")
                job_id = self._begin()
            threading.Thread(target=self._run, args=(job_id, selected, entry, record, game, query.strip(), backend), daemon=True).start()
            return {"job_id": job_id, "status": "running"}
        except (OSError, ValueError, TypeError) as error:
            return backends.error_response(error)

    def status(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id) if isinstance(job_id, str) else None
            return {key: value for key, value in job.items() if key != "cancel"} if job else {"error": "That extraction job is unavailable."}

    def cancel(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id) if isinstance(job_id, str) else None
            if not job or job["status"] != "running" or job["phase"] == "install":
                return {"cancelled": False}
            job["cancel"].set()
            return {"cancelled": True}

    def _run(self, job_id, selected, entry, record, game, query, backend):
        stage = None
        client = None
        committed = False
        with self._lock:
            cancel = self._jobs[job_id]["cancel"]

        def progress(phase, current=0, total=0):
            with self._lock:
                self._jobs[job_id].update(phase=phase, current=current, total=total)
            check_cancelled(cancel)

        try:
            asset = Path(asset_paths.safe_asset_dir(entry["path"], record["path"]) or "")
            if not asset.is_absolute():
                raise ValueError("The selected Asset is no longer available.")
            original = sidecar_revision(asset)
            _, geometry = backend.capture(entry["path"], record)
            progress("tools")
            stage = Path(tempfile.mkdtemp(prefix=".rig-extract-", dir=asset.parent))
            work = stage / "work"
            work.mkdir()
            output = stage / "output"
            client = backend.open_client(game, work, cancel)
            try:
                index = backend.ensure_index(client, game, progress, cancel)
            except ExtractionCancelled:
                raise
            except Exception:
                if getattr(backend, "requires_index", False):
                    raise
                # The index is only an accelerator; native searches remain correct without it.
                index = None
            result, fingerprints = backend.build(client, entry["path"], record, output, query, progress, cancel, index)
            check_cancelled(cancel)
            with config.transaction():
                current, current_entry, _, current_record = self._selection(selected)
                if (current != selected or current_entry != entry or current_record != record
                        or sidecar_revision(asset) != original or fingerprints != geometry):
                    raise ValueError("The Asset changed during extraction. Reload it and retry.")
                for file, digest in geometry.items():
                    with open(file, "rb") as stream:
                        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                            raise ValueError("The captured Asset geometry changed during extraction.")
                progress("install")
                install_package(asset, output, stage)
                committed = True
            with self._lock:
                self._jobs[job_id].update(status="complete", phase="complete", result={
                    key: result[key] for key in ("bones", "clips", "imported", "secondary", "skipped")}, path=selected)
        except ExtractionCancelled as error:
            with self._lock:
                self._jobs[job_id].update(status="cancelled", error=str(error))
        except (OSError, ValueError, KeyError, TypeError) as error:
            # Do not expose raw native logs, configuration or credentials.
            message = str(error) if isinstance(error, ValueError) else "Rig extraction failed; existing Asset files were preserved."
            with self._lock:
                self._jobs[job_id].update(status="error", error=message)
        except Exception:
            with self._lock:
                self._jobs[job_id].update(status="error", error="Rig extraction failed; existing Asset files were preserved.")
        finally:
            if client is not None:
                client.close()
            try:
                if (stage is not None and stage.name.startswith(".rig-extract-")
                        and stage.resolve().parent == asset.resolve().parent
                        and (committed or not (stage / "previous").exists() or not any((stage / "previous").iterdir()))):
                    shutil.rmtree(stage, ignore_errors=True)
            except OSError:
                pass
            finally:
                with self._lock:
                    self._active = None
