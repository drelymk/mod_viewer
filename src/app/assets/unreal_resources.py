"""Resolve extracted Unreal textures only through files already admitted by the Asset loader."""

from pathlib import Path
import re

from .metadata import authored_role
from .shader_evidence import valid_unreal_package


def resources(component):
    section = component.get("unreal_section")
    rows = section.get("resources") if isinstance(section, dict) else None
    result = {}
    if not isinstance(rows, dict):
        return result
    for role in ("diffuse", "normal_map", "material_map", "emission_map", "shadow_mask"):
        row = rows.get(role)
        if not isinstance(row, dict) or authored_role(component, 0, role):
            continue
        package, index, name = row.get("package"), row.get("export_index"), row.get("export_name")
        if not valid_unreal_package(package):
            continue
        if index is not None and (type(index) is not int or not 0 <= index < 1 << 31):
            continue
        if name is not None and (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", name)):
            continue
        result[role] = dict(package=package, export_index=index, export_name=name,
                            file=row.get("file"), sha256=row.get("sha256"))
    return result


class TextureIndex:
    def __init__(self, parts):
        self._files = {}
        for part in parts:
            for role, row in (part.unreal or {}).get("resources", {}).items():
                texture = part.textures.get(role)
                digest = row.get("sha256")
                if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
                    continue
                key = role, row["package"].casefold(), row["export_index"], row["export_name"]
                # Missing files still contribute evidence of conflicting content.
                matches = self._files.setdefault(key, {})
                matches.setdefault(digest, None)
                if texture and Path(texture.path).name == row.get("file") and matches[digest] is None:
                    matches[digest] = texture

    def find(self, role, package, reference, digest=None):
        key = role, package.casefold(), *(reference or (None, None))
        matches = self._files.get(key, {})
        if digest is not None and (not isinstance(digest, str) or digest not in matches):
            return None
        return next(iter(matches.values())) if len(matches) == 1 else None

    def fill(self, parts):
        for part in parts:
            for role, row in (part.unreal or {}).get("resources", {}).items():
                if role in part.textures:
                    continue
                source = self.find(role, row["package"], (row["export_index"], row["export_name"]), row["sha256"])
                if source:
                    part.textures[role] = source
