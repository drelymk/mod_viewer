"""One semantic analysis pass over an INI section projection."""

from dataclasses import dataclass, field

from .sections import ResourceTable, canonical_var_names, extract_resources
from .toggles import (extract_toggle_keys, extract_variable_defaults)
from .menu import extract_menu_toggles
from .simulation.program import global_initial_values
from .state import extract_draw_derived_rules, extract_state_rules, helper_visibility_rules
from .shapes import extract_shape_sliders
from .draw_groups import build_draw_groups
from .draw_scan import _scan_sections_for_draws
from .dnf import build_bool_alias_map
from .texture_roles import ComponentTextureBinding, TextureOverrideIndex
from .animations import discover_animation_clocks
from ..geometry.draw_call import DrawCall
from ..games.handlers import HANDLER_IDS


@dataclass
class IniAnalysis:
    """Named intermediate representation shared by controls and geometry."""

    sections: dict
    canonical_vars: dict
    resources: ResourceTable
    toggles: dict
    menu: dict
    state_rules: list
    shapes: list
    defaults: dict
    gating_vars: set
    animations: list = field(default_factory=list)
    draw_groups: list = field(default_factory=list)
    texture_override_index: TextureOverrideIndex = field(
        default_factory=TextureOverrideIndex)
    condition_aliases: dict = field(default_factory=dict)
    geometry_hashes: set = field(default_factory=set)
    draw_diagnostics: list = field(default_factory=list)
    component_texture_bindings: tuple = ()
    section_info: dict = field(default_factory=dict, repr=False)


def _component_texture_bindings(section_info, table):
    """Return the unconditional role bindings of geometry-free TextureOverrides.

    Such a section leaves its component to the original game, so the bindings
    only matter to a restored original part. A role bound conditionally, more
    than once or to an unresolved file is left out; the Asset texture stays.
    """
    result = []
    for section, info in section_info.items():
        match = info.get("geometry_match_at_end")
        if (match is None or not str(section).casefold().startswith("textureoverride")
                or info["draws"] or info["auto_draws"]
                or info.get("index_binding_history")
                or info.get("vertex_resources_at_end")):
            continue
        roles = []
        for role in DrawCall._TEXTURE_PREFIX:
            variants = (info.get("diffuse_variants_at_end") if role == "diffuse"
                        else ((info.get("aux_maps_at_end") or {}).get(role) or {})
                        .get("variants")) or []
            if len(variants) != 1 or variants[0].get("cond"):
                continue
            filename = table.get_ci(variants[0].get("res")).get("filename")
            if filename:
                roles.append((role, filename))
        if roles:
            result.append(ComponentTextureBinding(
                match.hash, match.first_index, tuple(roles)))
    return tuple(result)


def analyze_ini(sections, *, resources=None, var_prefix=None, source=None,
                seen=None, extra_gating_vars=None, qualified_vars=None,
                canonical_vars=None, resource_source=None, external_neutral=frozenset(),
                handlers=HANDLER_IDS, unformatted_blend=None,
                toggle_discovery=extract_toggle_keys, control_scope=None):
    """Analyze ``sections`` once and return all derived semantic models.

    Extractors accept the shared canonical spelling map so a normal load does
    not rescan every source line for each control family.  ``build_draw_groups``
    receives the already-known gating set instead of rediscovering toggles,
    menu variables and state rules internally. The shared draw scan also keeps
    a resolved texture index for INIs that do not produce any geometry groups.

    ``handlers`` limits the palette proofs to the enabled handler ids and
    ``unformatted_blend`` is the detected formats' Blend stride -> encoding map.
    ``toggle_discovery`` can replace the static toggle extractor.
    """
    if canonical_vars is None:
        canonical_vars = canonical_var_names(sections)
    resources = (ResourceTable.normalize(resources) if resources is not None
                 else extract_resources(sections))
    toggles = toggle_discovery(
        sections, var_prefix=var_prefix, source=source, canonical_vars=canonical_vars)
    menu = extract_menu_toggles(
        sections, var_prefix=var_prefix, source=source,
        canonical_vars=canonical_vars, resources=resources)
    if control_scope:
        prefix = var_prefix or ""
        declared = global_initial_values(sections)
        shared = extract_menu_toggles(control_scope, var_prefix=var_prefix, source=source,
                                      canonical_vars=canonical_vars)
        for key, item in shared.items():
            columns = [item, *item.get("cycles", ()), *item.get("effects", ())]
            if all(col["var"][len(prefix):].casefold() in declared for col in columns):
                menu.setdefault(key, dict(item, readonly=True, shared=True))
        keys = toggle_discovery(control_scope, var_prefix=var_prefix, source=source,
                                canonical_vars=canonical_vars)
        for key, item in keys.items():
            if (item["section"].casefold() != "keymodviewerpresent"
                    and all(v[len(prefix):].casefold() in declared for v in item["vars"])):
                toggles.setdefault(key, dict(item, readonly=True, shared=True))
    condition_aliases = build_bool_alias_map(
        sections, toggle_keys=toggles, menu=menu, var_prefix=var_prefix)
    state_rules = extract_state_rules(
        sections, var_prefix=var_prefix, canonical_vars=canonical_vars,
        condition_aliases=condition_aliases)
    gating_vars = {
        var for info in toggles.values() for var in info.get("vars", {})
    }
    for info in toggles.values():
        gating_vars.update(info.get("preview_vars", {}))
    gating_vars.update(info["var"] for info in menu.values())
    gating_vars.update(cycle["var"] for info in menu.values()
                       for cycle in info.get("cycles", ()))
    gating_vars.update(
        effect["var"] for info in menu.values()
        for effect in info.get("effects", [])
    )
    gating_vars.update(rule["var"] for rule in state_rules)
    for var in extra_gating_vars or ():
        canonical = canonical_vars.get(str(var).casefold(), str(var))
        gating_vars.add(f"{var_prefix or ''}{canonical}")
    # Conditions are read from the source before the per-INI namespace is
    # applied by normalize_dnf, so the scanner needs the source spellings.
    # The public analysis set remains namespaced for control/panel consumers.
    scan_prefix = var_prefix or ""
    scan_gating_vars = {
        value[len(scan_prefix):] if scan_prefix and value.startswith(scan_prefix)
        else value
        for value in gating_vars
    }

    # Slider-less WWMI sparse keys apply only when their weight is derived
    # from controls by state rules, here literal writes in draw sections.
    shapes = extract_shape_sliders(
        sections, resources, var_prefix=var_prefix, source=source,
        canonical_vars=canonical_vars, include_derived=True)
    draw_rules = helper_visibility_rules(
        sections, getattr(toggles, "helper_gates", {}), scan_gating_vars,
        scan_prefix, canonical_vars, condition_aliases)
    draw_rules += extract_draw_derived_rules(
        sections, [item["name"] for item in shapes if item.get("derived")],
        scan_gating_vars, var_prefix=var_prefix,
        canonical_vars=canonical_vars, condition_aliases=condition_aliases)
    draw_rules += getattr(toggles, "draw_rules", ())
    state_rules += draw_rules
    gating_vars.update(rule["var"] for rule in draw_rules)
    scan_gating_vars.update(rule["var"][len(scan_prefix):] for rule in draw_rules)
    # Settled frame flags describe the active preview. Replaying their
    # literal Present writes against startup-only values would reset them
    # before the viewer has executed the frame that establishes them.
    frame_values = dict.fromkeys(getattr(toggles, "frame_flags", ()), "1")
    frame_values.update(getattr(toggles, "frame_values", {}))
    frame_defaults = {
        f"{scan_prefix}{canonical_vars.get(name.casefold(), name)}": value
        for name, value in frame_values.items()
    }
    frame_vars = set(frame_defaults)
    state_rules = [rule for rule in state_rules if rule["var"] not in frame_vars]
    gating_vars.update(frame_vars)
    scan_gating_vars.update(var[len(scan_prefix):] for var in frame_vars)
    ruled = {rule["var"].casefold() for rule in state_rules}
    shapes = [item for item in shapes
              if not item.get("derived") or item["var"].casefold() in ruled]
    defaults = extract_variable_defaults(
        sections, var_prefix=var_prefix, canonical_vars=canonical_vars,
        zero_initialized=[item["name"] for item in shapes if item.get("derived")])
    defaults.update(frame_defaults)
    animation_analysis = discover_animation_clocks(
        sections, var_prefix=var_prefix, canonical_vars=canonical_vars,
        qualified_vars=qualified_vars, condition_aliases=condition_aliases)

    analysis = IniAnalysis(
        sections=sections,
        canonical_vars=canonical_vars,
        resources=resources,
        toggles=toggles,
        menu=menu,
        state_rules=state_rules,
        shapes=shapes,
        defaults=defaults,
        gating_vars=gating_vars,
        animations=list(animation_analysis.clocks),
        condition_aliases=condition_aliases,
    )
    # Only TextureOverrides can own draw groups, geometry matches or texture
    # replacements. Standalone command lists still contribute controls above.
    if not any(name.lower().startswith("textureoverride") for name in sections):
        return analysis

    section_info = _scan_sections_for_draws(
        sections, var_prefix, scan_gating_vars, animation_analysis.frame_vars,
        qualified_vars, resources=resources, condition_aliases=condition_aliases,
        canonical_vars=canonical_vars, frame_flags=getattr(toggles, "frame_flags", ()))
    analysis.section_info = section_info
    analysis.draw_groups = build_draw_groups(
        sections, resources, var_prefix=var_prefix, source=source,
        seen=seen, gating_vars=scan_gating_vars,
        animation_vars=animation_analysis.frame_vars,
        qualified_vars=qualified_vars, section_info=section_info,
        resource_source=resource_source, external_neutral=external_neutral,
        handlers=handlers, unformatted_blend=unformatted_blend,
        diagnostics=analysis.draw_diagnostics,
        simulation_outcomes=getattr(toggles, "outcomes", None))
    analysis.texture_override_index = section_info.texture_override_index
    analysis.component_texture_bindings = _component_texture_bindings(section_info, resources)
    analysis.geometry_hashes = {
        match.hash for name, info in section_info.items()
        if name.lower().startswith("textureoverride")
        and (match := info.get("geometry_match_at_end"))}
    return analysis
