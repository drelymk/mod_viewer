"""Mod-local package choices. Only live published keys may cross the write boundary."""

import hashlib

from app.mods import metadata_storage


def _digest(*parts):
    return hashlib.sha256(repr(parts).encode()).hexdigest()


class PackageChoices:
    def __init__(self, path, scene, items, bindings):
        self.path = path
        scope = _digest(scene.character.id, hashlib.sha256(scene.geometry).hexdigest())
        self.sections = {key: _digest(scope, key, entry["package_material"])
                         for key, entry in scene.meshes.items() if "package_material" in entry}
        self.items = dict(items)
        self.saved = {}
        self.automatic = {}
        for role, sections in bindings.items():
            for section, key in sections.items():
                self.items[key] = "resolved"
                if section in self.sections:
                    self.automatic.setdefault(section, {})[role] = key
        for section, choices in (scene.automatic or {}).items():
            for role, key in choices.items():
                if self.valid(section, role, key):
                    self.automatic.setdefault(section, {}).setdefault(role, key)

    def valid(self, section, role, key):
        return (isinstance(section, str) and section in self.sections
                and role in ("diffuse", "normal_map")
                and (key is None or (isinstance(key, str) and key in self.items and key.startswith(role + "::"))))

    def restore(self):
        if self.path is None:
            return
        records = metadata_storage.package_textures(self.path)
        for section, identity in self.sections.items():
            choices = records.get(identity)
            if isinstance(choices, dict):
                self.saved[section] = {role: key for role, key in choices.items()
                                       if self.valid(section, role, key)}

    def save(self, section, role, key):
        if not self.valid(section, role, key):
            raise ValueError("Invalid texture selection.")
        # Selecting the automatic item restores the default. None can explicitly suppress it.
        reset = key == self.automatic.get(section, {}).get(role)
        if self.path is not None:
            result = metadata_storage.save_package_texture(self.path, self.sections[section], role, key, reset=reset)
            if not result["saved"]:
                return result
        values = self.saved.setdefault(section, {})
        if reset:
            values.pop(role, None)
        else:
            values[role] = key
        return {"saved": True, "persistent": self.path is not None}
