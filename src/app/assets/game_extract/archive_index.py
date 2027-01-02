"""Shared character discovery cache for profile-driven Unreal installations."""

import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Lock

from app.assets.verified_files import file_sha256
from app.settings import config, game_folders, paths
from . import archive_runtime, runtime
from .archive_assets import MAX_CHARACTERS, MAX_CHARACTER_MESHES


MAX_CHARACTER_ID = 200
FORMAT = 4
# Selective plans also bind the extracted bytes, including material-selected texture exports.
SELECTIVE_FORMAT = 17
MAX_BYTES = 16 * 1024 * 1024
SEGMENT = r"[A-Za-z0-9_-]{1,256}"
_BUILD_LOCK = Lock()


class PropTraceUnavailable(Exception):
    """Optional prop dependencies could not be traced on the full provider."""


# Only this helper-based catalog shared the discovery rules of the corresponding index version.
_LEGACY_VERSIONS = {"direct-4-cb909733773d": "direct-26-cb909733773d"}


class CharacterCatalog:
    def preview_characters(self, folder):
        """Read only the local discovery hint. Never enumerate the installation during preview."""
        if not folder:
            return []
        index = _read(_path(self, folder), self.spec)
        return index["characters"] if index else []

    def indexed_characters(self, source, work, cancel):
        return ensure(self, source, work, cancel)["characters"]

    def cached_characters(self, source):
        return read(self, source)

    def index_status(self, folder):
        return status(self, dict(game_folders.load_game_source(self.asset_type), path=folder))

    def remove_index(self, folder):
        remove(self, folder)

    def rebuild_characters(self, source, work, cancel):
        return ensure(self, source, work, cancel, rebuild=True)["characters"]


def _digest(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def _path(adapter, root):
    cache_key = hashlib.sha256(os.path.normcase(str(root)).encode()).hexdigest()[:32]
    return Path(paths.asset_index_dir()) / f"game-{adapter.asset_type.lower()}-{cache_key}.json"


def _snapshot(adapter, source):
    root, archives = adapter.installation(source["path"])
    # INDEX_VERSION, not the helper VERSION: helper changes that keep discovery valid keep the index.
    catalog_format = SELECTIVE_FORMAT if adapter.spec.selective_mount_base_folders else FORMAT
    inputs = [catalog_format, runtime.INDEX_VERSION, repr(adapter.spec), sorted(archives.items())]
    manifest = source.get("key_manifest")
    inputs.append(archive_runtime.read_key_manifest(manifest) if manifest else source["key"])
    mappings = source.get("mappings")
    if mappings:
        stat = Path(mappings).stat()
        inputs.append((str(mappings), stat.st_size, stat.st_mtime_ns))
    fingerprint = _digest(inputs)
    legacy_version = _LEGACY_VERSIONS.get(runtime.INDEX_VERSION)
    legacy = _digest([catalog_format, legacy_version, *inputs[2:]]) if legacy_version else None
    # Keep enough evidence to explain the next rebuild without storing paths or key material.
    stamps = dict(format=catalog_format, version=runtime.INDEX_VERSION, profile=_digest(inputs[2]),
                  archives=_digest(inputs[3]), mappings=_digest(inputs[5:]), keys=_digest(inputs[4]))
    return _path(adapter, root), fingerprint, legacy, stamps


def read(adapter, source):
    cache, fingerprint, _, _ = _snapshot(adapter, source)
    index = _read(cache, adapter.spec)
    if not index or index.get("fingerprint") != fingerprint:
        raise ValueError("Index this game folder in Settings first.")
    return index["characters"]


def status(adapter, source):
    cache, fingerprint, _, _ = _snapshot(adapter, source)
    index = _read(cache, adapter.spec)
    if not index or index.get("fingerprint") != fingerprint:
        return {"state": "stale" if cache.exists() else "missing", "meshes": 0}
    rows = index["characters"]
    return {"state": "ready", "characters": len(rows), "meshes": sum(len(row["meshes"]) for row in rows)}


def remove(adapter, folder):
    try:
        root = adapter.validate_folder(folder)
    except (OSError, ValueError):
        return
    with _BUILD_LOCK, config.transaction():
        _path(adapter, root).unlink(missing_ok=True)


def _valid(characters, spec):
    if not isinstance(characters, list) or len(characters) > MAX_CHARACTERS:
        return False
    seen = set()
    for row in characters:
        if not isinstance(row, dict):
            return False
        name, meshes = row.get("id"), row.get("meshes")
        if (not isinstance(name, str) or len(name) > MAX_CHARACTER_ID or not re.fullmatch(SEGMENT, name)
                or name.casefold() in seen or not isinstance(meshes, list) or not 1 <= len(meshes) <= MAX_CHARACTER_MESHES):
            return False
        seen.add(name.casefold())
        folders = {f"{root}/{spec.folder(spec.character_meshes, name)}".casefold() for root in spec.character_roots}
        if any(not isinstance(mesh, str) or len(mesh) > 1024 or mesh.rpartition("/")[0].casefold() not in folders
               or not re.fullmatch(SEGMENT, mesh.rpartition("/")[2]) for mesh in meshes):
            return False
    return True


def _read(cache, spec):
    try:
        with cache.open("rb") as stream:
            payload = stream.read(MAX_BYTES + 1)
        if len(payload) <= MAX_BYTES:
            value = json.loads(payload)
            if isinstance(value, dict) and _valid(value.get("characters"), spec):
                plans = value.get("plans")
                if not spec.selective_mount_base_folders or _valid_plans(value["characters"], plans):
                    return value
    except (OSError, ValueError, RecursionError):
        pass
    return None


def _valid_plans(characters, plans):
    if not isinstance(plans, dict) or plans.keys() != {row["id"] for row in characters}:
        return False
    for plan in plans.values():
        if plan is None:
            continue
        if (not isinstance(plan, dict) or not _valid_archives(plan.get("archives"))
                or not _valid_digest(plan.get("digest"))):
            return False
        if "rig_archives" in plan or "rig_digest" in plan:
            if (not _valid_archives(plan.get("rig_archives")) or not _valid_digest(plan.get("rig_digest"))
                    or not set(plan["archives"]).issubset(plan["rig_archives"])):
                return False
    return True


def _valid_digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)


def _valid_archives(archives):
    return (isinstance(archives, list) and 1 <= len(archives) <= 2048
            and all(isinstance(name, str) and 1 <= len(name) <= 1024 for name in archives))


def _animation_packages(adapter, client, character, cancel, *, trace_props=False):
    root = adapter.spec.folder(adapter.spec.animation_root, character)
    packages = {kind: runtime.list_packages(client, kind, root, cancel) for kind in ("AnimSequence", "AnimMontage")}
    identities = {kind: sorted(paths) for kind, paths in packages.items()}
    if adapter.spec.prop_folders:
        from . import archive_props

        try:
            found, skipped = archive_props.discover(client, packages["AnimSequence"], adapter.spec.prop_folders, cancel)
            identities["prop_meshes"] = sorted((p, mesh, skeleton) for p, (mesh, skeleton, _) in found.items())
            identities["prop_skipped"] = sorted((row["source"], row["reason"]) for row in skipped)
        except runtime.ExtractionCancelled:
            raise
        except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
            if trace_props:
                raise PropTraceUnavailable from error
            identities["prop_discovery_error"] = True
        else:
            if trace_props:
                try:
                    archive_props.trace_dependencies(client, found, adapter.spec, adapter.EXTRACTION, cancel)
                except runtime.ExtractionCancelled:
                    raise
                except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
                    raise PropTraceUnavailable from error
    return packages, hashlib.sha256(json.dumps(identities).encode()).hexdigest()


def _trace_rig(adapter, client, character, index, cancel):
    """Discover just this character's animation dependencies on first rig extraction."""
    source = client.rig_source
    plan = index["plans"][character]
    with TemporaryDirectory(prefix="rig-index-", dir=client.work.parent) as work:
        trace = adapter.open_source_client(source, Path(work), cancel)
        try:
            trace.configure_archives(trace=True)
            _, digest = _animation_packages(adapter, trace, character, cancel, trace_props=True)
            archives = trace.call("archiveUsage", reset=True).get("archives")
        finally:
            trace.close()
    if archives != [] and not _valid_archives(archives):
        raise ValueError("The game returned an incomplete rig archive trace.")
    rig_archives = sorted(set(plan["archives"]).union(archives))
    updated = dict(plan, rig_digest=digest, rig_archives=rig_archives)
    store_plan(adapter, source, index, character, updated, cancel)
    return updated


def store_plan(adapter, source, index, character, updated, cancel):
    """Merge one trace without overwriting work published by another extraction."""
    with _BUILD_LOCK, config.transaction():
        cache, fingerprint, _, _ = _snapshot(adapter, source)
        current = _read(cache, adapter.spec)
        if (not current or fingerprint != index["fingerprint"] or current.get("fingerprint") != fingerprint
                or current["characters"] != index["characters"]
                or current["plans"][character] != index["plans"][character]):
            raise ValueError("The game index changed during extraction. Try again.")
        current["plans"][character] = updated
        if not _valid_plans(current["characters"], current["plans"]):
            raise ValueError("The game returned an incomplete archive trace.")
        runtime.check_cancelled(cancel)
        _publish(cache, current)


def rig_packages(adapter, client, character, cancel):
    """Mount the rig subset from the shared catalog and verify discovery before conversion."""
    index = ensure(adapter, client.rig_source, client.work.parent, cancel)
    if character not in index["plans"]:
        raise ValueError("The character is no longer in the game index. Re-index the game in Settings.")
    plan = index["plans"][character]
    if plan is None:
        # An installed Asset can outlive its trace. Keep the full provider for this rig session.
        client.configure_archives()
        packages, _ = _animation_packages(adapter, client, character, cancel)
        return packages, index["fingerprint"]
    if "rig_archives" not in plan:
        try:
            plan = _trace_rig(adapter, client, character, index, cancel)
        except PropTraceUnavailable:
            # An optional prop trace must not prevent the body rig from being built.
            # Do not publish an incomplete subset; retry tracing on the next build.
            client.configure_archives()
            packages, _ = _animation_packages(adapter, client, character, cancel)
            return packages, index["fingerprint"]
    client.configure_archives(plan["rig_archives"])
    packages, digest = _animation_packages(adapter, client, character, cancel)
    if digest != plan["rig_digest"]:
        raise ValueError("The indexed archives did not reproduce the animation packages. Re-index the game in Settings.")
    return packages, index["fingerprint"]


def verify_source(adapter, client, fingerprint):
    if _snapshot(adapter, client.rig_source)[1] != fingerprint:
        raise ValueError("The game source changed during rig extraction. Try again.")


def payload_digest(payload, cancel):
    """Bind the archive subset to every staged file produced by the full provider."""
    files = {}
    for file in sorted(payload.rglob("*")):
        runtime.check_cancelled(cancel)
        if file.is_file():
            files[file.relative_to(payload).as_posix()] = file_sha256(file).hexdigest()
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def _scan(adapter, source, work, cancel):
    with TemporaryDirectory(prefix="character-index-", dir=work) as work:
        native_work = Path(work) / "native"
        native_work.mkdir()
        client = adapter.open_source_client(source, native_work, cancel)
        try:
            characters = adapter.list_characters(client, cancel)
            if not _valid(characters, adapter.spec):
                raise ValueError("The game returned an invalid character index.")
            plans = dict.fromkeys(row["id"] for row in characters) if adapter.spec.selective_mount_base_folders else {}
            return dict(characters=characters, plans=plans)
        finally:
            client.close()


def ensure(adapter, source, work, cancel, *, rebuild=False):
    """Reuse discovery across Asset Folders, or publish a complete scan atomically."""
    runtime.check_cancelled(cancel)
    cache, fingerprint, _, _ = _snapshot(adapter, source)
    index = _read(cache, adapter.spec)
    if not rebuild and index and index.get("fingerprint") == fingerprint and "inputs" in index:
        return index
    with _BUILD_LOCK:
        snapshot = _snapshot(adapter, source)
        cache, fingerprint, legacy, stamps = snapshot
        index = _read(cache, adapter.spec)
        original = index
        previous = index.get("fingerprint") if index and not rebuild else None
        if previous == fingerprint and "inputs" in index:
            return index
        reuse = previous == fingerprint or (legacy is not None and previous == legacy)
        if not reuse:
            before = index.get("inputs") if index else None
            index = _scan(adapter, source, work, cancel)
            if isinstance(before, dict):
                index["changed_inputs"] = [name for name, stamp in stamps.items() if before.get(name) != stamp]
            if _snapshot(adapter, source) != snapshot:
                raise ValueError("The game source changed while building the character index. Try again.")
        with config.transaction():
            if _read(cache, adapter.spec) != original:
                raise ValueError("The game index changed during extraction. Try again.")
            runtime.check_cancelled(cancel)
            index["fingerprint"] = fingerprint
            index["inputs"] = stamps
            try:
                _publish(cache, index)
            except (OSError, ValueError):
                if not reuse:  # A metadata upgrade is optional for an already verified catalog.
                    raise
        return index


def _publish(cache, index):
    payload = json.dumps(index, ensure_ascii=False).encode("utf-8")
    if len(payload) > MAX_BYTES:
        raise ValueError("The game character index exceeds its size limit.")
    cache.parent.mkdir(parents=True, exist_ok=True)
    config.write_bytes_atomic(os.fspath(cache), payload)
