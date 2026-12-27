"""Game-specific extraction adapters behind the shared bridge and UI contract.

Adapters are registered by extraction id, and a game profile's ``asset.extraction``
selects one.  Register an adapter here when another game's verified extraction is
available, and add its id to core ASSET_EXTRACTION_BACKENDS (checked on import).
Profiles with an asset.unreal_archive block use the shared Unreal archive adapter.
Folder grants, background jobs and atomic sidecar installation stay in the bridge.
Each adapter module implements only its game's archive/layout contract.
"""

from pathlib import Path

from app.settings.game_folders import GAME_KINDS
from core.games.registry import ASSET_EXTRACTION_BACKENDS, asset_spec
from . import gi, nte, unreal_archive, wwmi, zzz


class UnsupportedGame(ValueError):
    def __init__(self):
        super().__init__("Game rig/animation extraction is not available for this game yet.")


_ADAPTERS = {adapter.EXTRACTION: adapter for adapter in (wwmi, zzz, gi, nte)}
if set(_ADAPTERS) != ASSET_EXTRACTION_BACKENDS:
    raise RuntimeError("Extraction adapter registry and core ASSET_EXTRACTION_BACKENDS disagree")


def backend_for(kind):
    if kind not in GAME_KINDS:
        raise ValueError("Unknown game folder.")
    spec = asset_spec(kind)
    if spec is None or not spec.extraction:
        return None
    if spec.unreal_archive is not None:
        return unreal_archive.Adapter(spec.extraction)
    return _ADAPTERS.get(spec.extraction)


def require_backend(kind):
    backend = backend_for(kind)
    if backend is None:
        raise UnsupportedGame()
    return backend


def capabilities():
    result = {}
    for kind in GAME_KINDS:
        backend = backend_for(kind)
        result[kind] = {"extraction": backend is not None,
                        "index": hasattr(backend, "build_index") or hasattr(backend, "rebuild_characters")}
    return result


def validate_folder(kind, folder):
    if not Path(folder).is_dir():
        raise ValueError("Select an existing folder.")
    backend = backend_for(kind)
    if backend is not None:
        backend.validate_folder(folder)


def error_response(error):
    result = {"error": str(error)}
    if isinstance(error, UnsupportedGame):
        result["error_code"] = "gameExtract.unavailable"
    return result
