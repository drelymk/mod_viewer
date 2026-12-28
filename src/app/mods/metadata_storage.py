"""Shared metadata loading, atomic file replacement and transaction lock."""

import json
import os
import tempfile
import threading

from core.mod_source import is_archive_path


METADATA_NAME = ".mod_viewer.json"

_LOCK = threading.RLock()


def load(folder_path, source=None):
    try:
        if source is not None:
            data = json.loads(source.read_text(
                source.resolve_resource(METADATA_NAME)))
        elif is_archive_path(folder_path):
            return {}
        else:
            with open(os.path.join(folder_path, METADATA_NAME), encoding="utf-8") as fh:
                data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError, UnicodeError):
        return {}


def _save(folder_path, data):
    if is_archive_path(folder_path):
        return {"saved": False,
                "error": "Viewer metadata cannot be saved for compressed mods."}
    path = os.path.join(folder_path, METADATA_NAME)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=folder_path,
                                         prefix=METADATA_NAME + ".", suffix=".tmp", delete=False) as fh:
            temp_path = fh.name
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(temp_path, path)
        temp_path = None
    finally:
        if temp_path is not None:
            os.unlink(temp_path)
    return {"saved": True, "path": path}


def _package_document(folder_path):
    """Keep malformed or linked metadata untouched when merging a package selection."""
    path = os.path.join(folder_path, METADATA_NAME)
    if is_archive_path(folder_path) or os.path.islink(path) or (hasattr(os.path, "isjunction") and os.path.isjunction(path)):
        raise ValueError("Package metadata requires a regular file inside the mod folder.")
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("package_textures", {}), dict):
        raise ValueError("Invalid package texture metadata.")
    return data


def package_textures(folder_path):
    with _LOCK:
        return _package_document(folder_path).get("package_textures", {})


def save_package_texture(folder_path, identity, role, key, *, reset):
    with _LOCK:
        data = _package_document(folder_path)
        records = data.setdefault("package_textures", {})
        values = records.setdefault(identity, {})
        if not isinstance(values, dict):
            raise ValueError("Invalid package texture choices.")
        if (reset and role not in values) or (not reset and role in values and values[role] == key):
            return {"saved": True}
        if reset:
            del values[role]
        else:
            values[role] = key
        if not values:
            del records[identity]
        if not records:
            del data["package_textures"]
        return _save(folder_path, data)
