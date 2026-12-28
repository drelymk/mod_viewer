"""Preview isolated mouse actions driven by a rising edge and local coordinates."""

import re

from .. import condition
from .discovery import (
    KEY_WORK_BUDGET, _action_cycle, _assumptions, _draw_types, _firing_overrides,
)
from .machine import Abort, Machine
from .program import UNKNOWN, format_value, parse_key


_WRITE = re.compile(r"\$(\w+)\s*=\s*(.+)")
_AXIS = re.compile(r"\(?\s*cursor_([xy])\s*(?:[-+]\s*\$\w+)?\s*\)?"
                   r"(?:\s*[*/]\s*(?:\$\w+|[\d.]+))?")
_EDGE = re.compile(
    r"^\$(?P<pulse>\w+)\s*=\s*0\n+if[ \t]+(?P<test>[^\n]+)\n+"
    r"\$(?P=pulse)\s*=\s*1\n+endif\n+\$(?P<previous>\w+)\s*=\s*\$(?P<button>\w+)$",
    re.M)


def _reachable(sections, root, start=0):
    lookup = {name.casefold(): lines for name, lines in sections.items()}
    pending, seen = [(root.casefold(), start)], {}
    while pending:
        name, offset = pending.pop()
        if name in seen:
            continue
        seen[name] = offset
        for line in lookup.get(name, ())[offset:]:
            if match := re.fullmatch(r"run\s*=\s*(\S+)", line.strip(), re.I):
                pending.append((match[1].casefold(), 0))
    return seen


def _inputs(sections, blocks, pressed):
    writes, edges = {}, []
    held = {v for name, lines in sections.items() if name.casefold().startswith("key")
            and (spec := parse_key(name, lines)).type == "hold"
            and re.search(r"\bVK_(?:[LRM]BUTTON|XBUTTON[12])\b", spec.key, re.I)
            for v in spec.vars if v in pressed and float(pressed[v]) == 1}
    if not held:
        return {}, []
    reachable = _reachable(sections, "present")
    for name, parsed in blocks.items():
        if not parsed or name.casefold() not in reachable:
            continue
        lines = [line.casefold() for line in parsed[0]]
        for line in lines:
            if match := _WRITE.fullmatch(line):
                writes.setdefault(match[1], set()).add(match[2])
        text = "\n".join(lines)
        for match in _EDGE.finditer(text):
            if (match["button"] in held
                    and set(re.findall(r"\$(\w+)", match["test"])) ==
                    {match["button"], match["previous"]}):
                offset = text.count("\n", 0, match.end()) + 1
                edges.append((name, offset, match))
                if len(edges) > 16:
                    return {}, []
    axes = {var: axis[1] for var, values in writes.items()
            if len(values) == 1 and (axis := _AXIS.fullmatch(next(iter(values))))}
    paths = []
    for name, offset, edge in edges:
        if (writes.get(edge["pulse"]) != {"0", "1"}
                or writes[edge["previous"]] - {"$" + edge["button"], "0", "1"}):
            continue
        # Both coordinates must be assigned before dispatching the hit test.
        ready = set()
        for index, line in enumerate(blocks[name][0], 1):
            match = _WRITE.fullmatch(line.casefold())
            if match and match[1] in axes:
                ready.add(match[1])
            if index >= offset and {axes[v] for v in ready} == {"x", "y"}:
                paths.append((_reachable(sections, name, index), edge, ready))
                break
    return axes, paths


def _bounds(node, axes, limits):
    if isinstance(node, condition.Paren):
        _bounds(node.inner, axes, limits)
    elif isinstance(node, condition.And):
        for child in node.parts:
            _bounds(child, axes, limits)
    elif isinstance(node, condition.Cmp) and node.op in ("<", "<=", ">", ">="):
        var = node.left.render().casefold().removeprefix("$")
        if var in axes and re.fullmatch(r"-?\d+(?:\.\d+)?", node.right.render()):
            lo, hi = limits.get(var, (-float("inf"), float("inf")))
            value = float(node.right.render())
            limits[var] = (max(lo, value), hi) if node.op.startswith(">") else (lo, min(hi, value))


def _click_cycle(machine, initial, edge, body, draw_vars):
    pulse, button, previous = edge["pulse"], edge["button"], edge["previous"]
    latch = machine.compile_action(edge[0].splitlines())
    action = machine.compile_action(body)
    targets = machine.writes(action, "pre") & draw_vars
    if not targets or targets & {pulse, button, previous}:
        return None

    def click(state):
        for down, expected in ((0, 0), (1, 1), (1, 0), (0, 0)):
            state[button] = down
            machine.exec(latch, state, "pre", 0)
            if state.get(pulse) != expected:
                raise Abort("unproven mouse edge")
            if expected:
                machine.exec(action, state, "pre", 0)
        return state, set()

    names, states = _action_cycle(initial, targets, click, targets)
    if names:
        return [(name, list(map(format_value, values)), [])
                for name, values in zip(names, zip(*states))]
    # Literal choice buttons are useful as a group, never as a one-state cycle.
    if len(targets) == 1:
        name = next(iter(targets))
        writes = [n for n in action if n.get("var") == name]
        if (len(writes) == 1 and writes[0]["mode"] == "eval"
                and re.fullmatch(r"-?\d+(?:\.\d+)?", writes[0]["expr"])):
            value = click(dict(initial))[0].get(name, UNKNOWN)
            if value is not UNKNOWN:
                return [(name, [format_value(value)], [])]
    return None


def mouse_cycles(sections, blocks, pressed, branches, defaults):
    """Require a bounded rectangle, a press edge and a repeatable draw tuple."""
    axes, edges = _inputs(sections, blocks, pressed)
    if not edges or set(axes.values()) != {"x", "y"}:
        return
    machine = Machine(sections, draw_sections=_firing_overrides(sections),
                      draw_types=_draw_types(sections), assume=_assumptions(sections, None),
                      work_budget=KEY_WORK_BUDGET)
    draw_vars = set()
    for target in machine.draw_sections:
        for phase in ("pre", "post"):
            draw_vars.update(machine.effect_gates(target, phase)[1])
    initial = machine.initial()
    choices, consumed = {}, {}
    for section, _, branch, guard, *_ in branches:
        if branch["start"] <= consumed.get(section, -1):
            continue
        limits = {}
        _bounds(guard, axes, limits)
        if (len(limits) != 2 or {axes[v] for v in limits} != {"x", "y"}
                or any(not -float("inf") < lo < hi < float("inf") for lo, hi in limits.values())):
            continue
        for path, edge, ready in edges:
            offset = path.get(section.casefold())
            if offset is None or offset >= branch["start"] or not ready.issuperset(limits):
                continue
            pulse = edge["pulse"]
            if condition.reduce(guard, {pulse: "0"}) != condition.FALSE:
                continue
            sample = {v: str((lo + hi) / 2) for v, (lo, hi) in limits.items()}
            if not set(sample) <= machine.declared:
                continue
            if condition.reduce(guard, {**defaults, **sample, pulse: "1"}) == condition.FALSE:
                continue
            body = sections[section][branch["start"]:branch["end"]]
            try:
                actions = _click_cycle(machine, initial, edge, body, draw_vars)
            except Abort:
                if machine.work > machine.work_budget:
                    return
                continue
            if actions:
                consumed[section] = branch["end"]
                name, values, _ = actions[0]
                if len(values) == 1:
                    region = tuple(sorted(limits.items()))
                    choices.setdefault((section, name), {}).setdefault(region, (branch, values[0]))
                else:
                    yield section, branch, actions
                break
    for (section, name), buttons in choices.items():
        values = list(dict.fromkeys(value for _, value in buttons.values()))
        if len(values) > 1:
            yield section, next(iter(buttons.values()))[0], [(name, values, [])]
