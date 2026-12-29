"""Project analyzed mod semantics into application control state."""

import os

from core.geometry.mesh_builder import build_mesh_semantics
from core.ini.condition import is_namespaced
from core.ini.state import control_dependencies
from core.resource_paths import safe_resource_path

from app.mods.analysis import _ini_rel, analyze_mod_inis
from app.mods import load_modules


_VARIANT_FIELDS = (
    "texture_variants", "normal_map_variants", "normal_data_variants",
    "light_map_variants", "material_map_variants", "emission_map_variants",
    "opacity_map_variants",
)


def _gating_vars_from_entries(entries):
    """Collect variables that decide entries' visibility or textures."""
    found = set()
    for entry in entries:
        for group in entry.get("conditions", []):
            for cond in group:
                found.add(cond["var"])
        for field in _VARIANT_FIELDS:
            for variant in entry.get(field, []):
                for group in variant.get("conditions", []):
                    for cond in group:
                        found.add(cond["var"])
    return found


def _gating_vars(payload):
    """Variables that decide some mesh's visibility or its texture."""
    return _gating_vars_from_entries(
        entry for entry in payload.values() if isinstance(entry, dict))


def _gating_vars_from_mesh_semantics(semantics, active_mesh_keys=None):
    """Collect control gates from an already-built mesh semantic projection."""
    if active_mesh_keys is None:
        entries = semantics.values()
    else:
        entries = (semantics[key] for key in active_mesh_keys
                   if key in semantics)
    return _gating_vars_from_entries(entries)


def _shader_choices(groups, variables):
    """Keep authored shader choices inspectable without guessing material roles."""
    choices = {}
    if variables:
        for group in groups:
            for draw in group.get("draws", ()):
                for item in draw.get("slot_textures", ()):
                    if item.slot < 0 or not item.file or not item.replay:
                        continue
                    for branch in item.conditions:
                        for name, _, _ in branch:
                            if name in variables:
                                key = (item.slot, item.file, item.conditions)
                                choices.setdefault(name, {})[key] = {
                                    "slot": item.slot, "resource": item.resource,
                                    "conditions": item.dnf,
                                }
    return {name: list(items.values()) for name, items in choices.items()
            if len({key[1] for key in items}) > 1}


def build_toggle_panel(toggle_keys, toggle_defaults, gating_vars, mod_dir=None,
                       pending_new_sections=None, *, state_rules=(), groups=()):
    """Build the Toggle panel projection from analyzed key sections."""
    pending_new_sections = pending_new_sections or {}
    gating_vars = control_dependencies(gating_vars, state_rules)
    shader_choices = _shader_choices(groups, {
        var for info in toggle_keys.values() for var in (*info["vars"], *info.get("preview_vars", {}))
        if var not in gating_vars})
    panel = {}
    for section, info in toggle_keys.items():
        cycle_vars = {**info["vars"], **info.get("preview_vars", {})}
        gated = {v: vals for v, vals in cycle_vars.items()
                 if v in gating_vars}
        choices = [choice for var in cycle_vars for choice in shader_choices.get(var, ())]
        wired = bool(gated or choices)
        if wired:
            shown_vars = gated or info["vars"]
        else:
            ini_name = (
                _ini_rel(info["ini_path"], mod_dir) if mod_dir
                else os.path.basename(info["ini_path"])
            ) if info.get("ini_path") else None
            is_pending_new = (
                bool(ini_name)
                and info.get("section") in pending_new_sections.get(ini_name, ())
            )
            if not is_pending_new:
                continue
            shown_vars = {
                v: vals for v, vals in info["vars"].items()
                if not is_namespaced(v)
            }
        if not shown_vars:
            continue
        panel[section] = {
            "name": info["name"],
            "key": info["key_display"] or info["key"],
            "source": info["source"],
            "ini": (
                _ini_rel(info["ini_path"], mod_dir)
                if info.get("ini_path") and mod_dir else info.get("ini_path")
            ),
            "section": info.get("section"),
            "wired": wired,
            **({"presses": info["presses"]} if info.get("presses") else {}),
            **({"shader_choices": choices} if choices and not gated else {}),
            # Command-list cycles are shown and previewed but never rewritten.
            "readonly": bool(info.get("readonly")),
            "vars": [
                {
                    "var": var,
                    "values": values,
                    "default": toggle_defaults.get(var, values[0]),
                }
                for var, values in shown_vars.items()
            ],
            # Preserve the complete aligned tuple for Record-mode evaluation.
            "cycle_vars": [
                {
                    "var": var,
                    "values": values,
                    "default": toggle_defaults.get(var, values[0]),
                }
                for var, values in cycle_vars.items()
            ],
        }
    return panel


def _attach_menu_image(panel_item, info, mod_dir, source, image_source):
    if image_source is None:
        return
    resolve = source.resolve_resource if source is not None \
        else lambda value: safe_resource_path(mod_dir, value)
    image_path = resolve(info.get("image_file"))
    exists = source.is_file if source is not None else os.path.isfile
    if not image_path or not exists(image_path):
        return
    panel_item["image"] = image_source(image_path)


def build_menu_panel(menu_slots, toggle_defaults, mod_dir=None, source=None,
                     image_source=None):
    """Build the read-only projection of a mod's clickable menu."""
    panel = {}
    for key in sorted(menu_slots, key=lambda k: (
            menu_slots[k]["source"] or "",
            1 if menu_slots[k].get("kind") == "shape_slider" else 0,
            menu_slots[k].get("slot", 0))):
        info = menu_slots[key]
        if info.get("kind") == "shape_slider":
            panel[key] = {
                "kind": "shape_slider",
                "name": info["name"],
                "source": info["source"],
                "ini": (
                    _ini_rel(info["ini_path"], mod_dir)
                    if info.get("ini_path") and mod_dir else info.get("ini_path")
                ),
                "section": info["section"],
                "var": info["var"],
                "min": info["min"],
                "max": info["max"],
                "step": info["step"],
                "default": toggle_defaults.get(info["var"], "0"),
            }
            _attach_menu_image(
                panel[key], info, mod_dir, source, image_source)
            continue
        panel[key] = {
            "name": info["name"],
            "slot": info["slot"],
            "source": info["source"],
            "ini": (
                _ini_rel(info["ini_path"], mod_dir)
                if info.get("ini_path") and mod_dir else info.get("ini_path")
            ),
            "section": info["section"],
            "var": info["var"],
            "values": info["values"],
            "default": toggle_defaults.get(info["var"], info["values"][0]),
            "effects": info["effects"],
        }
        if info.get("cycles"):
            panel[key]["cycles"] = [{**cycle, "default": toggle_defaults.get(
                cycle["var"], cycle["values"][0])} for cycle in info["cycles"]]
        _attach_menu_image(panel[key], info, mod_dir, source, image_source)
    return panel


def _control_semantic_projection(parsed, context, pending_new_sections=None,
                                 *, gating_vars=None, menu_image_source=None):
    """Build controls and state from one already-authoritative analysis."""
    if gating_vars is None:
        gating_vars = _gating_vars_from_groups(
            parsed.groups, context.mod_dir, parsed.game.game,
            source=context.source)
    gating_vars = set(gating_vars or ())
    gating_vars.update(getattr(parsed, "animation_control_vars", ()))
    panels = load_modules.resolve(parsed.game, "controls").build(
        parsed, context, gating_vars=gating_vars,
        pending_new_sections=pending_new_sections,
        menu_image_source=menu_image_source)
    return {
        "controls": {
            "toggles": panels["toggles"],
            "menu": panels["menu"],
            "present": parsed.present,
        },
        "state": {
            "rules": parsed.state_rules,
            "defaults": parsed.defaults,
        },
    }


def _gating_vars_from_groups(groups, mod_dir=None, game_profile=None,
                             active_mesh_keys=None, source=None):
    """Collect gating variables without requiring geometry files."""
    if active_mesh_keys is not None:
        semantics = build_mesh_semantics(
            groups, mod_dir, game_profile=game_profile, source=source)
        return _gating_vars_from_mesh_semantics(semantics, active_mesh_keys)

    return _gating_vars_from_entries(
        draw for group in groups for draw in group.get("draws", []))


def load_present_state(context):
    """Read only the logical PRESENT projection from authoritative INIs."""
    return analyze_mod_inis(context.ini).present


def load_control_state(context, pending_new_sections=None,
                       active_mesh_keys=None, *, menu_image_source=None):
    """Read control semantics without constructing mesh geometry."""
    parsed = analyze_mod_inis(context.ini)
    detected = parsed.game
    # Asset hash recovery can turn an otherwise unreferenced toggle variable
    # into a draw's conditional texture binding, just as on the full load path.
    load_modules.resolve(detected, "asset_enrichment").enrich(parsed, context)
    if active_mesh_keys is not None:
        semantics = load_modules.resolve(detected, "mesh_build").semantics(
            parsed, context)
        gating_vars = _gating_vars_from_mesh_semantics(
            semantics, active_mesh_keys)
    else:
        gating_vars = _gating_vars_from_groups(parsed.groups)
    return _control_semantic_projection(
        parsed, context, pending_new_sections, gating_vars=gating_vars,
        menu_image_source=menu_image_source)


def unwired_pending_sections(snapshot, pending_new_sections):
    """Find newly-added toggle sections that still gate no mesh."""
    if not pending_new_sections:
        return {}
    parsed = analyze_mod_inis(snapshot)
    gating = _gating_vars_from_groups(parsed.groups)
    by_name = {record.relative_path: record for record in snapshot.records}
    result = {}
    for ini_name, sections in pending_new_sections.items():
        if not sections:
            continue
        record = by_name.get(ini_name)
        if record is None:
            continue
        still_unwired = [
            section for section in sections
            if not any(
                var in gating for var in parsed.toggles.get(
                    f"{record.var_prefix or ''}{section}", {}).get("vars", {}))
        ]
        if still_unwired:
            result[ini_name] = still_unwired
    return result
