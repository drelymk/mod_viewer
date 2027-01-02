"""Execution-order scanning of authored draw state."""

import re
from dataclasses import replace
from functools import cache

from .draw_arguments import immutable_draw_constants, resolve_drawindexed
from .helper_draws import helper_draw_arguments, note_helper_assignment
from .animation_clocks import frame_condition
from .blend_state import custom_shader_blend
from .effects_mask import (
    EFFECTS_MASK_SLOT, call_conditions, call_dominates, calls_after_write, calls_cover,
    is_external_library_call, mask_bindings_at_draw, path_conditions)
from .command_phases import parse_command_line, run_target_phases

from ..games.formats import (
    assignment_re, bone_offset_variables, texture_check_sections)
from ..geometry.draw_call import AuthoredDrawCall, SlotTextureBinding
from ..geometry.identity import (DrawOccurrence, GeometryMatch,
                                  normalize_geometry_hash)
from .dnf import (DNF_TRUE, _MAX_DNF_GROUPS, _clause_key, build_bool_alias_map, dnf_and, next_branch, open_branch,
                  guard_fully_traceable, normalize_dnf, parse_branch_dnf)
from .menu import extract_menu_var_names
from .path_values import PathValues
from .resource_aliases import RESOURCE_ASSIGNMENT, ResourceAliases, guard_overlap
from .output_passes import output_pass
from .simulation.shape_positions import APPLIER, ShapePositions
from .simulation.textures import TextureTrace, texture_inputs
from .state import extract_state_rules
from .toggles import extract_toggle_var_names
from .texture_roles import (
    _collect_structural_slot_role_hints, _collect_texture_override_index,
    _effective_role_assignments, _filter_slot_target,
    _legacy_texture_evidence,
    _semantic_texture_role, semantic_texture_assignment_re,
    _condition_difference, _condition_group_is_consistent,
    _freeze_dnf,
)
from .sections import canonical_var_names, line_source
from .skeleton_programs import TEXTURE_SNAPSHOT_BUILTINS


_RUN_SKIP_PREFIXES = (
    "TextureOverride", "ShaderOverride", "Resource", "Present", "Key",
    "Constants")

class _ScannedSections(dict):
    """Dict-compatible scan result carrying its one texture index."""

    def __init__(self, *args, texture_override_index=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.texture_override_index = texture_override_index
        self.global_compute_resources = {}
        self.has_blend_dispatch = False
        self.shape_position_copies = {}


def _run_target_name(line, section_lookup):
    """Return a traversable ``run =`` target using scanner rules."""
    # Section identity includes internal whitespace; a first-token fallback
    # can silently call an unrelated shorter section or lose the draw entirely.
    match = re.fullmatch(r"run\s*=\s*(.+)", parse_command_line(line).text, re.I)
    if not match:
        return None
    target_name = section_lookup.get(match.group(1).strip().lower())
    target_low = target_name.lower() if target_name else ""
    if (not target_name
            or any(target_low.startswith(prefix.lower())
                   for prefix in _RUN_SKIP_PREFIXES)):
        return None
    return target_name


def _reachable_execution_sections(sections, root, section_lookup):
    """Return one root section and its traversable command-list closure."""
    reachable = []
    visiting = {root}
    pending = [root]
    while pending:
        current = pending.pop()
        reachable.append(current)
        for raw in sections[current]:
            line = parse_command_line(raw).text
            target_name = _run_target_name(line, section_lookup)
            if target_name and target_name not in visiting:
                visiting.add(target_name)
                pending.append(target_name)
    return reachable


def _collect_legacy_scope_roles(sections, root, section_lookup):
    """Infer legacy resource roles within one reachable execution scope."""
    family_slots = {}
    family_roles = {}
    family_anchors = {}
    assigned_resources = {}
    slot_roles = {}
    for section_name in _reachable_execution_sections(
            sections, root, section_lookup):
        for raw in sections[section_name]:
            line = parse_command_line(raw).text
            if not line:
                continue
            slot = re.match(
                r"^ps-t(?P<slot>\d+)\s*=\s*(?:ref\s+)?(?P<resource>\S+)",
                line, re.I)
            if not slot:
                continue
            resource = slot.group("resource")
            evidence = _legacy_texture_evidence(
                resource, sections, section_lookup)
            if evidence is None:
                resource_key = str(resource).casefold()
                section_resource = section_lookup.get(resource_key)
                if section_resource is None:
                    continue
                if not any(re.match(r"^filename\s*=\s*\S+", raw, re.I)
                           for raw in sections[section_resource]):
                    continue
                role = None
                family = None
            else:
                role, family = evidence
            slot_number = int(slot.group("slot"))
            resource_key = str(resource).casefold()
            assigned_resources.setdefault(resource_key, set()).add(slot_number)
            if role is None:
                continue
            family_slots.setdefault(family, set()).add(slot_number)
            family_roles.setdefault(family, set()).add(role)
            family_anchors.setdefault(family, set()).add(resource_key)
            slot_roles.setdefault(slot_number, set()).add(role)

    result = {}
    for family, anchors in family_anchors.items():
        slots = set(family_slots.get(family, set()))
        roles = family_roles.get(family, set())
        family_resources = {
            resource: resource_slots
            for resource, resource_slots in assigned_resources.items()
            if (resource in anchors
                or any(resource.startswith(anchor) for anchor in anchors))
        }
        for resource_slots in family_resources.values():
            slots.update(resource_slots)
        if not slots or len(roles) != 1:
            continue
        role = next(iter(roles))
        # Duplicate slot bindings are safe only when every family member uses
        # the same slot set and all of those slots agree on the role.
        if (any(resource_slots != slots
                for resource_slots in family_resources.values())
                or any(slot_roles.get(slot) != {role} for slot in slots)):
            continue
        for resource in family_resources:
            result[resource] = role
    return result


def gating_var_names(sections, var_prefix=None, *, toggle_keys=None,
                     menu=None, state_rules=None):
    """Return cycle, menu, and safe state variables used as draw gates."""
    toggle_vars = extract_toggle_var_names(
        sections, var_prefix=var_prefix, toggle_keys=toggle_keys)
    menu_vars = extract_menu_var_names(
        sections, var_prefix=var_prefix, menu=menu)
    state_rules = (state_rules if state_rules is not None else
                   extract_state_rules(sections, var_prefix=var_prefix))
    return toggle_vars | menu_vars | {rule["var"] for rule in state_rules}


def _split_animation_conditions(conditions, animation_vars):
    """Separate known frame clauses from ordinary visibility clauses."""
    known = {str(value).casefold() for value in animation_vars or ()}
    ordinary, animated = [], []
    for group in conditions:
        normal_group = [clause for clause in group
                        if clause.get("var", "").casefold() not in known]
        animation_group = [clause for clause in group
                           if clause.get("var", "").casefold() in known]
        if normal_group not in ordinary:
            ordinary.append(normal_group)
        if animation_group not in animated:
            animated.append(animation_group)
    # A condition that contained only an animation clause is unconditional from
    # the viewer's visibility perspective. Preserve the frame branch separately.
    if any(not group for group in ordinary):
        ordinary = []
    return ordinary, animated


def _condition_path(cond_stack):
    """Retain branch syntax, including runtime and namespaced conditions."""
    return tuple(tuple(frame["branches"]) for frame in cond_stack)


def _binding_paths(group, alternatives, budget=None):
    """Split a conjunction at the first failed clause of each ordered alternative.

    A and not (B and C) becomes A !B or A B !C. Only the unmatched
    paths visit the next alternative. Never send a guard product through
    the general DNF overflow fallback, which would erase the draw guard.
    """
    pending = [(group, 0)]
    if budget is None:
        budget = [_MAX_DNF_GROUPS ** 2]
    while pending:
        # A sequence of independent two-clause writes can double the
        # number of paths at each step. Never publish a partial partition.
        budget[0] -= 1
        if budget[0] < 0:
            raise ValueError("Buffer binding alternatives exceed the draw work budget")
        path, start = pending.pop()
        for index in range(start, len(alternatives)):
            candidate = alternatives[index]
            if not _condition_group_is_consistent([*path, *candidate]):
                continue
            prefix = path
            for clause in candidate:
                inverse = {**clause, "negate": not clause["negate"]}
                if _condition_group_is_consistent([*prefix, inverse]):
                    pending.append((dnf_and([prefix], [[inverse]])[0], index + 1))
                    prefix = dnf_and([prefix], [[clause]])[0]
            yield True, prefix
            break
        else:
            yield False, path


def _binding_difference(conditions, excluded):
    """Return a witness to non-coverage, or None for a proven binding."""
    return next((path for group in conditions or DNF_TRUE
                 if _condition_group_is_consistent(group)
                 for matched, path in _binding_paths(group, excluded or DNF_TRUE)
                 if not matched), None)


def _has_uncovered_state(conditions, binding):
    """Find a counterexample to coverage. Failure to find one proves nothing."""
    if not binding:
        return False
    # In the equality/inequality model, give each unfixed variable a value
    # distinct from every literal. This satisfies all its inequalities. A
    # single counterexample avoids expanding the complement of a long DNF.
    unset = object()
    for group in conditions or DNF_TRUE:
        if not _condition_group_is_consistent(group):
            continue
        fixed = {c["var"]: c["value"] for c in group if not c["negate"]}
        if not any(all((fixed.get(c["var"], unset) == c["value"]) != c["negate"]
                       for c in alternative) for alternative in binding):
            return True
    return False


def _buffer_resource_at_draw(history, conditions, fallback):
    """Use the latest assignment implied by the draw, not an unknown write."""
    return next((item["resource"] for item in reversed(history)
                 if not _has_uncovered_state(conditions, item["conditions"])
                 and _binding_difference(conditions, item["conditions"]) is None), fallback)


def _branch_scope(cond_stack):
    """Identify the open branch of every enclosing conditional frame."""
    return tuple((frame["seq"], len(frame["branches"])) for frame in cond_stack)


def _stream_out_enter(info, frame):
    """Remember the stream-out vertex total at the entry of an ``if`` chain."""
    frame["so_entry"] = info.get("_so_total", 0)
    frame["so_outs"] = []
    frame["so_else"] = False


def _stream_out_branch(info, frame, is_else):
    """Start a sibling branch from the chain's entry total."""
    frame["so_outs"].append(info.get("_so_total"))
    info["_so_total"] = frame["so_entry"]
    frame["so_else"] = frame["so_else"] or is_else


def _stream_out_close(info, frame):
    """Join branch totals; disagreeing branches leave the total unknown."""
    outs = [*frame["so_outs"], info.get("_so_total")]
    if not frame["so_else"]:
        outs.append(frame["so_entry"])
    info["_so_total"] = outs[0] if all(value == outs[0] for value in outs) else None


def _stream_out_draw(info, line, cond_stack):
    """Account one non-indexed ``Draw = count, 0`` of the vertex-shader pass.

    Such draws append to the stream-out vertex space, so a ``vb0`` bound before
    a draw covers the window ``[total before, total before + count)``. Anything
    else (variables, a nonzero start) makes the total unknown.
    """
    match = re.fullmatch(r"draw\s*=\s*(\d+)\s*,\s*(\d+)", line, re.I)
    total = info.get("_so_total", 0)
    if match is None or int(match[2]) or total is None:
        info["_so_total"] = None
        info["_so_pending"] = []
        return
    count = int(match[1])
    scope = _branch_scope(cond_stack)
    remaining = []
    for item in info.get("_so_pending", ()):
        if all(left == right for left, right in zip(item["scope"], scope)):
            item["binding"]["stream_count"] = count
        else:
            remaining.append(item)
    info["_so_pending"] = remaining
    info["_so_total"] = total + count


_NATIVE_GUARD_RE = re.compile(r"(ib|first_index|index_count)\s*==\s*(\d+)", re.I)
_COMMAND_LIST_REF = re.compile(
    r"(commandlist[^=]*?)\s*=\s*(?:ref\s+(commandlist.+)|null)", re.I)


def _top_level_split(expression, operator_text):
    """Split on an operator outside parentheses; None for unbalanced input."""
    parts, depth, start, index = [], 0, 0, 0
    while index < len(expression):
        char = expression[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                return None
        elif depth == 0 and expression.startswith(operator_text, index):
            parts.append(expression[start:index])
            index += len(operator_text)
            start = index
            continue
        index += 1
    return None if depth else [*parts, expression[start:]]


def _required_guards(expression):
    """Yield the `ib`/`FIRST_INDEX`/`INDEX_COUNT` equalities every way through
    ``expression`` requires: top-level `&&` conjuncts only, never an alternative
    under `||`, a negation or another operator."""
    expression = expression.strip()
    alternatives = _top_level_split(expression, "||")
    if alternatives is None or len(alternatives) > 1:
        return
    conjuncts = _top_level_split(expression, "&&")
    if len(conjuncts) > 1:
        for part in conjuncts:
            yield from _required_guards(part)
    elif expression.startswith("(") and expression.endswith(")"):
        yield from _required_guards(expression[1:-1])
    elif match := _NATIVE_GUARD_RE.fullmatch(expression):
        yield match[1].casefold(), int(match[2])


def _filter_indices(commands):
    """Index override markers in both directions, preserving conflicting owners."""
    owners = {}
    filters = {}
    for name, section_commands in commands.items():
        kind = name.casefold()
        if not kind.startswith(("textureoverride", "shaderoverride")):
            continue
        shader = kind.startswith("shaderoverride")
        texts = [command.text for command in section_commands]
        markers = {match[1] for text in texts
                   if (match := re.fullmatch(r"filter_index\s*=\s*(\S+)", text, re.I))}
        hashes = {match[1].lower().removeprefix("0x") for text in texts
                  if (match := re.fullmatch(r"hash\s*=\s*(\S+)", text, re.I))}
        value = next(iter(hashes)) if len(hashes) == 1 else None
        if value and markers:
            filters.setdefault((shader, value), set()).update(markers)
        if not shader:
            for marker in {int(text) for text in markers if text.isdecimal()}:
                owners.setdefault(marker, []).append(normalize_geometry_hash(value))
    geometry = {marker: found[0] for marker, found in owners.items()
                if len(found) == 1 and found[0]}
    return geometry, filters


def _guarded_geometry_match(base, cond_stack, filter_hashes):
    """Refine a draw's geometry identity from native guards on its path.

    `ib == M` names the IB whose override declares `filter_index = M`; the
    draw's range then comes from `FIRST_INDEX`/`INDEX_COUNT` guards, or from
    the section's own match when it overrides that same IB. An `ib` test made
    after the path rebound `ib` names that resource instead, and conflicting
    guards leave ``base`` unchanged.
    """
    facts = {}
    for frame in cond_stack:
        for name, value in _required_guards(frame["guard"]):
            if name == "ib" and frame["ib_rebound"]:
                continue
            if facts.setdefault(name, value) != value:
                return base
    geometry_hash = filter_hashes.get(facts.get("ib"))
    if geometry_hash is None:
        return base
    same = base is not None and base.hash == geometry_hash
    return GeometryMatch(
        geometry_hash,
        facts.get("first_index", base.first_index if same else None),
        facts.get("index_count", base.index_count if same else None))


def _partition_binding_guards(authored, histories, visibility_vars):
    """Split a draw only where ordered buffer assignments change its guard."""
    if authored.binding_conditions and not any(
            _condition_group_is_consistent(group) for group in authored.binding_conditions):
        # Record deliberately emits a contradiction for an always-hidden draw.
        # Keep its source addressable for later edits.
        return [authored]
    draws = [authored]
    budget = [_MAX_DNF_GROUPS ** 2]
    for assignments in histories:
        resolved = []
        for draw in draws:
            remaining = []
            prior = []
            for group in draw.binding_conditions or DNF_TRUE:
                if _condition_group_is_consistent(group):
                    # Overlapping OR arms belong to the same execution. Assign
                    # their intersection once, even across separate batches.
                    remaining.extend(path for matched, path in _binding_paths(group, prior, budget)
                                     if not matched)
                    prior.append(group)
            branches = []

            def emit(groups):
                for start in range(0, len(groups), _MAX_DNF_GROUPS):
                    batch = groups[start:start + _MAX_DNF_GROUPS]
                    branches.append(replace(
                        draw, binding_conditions=batch,
                        conditions=normalize_dnf(batch, visibility_vars)))

            for item in reversed(assignments):
                unknown = normalize_dnf(item["conditions"], {
                    clause["var"] for group in item["conditions"] for clause in group
                    if clause["var"] not in visibility_vars})
                if unknown and (
                    _has_uncovered_state(draw.binding_conditions, unknown)
                    or _binding_difference(draw.binding_conditions, unknown) is not None
                ):
                    # An unknown write cannot prove a replacement; retain earlier
                    # supported alternatives instead of the last scanned resource.
                    continue
                applicable, unmatched = [], []
                for group in remaining:
                    for matched, path in _binding_paths(group, item["conditions"] or DNF_TRUE, budget):
                        (applicable if matched else unmatched).append(path)
                emit(applicable)
                remaining = unmatched
                if not remaining:
                    break
            emit(remaining)
            resolved.extend(reversed(branches))
        draws = resolved
    return draws


def _reuse_binding_split(authored, prefix, alternatives, visibility_vars, animation_vars):
    """Reuse only the buffer decisions, preserving this draw's state and provenance."""
    result = []
    for suffixes, index, vertices in alternatives:
        guards = [prefix + suffix for suffix in suffixes]
        visible = normalize_dnf(guards, visibility_vars)
        conditions, animated = _split_animation_conditions(visible, animation_vars)
        result.append(replace(authored, binding_conditions=guards, conditions=conditions,
                              animation_conditions=animated, index_resource=index,
                              vertex_resources=vertices.copy()))
    return result


def _index_draws_at_join(authored, history, visibility_vars, vertex_history,
                         animation_vars=(), *, index_dominates=False, cache=None):
    """Resolve conditional IB and direct VB snapshots at the authored draw.

    ``index_dominates`` says the latest ``ib`` binding sits in the draw's own
    branch or an enclosing one, so every path to the draw executed it. That
    binding is then the draw's IB even when guards on runtime variables keep
    the DNF history from proving it.

    ``cache`` memoizes the per-binding condition split for one section scan:
    its histories only grow, so each binding is split once, not once per draw.
    """
    if any(authored.animation_conditions):
        return [authored]
    cache = {} if cache is None else cache

    def split(item):
        key = id(item)
        found = cache.get(key)
        if found is None or found[0] is not item:
            ordinary_conditions, animated = _split_animation_conditions(
                item["conditions"], animation_vars)
            found = (item, {**item, "conditions": ordinary_conditions}, animated,
                     frame_condition(animated, animation_vars))
            cache[key] = found
        return found

    vertex_histories = {}
    for item in vertex_history:
        vertex_histories.setdefault(item["slot"], []).append(item)
    candidates = {}
    for item in [*history, *vertex_history]:
        _, _, animated, candidate = split(item)
        if candidate is not None:
            candidates[candidate] = animated
    # Partition ordinary guards only. Frame writes are an ordered program on
    # this draw, not independent renderable alternatives.
    ordinary_history = [split(item)[1] for item in history]
    ordinary_vertices = {
        slot: [split(item)[1] for item in vertex_histories.get(slot, ())]
        for slot in authored.vertex_resources}
    index_assignments = [] if index_dominates else [ordinary_history]
    histories = [*index_assignments, *ordinary_vertices.values()]
    # Draws between writes often differ only in visibility. A single consistent
    # conjunction contributes a fixed prefix to each binding alternative. Only
    # variables read by the assignments can change which resources win.
    join_key = None
    if not candidates and ordinary_vertices and len(authored.binding_conditions) == 1:
        prefix = authored.binding_conditions[0]
        names = {c["var"] for writes in histories for item in writes
                 for group in item["conditions"] for c in group}
        if len({c["var"] for c in prefix}) == len(prefix):
            relevant = tuple(_clause_key(c) for c in prefix if c["var"] in names)
            join_key = (len(history), len(vertex_history), index_dominates, authored.index_resource,
                        tuple(ordinary_vertices), relevant)
            previous = cache.get("last_split")
            if previous and previous[0] == join_key:
                return _reuse_binding_split(authored, prefix, previous[1], visibility_vars, animation_vars)
    draws = _partition_binding_guards(authored, histories, visibility_vars)
    # Select every binding from the same guard. An absent slot stays untouched;
    # an explicit null remains an occupied slot.
    missing = object()
    for draw in draws:
        draw.conditions, draw.animation_conditions = _split_animation_conditions(
            draw.conditions, animation_vars)
        draw.index_resource = _buffer_resource_at_draw(
            ordinary_history, draw.binding_conditions, None
        ) if history and not index_dominates else authored.index_resource
        draw.vertex_resources = {}
        for slot, assignments in ordinary_vertices.items():
            value = _buffer_resource_at_draw(
                assignments, draw.binding_conditions, missing)
            if value is not missing:
                draw.vertex_resources[slot] = value
        draw.animation_bindings = _animation_binding_snapshots(
            draw, history, vertex_histories, candidates)
        if draw.animation_bindings:
            first = draw.animation_bindings[0]
            draw.index_resource = first["index_resource"]
            draw.vertex_resources = first["vertex_resources"]
    if join_key is not None and len(draws) > 1:
        # Simplification or the DNF limit can remove the prefix. In that case
        # keep the ordinary resolution path for subsequent draws.
        size = len(prefix)
        if all(draw.binding_conditions and all(group[:size] == prefix for group in draw.binding_conditions)
               for draw in draws):
            alternatives = [([group[size:] for group in draw.binding_conditions],
                             draw.index_resource, draw.vertex_resources) for draw in draws]
            cache["last_split"] = join_key, alternatives
    return draws


def _animation_binding_snapshots(authored, history, vertex_histories, candidates):
    """Capture compact frame selections without copying authored draw state."""
    result = []
    missing = object()
    for _, animated in sorted(candidates.items()):
        conditions = [group for group in dnf_and(
            authored.binding_conditions or DNF_TRUE, animated)
            if _condition_group_is_consistent(group)]
        if not conditions:
            continue
        vertices = dict(authored.vertex_resources)
        for slot, assignments in vertex_histories.items():
            value = _buffer_resource_at_draw(
                assignments, conditions, missing)
            if value is not missing:
                vertices[slot] = value
            else:
                vertices.pop(slot, None)
        result.append({
            "animation_conditions": animated,
            "binding_conditions": conditions,
            "index_resource": (_buffer_resource_at_draw(history, conditions, None)
                               if history else authored.index_resource),
            "vertex_resources": vertices,
        })
    return result


def _slot_snapshot(info, structural_slot_roles, scope_legacy_resource_roles, resource_texture_hashes, trace):
    result = []
    for slot, history in sorted(info["_slot_texture_history"].items()):
        for assignment in history:
            resource = assignment["resource"]
            structural_role = structural_slot_roles.get(slot)
            legacy_role = scope_legacy_resource_roles.get(str(resource or "").casefold())
            role_hint = structural_role or legacy_role
            result.append(SlotTextureBinding(
                slot=slot, resource=resource,
                texture_hashes=resource_texture_hashes.get(
                    str(resource or "").casefold(), ()),
                role_hint=role_hint,
                role_hint_source=(
                    "mod_slot_mapping" if structural_role
                    else "legacy_slot_mapping" if legacy_role else None),
                conditions=_freeze_dnf(assignment["conditions"]),
                order=assignment["order"],
                replay=trace.snapshot(assignment["offset"]) if trace else (),
            ))
    for assignment in info["_filter_texture_history"]:
        result.append(SlotTextureBinding(
            slot=-1, resource=assignment["resource"],
            order=assignment["order"],
            conditions=_freeze_dnf(assignment["conditions"]),
            filter=assignment["filter"],
            filter_match=assignment["selector"]))
    return result

def _scan_sections_for_draws(sections, var_prefix=None, gating_vars=None,
                             animation_vars=None, qualified_vars=None, *,
                             resources=None, condition_aliases=None,
                             canonical_vars=None, frame_flags=()):
    """Scan TextureOverride and CommandList execution state into snapshots."""
    toggle_vars = (gating_vars if gating_vars is not None else
                   gating_var_names(sections))
    animation_vars = set(animation_vars or ())
    tracked_vars = set(toggle_vars) | animation_vars
    canon = (canonical_vars if canonical_vars is not None
             else canonical_var_names(sections))
    vertex_vars = tracked_vars | set(canon.values())
    # Keep frame evidence private to binding selection. Both a positive
    # guard and its else branch must agree with the simulated frame.
    ready = [{"var": canon.get(name, name), "value": "1", "negate": False}
             for name in sorted(frame_flags) if canon.get(name, name) not in tracked_vars]
    visibility_vars = {f"{var_prefix or ''}{name}" for name in tracked_vars}
    visibility_vars.update((qualified_vars or {}).values())
    section_lookup = {str(name).lower(): name for name in sections}
    commands = {name: tuple(command for raw in lines
                            if (command := parse_command_line(raw)).text)
                for name, lines in sections.items()}
    alias_names = {match[1].casefold() for block in commands.values() for cmd in block
                   if (match := RESOURCE_ASSIGNMENT.fullmatch(cmd.text))}
    aliases_used = any(
        (slot := re.match(r"ps-t\d+\s*=\s*(?:ref\s+)?(\S+)", cmd.text, re.I))
        and slot[1].casefold() in alias_names
        for block in commands.values() for cmd in block)
    has_applier = any(command.text.lower().replace("/", "\\").endswith(APPLIER)
                      for block in commands.values() for command in block
                      if command.text[:3].lower() == "run")
    alias_map = (condition_aliases if condition_aliases is not None
                 else build_bool_alias_map(sections))
    draw_constants = immutable_draw_constants(sections)
    filter_hashes, filters = _filter_indices(commands)
    texture_override_index = _collect_texture_override_index(
        sections, toggle_vars, alias_map, var_prefix, qualified_vars)
    if resources is not None:
        texture_override_index = texture_override_index.with_resource_files(
            resources)
    resource_texture_hashes = texture_override_index.hashes_by_resource
    inputs = texture_inputs(commands, filters, tracked_vars, alias_map, var_prefix, qualified_vars,
                            resources=resources, resource_hashes=resource_texture_hashes,
                            aliases_used=aliases_used)
    structural_slot_roles = _collect_structural_slot_role_hints(commands, parsed=True)
    seq_counter = [0]
    condition_cache = {}

    def stack_condition(cond_stack):
        """AND of every open branch, cached per prefix of branch states.

        Each entry keeps its branch DNFs alive, so their ids in the key stay
        unique; a changed branch is a new object and starts a new prefix.
        """
        combined, key, refs = DNF_TRUE, (), ()
        for frame in cond_stack:
            cur = frame["cur"]
            key += (id(cur),)
            refs += (cur,)
            hit = condition_cache.get(key)
            if hit is None:
                combined = dnf_and(combined, cur)
                condition_cache[key] = (refs, combined)
            else:
                combined = hit[1]
        return combined

    scope_legacy_resource_roles = {}

    def record_texture_checks(info, slots, cond_stack):
        combined = stack_condition(cond_stack)
        conditions = normalize_dnf(
            combined, tracked_vars, var_prefix, qualified_vars)
        info["_texture_checks_seen"] = True
        for slot in slots:
            remaining = conditions
            for assignment in reversed(info["_slot_texture_history"].get(slot, [])):
                applicable = [group for group in dnf_and(
                    remaining or DNF_TRUE, assignment["conditions"] or DNF_TRUE)
                    if _condition_group_is_consistent(group)]
                if applicable and assignment["resource"] is not None:
                    resource = assignment["resource"]
                    info["_texture_checks"].append({
                        "slot": slot, "resource": resource,
                        "texture_hashes": resource_texture_hashes.get(
                            str(resource or "").casefold(), ()),
                        "conditions": [] if any(not group for group in applicable) else applicable,
                    })
                remaining = _condition_difference(remaining, assignment["conditions"])
                if remaining is None:
                    break
            if remaining is not None:
                info["_texture_checks"].append({
                    "slot": slot, "resource": None, "texture_hashes": (),
                    "conditions": remaining,
                })

    def texture_check_snapshot(info):
        return (None if info["_texture_checks_unknown"] else
                list(info["_texture_checks"]))

    def geometry_match(info):
        geometry_hash = info.get("_geometry_hash")
        if geometry_hash is None:
            return None
        return GeometryMatch(
            geometry_hash,
            info.get("_match_first_index"),
            info.get("_match_index_count"),
        )

    def slot_snapshot(info):
        return _slot_snapshot(info, structural_slot_roles, scope_legacy_resource_roles, resource_texture_hashes, trace)

    def record_texture_assignment(info, role, res, cond_stack, *, source, condition=None):
        combined = stack_condition(cond_stack)
        cond = (normalize_dnf(combined, toggle_vars, var_prefix, qualified_vars)
                if condition is None else condition)
        if role == "diffuse":
            if not info["diffuse"]:
                info["diffuse"] = res
            if res not in info["diffuse_pool"]:
                info["diffuse_pool"].append(res)
            state = {
                "variants": info.get("_cur_diffuse_variants") or [],
                "history": info.get("_diffuse_history") or [],
                "chain_key": info.get("_diffuse_chain_key"),
                "last_cond": info.get("_diffuse_last_cond"),
            }
        else:
            state = info["_aux_maps"].setdefault(role, {
                "variants": [], "history": [], "chain_key": None,
                "last_cond": None,
            })
        chain_key = (cond_stack[-1]["seq"] if cond_stack
                     else ("bare", role))
        if chain_key != state["chain_key"]:
            state["variants"] = []
            state["chain_key"] = chain_key
        elif (state["last_cond"] == cond and state["variants"]
              and state["variants"][-1].get("source") == source):
            state["variants"].pop()
        variant = {"res": res, "cond": cond, "source": source}
        texture_hashes = resource_texture_hashes.get(res.casefold(), ())
        if texture_hashes:
            variant["texture_hashes"] = texture_hashes
        state["variants"].append(variant)
        state["last_cond"] = cond
        history = {"res": res, "cond": cond, "source": source}
        if texture_hashes:
            history["texture_hashes"] = texture_hashes
        state["history"].append(history)
        if role == "diffuse":
            info["_cur_diffuse_variants"] = state["variants"]
            info["_diffuse_chain_key"] = state["chain_key"]
            info["_diffuse_last_cond"] = state["last_cond"]
            info["_diffuse_history"] = state["history"]
        if source == "slot":
            info["_texture_provenance"][role] = "mod_slot_semantic"
        elif source == "legacy_slot":
            info["_texture_provenance"][role] = "mod_slot_legacy"

    def aux_snapshot(info):
        return {
            channel: {
                "variants": _effective_role_assignments(
                    state.get("variants") or []),
                "history": _effective_role_assignments(
                    state.get("history") or []),
            }
            for channel, state in info.get("_aux_maps", {}).items()
            if state.get("variants") or state.get("history")
        }

    def texture_provenance_snapshot(info):
        result = dict(info.get("_texture_provenance") or {})
        assignments = {"diffuse": info.get("_diffuse_history") or []}
        assignments.update({
            channel: state.get("history") or []
            for channel, state in info.get("_aux_maps", {}).items()
        })
        for role, history in assignments.items():
            effective = _effective_role_assignments(history)
            source_by_provenance = {
                "mod_slot_semantic": "slot",
                "mod_slot_legacy": "legacy_slot",
            }
            source = source_by_provenance.get(result.get(role))
            if (source and not any(item.get("source") == source
                                   for item in effective)):
                result.pop(role, None)
        return result

    def scan(info, cond_stack, visiting, section_name, phase,
             execution_path=()):
        values = info["_path_values"]
        scope = values.enter_scope(section_locals(section_name))
        if trace and scope:
            trace.add("enter", tuple(scope))
        outer_opacity = info.get("_cur_blend_opacity")
        outer_color_noop = info.get("_cur_color_noop", False)
        if section_name.casefold().startswith("customshader"):
            # A custom shader that sets no blend key keeps the caller's state.
            declared, opacity, color_noop = custom_shader_blend(
                command.text for command in commands[section_name])
            if declared:
                info["_cur_blend_opacity"] = opacity
                info["_cur_color_noop"] = color_noop
        scan_commands(info, cond_stack, visiting, section_name, phase,
                      execution_path, values)
        info["_cur_blend_opacity"] = outer_opacity
        info["_cur_color_noop"] = outer_color_noop
        values.leave_scope(scope)
        if trace and scope:
            trace.add("leave")

    local_names = {}

    def section_locals(section_name):
        if section_name not in local_names:
            local_names[section_name] = PathValues.locals_of(commands[section_name])
        return local_names[section_name]

    def record_draw(info, arguments, automatic, raw, cond_stack, phase,
                    occurrence):
        """Record one authored or helper-issued draw at the current state."""
        # A ZERO/ONE colour and alpha pass only preserves the target. Its
        # depth work must not become an opaque copy of the visible draw.
        if info.get("_cur_color_noop"):
            return
        if automatic:
            info["drawindexed_auto"] = True
            info["auto_guards"].append(_condition_path(cond_stack))
        if arguments is None:
            info["unresolved_draws"] = True
            return
        combined = stack_condition(cond_stack)
        conditions = normalize_dnf(
            combined, tracked_vars, var_prefix, qualified_vars)
        public_animation_vars = {
            f"{var_prefix or ''}{value}" for value in animation_vars}
        conditions, animation_conditions = _split_animation_conditions(
            conditions, public_animation_vars)
        source = line_source(raw)
        if source:
            source = {**source, "occurrence": occurrence.to_dict()}
            if automatic:
                source.update(phase=phase, conditional=bool(cond_stack))
                info["auto_sources"].append(source)
        authored = AuthoredDrawCall(
            output_pass=next(((frame["seq"], frame["output_pass"]) for frame in reversed(cond_stack)
                              if frame.get("output_pass")), None),
            count=arguments[0], start=arguments[1],
            base=arguments[2], conditions=conditions,
            binding_conditions=normalize_dnf(
                dnf_and(combined or DNF_TRUE, [ready]) if ready else combined,
                vertex_vars, var_prefix, qualified_vars),
            animation_conditions=animation_conditions,
            source=source,
            occurrence=occurrence,
            index_resource=info.get("_cur_ib"),
            diffuse_variants=_effective_role_assignments(
                info.get("_cur_diffuse_variants") or []),
            diffuse_history=_effective_role_assignments(
                info.get("_diffuse_history") or []),
            vertex_resources=dict(info["_cur_vertex_resources"]),
            auxiliary_maps=aux_snapshot(info),
            texture_provenance=texture_provenance_snapshot(info),
            geometry_match=_guarded_geometry_match(
                geometry_match(info), cond_stack, filter_hashes),
            skinning_bone_offset=info.get("_cur_skinning_bone_offset", 0),
            skinning_remap_resources=dict(
                info.get("_cur_compute_resources") or {}),
            slot_textures=slot_snapshot(info),
            texture_checks=texture_check_snapshot(info),
            mod_opacity=info.get("_cur_blend_opacity"),
            effects_mask=(
                mask_bindings_at_draw(
                    info["_slot_texture_history"].get(EFFECTS_MASK_SLOT, ()),
                    conditions)
                if (call_dominates(info["_mask_calls"], phase, _branch_scope(cond_stack))
                    or calls_cover(info["_mask_calls"], phase, path_conditions(combined),
                                   getattr(alias_map, "domains", None)))
                else []),
        )
        ib_phase, ib_scope = info.get("_cur_ib_scope") or (None, None)
        scope = _branch_scope(cond_stack)
        info["auto_draws" if automatic else "draws"].extend(_index_draws_at_join(
            authored, info["index_binding_history"], visibility_vars,
            info["vertex_binding_history"], public_animation_vars,
            index_dominates=(ib_scope is not None and ib_phase == phase
                             and scope[:len(ib_scope)] == ib_scope),
            cache=info.setdefault("_join_cache", {})))

    def bind_reference(stack, slot, source):
        if stack:
            references.setdefault(slot, slot)
            frame = stack[-1]
            frame.setdefault("ref_writes", set()).add(slot)
            frame.setdefault("refs", {})[slot] = source
        else:
            references[slot] = source

    def resolve_reference(target, stack):
        seen = set()
        while target and target not in seen:
            seen.add(target)
            bindings = next((frame["refs"] for frame in reversed(stack)
                             if target in frame.get("refs", ())), references)
            if target not in bindings or bindings[target] == target:
                return target
            target = bindings[target]
        return None

    @cache
    def parsed_branch(expression):
        return parse_branch_dnf(expression, alias_map)

    @cache
    def traceable(expression):
        return guard_fully_traceable(expression, alias_map)

    @cache
    def phase_commands(section_name, phase):
        selected = []
        draw_ordinal = 0
        run_ordinal = 0
        for command in commands[section_name]:
            line = command.text
            if not line:
                continue
            # Ordinals describe authored commands, independent of execution
            # phase. Filtering first would give pre/post draws the same ID.
            current_draw = draw_ordinal
            if re.fullmatch(r"drawindexed\s*=\s*(.*)", line, re.I):
                draw_ordinal += 1
            current_run = run_ordinal
            if re.match(r"run\s*=\s*(\S+)", line, re.I):
                run_ordinal += 1
            if not command.runs_in(phase):
                continue
            low = line.lower()
            match_elif = re.match(r"(?:else\s+if|elif)\s+(.*)$", line, re.I)
            selected.append((command, low, match_elif, current_draw, current_run))
        return selected

    def scan_commands(info, cond_stack, visiting, section_name, phase,
                      execution_path, values):
        local_guards = {}

        def branch_condition(expression, *, sibling=False):
            # A local boolean captures its inputs at assignment time. Reuse
            # only inside that branch and until any input can change.
            local = local_guards.get(expression.casefold())
            if local:
                scope, captured = local
                stack = cond_stack[:-1] if sibling else cond_stack
                if _branch_scope(stack)[:len(scope)] == scope:
                    expression = captured
            return parsed_branch(expression)

        for command, low, match_elif, current_draw, current_run in phase_commands(section_name, phase):
            raw, line = command.raw, command.text
            if info["src"] is None:
                info["src"] = line_source(raw)
            if trace and cond_stack and (match_elif or low in ("else", "endif")):
                trace.add("close" if low == "endif" else "branch",
                          match_elif[1].strip() if match_elif else None)
            if match_elif:
                if cond_stack:
                    frame = cond_stack[-1]
                    frame.pop("refs", None)
                    branch, proven = branch_condition(match_elif.group(1).strip(), sibling=True)
                    next_branch(frame, branch, proven)
                    frame["traceable"] = frame["traceable"] and traceable(
                        match_elif.group(1).strip())
                    frame["branches"].append(line)
                    frame["guard"] = match_elif.group(1)
                    frame["output_pass"] = output_pass(frame["guard"])
                    _stream_out_branch(info, frame, False)
                    if shapes:
                        shapes.branch(frame)
                    values.next_branch(frame, match_elif.group(1).strip())
                continue
            if low.startswith("if "):
                branch, proven = branch_condition(line[3:].strip())
                seq_counter[0] += 1
                frame = {**open_branch(branch, proven), "seq": seq_counter[0],
                         "traceable": traceable(line[3:].strip()),
                         "branches": [line], "guard": line[3:],
                         "output_pass": output_pass(line[3:]),
                         "ib_rebound": "_cur_ib" in info}
                if trace:
                    trace.add("open", line[3:].strip())
                values.open(frame, cond_stack, line[3:].strip())
                _stream_out_enter(info, frame)
                if shapes:
                    shapes.enter(frame)
                cond_stack.append(frame)
                continue
            if low == "else":
                if cond_stack:
                    frame = cond_stack[-1]
                    frame.pop("refs", None)
                    next_branch(frame)
                    frame["branches"].append(line)
                    frame["guard"] = ""
                    frame["output_pass"] = None
                    _stream_out_branch(info, frame, True)
                    if shapes:
                        shapes.branch(frame)
                    values.next_branch(frame)
                continue
            if low == "endif":
                if cond_stack:
                    closed = cond_stack.pop()
                    # A conditional rebind cannot prove the target after the join.
                    for slot in closed.get("ref_writes", ()):
                        bind_reference(cond_stack, slot, None)
                    _stream_out_close(info, closed)
                    fallthrough = values.close(closed)
                    if shapes:
                        shapes.close(closed, fallthrough)
                continue
            # A branch proven dead by values this path already assigned never
            # executes: it contributes no state, calls or draws.
            if not values.active(cond_stack):
                continue
            values.assign(line)
            if low.startswith("run"):
                local_guards.clear()
            write = re.fullmatch(r"(local\s+)?(\$\w+)\s*=\s*(.+)", low)
            if write:
                for key, (_, expression) in list(local_guards.items()):
                    if key == write[2] or write[2] in expression:
                        del local_guards[key]
                if write[1] and "->format" in write[3] and "$" in write[3]:
                    local_guards[write[2]] = _branch_scope(cond_stack), write[3]
            if shapes and low.startswith(("cs-", "resource")):
                shapes.command(low)
            if trace and low.startswith(("$", "local ", "global ")):
                trace.add("assign", line)
            elif trace and low.startswith("resource"):
                trace.save_reference(line)
            alias_write = RESOURCE_ASSIGNMENT.fullmatch(line) if aliases_used else None
            if alias_write:
                guard = normalize_dnf(stack_condition(cond_stack), toggle_vars,
                                      var_prefix, qualified_vars)
                source = alias_write[2]
                resolved = info["_resource_aliases"].assign(
                    alias_write[1], source, guard, unless_null=bool(alias_write[3]))
                if resolved:
                    role = _semantic_texture_role(alias_write[1])
                    if role:
                        allowed = info["_resource_aliases"].unbound(alias_write[1], guard)
                        if allowed is not None:
                            for value, path in resolved:
                                overlap = guard_overlap(allowed, path)
                                if overlap is not None:
                                    record_texture_assignment(
                                        info, role, value, cond_stack, source="semantic",
                                        condition=overlap)
            ref = low.startswith("commandlist") and _COMMAND_LIST_REF.fullmatch(line)
            if ref:
                slot = section_lookup.get(ref[1].lower())
                if slot:
                    source = section_lookup.get(ref[2].lower()) if ref[2] else slot
                    bind_reference(cond_stack, slot, source)
                continue
            if re.match(r"draw\s*=", line, re.I):
                _stream_out_draw(info, line, cond_stack)
            note_helper_assignment(info["_helper_args"], line)
            bone_offset = assignment_re(bone_offset_variables(), r"(\d+)").match(line)
            if bone_offset:
                info["_cur_skinning_bone_offset"] = int(
                    bone_offset.group(1))
            check = re.fullmatch(r"checktextureoverride\s*=\s*ps-t(\d+)", line, re.I)
            if check:
                record_texture_checks(info, (int(check[1]),), cond_stack)
                if trace and inputs.probe_writes and phase == "pre":
                    # The matched pre list runs synchronously. Defer branches
                    # on its outputs until replay knows the current slot hash.
                    values.discard(inputs.probe_writes)
                    trace.add("check", int(check[1]))
            match = re.match(r"hash\s*=\s*(\S+)", line, re.I)
            if match:
                info["_geometry_hash"] = normalize_geometry_hash(
                    match.group(1))
            match = re.match(r"match_first_index\s*=\s*(\d+)", line, re.I)
            if match:
                info["_match_first_index"] = int(match.group(1))
            match = re.match(r"match_index_count\s*=\s*(\d+)", line, re.I)
            if match:
                info["_match_index_count"] = int(match.group(1))
            match = re.match(
                r"ps-t(\d+)\s*=\s*(?:ref\s+)?(\S+)", line, re.I)
            if match:
                slot = int(match.group(1))
                resource = match.group(2)
                combined = stack_condition(cond_stack)
                conditions = normalize_dnf(
                    combined, tracked_vars, var_prefix, qualified_vars)
                history = info["_slot_texture_history"].setdefault(slot, [])
                unless_null = "unless_null" in low.split()
                if aliases_used:
                    guard = normalize_dnf(combined, toggle_vars, var_prefix, qualified_vars)
                    aliases = info["_resource_aliases"]
                    role = _semantic_texture_role(resource)
                    for value, path in aliases.read(resource, guard):
                        if unless_null and value.casefold() == "null":
                            continue
                        if role:
                            aliases.mark_slot(slot, role, path)
                            aliases.mark_bound(resource, path)
                            if value == resource:
                                continue
                            record_texture_assignment(
                                info, role, value, cond_stack, source="semantic", condition=path)
                            continue
                        evidence = (_legacy_texture_evidence(value, sections, section_lookup)
                                    if value.casefold() != resource.casefold() else None)
                        if evidence:
                            record_texture_assignment(
                                info, evidence[0], value, cond_stack,
                                source="legacy_slot", condition=path)
                        elif prior := aliases.role_at_slot(slot, path):
                            prior_role, prior_guard = prior
                            record_texture_assignment(
                                info, prior_role, value, cond_stack, source="semantic",
                                condition=prior_guard)
                if slot == EFFECTS_MASK_SLOT:
                    # A new mask binding must meet its own consumer call; earlier calls
                    # survive only on the paths this write does not run on.
                    info["_mask_calls"][:] = calls_after_write(
                        info["_mask_calls"], path_conditions(combined))
                    info["_mask_write"] = (phase, _branch_scope(cond_stack))
                if trace and resource.casefold() in alias_names:
                    trace.enabled = True
                offset = trace.add("write", unless_null) if trace else None
                null = resource.lower() == "null"
                # Null writes need only the distinct hints in this slot's live history.
                roles = slot_roles.setdefault(slot, set())
                if (not conditions and not cond_stack and not null
                        and not (trace and trace.enabled)):
                    history.clear()
                    roles.clear()
                info["_slot_order"] += 1
                history.append({"resource": None if null else resource,
                                "order": info["_slot_order"],
                                "conditions": conditions, "offset": offset})
                structural_role = structural_slot_roles.get(slot)
                role = structural_role or scope_legacy_resource_roles.get(
                    "" if null else resource.casefold())
                if role:
                    roles.add(role)
                if not null:
                    # Manual candidates retain every authored branch, independent
                    # of the effective slot snapshot and semantic role bindings.
                    info["referenced_textures"].setdefault(
                        resource.casefold(), resource)
                    if role and _semantic_texture_role(resource) is None:
                        record_texture_assignment(
                            info, role, resource, cond_stack,
                            source=("slot" if structural_role
                                    else "legacy_slot"))
                elif len(roles) == 1:
                    record_texture_assignment(
                        info, next(iter(roles)), "null", cond_stack,
                        source="slot" if structural_role else "legacy_slot")
            target = _filter_slot_target(line, sections, section_lookup)
            if target:
                name, resource, selector, role = target
                null = resource.lower() == "null"
                combined = stack_condition(cond_stack)
                conditions = normalize_dnf(
                    combined, tracked_vars, var_prefix, qualified_vars)
                history = info["_filter_texture_history"]
                if not conditions and not cond_stack and not null:
                    # A later equal match replaces an earlier one at runtime.
                    history[:] = [item for item in history
                                  if item["filter"] != name]
                info["_slot_order"] += 1
                history.append({
                    "order": info["_slot_order"],
                    "filter": name, "selector": selector,
                    "resource": None if null else resource,
                    "conditions": conditions})
                if not null:
                    info["referenced_textures"].setdefault(
                        resource.casefold(), resource)
                if role and (null or _semantic_texture_role(resource) is None):
                    record_texture_assignment(
                        info, role, "null" if null else resource, cond_stack,
                        source="legacy_slot")
            match = re.match(
                r"cs-t(\d+)\s*=\s*(?:(?:ref|copy)\s+)?(\S+)",
                line, re.I)
            if match:
                slot = int(match.group(1))
                resource = match.group(2)
                info["_cur_compute_resources"][slot] = (
                    None if resource.lower() == "null" else resource)
            match = re.match(r"vb(\d+)\s*=\s*(?:ref\s+)?(\S+)", line, re.I)
            if match:
                slot = int(match.group(1))
                resource = match.group(2)
                value = None if resource.lower() == "null" else resource
                if cond_stack:
                    info["vertex_bindings_conditional"] = True
                combined = DNF_TRUE
                # Project each level separately so an untracked runtime branch
                # cannot erase surrounding variable guards from the history.
                for frame in cond_stack:
                    current = normalize_dnf(
                        frame["cur"], vertex_vars, qualified_vars=qualified_vars)
                    if current:
                        combined = dnf_and(combined, current)
                info["vertex_binding_history"].append({
                    "slot": slot, "resource": value,
                    "conditions": normalize_dnf(
                        combined, vertex_vars, var_prefix, qualified_vars),
                })
                if slot == 0 and value and animation_vars:
                    # Command lists often put the animated vb0 assignment in
                    # an ``elif DRAW_TYPE`` branch.  Unknown runtime branch
                    # expressions are represented as a false DNF by the
                    # conservative parser, which would otherwise erase the
                    # known ``$swapvar == N`` frame condition.  Keep only
                    # tracked clauses for this metadata and treat an
                    # untracked branch as unconstrained.
                    combined = DNF_TRUE
                    for frame in cond_stack:
                        current = normalize_dnf(
                            frame["cur"], tracked_vars,
                            qualified_vars=qualified_vars)
                        if current:
                            combined = dnf_and(combined, current)
                    conditions = normalize_dnf(
                        combined, tracked_vars, var_prefix, qualified_vars)
                    public_animation_vars = {
                        f"{var_prefix or ''}{item}"
                        for item in animation_vars
                    }
                    conditions, animation_conditions = \
                        _split_animation_conditions(
                            conditions, public_animation_vars)
                    if animation_conditions:
                        binding = {
                            "slot": slot,
                            "resource": value,
                            "conditions": conditions,
                            "animation_conditions": animation_conditions,
                            "source": line_source(raw),
                            "stream_offset": info.get("_so_total"),
                        }
                        info["animation_vertex_bindings"].append(binding)
                        if binding["stream_offset"] is not None:
                            info.setdefault("_so_pending", []).append({
                                "binding": binding,
                                "scope": _branch_scope(cond_stack)})
                if slot <= 2 and value and not info[f"vb{slot}"]:
                    info[f"vb{slot}"] = value
                info["_cur_vertex_resources"][slot] = value
            match = re.match(r"ib\s*=\s*(?:ref\s+)?(\S+)", line, re.I)
            if match:
                if not info["ib"]:
                    info["ib"] = match.group(1)
                info["_cur_ib"] = match.group(1)
                info["_cur_ib_scope"] = (phase, _branch_scope(cond_stack))
                combined = stack_condition(cond_stack)
                info["index_binding_history"].append({
                    "resource": match.group(1),
                    "phase": phase, "conditional": bool(cond_stack),
                    "conditions": normalize_dnf(
                        combined, vertex_vars, var_prefix, qualified_vars),
                })
            match = re.fullmatch(r"drawindexed\s*=\s*(.*)", line, re.I)
            if match:
                automatic = match[1].strip().casefold() == "auto"
                record_draw(
                    info, (None, 0, 0) if automatic else
                    resolve_drawindexed(match[1], draw_constants),
                    automatic, raw, cond_stack, phase,
                    DrawOccurrence(section_name, current_draw, execution_path))
            semantic = semantic_texture_assignment_re().match(line)
            if semantic and not alias_write:
                role = _semantic_texture_role(semantic.group(1))
                if role:
                    record_texture_assignment(
                        info, role, semantic.group(2), cond_stack,
                        source="semantic")
            run_match = re.match(r"run\s*=\s*(\S+)", line, re.I)
            builtin = run_match and line.split("=", 1)[1].strip().casefold()
            if builtin in TEXTURE_SNAPSHOT_BUILTINS:
                if trace:
                    trace.add(builtin)
                # XXMI built-ins that only save/restore ps-t bindings. A restore
                # drops earlier Filter bindings for the draws that follow; a
                # conditional restore drops them too (falls back, never invents).
                if builtin == "restoreinitialtextures":
                    info["_filter_texture_history"].clear()
            elif run_match:
                target_name = _run_target_name(line, section_lookup)
                if target_name in references:
                    target_name = resolve_reference(target_name, cond_stack)
                    if target_name is None:
                        continue
                external = (line.split("=", 1)[1].strip().replace("/", "\\").casefold()
                            if target_name is None else None)
                if external == r"customshader\wwmiv1\blendremapper":
                    scanned.has_blend_dispatch = True
                pending = info["_helper_args"]
                if shapes and external and external.startswith("customshader"):
                    shapes.dispatch(external)
                if (target_name is None and is_external_library_call(external)
                        and external not in texture_check_sections()
                        and info["_slot_texture_history"].get(EFFECTS_MASK_SLOT)):
                    # A library that may consume the mask slot ran here; the
                    # draw it issues below is covered by the same call.
                    combined = stack_condition(cond_stack)
                    info["_mask_calls"].append((
                        phase, _branch_scope(cond_stack),
                        call_conditions(combined, bool(cond_stack), all(
                            frame.get("traceable") for frame in cond_stack))))
                if pending and target_name is None and external not in texture_check_sections():
                    # An unparsed library call consumes the variables the mod
                    # just wrote and may draw from them; see helper_draws.
                    consumed, arguments = helper_draw_arguments(
                        pending, values.values)
                    values.discard(consumed)
                    pending.clear()
                    if arguments:
                        record_draw(
                            info, arguments, False, raw, cond_stack, phase,
                            DrawOccurrence(section_name, None, execution_path
                                           + ((section_name, current_run),)))
                    elif arguments is None:
                        info["unresolved_draws"] = True
                if target_name is None or target_name in visiting:
                    # A recursive or unscanned call may write any variable.
                    values.forget()
                if target_name and target_name not in visiting:
                    visiting.add(target_name)
                    for target_phase in run_target_phases(
                            command, target_name, phase):
                        scan(info, list(cond_stack), visiting,
                             target_name, target_phase,
                             execution_path + ((section_name, current_run),))
                    visiting.discard(target_name)
                elif target_name is None:
                    external_checks = texture_check_sections()
                    if external in external_checks:
                        if command.phase is not None or phase == "pre":
                            record_texture_checks(
                                info, external_checks[external], cond_stack)
                    elif external.startswith(("commandlist", "customshader",
                                              "builtincommandlist", "builtincustomshader")):
                        # Unknown runtime helpers may perform checks outside the
                        # parsed INI. Do not turn their absence into exclusion.
                        info["_texture_checks_unknown"] = True

    scanned = _ScannedSections(texture_override_index=texture_override_index)
    for name, lines in sections.items():
        name_low = name.lower()
        if not (name_low.startswith("textureoverride")
                or name_low.startswith("commandlist")):
            continue
        scope_legacy_resource_roles = _collect_legacy_scope_roles(
            sections, name, section_lookup)
        slot_roles = {}
        info = {
            "vb0": None, "vb1": None, "vb2": None, "ib": None,
            "draws": [], "diffuse": None, "diffuse_pool": [], "src": None,
            "drawindexed_auto": False, "_cur_diffuse_variants": [],
            "auto_sources": [], "_helper_args": [],
            "auto_draws": [], "auto_guards": [], "_mask_calls": [],
            "_mask_write": None,
            "_diffuse_chain_key": None, "_diffuse_history": [],
            "_aux_maps": {}, "_texture_provenance": {},
            "_resource_aliases": ResourceAliases() if aliases_used else None,
            "_cur_vertex_resources": {},
            "_slot_texture_history": {},
            "_slot_order": 0,
            "_filter_texture_history": [],
            "referenced_textures": {},
            "animation_vertex_bindings": [],
            "vertex_bindings_conditional": False,
            "vertex_binding_history": [],
            "index_binding_history": [],
            "_cur_compute_resources": {},
            "_geometry_hash": None, "_match_first_index": None,
            "_match_index_count": None,
            "_cur_skinning_bone_offset": 0,
            "_texture_checks": [], "_texture_checks_seen": False,
            "_texture_checks_unknown": False,
            "_path_values": PathValues(
                {*tracked_vars, *(qualified_vars or {})}),
        }
        trace = TextureTrace(inputs) if inputs else None
        shapes = ShapePositions(scanned.shape_position_copies) if has_applier else None
        mask_consumed = False
        for phase in ("pre", "post"):
            references = {}
            info["_helper_args"].clear()
            info["_so_total"] = 0
            info["_so_pending"] = []
            info["_mask_calls"].clear()
            info["_mask_write"] = None
            scan(info, [], {name}, name, phase)
            # The section's end state (a component whose draw an owner issues)
            # keeps the mask only if a library call follows the latest bind.
            mask_consumed = mask_consumed or (
                info["_mask_write"] is not None
                and call_dominates(info["_mask_calls"], *info["_mask_write"]))
        info["mask_history_at_end"] = (
            list(info["_slot_texture_history"].get(EFFECTS_MASK_SLOT, ()))
            if mask_consumed else [])
        info.pop("_helper_args", None)
        info.pop("_mask_calls", None)
        info.pop("_mask_write", None)
        info.pop("_cur_ib", None)
        info.pop("_cur_blend_opacity", None)
        info.pop("_cur_ib_scope", None)
        info.pop("_join_cache", None)
        info.pop("_so_total", None)
        info.pop("_so_pending", None)
        info.pop("_path_values", None)
        info["diffuse_variants_at_end"] = _effective_role_assignments(
            info.get("_cur_diffuse_variants") or [])
        info["diffuse_history_at_end"] = _effective_role_assignments(
            info.get("_diffuse_history") or [])
        info["aux_maps_at_end"] = aux_snapshot(info)
        info["texture_provenance_at_end"] = texture_provenance_snapshot(info)
        info["geometry_match_at_end"] = geometry_match(info)
        info["vertex_resources_at_end"] = dict(
            info.get("_cur_vertex_resources") or {})
        info.pop("_cur_vertex_resources", None)
        info["slot_textures_at_end"] = slot_snapshot(info)
        info["texture_checks_at_end"] = texture_check_snapshot(info)
        for key in (
                "_cur_diffuse_variants",
                "_diffuse_chain_key", "_diffuse_last_cond",
                "_diffuse_history", "_aux_maps", "_texture_provenance"):
            info.pop(key, None)
        scanned[name] = info
    # Only a supported check reached from an authored draw scope establishes
    # explicit execution. Unused helpers cannot disable implicit-only mods.
    explicit_checks = any(
        name.casefold().startswith("textureoverride")
        and (info["draws"] or info["auto_draws"])
        and info["_texture_checks_seen"] for name, info in scanned.items())
    # Shader-scoped checks cannot be associated with a geometry draw without
    # live shader identity. Preserve implicit compatibility for those INIs.
    shader_checks = any(
        re.fullmatch(r"checktextureoverride\s*=\s*ps-t\d+", command.text, re.I)
        or (re.match(r"run\s*=", command.text, re.I)
            and _run_target_name(command.text, section_lookup) is None)
        for name in sections if name.casefold().startswith(("shaderoverride", "shaderregex"))
        for target in _reachable_execution_sections(sections, name, section_lookup)
        for command in commands[target])
    if not explicit_checks or shader_checks:
        for info in scanned.values():
            info["texture_checks_at_end"] = None
            for draw in [*info["draws"], *info["auto_draws"]]:
                draw.texture_checks = None
    global_compute_candidates = {}
    for name, info in scanned.items():
        if not name.lower().startswith("commandlist"):
            continue
        for slot, resource in (info.get("_cur_compute_resources") or {}).items():
            if resource is None:
                continue
            global_compute_candidates.setdefault(slot, set()).add(resource)
    scanned.global_compute_resources = {
        slot: next(iter(candidates))
        for slot, candidates in global_compute_candidates.items()
        if len(candidates) == 1
    }
    return scanned


__all__ = [
    "gating_var_names", "_scan_sections_for_draws",
    "_reachable_execution_sections",
]
