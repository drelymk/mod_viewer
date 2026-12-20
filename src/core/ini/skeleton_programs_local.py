"""Palette evidence for mod-local WWMI remappers with a recognized shader body."""

import re
from dataclasses import dataclass
from functools import lru_cache

from .command_phases import parse_command_line
from .skeleton_programs import _API, _PIXEL_RUNS, _assignment, _commands, _without_pixel_state
from .skeleton_programs_modern import _merger_program, _status_binder, _status_component
from .wwmi_kernels import direct_gather, direct_merge, recognize_kernel

_RESOURCE = r"resource[\w.\\-]+"


def _kernel(section, shader_reader, kind, required, parameters):
    lines = section or ()
    raw = [line for phase, line in lines if phase != "post"]
    source = [value for key, value in map(_assignment, raw) if key == "cs" and value != "null"]
    if len(source) != 1 or [line for line in raw if line in required] != required:
        return False
    if any(phase == "post" and not re.fullmatch(r"[xyzw]\d+ = \$\w+", line) for phase, line in lines):
        return False
    if "cs = " + source[0] not in raw[:raw.index(required[-2])]:
        return False
    for line in raw:
        key, value = _assignment(line)
        if key == "cs" and value == "null":
            return False
        if key and key.startswith(("cs-u", "cs-t", _API)) and line not in required:
            return False
        if key in parameters and line not in required:
            return False
        if line.startswith(("if ", "elif ", "else", "run = ")):
            return False
    return shader_reader(source[0], kind)


@dataclass(frozen=True, slots=True)
class LocalPalette:
    layout: tuple
    binder: str | None
    base: str | None
    proxy: str | None
    forward: str | None
    row: int
    count: int
    stride: int
    generated: tuple | None
    written_resources: frozenset = frozenset()


def _references(lines):
    for line in lines:
        name, value = _assignment(line)
        if name and value:
            yield name, value


def _resource_writers(commands):
    """Index explicit writes and potential UAV writes through resource references."""
    writers, references, uavs = {}, {}, []
    for name, lines in commands.items():
        for _, line in lines:
            key, value = _assignment(line)
            if not key or not value:
                continue
            if key.startswith("resource"):
                writers.setdefault(key, set()).add(name)
                if match := re.fullmatch(rf"ref(?:erence)? ({_RESOURCE})", value):
                    references.setdefault(key, set()).add(match[1])
            elif key.startswith(("cs-u", "ps-u")):
                if match := re.fullmatch(rf"(?:ref(?:erence)? )?({_RESOURCE})", value):
                    uavs.append((name, match[1]))
    seen = set()
    while uavs:
        site, target = uavs.pop()
        if (site, target) not in seen:
            seen.add((site, target))
            writers.setdefault(target, set()).add(site)
            uavs.extend((site, source) for source in references.get(target, ()))
    return writers


def _unique_calls(commands, callers):
    """Every publisher and merge must run only at its verified call sites."""
    remaining = {target: set(sites) for target, sites in callers.items()}
    for name, lines in commands.items():
        for phase, line in lines:
            key, target = _assignment(line)
            if key == "run" and target in remaining:
                if phase == "post" or name not in remaining[target]:
                    return False
                remaining[target].remove(name)
    return not any(remaining.values())


def _published_palettes(lines, targets, commands, shader_reader):
    """Resolve the exact forward-map row published for each skeleton resource."""
    state = {}
    outputs = {}
    pending = {}
    for line in lines:
        key, value = _assignment(line)
        if not key or not value or line.startswith(("if ", "elif ", "else")):
            return {}
        copy = re.fullmatch(rf"copy ({_RESOURCE})", value)
        if copy:
            state.pop(key, None)
            outputs.pop(key, None)
            if copy[1] in targets:
                state[key] = targets.index(copy[1])
            elif copy[1] in pending:
                outputs[key] = pending[copy[1]]
            pending.pop(key, None)
            continue
        if key != "run":
            outputs.pop(key, None)
            pending.pop(key, None)
            state[key] = value
            continue
        kernel = _kernel(commands.get(value), shader_reader, "pose", [
                f"w1 = {_API}vg_count", f"x2 = {_API}blend_remap_id",
                f"dispatch = {_API}vg_count/64+1, 1, 1", "cs-u5 = null"],
                {"w1", "x2", "dispatch", "cs-t37", "cs-t38", "cs-u5"})
        if not kernel:
            return {}
        row, count = state.get(_API + "blend_remap_id", ""), state.get(_API + "vg_count", "")
        forward, target = state.get("cs-t37", ""), state.get("cs-u5", "")
        source = state.get(state.get("cs-t38"))
        if not row.isdecimal() or not count.isdecimal() or source not in (0, 1):
            return {}
        if not all(re.fullmatch(_RESOURCE, name) for name in (forward, target)) or target in targets:
            return {}
        if len(row) > 4 or int(row) >= 1024 or len(count) > 3 or not 1 <= int(count) <= 256:
            return {}
        row = int(row)
        pending.pop(target, None)
        outputs.pop(target, None)
        state.pop(target, None)
        state.pop("cs-u5", None)
        if row not in kernel.skipped:
            pending[target] = (None if row in kernel.identity else forward, row, int(count), kernel.stride, source)
    return outputs


def _generated_blends(commands, plain, blend, shader_reader, present, writers):
    """Find generated Blend buffers with a matching descriptor and VertexVG input."""
    result = {}
    for name, lines in plain.items():
        if name not in present or not lines or not name.startswith("commandlist"):
            continue
        text = "\n".join(lines)
        for match in re.finditer(
            rf"(?m)^{re.escape(_API)}blend_remap_id = (\d+)\n"
            rf"(?:{re.escape(_API)}blend_remap_bone_count = (?:512|1024)\n)?"
            rf"({_RESOURCE}) = copy ({_RESOURCE})\ncs-u4 = ref \2\n"
            rf"run = (\w+)\n({_RESOURCE}) = copy \2\n\5 = copy_desc {re.escape(blend)}$",
            text,
        ):
            row, _scratch, input_blend, shader, output = match.groups()
            kernel = _kernel(commands.get(shader), shader_reader, "blend", [
                    f"y0 = {_API}custom_vertex_count", f"x2 = {_API}blend_remap_id",
                    f"y2 = {_API}weights_per_vertex_count",
                    f"dispatch = {_API}custom_vertex_count/64+1, 1, 1", "cs-u4 = null"],
                    {"y0", "x2", "y2", "dispatch", "cs-t34", "cs-t35", "cs-u4"})
            if not kernel:
                continue
            prefix = dict(_references(text[:match.start()].splitlines()))
            reverse = prefix.get("cs-t34", "").removeprefix("ref ")
            vertex = prefix.get("cs-t35", "").removeprefix("ref ")
            count = prefix.get(_API + "weights_per_vertex_count")
            variable = prefix.get(_API + "custom_vertex_count")
            vertices = dict(_references(plain.get("constants") or ())).get(f"global {variable}", "")
            if (len(row) <= 4 and count in ("4", "8") and len(vertices) <= 8 and vertices.isdecimal()
                    and 1 <= int(vertices) <= 10_000_000
                    and all(re.fullmatch(_RESOURCE, item) for item in (reverse, vertex))
                    and sum(_assignment(line)[0] == output for line in lines) == 2
                    and writers.get(output) == {name}
                    and not any(resource in writers for resource in (input_blend, reverse, vertex))):
                result[output] = (int(row), input_blend, reverse, vertex, int(count), int(vertices), kernel.stride)
    return result


def _proxy_binding(body, binder, proxies):
    """One shared bind precedes its draws. The proxy triple can be guarded."""
    run = f"run = {binder}"
    if body.count(run) != 1:
        return None
    index = body.index(run)
    prefix = body[:index]
    if sum(line.startswith("if ") for line in prefix) != prefix.count("endif"):
        return None
    writes = [(i, key, value) for i, line in enumerate(body)
              for key, value in [_assignment(line)] if key in proxies]
    if not writes:
        return None, None, None, False
    positions, keys, refs = zip(*writes)
    if (keys != proxies or positions != tuple(range(positions[0], positions[0] + 3))
            or positions[-1] >= index or any(not re.fullmatch(rf"ref {_RESOURCE}", ref) for ref in refs)):
        return None
    # Allow one ordinary if around the contiguous proxy triple before binding.
    prefix = body[:positions[0]]
    depth = sum(line.startswith("if ") for line in prefix) - prefix.count("endif")
    if depth not in (0, 1) or (depth and body[positions[-1] + 1] != "endif"):
        return None
    return *(ref[4:] for ref in refs), bool(depth)


def _preserves_draw_palette(body, binder, commands):
    """Every draw needs the shared binder after any other pose-slot write."""
    def execute(lines, bound, visiting, *, indexed=True):
        branches = []
        for line in lines:
            if line.startswith("if "):
                branches.append((bound, set(), False))
            elif line.startswith(("elif ", "else if ")) or line == "else":
                entry, outputs, _else = branches.pop()
                outputs.update(bound)
                branches.append((entry, outputs, line == "else"))
                bound = entry
            elif line == "endif":
                entry, outputs, has_else = branches.pop()
                bound = bound | outputs | (set() if has_else else entry)
            elif line == f"run = {binder}":
                bound = {True}
            elif (line.startswith("run = ") and line not in _PIXEL_RUNS
                  and line != "run = builtincommandlistunbindallrendertargets"):
                target = line[6:]
                if target not in commands or target in visiting:
                    return None
                pre = [rule for phase, rule in commands[target] if phase != "post"]
                post = [rule for phase, rule in commands[target] if phase == "post"]
                replaces_vertex_shader = target.startswith("customshader") and any(
                    rule.startswith("vs = ") for rule in pre)
                bound = execute([*pre, *post], bound, visiting | {target},
                                indexed=indexed and not replaces_vertex_shader)
                if bound is None:
                    return None
            elif line.startswith(("vs-cb3 = ", "vs-cb4 = ")):
                bound = {False}
            elif line.startswith("drawindexed = ") and (not indexed or bound != {True}):
                return None
        return bound if not branches else None

    try:
        return execute(body, {False}, set()) is not None
    except (IndexError, RecursionError):
        return False


def _direct_merger(lines, commands, read):
    if not lines or len(lines) != 12:
        return None
    first = re.fullmatch(r"if (\$\w+) == 0 && vs-cb4 == (\d+(?:\.\d+)?)", lines[0])
    if not first:
        return None
    state, marker = first.groups()
    targets = []
    for i, cb in enumerate(("vs-cb4", "vs-cb3")):
        guard, source, dest, run, status, end = lines[i * 6:i * 6 + 6]
        expected = f"if {state} == {i} && vs-cb4 == {marker}" + (f" && vs-cb3 == {marker}" if i else "")
        target = re.fullmatch(rf"cs-u6 = ({_RESOURCE})", dest)
        if (guard != expected or source != f"cs-cb8 = ref {cb}" or not target or run != lines[3]
                or not run.startswith("run = customshader") or status != f"{state} = {i+1}" or end != "endif"):
            return None
        targets.append(target[1])
    if not _kernel(commands.get(lines[3][6:]), read, "merge", [
            f"z1 = {_API}vg_offset", f"w1 = {_API}vg_count",
            f"dispatch = {_API}vg_count/64+1, 1, 1", "cs-u6 = null"], {"z1", "w1", "dispatch", "cs-cb8"}):
        return None
    return state, marker, targets


def _matrix_buffer(lines, count):
    return (lines and len(lines) == 3 and lines[0] in ("type = buffer", "type = rwbuffer")
            and lines[1] == "format = r32g32b32a32_float"
            and (size := re.fullmatch(r"array = (768|1536|3072)", lines[2])) and int(size[1]) >= 3 * count)


def _gather_pairs(lines, outputs, commands, plain, read, writers, publisher):
    """Pair the current and previous pose dispatches by their exact inputs."""
    if not lines or len(lines) % 10:
        return {}
    pairs, used = {}, set(outputs)
    for start in range(0, len(lines), 10):
        published = []
        first = None
        for i, merged in enumerate(outputs):
            offset = start + 5 * i
            table, source, target, run, copy = map(_assignment, lines[offset:offset + 5])
            if (table[0] != "cs-t37" or source != ("cs-t38", merged) or target[0] != "cs-u5"
                    or run[0] != "run" or not (run[1] or "").startswith("customshader") or copy[1] != f"copy {target[1]}"
                    or not all(re.fullmatch(_RESOURCE, item or "") for item in (table[1], target[1], copy[0]))
                    or table[1] in writers or target[1] in used or copy[0] in used or target[1] == copy[0]
                    or any(writers.get(key) != {publisher} for key in (target[1], copy[0]))
                    or not _matrix_buffer(plain.get(target[1]), 256)
                    or not _kernel(commands.get(run[1]), read, "gather",
                                   ["dispatch = 4, 1, 1", "cs-u5 = null"], {"dispatch"})):
                return {}
            if first is not None and (table, run) != first:
                return {}
            first = table, run
            used.update((target[1], copy[0]))
            published.append(copy[0])
        pairs[tuple(published)] = table[1]
    return pairs


def _direct_palettes(commands, plain, writers, present, read):
    """Find same-INI native merges with one compact palette per draw binding."""
    result = {}
    written = frozenset(writers)
    for merger, lines in plain.items():
        if not merger.startswith("commandlist") or not (program := _direct_merger(lines, commands, read)):
            continue
        state, marker, targets = program
        if not any(name.startswith("textureoverride") and body and f"filter_index = {marker}" in body
                   and any(re.fullmatch(r"hash = [0-9a-f]{8}", line) for line in body)
                   for name, body in plain.items()):
            continue
        parts = {}
        for name, body in commands.items():
            if not name.startswith("textureoverride") or not any(line == f"run = {merger}" for _, line in body):
                continue
            # A post draw helper still belongs to the same component. Only
            # the draw may be deferred; the merge and its inputs are pre.
            if any(phase is not None and not (phase == "post" and line.startswith("run = commandlist")
                                              and line != f"run = {merger}")
                   for phase, line in body):
                break
            parts[name] = [line for _, line in body]
        else:
            if not parts or any(writers.get(target) != {merger} for target in targets):
                continue
            for publisher in present:
                body = plain.get(publisher)
                n = len(parts)
                if not body or len(body) <= n + 2:
                    continue
                copies = list(map(_assignment, body[n:n + 2]))
                outputs = [key for key, _ in copies]
                if (not all(re.fullmatch(_RESOURCE, item or "") for item in outputs)
                        or [value for _, value in copies] != [f"copy {item}" for item in targets]
                        or len(set(outputs + targets)) != 4
                        or any(writers.get(item) != {publisher} for item in outputs)
                        or not _unique_calls(commands, {merger: parts, publisher: {"present"}})):
                    continue
                components = [_status_component(part, merger, state, outputs[0]) for part in parts.values()]
                if (not all(components) or len(set(body[:n])) != n
                        or body[:n] != [f"{status} = 0" for _, status, _ in components]):
                    continue
                layout = tuple(sorted((row for row, _, _ in components), key=lambda row: row[3]))
                if not _valid_layout(layout) or not all(
                        _matrix_buffer(plain.get(target), sum(row[4] for row in layout)) for target in targets):
                    continue
                pairs = _gather_pairs(body[n + 2:], outputs, commands, plain, read, writers, publisher)
                for name in parts:
                    for pair, table in pairs.items():
                        result[name, *pair] = LocalPalette(layout, None, None, None, table, 0, 256, 256, None, written)
    return result


def _valid_layout(layout):
    cursor = 0
    for _hash, _first, count, offset, size in layout:
        if count < 3 or count % 3 or offset != cursor or not 1 <= size <= 256:
            return False
        cursor += size
    return (cursor <= 1024 and len({row[0] for row in layout}) == 1
            and len({row[1:3] for row in layout}) == len(layout))


def local_skeleton_palettes(sections, shader_reader):
    """Admit local palette projections only for exact merge and shader evidence."""
    commands = _commands(sections)
    shaders = {}
    for name, lines in sections.items():
        if name.casefold().startswith("customshader"):
            for raw in lines:
                key, value = _assignment(parse_command_line(raw).text)
                if key and key.casefold() == "cs" and value:
                    shaders[value.casefold()] = value
    if not shaders:
        return {}

    @lru_cache(maxsize=32)
    def read(path, kind):
        code = shader_reader(shaders[path]) if path in shaders else None
        if not code:
            return None
        if kind == "merge":
            return direct_merge(code)
        if kind == "gather":
            return direct_gather(code)
        return recognize_kernel(code, blend=kind == "blend")

    writers = _resource_writers(commands)
    plain = _without_pixel_state(commands)
    present = {value for key, value in _references(line for _, line in commands.get("present", ()))
               if key == "run"}
    result = _direct_palettes(commands, plain, writers, present, read)
    for merger, lines in plain.items():
        if not merger.startswith("commandlist") or not (merged := _merger_program(lines)):
            continue
        state, marker, targets = merged
        if marker is None or state is None or not any(
            name.startswith("textureoverride") and body and f"filter_index = {marker}" in body
            and any(re.fullmatch(r"hash = [0-9a-f]{8}", line) for line in body)
            for name, body in plain.items()
        ):
            continue
        for section in present:
            updates = plain.get(section)
            if not updates or len(updates) < 3:
                continue
            main, extra, remapper = map(_assignment, updates[-3:])
            if (main[1], extra[1], remapper[0]) != (f"copy {targets[0]}", f"copy {targets[1]}", "run"):
                continue
            outputs = main[0], extra[0]
            if (not all(re.fullmatch(_RESOURCE, resource or "") for resource in outputs)
                    or len(set(outputs + tuple(targets))) != 4
                    or any(writers.get(resource) != {section} for resource in outputs)
                    or any(writers.get(resource) != {merger} for resource in targets)):
                continue
            binder = [(name, binding) for name, body in plain.items() if name.startswith("commandlist")
                      and (binding := _status_binder(body, marker, outputs)) and binding[2]]
            if len(binder) != 1:
                continue
            binder_name, (_bypass, blend, proxies) = binder[0]
            parts = {name: _status_component(plain[name], merger, state, outputs[0])
                     for name, lines in commands.items() if name.startswith("textureoverride")
                     and any(line == f"run = {merger}" for _, line in lines)}
            if (not parts or not all(parts.values()) or blend in writers
                    or not _unique_calls(commands, {merger: parts, section: {"present"}, remapper[1]: {section}})):
                continue
            if updates[:-3] != [f"{status} = 0" for _, status, _ in parts.values()]:
                continue
            layout = tuple(sorted((part[0] for part in parts.values()), key=lambda row: row[3]))
            cursor = sum(row[4] for row in layout)
            if _valid_layout(layout):
                if not all((body := plain.get(target)) and
                           body[:2] == ["type = rwbuffer", "format = r32g32b32a32_float"]
                           and len(body) == 3 and (size := re.fullmatch(r"array = (768|1536|3072)", body[2]))
                           and int(size[1]) >= cursor * 3 for target in targets):
                    continue
                palettes = _published_palettes(plain.get(remapper[1]) or (), targets, commands, read)
                if not palettes:
                    continue
                generated = _generated_blends(commands, plain, blend, read, present, writers)
                for name, (_row, _status, bodies) in parts.items():
                    if not bodies or len(bodies) != 1 or not (selected := _proxy_binding(bodies[0], binder_name, proxies)):
                        continue
                    if not _preserves_draw_palette(bodies[0], binder_name, commands):
                        continue
                    proxy, primary, secondary, _conditional = selected
                    forward, row, size, stride = None, 0, 0, 0
                    if proxy:
                        first, second = palettes.get(primary), palettes.get(secondary)
                        if not first or not second or first[:4] != second[:4] or (first[4], second[4]) != (0, 1):
                            continue
                        if any(writers.get(resource) != {remapper[1]}
                               for resource in (primary, secondary)):
                            continue
                        forward, row, size, stride = first[:4]
                        if forward in writers:
                            continue
                    if proxy in writers and proxy not in generated:
                        continue
                    result[name] = LocalPalette(layout, binder_name, blend, proxy,
                                                forward, row, size, stride, generated.get(proxy))
    return result
