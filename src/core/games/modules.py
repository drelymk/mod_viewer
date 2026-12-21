"""Pipeline slots and the module ids a game profile may select for them.

A pipeline is a fixed, ordered sequence of slots. Each slot has a contract
implemented by one or more application modules, identified by id. A game
profile's optional ``modules`` object maps ``pipeline -> slot -> module id``;
a slot it omits, and every slot of a mod with no game profile, uses the slot's
default module. The implementations are application code registered under
these ids; this table only lists the ids so that profiles are validated when
they load. A new module adds its id here and its implementation in the
application without changing an existing module.
"""

from types import MappingProxyType

from .formats import _ID_RE, _fail, _object


# Slot order is the pipeline's execution order.
LOAD_MOD_SLOTS = (
    "toggle_discovery",   # [Key...] sections -> toggle cycles (runs inside per-INI analysis)
    "mesh_build",         # draw groups -> mesh payload, textures and geometry
    "asset_enrichment",   # Asset bindings, texture semantics and opacity
    "material_profiles",  # per-mesh material kind and shared profile table
    "controls",           # toggle and menu panels
)

# Opening a game's package mod (an archive container that replaces game
# packages) has its own pipeline; the default is "none" (unsupported).
LOAD_PACKAGE_MOD_SLOTS = (
    "package_index",  # containers -> the packages they provide
    "asset_link",     # replaced packages -> characters and extracted Assets
    "model_build",    # base + container packages -> a viewable Asset folder
)

PIPELINES = MappingProxyType({
    "load_mod": MappingProxyType({
        "toggle_discovery": frozenset({"static_patterns", "xxmi_simulation"}),
        "mesh_build": frozenset({"buffer_draws"}),
        "asset_enrichment": frozenset({"asset_folders"}),
        "material_profiles": frozenset({"material_kind_rules"}),
        "controls": frozenset({"ini_controls"}),
    }),
    "load_package_mod": MappingProxyType({
        "package_index": frozenset({"none", "unreal_iostore"}),
        "asset_link": frozenset({"none", "extraction_source"}),
        "model_build": frozenset({"none", "extraction_overlay", "direct_overlay"}),
    }),
})

DEFAULT_MODULES = MappingProxyType({
    "load_mod": MappingProxyType({
        "toggle_discovery": "static_patterns",
        "mesh_build": "buffer_draws",
        "asset_enrichment": "asset_folders",
        "material_profiles": "material_kind_rules",
        "controls": "ini_controls",
    }),
    "load_package_mod": MappingProxyType({
        "package_index": "none",
        "asset_link": "none",
        "model_build": "none",
    }),
})


def parse_modules(value, source):
    """Validate a profile's ``modules`` object; return the complete selection.

    Every pipeline and slot is present in the result: omitted ones take the
    default module.
    """
    selected = {pipeline: dict(slots) for pipeline, slots in DEFAULT_MODULES.items()}
    if value is not None:
        _object(value, source, "modules", PIPELINES)
        for pipeline, slots in value.items():
            path = f"modules.{pipeline}"
            _object(slots, source, path, PIPELINES[pipeline])
            for slot, module_id in slots.items():
                if not isinstance(module_id, str) or not _ID_RE.fullmatch(module_id):
                    _fail(source, f"{path}.{slot}", "must match ^[a-z][a-z0-9_]*$")
                if module_id not in PIPELINES[pipeline][slot]:
                    _fail(source, f"{path}.{slot}",
                          f"unknown {slot} module {module_id!r}")
                selected[pipeline][slot] = module_id
    return MappingProxyType({
        pipeline: MappingProxyType(slots) for pipeline, slots in selected.items()})


__all__ = [
    "DEFAULT_MODULES", "LOAD_MOD_SLOTS", "LOAD_PACKAGE_MOD_SLOTS", "PIPELINES",
    "parse_modules"]
