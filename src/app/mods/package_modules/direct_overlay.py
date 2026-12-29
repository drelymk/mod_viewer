"""Profile-selected, read-only package jobs. Each worker owns one mounted provider."""

from collections import OrderedDict
from dataclasses import dataclass, fields, is_dataclass, replace
import mmap
from pathlib import Path
import sys
import tempfile
import threading
import traceback

from app.assets.game_extract import backends
from app.assets.game_extract.package_original import asset_stamp
from app.assets.game_extract.runtime import ExtractionCancelled, check_cancelled
from app.mods.package_view_cache import LIMIT, cache_key

from . import UnsupportedPackageMod, register
from .extraction_overlay import _inputs, _overlay_source
from .models import CharacterPlan, DirectView


@dataclass(frozen=True)
class Scene:
    character: CharacterPlan
    characters: tuple[CharacterPlan, ...]
    geometry: bytes
    meshes: dict
    profiles: dict
    textures: tuple = ()
    textures_complete: bool = False
    candidates: tuple = ()
    automatic: dict | None = None
    rig: dict | None = None
    warnings: tuple = ()
    revision: int = 1
    done: bool = False
    suggestions: dict | None = None


def _size(value, seen):
    """Count retained objects once, including shared immutable byte buffers."""
    if id(value) in seen:
        return 0
    seen.add(id(value))
    size = sys.getsizeof(value)
    if isinstance(value, mmap.mmap):
        return size + len(value)
    if isinstance(value, dict):
        size += sum(_size(k, seen) + _size(v, seen) for k, v in value.items())
    elif isinstance(value, (list, tuple, set, frozenset)):
        size += sum(_size(v, seen) for v in value)
    elif is_dataclass(value):
        size += sum(_size(getattr(value, field.name), seen) for field in fields(value))
    return size


class SceneCache:
    """Completed scenes only. The displayed job also holds a strong reference."""

    def __init__(self, budget=384 * 1024 * 1024):
        self.budget = budget
        self._entries = OrderedDict()
        self._lock = threading.Lock()
        self._pin = None

    def get(self, key):
        with self._lock:
            if key in self._entries:
                self._entries.move_to_end(key)
                return self._entries[key][0]
        return None

    def pin(self, key, owner):
        with self._lock:
            if not owner.is_set():
                self._pin = key, owner

    def put(self, key, scene, cancel):
        size = _size(scene, set())
        if size > self.budget:
            return
        with self._lock:
            check_cancelled(cancel)
            self._entries[key] = scene, size
            self._entries.move_to_end(key)
            for candidate in list(self._entries):
                if len(self._entries) <= LIMIT and sum(item[1] for item in self._entries.values()) <= self.budget:
                    break
                if not self._pin or self._pin[1].is_set() or candidate != self._pin[0]:
                    del self._entries[candidate]


CACHE = SceneCache()


class DirectJob:
    def __init__(self, cancel, cached=None):
        self.cancel = cancel
        self._lock = threading.Lock()
        self._scene = cached
        self._error = None
        self.ready = threading.Event()
        self.finished = threading.Event()
        if cached is not None:
            self.ready.set()
            self.finished.set()

    @classmethod
    def start(cls, cancel, key, view, source, containers, plan, character):
        job = cls(cancel)
        worker = threading.Thread(target=job.run, args=(key, view, source, containers, plan, character),
                                  name="package-preview", daemon=False)
        worker.start()
        while not job.ready.wait(.05):
            check_cancelled(cancel)
        return job

    def snapshot(self):
        with self._lock:
            check_cancelled(self.cancel)
            if self._error:
                raise ValueError(self._error)
            return self._scene

    def geometry(self, *args):
        self._scene = Scene(*args)
        self.ready.set()

    def _update(self, **changes):
        with self._lock:
            check_cancelled(self.cancel)
            self._scene = replace(self._scene, revision=self._scene.revision + 1, **changes)

    def texture(self, package, data, keys, role):
        self._update(textures=(*self._scene.textures, (package, data, tuple(keys), role)))

    def rig(self, data):
        self._update(rig=data)

    def candidates(self, items, automatic, suggestions):
        self._update(candidates=items, automatic=automatic, suggestions=suggestions)

    def textures_complete(self):
        self._update(textures_complete=True)

    def warning(self, code, message):
        self._update(warnings=(*self._scene.warnings, {"code": code, "message": message}))

    def run(self, key, view, source, containers, plan, character):
        try:
            with tempfile.TemporaryDirectory(prefix="package-preview-") as directory:
                from .models import validate_containers
                validate_containers(plan.package_set.containers)
                client = view.open_client(source, containers, Path(directory), self.cancel)
                try:
                    view.direct(client, plan, character, self)
                finally:
                    client.close()
            scene = self.snapshot()
            # A missing optional library is rechecked on every hit. Never cache a failed build.
            if (key is not None and not scene.warnings and scene.rig is not None
                    and all(w["code"] == "animation_error" for w in scene.rig.get("warnings", ()))):
                CACHE.put(key, replace(scene, revision=scene.revision + 1, done=True), self.cancel)
        except ExtractionCancelled:
            self.cancel.set()
        except Exception as error:
            if not self.cancel.is_set():
                if self._scene is None:
                    self._error = str(error) if isinstance(error, ValueError) else "Could not prepare package geometry."
                else:
                    self.warning("rig_error", "Could not finish the package preview.")
                if not isinstance(error, (ValueError, OSError)):
                    traceback.print_exc()
        finally:
            with self._lock:
                if self._scene is not None:
                    self._scene = replace(self._scene, revision=self._scene.revision + 1, done=True)
            self.ready.set()
            self.finished.set()


@register("model_build", "direct_overlay")
class DirectOverlayBuild:
    def build(self, plan, character, *, cancel, progress):
        view = getattr(backends.require_backend(plan.asset_type), "package_view", None)
        if not hasattr(view, "direct"):
            raise UnsupportedPackageMod("Direct package previews are not supported for this game.")
        source, containers = _overlay_source(plan)
        key = cache_key(dict(_inputs(plan, character, source, view, cancel), adapter=1,
                             mod_path=source["path"],
                             paths=[str(path) for path in containers], auto=plan.auto_select))
        cached = CACHE.get(key)
        if (cached and cached.rig.get("asset_stamp") is not None
                and cached.rig["asset_stamp"] == asset_stamp(cached.character.asset)
                and view.direct_current(cached.rig)):
            job = DirectJob(cancel, cached)
        else:
            job = DirectJob.start(cancel, key, view, source, containers, plan, character)
        scene = job.snapshot()
        CACHE.pin(key, cancel)
        return DirectView(scene.character, scene.characters, job)
