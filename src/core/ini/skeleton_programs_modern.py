"""Adapters for merge-status and paired blend/skeleton proxy skeleton programs."""

import re
from dataclasses import dataclass

from .skeleton_scopes import binding_scope, helper_draws, pose_pass, saved_slots, status_resets

from .skeleton_programs import (
    _API, _assignment, _control, _draw_body, _draw_lists, _local_flag, _match, _neutral_lists, _pixel_line,
    _MERGER, _OFFSET, _COUNT, skeleton_pixel_helpers, WwmiSkeletonProof,
)


_BLEND_REMAP = r"customshader\wwmiv1\blendremapper"
_SKELETON_REMAP = r"customshader\wwmiv1\skeletonremapper"
# A literal flag set, including namespaced variables but never the WWMI API.
_FLAG = r"\$(?!\\wwmiv1\\)[\w\\]+ = -?\d+(?:\.\d+)?"
# A literal write to a plain mod variable (no namespace, never the WWMI API).
_LITERAL_FLAG = r"\$\w+ = -?\d+(?:\.\d+)?"
_CHECK = (r"checktextureoverride = (ps-t|vs-cb)"
          r"(?:([0-9]{1,3})|\[ *([0-9]{1,3}) *(?:: *([0-9]{1,3}) *)?\])")


def _safe_check(line):
    match = _match(_CHECK, line)
    if not match:
        return False
    target, slot, start, end = match.groups()
    first = int(slot or start)
    last = int(end) if end else first
    # XXMI ranges include both endpoints. Dynamic slots cannot prove the target.
    return 0 <= first <= last < 128 if target == "ps-t" else 3 <= first <= last <= 4


def _check_helper(commands, plain):
    if plain is None:
        # Explicit pre/post checks run both target phases together. Inspect
        # original commands without relaxing phase rules for other programs.
        return bool(commands) and all(_safe_check(line) for _, line in commands)
    return any(map(_safe_check, plain)) and all(
        _safe_check(line) or _control(line) or _local_flag(line) for line in plain)


@dataclass(frozen=True, slots=True)
class WwmiRemapProof:
    vertex_resource: str
    reverse_resource: str
    forward_resource: str
    no_stride_resource: str
    remap_id: int
    bone_count: int
    compact_count: int
    vertex_count: int
    influence_count: int


def _merge_steps(lines, source=None, done=0):
    """Return the RW targets of the merger runs in a straight-line step list.

    Mesh scale and the CB a merge reads affect pose data only, never palette
    IDs. Older exporters omit the vs-cb3 source, so the second merge rereads
    vs-cb4; that is accepted, while any other command rejects the program.
    """
    target, runs = None, []
    for line in lines:
        cb = _match(r"cs-cb8 = ref (vs-cb[34])", line)
        uav = _match(r"cs-u6 = (resource\w+)", line)
        if cb:
            source = cb[1]
        elif uav:
            target = uav[1]
        elif line == f"run = {_MERGER}":
            if not target or (not runs and not done and source != "vs-cb4") or source is None:
                return None
            runs.append(target)
            target = None
        elif not _match(re.escape(_API) + r"custom_mesh_scale = (?:\d+(?:\.\d+)?|\$\w+)", line):
            return None
    return runs, source


def _merger_program(lines):
    """Return (merge state or None, CB marker or None, RW targets)."""
    if not lines:
        return None
    if not lines[0].startswith("if "):
        steps = _merge_steps(lines)
        return (None, None, tuple(steps[0])) if steps and len(steps[0]) == 2 else None
    state = _match(r"if (\$\w+) == 0", lines[0])
    marker = _match(r"if vs-cb4 == (\d+(?:\.\d+)?)", lines[1]) if len(lines) > 1 else None
    if not state or not marker:
        return None
    s, m = state[1], marker[1]
    try:
        second = lines.index(f"if {s} == 1")
    except ValueError:
        return None
    first_block, second_block = lines[:second], lines[second:]
    if first_block[-3:] != [f"{s} = 1", "endif", "endif"]:
        return None
    if (len(second_block) < 5 or second_block[1] != f"if vs-cb4 == {m} && vs-cb3 == {m}"
            or second_block[-3:] != [f"{s} = 2", "endif", "endif"]):
        return None
    first = _merge_steps(first_block[2:-3])
    if not first or len(first[0]) != 1:
        return None
    rest = _merge_steps(second_block[2:-3], first[1], 1)
    if not rest or len(rest[0]) != 1:
        return None
    return s, m, (first[0][0], rest[0][0])


def _cb_bindings(marker, main, extra):
    return [f"if vs-cb4 == {marker}", f"vs-cb4 = ref {main}", f"if vs-cb3 == {marker}",
            f"vs-cb3 = ref {extra}", "endif", f"elif vs-cb3 == {marker}",
            f"vs-cb3 = ref {main}", "endif"]


def _parse_cb(lines, marker):
    # A custom resource assigned to a pipeline slot is bound with or without "ref".
    lines = [re.sub(r"^(vs-cb[34]) = (resource\w+)$", r"\1 = ref \2", line) for line in lines]
    if len(lines) == 8:
        main = _match(r"vs-cb4 = ref (resource\w+)", lines[1])
        extra = _match(r"vs-cb3 = ref (resource\w+)", lines[3])
        if main and extra and lines == _cb_bindings(marker, main[1], extra[1]):
            return main[1], extra[1]
    if len(lines) == 6:
        extra = _match(r"vs-cb3 = ref (resource\w+)", lines[1])
        main = _match(r"vs-cb4 = ref (resource\w+)", lines[4])
        if main and extra and lines == [f"if vs-cb3 == {marker}", f"vs-cb3 = ref {extra[1]}", "endif",
                                        f"if vs-cb4 == {marker}", f"vs-cb4 = ref {main[1]}", "endif"]:
            return main[1], extra[1]
    return None


def _status_binder(lines, marker, outputs):
    # A literal flag write to a mod variable never changes a binding, so it may
    # appear anywhere in the list; the bindings around it stay exact.
    lines = [line for line in lines or () if line != "vb6 = null" and not _match(_LITERAL_FLAG, line)]
    if not lines:
        return None
    bypass = _match(r"(resource\w+) = ref vb0", lines[0])
    if not bypass or len(lines) < 11 or not _match(r"ib = resource\w+", lines[1]):
        return None
    cursor = 2
    seen = set()
    while cursor < len(lines) and (item := _match(r"vb([0-3]) = resource\w+", lines[cursor])):
        if item[1] in seen:
            return None
        seen.add(item[1])
        cursor += 1
    if "0" not in seen:
        return None
    tail = lines[cursor:]
    if not tail:
        return None
    blend = _match(r"vb4 = (resource\w+)", tail[0])
    if blend and _parse_cb(tail[1:], marker) == outputs:
        return bypass[1], blend[1], None
    proxy = _match(r"if (resource\w+) === null", tail[0])
    if not proxy or "else" not in tail or tail[-1] != "endif":
        return None
    boundary = tail.index("else")
    blend = _match(r"vb4 = (resource\w+)", tail[1])
    remapped = _parse_cb(tail[boundary + 2:-1], marker)
    if (not blend or _parse_cb(tail[2:boundary], marker) != outputs or not remapped
            or tail[boundary + 1] != f"vb4 = ref {proxy[1]}"):
        return None
    return bypass[1], blend[1], (proxy[1], *remapped)


def _block_end(lines, start, allowed=None):
    """Index of the endif closing the block opened at ``start``; with
    ``allowed``, every non-control line inside must satisfy it."""
    depth = 0
    for index in range(start, len(lines)):
        line = lines[index]
        if line.startswith("if "):
            depth += 1
        elif line == "endif":
            depth -= 1
            if not depth:
                return index
        elif allowed and not (_control(line) or allowed(line)):
            return None
    return None


def _pixel_state(line):
    return _pixel_line(line) or bool(_match(_FLAG, line))


def _pixel_run(lines, index):
    """First index at or after ``index`` that is not pixel or flag state."""
    while index < len(lines):
        if lines[index].startswith("if "):
            end = _block_end(lines, index, _pixel_state)
            if end is None:
                return index
            index = end
        elif not _pixel_state(lines[index]):
            return index
        index += 1
    return index


def _frame_gate(lines, index, frame):
    """Parse a frame gate: a local mirroring the toggled frame id that, on change,
    assigns only the component's literal merge constants and literal flags.

    Returns (index after its endif, offset match, count match) or None.
    """
    declared = frame is not None and _match(r"local (\$\w+)", lines[index])
    if not declared or lines[index + 1:index + 3] != [f"if {declared[1]} != {frame}", f"{declared[1]} = {frame}"]:
        return None
    end = _block_end(lines, index + 1)
    if end is None:
        return None
    offset = count = None
    for line in lines[index + 3:end]:
        if (item := _match(re.escape(_OFFSET) + r" = (\d+)", line)) and offset is None:
            offset = item
        elif (item := _match(re.escape(_COUNT) + r" = (\d+)", line)) and count is None:
            count = item
        elif not _match(_FLAG, line):
            return None
    return end + 1, offset, count


def _status_component(lines, merger, state, output, frame=None):
    # 3DMigoto ignores unrecognised bare entries such as a stray "CP3".
    lines = [line for line in lines or () if "=" in line
             or line.split(" ", 1)[0] in {"if", "elif", "else", "endif", "local"}]
    if len(lines) < 12:
        return None
    # Header: the match keys in any order, interleaved with literal flag sets
    # and pixel-only state, which may sit inside toggle conditionals.
    keys, cursor = {}, 0
    while cursor < len(lines):
        line = lines[cursor]
        item = _match(r"(hash) = ([0-9a-f]{8})|(match_first_index|match_index_count) = (\d+)", line)
        if item:
            key = item[1] or item[3]
            if key in keys:
                return None
            keys[key] = item[2] or item[4]
        elif line.startswith("if "):
            end = _block_end(lines, cursor, _pixel_state)
            if end is None:
                break
            cursor = end
        elif not (_match(_FLAG + r"|match_priority = -?\d+", line) or _pixel_line(line)):
            break
        cursor += 1
    if set(keys) != {"hash", "match_first_index", "match_index_count"}:
        return None
    fields = [(None, keys[name]) for name in ("hash", "match_first_index", "match_index_count")]
    # The outer gate is any condition; pixel state may precede the merge guard.
    if cursor >= len(lines) or not lines[cursor].startswith("if "):
        return None
    lines = lines[:cursor + 1] + lines[_pixel_run(lines, cursor + 1):]
    if len(lines) < cursor + 9:
        return None
    offset = count = None
    if state is None:
        # Frame-state form: a per-component local mirrors the toggled frame id.
        local = _match(r"local (\$\w+)", lines[cursor + 1])
        if not local:
            return None
        cursor += 1
        offset = _match(re.escape(_OFFSET) + r" = (\d+)", lines[cursor + 3])
        count = _match(re.escape(_COUNT) + r" = (\d+)", lines[cursor + 4])
        guard = [f"if {local[1]} != {frame}", f"{local[1]} = {frame}"]
        if lines[cursor + 1:cursor + 3] != guard or lines[cursor + 5:cursor + 7] != [f"run = {merger}", "endif"]:
            return None
        merged = cursor + 7
    else:
        # An optional frame gate may supply the merge constants; the status
        # block then only runs the shared merge list.
        gate = _frame_gate(lines, cursor + 1, frame)
        start, offset, count = gate or (cursor + 1, None, None)
        local = _match(r"if (\$\w+) != 2", lines[start]) if start < len(lines) else None
        if not gate:
            offset = _match(re.escape(_OFFSET) + r" = (\d+)", lines[start + 1])
            count = _match(re.escape(_COUNT) + r" = (\d+)", lines[start + 2])
            start += 2
        if not local or lines[start + 1:start + 5] != [f"{state} = {local[1]}", f"run = {merger}",
                                                       f"{local[1]} = {state}", "endif"]:
            return None
        merged = start + 5
    if not offset or not count:
        return None
    row = fields[0][1], int(fields[1][1]), int(fields[2][1]), int(offset[1]), int(count[1])
    if lines[merged:merged + 1] == ["endif"]:
        # Merge-only component: it contributes its bones to the shared skeleton
        # but issues no draw; only pixel state may follow.
        return (row, local[1], None) if _pixel_run(lines, merged + 1) == len(lines) else None
    # Exporters may split one component's draws into consecutive guarded blocks,
    # each binding and cleaning up on its own; only pixel or flag state may sit
    # between and after them, inside and after the gate.
    guard, bodies, close = [f"if {output} !== null", "handling = skip"], [], merged
    while lines[close:close + 2] == guard:
        end = _block_end(lines, close)
        if end is None:
            return None
        bodies.append(lines[close + 2:end])
        close = _pixel_run(lines, end + 1)
    if not bodies or lines[close:close + 1] != ["endif"] or _pixel_run(lines, close + 1) != len(lines):
        return None
    return row, local[1], tuple(bodies)


def _proxy_start(body, proxies, binder):
    # Exporters may emit pixel-texture setup before the proxy triple; it must
    # still be unconditional and precede the shared binder.
    depth = 0
    for index, line in enumerate(body):
        if line == f"run = {binder}":
            return None
        if line.startswith("if "):
            depth += 1
        elif line == "endif":
            depth -= 1
        elif line.startswith(f"{proxies[0]} = "):
            return index if depth == 0 else None
    return None


def _resource_width(lines):
    if not lines or len(lines) != 3 or lines[0] != "type = buffer":
        return None
    fmt = _match(r"format = (?:dxgi_format_)?r(16|32)_uint", lines[1])
    return int(fmt[1]) // 8 if fmt and lines[2].startswith("filename = ") else None


def _default_remap_counts(lines, *, pose=False):
    result, reads = [], 0
    for index, line in enumerate(lines):
        if line.startswith(f"{_API}blend_remap_id = "):
            reads = 0
            result.append(line)
            if index + 1 < len(lines) and not lines[index + 1].startswith(f"{_API}blend_remap_bone_count = "):
                result.append(f"{_API}blend_remap_bone_count = 512")
            continue
        if pose and line.startswith("cs-t38 = "):
            if reads == 1 and not result[-1].startswith(f"{_API}blend_remap_bone_count = "):
                result.append(f"{_API}blend_remap_bone_count = 512")
            reads += 1
        result.append(line)
    return result


def _carry_pose_source(lines):
    # Some exporters omit the extra skeleton's cs-t38 rebind, so the remapper
    # rereads the bound copy. That changes pose data only, never palette IDs.
    result, source = [], None
    for line in lines:
        if line.startswith("cs-t38 = "):
            source = line
        elif (line.startswith("cs-u5 = ") and source and result
              and not result[-1].startswith("cs-t38 = ")):
            result.append(source)
        result.append(line)
    return result


def _remap_program(plain, initializer, remapper, targets, blend, component_proxies, references):
    init = plain.get(initializer)
    remap = plain.get(remapper)
    init = _default_remap_counts(init) if init else init
    remap = _default_remap_counts(_carry_pose_source(remap), pose=True) if remap else remap
    if not init or not remap or len(init) < 17 or len(remap) < 15:
        return None
    once = _match(r"local (\$\w+)", init[0])
    temp_main = _match(r"(resource\w+) = copy " + re.escape(targets[0]), init[2])
    temp_extra = _match(r"(resource\w+) = copy " + re.escape(targets[1]), init[3])
    vertex_var = _match(re.escape(_API) + r"custom_vertex_count = (\$\w+)", init[4])
    influence = _match(re.escape(_API) + r"weights_per_vertex_count = (4|8)", init[5])
    reverse = _match(r"cs-t34 = ref (resource\w+)", init[6])
    vertex = _match(r"cs-t35 = ref (resource\w+)", init[7])
    if not all((once, temp_main, temp_extra, vertex_var, influence, reverse, vertex)):
        return None
    if init[1] != f"if !{once[1]}" or init[-2:] != [f"{once[1]} = 1", "endif"]:
        return None
    vertices = [_match(r"global " + re.escape(vertex_var[1]) + r" = (\d+)", line)
                for line in plain.get("constants", [])]
    vertices = [int(item[1]) for item in vertices if item]
    if len(vertices) != 1 or not 1 <= vertices[0] <= 10_000_000:
        return None
    if any(_assignment(line)[0] == vertex_var[1] for name, lines in plain.items()
           if name != "constants" and lines for line in lines):
        return None
    groups = init[8:-2]
    if len(groups) % 7:
        return None
    prepared = {}
    for start in range(0, len(groups), 7):
        group = groups[start:start + 7]
        remap_id = _match(re.escape(_API) + r"blend_remap_id = (\d+)", group[0])
        count = _match(re.escape(_API) + r"blend_remap_bone_count = (512|1024)", group[1])
        temp = _match(r"(resource\w+) = copy (resource\w+)", group[2])
        output = _match(r"(resource\w+) = copy (resource\w+)", group[5])
        if not all((remap_id, count, temp, output)):
            return None
        if int(remap_id[1]) >= 1024:
            return None
        if (group[3:5] != [f"cs-u4 = ref {temp[1]}", f"run = {_BLEND_REMAP}"]
                or output[2] != temp[1] or group[6] != f"{output[1]} = copy_desc {blend}"
                or output[1] in prepared or plain.get(temp[1]) != [] or plain.get(output[1]) != []):
            return None
        prepared[output[1]] = int(remap_id[1]), int(count[1]), temp[2]
    copies = [_match(r"(resource\w+) = copy " + re.escape(targets[i]), remap[i]) for i in range(2)]
    forward = _match(r"cs-t37 = (resource\w+)", remap[2])
    if not all(copies) or not forward or len(remap[3:]) % 12:
        return None
    if not _resource_width(plain.get(reverse[1])) or not _resource_width(plain.get(forward[1])):
        return None
    results = {}
    for start in range(3, len(remap), 12):
        group = remap[start:start + 12]
        remap_id = _match(re.escape(_API) + r"blend_remap_id = (\d+)", group[0])
        count = _match(re.escape(_API) + r"blend_remap_bone_count = (512|1024)", group[1])
        size = _match(re.escape(_API) + r"vg_count = (\d+)", group[2])
        out_main = _match(r"(resource\w+) = copy " + re.escape(temp_main[1]), group[6])
        out_extra = _match(r"(resource\w+) = copy " + re.escape(temp_extra[1]), group[11])
        if not all((remap_id, count, size, out_main, out_extra)) or not 1 <= int(size[1]) <= 256:
            return None
        sources = (f"cs-t38 = {copies[0][1]}", f"cs-t38 = {copies[1][1]}")
        main_source = group[3] if group[3] in sources else sources[0]
        extra_source = group[8] if group[8] in sources else sources[1]
        expected = [group[0], group[1], group[2], main_source, f"cs-u5 = {temp_main[1]}",
                    f"run = {_SKELETON_REMAP}", group[6], group[1], extra_source,
                    f"cs-u5 = {temp_extra[1]}", f"run = {_SKELETON_REMAP}", group[11]]
        if group != expected or any(plain.get(name) != [] for name in (temp_main[1], temp_extra[1], out_main[1], out_extra[1])):
            return None
        pairs = [values for values in component_proxies.values()
                 if values and values[1:] == (out_main[1], out_extra[1])]
        if not pairs and not any(out_main[1] in line or out_extra[1] in line
                                 for name, lines in references.items() if lines and name not in (initializer, remapper)
                                 for line in lines):
            # Prepared for a component that no longer exists; nothing consumes it.
            continue
        if len(pairs) != 1 or pairs[0][0] not in prepared:
            return None
        key = pairs[0][0]
        identity, bone_count, no_stride = prepared[key]
        if identity != int(remap_id[1]) or bone_count != int(count[1]) or key in results:
            return None
        no_stride_fields = dict(_assignment(line) for line in plain.get(no_stride, []))
        blend_fields = dict(_assignment(line) for line in plain.get(blend, []))
        if (no_stride_fields.get("filename") != blend_fields.get("filename")
                or no_stride_fields.get("format") != blend_fields.get("format")
                or "stride" in no_stride_fields):
            return None
        results[key] = WwmiRemapProof(vertex[1], reverse[1], forward[1], no_stride, identity,
                                     bone_count, int(size[1]), vertices[0], int(influence[1]))
    unused = set(prepared) - set(results)
    if (any(name in line for name in unused for section, lines in references.items()
            if lines and section not in (initializer, remapper) for line in lines)
            or set(results) != {values[0] for values in component_proxies.values() if values}):
        return None
    return results


def _draw_bindings(body, binder, cleanup, proxy, plain):
    """Track direct vb4 substitutions within a verified proxy binding.

    Keep the original control structure for _draw_body. A temporary stream
    must be restored on the same path before a branch boundary or helper.
    """
    projected, bindings = [], []
    active = None
    bound = False
    for line in body:
        if line == f"run = {binder}":
            bound = True
        elif line == f"run = {cleanup}":
            bound = False
        if bound and _match(r"(?:ib|vb[0-3]) = (?:ref )?resource\w+", line):
            continue
        if bound and line == f"vb4 = ref {proxy}" and active:
            active = None
            continue
        if bound and (direct := _match(r"vb4 = (?:ref )?(resource\w+)", line)):
            fields = dict(_assignment(item) for item in plain.get(direct[1]) or ())
            if (active or not fields.get("filename")
                    or fields.get("format") not in ("r8_uint", "dxgi_format_r8_uint")
                    or fields.get("stride") not in ("8", "16")):
                return None
            active = direct[1]
            continue
        if line.startswith("drawindexed = "):
            bindings.append(active)
        elif active and not _pixel_line(line):
            return None
        projected.append(line)
    if active:
        return None
    return projected, bindings


@dataclass(frozen=True)
class _ComponentBindings:
    proxies: tuple | None
    direct: tuple
    helpers: tuple
    streams: frozenset
    nested: frozenset
    scoped: frozenset
    scratch: frozenset
    draw_only: bool


def _component_bindings(bodies, plain, binder, cleanup, checks, shaders, proxies, draw_bindings):
    """Prove the complete binding lifetime before exposing any component evidence."""
    direct_blends, helper_blends = [], {}
    scoped, scratch, bound_streams, bound_helpers = set(), set(), set(), set()
    draw_only = False
    # Cleanup nulls the proxies after every block, so each block must bind
    # the same triple (or none) for the component to keep one palette proof.
    block_values = set()
    for body in bodies:
        if draw_bindings:
            # A single outer guard skips the complete binding lifetime.
            if body and body[0].startswith("if ") and _block_end(body, 0) == len(body) - 1:
                body = body[1:-1]
            pair = saved_slots(body, plain)
            if pair:
                scoped.update(pair)
                scratch.update(_assignment(line)[0] for line in plain[pair[0]])
                body = body[1:-1]
            body = [line for line in body if not (_match(r"[xyzw]\d+ = .+", line) or _safe_check(line))]
        values = None
        start = _proxy_start(body, proxies, binder) if proxies else None
        if start is not None:
            assignments = [_match(re.escape(proxy) + r" = ref (resource\w+)", line)
                           for proxy, line in zip(proxies, body[start:start + 3])]
            if len(assignments) != 3 or not all(assignments):
                return None
            values = tuple(item[1] for item in assignments)
            body = body[:start] + body[start + 3:]
        draw_helpers = shaders
        if draw_bindings:
            scope = binding_scope(body, binder, cleanup, plain)
            if scope:
                body, streams, helpers, saved, nested = scope
                bound_streams.update(streams)
                bound_helpers.update(nested)
                scoped.update(helpers)
                scratch.update(saved)
        if draw_bindings and values:
            if (len(body) >= 2 and body[-1] == f"run = {cleanup}"
                    and body[-2].startswith("run = commandlist")):
                helper = body[-2][6:]
                extra = helper_draws(helper, plain)
                if extra:
                    streams, bindings = extra
                    helper_blends[helper] = streams
                    scoped.update(bindings)
                    scoped.add(helper)
                    draw_helpers = shaders | {helper}
            result = _draw_bindings(body, binder, cleanup, proxies[0], plain)
            if result is None:
                return None
            projected, bindings = result
            direct_blends.extend(bindings)
            draw_only |= projected != body
            body = projected
        if not _draw_body(body, binder, checks, cleanup, draw_helpers):
            return None
        block_values.add(values)
    if len(block_values) != 1:
        return None
    return _ComponentBindings(block_values.pop(), tuple(direct_blends), tuple(helper_blends.items()),
                              frozenset(bound_streams), frozenset(bound_helpers),
                              frozenset(scoped), frozenset(scratch), draw_only)


def modern_merged_layouts(commands, plain, external_neutral=frozenset(), *, draw_bindings=False):
    """Recognize complete current stock programs; leave custom programs unproven."""
    if any(name in commands for name in (_MERGER, _BLEND_REMAP, _SKELETON_REMAP, *skeleton_pixel_helpers())):
        return {}
    mergers = [(name, value) for name, lines in plain.items()
               if name.startswith("commandlist") and (value := _merger_program(lines))]
    if len(mergers) != 1:
        return {}
    merger, (state, marker, targets) = mergers[0]
    if len(set(targets)) != 2:
        return {}
    publications = []
    for name, lines in plain.items():
        if not name.startswith("commandlist") or not lines:
            continue
        tail = lines[-3:] if lines[-1].startswith("run = ") else lines[-2:]
        copies = [_match(r"(resource\w+) = copy " + re.escape(targets[i]), tail[i]) for i in range(min(2, len(tail)))]
        if len(copies) == 2 and all(copies):
            publications.append((name, lines[:-len(tail)], tuple(item[1] for item in copies), tail[2:]))
    if len(publications) != 1:
        return {}
    publication, resets, outputs, remap_call = publications[0]
    if len(set(outputs)) != 2 or set(outputs).intersection(targets):
        return {}
    frame = None
    if len(resets) >= 5:
        toggle = _match(r"if (\$\w+)", resets[-5])
        if toggle and resets[-4:] == [f"{toggle[1]} = 0", "else", f"{toggle[1]} = 1", "endif"]:
            resets, frame = resets[:-5], toggle[1]
    if state is None and (frame is None or resets):
        return {}
    if (None, f"run = {publication}") not in commands.get("present", ()) or any(plain.get(name) != [] for name in outputs):
        return {}
    markers = [marker] if marker else sorted({item[1] for lines in plain.values() if lines for line in lines
                                              if (item := _match(r"if vs-cb[34] == (\d+(?:\.\d+)?)", line))})
    binders = [(name, value, candidate) for candidate in markers for name, lines in plain.items()
               if name.startswith("commandlist") and (value := _status_binder(lines, candidate, outputs))]
    if len(binders) != 1:
        return {}
    binder, (bypass, blend, proxies), marker = binders[0]
    blend_fields = dict(_assignment(line) for line in plain.get(blend) or ())
    if blend_fields.get("type") != "buffer" or not blend_fields.get("filename"):
        return {}
    if proxies and (len(set(proxies)) != 3 or set(proxies).intersection((*outputs, *targets, blend))):
        return {}
    cleanup_body = [f"vb0 = ref {bypass}"]
    if proxies:
        cleanup_body += [f"if {proxies[0]} !== null", *(f"{name} = null" for name in proxies), "endif"]
        if any(plain.get(name) != [] for name in proxies):
            return {}
    cleanups = [name for name, lines in plain.items() if name.startswith("commandlist") and lines
                and [line for line in lines if not _match(_LITERAL_FLAG, line)] == cleanup_body]
    if len(cleanups) != 1:
        return {}
    checks = {name for name, lines in plain.items() if name.startswith("commandlist")
              and _check_helper(commands[name], lines)}
    neutral = _neutral_lists(plain)
    # Sibling pixel/draw lists cannot rebind Blend, skeleton CBs or the VS.
    checks |= neutral | (external_neutral - set(commands))
    marked = [lines for name, lines in plain.items() if name.startswith("textureoverride") and lines
              and f"filter_index = {marker}" in lines]
    if not marked or any(not any(_match(r"hash = [0-9a-f]{8}", line) for line in lines) for lines in marked):
        return {}
    shaders = {name for name in commands if name.startswith("customshader")} | _draw_lists(plain, neutral)
    components, component_proxies, statuses = {}, {}, []
    direct_blends = {}
    helper_blends, scoped, scratch = {}, set(), set()
    bound_streams, bound_helpers = {}, {}
    draw_only = False
    for name, lines in plain.items():
        if not name.startswith("textureoverride") or not lines or not any(_OFFSET in line or _COUNT in line for line in lines):
            continue
        parsed = _status_component(lines, merger, state, outputs[0], frame)
        if not parsed:
            return {}
        row, status, bodies = parsed
        components[name], component_proxies[name] = row, None
        statuses.append(status)
        if bodies is None:
            continue
        proof = _component_bindings(bodies, plain, binder, cleanups[0], checks, shaders, proxies, draw_bindings)
        if proof is None:
            return {}
        component_proxies[name] = proof.proxies
        direct_blends[name] = proof.direct
        helper_blends[name] = dict(proof.helpers)
        bound_streams[name], bound_helpers[name] = proof.streams, proof.nested
        scoped.update(proof.scoped)
        scratch.update(proof.scratch)
        draw_only |= proof.draw_only
    expected_resets = [f"{status} = 0" for status in statuses] if state else []
    resets, frame_flags = status_resets(resets, statuses)
    if state:
        resets = [line for line in resets if not (
            (capture := _match(r"(\$\w+) = (\$\w+)", line))
            and capture[1] not in (*statuses, state) and capture[2] in statuses)]
    if not components or len(statuses) != len(set(statuses)) or resets != expected_resets:
        return {}
    if len({row[0] for row in components.values()}) != 1:
        return {}
    layout = tuple(sorted(components.values(), key=lambda row: row[3]))
    cursor = 0
    for _hash, _first, count, offset, size in layout:
        if count < 3 or count % 3 or offset != cursor or not 1 <= size <= 256:
            return {}
        cursor += size
    if cursor > 1024 or len({row[1:3] for row in layout}) != len(layout):
        return {}
    # The merger drops writes past the RW buffer, and native u8 Blend indices can
    # only reach the first 256 merged bones. The buffer must cover every bone a
    # palette ID can address, not the whole layout.
    addressable = min(cursor, 1024 if proxies else 256)
    for target in targets:
        lines = plain.get(target)
        array = _match(r"array = (768|1536|3072)", lines[2]) if lines and len(lines) == 3 else None
        if (not array or lines[:2] != ["type = rwbuffer", "format = r32g32b32a32_float"]
                or int(array[1]) < addressable * 3):
            return {}
    if proxies:
        assigned = {_assignment(line)[0] for lines in plain.values() if lines for line in lines}
        for name, values in component_proxies.items():
            # A ref to undeclared or never-filled resources leaves the proxy
            # null, so that component keeps the native Blend and merged skeleton.
            if values and all(plain.get(value) in (None, []) and value not in assigned for value in values):
                component_proxies[name] = None
    local_streams = {item for items in direct_blends.values() for item in items if item}
    local_streams.update(stream for choices in bound_streams.values() for stream in choices)
    local_streams.update(item for groups in helper_blends.values() for streams in groups.values()
                         for item in streams)
    remaps, allowed = {}, {merger, publication, binder, cleanups[0], *components}
    if proxies:
        if len(remap_call) != 1:
            return {}
        remapper = _assignment(remap_call[0])[1]
        initializers = [name for name, lines in plain.items() if name.startswith("commandlist") and lines
                        and f"run = {_BLEND_REMAP}" in lines]
        if len(initializers) != 1 or (None, f"run = {initializers[0]}") not in commands.get("present", ()):
            return {}
        references = {name: [line for _phase, line in lines] for name, lines in commands.items()}
        if draw_bindings:
            guarded = {*targets, *outputs, *proxies, blend, *local_streams, *scratch}
            guarded.update(re.findall(r"resource\w+", " ".join(plain[initializers[0]])))
            plain = dict(plain)
            plain[remapper] = pose_pass(plain.get(remapper), commands, guarded, _SKELETON_REMAP)
        remaps = _remap_program(plain, initializers[0], remapper, targets, blend, component_proxies, references)
        if remaps is None:
            return {}
        allowed.update((initializers[0], remapper))
    elif remap_call or any(component_proxies.values()):
        return {}
    protected = set(targets) | set(outputs) | {blend} | set(proxies or ())
    if local_streams:
        for lines in commands.values():
            for _phase, line in lines:
                key, value = _assignment(line)
                if key in local_streams or (key and key.startswith("cs-u") and
                                            value.removeprefix("ref ") in local_streams):
                    return {}
    if proxies:
        protected.update(resource for name in (initializers[0], remapper)
                         for line in plain[name] for resource in re.findall(r"resource\w+", line))
    if scratch & protected:
        return {}
    for name, lines in commands.items():
        if scratch and name not in scoped and any(_assignment(line)[0] in scratch for _, line in lines):
            return {}
        if name in scoped and any(protected.intersection(re.findall(r"resource\w+", line))
                                  for _, line in lines):
            return {}
        if name in allowed or name in scoped or name.startswith("resource"):
            continue
        for _phase, line in lines:
            if line.startswith(("if ", "elif ", "else if ")):
                continue
            key, value = _assignment(line)
            if (draw_bindings and remaps and name.startswith("textureoverride")
                    and key in {"vs-cb3", "vs-cb4"}
                    and _match(r"ref resource\w+", value)
                    and value[4:] not in protected
                    and any(_match(r"hash = [0-9a-f]{8}", item) and item[7:] != layout[0][0]
                            for item in plain.get(name) or ())):
                draw_only = True
                continue
            if (key in {_OFFSET, _COUNT, "vs-cb3", "vs-cb4", "vb4"}
                    or protected.intersection(re.findall(r"resource[\w.\-\\]+", line))
                    or (key == "run" and value in {merger, binder, _MERGER, _BLEND_REMAP, _SKELETON_REMAP})):
                return {}
    helpers = frozenset(shaders)
    return {name: WwmiSkeletonProof(blend, layout, remaps.get(values[0]) if values else None,
                                    helpers.union(helper_blends.get(name, ()), bound_helpers.get(name, ())), draw_only,
                                    tuple(direct_blends.get(name, ())), tuple(helper_blends.get(name, {}).items()),
                                    frozenset(bound_streams.get(name, ())), frame_flags, merger,
                                    remapper if proxies else None, state)
            for name, values in component_proxies.items()}
