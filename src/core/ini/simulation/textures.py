"""Replay the scanner's phased, inlined texture commands with captured GPU inputs."""

import re
from dataclasses import dataclass, field, replace
from typing import NamedTuple

from .. import condition
from ..dnf import (DNF_FALSE, DNF_TRUE, dnf_and, next_branch, normalize_dnf,
                   open_branch, parse_branch_dnf)
from ..path_values import PathValues
from ..texture_roles import _freeze_dnf
from ...textures.dhash import filter_format_name
from ...textures.dds import dxgi_format_id
from .program import SLOT_FORMAT, UNKNOWN, compile_node, f32, runtime_expression

_SAVE = re.compile(r"^(resource[\w\\.]+)\s*=\s*(?:ref\s+)?ps-t(\d+)\b", re.I)
_RUNTIME = re.compile(
    r"^(?:(?:if|elif|else\s+if)\s+|(?:local\s+)?\$[\w\\]+\s*=\s*).*?"
    r"(?<![\w$])(?:vs|ps|ps-t\d+)\b|^ps-t\d+\s*=.*\bunless_null\b|"
    r"^run\s*=\s*(?:snapshot|restore)initialtextures$", re.I)


class TextureInputs(NamedTuple):
    tracked: set
    filters: dict
    aliases: dict
    prefix: str | None
    qualified: dict | None
    probes: dict
    probe_writes: set


def _probe_programs(commands):
    """Unique hash-only overrides whose pre commands just update variables."""
    programs, seen = {}, set()
    for name, lines in commands.items():
        if not name.casefold().startswith("textureoverride"):
            continue
        hashes = [m[1].lower() for cmd in lines
                  if (m := re.fullmatch(r"hash\s*=\s*(?:0x)?([a-f0-9]{8})", cmd.text, re.I))]
        if len(hashes) != 1:
            continue
        key = hashes[0]
        if key in seen:
            programs.pop(key, None)
            continue
        seen.add(key)
        events, branches = [], []
        for cmd in lines:
            line = cmd.text.casefold()
            if not cmd.runs_in("pre") or re.match(r"(?:hash|match_priority|filter_index)\s*=", line):
                continue
            if line.startswith("if "):
                branches.append(False)
                events.append(("open", line[3:]))
            elif line == "endif" and branches:
                branches.pop()
                events.append(("close", None))
            elif branches and not branches[-1] and (line == "else" or line.startswith(("elif ", "else if "))):
                branches[-1] = line == "else"
                events.append(("branch", None if line == "else" else line.split("if ", 1)[1]))
            elif re.match(r"\$\w+\s*=", line):
                events.append(("assign", line))
            else:
                break
        else:
            if not branches and any(kind == "assign" for kind, _ in events):
                programs[key] = events
    return programs


def texture_inputs(commands, markers, tracked, aliases, prefix, qualified):
    """Build one filter table per INI, only for mods needing runtime replay."""
    probes = _probe_programs(commands) if any(
        cmd.text.casefold().startswith("checktextureoverride") for lines in commands.values() for cmd in lines) else {}
    if not probes and not any(_RUNTIME.search(command.text) or _SAVE.match(command.text)
                              for lines in commands.values() for command in lines):
        return None
    filters = {}
    for key, values in markers.items():
        try:
            filters[key] = {f32(float(value)) for value in values}
        except (ValueError, OverflowError):
            filters[key] = {UNKNOWN}
    writes = {arg.split("=", 1)[0].strip() for program in probes.values()
              for kind, arg in program if kind == "assign"}
    return TextureInputs(tracked, filters, aliases, prefix, qualified, probes, writes)


@dataclass
class TextureTrace:
    inputs: TextureInputs
    events: list = field(default_factory=list)
    enabled: bool = False
    formats: bool = False

    def add(self, kind, value=None):
        if kind in ("open", "branch", "assign") and value:
            text = value if kind == "assign" else "if " + value
            self.enabled |= bool(_RUNTIME.search(text))
            self.formats |= bool(SLOT_FORMAT.search(value))
        elif kind in ("save", "check"):
            self.enabled = True
        elif kind in ("snapshotinitialtextures", "restoreinitialtextures") or (kind == "write" and value):
            self.enabled = True
        self.events.append((kind, value))
        return len(self.events) - 1

    def matches_shader(self, hashes):
        filters = self.inputs.filters
        return any((True, value) in filters for value in hashes)

    def save_reference(self, line):
        match = _SAVE.match(line)
        if match:
            self.add("save", (match[1].casefold(), int(match[2])))

    def snapshot(self, offset):
        return (self, offset, len(self.events)) if self.enabled else ()


class _TextureValues(PathValues):
    """Keep toggle variables symbolic and evaluate GPU predicates like the key VM."""

    def __init__(self, inputs):
        self.filters, self.aliases = inputs.filters, inputs.aliases
        self.probes, self.probe_writes = inputs.probes, inputs.probe_writes
        self.normalization = inputs.tracked, inputs.prefix, inputs.qualified
        super().__init__(inputs.tracked)
        self.compiled = {}

    def _node(self, expression):
        return super()._node(runtime_expression(expression))

    def _value(self, node, state):
        if node is None:
            return None
        try:
            if node not in self.compiled:
                self.compiled[node] = compile_node(node)
            expr = self.compiled[node]
            values = {}
            for name in expr.reads:
                if name.startswith("@dxgi_format_"):
                    values[name] = dxgi_format_id(filter_format_name(name[1:])) or name
                else:
                    key = name if name.startswith("@") else "$" + name
                    known = state.get(key)
                    if known and len(known) == 1:
                        values[name] = next(iter(known))
            value = expr.evaluate(values)
            if value is not UNKNOWN:
                return frozenset([value])
        except (ArithmeticError, TypeError, ValueError, RecursionError):
            pass
        return None

    def guard(self, expression, entry):
        """Fold the GPU part before computing the complement for elif/else."""
        def leaf(node):
            values = self._value(node, entry)
            if not values:
                return node
            return condition.TRUE if next(iter(values)) else condition.FALSE

        node = self._node(expression)
        if node is not None:
            reduced = condition._fold(node, leaf)
            if reduced is condition.TRUE:
                return DNF_TRUE, DNF_TRUE, False
            if reduced is condition.FALSE:
                return DNF_FALSE, DNF_FALSE, False
            expression = reduced.render()
        unresolved = bool(_RUNTIME.search("if " + expression) or "format_t" in expression)
        return (*parse_branch_dnf(expression, self.aliases), unresolved)

    def conditions(self, stack):
        combined = DNF_TRUE
        for frame in stack:
            combined = dnf_and(combined, frame["cur"])
        return _freeze_dnf(normalize_dnf(combined, *self.normalization))

    def bind(self, key, hashes, shader=False):
        indices = set()
        for value in hashes:
            indices.update(self.filters.get((shader, value.lower()), (0,)))
        if indices and UNKNOWN not in indices:
            self.values[key] = frozenset(indices)
        else:
            self.values.pop(key, None)

    def copy_slot(self, source, target):
        for prefix in ("write", "@ps-t", "@format_t", "hash"):
            key = f"{prefix}{source}"
            dest = f"{prefix}{target}"
            if key in self.values:
                self.values[dest] = self.values[key]
            else:
                self.values.pop(dest, None)

    def texture(self, slot, hashes, fmt, offset):
        if self.probes:
            self.values[f"hash{slot}"] = frozenset(h.lower() for h in hashes) or frozenset([None])
        self.bind(f"@ps-t{slot}", hashes)
        self.values[f"write{slot}"] = frozenset([offset])
        key = f"@format_t{slot}"
        code = dxgi_format_id(fmt)
        if code is not None:
            self.values[key] = frozenset([code])
        else:
            self.values.pop(key, None)

    def check(self, slot):
        hashes = self.values.get(f"hash{slot}", ())
        if len(hashes) != 1:
            self.discard(self.probe_writes)
            return
        stack = []
        for kind, arg in self.probes.get(next(iter(hashes)), ()):
            if kind == "open":
                frame = {}
                self.open(frame, stack, arg)
                stack.append(frame)
            elif kind == "branch":
                self.next_branch(stack[-1], arg)
            elif kind == "close":
                self.close(stack.pop())
            elif self.active(stack):
                self.assign(arg)


class _SlotReplay:
    """One forward execution of the primary texture pass for an exact Asset match."""

    def __init__(self, trace, writes, shaders, textures):
        self.inputs = writes, shaders, textures
        self.end = 0
        self.stack = []
        self.scopes = []
        self.uncertain = set()
        self.conditions = {}
        self.state = _TextureValues(trace.inputs)
        for stage, hashes in shaders.items():
            self.state.bind("@" + stage, hashes, shader=True)
        self.slots = {item.slot for item in writes.values()} | textures.keys()
        for slot in self.slots:
            hashes, fmt = textures.get(slot, ((), None))
            self.state.texture(slot, hashes, fmt, -1)


def _single_layout(events, index, writes, textures):
    """A captured JPEG keeps its slot and hash but loses the original DXGI format."""
    if index >= min(writes):
        return False
    matched = False
    for term in events[index][1].split("&&"):
        if term.strip() == "1":
            continue
        test = re.fullmatch(r"format_t(\d+)\s*==\s*(\d+)", runtime_expression(term.strip()))
        if not test or int(test[1]) not in textures:
            return False
        hashes, fmt = textures[int(test[1])]
        if len(hashes) != 1 or (fmt and dxgi_format_id(fmt) != int(test[2])):
            return False
        matched |= bool(fmt)
    # All writes must share this arm. Nested user toggles remain live.
    depth = 0
    for i in range(index + 1, max(writes) + 1):
        kind, _ = events[i]
        if not depth and kind in ("branch", "close"):
            return False
        depth += (kind == "open") - (kind == "close")
    return matched


def replay_slots(bindings, shaders, textures, exists, mod_format, *, cursors=None):
    """Return possible final writes at this draw, preserving their toggle DNFs."""
    writes = {item.replay[1]: item for item in bindings if item.replay}
    if not writes:
        return bindings
    trace, _, end = next(iter(writes.values())).replay
    # Draw boundaries can fall inside branches. Resume the complete interpreter,
    # never just the last visible slots. Compare writes by their event offsets.
    cursor = cursors.get(id(trace)) if cursors is not None else None
    if cursor is None or end < cursor.end or cursor.inputs != (writes, shaders, textures):
        cursor = _SlotReplay(trace, writes, shaders, textures)
        if cursors is not None:
            cursors[id(trace)] = cursor
    state, slots = cursor.state, cursor.slots
    stack, scopes, uncertain = cursor.stack, cursor.scopes, cursor.uncertain
    for index in range(cursor.end, end):
        kind, arg = trace.events[index]
        if kind == "open":
            branch, proven, unresolved = state.guard(arg, state.values)
            if unresolved and SLOT_FORMAT.search(arg) and _single_layout(trace.events, index, writes, textures):
                arg = "1"
                branch, proven, unresolved = DNF_TRUE, DNF_TRUE, False
            frame = open_branch(branch, proven)
            frame["uncertain"] = unresolved
            state.open(frame, stack, arg)
            stack.append(frame)
        elif kind == "branch":
            frame = stack[-1]
            if arg:
                branch, proven, unresolved = state.guard(arg, frame["entry"])
                next_branch(frame, branch, proven)
                frame["uncertain"] |= unresolved
            else:
                next_branch(frame)
            state.next_branch(frame, arg)
        elif kind == "close":
            state.close(stack.pop())
        elif not state.active(stack):
            continue
        elif kind == "enter":
            scopes.append(state.enter_scope(arg))
        elif kind == "leave":
            state.leave_scope(scopes.pop())
        elif kind == "assign":
            state.assign(arg)
        elif kind == "check":
            state.check(arg)
        elif kind == "save":
            name, slot = arg
            state.copy_slot(slot, name)
        elif kind == "write" and index in writes:
            item = writes[index]
            resource = (item.resource or "").casefold()
            if "write" + resource in state.values:
                state.copy_slot(resource, item.slot)
                continue
            if arg and (not item.file or not exists(item.file)):
                continue
            if any(frame["uncertain"] for frame in stack):
                uncertain.add(index)
            cursor.conditions[index] = state.conditions(stack)
            state.texture(item.slot, item.texture_hashes,
                          mod_format(item.file) if trace.formats and item.file else None, index)
        elif kind in ("snapshotinitialtextures", "restoreinitialtextures"):
            for slot in slots:
                if kind == "restoreinitialtextures":
                    state.copy_slot(f"saved{slot}", slot)
                else:
                    state.copy_slot(slot, f"saved{slot}")
    cursor.end = end
    result = [item for item in bindings if not item.replay]
    if not state.active(stack):
        return result
    for slot in sorted(slots):
        offsets = state.values.get(f"write{slot}", ())
        if uncertain.intersection(offsets):
            continue
        possible = [replace(writes[i], slot=slot, conditions=cursor.conditions[i])
                    for i in sorted(offsets) if i in writes]
        # An unresolved runtime fork cannot promote a speculative write.
        defaults = {item.file for item in possible if not item.conditions}
        if -1 in offsets:
            defaults.add(None)
        result.extend(item for item in possible if item.conditions or len(defaults) == 1)
    return result
