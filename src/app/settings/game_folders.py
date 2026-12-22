"""Per-game config: ``gameFolders[kind] = {"path": <folder>, "Settings": {...}}``.

Every part is optional and an empty entry is dropped. A bare path string is the legacy
entry form; it is still read and rewritten as an object on the next save.

``Settings`` holds ``DefaultAni`` (default animation name), and for games whose extraction
needs user-supplied archive access, ``AesKey`` (``0x`` + 64 hex digits), ``Mappings`` and
``KeyManifest`` (absolute paths to native-picked files). Never log or echo key values."""

import os
import re

from core.games.registry import asset_types

from . import config


GAME_FOLDERS_KEY = "gameFolders"
PATH_KEY = "path"
SETTINGS_KEY = "Settings"
DEFAULT_ANI_KEY = "DefaultAni"
AES_KEY_KEY = "AesKey"
MAPPINGS_KEY = "Mappings"
KEY_MANIFEST_KEY = "KeyManifest"
GAME_KINDS = tuple(asset_types())
MAX_DEFAULT_ANIMATION_LENGTH = 500
MAX_PATH_LENGTH = 4096
AES_KEY_PATTERN = re.compile(r"0x[0-9A-Fa-f]{64}")
_KEEP = object()


def _validated_path(kind, path):
    if not isinstance(path, str) or not os.path.isabs(path) or len(path) > MAX_PATH_LENGTH:
        raise ValueError(f"Invalid game folder: {kind}.")
    return path


def _validated_default_animation(kind, name):
    if not isinstance(name, str) or not name.strip() or len(name) > MAX_DEFAULT_ANIMATION_LENGTH:
        raise ValueError(f"Invalid default animation: {kind}.")
    return name.strip()


def _validated_aes_key(kind, key):
    if not isinstance(key, str) or not AES_KEY_PATTERN.fullmatch(key):
        raise ValueError(f"Invalid AES key: {kind}.")
    return key


def _validated_mappings(kind, path):
    if not isinstance(path, str) or not os.path.isabs(path) or len(path) > MAX_PATH_LENGTH:
        raise ValueError(f"Invalid mappings file: {kind}.")
    return path


def _validated_key_manifest(kind, path):
    if (not isinstance(path, str) or not os.path.isabs(path)
            or len(path) > MAX_PATH_LENGTH or not path.lower().endswith(".json")):
        raise ValueError(f"Invalid AES key file: {kind}.")
    return path


_SETTING_VALIDATORS = {
    DEFAULT_ANI_KEY: _validated_default_animation,
    AES_KEY_KEY: _validated_aes_key,
    MAPPINGS_KEY: _validated_mappings,
    KEY_MANIFEST_KEY: _validated_key_manifest,
}


def _validated(value):
    """Return normalized entries (object form, empty entries dropped)."""
    if not isinstance(value, dict):
        raise ValueError("Game folders must be an object.")
    result = {}
    for kind, entry in value.items():
        if kind not in GAME_KINDS:
            raise ValueError(f"Unknown game folder: {kind}.")
        if isinstance(entry, str):
            entry = {PATH_KEY: entry}
        if not isinstance(entry, dict) or not set(entry) <= {PATH_KEY, SETTINGS_KEY}:
            raise ValueError(f"Invalid game folder: {kind}.")
        settings = entry.get(SETTINGS_KEY, {})
        if not isinstance(settings, dict) or not set(settings) <= set(_SETTING_VALIDATORS):
            raise ValueError(f"Invalid game settings: {kind}.")
        normalized = {}
        if PATH_KEY in entry:
            normalized[PATH_KEY] = _validated_path(kind, entry[PATH_KEY])
        kept = {key: _SETTING_VALIDATORS[key](kind, settings[key]) for key in settings}
        if kept:
            normalized[SETTINGS_KEY] = kept
        if normalized:
            result[kind] = normalized
    return result


def _paths(entries):
    return {kind: entry[PATH_KEY] for kind, entry in entries.items() if PATH_KEY in entry}


def _default_animations(entries):
    return {kind: entry[SETTINGS_KEY][DEFAULT_ANI_KEY]
            for kind, entry in entries.items() if DEFAULT_ANI_KEY in entry.get(SETTINGS_KEY, {})}


def _read_entries(config_file=None):
    return _validated(config.read_config(config_file).get(GAME_FOLDERS_KEY, {}))


def load_game_folders(config_file=None):
    return _paths(_read_entries(config_file))


def load_default_animations(config_file=None):
    return _default_animations(_read_entries(config_file))


def load_mappings(kind, config_file=None):
    """Read only the saved mapping selection for a package preview."""
    return _read_entries(config_file).get(kind, {}).get(SETTINGS_KEY, {}).get(MAPPINGS_KEY)


def load_game_source(kind, config_file=None):
    """The saved game source, with ``key_manifest`` present when a file was chosen."""
    if kind not in GAME_KINDS:
        raise ValueError(f"Unknown game folder: {kind}.")
    entry = _read_entries(config_file).get(kind, {})
    settings = entry.get(SETTINGS_KEY, {})
    source = {"path": entry.get(PATH_KEY), "key": settings.get(AES_KEY_KEY), "mappings": settings.get(MAPPINGS_KEY)}
    if KEY_MANIFEST_KEY in settings:
        source["key_manifest"] = settings[KEY_MANIFEST_KEY]
    return source


def _update_entry(kind, config_file, *, path=_KEEP, settings=None):
    """Set the path and/or settings of one kind (None clears a value), keeping all other config."""
    if kind not in GAME_KINDS:
        raise ValueError(f"Unknown game folder: {kind}.")
    config_value = config.read_config(config_file)
    entries = _validated(config_value.get(GAME_FOLDERS_KEY, {}))
    entry = dict(entries.get(kind, {}))
    if path is not _KEEP:
        if path is None:
            entry.pop(PATH_KEY, None)
        else:
            entry[PATH_KEY] = path
    if settings:
        current = dict(entry.get(SETTINGS_KEY, {}))
        for key, value in settings.items():
            if value is None:
                current.pop(key, None)
            else:
                current[key] = value
        if current:
            entry[SETTINGS_KEY] = current
        else:
            entry.pop(SETTINGS_KEY, None)
    entries = _validated({**entries, kind: entry})
    if entries:
        config_value[GAME_FOLDERS_KEY] = entries
    else:
        config_value.pop(GAME_FOLDERS_KEY, None)
    config.write_config(config_value, config_file)
    return entries


@config.transaction()
def save_game_folder(kind, path, config_file=None):
    """Set or (when *path* is None) clear one folder; its settings are kept."""
    return _paths(_update_entry(kind, config_file, path=path))


@config.transaction()
def save_game_source(kind, path, key, mappings, config_file=None, *, key_manifest=None):
    """Set a game's folder and its selected key and mappings sources together."""
    entries = _update_entry(kind, config_file, path=path,
                            settings={AES_KEY_KEY: key, MAPPINGS_KEY: mappings, KEY_MANIFEST_KEY: key_manifest})
    return _paths(entries)


_SETTING_KEYS = {"default_animation": DEFAULT_ANI_KEY, "aes_key": AES_KEY_KEY, "mappings": MAPPINGS_KEY,
                 "key_manifest": KEY_MANIFEST_KEY}


@config.transaction()
def save_game_settings(kind, config_file=None, **settings):
    """Set or clear (None or blank) the given settings of one game in one write.

    Keyword names are the profile settings fields. Omitted settings and the game folder are kept.
    Values are never echoed in errors."""
    if not settings or not set(settings) <= set(_SETTING_KEYS):
        raise ValueError(f"Invalid game settings: {kind}.")
    values = {}
    for field, value in settings.items():
        if value is not None and not isinstance(value, str):
            raise ValueError(f"Invalid game setting {field}: {kind}.")
        values[_SETTING_KEYS[field]] = (value or "").strip() or None
    return _default_animations(_update_entry(kind, config_file, settings=values))
