"""Process-wide LRU of parsed 3DMigoto text dumps from Asset folders.

Entries are keyed by the absolute, normcased path, file size, mtime_ns and the
parse options, so a rewritten dump is parsed again.  Cached results are
immutable and shared between callers.  Parse errors are never cached.  The
cache is bounded by an estimated byte budget, and oversized entries are
parsed without being stored.
"""

from collections import OrderedDict
import os
import threading

from core.geometry.migoto_dump import parse_index_dump, parse_vertex_dump


MAX_CACHE_BYTES = 256 * 1024 * 1024
# Estimated bytes per Python int stored in an index tuple.
_INDEX_ENTRY_BYTES = 36

_lock = threading.Lock()
_entries = OrderedDict()  # key -> (value, cost)
_total = 0


def _file_key(path):
    """Return the identity of a dump file; raises OSError or TypeError when unusable."""
    path = os.fspath(path)
    stat = os.stat(path)
    return (os.path.normcase(os.path.abspath(path)), stat.st_size, stat.st_mtime_ns)


def _cached(key, cost_of, parse):
    """Return the cached value for ``key``, parsing and storing it on a miss."""
    global _total
    with _lock:
        hit = _entries.get(key)
        if hit is not None:
            _entries.move_to_end(key)
            return hit[0]
    # Parse outside the lock; a duplicate parse under a race is acceptable.
    value = parse()
    cost = cost_of(value)
    if cost > MAX_CACHE_BYTES // 4:
        return value
    with _lock:
        existing = _entries.get(key)
        if existing is not None:
            _entries.move_to_end(key)
            return existing[0]
        _entries[key] = (value, cost)
        _total += cost
        while _total > MAX_CACHE_BYTES and _entries:
            _, (_, old_cost) = _entries.popitem(last=False)
            _total -= old_cost
    return value


def _vertex_cost(parsed):
    return sum(
        len(data)
        for data in (parsed.positions, parsed.normals, parsed.uvs, parsed.blend_data)
        if data is not None
    )


def _index_cost(parsed):
    return len(parsed.indices) * _INDEX_ENTRY_BYTES


def read_vertex_dump(path, *, include_skinning=False, skinning_only=False):
    """Return the cached parse of a text VB dump, parsing it on a miss."""
    include = bool(include_skinning or skinning_only)

    def parse():
        return parse_vertex_dump(
            path, include_skinning=include_skinning, skinning_only=skinning_only
        )

    try:
        file_key = _file_key(path)
    except (OSError, TypeError):
        return parse()
    key = ("vb", file_key, include, bool(skinning_only))
    return _cached(key, _vertex_cost, parse)


def read_index_dump(path, *, vertex_count=None):
    """Return the cached parse of a text IB dump, parsing it on a miss."""

    def parse():
        return parse_index_dump(path, vertex_count=vertex_count)

    try:
        file_key = _file_key(path)
    except (OSError, TypeError):
        return parse()
    key = ("ib", file_key, vertex_count)
    return _cached(key, _index_cost, parse)


def clear():
    """Empty the cache."""
    global _total
    with _lock:
        _entries.clear()
        _total = 0
