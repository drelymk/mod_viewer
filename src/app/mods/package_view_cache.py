"""Process-lifetime cache of package-mod builds, in one app-owned temporary folder.

An entry is a folder holding one built Asset root. Entries are keyed by a digest
of everything that determines the build, at most ``LIMIT`` are kept (least
recently used first) and the entry on display is never evicted. Nothing here
persists past the process.
"""

import collections
import hashlib
import json
import shutil
import tempfile
import threading
import uuid
from pathlib import Path

# Bump when the build output or the way it is produced changes.
BUILD_VERSION = 1
LIMIT = 4


def cache_key(parts):
    """A stable digest of the JSON-serializable build inputs."""
    payload = json.dumps({"version": BUILD_VERSION, "inputs": parts}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class PackageViewCache:
    def __init__(self, limit=LIMIT):
        self._limit = limit
        self._lock = threading.RLock()
        self._directory = None
        self._entries = collections.OrderedDict()
        self._pinned = None

    def _root(self):
        if self._directory is None:
            self._directory = tempfile.TemporaryDirectory(prefix="mod-viewer-package-", ignore_cleanup_errors=True)
        return Path(self._directory.name)

    def get(self, key):
        """The cached entry folder, or None."""
        with self._lock:
            path = self._entries.get(key)
            if path is None or not path.is_dir():
                self._entries.pop(key, None)
                return None
            self._entries.move_to_end(key)
            return path

    def stage(self):
        """A fresh private folder to build in; ``commit`` publishes it, ``discard`` removes it."""
        with self._lock:
            folder = self._root() / f"stage-{uuid.uuid4().hex}"
        folder.mkdir()
        return folder

    @staticmethod
    def discard(folder):
        shutil.rmtree(folder, ignore_errors=True)

    def commit(self, key, folder):
        """Publish a finished build folder under ``key`` and return its entry path."""
        with self._lock:
            target = self._root() / key
            if key in self._entries and target.is_dir():
                self.discard(folder)
            else:
                shutil.rmtree(target, ignore_errors=True)
                Path(folder).rename(target)
                self._entries[key] = target
            self._entries.move_to_end(key)
            self._evict()
            return target

    def pin(self, key):
        """Protect the entry on display from eviction."""
        with self._lock:
            self._pinned = key
            self._evict()

    def unpin(self):
        with self._lock:
            self._pinned = None

    def _evict(self):
        for key in list(self._entries):
            if len(self._entries) <= self._limit:
                break
            if key != self._pinned:
                shutil.rmtree(self._entries.pop(key), ignore_errors=True)


CACHE = PackageViewCache()
