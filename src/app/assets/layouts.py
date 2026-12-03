"""Asset layout queries: branch on an Asset type's declared layout and capabilities.

Asset types are declared by game profiles (``asset`` objects).  The layout
(``hash_components`` or ``component_metadata``) selects the loader, index and
enrichment family; capabilities replace per-type branches inside a family.
Unknown Asset types answer False.
"""

from core.games.registry import asset_spec


def is_component_metadata(asset_type):
    spec = asset_spec(asset_type)
    return spec is not None and spec.layout == "component_metadata"


def is_hash_components(asset_type):
    spec = asset_spec(asset_type)
    return spec is not None and spec.layout == "hash_components"


def capability(asset_type, name):
    spec = asset_spec(asset_type)
    return bool(spec is not None and getattr(spec, name))
