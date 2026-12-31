"""A three-valued interpreter for one INI's command lists and keys.

Frame order follows 3DMigoto/XXMI's present loop: the character's draw
overrides (pre, then post), ``[Present]`` pre, key events (a key's ``run``
target pre at the press, its post with the queued key post lists), then
``[Present]`` post. Values are float32; anything the INI cannot decide on
its own (time, cursor, shader identity) is UNKNOWN. An undecided condition
runs every branch it could take and keeps only the values they agree on.

Speed comes from exact reductions only:

- each section run is memoized on the values of everything it may read or
  write;
- computation that cannot reach a draw variable or a key input is sliced
  away (``slice``);
- variables that change every frame at rest (frame counters) are made
  UNKNOWN (``havoc``), so the state settles and the memo can hit.
"""

from .program import (
    COMMAND_ROOTS, MISSING, UNKNOWN, compile_expression, declared_variables, f32, format_value,
    parse_block, parse_key, presets)

MAX_DEPTH = 32
MAX_SETTLE = 16
_REGISTER = r"commandlist\wwmiv1\registermod"


def _register_wwmi(assume):
    """Model the external WWMIv1 registration contract in the ordinary VM."""
    # Preview a compatible host when its version is unavailable. Keep actual
    # sibling inputs authoritative and run the checks at the call site.
    checks = [r"$\wwmiv1\required_wwmi_version < 0.6"]
    if r"\wwmiv1\wwmi_version" in assume:
        checks.append(r"$\wwmiv1\wwmi_version < $\wwmiv1\required_wwmi_version")
    if r"\wwmiv1\enable_compatibility_mode" in assume:
        checks.append(r"($\wwmiv1\required_wwmi_version < 0.7 && !$\wwmiv1\enable_compatibility_mode)")
    return parse_block([
        r"$\wwmiv1\mod_id = 1", "if " + " || ".join(checks),
        r"$\wwmiv1\mod_id = -1", "endif",
    ], _REGISTER)


def preview_globals(names, assume):
    """Enable missing namespaced inputs without overwriting known variants."""
    for var in names:
        if var.startswith("\\"):
            assume.setdefault(var, 1.0)


class Abort(Exception):
    """The simulation cannot decide this question; the caller falls back."""


class Machine:
    def __init__(self, sections, *, draw_sections, draw_types, assume=None,
                 work_budget):
        self.declared = declared_variables(sections)
        self.expressions = {}
        self.blocks = {}
        for name, lines in sections.items():
            low = name.casefold()
            if low.startswith(COMMAND_ROOTS):
                self.blocks[low] = parse_block(lines, low)
        # Preview a complete frame with both native CBs available. Only the
        # validated merger is externalized. Its caller still controls whether
        # it runs, copies the result, publishes it and resets the next frame.
        self.frame_flags = frozenset()
        from .cb_filters import cb_filter_inputs

        roots = (*draw_sections, "present", *(name for name in sections if name.casefold().startswith("key")))
        cb_inputs = cb_filter_inputs(sections, roots) if draw_sections else {}
        self.cb_inputs = frozenset(cb_inputs)
        if draw_sections and any(r"customshader\wwmiv1\skeletonmerger" in str(line).casefold()
                                 for lines in sections.values() for line in lines):
            from ..skeleton_programs import merged_skeleton_layouts

            layouts = merged_skeleton_layouts(sections, draw_bindings=True)
            proof = next(iter(layouts.values()), None)
            if proof and proof.merge_state and proof.merger and proof.frame_flags:
                self.frame_flags |= proof.frame_flags
                self.blocks[proof.merger] = parse_block([f"{proof.merge_state} = 2"], proof.merger)
        self.keys = {name: parse_key(name, lines) for name, lines in sections.items()
                     if name.casefold().startswith("key")}
        self.presets = {name: presets(spec) for name, spec in self.keys.items()}
        self.draw_sections = tuple(draw_sections)
        self.draw_types = tuple(draw_types)
        self.assume = dict(assume or {})
        for name, value in cb_inputs.items():
            self.assume.setdefault(name, value)
        self._uses_registration = False
        self.draw_helpers = None
        self.work = 0
        self.work_budget = work_budget
        self.memo = {}
        self.rel = None
        self._writes = {}
        self._reads = {}
        self._io = {}
        self._forks = {}
        self._deps = None
        for body in self.blocks.values():
            self._prepare(body)
        if self._uses_registration and _REGISTER not in self.blocks and r"\wwmiv1\mod_id" not in (assume or {}):
            self.blocks[_REGISTER] = _register_wwmi(assume or {})
            self._prepare(self.blocks[_REGISTER])
        for presets_for_key in self.presets.values():
            for preset in presets_for_key:
                if preset.condition:
                    self._preview_condition(preset.condition)

    # -- compile -------------------------------------------------------------

    def expression(self, text):
        compiled = self.expressions.get(text)
        if compiled is None:
            compiled = self.expressions[text] = compile_expression(text, self.declared)
        return compiled

    def _preview_condition(self, text):
        """Preview an active mod, keeping known sibling and variant values."""
        compiled = self.expression(text)
        preview_globals(compiled.reads, self.assume)
        return compiled

    def compile_action(self, lines):
        nodes = parse_block(lines, "commandlist")
        self._prepare(nodes)
        return nodes

    def _prepare(self, nodes):
        for n in nodes:
            if n["t"] == "run" and n["target"] == _REGISTER:
                self._uses_registration = True
            elif n["t"] == "if":
                n["cc"] = [None if cond is None else self._preview_condition(cond)
                           for cond, _body in n["br"]]
                n["ok0"] = n["cc"][0] is None or n["cc"][0].valid
                for _cond, body in n["br"]:
                    self._prepare(body)
            elif n["t"] == "set":
                target = n["var"]
                if not target.startswith(("\\", "@")) and target not in self.declared:
                    n["mode"] = "skip"        # assignment to an undeclared variable
                elif n["expr"] is None:
                    n["mode"] = "unknown"     # store = ...
                elif not self.expression(n["expr"]).valid:
                    n["mode"] = "skip"
                else:
                    n["mode"] = "eval"
                    n["fn"] = self.expression(n["expr"]).evaluate

    # -- static read/write sets ----------------------------------------------

    def writes(self, nodes, phase, seen=()):
        out = set()
        for n in nodes:
            if n["t"] == "set" and n["phase"] == phase:
                out.add(n["var"])
            elif n["t"] == "if":
                for _cond, body in n["br"]:
                    out |= self.writes(body, phase, seen)
            elif n["t"] == "run":
                for p in n["calls"][phase]:
                    out |= self.section_writes(n["target"], p, seen)
        return out

    def section_writes(self, target, phase, seen=()):
        key = (target, phase)
        if key in seen:
            return set()
        if key not in self._writes:
            self._writes[key] = self.writes(self.blocks.get(target, []), phase, seen + (key,))
        return self._writes[key]

    def reads(self, nodes, phase, seen=()):
        out = set()
        for n in nodes:
            if n["t"] == "set":
                if n["phase"] == phase and n.get("mode") == "eval":
                    out |= self.expression(n["expr"]).reads
            elif n["t"] == "if":
                if not n.get("live_" + phase, True):
                    continue
                for compiled in n["cc"]:
                    if compiled is not None:
                        out |= compiled.reads
                for _cond, body in n["br"]:
                    out |= self.reads(body, phase, seen)
            elif n["t"] == "run":
                for p in n["calls"][phase]:
                    if self.rel is None or self.section_writes(n["target"], p) & self.rel:
                        out |= self.section_reads(n["target"], p, seen)
        return out

    def section_reads(self, target, phase, seen=()):
        key = (target, phase)
        if key in seen:
            return set()
        if key not in self._reads:
            self._reads[key] = self.reads(self.blocks.get(target, []), phase, seen + (key,))
        return self._reads[key]

    def effect_gates(self, target, phase, seen=()):
        """``(has effect, condition reads enclosing an effect)`` for a section."""
        key = ("#gates", target, phase)
        if key in seen:
            return False, frozenset()
        if key not in self._reads:
            self._reads[key] = self._gates(self.blocks.get(target, []), phase, seen + (key,))
        return self._reads[key]

    def _gates(self, nodes, phase, seen):
        found, reads = False, set()
        for n in nodes:
            if n["t"] == "effect":
                found = found or n["phase"] == phase
            elif n["t"] == "if":
                for compiled, (_cond, body) in zip(n["cc"], n["br"]):
                    inner, inner_reads = self._gates(body, phase, seen)
                    if inner:
                        found = True
                        reads |= inner_reads
                        for prior in n["cc"]:          # earlier conditions decide too
                            if prior is not None:
                                reads |= prior.reads
                            if prior is compiled:
                                break
            elif n["t"] == "run":
                for p in n["calls"][phase]:
                    inner, inner_reads = self.effect_gates(n["target"], p, seen)
                    if inner:
                        found = True
                        reads |= inner_reads
        return found, frozenset(reads)

    def dependency_graph(self):
        """``var -> vars whose values can flow into it`` (data and control)."""
        if self._deps is not None:
            return self._deps
        deps = {}

        def walk(nodes, context):
            for n in nodes:
                if n["t"] == "set":
                    sources = (self.expression(n["expr"]).reads
                               if n.get("mode") == "eval" else frozenset())
                    deps.setdefault(n["var"], set()).update(sources, context)
                elif n["t"] == "if":
                    inner = set(context)
                    for compiled in n["cc"]:
                        if compiled is not None:
                            inner |= compiled.reads
                    for _cond, body in n["br"]:
                        walk(body, frozenset(inner))
                elif n["t"] == "run" and context:
                    for phase in ("pre", "post"):
                        for var in self.section_writes(n["target"], phase):
                            deps.setdefault(var, set()).update(context)

        for body in self.blocks.values():
            walk(body, frozenset())
        self._deps = deps
        return deps

    def key_writes(self, name):
        spec = self.keys[name]
        written = {var for preset in self.presets[name] for var, _value in preset.values}
        for preset in self.presets[name]:
            if preset.run:
                for phase in ("pre", "post"):
                    written |= self.section_writes(preset.run.casefold(), phase)
        if spec.type == "cycle":
            written.add(spec.slot)
        return written

    def key_inputs(self, name):
        spec = self.keys[name]
        inputs = {spec.slot} if spec.type == "cycle" else set()
        for preset in self.presets[name]:
            inputs |= {var for var, _value in preset.values}  # smart resync compares them
            if preset.condition:
                inputs |= self.expression(preset.condition).reads
        return inputs

    def influence(self, name, draw_vars):
        """Variables whose values can reach a draw variable this key can move."""
        deps = {var: set(sources) for var, sources in self.dependency_graph().items()}
        written, guard = self.key_writes(name), self.key_inputs(name)
        for var in written:
            deps.setdefault(var, set()).update(guard)
        forward = {}
        for var, sources in deps.items():
            for source in sources:
                forward.setdefault(source, set()).add(var)
        reach = _closure(written, forward)
        return _closure(reach & set(draw_vars), deps)

    # -- reductions ----------------------------------------------------------

    def slice(self, draw_vars):
        """Skip computation that cannot reach a draw variable or a key input."""
        seeds = set(draw_vars)
        for name in self.keys:
            seeds |= self.key_inputs(name)
        rel = _closure(seeds, self.dependency_graph())

        def walk(nodes):
            for n in nodes:
                if n["t"] == "set" and n["var"] not in rel:
                    n["mode"] = "dead"
                elif n["t"] == "if":
                    for phase in ("pre", "post"):
                        n["live_" + phase] = any(self.writes(body, phase) & rel
                                                 for _cond, body in n["br"])
                    for _cond, body in n["br"]:
                        walk(body)

        for body in self.blocks.values():
            walk(body)
        self.rel = rel
        self.memo.clear()
        self._reads.clear()
        self._io.clear()

    def havoc(self, names):
        """Every assignment to these frame counters yields UNKNOWN."""
        def walk(nodes):
            for n in nodes:
                if n["t"] == "set" and n["var"] in names and n.get("mode") != "dead":
                    n["mode"] = "unknown"
                elif n["t"] == "if":
                    for _cond, body in n["br"]:
                        walk(body)

        for body in self.blocks.values():
            walk(body)
        self.memo.clear()
        self._deps = None

    # -- execution -----------------------------------------------------------

    def run(self, target, st, phase, depth=0):
        if depth > MAX_DEPTH:
            raise Abort(f"call depth exceeded at [{target}]")
        body = self.blocks.get(target)
        if body is None:
            return
        io = self._io.get((target, phase))
        if io is None:
            writes = self.section_writes(target, phase)
            if self.rel is not None:
                writes = writes & self.rel
            writes = tuple(sorted(writes))
            inputs = tuple(sorted(self.section_reads(target, phase) | set(writes)))
            io = self._io[(target, phase)] = (inputs, writes)
        inputs, writes = io
        if not writes:
            return
        if self.draw_helpers is not None and phase == "pre" and target.startswith("commandlist"):
            self.draw_helpers.add(target)
        get = st.get
        key = (target, phase, tuple([get(var, MISSING) for var in inputs]))
        hit = self.memo.get(key)
        if hit is None:
            self.exec(body, st, phase, depth)
            self.memo[key] = tuple([(var, get(var, MISSING)) for var in writes])
            return
        for var, value in hit:
            if value is MISSING:
                st.pop(var, None)
            else:
                st[var] = value

    def exec(self, nodes, st, phase, depth):
        self.work += len(nodes)
        if self.work > self.work_budget:
            raise Abort("work budget exhausted")
        for n in nodes:
            kind = n["t"]
            if kind == "if":
                if not n.get("live_" + phase, True):
                    continue
                if not n["ok0"]:
                    for _cond, body in n["br"]:
                        self.exec(body, st, phase, depth)
                    continue
                for index, (cond, body) in enumerate(n["br"]):
                    if cond is None:
                        self.exec(body, st, phase, depth)
                        break
                    compiled = n["cc"][index]
                    value = compiled.evaluate(st) if compiled.evaluate else UNKNOWN
                    if value is UNKNOWN:
                        self.fork_join(n, index, st, phase, depth)
                        break
                    if value != 0:
                        self.exec(body, st, phase, depth)
                        break
            elif kind == "set":
                if n["phase"] == phase:
                    mode = n["mode"]
                    if mode == "eval":
                        st[n["var"]] = f32(n["fn"](st))
                    elif mode == "unknown":
                        st[n["var"]] = UNKNOWN
            elif kind == "run":
                for target_phase in n["calls"][phase]:
                    self.run(n["target"], st, target_phase, depth + 1)

    def fork_join(self, node, index, st, phase, depth):
        """Run every branch the undecided condition could select from the same
        values of what the branches may write; keep the values they agree on."""
        branches = node["br"]
        candidates = [branches[index][1]]
        skip_possible = True
        for offset, (cond, body) in enumerate(branches[index + 1:], index + 1):
            if cond is None:
                candidates.append(body)
                skip_possible = False
                break
            compiled = node["cc"][offset]
            value = compiled.evaluate(st) if compiled.valid else 1.0
            if value is UNKNOWN or value != 0:
                candidates.append(body)
                if value is not UNKNOWN:
                    skip_possible = False
                    break
        if skip_possible:
            candidates.append([])
        key = (id(node), phase)
        written = self._forks.get(key)
        if written is None:
            written = self._forks[key] = tuple(
                set().union(*(self.writes(body, phase) for _cond, body in branches)))
        before = [st.get(var, MISSING) for var in written]
        outcomes = []
        for body in candidates:
            for var, value in zip(written, before):
                if value is MISSING:
                    st.pop(var, None)
                else:
                    st[var] = value
            self.exec(body, st, phase, depth)
            outcomes.append([st.get(var, MISSING) for var in written])
        for position, var in enumerate(written):
            values = [outcome[position] for outcome in outcomes]
            if all(value is MISSING for value in values):
                st.pop(var, None)
                continue
            first = UNKNOWN if values[0] is MISSING else values[0]
            if first is UNKNOWN:
                same = all(value is UNKNOWN or value is MISSING for value in values)
            else:
                same = all(value is not UNKNOWN and value is not MISSING and value == first
                           for value in values)
            st[var] = first if same else UNKNOWN

    # -- frames and keys -----------------------------------------------------

    def initial(self):
        st = dict(self.assume)
        self.run("constants", st, "pre")
        return st

    def activate(self, preset, st, pending):
        if preset.condition:
            compiled = self.expression(preset.condition)
            if compiled.valid:   # an invalid key condition leaves the key unconditional
                allowed = compiled.evaluate(st)
                if allowed is UNKNOWN:
                    raise Abort(f"key condition undecidable: {preset.condition}")
                if not allowed:
                    return
        for var, value in preset.values:
            st[var] = value
        if preset.run:
            target = preset.run.casefold()
            self.run(target, st, "pre")
            pending.append(target)

    def press(self, name, st):
        spec = self.keys[name]
        plist = self.presets[name]
        pending = []
        if spec.type == "cycle":
            if not plist:
                return
            current = int(st.get(spec.slot, -1))
            if spec.smart:
                def matches(preset):
                    return all(st.get(var, UNKNOWN) is not UNKNOWN and st.get(var) == value
                               for var, value in preset.values)
                if not (0 <= current < len(plist) and matches(plist[current])):
                    for index, preset in enumerate(plist):
                        if index != current and matches(preset):
                            current = index
                            break
            if current == -1:
                current = 0
            elif spec.wrap:
                current = (current + 1) % len(plist)
            else:
                current = min(current + 1, len(plist) - 1)
            st[spec.slot] = float(current)
            self.activate(plist[current], st, pending)
        elif spec.type == "activate":
            self.activate(plist[0], st, pending)
        else:
            raise Abort(f"type = {spec.type} is not simulated")
        for target in pending:
            self.run(target, st, "post")

    def frame(self, st, press=None):
        for kind in self.draw_types:
            st["@draw_type"] = kind
            for section in self.draw_sections:
                self.run(section, st, "pre")
                self.run(section, st, "post")
        st.pop("@draw_type", None)
        self.draw_helpers = None
        self.run("present", st, "pre")
        if press:
            self.press(press, st)
        self.run("present", st, "post")

    def settle(self, st, press=None):
        """Run frames until the state stops changing; return it and the
        variables still changing every frame (clocks and counters)."""
        self.frame(st, press)
        history = [dict(st)]
        for _ in range(MAX_SETTLE):
            self.frame(st)
            if st == history[-1]:
                return st, set()
            history.append(dict(st))
        volatile = {var for var in st
                    if any(h.get(var) != history[-1].get(var) for h in history[-4:])}
        return st, volatile

    def independent_frame_vars(self, candidates):
        """Exclude gates written during draws or influenced by keys."""
        if not candidates:
            return set()
        present = self.section_writes("present", "pre")
        draw_writes = set().union(*(self.section_writes(section, phase)
                                    for section in self.draw_sections for phase in ("pre", "post")))
        key_writes = set().union(*(self.key_writes(name) for name in self.keys))
        deps = self.dependency_graph()
        return {var for var in set(candidates) & present - draw_writes
                if not _closure({var}, deps) & key_writes}

    def settled_filter_values(self, draw_vars, state):
        """Find stable draw gates written at Present and independent of keys."""
        if not self.cb_inputs:
            return {}
        candidates = self.independent_frame_vars(draw_vars)
        deps = self.dependency_graph()
        initial = self.initial()
        values = {}
        for var in candidates:
            value = state.get(var, UNKNOWN)
            if value is UNKNOWN or initial.get(var, UNKNOWN) is UNKNOWN:
                continue
            sources = _closure({var}, deps)
            if sources & self.cb_inputs:
                values[var] = format_value(value)
        return values


def _closure(seeds, edges):
    seen, todo = set(), list(seeds)
    while todo:
        var = todo.pop()
        if var not in seen:
            seen.add(var)
            todo.extend(edges.get(var, ()))
    return seen
