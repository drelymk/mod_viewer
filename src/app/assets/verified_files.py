"""Streaming file digests and a process-wide memo of bounded Asset checks.

A check is remembered by the file's absolute normcased path, size and mtime_ns,
the expected digest and the read limit, so a rewritten file is read and hashed
again. Only the outcome is kept (never the bytes), so the memo stays small.
"""

from collections import OrderedDict
import hashlib
import threading

from .paths import file_identity

MAX_ENTRIES = 4096

_lock = threading.Lock()
_results = OrderedDict()


def file_sha256(path):
    """Hash the whole file without memoization, including on Python 3.10."""
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest


def sha256_matches(path, expected, max_bytes):
    """Whether ``path`` holds at most ``max_bytes`` bytes hashing to ``expected``.

    Raises OSError when the file cannot be read, as reading it directly would.
    """
    key = (*file_identity(path), expected, max_bytes)
    with _lock:
        if key in _results:
            _results.move_to_end(key)
            return _results[key]
    with open(path, "rb") as stream:
        data = stream.read(max_bytes + 1)
    matches = len(data) <= max_bytes and hashlib.sha256(data).hexdigest() == expected
    with _lock:
        _results[key] = matches
        while len(_results) > MAX_ENTRIES:
            _results.popitem(last=False)
    return matches


def clear():
    """Forget every remembered check."""
    with _lock:
        _results.clear()
