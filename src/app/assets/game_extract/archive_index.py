"""Shared character discovery cache for profile-driven Unreal installations."""

import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Lock

from app.assets.index.index import MAX_CHARACTER_ID, MAX_CHARACTER_MESHES, MAX_CHARACTERS
from app.settings import config, paths
from . import archive_runtime, runtime


FORMAT = 4
# Selective plans also bind the extracted bytes, including material-selected texture exports.
SELECTIVE_FORMAT = 6
MAX_BYTES = 16 * 1024 * 1024
SEGMENT = r"[A-Za-z0-9_-]{1,256}"
_BUILD_LOCK = Lock()
# Only this helper-based catalog shared the discovery rules of the corresponding index version.
_LEGACY_VERSIONS = {"direct-4-cb909733773d": "direct-26-cb909733773d"}


def _digest(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def _snapshot(adapter, source):
    root, archives = archive_runtime.installation(source["path"], adapter.spec, adapter.label)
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
    cache_key = hashlib.sha256(os.path.normcase(str(root)).encode()).hexdigest()[:32]
    cache = Path(paths.asset_index_dir()) / f"game-{adapter.asset_type.lower()}-{cache_key}.json"
    return cache, fingerprint, legacy, stamps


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
    return all(plan is None or (isinstance(plan, dict) and _valid_archives(plan.get("archives"))
                                and _valid_archives(plan.get("rig_archives"))
                                and set(plan["archives"]).issubset(plan["rig_archives"])
                                and all(isinstance(plan.get(key), str) and re.fullmatch(r"[0-9a-f]{64}", plan[key])
                                        for key in ("digest", "rig_digest")))
               for plan in plans.values())


def _valid_archives(archives):
    return (isinstance(archives, list) and 1 <= len(archives) <= 2048
            and all(isinstance(name, str) and 1 <= len(name) <= 1024 for name in archives))


def _animation_packages(adapter, client, character, cancel):
    root = adapter.spec.folder(adapter.spec.animation_root, character)
    packages = {kind: runtime.list_packages(client, kind, root, cancel) for kind in ("AnimSequence", "AnimMontage")}
    identities = {kind: sorted(paths) for kind, paths in packages.items()}
    return packages, hashlib.sha256(json.dumps(identities).encode()).hexdigest()


def rig_packages(adapter, client, character, cancel):
    """Mount the rig subset from the shared catalog and verify discovery before conversion."""
    index = ensure(adapter, client.rig_source, client.work.parent, cancel)
    plan = index["plans"].get(character)
    if not plan:
        raise ValueError("The game index has no archive plan for this character. Rebuild the Asset Folder index.")
    client.configure_archives(plan["rig_archives"])
    packages, digest = _animation_packages(adapter, client, character, cancel)
    if digest != plan["rig_digest"]:
        raise ValueError("The indexed archives did not reproduce the animation packages. Rebuild the Asset Folder index.")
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
            with file.open("rb") as stream:
                files[file.relative_to(payload).as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def _trace_plans(adapter, client, characters, cancel):
    plans = {}
    client.call("archiveUsage", reset=True)  # Discard package reads made during discovery.
    for row in characters:
        character, meshes = row["id"], row["meshes"]
        runtime.check_cancelled(cancel)
        with (TemporaryDirectory(prefix="trace-", dir=client.work.parent) as stage,
              TemporaryDirectory(prefix="exports-", dir=client.work) as exports):
            payload = Path(stage) / "payload"
            try:
                adapter.build_indexed_meshes(client, character, meshes, payload, cancel, work=Path(exports))
            except runtime.ExtractionCancelled:
                raise
            except ValueError:
                if client.process is None:
                    raise
                plans[character] = None
            else:
                plans[character] = {"digest": payload_digest(payload, cancel)}
        # Animation searches must not repeatedly walk the consumed mesh and texture exports.
        usage = client.call("archiveUsage", reset=True)
        if plans[character] is not None:
            plan = plans[character]
            plan["archives"] = usage.get("archives")
            # Native type discovery loads each animation package and records its payload containers.
            _, plan["rig_digest"] = _animation_packages(adapter, client, character, cancel)
            traced = client.call("archiveUsage", reset=True).get("archives")
            if not _valid_archives(plan["archives"]) or (traced != [] and not _valid_archives(traced)):
                raise ValueError("The game returned an incomplete rig archive trace.")
            plan["rig_archives"] = sorted(set(plan["archives"]).union(traced))
    if not _valid_plans(characters, plans):
        raise ValueError("The game returned an incomplete character archive index.")
    return plans


def _scan(adapter, source, work, cancel):
    with TemporaryDirectory(prefix="character-index-", dir=work) as work:
        native_work = Path(work) / "native"
        native_work.mkdir()
        client = adapter.open_source_client(source, native_work, cancel)
        try:
            selective = adapter.spec.selective_mount_base_folders
            if selective:
                client.configure_archives(trace=True)
            characters = adapter.list_characters(client, cancel)
            if not _valid(characters, adapter.spec):
                raise ValueError("The game returned an invalid character index.")
            plans = _trace_plans(adapter, client, characters, cancel) if selective and characters else {}
            return dict(characters=characters, plans=plans)
        finally:
            client.close()


def ensure(adapter, source, work, cancel):
    """Reuse discovery across Asset Folders, or publish a complete scan atomically."""
    runtime.check_cancelled(cancel)
    cache, fingerprint, _, _ = _snapshot(adapter, source)
    index = _read(cache, adapter.spec)
    if index and index.get("fingerprint") == fingerprint and "inputs" in index:
        return index
    with _BUILD_LOCK:
        snapshot = _snapshot(adapter, source)
        cache, fingerprint, legacy, stamps = snapshot
        index = _read(cache, adapter.spec)
        previous = index.get("fingerprint") if index else None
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
        runtime.check_cancelled(cancel)
        index["fingerprint"] = fingerprint
        index["inputs"] = stamps
        payload = json.dumps(index, ensure_ascii=False).encode("utf-8")
        if len(payload) > MAX_BYTES:
            if reuse:
                return index
            raise ValueError("The game character index exceeds its size limit.")
        try:
            with config.transaction():
                cache.parent.mkdir(parents=True, exist_ok=True)
                config.write_bytes_atomic(os.fspath(cache), payload)
        except OSError:
            if not reuse:  # A metadata upgrade is optional for an already verified catalog.
                raise
        return index
