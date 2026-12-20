"""A three-valued interpreter for one INI's command lists and keys.

Frame order follows 3DMigoto/XXMI's present loop: the character's draw
overrides (pre, then post), ``[Present]`` pre, key events (a key's ``run``
target pre at the press, its post with the queued key post lists), then
``[Present]`` post. Present samples the clock after the draws and advances
scheduled transitions between input callbacks and queued post lists. Values
are float32. Offline discovery uses relative timestamps; absolute uptime and
frame number are available with a supplied frame sample. An undecided condition
runs every branch it could take and keeps only the values they agree on.

Speed comes from exact reductions only:

- each section run is memoized on the values of everything it may read or
  write;
- computation that cannot reach a draw variable or a key input is sliced
  away (``slice``);
- variables that change every frame at rest (frame counters) are made
  UNKNOWN (``havoc``), so the state settles and the memo can hit.
"""

from . import runtime
from .program import (
    COMMAND_ROOTS, MISSING, UNKNOWN, Timestamp, compile_expression, declared_variables,
    f32, parse_block, parse_key, presets, state_value, truth)

MAX_DEPTH = 32
MAX_SETTLE = 16
MAX_PENDING_FRAMES = 2048
FRAME_SECONDS = 0.016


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
        self.keys = {name: parse_key(name, lines) for name, lines in sections.items()
                     if name.casefold().startswith("key")}
        self.presets = {name: presets(spec, self.declared) for name, spec in self.keys.items()}
        self.draw_sections = tuple(draw_sections)
        self.draw_types = tuple(draw_types)
        self.assume = dict(assume or {})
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
        for plist in self.presets.values():
            for preset in plist:
                if preset.condition:
                    self.expression(preset.condition)
        self.uses_clock = any(expr.reads & {"@time", "@frame_time"}
                              for expr in self.expressions.values())

    # -- compile -------------------------------------------------------------

    def expression(self, text):
        compiled = self.expressions.get(text)
        if compiled is None:
            compiled = self.expressions[text] = compile_expression(text, self.declared)
        return compiled

    def _prepare(self, nodes):
        for n in nodes:
            if n["t"] == "if":
                n["cc"] = [None if cond is None else self.expression(cond)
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
        get = st.get
        key = (target, phase, tuple(state_value(get(var, MISSING)) for var in inputs))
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
                    value = truth(compiled.evaluate(st)) if compiled.evaluate else UNKNOWN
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
            value = truth(compiled.evaluate(st)) if compiled.valid else True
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
                same = all(state_value(value) == state_value(first) for value in values)
            st[var] = first if same else UNKNOWN

    # -- frames and keys -----------------------------------------------------

    def initial(self, *, launch_us=None):
        st = dict(self.assume)
        if launch_us is not None:
            st.update({"#launch_us": launch_us, "#present_us": 0, "#frame_number": 0,
                       "@time": 0.0, "@frame_time": 0.0, "@frame_number": 0.0})
        elif self.uses_clock:
            st.update({"@time": Timestamp(0.0), "@frame_time": 0.0})
        self.run("constants", st, "pre")
        return st

    def allowed(self, preset, st):
        if preset.condition:
            compiled = self.expression(preset.condition)
            if compiled.valid:   # an invalid key condition leaves the key unconditional
                allowed = truth(compiled.evaluate(st))
                if allowed is UNKNOWN:
                    raise Abort(f"key condition undecidable: {preset.condition}")
                return allowed
        return True

    def activate(self, name, preset, st, pending, age_ms, *, restore=False):
        if restore:
            runtime.save_values(st, name, preset.values)
        runtime.schedule(st, preset.values, preset.transition_ms, preset.transition_type, age_ms)
        if preset.run:
            target = preset.run.casefold()
            self.run(target, st, "pre")
            if not restore:
                pending.append(target)

    def deactivate(self, name, preset, st, age_ms):
        if runtime.is_active(st, name):
            saved = runtime.restore_values(st, name)
            runtime.schedule(st, saved, preset.release_ms, preset.release_type, age_ms)
            if preset.run:
                self.run(preset.run.casefold(), st, "post")

    def dispatch(self, name, event, st, pending, age_ms):
        spec = self.keys[name]
        plist = self.presets[name]
        if event == "up":
            if spec.type == "hold":
                self.deactivate(name, plist[0], st, age_ms)
            return
        if spec.type == "cycle":
            if not plist:
                return
            current = int(st.get(spec.slot, -1))
            step = -1 if event == "back" else 1
            if spec.smart:
                def matches(preset):
                    uncertain = False
                    for var, value in preset.values:
                        actual = runtime.target_value(st, var)
                        if actual is UNKNOWN or isinstance(actual, Timestamp):
                            uncertain = True
                        elif actual != value:
                            return False
                    if uncertain:
                        raise Abort("smart preset resync depends on an unknown value")
                    return True

                if not (0 <= current < len(plist) and matches(plist[current])):
                    for index, preset in enumerate(plist):
                        if index != current and matches(preset):
                            current = index
                            break
            if current == -1:
                current = 0 if step == 1 else len(plist) - 1
            elif spec.wrap:
                current = (current + step) % len(plist)
            elif 0 <= current + step < len(plist):
                current += step
            else:
                return
            st[spec.slot] = float(current)
            if self.allowed(plist[current], st):
                self.activate(name, plist[current], st, pending, age_ms)
            return
        if spec.type not in ("activate", "hold", "toggle"):
            raise Abort(f"type = {spec.type} is not simulated")
        preset = plist[0]
        if not self.allowed(preset, st):
            return
        active = runtime.is_active(st, name)
        if spec.type == "toggle" and active:
            self.deactivate(name, preset, st, age_ms)
        else:
            restores = spec.type == "toggle" or (spec.type == "hold" and not active)
            self.activate(name, preset, st, pending, age_ms, restore=restores)

    def frame(self, st, press=None, *, events=(), buttons=(), frame_seconds=FRAME_SECONDS,
              sample: runtime.FrameSample | None = None):
        """Execute one frame with direct callbacks or sampled button edges."""
        if (sample is not None) != ("#launch_us" in st):
            raise ValueError("concrete clock replay needs a launch timestamp and one sample per frame")
        for kind in self.draw_types:
            st["@draw_type"] = kind
            for section in self.draw_sections:
                self.run(section, st, "pre")
                self.run(section, st, "post")
        st.pop("@draw_type", None)
        if sample is not None:
            st["@time"] = f32(f32(sample.present_us - st["#launch_us"]) / 1_000_000.0)
            st["@frame_time"] = f32(f32(sample.present_us - st["#present_us"]) / 1_000_000.0)
            st["#present_us"] = sample.present_us
            elapsed_ms = sample.update_ms - st.get("#update_ms", sample.input_ms)
            input_elapsed_ms = sample.input_ms - st.get("#input_ms", sample.input_ms)
            age_at_update = sample.update_ms - sample.input_ms
            st["#update_ms"] = sample.update_ms
            st["#input_ms"] = sample.input_ms
        else:
            elapsed_ms = round(frame_seconds * 1000)
            input_elapsed_ms = elapsed_ms
            age_at_update = 0
        if sample is None and self.uses_clock:
            runtime.rebase_timestamps(st, frame_seconds)
            st["@time"] = Timestamp(0.0)
            st["@frame_time"] = f32(frame_seconds)
        self.run("present", st, "pre")
        pending = []
        if press:
            event = "down" if self.keys[press].key else "back"
            events = (*events, (press, event))
        callbacks, delayed = runtime.poll_buttons(st, self.keys, buttons, input_elapsed_ms)
        for name, event in (*events, *callbacks):
            self.dispatch(name, event, st, pending, age_at_update - elapsed_ms)
        transitioning = runtime.update_transitions(st, elapsed_ms)
        for target in pending:
            self.run(target, st, "post")
        if sample is not None:
            st["#frame_number"] = (st["#frame_number"] + 1) & 0xFFFFFFFF
            st["@frame_number"] = f32(st["#frame_number"])
        self.run("present", st, "post")
        return transitioning or delayed

    def settle(self, st, *, buttons=()):
        """Run frames until the state stops changing; return it and the
        variables still changing every frame (clocks and counters)."""
        pending = self.frame(st, buttons=buttons)
        frames = 0
        while pending:
            frames += 1
            if frames > MAX_PENDING_FRAMES:
                raise Abort("delayed input or transition did not settle within the frame budget")
            # A transition can keep changing even when section memoization hits.
            self.work += 1
            if self.work > self.work_budget:
                raise Abort("work budget exhausted")
            pending = self.frame(st)
        history = [{var: state_value(value) for var, value in st.items()}]
        for _ in range(MAX_SETTLE):
            self.frame(st)
            snapshot = {var: state_value(value) for var, value in st.items()}
            if snapshot == history[-1]:
                return st, set()
            history.append(snapshot)
        volatile = {var for var in st
                    if any(h.get(var) != history[-1].get(var) for h in history[-4:])}
        return st, volatile


def _closure(seeds, edges):
    seen, todo = set(), list(seeds)
    while todo:
        var = todo.pop()
        if var not in seen:
            seen.add(var)
            todo.extend(edges.get(var, ()))
    return seen
