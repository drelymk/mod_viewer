"""Modules a game profile selects for the Load Package Mod pipeline slots.

A package mod is a container of game packages that replaces packages of the
game's own archives (view-only here). ``core.games.modules`` defines the slots
and the module ids a profile may name; this package holds the implementations.
Each module file registers one object with ``register(slot, module_id)`` and the
bridge asks ``resolve(game, slot)`` for the module the game's profile selects.

Slot contracts (every module of a slot implements the same methods):

- ``package_index``: ``detect(source, spec)`` returns whether a directory source
  holds this game's containers; ``index(source, spec)`` returns
  a ``PackageSet`` (containers, the packages they replace, warnings).
- ``asset_link``: ``link(package_set, game)`` returns a ``LinkPlan``: the
  characters whose packages the mod replaces and the extracted Asset linked to
  each by evidence.
- ``model_build``: ``build(plan, character, *, cancel, progress)`` returns a
  ``BuiltView`` (an app-owned Asset root and index record) or a ``DirectView``
  (a session with geometry ready and optional updates still pending).

The default module of every slot is ``none``: the game does not support package
mods and every method raises ``UnsupportedPackageMod``.

To add a module: list its id in ``core.games.modules.PIPELINES``, implement it
in a new file of this package, and import that file in ``_import_module_files``.
"""

from .._registry import Registry
from core.games.registry import pipeline_module

_PIPELINE = "load_package_mod"


class UnsupportedPackageMod(ValueError):
    """The game's profile selects no module for this step."""


def _import_module_files():
    # Imported on first use so that implementations may import application
    # stages without an import cycle; static imports keep them visible to the
    # frozen-build dependency scan.
    from . import direct_overlay, extraction_overlay, extraction_source, none, unreal_iostore  # noqa: F401


_implementations = Registry(_PIPELINE, _import_module_files)
_registry = _implementations.entries
register = _implementations.register
registered_modules = _implementations.registered_modules
module = _implementations.module


def resolve(game, slot):
    """Return the module the game's profile selects for a package-mod slot."""
    return module(slot, pipeline_module(game, _PIPELINE, slot))


__all__ = ["UnsupportedPackageMod", "register", "registered_modules", "resolve"]
