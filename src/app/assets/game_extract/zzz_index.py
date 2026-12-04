"""Versioned ZZZ metadata index; native reads still prove each binding.

The scan covers every block, but the index keeps only what character extraction
reads: Avatars of ``Avatar_…`` character families, meshes a family's name hint
discovers (see ``unity_rig._mesh_family_hint``) or whose name a family Avatar's
renderer draws (see ``unity_rig.renderer_mesh_names``), the families' ``<family>_Ani_``
clips, renderers whose Avatar pointer names a kept Avatar, and every
AnimatorController (renderer contexts may play any controller). The file table
still lists every serialized file holding a material or texture.
"""

import hashlib
import json
import os
from pathlib import Path
import re

from app.settings import config, paths
from . import unity_rig
from .unity_index import (IndexRows, MAX_FILES, block_time, file_table, identity, pack_files, scan_batches,
                          unpack_files)
from .zzz_runtime import INDEX_VERSION, archives, label, validate_folder

MAX_BYTES = 256 * 1024 * 1024
MAX_BONE_REFERENCES = 16 * 1024 * 1024
MAX_BONE_PATHS = 1000000
MAX_BONE_PATH_LENGTH = 128 * 1024
FORMAT = 7



def outdated_copies(root, rows):
    """Identities of the ``rows`` that an install keeps beside a newer copy of the same object.

    Copies of one object (type, case-folded CAB and PathID) in several blocks are versions of
    it; the copy in the uniquely most recently written block is the one the game uses. Objects
    with an unreadable or tied block time keep every copy.
    """
    objects = {}
    for row in rows:
        objects.setdefault((row["type"], row["cab"].casefold(), row["path_id"]), []).append(row)
    outdated = set()
    for copies in objects.values():
        if len(copies) < 2:
            continue
        times = [block_time(root, row) for row in copies]
        if None in times or times.count(max(times)) != 1:
            continue
        outdated.update(identity(row) for row, time in zip(copies, times) if time != max(times))
    return outdated


def fingerprint(folder):
    root = validate_folder(folder)
    digest = hashlib.sha256(INDEX_VERSION.encode())
    for file in archives(root):
        info = file.stat()
        digest.update(f"{file.relative_to(root).as_posix()}|{info.st_size}|{info.st_mtime_ns}\n".encode())
    return digest.hexdigest()


def index_path(folder):
    key = os.path.normcase(os.path.realpath(folder))
    return Path(paths.asset_index_dir()) / f"game-zzmi-{hashlib.sha256(key.encode()).hexdigest()[:32]}.json"






def valid_rows(rows):
    if not isinstance(rows, list) or len(rows) > 1000000:
        return False
    seen = set()
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("name"), str) or len(row["name"]) > 1024
                or row.get("type") not in ("Mesh", "Avatar", "AnimationClip", "AnimatorController", "SkinnedMeshRenderer")
                or not isinstance(row.get("block"), str) or len(row["block"]) > 1024
                or not isinstance(row.get("cab"), str) or len(row["cab"]) > 256
                or any(type(row.get(key)) is not int for key in ("offset", "file_ordinal", "path_id"))
                or row["offset"] < 0 or not 0 <= row["file_ordinal"] < 4096):
            return False
        shape = row.get("shape")
        if row["type"] == "Mesh" and (not isinstance(shape, list) or len(shape) > 4096 or any(
                not isinstance(item, list) or len(item) != 2 or any(type(number) is not int or not 0 <= number <= 1500000 for number in item)
                for item in shape)):
            return False
        key = identity(row)
        if key in seen:
            return False
        seen.add(key)
    return True


def limit(rows):
    """Keep only the rows character extraction reads (see the module docstring), in scan order."""
    families = {unity_rig.family(row["name"]) for row in rows if row["type"] == "Avatar"} - {""}
    hinted = unity_rig.family_hints(sorted(families))
    drawn = set().union(*unity_rig.renderer_mesh_names(rows).values())
    avatars = {(row["cab"].casefold(), row["path_id"]) for row in rows
               if row["type"] == "Avatar" and unity_rig.family(row["name"])}

    def wanted(row):
        kind = row["type"]
        if kind == "Avatar":
            return bool(unity_rig.family(row["name"]))
        if kind == "Mesh":
            return hinted(row["name"]) or row["name"] in drawn
        if kind == "AnimationClip":
            # Extraction reads the clips named ``<family>_Ani_…``.
            return any(row["name"][:match.start()] in families for match in re.finditer("_Ani_", row["name"]))
        if kind == "SkinnedMeshRenderer":
            # Facial routes and prop textures both need the renderer's Avatar to be a verified family copy.
            renderer = row.get("renderer")
            pointer = renderer.get("avatar") if isinstance(renderer, dict) else None
            return (isinstance(pointer, dict) and isinstance(pointer.get("cab"), str)
                    and (pointer["cab"].casefold(), pointer.get("path_id")) in avatars)
        return True

    return IndexRows([row for row in rows if wanted(row)], rows.files)


def _bone_lists(rows):
    total = 0
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError(f"The {label()} metadata index is incomplete.")
        renderer = row.get("renderer") if row.get("type") == "SkinnedMeshRenderer" else None
        if isinstance(renderer, dict) and "bone_path_ids" in renderer:
            raise ValueError(f"The {label()} renderer bone paths are invalid.")
        if not isinstance(renderer, dict) or "bone_paths" not in renderer:
            continue
        bones = renderer["bone_paths"]
        if (not isinstance(bones, list) or len(bones) > 4096
                or any(bone is not None and (not isinstance(bone, str) or len(bone) > MAX_BONE_PATH_LENGTH) for bone in bones)):
            raise ValueError(f"The {label()} renderer bone paths are invalid.")
        total += len(bones)
        if total > MAX_BONE_REFERENCES:
            raise ValueError(f"The {label()} renderer bone paths exceed their limits.")
        yield renderer, bones


def _pack_rows(rows):
    # Preserve exact hierarchy strings and their order, sharing repeated paths
    # across renderers instead of serializing every hierarchy for every copy.
    packed = [{**row, "renderer": dict(row["renderer"])} if isinstance(row.get("renderer"), dict) else row for row in rows]
    strings, lookup = [], {}
    for renderer, bones in _bone_lists(packed):
        ids = []
        for bone in bones:
            if bone not in lookup:
                if len(strings) >= MAX_BONE_PATHS:
                    raise ValueError(f"The {label()} renderer bone paths exceed their limits.")
                lookup[bone] = len(strings)
                strings.append(bone)
            ids.append(lookup[bone])
        del renderer["bone_paths"]
        renderer["bone_path_ids"] = ids
    return packed, strings


def _unpack_rows(value):
    rows = value["rows"]
    if "bone_paths" not in value:
        # Existing unpooled format-3 indexes remain reusable without a rescan.
        if any("bone_path_ids" in row.get("renderer", {}) for row in rows if isinstance(row.get("renderer"), dict)):
            raise ValueError(f"The {label()} renderer path table is missing.")
        for _renderer, _bones in _bone_lists(rows):
            pass
        return rows
    strings = value["bone_paths"]
    if (not isinstance(strings, list) or len(strings) > MAX_BONE_PATHS
            or any(bone is not None and (not isinstance(bone, str) or len(bone) > MAX_BONE_PATH_LENGTH) for bone in strings)):
        raise ValueError(f"The {label()} renderer path table is invalid.")
    total = 0
    for row in rows:
        renderer = row.get("renderer")
        if not isinstance(renderer, dict) or "bone_path_ids" not in renderer:
            continue
        ids = renderer["bone_path_ids"]
        if (row["type"] != "SkinnedMeshRenderer" or "bone_paths" in renderer or not isinstance(ids, list) or len(ids) > 4096
                or any(type(i) is not int or not 0 <= i < len(strings) for i in ids)):
            raise ValueError(f"The {label()} renderer path references are invalid.")
        total += len(ids)
        if total > MAX_BONE_REFERENCES:
            raise ValueError(f"The {label()} renderer bone paths exceed their limits.")
        renderer["bone_paths"] = [strings[i] for i in ids]
        del renderer["bone_path_ids"]
    for _renderer, _bones in _bone_lists(rows):
        pass
    return rows


def read(folder):
    try:
        file = index_path(folder)
        if file.stat().st_size > MAX_BYTES:
            return "stale", None, 0
        value = json.loads(file.read_text(encoding="utf-8"))
        if (not isinstance(value, dict) or value.get("format") != FORMAT or not valid_rows(value.get("rows"))
                or value.get("fingerprint") != fingerprint(folder)):
            return "stale", None, 0
        rows = IndexRows(_unpack_rows(value), unpack_files(value.get("files")))
        return "ready", rows, sum(row["type"] == "Mesh" for row in rows)
    except FileNotFoundError:
        return "missing", None, 0
    except (OSError, ValueError, TypeError):
        return "stale", None, 0


def status(folder):
    state, _index, count = read(folder)
    return dict(state=state, meshes=count)


def remove(folder):
    try:
        index_path(folder).unlink(missing_ok=True)
    except OSError:
        pass



def scan(client, folder, progress, cancel):
    root = validate_folder(folder)
    files = archives(root)
    rows = []
    entries = []
    strings = {}
    references = 0

    def consume(batch):
        nonlocal references
        entries.extend((row["block"], row["offset"], row["file_ordinal"], row["cab"]) for row in batch if row["type"] == "File")
        if len(entries) > MAX_FILES:
            raise ValueError(f"The {label()} file table exceeds its limits.")
        batch = [row for row in batch if row["type"] != "File"]
        for renderer, bones in _bone_lists(batch):
            references += len(bones)
            if references > MAX_BONE_REFERENCES:
                raise ValueError(f"The {label()} renderer bone paths exceed their limits.")
            renderer["bone_paths"] = [strings.setdefault(bone, bone) for bone in bones]
            if len(strings) > MAX_BONE_PATHS:
                raise ValueError(f"The {label()} renderer bone paths exceed their limits.")
        rows.extend(batch)

    scan_batches(client, files, progress, cancel, consume)
    progress("index", len(files), len(files))
    if not valid_rows(rows):
        raise ValueError(f"The {label()} metadata index is incomplete or ambiguous.")
    return limit(IndexRows(rows, file_table(entries)))


def build(client, folder, progress, cancel):
    current = fingerprint(folder)
    rows = scan(client, folder, progress, cancel)
    if fingerprint(folder) != current:
        raise ValueError(f"The {label()} installation changed during indexing. Retry after the game update finishes.")
    packed, strings = _pack_rows(rows)
    payload = json.dumps(dict(format=FORMAT, fingerprint=current, rows=packed, bone_paths=strings,
                              files=pack_files(rows.files)), separators=(",", ":")).encode()
    if len(payload) > MAX_BYTES:
        raise ValueError(f"The {label()} index exceeds its size limit.")
    file = index_path(folder)
    file.parent.mkdir(parents=True, exist_ok=True)
    config.write_bytes_atomic(str(file), payload)
    return rows, sum(row["type"] == "Mesh" for row in rows)


def ensure(client, folder, progress, cancel, rebuild=False):
    if not rebuild:
        state, rows, _count = read(folder)
        if state == "ready":
            return rows
    return build(client, folder, progress, cancel)[0]
