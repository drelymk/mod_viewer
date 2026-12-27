"""Bounded WWMI binding scopes around stock skeleton programs."""

import re

from .skeleton_programs import _assignment, _local_flag, _match


def _parameter(line):
    return _local_flag(line) or _match(r"[xyzw]\d+ = .+", line)


def status_resets(lines, statuses):
    """Recognize complete-frame predicates evaluated before status resets."""
    flags = set()
    while len(lines) >= 4:
        flag = _match(r"(\$\w+) = 0", lines[0])
        if not flag or flag[1] in statuses or not lines[1].startswith("if "):
            break
        if lines[2:4] != [f"{flag[1]} = 1", "endif"]:
            break
        if not all(test.strip() in {f"{status} == 2" for status in statuses}
                   for test in lines[1][3:].split("&&")):
            break
        flags.add(flag[1][1:])
        lines = lines[4:]
    return lines, frozenset(flags)


def _file_blend(resource, plain):
    fields = dict(_assignment(item) for item in plain.get(resource) or ())
    return (fields.get("filename") and fields.get("type") == "buffer"
            and fields.get("format") in ("r8_uint", "dxgi_format_r8_uint")
            and fields.get("stride") in ("8", "16"))


def _binding_helper(lines, plain):
    """Validate a complete vb4 choice or a balanced save/draw/restore helper."""
    streams, saved, restored, stack = set(), {}, set(), []
    bound = drew = False
    for line in lines or ():
        if line.startswith("if "):
            stack.append((bound, [], False))
        elif line == "endif" and stack:
            incoming, exits, otherwise = stack.pop()
            bound = bound and all(exits) and (otherwise or incoming)
        elif stack and not stack[-1][2] and (line == "else" or line.startswith(("elif ", "else if "))):
            incoming, exits, _ = stack[-1]
            exits.append(bound)
            bound = incoming
            stack[-1] = (bound, exits, line == "else")
        elif match := _match(r"(resource\w+) = ref (ib|vb\d+)", line):
            if stack or bound or drew or plain.get(match[1]) != [] or match[1] in saved:
                return None
            saved[match[1]] = match[2]
        elif match := _match(r"(ib|vb\d+) = ref (resource\w+)", line):
            if stack or not drew or saved.get(match[2]) != match[1]:
                return None
            restored.add(match[2])
        elif match := _match(r"(resource\w+) = null", line):
            if match[1] not in restored:
                return None
        elif match := _match(r"vb4 = (resource\w+)", line):
            if drew or not _file_blend(match[1], plain):
                return None
            streams.add(match[1])
            bound = True
        elif line.startswith("drawindexed = "):
            if not bound or restored or stack or "vb4" not in saved.values():
                return None
            drew = True
        elif line.startswith("run = commandlist"):
            helper = plain.get(line[6:])
            if helper is None or not all(_parameter(item) for item in helper):
                return None
        elif not (_parameter(line) or _match(r"(?:ib|vb[0-356]) = (?:resource\w+|null)", line)):
            return None
    if not stack and bound and restored == saved.keys() and bool(saved) == drew:
        return streams, saved, drew
    return None


def binding_scope(body, binder, cleanup, plain):
    """Prove permitted writers; the draw scanner selects the live stream by path."""
    start, end = f"run = {binder}", f"run = {cleanup}"
    if start not in body or end not in body:
        return None
    first, last = body.index(start), body.index(end)
    streams, helpers, scratch, draws = set(), set(), set(), set()
    projected = []
    for index, line in enumerate(body):
        if first < index < last:
            if line.startswith("run = commandlist"):
                name = line[6:]
                result = _binding_helper(plain.get(name), plain)
                if result:
                    choices, saved, drew = result
                    helpers.add(name)
                    streams.update(choices)
                    scratch.update(saved)
                    if drew:
                        draws.add(name)
                    continue
            if _match(r"(?:ib|vb[0-3]) = (?:ref )?resource\w+", line):
                continue
            if match := _match(r"vb4 = (resource\w+)", line):
                if not _file_blend(match[1], plain):
                    return None
                streams.add(match[1])
                continue
        projected.append(line)
    if helpers:
        return projected, streams, helpers, scratch, draws
    return None


def saved_slots(body, plain):
    """Accept an exact inverse pair outside the draw block, with private scratch."""
    if len(body) < 3 or not all(body[i].startswith("run = commandlist") for i in (0, -1)):
        return ()
    save, restore = body[0][6:], body[-1][6:]
    if not plain.get(save) or not plain.get(restore):
        return ()
    slots = {}
    for line in plain[save]:
        match = _match(r"(resource\w+) = ref (ib|vb\d+|vs-cb[34])", line)
        if not match or plain.get(match[1]) != [] or match[1] in slots or match[2] in slots.values():
            return ()
        slots[match[1]] = match[2]
    expected = sorted(f"{slot} = ref {res}" for res, slot in slots.items())
    if sorted(line for line in plain[restore] if not _parameter(line)) != expected:
        return ()
    return save, restore


def _stream(lines, plain):
    """A geometry helper must bind exactly one unconditional file-backed Blend."""
    stack, stream = [], None
    for line in lines or ():
        if line.startswith("if "):
            stack.append(False)
        elif line == "endif" and stack:
            stack.pop()
        elif stack and not stack[-1] and (line == "else" or line.startswith(("else if ", "elif "))):
            stack[-1] = line == "else"
        elif match := _match(r"vb4 = (?:ref )?(resource\w+)", line):
            if stack or stream:
                return None
            stream = match[1]
            if not _file_blend(stream, plain):
                return None
        elif not (_parameter(line) or _match(r"(?:ib|vb[0-356]) = (?:ref )?(?:resource\w+|null)", line)):
            return None
    return stream if not stack else None


def helper_draws(name, plain):
    """Follow vb4 in a terminal draw list. Reject draws with ambiguous incoming state."""
    active, stack, streams, helpers = None, [], [], set()
    for line in plain.get(name) or ():
        if line.startswith("run = commandlist"):
            helper = line[6:]
            active = _stream(plain.get(helper), plain)
            if not active:
                return None
            helpers.add(helper)
        elif line.startswith("drawindexed = "):
            if not active:
                return None
            streams.append(active)
        elif line.startswith("if "):
            stack.append(active)
        elif line == "endif" and stack:
            previous = stack.pop()
            if active != previous:
                active = None
        elif not _parameter(line):
            return None
    if streams and not stack:
        return tuple(streams), helpers
    return None


def pose_pass(lines, commands, protected, remapper):
    """Project auxiliary compute between remaps only if t37 is restored on every path."""
    if not lines or len(lines) < 15 or lines.count(f"run = {remapper}") != 2:
        return lines
    start = lines.index(f"run = {remapper}") + 2
    end = len(lines) - 4
    if start >= end or lines[end + 2] != f"run = {remapper}" or not lines[end].startswith("cs-t38 = "):
        return lines
    if lines[end - 1].startswith("$\\wwmiv1\\blend_remap_bone_count = "):
        end -= 1
    side = lines[start:end]
    forward = lines[2]
    protected = protected | set(re.findall(r"resource\w+", " ".join(lines[:start] + lines[end:])))
    restored, stack, output = True, [], None
    for line in side:
        key, value = _assignment(line)
        if line.startswith("if ") and not output:
            stack.append(restored)
        elif line == "else" and stack and restored and not output:
            restored = stack[-1]
        elif line == "endif" and stack and not output:
            restored = stack.pop() and restored
        elif key == "cs-t37":
            restored = line == forward
        elif key == "cs-t38" or _local_flag(line):
            continue
        elif key == "cs-u5" and _match(r"resource\w+", value) and value not in protected:
            output = value
        elif key == "run" and output and value.startswith("customshader") and commands.get(value):
            if any(not _match(r"(?:(?:cs|vs|ps|hs|ds|gs|dispatch) = .+|cs-u5 = null|"
                              r"(?:local \$\w+|[xyzw]\d+) = .+)", cmd) for _, cmd in commands[value]):
                return lines
            output = None
        elif not (key and key.startswith("resource") and key not in protected
                  and _match(r"copy(?:_desc)? resource\w+", value)):
            return lines
    return lines[:start] + lines[end:] if restored and not stack and not output else lines
