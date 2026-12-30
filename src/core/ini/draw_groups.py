"""Assembly of resolved ``DrawCall`` records into component draw groups."""

import re
import hashlib
import json
from dataclasses import replace
from functools import cache
from types import MappingProxyType

from ..games.handlers import HANDLER_IDS
from ..geometry.buffers import DEFAULT_UV_OFFSET, POSITION_STRIDE, _res_get
from ..geometry.draw_call import AuthoredDrawCall, DrawCall
from ..geometry.identity import DrawOccurrence
from ..geometry.skinning import (resolve_skinning_source, normalize_skinning_source_file, SkinningSource,
                                 WwmiBlendRemap, wwmi_component_domain)
from ..mod_source import DirectoryModSource
from .draw_resources import (
    _collect_resource_copy_sources, _extract_hash, _ib_index_size,
    _ib_res_to_component, _resolve_component_buffers, _resolve_normal_source,
    _hash_wide_overrides, _select_draw_sections,
)
from .animation_resources import _read_resource_bytes, _resource_size, _shader_path
from .dnf import DNF_FALSE, DNF_TRUE, dnf_and, dnf_or
from .output_passes import pair_output_passes
from .draw_scan import (
    _buffer_resource_at_draw, _partition_binding_guards, _scan_sections_for_draws,
    gating_var_names,
)
from .simulation.discovery import simulate_keys
from .effects_mask import mask_bindings_at_draw
from .sections import ResourceTable, first_source
from .skeleton_programs import _commands, native_component_palettes, merged_skeleton_layouts
from .concat_palette import concat_palettes
from .pool_skin import pool_skin_outputs
from .stream_sets import stream_set_lookup
from .skin_pass_palette import skin_pass_palette_sources, skin_pass_position_hashes
from .binding_history_palette import binding_history_palette_sources
from .texture_roles import (TextureOverrideIndex, _condition_group_is_consistent,
                            _condition_difference, _freeze_dnf)


def _merged_draw_path(occurrence, root, helpers):
    """Whether a draw runs in the root override or its proven draw helpers."""
    path = tuple(getattr(occurrence, "path", ()) or ())
    if not path:
        return True
    if str(path[0][0]).casefold() != root.casefold():
        return False
    called = [str(step[0]) for step in path[1:]] + [str(getattr(occurrence, "section", ""))]
    return all(name.casefold() in helpers for name in called)


def _shader_reader(sections, source):
    """Read bounded shader text named by this INI through the mod source."""
    ini_path = next((origin["ini_path"] for lines in sections.values() if (origin := first_source(lines))), None)

    def read(value):
        path = _shader_path(None, ini_path, value, source) if ini_path else None
        size = _resource_size(path, source)
        data = _read_resource_bytes(path, source) if size is not None and size <= 1024 * 1024 else None
        return data.decode("utf-8", errors="ignore") if data else None
    return read


def _lookup_component_value(mapping, component):
    candidates = [
        component,
        re.sub(r"[A-Za-z]+$", "", component),
        re.sub(r"(?<=.)[A-Z][a-z]+$", "", component),
    ]
    for candidate in candidates:
        if candidate:
            value = mapping.get(candidate.lower())
            if value:
                return value
    component_low = component.lower()
    prefix = max(
        (key for key in mapping if component_low.startswith(key)),
        key=len, default=None)
    return mapping.get(prefix) if prefix else None


def _assignment_guard(history, resource):
    """Return the guards that bound ``resource`` in one slot, or None if unproven."""
    if not resource:
        return None
    matches = [item for item in history
               if str(item["resource"]).casefold() == str(resource).casefold()]
    if len({item.get("slot") for item in matches}) != 1:
        return None
    guard = DNF_FALSE
    for item in matches:
        if not item["conditions"]:
            return None
        guard = dnf_or(guard, item["conditions"])
    return guard


def _paired_binding_conditions(conditions, *guards):
    """Narrow a draw's guard to the state that selected its rendered buffers.

    A draw whose own guard cannot choose between conditional variants still
    renders one Position/IB alternative. Its Blend must be the alternative bound
    under that same state, not the last one listed in the section.
    """
    paired = conditions or DNF_TRUE
    for guard in guards:
        if not guard:
            continue
        narrowed = [group for group in dnf_and(paired, guard)
                    if _condition_group_is_consistent(group)]
        if narrowed:
            paired = narrowed
    return paired


class _BranchCompatibility:
    """Memoize whether a draw guard and an assignment guard can both hold.

    Conditions are interned by content once per object; the cache lives for one
    ``build_draw_groups`` pass, whose authored condition lists are read-only.
    """

    def __init__(self):
        self._by_object = {}
        self._by_content = {}
        self._results = {}

    def _key(self, dnf):
        if id(dnf) not in self._by_object:
            content = self._by_content.setdefault(_freeze_dnf(dnf), len(self._by_content))
            self._by_object[id(dnf)] = (dnf, content)
        return self._by_object[id(dnf)][1]

    def compatible(self, draw_conditions, conditions):
        key = (self._key(draw_conditions), self._key(conditions))
        result = self._results.get(key)
        if result is None:
            result = any(
                _condition_group_is_consistent([*draw_group, *binding_group])
                for draw_group in draw_conditions
                for binding_group in conditions)
            self._results[key] = result
        return result


def _resolved_texture_assignments(assignments, resolve_file, draw_conditions=None,
                                  compatibility=None, sources=None):
    if compatibility is None:
        compatibility = _BranchCompatibility()
    resolved = []
    for assignment in assignments:
        # A binding from a disjoint branch cannot affect this draw. Keep the
        # surviving history in authored order, including repeated resources.
        if draw_conditions and assignment["cond"] and not compatibility.compatible(
                draw_conditions, assignment["cond"]):
            continue
        file = resolve_file(assignment["res"])
        if not file and str(assignment["res"]).casefold() != "null":
            continue
        item = {"conditions": assignment["cond"], "file": file}
        if assignment.get("texture_hashes"):
            item["texture_hashes"] = tuple(assignment["texture_hashes"])
        resolved.append(item)
        if sources is not None:
            sources.append(assignment.get("source"))
    return resolved


def _resolve_role_history(draw, role, assignments, resolve_file, compatibility):
    sources = []
    history = _resolved_texture_assignments(
        assignments, resolve_file, draw.conditions, compatibility, sources)
    # The scan snapshot covers all branches. Only surviving writes can
    # establish slot provenance for this particular draw.
    if "semantic" in sources and role in draw.texture_provenance:
        if "slot" in sources or "legacy_slot" in sources:
            draw.semantic_texture_rules[role] = [
                rule for rule, source in zip(history, sources) if source == "semantic"]
        else:
            draw.texture_provenance.pop(role)
    return history


def _apply_diffuse_state(draw, authored, resolve_file, compatibility=None):
    history = _resolve_role_history(
        draw, "diffuse", authored.diffuse_history, resolve_file, compatibility)
    variants = _resolved_texture_assignments(
        authored.diffuse_variants, resolve_file, draw.conditions, compatibility) or history
    if variants:
        if (any(not item["conditions"] for item in history)
                or _condition_difference(draw.conditions, variants[0]["conditions"]) is None):
            last_default = next((item for item in reversed(history) if not item["conditions"]), None)
            draw.set_texture_default("diffuse", None if last_default and last_default["file"] is None
                                     else variants[0]["file"])
        draw.texture_hashes["diffuse"] = list(dict.fromkeys(
            texture_hash
            for item in variants
            for texture_hash in item.get("texture_hashes", ())))
    if len(variants) > 1 or (variants and (
            variants[0]["file"] is None or (variants[0]["conditions"]
            and _condition_difference(draw.conditions, variants[0]["conditions"]) is not None))):
        draw.set_texture_variants("diffuse", variants)

    variant_variables = {
        clause["var"] for item in variants
        for group in item["conditions"] for clause in group
    }
    history_variables = {
        clause["var"] for item in history
        for group in item["conditions"] for clause in group
    }
    if (len(history) > 1 and
            (history_variables - variant_variables or len(history) > len(variants))):
        draw.texture_assignments = history


def _apply_auxiliary_map_state(draw, authored, resolve_file, compatibility=None):
    for channel, state in authored.auxiliary_maps.items():
        assignments = state.get("history") or state.get("variants") or []
        resolved = _resolve_role_history(draw, channel, assignments, resolve_file, compatibility)
        default_file = None
        for item in resolved:
            if not item["conditions"]:
                default_file = item["file"]
        if default_file:
            draw.set_texture_default(channel, default_file)
        hashes = list(dict.fromkeys(
            texture_hash
            for item in resolved
            for texture_hash in item.get("texture_hashes", ())))
        if hashes:
            draw.texture_hashes[channel] = hashes
        fixed_at_draw = (len(resolved) == 1 and resolved[0]["file"] is not None
                         and _condition_difference(draw.conditions, resolved[0]["conditions"]) is None)
        if fixed_at_draw:
            draw.set_texture_default(channel, resolved[0]["file"])
        elif resolved:
            draw.set_texture_variants(channel, resolved)


def _apply_effects_mask(draw, authored, resolve_file):
    """Publish the draw's effects-mask texture (``core.ini.effects_mask``) as its ``opacity_map``."""
    variants = [
        {"conditions": item["conditions"], "file": file}
        for item in authored.effects_mask
        if (file := resolve_file(item["resource"]))]
    if not variants:
        return
    if (len(variants) == 1
            and _condition_difference(draw.conditions, variants[0]["conditions"]) is None):
        draw.set_texture_default("opacity_map", variants[0]["file"])
    else:
        draw.set_texture_variants("opacity_map", variants)


def _resolve_slot_texture_files(authored, resolve_file):
    return [
        replace(item, file=(resolve_file(item.resource) if item.resource else None) or item.file)
        for item in authored.slot_textures
    ]


def _auto_families(section_info):
    """Identify one authored shared auto and its same-INI/hash components."""
    families = {}
    for name, info in section_info.items():
        match = info.get("geometry_match_at_end")
        if name.lower().startswith("textureoverride") and match:
            key = ((info.get("src") or {}).get("ini_path"), match.hash)
            families.setdefault(key, []).append((name, info))
    result = {}
    for key, family in families.items():
        owners = [(name, info) for name, info in family
                  if info["geometry_match_at_end"].first_index is None
                  and info["drawindexed_auto"] and not info["ib"]]
        if len(owners) != 1:
            continue
        _name, owner = owners[0]
        # A literal null IB disables a component and produces no draw group.
        # Keep unresolved resource bindings as members so migration fails closed.
        members = [(label, info) for label, info in family
                   if info is not owner and info["ib"]
                   and info["ib"].casefold() != "null"]
        if (len(owner["auto_sources"]) != 1
                or len(owner["auto_guards"]) != 1 or not members
                or owner["auto_sources"][0]["occurrence"]["path"]):
            continue
        if all(not info["draws"] and not info["auto_draws"]
               and not info.get("unresolved_draws")
               for _label, info in members):
            result[key] = tuple(label for label, _ in members)
    return result


def _conditional_stream_draws(draws, histories, binding_vars):
    """Join inherited writes only on controls proven to cycle in a simulated frame."""
    slots = {}
    for role, history in histories.items():
        for item in history:
            slot = item["slot"]
            if slot in (0, 1, 2):
                slots.setdefault(slot, {}).setdefault(role, []).append(item)
    candidates = []
    for owners in slots.values():
        if len(owners) != 1:
            continue
        writes = next(iter(owners.values()))
        names = {clause["var"] for item in writes for group in item["conditions"] for clause in group}
        if names and len({item["resource"] for item in writes}) > 1:
            visible, cycling = binding_vars()
            if names <= cycling:
                candidates.append(writes)
    if not candidates:
        return draws
    result = []
    for draw in draws:
        if any(draw.animation_conditions) or draw.animation_bindings:
            result.append(draw)
            continue
        pending = [writes for writes in candidates if writes[0]["slot"] not in draw.vertex_resources]
        result.extend(_partition_binding_guards(draw, pending, visible))
    return result


def _stream_variant_draws(draws, variants):
    """Repeat each streamless draw once per proven guarded stream alternative.

    The guard joins both the draw's visibility and binding conditions, so the
    viewer shows exactly the alternative the authored variable selects. A draw
    that already binds that slot itself is left as authored.
    """
    if not variants:
        return draws
    slot = variants["slot"]
    expanded = []
    for draw in draws:
        if slot in draw.vertex_resources:
            expanded.append(draw)
            continue
        for choice in variants["choices"]:
            expanded.append(replace(
                draw,
                vertex_resources={**draw.vertex_resources, slot: choice["resource"]},
                conditions=dnf_and(draw.conditions or DNF_TRUE, choice["conditions"]),
                binding_conditions=dnf_and(
                    draw.binding_conditions or DNF_TRUE, choice["conditions"])))
    return expanded


def _effective_remap(shared, authored, direct, resources, dispatched):
    # The compute dispatch writes its UAV, never a later file-backed vb4.
    result = {**shared, **authored}
    if 35 in result and dispatched and direct.get(4) and _res_get(resources, direct[4]).get("filename"):
        del result[35]
    return result


def _assemble_group(info, draws, passes, resolve_texture_file, family_references, **fields):
    """Preserve pass order and the first occurrence of each texture file."""
    if passes:
        draws = pair_output_passes(draws, passes)

    pool_files = []
    seen_pool_files = set()
    for resource_name in info["diffuse_pool"]:
        file = resolve_texture_file(resource_name)
        if file and file not in seen_pool_files:
            seen_pool_files.add(file)
            pool_files.append({"res": resource_name, "file": file})
    match = info.get("geometry_match_at_end")
    family = (((info.get("src") or {}).get("ini_path"), match.hash)
              if match else None)
    references = dict(family_references.get(family, {}))
    references.update(info["referenced_textures"])
    referenced_files = list(dict.fromkeys(
        file for resource_name in references.values()
        if (file := resolve_texture_file(resource_name))))
    return dict(fields, draws=draws, texture_candidates=pool_files,
                referenced_texture_files=referenced_files)


def build_draw_groups(sections, resources, var_prefix=None, source=None, seen=None,
                      gating_vars=None, animation_vars=None,
                      qualified_vars=None, *, section_info=None, resource_source=None,
                      external_neutral=frozenset(), handlers=HANDLER_IDS,
                      unformatted_blend=None, diagnostics=None, simulation_outcomes=None):
    """Build resolved component groups while preserving authored draw snapshots.

    ``external_neutral`` holds qualified sibling-INI pixel/draw lists that
    skeleton proofs may treat as unable to change skinning state.  ``handlers``
    limits the palette proofs to the enabled handler ids; ``unformatted_blend``
    maps a Blend stride to the encoding of a Blend buffer without a format.
    """
    resources = ResourceTable.normalize(resources)

    @cache
    def normalized():
        return MappingProxyType(_commands(sections))

    merged_layouts = (merged_skeleton_layouts(sections, external_neutral, draw_bindings=True, normalized=normalized)
                      if "merged_skeleton_program" in handlers else {})
    native_components, native_altered = (
        native_component_palettes(sections, external_neutral, normalized=normalized)
        if "native_component_skeleton" in handlers else ({}, frozenset()))
    if seen is None:
        seen = {}
    if section_info is None:
        section_info = _scan_sections_for_draws(
            sections, var_prefix, gating_vars, animation_vars, qualified_vars,
            resources=resources)
    compute_skin_blends = {}
    resource_copy_sources = _collect_resource_copy_sources(
        sections, resources,
        compute_skin_blends if "compute_copy_skin" in handlers else None)
    pool_vertices = (
        pool_skin_outputs(sections, resources, _shader_reader(
            sections, resource_source or DirectoryModSource(".")), normalized=normalized)
        if "compute_pool_skin" in handlers else {})
    pool_layouts = {normalize_skinning_source_file(proof.position_file): proof
                    for proof in pool_vertices.values() if proof.layout}
    resolved_buffers = _resolve_component_buffers(
        section_info, resources, resource_copy_sources, sections=sections,
        resource_source=resource_source, pool_vertices=pool_vertices)
    resource_source = resource_source or DirectoryModSource(".")
    resolve_vertex_info = resolved_buffers["resolve_vertex_info"]
    history_hashes, history_position_blends = (
        binding_history_palette_sources(sections, resources, section_info, resolve_vertex_info, normalized=normalized)
        if "binding_history_palette" in handlers else ({}, {}))
    skin_pass_hashes, skin_pass_sections = (
        skin_pass_palette_sources(sections, resources, section_info, normalized=normalized)
        if "stock_skin_pass_palette" in handlers else ({}, set()))
    skin_pass_positions = (
        skin_pass_position_hashes(section_info, skin_pass_sections, resolved_buffers["resolve_vertex_info"])
        if "stock_skin_pass_palette" in handlers else {})
    concat_proofs = (
        concat_palettes(sections, resources, resolve_vertex_info, _shader_reader(sections, resource_source), normalized=normalized)
        if "compute_concat_palette" in handlers else {})
    component_buffers = resolved_buffers["component_buffers"]
    component_positions = resolved_buffers["component_positions"]
    component_texcoords = resolved_buffers["component_texcoords"]
    component_vertex_resources = resolved_buffers["component_vertex_resources"]
    component_blend_vertex_resources = resolved_buffers[
        "component_blend_vertex_resources"]
    hash_blend_vertex_resources = resolved_buffers["hash_blend_vertex_resources"]
    component_animation_vertex_bindings = resolved_buffers[
        "component_animation_vertex_bindings"]
    # Include static owners so an absent animation cannot fall through to a
    # shorter component prefix belonging to a different position stream.
    component_animation_owners = {
        component: {
            "position": resource,
            "bindings": component_animation_vertex_bindings.get(component, []),
        }
        for component, resource in component_positions.items()
    }
    component_vertex_binding_history = resolved_buffers["component_vertex_binding_history"]
    hash_buffers = resolved_buffers["hash_buffers"]
    global_ib = resolved_buffers["global_ib"]
    global_position = resolved_buffers["global_position"]
    global_texcoord = resolved_buffers["global_texcoord"]
    draw_sections = _select_draw_sections(section_info, global_ib)
    texture_override_index = getattr(
        section_info, "texture_override_index", TextureOverrideIndex())
    global_compute_resources = dict(
        getattr(section_info, "global_compute_resources", {}) or {})
    if not draw_sections:
        return []
    def report_ambiguous_streams(name, info, vertex_count, candidates):
        if diagnostics is not None:
            diagnostics.append({
                "code": "ambiguous_vertex_streams", "section": name,
                "source": info.get("src"), "vertex_count": vertex_count,
                **candidates,
            })

    stream_set_for = stream_set_lookup(
        section_info, draw_sections, resources, resolve_vertex_info,
        resource_source, on_ambiguous=report_ambiguous_streams)

    # Hash-wide references are manual choices for each same-INI/hash part.
    family_references = {}
    family_auto_sources = {}
    family_auto_guards = {}
    family_auto_draws = {}
    auto_families = _auto_families(section_info)
    for provider in _hash_wide_overrides(section_info):
        match = provider["geometry_match_at_end"]
        family = ((provider.get("src") or {}).get("ini_path"), match.hash)
        family_references.setdefault(family, {}).update(
            provider["referenced_textures"])
        family_auto_sources.setdefault(family, []).extend(
            provider.get("auto_sources", []))
        if family in auto_families and provider["drawindexed_auto"]:
            family_auto_guards[family] = provider["auto_guards"][0]
            family_auto_draws[family] = provider["auto_draws"][0]

    ib_file_cache = {}

    def resolve_ib_file(ib_name):
        if ib_name not in ib_file_cache:
            ib_file_cache[ib_name] = _res_get(resources, ib_name).get("filename")
        return ib_file_cache[ib_name]

    def unbacked_ib(ib_name):
        """A declared IB without a file: runtime-built or the saved native ``ib``."""
        return bool(ib_name) and ib_name.casefold() != "null" and not resolve_ib_file(ib_name)

    texture_file_cache = {}

    def resolve_texture_file(resource_name):
        if resource_name not in texture_file_cache:
            texture_file_cache[resource_name] = _res_get(
                resources, resource_name).get("filename")
        return texture_file_cache[resource_name]

    def resolve_vertex_resource(resource_name):
        resource_info = resolve_vertex_info(resource_name)
        return resource_info.get("filename"), resource_info.get("stride")

    def lookup_component_buffers(component):
        return _lookup_component_value(component_buffers, component)

    def lookup_hash_buffers(value):
        return hash_buffers.get(_extract_hash(value)) if value else None

    def lookup_component_vertex_resources(component):
        return _lookup_component_value(component_vertex_resources, component) or {}

    def lookup_component_blend_vertex_resources(component, hash_source=None):
        found = _lookup_component_value(component_blend_vertex_resources, component)
        if not found and hash_source:
            found = hash_blend_vertex_resources.get(_extract_hash(hash_source))
        return found or {}

    def lookup_component_animation_vertex_bindings(component, position_resource):
        owner = _lookup_component_value(component_animation_owners, component)
        if not owner or not owner["bindings"] or not position_resource:
            return []
        owner_file, owner_stride = resolve_vertex_resource(owner["position"])
        position_file, position_stride = resolve_vertex_resource(position_resource)
        if (not owner_file or not position_file
                or not resource_source.same_reference(
                    resource_source.resolve_resource(owner_file),
                    resource_source.resolve_resource(position_file))
                or (owner_stride or POSITION_STRIDE)
                != (position_stride or POSITION_STRIDE)):
            return []
        return owner["bindings"]

    @cache
    def binding_vars():
        outcomes = simulation_outcomes
        if outcomes is None:
            try:
                outcomes = simulate_keys(sections)
            except (RecursionError, ArithmeticError):
                outcomes = {}
        tracked = gating_vars if gating_vars is not None else gating_var_names(sections)
        visible = {f"{var_prefix or ''}{name}" for name in tracked}
        visible.update((qualified_vars or {}).values())
        cycling = {f"{var_prefix or ''}{var}".casefold()
                   for outcome in outcomes.values() if outcome[0] == "cycle"
                   for var in outcome[1]}
        return visible, {name for name in visible if name.casefold() in cycling}

    groups = []
    compatibility = _BranchCompatibility()

    def section_defaults(section_name, info):
        """Resolve fallbacks once, preserving the separately proven stream variants."""
        ib_resource = info["ib"] or global_ib
        if unbacked_ib(ib_resource):
            # A runtime-built first IB cannot render; the group defaults to the
            # first file-backed IB its draws bind, which they then override.
            # A literal null still disables the component.
            ib_resource = next((
                binding["resource"] for binding in info["index_binding_history"]
                if resolve_ib_file(binding["resource"])), ib_resource)
        component = _ib_res_to_component(ib_resource)
        group_vertex_resources = {
            slot: resource
            for slot, resource in (
                info.get("vertex_resources_at_end") or {}).items()
            if resource
        }
        # Group defaults prefer paired component declarations, direct/inferred
        # slots, hash families, then command-list globals. The authored state
        # at each draw overrides these defaults below, including explicit nulls.
        buffers = lookup_component_buffers(component)
        if not buffers:
            position = (info["vb0"] or _lookup_component_value(
                component_positions, component))
            vb2_stride = (_res_get(resources, info["vb2"]).get("stride", 0)
                          if info["vb2"] else 0)
            texcoord = ((info["vb2"] if info["vb2"] and vb2_stride != 32
                         else None) or info["vb1"] or _lookup_component_value(
                             component_texcoords, component))
            if (position and texcoord
                    and resolve_vertex_info(position).get("filename")):
                buffers = {"position": position, "texcoord": texcoord}
        if not buffers:
            buffers = (lookup_hash_buffers(section_name)
                       or lookup_hash_buffers(ib_resource))
        if not buffers and global_position and global_texcoord:
            buffers = {"position": global_position, "texcoord": global_texcoord}
        # Only a section no authored name, hash or global pairing resolves
        # falls back to the stream set its own index data proves.
        stream_set = None if buffers else stream_set_for(section_name, info)
        buffers = buffers or stream_set
        return ib_resource, component, group_vertex_resources, buffers, stream_set

    for section_name, info in draw_sections:
        if info.get("unresolved_draws") and not info["draws"]:
            continue
        display_name = section_name[len("TextureOverride"):] or section_name
        seen[display_name] = seen.get(display_name, 0) + 1
        label = (display_name if seen[display_name] == 1
                 else f"{display_name}_{seen[display_name]}")

        ib_resource, component, group_vertex_resources, buffers, stream_set = section_defaults(section_name, info)
        if not buffers:
            continue

        position_info = resolve_vertex_info(buffers["position"])
        texcoord_info = _res_get(resources, buffers["texcoord"])
        ib_info = _res_get(resources, ib_resource)
        diffuse_info = (_res_get(resources, info["diffuse"])
                        if info["diffuse"] else {})
        position_file = position_info.get("filename")
        texcoord_file = texcoord_info.get("filename")
        ib_file = ib_info.get("filename")
        if not (position_file and texcoord_file and ib_file):
            continue

        texcoord_stride = texcoord_info.get("stride", 20)
        position_stride = position_info.get("stride", POSITION_STRIDE)
        index_size = _ib_index_size(ib_info.get("format"))
        group_normal_source = _resolve_normal_source(
            group_vertex_resources, resources, position_file, position_stride,
            resolve_vertex_info)
        local = info["auto_draws"]
        local_binding = (len(local) == 1 and local[0].index_resource
                         and local[0].index_resource.casefold() != "null")
        match = info.get("geometry_match_at_end")
        family = (((info.get("src") or {}).get("ini_path"), match.hash)
                  if match else None)
        shared_auto = family_auto_draws.get(family)
        # An eligible local auto uses its authored execution snapshot. Shared
        # auto needs the component's end-state fallback below.
        authored_draws = list(info["draws"]) or (local if local_binding else []) or [AuthoredDrawCall(
            count=None, start=0, base=0, source=info["src"],
            conditions=shared_auto.conditions if shared_auto else [],
            animation_conditions=shared_auto.animation_conditions if shared_auto else [],
            binding_conditions=shared_auto.binding_conditions if shared_auto else [],
            index_resource=(_buffer_resource_at_draw(
                info["index_binding_history"], shared_auto.binding_conditions, None)
                if shared_auto else None),
            occurrence=DrawOccurrence(section_name, None),
            diffuse_variants=info.get("diffuse_variants_at_end") or [],
            diffuse_history=info.get("diffuse_history_at_end") or [],
            auxiliary_maps=info.get("aux_maps_at_end") or {},
            texture_provenance=(
                info.get("texture_provenance_at_end") or {}),
            geometry_match=info.get("geometry_match_at_end"),
            vertex_resources=info.get("vertex_resources_at_end") or {},
            slot_textures=info.get("slot_textures_at_end") or [],
            texture_checks=info.get("texture_checks_at_end"),
            effects_mask=mask_bindings_at_draw(
                info.get("mask_history_at_end") or [],
                shared_auto.conditions if shared_auto else []),
        )]
        authored_draws = _stream_variant_draws(
            authored_draws, (stream_set or {}).get("variants"))
        # IB resource stems may omit the override prefix or include a variant
        # suffix. Corroborate the override family with both selected streams.
        family_history = _lookup_component_value(component_vertex_binding_history, display_name) or {}
        if family_history:
            positions = family_history.get("position") or family_history.get("blend", [])
            texcoords = family_history.get("texcoord", [])
            if not (any(item["resource"] == buffers["position"] for item in positions)
                    and any(item["resource"] == buffers["texcoord"] for item in texcoords)):
                family_history = {}
        inherited = _lookup_component_value(component_vertex_binding_history, component) or family_history
        if inherited:
            authored_draws = _conditional_stream_draws(authored_draws, inherited, binding_vars)
        auto_sources = (info.get("auto_sources") or
                        family_auto_sources.get(family, []))
        draws = []
        passes = {}
        animation_bindings = []
        def resolve_geometry(authored):
            draw = DrawCall(
                count=authored.count, start=authored.start, base=authored.base,
                ib_file=ib_file, index_size=index_size,
                position_file=position_file, position_stride=position_stride,
                texcoord_file=texcoord_file, texcoord_stride=texcoord_stride,
                normal_source=group_normal_source)
            effective_ib = authored.index_resource or ib_resource
            if effective_ib != ib_resource:
                resolved_ib = resolve_ib_file(effective_ib)
                if resolved_ib:
                    draw.ib_file = resolved_ib
                    draw.index_size = _ib_index_size(
                        _res_get(resources, effective_ib).get("format"))

            draw_buffers = lookup_component_buffers(
                _ib_res_to_component(effective_ib))
            if not draw_buffers:
                draw_buffers = lookup_hash_buffers(effective_ib)
            effective_position_resource = buffers["position"]
            if draw_buffers and draw_buffers != buffers:
                position, stride = resolve_vertex_resource(
                    draw_buffers["position"])
                texcoord, texcoord_stride_for_draw = resolve_vertex_resource(
                    draw_buffers["texcoord"])
                if position:
                    draw.position_file = position
                    draw.position_stride = stride or POSITION_STRIDE
                    effective_position_resource = draw_buffers["position"]
                if texcoord:
                    draw.texcoord_file = texcoord
                    draw.texcoord_stride = texcoord_stride_for_draw or 20

            histories = _lookup_component_value(
                component_vertex_binding_history, _ib_res_to_component(effective_ib)
            ) or inherited
            # Select resources only when the authored guard proves one binding.
            # Layout interpretation and direct/null overrides stay below.
            for role, fallback in (("position", effective_position_resource),
                                   ("texcoord", (draw_buffers or buffers)["texcoord"])):
                history = histories.get(role, [])
                if role == "position" and not history:
                    history = histories.get("blend", [])
                slots = {item["slot"] for item in history
                         if str(item["resource"]).casefold() == str(fallback).casefold()}
                if len(slots) != 1:
                    continue
                slot = next(iter(slots))
                resource = _buffer_resource_at_draw(
                    [item for item in history if item["slot"] == slot],
                    authored.binding_conditions, fallback)
                if resource != fallback:
                    file, stride = resolve_vertex_resource(resource)
                    if file or resource is None:
                        setattr(draw, f"{role}_file", file)
                        default_stride = POSITION_STRIDE if role == "position" else 20
                        setattr(draw, f"{role}_stride", (stride or default_stride) if file else None)
                        if role == "position":
                            effective_position_resource = resource

            vertex_resources = authored.vertex_resources
            if 0 in vertex_resources:
                position_resource = vertex_resources[0]
                if position_resource is None:
                    draw.position_file = None
                    draw.position_stride = None
                    effective_position_resource = None
                else:
                    # A captured slot applies only while explicitly bound, never
                    # as the section's default before the bind or after restore.
                    position_resource = resolved_buffers["captured_position"](vertex_resources) or position_resource
                    position, stride = resolve_vertex_resource(position_resource)
                    if position:
                        draw.position_file = position
                        draw.position_stride = stride or POSITION_STRIDE
                        effective_position_resource = position_resource

            authored_texcoords = {
                slot: vertex_resources[slot]
                for slot in (1, 2) if slot in vertex_resources
            }
            resolved_texcoord = None
            for slot in (2, 1):
                resource_name = authored_texcoords.get(slot)
                if not resource_name:
                    continue
                texcoord, stride = resolve_vertex_resource(resource_name)
                if texcoord and (stride or 0) != 32:
                    resolved_texcoord = (texcoord, stride or 20)
                    break
            if resolved_texcoord:
                draw.texcoord_file, draw.texcoord_stride = resolved_texcoord
            elif (authored_texcoords and any(resource_name is None
                                              for resource_name in authored_texcoords.values())):
                draw.texcoord_file = None
                draw.texcoord_stride = None

            effective_vertex_resources = dict(
                lookup_component_vertex_resources(
                    _ib_res_to_component(effective_ib)))
            effective_vertex_resources.update(group_vertex_resources)
            effective_vertex_resources.update(vertex_resources)
            draw.normal_source = _resolve_normal_source(
                effective_vertex_resources, resources, draw.position_file,
                draw.position_stride, resolve_vertex_info)
            return draw, effective_position_resource, histories

        last_slots = None
        for number, authored in enumerate(authored_draws, 1):
            # None with authored IB assignments is unresolved, not the group's
            # first replacement. Keep it in the scan without inventing geometry.
            if (info.get("index_binding_history") and authored.index_resource is None
                    and authored.count is not None):
                continue
            # An unbacked declared IB is unresolved; the group's file must not
            # stand in for it.
            if authored.index_resource != ib_resource and unbacked_ib(authored.index_resource):
                continue
            draw, effective_position_resource, histories = resolve_geometry(authored)
            # Adjacent buffer variants share one authored texture snapshot.
            # The bindings are frozen, but each draw owns its list.
            if authored.slot_textures is not last_slots:
                last_slots = authored.slot_textures
                resolved_slots = _resolve_slot_texture_files(authored, resolve_texture_file)
            draw = replace(draw,
                label=f"{label}-{number}", count=authored.count,
                start=authored.start, base=authored.base,
                conditions=authored.conditions,
                animation_conditions=authored.animation_conditions,
                sources=[authored.source] if authored.source else [],
                occurrence=authored.occurrence,
                geometry_match=authored.geometry_match,
                skinning_bone_offset=authored.skinning_bone_offset,
                texture_provenance=dict(authored.texture_provenance),
                slot_textures=resolved_slots.copy(),
                texture_checks=authored.texture_checks,
                mod_opacity=authored.mod_opacity,
            )
            effective_ib = authored.index_resource or ib_resource
            effective_ib_info = _res_get(resources, effective_ib)
            if authored.count is None:
                if not local_binding:
                    draw.sources = list(auto_sources)
                if (effective_ib_info.get("index_editable") and
                        (local_binding or (not local and family in auto_families))):
                    draw.auto_draw = {
                        "component": section_name, "resource": effective_ib,
                        "format": effective_ib_info.get("format"),
                        "family": () if local else auto_families[family],
                        "guard": () if local else family_auto_guards[family],
                    }
            vertex_resources = authored.vertex_resources
            bindings = authored.animation_bindings
            for binding in bindings:
                frame_draw, _, _ = resolve_geometry(replace(authored, **binding))
                draw.animation_bindings.append({
                    "animation_conditions": binding["animation_conditions"],
                    **{field: getattr(frame_draw, field) for field in (
                        "ib_file", "index_size", "position_file", "position_stride",
                        "texcoord_file", "texcoord_stride", "normal_source")},
                })
            if draw.animation_bindings:
                for field, value in draw.animation_bindings[0].items():
                    if field != "animation_conditions":
                        setattr(draw, field, value)
            # AuthoredDrawCall.vertex_resources is the complete effective
            # state captured at this draw, including CommandList bindings and
            # explicit nulls.  Do not merge a section-end snapshot here: a
            # later vbN assignment must not leak backward to an earlier draw.
            direct_skinning_resources = {
                slot: resource
                for slot, resource in vertex_resources.items()
                if resource
            }
            remap_resources = _effective_remap(
                global_compute_resources, authored.skinning_remap_resources, direct_skinning_resources,
                resources, getattr(section_info, "has_blend_dispatch", False))
            skinning_resolution = {
                "direct_candidate_count": sum(
                    1 for resource in direct_skinning_resources.values()
                    if resource),
                "position_resource": effective_position_resource,
                "legacy_component_candidate_count": 0,
                "resolution_source": None,
            }
            skinning_source, skinning_error = resolve_skinning_source(
                direct_skinning_resources, resolve_vertex_info,
                bone_id_offset=authored.skinning_bone_offset,
                remap_resources=remap_resources,
                unformatted_blend=unformatted_blend)
            if skinning_source is not None:
                skinning_resolution["resolution_source"] = "direct"
            # A captured stream was already skinned. Let its proven Position/Blend
            # pair below take precedence over the drawing component's fallback.
            captured_blend = (
                2 not in vertex_resources
                and resolved_buffers["captured_position"](vertex_resources)
                and len(history_position_blends.get(normalize_skinning_source_file(draw.position_file), ())) == 1)
            if skinning_source is None and skinning_error is None and not captured_blend:
                occupied_slots = set(vertex_resources)
                blend_conditions = _paired_binding_conditions(
                    authored.binding_conditions,
                    _assignment_guard(histories.get("position") or histories.get("blend", []),
                                      effective_position_resource),
                    _assignment_guard(info["index_binding_history"], effective_ib))
                blend_fallback = {
                    slot: _buffer_resource_at_draw(
                        [item for item in histories.get("blend", []) if item["slot"] == slot],
                        blend_conditions, resource)
                    for slot, resource in (lookup_component_blend_vertex_resources(
                        _ib_res_to_component(effective_ib), effective_ib)
                        or (lookup_component_blend_vertex_resources(display_name)
                            if family_history and histories is family_history else {})
                        or (stream_set or {}).get("vertex_resources", {})).items()
                    if slot not in occupied_slots
                }
                skinning_resolution[
                    "legacy_component_candidate_count"] = len(blend_fallback)
                skinning_source, skinning_error = resolve_skinning_source(
                    blend_fallback, resolve_vertex_info,
                    bone_id_offset=authored.skinning_bone_offset,
                    remap_resources=remap_resources,
                    unformatted_blend=unformatted_blend)
                if skinning_source is not None:
                    skinning_resolution["resolution_source"] = \
                        "legacy_component"
            # The root override decides which game component (and so which
            # native palette) is bound; nested helpers inherit it unchanged.
            native_path = tuple(getattr(authored.occurrence, "path", ()) or ())
            root_section = str(native_path[0][0] if native_path else section_name).casefold()
            concat_proof = concat_proofs.get(root_section)
            if concat_proof and normalize_skinning_source_file(draw.position_file) == concat_proof.position_file:
                # The draw renders the merged kernel's output, so its Blend IDs
                # index the proven concatenated palette rather than any native one.
                skinning_source, skinning_error = SkinningSource(concat_proof.blend_file, 32, 4, "gimi_f32_u32_4"), None
                skinning_resolution["resolution_source"] = "verified_zzz_merged"
                draw.skinning_merged_layout = concat_proof.layout
            elif pool_proof := pool_layouts.get(normalize_skinning_source_file(draw.position_file)):
                # The draw renders a proven skinned pool: its Blend IDs are absolute slots of
                # the merged bone pool, whose segments name the native palettes.
                skinning_source, skinning_error = SkinningSource(
                    normalize_skinning_source_file(pool_proof.blend_file), 32, 4, "gimi_f32_u32_4"), None
                skinning_resolution["resolution_source"] = "verified_zzz_merged"
                draw.skinning_merged_layout = pool_proof.layout
            elif skinning_source is None and skinning_error is None and 2 not in vertex_resources:
                blends = history_position_blends.get(normalize_skinning_source_file(draw.position_file), ())
                resolution_source = "verified_zzz"
                if len(blends) != 1 and effective_position_resource:
                    # The draw renders a skinning dispatch's copied-back UAV: the
                    # dispatch's one 32-byte Blend weights those vertices.
                    blends = {normalize_skinning_source_file(_res_get(resources, blend).get("filename"))
                              for blend in compute_skin_blends.get(effective_position_resource.lower(), ())}
                    resolution_source = "verified_zzz_compute"
                if len(blends) == 1:
                    skinning_source = SkinningSource(next(iter(blends)), 32, 4, "gimi_f32_u32_4")
                    skinning_resolution["resolution_source"] = resolution_source
            draw.skinning_source = skinning_source
            if (skinning_source is not None and not concat_proof and not draw.skinning_merged_layout
                    and not skinning_source.bone_id_offset and not skinning_source.blend_remap
                    and not skinning_source.vertex_vg_file):
                # The skinning pass proves the palette. The drawing override runs only
                # after it, so its commands and helpers never change which palette skinned.
                blend_file = normalize_skinning_source_file(skinning_source.file)
                history_palette = history_hashes.get(blend_file)
                skin_pass_hash = skin_pass_hashes.get(blend_file)
                palette_hash = history_palette or skin_pass_hash
                if palette_hash:
                    positions = () if history_palette else skin_pass_positions.get(
                        normalize_skinning_source_file(draw.position_file), ())
                    draw.skinning_source = replace(
                        skinning_source, native_palette_hashes=palette_hash, native_position_hashes=positions)
            draw.skinning_error = skinning_error
            draw.skinning_resolution = skinning_resolution
            merged = merged_layouts.get(root_section)
            if merged and not _merged_draw_path(authored.occurrence, root_section, merged.helpers):
                merged = None
            if merged:
                ordinal = getattr(authored.occurrence, "ordinal", None)
                direct = (merged.direct_blends[ordinal]
                          if not native_path and ordinal is not None
                          and 0 <= ordinal < len(merged.direct_blends) else None)
                if native_path:
                    helper = authored.occurrence.section.casefold()
                    streams = dict(merged.helper_blends).get(helper)
                    if streams and ordinal is not None and 0 <= ordinal < len(streams):
                        direct = streams[ordinal]
                active_blend = (vertex_resources.get(4) or "").casefold()
                if active_blend in merged.bound_streams:
                    direct = active_blend
                proof_source, proof_error = resolve_skinning_source(
                    {4: direct or merged.blend_resource}, resolve_vertex_info,
                    bone_id_offset=authored.skinning_bone_offset,
                    verified_vb4=True,
                    remap_resources={35: merged.remap.vertex_resource} if merged.remap and not direct else {})
                if direct and (not proof_source or active_blend != direct):
                    proof_error = "invalid_vertex_vg_remap"
                if proof_source and proof_source.encoding in ("wwmi_u8_4", "wwmi_u8_8"):
                    remap = None
                    if merged.remap:
                        spec = merged.remap
                        reverse = resolve_vertex_info(spec.reverse_resource)
                        forward = resolve_vertex_info(spec.forward_resource)
                        no_stride_file = resolve_vertex_info(spec.no_stride_resource).get("filename")
                        same_blend = bool(direct) or no_stride_file == proof_source.file
                        if no_stride_file and not same_blend:
                            original_ref = resource_source.resolve_resource(proof_source.file)
                            no_stride_ref = resource_source.resolve_resource(no_stride_file)
                            same_blend = bool(original_ref and no_stride_ref
                                              and resource_source.same_reference(original_ref, no_stride_ref))
                        widths = [re.fullmatch(r"(?:DXGI_FORMAT_)?R(16|32)_UINT", str(info.get("format", "")).upper())
                                  for info in (reverse, forward)]
                        if (not same_blend or not all(widths) or not reverse.get("filename") or not forward.get("filename")
                                or (not direct and spec.influence_count != proof_source.influence_count)):
                            proof_error = "invalid_vertex_vg_remap"
                        else:
                            remap = WwmiBlendRemap(reverse["filename"], forward["filename"], spec.remap_id,
                                spec.bone_count, spec.compact_count, spec.vertex_count,
                                *(int(width[1]) // 8 for width in widths), direct=bool(direct))
                    if not proof_error:
                        domain = merged.layout
                        if direct and remap:
                            domain = (domain, remap.forward_file, remap.remap_id, remap.bone_count)
                        if not merged.draw_only:
                            draw.skinning_merged_layout = merged.layout
                        draw.skinning_source = replace(proof_source,
                            bone_id_namespace="wwmi_compact" if direct and remap else "wwmi_vertex_vg" if remap else "wwmi_merged",
                            bone_id_domain=hashlib.sha256(json.dumps(domain).encode()).hexdigest(),
                            blend_remap=remap)
                        draw.skinning_error = None
                        draw.skinning_resolution["resolution_source"] = (
                            "verified_compact" if direct and remap else "verified_merged")
                if proof_error:
                    draw.skinning_source = None
                    draw.skinning_error = proof_error
            native_component = native_components.get(root_section)
            skin = draw.skinning_source
            if (native_component and skin is not None and skinning_resolution["resolution_source"] == "direct"
                    and skin.encoding in ("wwmi_u8_4", "wwmi_u8_8") and skin.bone_id_namespace == "model"
                    and not skin.bone_id_offset and not skin.vertex_vg_file and not skin.blend_remap):
                native_blends = {resource.casefold() for resource in direct_skinning_resources.values()
                                 if (resolve_vertex_info(resource) or {}).get("filename") == skin.file}
                if native_blends and not native_blends & native_altered:
                    draw.skinning_source = replace(skin, bone_id_namespace="wwmi_component",
                                                   bone_id_domain=wwmi_component_domain(*native_component))
                    skinning_resolution["resolution_source"] = "verified_component"
            _apply_diffuse_state(draw, authored, resolve_texture_file, compatibility)
            _apply_auxiliary_map_state(draw, authored, resolve_texture_file, compatibility)
            _apply_effects_mask(draw, authored, resolve_texture_file)
            draw.texture_provenance = {
                role: provenance
                for role, provenance in draw.texture_provenance.items()
                if draw.texture_default(role) or draw.texture_rules(role)
            }
            for binding in lookup_component_animation_vertex_bindings(
                    _ib_res_to_component(effective_ib), effective_position_resource):
                item = {**binding, "position_file": draw.position_file,
                        "ib_file": draw.ib_file}
                if item not in animation_bindings:
                    animation_bindings.append(item)
            if authored.output_pass:
                passes[len(draws)] = authored.output_pass
            draws.append(draw)

        groups.append(_assemble_group(
            info, draws, passes, resolve_texture_file, family_references,
            name=label,
            display_name=display_name,
            source=source,
            position_resource=buffers["position"],
            position_file=position_file,
            texcoord_file=texcoord_file,
            position_stride=position_stride,
            texcoord_stride=texcoord_stride,
            texcoord_uv_off=DEFAULT_UV_OFFSET,
            normal_source=group_normal_source,
            ib_file=ib_file,
            diffuse_file=diffuse_info.get("filename"),
            index_size=index_size,
            geometry_match=info.get("geometry_match_at_end"),
            animation_vertex_bindings=animation_bindings,
            _texture_override_index=texture_override_index,
            _texture_resources=resources,
        ))
    return groups


__all__ = ["build_draw_groups"]
