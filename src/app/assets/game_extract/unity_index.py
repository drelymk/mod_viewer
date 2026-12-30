"""Shared Unity metadata index helpers: stable row identities, file tables and batched scans.

Genshin and ZZZ index the same Unity object rows. Which rows a game keeps, its index
format and its proofs stay in ``zzz_index`` and ``gi_index``.
"""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
import hashlib
import json
import os
from pathlib import Path
import queue
import threading

from .runtime import check_cancelled

MAX_FILES = 2000000
LOCATOR_KEYS = ("block", "offset", "cab", "file_ordinal", "path_id")
SCAN_BATCH = 16
# Block scans are CPU-bound per process; more helpers than this stop scaling on typical disks.
MAX_SCAN_WORKERS = 4


def block_snapshot(reader, folder):
    """Fingerprint the exact validated archive list that the scanner will consume."""
    root, files = reader.inventory(folder)
    digest = hashlib.sha256(reader.INDEX_VERSION.encode())
    for file in files:
        info = file.stat()
        digest.update(f"{file.relative_to(root).as_posix()}|{info.st_size}|{info.st_mtime_ns}\n".encode())
    return digest.hexdigest(), files


def block_time(root, row):
    """Modification time (ns) of ``row``'s block under ``root``; None when unknown or unsafe."""
    block = Path(row["block"])
    if root is None or block.is_absolute() or ".." in block.parts:
        return None
    try:
        return (Path(root) / block).stat().st_mtime_ns
    except OSError:
        return None


def valid_row(row, types):
    """Check common native object identity, bounds and mesh shape."""
    if (not isinstance(row, dict) or not isinstance(row.get("name"), str) or len(row["name"]) > 1024
            or row.get("type") not in types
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
    return True


def identity(row):
    return hashlib.sha256(json.dumps([row[key] for key in LOCATOR_KEYS], separators=(",", ":")).encode()).hexdigest()

def references(lookup, owner, reference, kind):
    """Identities of the `kind` rows an external Unity pointer from `owner` names."""
    if not isinstance(reference, dict) or not isinstance(reference.get("cab"), str):
        return set()
    # External pointers may spell CAB names in another case (Genshin lowercases them).
    matches = lookup.get((kind, reference["cab"].casefold(), reference.get("path_id")), ())
    if "file_ordinal" in reference:
        matches = [row for row in matches if (row["block"], row["offset"], row["file_ordinal"])
                   == (owner["block"], reference.get("offset"), reference["file_ordinal"])]
    return {identity(row) for row in matches}


class IndexRows(list):
    """Indexed object rows plus the bundle locations of files holding materials or textures.

    ``files`` maps a case-folded CAB name to its (block, offset, file_ordinal, cab)
    copies, so pointers into bundles without indexed objects can still be read.
    """

    def __init__(self, rows=(), files=None):
        super().__init__(rows)
        self.files = files or {}

def file_table(entries):
    files = {}
    for block, offset, ordinal, cab in entries:
        files.setdefault(cab.casefold(), []).append((block, offset, ordinal, cab))
    return files

def pack_files(files):
    blocks = sorted({copy[0] for copies in files.values() for copy in copies})
    number = {block: index for index, block in enumerate(blocks)}
    entries = [[number[block], offset, ordinal, cab] for _key, copies in sorted(files.items())
               for block, offset, ordinal, cab in copies]
    return dict(blocks=blocks, entries=entries)

def unpack_files(value):
    blocks, entries = (value.get("blocks"), value.get("entries")) if isinstance(value, dict) else (None, None)
    if (not isinstance(blocks, list) or not isinstance(entries, list) or len(entries) > MAX_FILES
            or any(not isinstance(block, str) or len(block) > 1024 for block in blocks)):
        raise ValueError("The game file table is invalid.")
    files = []
    for entry in entries:
        if (not isinstance(entry, list) or len(entry) != 4 or type(entry[0]) is not int or not 0 <= entry[0] < len(blocks)
                or type(entry[1]) is not int or entry[1] < 0 or type(entry[2]) is not int or not 0 <= entry[2] < 4096
                or not isinstance(entry[3], str) or not 0 < len(entry[3]) <= 256):
            raise ValueError("The game file table is invalid.")
        files.append((blocks[entry[0]], entry[1], entry[2], entry[3]))
    return file_table(files)

class _Stop:
    """Cancellation for scan helpers: the job's own cancel or an abandoned scan."""

    def __init__(self, cancel):
        self.cancel, self.event = cancel, threading.Event()

    def is_set(self):
        return self.event.is_set() or self.cancel.is_set()

    def set(self):
        self.event.set()


def scan_batches(client, files, progress, cancel, consume):
    """Pass each batch's scanned rows to consume, in archive order.

    Separate helper processes scan up to four batches at once; results are still
    consumed in order, so the index stays deterministic. Any failure or
    cancellation stops every helper before the error propagates.
    """
    batches = [files[number:number + SCAN_BATCH] for number in range(0, len(files), SCAN_BATCH)]
    workers = min(len(batches), MAX_SCAN_WORKERS, max(1, (os.cpu_count() or 1) // 2))
    clone = getattr(client, "clone", None)
    if workers <= 1 or clone is None:
        for number, batch in enumerate(batches):
            progress("index", number * SCAN_BATCH, len(files))
            check_cancelled(cancel)
            consume(client.scan_many(batch))
        return
    stop = _Stop(cancel)
    idle = queue.SimpleQueue()
    helpers = []

    def run(batch):
        helper = idle.get()
        try:
            return helper.scan_many(batch)
        finally:
            idle.put(helper)

    try:
        for number in range(workers):
            work = client.work / f"scan-{number}"
            work.mkdir(exist_ok=True)
            helpers.append(clone(work, stop))
            idle.put(helpers[-1])
        with ThreadPoolExecutor(workers) as pool:
            todo = iter(batches)
            # Keep two batches per helper queued so helpers never wait on consume.
            pending = deque(pool.submit(run, batch) for batch in islice(todo, 2 * workers))
            try:
                for number in range(len(batches)):
                    progress("index", number * SCAN_BATCH, len(files))
                    check_cancelled(cancel)
                    future = pending.popleft()
                    pending.extend(pool.submit(run, batch) for batch in islice(todo, 1))
                    consume(future.result())
            finally:
                stop.set()
                for future in pending:
                    future.cancel()
    finally:
        for helper in helpers:
            helper.close()


class IndexStore:
    """Cache only fully validated counts. Extraction always decodes a fresh file."""

    def __init__(self, format_id, validate, unpack):
        self.format_id, self.validate, self.unpack = format_id, validate, unpack
        self.cached = None

    def read(self, file, fingerprint, limit, *, count_only=False):
        try:
            info = file.stat()
            if info.st_size > limit:
                return "stale", None, 0
            current = fingerprint()
            key = (file, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, current)
            cached = self.cached
            if count_only and cached and cached[0] == key:
                return "ready", None, cached[1]
            with file.open("rb") as stream:
                if not os.path.samestat(info, os.fstat(stream.fileno())):
                    return "stale", None, 0
                data = stream.read(info.st_size + 1)
            if len(data) != info.st_size:
                return "stale", None, 0
            value = json.loads(data)
            if (not isinstance(value, dict) or value.get("format") != self.format_id
                    or value.get("fingerprint") != current or not self.validate(value.get("rows"))):
                return "stale", None, 0
            rows = IndexRows(self.unpack(value), unpack_files(value.get("files")))
            count = sum(row["type"] == "Mesh" for row in rows)
            self.cached = key, count
            return "ready", rows, count
        except FileNotFoundError:
            return "missing", None, 0
        except (OSError, ValueError, TypeError):
            return "stale", None, 0

    def remove(self, file):
        self.cached = None
        try:
            file.unlink(missing_ok=True)
        except OSError:
            pass

    def save(self, file, current, index, limit, label, **fields):
        from app.settings import config

        payload = json.dumps(dict(format=self.format_id, fingerprint=current, files=pack_files(index.files),
                                  **fields), separators=(",", ":")).encode()
        if len(payload) > limit:
            raise ValueError(f"The {label} index exceeds its size limit.")
        file.parent.mkdir(parents=True, exist_ok=True)
        config.write_bytes_atomic(str(file), payload)
        self.cached = None
        return index, sum(row["type"] == "Mesh" for row in index)


def ensure(read, build, client, folder, progress, cancel, rebuild):
    if not rebuild:
        state, rows, _count = read(folder)
        if state == "ready":
            return rows
    return build(client, folder, progress, cancel)[0]
