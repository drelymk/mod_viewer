"""Aggregate the semantic analysis of all INIs in one selected mod."""

import os
import re
from collections import Counter
from dataclasses import dataclass, field
from functools import partial

from core.geometry.semantics import deduplicate_draws
from core.geometry.component_coverage import collect_component_overrides
from core.editing.present import SECTION_NAME as PRESENT_SECTION
from core.ini.analysis import analyze_ini
from core.ini.document import IniDocument, load_ini_document
from core.ini.snapshot import IniRecord, ModIniSnapshot
from core.ini.draw_scan import gating_var_names
from core.ini.menu import extract_controller_toggles
from core.ini.simulation import namespaced_initial_globals
from core.ini.simulation.shared import bind_control_scopes
from core.ini.skeleton_programs import pixel_draw_lists
from core.ini.sections import (canonical_var_names, extract_ini_namespace,
                               extract_resources, sections_from_document)
from core.ini.animations import (
    compute_animation_control_vars, discover_compute_animations,
    discover_sparse_present_animations,
)
from core.games.formats import enabled_handlers, enabled_unformatted_blend
from core.materials.game_profile import (
    GameDetection, collect_game_evidence, resolve_game_detection)
from core.mod_source import DirectoryModSource, read_scope

from app.mods import load_modules


_DIRECT_FORWARD_RE = re.compile(
    r'^\$\\(?P<namespace>[^\\\s]+(?:\\[^\\\s]+)*)\\(?P<target>\w+)\s*=\s*\$(?P<source>\w+)$',
    re.I)
_VARIANT_FIELDS = (
    "texture_variants", "normal_map_variants", "normal_data_variants",
    "light_map_variants", "material_map_variants", "emission_map_variants",
    "opacity_map_variants",
)


@dataclass
class ParsedModAnalysis:
    """Named result of the shared per-INI semantic analysis pass."""

    groups: list
    toggles: dict
    menu: dict
    defaults: dict
    state_rules: list
    present: dict
    game: GameDetection
    animations: list = field(default_factory=list)
    animation_control_vars: set = field(default_factory=set)
    resource_files: list = field(default_factory=list)
    texture_override_indexes: list = field(default_factory=list)
    component_texture_bindings: list = field(default_factory=list)
    draw_diagnostics: list = field(default_factory=list)
    component_overrides: tuple = ()

    def __iter__(self):
        """Preserve six-value unpacking for ParsedModAnalysis callers."""
        yield self.groups
        yield self.toggles
        yield self.menu
        yield self.defaults
        yield self.state_rules
        yield self.present


def _path_key(path):
    """Normalize an optional authored resource path for matching."""
    return os.path.normcase(os.path.normpath(path)) if path else None


def _group_position_files(group):
    """Return every position buffer used by a group's draws."""
    position_files = {_path_key(group.get("position_file"))}
    position_files.update(_path_key(draw.position_file)
                          for draw in group.get("draws", []))
    position_files.discard(None)
    return position_files


def _attach_shape_sliders(groups, shape_sliders):
    """Attach morphs to groups that use their base buffer on any draw.

    Some generated mods switch ``ib``/``vb0`` halfway through one override,
    so a group can contain draws backed by several position buffers.
    ``mesh_builder`` performs the final per-draw filter; it needs every
    matching morph here.
    """
    for group in groups:
        position_files = _group_position_files(group)
        matches = [slider for slider in shape_sliders
                   if _path_key(slider.get("base_file")) in position_files]
        if matches:
            group["shape_sliders"] = matches


def _is_plain_shape_slider_compute(animation, shape_sliders):
    """Identify a compute chain fully represented by authored shape sliders."""
    if animation.get("pose") is not None or animation.get("conditions"):
        return False
    passes = animation.get("shape_passes") or ()
    if not passes:
        return False
    program = animation.get("program") or {}
    commands = program.get("commands") or ()
    track_id = animation.get("track_id")
    if not track_id:
        return False
    assigned_vars = {
        str(command.get("variable", "")).casefold()
        for command in commands
        if command.get("op") == "set"
    }
    animation_base = _path_key(animation.get("base_file"))
    if not animation_base:
        return False
    sparse_fields = {
        "shape_id", "buffer_shape_id", "sparse_entry_offset", "offset_file",
        "vertex_id_file", "vertex_offset_file",
    }

    for index, shape_pass in enumerate(passes):
        dispatches = [
            command for command in commands
            if command.get("op") == "dispatch"
            and command.get("kind") == "shape"
            and command.get("track_id") == track_id
            and command.get("pass") == index
        ]
        if len(dispatches) != 1:
            return False
        phase = dispatches[0].get("phase")
        if not isinstance(phase, dict) or phase.get("kind") != "variable":
            return False
        phase_var = str(phase.get("variable") or "").casefold()
        target_file = _path_key(shape_pass.get("target_file"))
        if (not phase_var or phase_var in assigned_vars or not target_file):
            return False

        matched = any(
            slider.get("kind") == "shape_slider"
            and slider.get("authored_slider") is True
            and slider.get("mode") is None
            and not sparse_fields.intersection(slider)
            and str(slider.get("var", "")).casefold() == phase_var
            and _path_key(slider.get(
                "shader_base_file", slider.get("base_file"))) == animation_base
            and _path_key(slider.get("target_file")) == target_file
            for slider in shape_sliders or ()
        )
        if not matched:
            return False
    return True


def _attach_sparse_animations(groups, animations):
    """Attach WWMI sparse animations by their authored base position file."""
    for group in groups:
        if group.get("_compute_animation") is not None:
            continue
        position_files = _group_position_files(group)
        matches = [animation for animation in animations
                   if _path_key(animation.get("base_file")) in position_files]
        if len(matches) == 1:
            group["_compute_animation"] = matches[0]


def _ini_scope(ini_path, folder_path, multi, source=None):
    """Namespace an INI's variables so sibling INIs cannot collide."""
    if not multi:
        return None, None
    ini_rel = _ini_rel(ini_path, folder_path, source=source)
    rel_dir = os.path.dirname(ini_rel)
    if rel_dir not in ("", "."):
        source_name = rel_dir.replace("\\", "/")
    else:
        source_name = os.path.splitext(os.path.basename(ini_rel))[0]
    # ``source`` is a compact UI grouping label, not the parser identity.
    identity = os.path.splitext(ini_rel)[0]
    return f"{identity}::", source_name


def _ini_rel(ini_path, folder_path, source=None):
    if source is None:
        source = getattr(ini_path, "source", None)
    if source is not None and source.is_resource_reference(ini_path):
        return source.logical_path(ini_path)
    return os.path.relpath(ini_path, folder_path).replace(os.sep, "/")


def _rebase_resources(resources, ini_path, folder_path, source=None):
    """Make filenames authored relative to a nested INI root-relative."""
    if source is None:
        source = getattr(ini_path, "source", None)
    rel_dir = (os.path.dirname(_ini_rel(ini_path, folder_path, source=source))
               if source is not None
               else os.path.relpath(os.path.dirname(ini_path), folder_path))
    if rel_dir == os.curdir:
        return resources
    for info in resources.values():
        filename = info.get("filename")
        if filename:
            info["filename"] = os.path.normpath(os.path.join(rel_dir, filename))
    return resources


def _mapped_value(mapping, path):
    """Read a staged mapping using either its authored or normalized path key."""
    if not mapping:
        return None
    value = mapping.get(path)
    if value is not None:
        return value
    normalized = os.path.normcase(os.path.abspath(path))
    for candidate, value in mapping.items():
        if os.path.normcase(os.path.abspath(candidate)) == normalized:
            return value
    return None


def _extract_namespace_forwarding(record, namespace_targets):
    """Resolve direct qualified-variable assignments to known namespaces."""
    result = []
    seen = set()
    canonical = record["canonical_vars"]
    present_sections = (
        lines for section, lines in record["sections"].items()
        if str(section).casefold() == "present")
    for lines in present_sections:
        for raw in lines:
            line = str(raw).split(";", 1)[0].strip()
            match = _DIRECT_FORWARD_RE.fullmatch(line)
            if not match:
                continue
            target_record = namespace_targets.get(
                match.group("namespace").casefold())
            if target_record is None:
                continue
            source_local = canonical.get(
                match.group("source").casefold(), match.group("source"))
            target_local = target_record["canonical_vars"].get(
                match.group("target").casefold(), match.group("target"))
            source_var = f"{record['var_prefix'] or ''}{source_local}"
            target_var = f"{target_record['var_prefix'] or ''}{target_local}"
            key = (source_var.casefold(), target_var.casefold())
            if key in seen:
                continue
            seen.add(key)
            result.append({
                "source_var": source_var,
                "source_local": source_local,
                "destination": target_var,
                "destination_local": target_local,
                "namespace": match.group("namespace"),
                "source_ini": record["ini_path"],
                "target_ini": target_record["ini_path"],
            })
    return result


def _gating_vars_from_groups(groups):
    """Collect variables used by draw visibility and texture variants."""
    found = set()
    for group in groups:
        for entry in group.get("draws", []):
            for clauses in entry.conditions:
                found.update(clause["var"] for clause in clauses)
            for field_name in _VARIANT_FIELDS:
                for variant in getattr(entry, field_name, []):
                    for clauses in variant.get("conditions", []):
                        found.update(clause["var"] for clause in clauses)
    return found


def _qualified_vars_from_targets(namespace_targets):
    """Map qualified reads to gated variables owned by unique namespaces."""
    result = {}
    for record in namespace_targets.values():
        namespace = record.get("namespace")
        if not namespace:
            continue
        local_vars = set(gating_var_names(record["sections"]))
        local_vars.update(record.get("extra_gating_vars", ()))
        for local_var in local_vars:
            canonical = record["canonical_vars"].get(
                str(local_var).casefold(), str(local_var))
            result[f"\\{namespace}\\{canonical}".casefold()] = (
                f"{record['var_prefix'] or ''}{canonical}")
    return result


def build_mod_ini_snapshot(ini_paths, folder_path, documents=None,
                           overrides=None, source=None, *, require_documents=False):
    """Project each current document once, retaining its file identity."""
    paths = list(ini_paths)
    if source is None and paths:
        source = getattr(paths[0], "source", None)
    records = []
    with read_scope(source):
        for path in paths:
            text = _mapped_value(overrides, path)
            document = (IniDocument.from_string(text, path=path)
                        if text is not None else _mapped_value(documents, path))
            if document is None:
                if require_documents:
                    raise ValueError(f"Missing authoritative INI document: {path}")
                document = load_ini_document(path, source)
            sections = sections_from_document(document)
            var_prefix, source_name = _ini_scope(
                path, folder_path, len(paths) > 1, source=source)
            records.append(IniRecord(
                path=path, relative_path=_ini_rel(path, folder_path, source),
                document=document, sections=sections,
                namespace=extract_ini_namespace(document=document),
                var_prefix=var_prefix, source_name=source_name,
                canonical_vars=canonical_var_names(sections)))
    return ModIniSnapshot(folder_path, source, tuple(records))


def _sibling_pixel_draw_lists(ini_records, namespace_targets):
    """Sibling lists that only do pixel work and draws, as callers spell them.

    Namespaced INIs are reached as ``CommandList\\Namespace\\Name``; sections of
    INIs without a namespace share the global namespace, so they are reached by
    their plain name when exactly one such sibling declares it, and may not
    write resources, which could be another INI's global resources.
    """
    names = set()
    for namespace, record in namespace_targets.items():
        for name in pixel_draw_lists(record["sections"]):
            prefix = len("commandlist") if name.startswith("commandlist") else len("customshader")
            names.add(f"{name[:prefix]}\\{namespace}\\{name[prefix:]}")
    global_owners = Counter(name.casefold() for record in ini_records if not record["namespace"]
                            for name in record["sections"])
    for record in ini_records:
        if not record["namespace"]:
            names.update(name for name in pixel_draw_lists(record["sections"], own_resources=False)
                         if global_owners[name] == 1)
    return frozenset(names)


def _mod_globals(entries):
    globals_by_file = [namespaced_initial_globals(ns, sections) for ns, sections in entries]
    counts = Counter(name for values in globals_by_file for name in values)
    result = {}
    for values in globals_by_file:
        result.update((name, value) for name, value in values.items() if counts[name] == 1)
    return result


def _detect_game(section_maps):
    game_evidence, runtime_evidence, texture_api_evidence = [], [], []
    for sections in section_maps:
        game, runtime, texture_api = collect_game_evidence(sections)
        game_evidence.extend(game)
        runtime_evidence.extend(runtime)
        texture_api_evidence.extend(texture_api)
    return resolve_game_detection(game_evidence, runtime_evidence, texture_api_evidence)


def _bind_toggle_discovery(detection, entries, module_id=None):
    module = (load_modules.module("toggle_discovery", module_id) if module_id
              else load_modules.resolve(detection, "toggle_discovery"))
    return partial(module.discover, mod_globals=_mod_globals(entries))


def toggle_discovery_for_documents(documents):
    """Bind the detected game's discovery to the current staged globals."""
    entries = [(extract_ini_namespace(document=doc), sections_from_document(doc))
               for doc in documents]
    detection = _detect_game(sections for _, sections in entries)
    return _bind_toggle_discovery(detection, entries)


def analyze_mod_inis(ini_paths, folder_path=None, overrides=None,
                     documents=None, source=None, toggle_discovery_id=None):
    """Aggregate separate INI records into one mod semantic model.

    ``toggle_discovery_id`` explicitly selects a toggle discovery module;
    None uses the one the game profile selects.
    """
    snapshot = (ini_paths if isinstance(ini_paths, ModIniSnapshot) else
                build_mod_ini_snapshot(ini_paths, folder_path, documents,
                                       overrides, source))
    folder_path, source = snapshot.mod_dir, snapshot.source
    resource_source = source or DirectoryModSource(folder_path or ".")
    result = _ModAnalysis()
    ini_records = [{
        "ini_path": record.path, "sections": record.sections,
        "var_prefix": record.var_prefix, "source": record.source_name,
        "canonical_vars": record.canonical_vars,
        "namespace": record.namespace, "extra_gating_vars": set(),
    } for record in snapshot.records]

    namespace_candidates = {}
    for record in ini_records:
        namespace = record["namespace"]
        if namespace:
            namespace_candidates.setdefault(namespace.casefold(), []).append(
                record)
    bind_control_scopes(namespace_candidates)
    namespace_targets = {
        namespace: records[0]
        for namespace, records in namespace_candidates.items()
        if len(records) == 1
    }
    external_neutral = _sibling_pixel_draw_lists(ini_records, namespace_targets)
    records_by_path = {record["ini_path"]: record for record in ini_records}
    for record in ini_records:
        record["resources"] = _rebase_resources(
            extract_resources(record["sections"]), record["ini_path"],
            folder_path, source=source)
        record["forwardings"] = _extract_namespace_forwarding(
            record, namespace_targets)
        record["controllers"] = extract_controller_toggles(
            record["sections"],
            {item["source_local"] for item in record["forwardings"]},
            var_prefix=record["var_prefix"], source=record["source"],
            canonical_vars=record["canonical_vars"],
            resources=record["resources"])

        # Do not make a forwarded target a tracked draw gate until its source
        # has a controller shape that the viewer can actually expose. A
        # source with multiple destinations is also left fail-open because no
        # single menu entry can represent that fan-out safely.
        by_source = {}
        for forwarding in record["forwardings"]:
            by_source.setdefault(
                forwarding["source_local"].casefold(), []).append(forwarding)
        for local in record["controllers"]:
            destinations = {
                item["destination"].casefold(): item
                for item in by_source.get(local.casefold(), [])
            }
            if len(destinations) != 1:
                continue
            forwarding = next(iter(destinations.values()))
            target = records_by_path.get(forwarding["target_ini"])
            if target is not None:
                target["extra_gating_vars"].add(
                    forwarding["destination_local"])

    qualified_vars = _qualified_vars_from_targets(namespace_targets)

    # Shared across every INI: duplicate generic component names are
    # disambiguated instead of one silently overwriting another.
    seen_labels = {}
    # Detection runs once over every INI before any per-INI analysis, so the
    # enabled handlers are known before the first INI is analyzed.
    detection = _detect_game(record["sections"] for record in ini_records)
    handlers = enabled_handlers(detection)
    unformatted_blend = enabled_unformatted_blend(detection)
    discovery = _bind_toggle_discovery(
        detection, ((record["namespace"], record["sections"]) for record in ini_records),
        toggle_discovery_id)

    for record in ini_records:
        result.add_record(record, folder_path, source, resource_source, handlers, unformatted_blend,
                          external_neutral, qualified_vars, discovery, seen_labels)
    return result.finish(ini_records, folder_path, detection)


class _ModAnalysis:
    """Mod-wide output accumulated while each INI keeps its own resources."""

    def __init__(self):
        self.groups = []
        self.toggle_keys, self.menu_slots, self.toggle_defaults, self.state_rules = {}, {}, {}, []
        self.present_infos, self.present_sources = [], []
        self.animations = []
        self.animation_control_vars = set()
        self.resource_files = []
        self.texture_override_indexes = []
        self.component_texture_bindings = []
        self.component_overrides = []
        self.draw_diagnostics = []
        self.geometry_owners = {}

    def add_record(self, record, folder_path, source, resource_source, handlers, unformatted_blend,
                   external_neutral, qualified_vars, discovery, seen_labels):
        ini_path = record["ini_path"]
        secs = record["sections"]
        var_prefix = record["var_prefix"]
        source_name = record["source"]

        resources = record["resources"]
        analysis = analyze_ini(
            secs, resources=resources, var_prefix=var_prefix, source=source_name,
            control_scope=record.get("control_scope"),
            seen=seen_labels,
            extra_gating_vars=record["extra_gating_vars"],
            qualified_vars=qualified_vars,
            canonical_vars=record["canonical_vars"], resource_source=resource_source,
            external_neutral=external_neutral, handlers=handlers,
            unformatted_blend=unformatted_blend,
            toggle_discovery=discovery)
        compute = discover_compute_animations(
            secs, resources, mod_dir=folder_path, ini_path=ini_path,
            source=source, var_prefix=var_prefix,
            canonical_vars=record["canonical_vars"],
            condition_aliases=analysis.condition_aliases)
        # Rule-derived WWMI keys deform geometry but are not user controls.
        shape_sliders = [item for item in analysis.shapes
                         if not item.get("derived")]
        compute = [item for item in compute
                   if not _is_plain_shape_slider_compute(
                       item, shape_sliders)]
        self.animation_control_vars.update(
            compute_animation_control_vars(compute, analysis.state_rules))
        if "sparse_present_animation" in handlers:
            sparse_compute = discover_sparse_present_animations(
                secs, shape_sliders, mod_dir=folder_path, ini_path=ini_path,
                source=source, var_prefix=var_prefix,
                canonical_vars=record["canonical_vars"])
        else:
            sparse_compute = []
        self.animation_control_vars.update(
            compute_animation_control_vars(
                sparse_compute, analysis.state_rules))
        record["analysis"] = analysis
        self.component_overrides.extend(collect_component_overrides(
            secs, ini_path, section_info=analysis.section_info))
        for geometry_hash in analysis.geometry_hashes:
            self.geometry_owners.setdefault(geometry_hash, set()).add(ini_path)
        self.resource_files.extend(
            info["filename"] for info in analysis.resources.values()
            if info.get("filename"))
        self.texture_override_indexes.append(analysis.texture_override_index)
        self.component_texture_bindings.extend(analysis.component_texture_bindings)
        self.draw_diagnostics.extend(analysis.draw_diagnostics)
        ini_groups = analysis.draw_groups
        identity_source = _ini_rel(ini_path, folder_path, source=source)
        for group in ini_groups:
            # ``source`` is intentionally a compact UI grouping label. Keep
            # the complete relative INI path separately for mesh identity.
            group["identity_source"] = identity_source
        compute_by_position = {}
        for item in compute:
            key = str(item.get("position_resource", "")).casefold()
            if key:
                compute_by_position.setdefault(key, []).append(item)
        for group in ini_groups:
            matches = compute_by_position.get(
                str(group.get("position_resource", "")).casefold(), ())
            if len(matches) == 1:
                # Keep the descriptor on the group that came from this INI.
                # Mesh construction must not match resources across siblings.
                group["_compute_animation"] = matches[0]
        _attach_sparse_animations(ini_groups, sparse_compute)
        self.state_rules.extend(analysis.state_rules)
        self.animations.extend(analysis.animations)
        _attach_shape_sliders(ini_groups, analysis.shapes)
        self.groups.extend(ini_groups)
        ini_toggles = analysis.toggles
        ini_menu = analysis.menu
        own_menu = dict(ini_menu)
        record["own_menu"] = own_menu
        ini_present = None
        for key, info in ini_toggles.items():
            if info.get("section", "").lower() == PRESENT_SECTION.lower():
                ini_present = info
                self.present_infos.append(info)
                continue
            self.toggle_keys[key] = info
        self.menu_slots.update(ini_menu)
        capture_keys = [info for info in ini_toggles.values() if not info.get("shared")
                        and info.get("section", "").lower() != PRESENT_SECTION.lower()]
        capture_menu = [info for info in ini_menu.values() if not info.get("shared")]
        if capture_keys or capture_menu or shape_sliders:
            rel = _ini_rel(ini_path, folder_path, source=source)
            capture_vars = [var for info in capture_keys for var in info.get("vars", {})]
            capture_vars.extend(info.get("var") for info in capture_menu)
            capture_vars.extend(cycle["var"] for info in capture_menu
                                for cycle in info.get("cycles", ()))
            capture_vars.extend(info.get("var") for info in shape_sliders)
            capture_vars = list(dict.fromkeys(
                var for var in capture_vars if var))
            self.present_sources.append({
                "value": rel, "label": rel, "vars": capture_vars,
                "has_present": ini_present is not None,
            })
            if ini_present is not None:
                ini_present["capture_vars"] = capture_vars
        seen_slider_vars = set()
        for index, slider in enumerate(shape_sliders, 1):
            if slider["var"].lower() in seen_slider_vars:
                continue
            seen_slider_vars.add(slider["var"].lower())
            key = f"{var_prefix or ''}{slider['section']}#shape{index}"
            self.menu_slots[key] = slider
            own_menu[key] = slider
        for var, val in analysis.defaults.items():
            self.toggle_defaults.setdefault(var, val)

    def finish(self, ini_records, folder_path, detection):
        # Namespace controllers are discovered independently from the existing
        # clickable-slot parser. Only a resolved destination that the shared draw
        # analysis actually retained as a visibility/texture gate becomes a
        # viewer menu entry.
        model_gating_vars = _gating_vars_from_groups(self.groups)
        model_gating_keys = {value.casefold() for value in model_gating_vars}
        existing_slots = [
            int(info["slot"])
            for info in self.menu_slots.values()
            if str(info.get("slot", "")).lstrip("-").isdigit()
        ]
        next_controller_slot = max(existing_slots, default=0) + 1
        for record in ini_records:
            by_source = {}
            for forwarding in record["forwardings"]:
                by_source.setdefault(
                    forwarding["source_local"].casefold(), []).append(forwarding)
            for local, info in record["controllers"].items():
                forwardings = by_source.get(local.casefold(), [])
                destinations = {
                    item["destination"].casefold(): item
                    for item in forwardings
                }
                if len(destinations) != 1:
                    continue
                forwarding = next(iter(destinations.values()))
                destination = forwarding["destination"]
                if destination.casefold() not in model_gating_keys:
                    continue

                controller = dict(info)
                controller.update({
                    "name": forwarding["destination_local"],
                    "var": destination,
                    "edit_source_var": local,
                    "edit_target_ini": forwarding["target_ini"],
                    "edit_target_var": forwarding["destination_local"],
                    "slot": next_controller_slot,
                    "source": record["source"],
                    "ini_path": record["ini_path"],
                })
                next_controller_slot += 1
                base_key = (
                    f"{record['var_prefix'] or ''}{info['section']}"
                    f"#forwarded#{local}")
                key = base_key
                suffix = 2
                while key in self.menu_slots:
                    key = f"{base_key}_{suffix}"
                    suffix += 1
                self.menu_slots[key] = controller
                record["own_menu"][key] = controller

                source_default = record["analysis"].defaults.get(info["var"])
                if source_default is not None:
                    self.toggle_defaults[destination] = source_default

        present_items = []
        for present_info in self.present_infos:
            variables = [{
                "var": var,
                "values": values,
                "default": self.toggle_defaults.get(var, values[0]),
            } for var, values in present_info["vars"].items()]
            lengths = {len(var["values"]) for var in variables}
            present_items.append({
                "ini": _ini_rel(present_info["ini_path"], folder_path),
                "source": present_info.get("source"),
                "section": present_info["section"],
                "key": present_info["key_display"] or present_info["key"],
                "key_raw": present_info["key"],
                "back": present_info.get("back", ""),
                "vars": variables,
                "capture_vars": present_info.get("capture_vars", []),
                "count": max((len(var["values"]) for var in variables), default=0),
                "aligned": len(lengths) == 1,
            })
        present_item = None
        if present_items:
            first = present_items[0]
            counts = {item["count"] for item in present_items}
            missing_inis = [source["value"] for source in self.present_sources
                            if not source["has_present"]]
            aligned = all(item["aligned"] for item in present_items)
            sync_error = None
            if not aligned:
                sync_error = (
                    "A PRESENT key has variable lists with different position "
                    "counts. Edit the INI so its cycle lists align.")
            elif len(counts) != 1:
                sync_error = (
                    "PRESENT keys have different position counts. Edit the INIs "
                    "so their cycle lists align.")
            present_item = {
                "inis": [item["ini"] for item in present_items],
                "target_inis": self.present_sources,
                "key": first["key"], "key_raw": first["key_raw"],
                "back": first["back"],
                "vars": [var for item in present_items for var in item["vars"]],
                "capture_vars": [var for source in self.present_sources
                                 for var in source["vars"]],
                "count": first["count"] if sync_error is None else 0,
                "missing_inis": missing_inis,
                "sync_error": sync_error,
            }
        present = {"target_inis": self.present_sources, "item": present_item}
        for group in self.groups:
            for draw in group["draws"]:
                if (draw.auto_draw and draw.auto_draw["family"] and
                        len(self.geometry_owners[draw.geometry_match.hash]) > 1):
                    draw.auto_draw = None
        return ParsedModAnalysis(
            groups=self.groups,
            toggles=self.toggle_keys,
            menu=self.menu_slots,
            defaults=self.toggle_defaults,
            state_rules=self.state_rules,
            present=present,
            game=detection,
            animations=self.animations,
            animation_control_vars=self.animation_control_vars,
            resource_files=list(dict.fromkeys(self.resource_files)),
            texture_override_indexes=self.texture_override_indexes,
            component_texture_bindings=self.component_texture_bindings,
            draw_diagnostics=self.draw_diagnostics,
            component_overrides=tuple(self.component_overrides),
        )


def resolved_draws(context):
    """Resolve the current staged draw map once for analysis consumers."""
    parsed = analyze_mod_inis(context.ini)
    draws = {}
    for group in parsed.groups:
        for draw in deduplicate_draws(group):
            draws.setdefault(draw.label, (draw, group))
    return parsed, draws
