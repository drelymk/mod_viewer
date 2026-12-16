"""Modules a game profile selects for the Load Mod pipeline slots.

``core.games.modules`` defines the slots, their order and the module ids a
profile may name. This package holds the implementations: each module file
registers objects with ``register(slot, module_id)``, and the loader asks
``resolve(game, slot)`` for the module the game's profile selects.

Slot contracts (every module of a slot implements the same methods):

- ``mesh_build``: ``build(parsed, context, *, cache, geometry=None,
  geometry_only=False, texture_source=None)`` returns a ``MeshBuildResult``;
  ``semantics(parsed, context, *, active_mesh_keys=None)`` returns the mesh
  payload without geometry. A full load runs ``build`` twice (geometry only,
  then with texture semantics after Asset enrichment) on one builder.
- ``asset_enrichment``: ``enrich(parsed, context)`` returns
  ``(bindings, asset_resolution)``; it may replace ``parsed.game`` with the
  game of the matched Asset type.
- ``material_profiles``: ``assign(meshes, game)`` tags each mesh and returns
  the shared material-profile table.
- ``controls``: ``build(parsed, context, *, gating_vars,
  pending_new_sections=None, menu_image_source=None)`` returns
  ``{"toggles": ..., "menu": ...}``.

``mesh_build`` and ``asset_enrichment`` follow the INI-detected game, since
they run before an Asset type can override it; ``material_profiles`` and
``controls`` follow the game after that override.

To add a module: list its id in ``core.games.modules.PIPELINES``, implement
it in a new file of this package, and import that file in
``_import_module_files``.
"""

import threading

from core.games import modules as game_modules
from core.games.registry import pipeline_module

_PIPELINE = "load_mod"

_registry = {slot: {} for slot in game_modules.LOAD_MOD_SLOTS}
_loaded = False
_lock = threading.Lock()


def register(slot, module_id):
    """Class decorator registering one instance as ``module_id`` for ``slot``."""
    if module_id not in game_modules.PIPELINES[_PIPELINE].get(slot, ()):
        raise ValueError(f"unknown {_PIPELINE} module {slot}:{module_id}")

    def decorate(cls):
        if module_id in _registry[slot]:
            raise ValueError(f"duplicate {_PIPELINE} module {slot}:{module_id}")
        _registry[slot][module_id] = cls()
        return cls
    return decorate


def _import_module_files():
    # Imported on first use so that implementations may import the application
    # stages they wrap without an import cycle. Static imports keep them
    # visible to the frozen-build dependency scan.
    from . import default  # noqa: F401


def _ensure_loaded():
    global _loaded
    if _loaded:
        return
    with _lock:
        if not _loaded:
            _import_module_files()
            _loaded = True


def registered_modules():
    """Return ``{slot: frozenset(module ids)}`` of the implemented modules."""
    _ensure_loaded()
    return {slot: frozenset(modules) for slot, modules in _registry.items()}


def resolve(game, slot):
    """Return the module the game's profile selects for a Load Mod slot."""
    _ensure_loaded()
    module_id = pipeline_module(game, _PIPELINE, slot)
    try:
        return _registry[slot][module_id]
    except KeyError:
        raise LookupError(
            f"{_PIPELINE} module {slot}:{module_id} is not implemented") from None


__all__ = ["register", "registered_modules", "resolve"]
