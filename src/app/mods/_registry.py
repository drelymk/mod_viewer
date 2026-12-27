"""Lazy, independent implementation registries for profile-selected pipelines."""

import threading

from core.games import modules


class Registry:
    def __init__(self, pipeline, load):
        self.pipeline, self.load = pipeline, load
        self.entries = {slot: {} for slot in modules.PIPELINES[pipeline]}
        self.lock = threading.Lock()
        self.loaded = False

    def register(self, slot, module_id):
        if module_id not in modules.PIPELINES[self.pipeline].get(slot, ()):
            raise ValueError(f"unknown {self.pipeline} module {slot}:{module_id}")

        def decorate(cls):
            if module_id in self.entries[slot]:
                raise ValueError(f"duplicate {self.pipeline} module {slot}:{module_id}")
            self.entries[slot][module_id] = cls()
            return cls
        return decorate

    def ensure_loaded(self):
        if not self.loaded:
            with self.lock:
                if not self.loaded:
                    self.load()
                    self.loaded = True

    def registered_modules(self):
        self.ensure_loaded()
        return {slot: frozenset(modules) for slot, modules in self.entries.items()}

    def module(self, slot, module_id):
        self.ensure_loaded()
        try:
            return self.entries[slot][module_id]
        except KeyError:
            raise LookupError(
                f"{self.pipeline} module {slot}:{module_id} is not implemented") from None
