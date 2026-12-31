"""Toggle entries recovered by pressing every key in a simulated frame loop.

The viewer shows the character at rest, so the frame fires the
TextureOverrides that share a hash with the mod's own geometry (vertex/index
buffers, draw or texture replacement); other overrides are runtime events and
do not fire. An outer ``if $\\namespace\\var == N`` guard every TextureOverride
agrees on is assumed to hold (the mod is the active variant); other INIs'
namespaced globals start at their declared values.

A key is a toggle when repeated presses provably loop through at least two
distinct tuples of draw variables (variables the firing draws branch on).
Keys inert at rest are retried after one press of another key. A key whose
presses only set fixed values is not a toggle. Anything undecidable falls
back to the static pattern entry, so simulation never loses a proven toggle
for a reason it cannot prove.
"""

import re

from ..sections import canonical_var_names, line_source
from ..toggles import _toggle_entry, extract_toggle_keys
from .machine import Abort, Machine, preview_globals
from .draw_flags import draw_flags
from .distances import preview_inputs
from .program import (
    MISSING, UNKNOWN, f32, format_value, global_initial_values, parse_key, sscanf_float)

MAX_PRESSES = 64
KEY_WORK_BUDGET = 2_000_000
INI_WORK_BUDGET = 20_000_000
_RESERVED = "keymodviewerpresent"

_HASH = re.compile(r"hash\s*=\s*([0-9a-f]+)\s*$", re.I)
_GEOMETRY = re.compile(r"(?:vb\d+|ib|this|draw(?:indexed)?|handling|match_first_index|"
                       r"override_vertex_count|override_byte_stride)\s*=", re.I)
_RUN = re.compile(r"run\s*=\s*(.+?)\s*$", re.I)
_PHASE = re.compile(r"^(?:pre|post)\s+", re.I)
_DRAW_TYPE = re.compile(r"draw_type\s*[!=]=\s*(\d+)", re.I)
_OUTER_GUARD = re.compile(r"if\s+\$(\\[\w\\]+)\s*==\s*(-?[\d.]+)", re.I)


def namespaced_initial_globals(namespace, sections):
    """``{"\\\\namespace\\\\var": text}`` for the INI's [Constants] globals."""
    namespace = str(namespace or "").strip().strip("\\").casefold()
    if not namespace:
        return {}
    return {f"\\{namespace}\\{var}": value
            for var, value in global_initial_values(sections).items()}


# -- what fires at rest --------------------------------------------------------

def _firing_overrides(sections):
    lookup = {name.casefold(): lines for name, lines in sections.items()}

    def draws_geometry(lines, seen):
        for raw in lines:
            line = _PHASE.sub("", str(raw).strip())
            if _GEOMETRY.match(line):
                return True
            match = _RUN.fullmatch(line)
            target = match.group(1).casefold() if match else None
            if target and target not in seen and target in lookup:
                seen.add(target)
                if draws_geometry(lookup[target], seen):
                    return True
        return False

    hashes, geometry = {}, set()
    for name, lines in sections.items():
        if not name.casefold().startswith("textureoverride"):
            continue
        for raw in lines:
            match = _HASH.fullmatch(str(raw).strip())
            if match:
                hashes.setdefault(name, set()).add(match.group(1).casefold())
        if draws_geometry(lines, {name.casefold()}):
            geometry.add(name)
    geometry_hashes = set().union(*(hashes.get(name, set()) for name in geometry))
    return [name.casefold() for name in sections
            if name.casefold().startswith("textureoverride")
            and hashes.get(name, set()) & geometry_hashes]


def _draw_types(sections):
    """Draw call kinds the INI tests; each firing override runs once per kind."""
    kinds = {float(value) for lines in sections.values() for raw in lines
             for value in _DRAW_TYPE.findall(str(raw))}
    return sorted(kinds) or [2.0]


def _outer_guards(sections):
    seen = {}
    for name, lines in sections.items():
        if not name.casefold().startswith("textureoverride"):
            continue
        first = next((str(line).strip() for line in lines
                      if str(line).strip().casefold().startswith("if ")), "")
        match = _OUTER_GUARD.fullmatch(first)
        if match:
            value = sscanf_float(match.group(2))
            if value is not None:
                seen.setdefault(match.group(1).casefold(), set()).add(value)
    return {var: values.pop() for var, values in seen.items() if len(values) == 1}


def _assumptions(sections, mod_globals):
    assume = {}
    for var, text in (mod_globals or {}).items():
        parsed = sscanf_float(text)
        value = UNKNOWN if parsed is None else f32(parsed)
        if value is not UNKNOWN:
            assume[str(var).casefold()] = value
    assume.update(_outer_guards(sections))
    return assume


# -- key cycles ----------------------------------------------------------------

def _moved(before, after):
    return {var for var in set(before) | set(after)
            if before.get(var, MISSING) != after.get(var, MISSING)}


def _key_cycle(machine, name, start, draw_vars):
    """Press ``name`` until the full state repeats; return (vars, tuples).

    Candidates are the draw variables and the key's own variables."""
    spec = machine.keys[name]
    draw_vars = set(draw_vars) | {var for var in spec.vars
                                  if not var.startswith(("\\", "@"))}
    machine.work = 0
    return _action_cycle(start, draw_vars, lambda st: machine.settle(st, press=name),
                         spec.vars if spec.type == "cycle" else ())


def _action_cycle(start, draw_vars, advance, reset_columns):
    """Collect one bounded loop, keeping aligned reset columns and initial order."""
    st = dict(start)
    seen, states, volatile_all = {}, [], set()
    for _ in range(MAX_PRESSES):
        st, volatile = advance(st)
        volatile_all |= volatile
        snap = frozenset((var, value) for var, value in st.items()
                         if var not in volatile_all)
        if snap in seen:
            cycle = states[seen[snap]:]
            break
        seen[snap] = len(states)
        states.append(dict(st))
    else:
        raise Abort(f"no repeat within {MAX_PRESSES} presses")
    changing = sorted(var for var in draw_vars
                      if len({s.get(var, UNKNOWN) for s in cycle}) > 1
                      or cycle[0].get(var, UNKNOWN) != start.get(var, UNKNOWN))
    if not changing:
        return [], []
    if any(s.get(var, UNKNOWN) is UNKNOWN for s in cycle for var in changing):
        raise Abort("draw variables become unknown")
    if volatile_all & set(changing):
        raise Abort("draw variables change every frame")
    if len({tuple(s[var] for var in changing) for s in cycle}) < 2:
        return None, None                      # one-state loop: sets fixed values
    # A cycle can also reset other columns to their defaults on every press.
    # They remain part of its tuple even when they never move from rest.
    if reset_columns:
        changing = sorted(set(changing) | {
            var for var in reset_columns if var in draw_vars
            and all(s.get(var, UNKNOWN) is not UNKNOWN for s in cycle)})
    tuples = [tuple(s[var] for var in changing) for s in cycle]
    here = tuple(start.get(var) for var in changing)
    if here in tuples:
        index = tuples.index(here)
        tuples = tuples[index:] + tuples[:index]
    return changing, tuples


class MenuSimulation:
    """Simulate isolated click actions without firing unrelated keys or Present."""

    def __init__(self, sections):
        self.variants = _outer_guards(sections)
        self.constants = {k: v for k, v in sections.items() if k.casefold() == "constants"}
        self.machine = None

    def guard_defaults(self, names, defaults):
        if not any(name.startswith("\\") for name in names):
            return defaults
        preview_globals(names, self.variants)
        return {**defaults, **{k: format_value(self.variants[k]) for k in names if k in self.variants}}

    def cycle(self, lines):
        try:
            return self._cycle(lines)
        except (Abort, RecursionError, ArithmeticError):
            return None

    def _cycle(self, lines):
        if self.machine is None:
            self.machine = Machine(self.constants, draw_sections=(), draw_types=(),
                                   work_budget=INI_WORK_BUDGET)
        machine = self.machine
        nodes = machine.compile_action(lines)
        if len(nodes) != 1 or nodes[0]["t"] != "if":
            return None
        block = nodes[0]
        if any(c is not None and not c.evaluate for c in block["cc"]):
            return None
        writers = machine.writes(nodes, "pre")
        if not writers or not machine.reads(nodes, "pre") <= writers:
            return None
        # Every outcome must assign the same complete tuple exactly once.
        for _, body in block["br"]:
            if (len(body) != len(writers) or any(n.get("mode") != "eval" for n in body)
                    or machine.writes(body, "pre") != writers):
                return None

        def click(st):
            machine.exec(nodes, st, "pre", 0)
            return st, set()

        initial = machine.initial()
        start = {var: initial.get(var, UNKNOWN) for var in writers}
        names, states = _action_cycle(start, writers, click, writers)
        if not names or set(names) != writers:
            return None
        columns = dict(zip(names, zip(*states)))
        return [(n["var"], list(map(format_value, columns[n["var"]])), [])
                for n in block["br"][0][1]]


class _SimulatedToggles(dict):
    """Keep draw evidence separate from the authored, editable key tuples."""

    def __init__(self):
        super().__init__()
        self.helper_gates = {}
        self.frame_flags = set()
        self.frame_values = {}
        self.draw_rules = []


def _helper_gates(machine, helpers, draw_vars, base):
    """Find known flags initialized outside control branches in a draw helper."""
    for helper in helpers:
        body = machine.blocks[helper]
        wrapper = ""
        if len(body) == 1 and body[0]["t"] == "if" and len(body[0]["br"]) == 1:
            guard = body[0]["cc"][0]
            if (not guard.valid or not all(v.startswith("\\") for v in guard.reads)
                    or guard.evaluate(base) in (0, UNKNOWN)):
                continue
            wrapper, body = body[0]["br"][0]
        gates = {n["var"] for n in body if n["t"] == "set" and n["phase"] == "pre"
                 and n["mode"] == "eval" and n["var"] in draw_vars
                 and base.get(n["var"], UNKNOWN) is not UNKNOWN}
        if gates:
            yield helper, (gates, wrapper)


def simulate_keys(sections, mod_globals=None, *, helper_gates=None, frame_flags=None, frame_values=None,
                  derived=None, actions=None, recovered=None):
    """Retry unresolved keys with consistent resource inputs, sharing the INI budget."""
    assume = _assumptions(sections, mod_globals)
    work = [0]
    outcomes = _simulate(sections, assume, work, helper_gates, frame_flags, derived, actions,
                         frame_values)
    pending = {key for key, result in outcomes.items() if result[0] in ("inert", "undecided")}
    if not pending:
        return outcomes
    found = {}
    for inputs in preview_inputs(sections):
        trial = _simulate(sections, inputs | assume, work)
        if work[0] > INI_WORK_BUDGET:
            return outcomes
        for key in pending:
            result = trial[key]
            if result[0] != "cycle":
                continue
            prior = found.setdefault(key, result)
            if prior and (prior[1] != result[1] or not _rotations_equal(prior[2], result[2])):
                found[key] = None
    for key, result in found.items():
        if result:
            outcomes[key] = result
            if recovered is not None:
                recovered.add(key)
    return outcomes


def _simulate(sections, assume, work, helper_gates=None, frame_flags=None,
              derived=None, actions=None, frame_values=None):
    """Return ``{key section: outcome}``.

    Outcomes: ``("cycle", vars, tuples)``, ``("fixed",)`` for a key that only
    sets fixed values, ``("inert",)`` for a key that never moves a draw
    variable, ``("undecided", reason)`` otherwise.
    """
    keys = [name for name in sections if name.casefold().startswith("key")
            and name.casefold() != _RESERVED]
    if not keys:
        has_filter = any(name.casefold().startswith("textureoverride")
                         and any(str(line).strip().casefold().startswith("filter_index")
                                 for line in lines)
                         for name, lines in sections.items())
        if not has_filter or (frame_flags is None and frame_values is None):
            return {}
    machine = Machine(sections, draw_sections=_firing_overrides(sections),
                      draw_types=_draw_types(sections),
                      assume=assume,
                      work_budget=KEY_WORK_BUDGET)
    draw_vars = set()
    for section in machine.draw_sections:
        for phase in ("pre", "post"):
            draw_vars |= machine.effect_gates(section, phase)[1]
    draw_vars = {var for var in draw_vars if not var.startswith(("\\", "@", "#"))}

    def cycle_of(name, start):
        if work[0] > INI_WORK_BUDGET:
            raise Abort("simulation budget for this INI exhausted")
        try:
            return _key_cycle(machine, name, start, draw_vars)
        finally:
            work[0] += machine.work

    try:
        machine.slice(draw_vars)
        # Only the first draw pass, before Present and key events, supplies
        # helpers that may initialize visibility on every preview frame.
        helpers = set()
        if helper_gates is not None:
            machine.draw_helpers = helpers
        base, volatile = machine.settle(machine.initial())
        if volatile:
            machine.havoc(volatile)
            for var in volatile:
                base[var] = UNKNOWN
            base, _still = machine.settle(base)
    except Abort as error:
        work[0] += machine.work
        return {name: ("undecided", str(error)) for name in keys}

    work[0] += machine.work
    if frame_flags is not None:
        frame_flags.update(name for name in machine.independent_frame_vars(machine.frame_flags)
                           if base.get(name) == 1)
    if frame_values is not None:
        settled = machine.settled_filter_values(draw_vars, base)
        frame_values.update(settled)
        if frame_flags is not None:
            frame_flags.update(name for name, value in settled.items() if value == "1")
    if helper_gates is not None:
        helper_gates.update(_helper_gates(machine, helpers, draw_vars, base))
    if derived is not None:
        try:
            for target, inputs, rows in draw_flags(machine, base, draw_vars, actions if actions is not None else {}):
                derived[target] = (inputs, rows)
                draw_vars.update(inputs)
        except Abort:
            pass

    outcomes = {}
    for name in keys:
        spec = machine.keys[name]
        if not spec.key and not spec.back:
            outcomes[name] = ("undecided", "no key binding")
            continue
        if any(var.startswith("\\") for var in machine.key_writes(name)):
            outcomes[name] = ("undecided", "cross-INI write")
            continue
        try:
            changing, tuples = cycle_of(name, base)
        except Abort as error:
            outcomes[name] = ("undecided", str(error))
            continue
        presets = machine.presets[name]
        if changing is None or (not changing and spec.type == "cycle" and presets
                                and presets[0].values and not presets[0].run
                                and all(p == presets[0] for p in presets)):
            outcomes[name] = ("fixed",)
        elif changing:
            outcomes[name] = ("cycle", changing, tuples)
        else:
            outcomes[name] = ("inert",)

    # Keys inert at rest: retry after one press of another key. A press that
    # moves nothing able to reach what the key can drive cannot wake it.
    pressed = {}

    def after(other):
        if other not in pressed:
            if work[0] > INI_WORK_BUDGET:
                raise Abort("simulation budget for this INI exhausted")
            machine.work = 0
            try:
                st, _volatile = machine.settle(dict(base), press=other)
                pressed[other] = (st, _moved(base, st))
            finally:
                work[0] += machine.work
        return pressed[other]

    for name, outcome in outcomes.items():
        if outcome[0] != "inert":
            continue
        reach = machine.influence(name, draw_vars)
        # A disabled condition is inconclusive. An unconditional literal cycle
        # whose writes always settle back to the starting tuple is a no-op.
        presets = machine.presets[name]
        fixed = machine.keys[name].type == "cycle" and bool(presets) and all(
            p.values and not p.run and not p.condition for p in presets)
        uncertain = False
        for other, spec in machine.keys.items():
            if other == name or spec.type not in ("cycle", "activate") \
                    or other.casefold() == _RESERVED:
                continue
            try:
                start, moved = after(other)
                if not moved & reach:
                    continue
                changing, tuples = cycle_of(name, start)
            except Abort:
                uncertain = True
                continue
            if changing:
                outcomes[name] = ("cycle", changing, tuples)
                break
            fixed = fixed or changing is None
        else:
            if fixed and not uncertain:
                outcomes[name] = ("fixed",)

    return outcomes


# -- entries -------------------------------------------------------------------

def _rotations_equal(left, right):
    if len(left) != len(right):
        return False
    if not left:
        return True
    return any(left[i:] + left[:i] == right for i in range(len(left)))


def _static_tuples(entry, var_prefix):
    """``(vars, aligned float32 tuples)`` of a static entry, or None."""
    lists = {}
    for var, values in entry.get("vars", {}).items():
        name = var[len(var_prefix):] if var_prefix and var.startswith(var_prefix) else var
        lists[name.casefold()] = values
    order = sorted(lists)
    if not order:
        return None
    lengths = {len(values) for values in lists.values()}
    if len(lengths) != 1:
        return None
    tuples = []
    for index in range(lengths.pop()):
        row = []
        for var in order:
            try:      # the app reads these texts as plain numbers ("1S" is not 1)
                row.append(f32(float(str(lists[var][index]).strip())))
            except ValueError:
                return None
        tuples.append(tuple(row))
    return order, tuples


def _aligned_cycle(static_entry, var_prefix, changing, tuples):
    """Rotate the full simulated loop into authored order when its projection agrees."""
    known = _static_tuples(static_entry, var_prefix) if static_entry else None
    if known is None:
        return None
    order, static_rows = known
    # Command-driven cycles can omit bookkeeping that never changes.
    moving = [i for i, var in enumerate(order)
              if len({row[i] for row in static_rows}) > 1 or var in changing]
    if not all(order[i] in changing for i in moving):
        return None
    positions = [changing.index(order[i]) for i in moving]
    projected = [tuple(row[p] for p in positions) for row in tuples]
    static_moving = [tuple(row[i] for i in moving) for row in static_rows]
    for i in range(len(projected)):
        if projected[i:] + projected[:i] == static_moving:
            return tuples[i:] + tuples[:i]
    return None


def _simulated_entry(sections, name, changing, tuples, canon, var_prefix, source):
    lines = sections[name]
    spec = parse_key(name, lines)
    src = line_source(lines[0]) if lines else None
    cvars = {}
    for position, var in enumerate(changing):
        spelled = canon.get(var, spec.spelling.get(var, var))
        key = f"{var_prefix}{spelled}" if var_prefix else spelled
        cvars[key] = [format_value(row[position]) for row in tuples]
    return _toggle_entry(name, spec.key, spec.back, cvars, source, src, readonly=True)


def discover_toggles(sections, var_prefix=None, source=None, canonical_vars=None,
                     mod_globals=None):
    """Return toggle entries in the ``extract_toggle_keys`` format.

    A simulated cycle replaces the static entry unless both describe the same
    loop (the static entry is kept, so editable keys stay editable); keys
    that only set fixed values are dropped; undecided keys keep the static
    entry when there is one.
    """
    if canonical_vars is None:
        canonical_vars = canonical_var_names(sections)
    static = extract_toggle_keys(sections, var_prefix=var_prefix, source=source,
                                 canonical_vars=canonical_vars)
    derived, actions = {}, {}
    try:
        result = _SimulatedToggles()
        recovered = set()
        outcomes = simulate_keys(sections, mod_globals, helper_gates=result.helper_gates,
                                 frame_flags=result.frame_flags, frame_values=result.frame_values,
                                 derived=derived, actions=actions,
                                 recovered=recovered)
        result.outcomes = outcomes
    except (RecursionError, ArithmeticError):
        # Excessive nesting or an unrepresentable expression proves no cycle.
        return static
    if not outcomes and not result.frame_flags and not result.frame_values:
        return static
    canon = {str(key).casefold(): value for key, value in (canonical_vars or {}).items()}

    def public(key):
        return (var_prefix or "") + canon.get(key, key)

    for target, (inputs, rows) in derived.items():
        for values, value in rows:
            result.draw_rules.append({
                "var": public(target), "value": value,
                "conditions": [[{"var": public(key), "value": actual, "negate": False}
                                for key, actual in zip(inputs, values)]],
            })
    for name in sections:
        if not name.casefold().startswith("key"):
            continue
        entry_key = f"{var_prefix}{name}" if var_prefix else name
        static_entry = static.get(entry_key)
        outcome = outcomes.get(name, ("undecided", "reserved"))
        if outcome[0] == "cycle":
            _kind, changing, tuples = outcome
            if derived.keys() & set(changing):
                keep = [i for i, key in enumerate(changing) if key not in derived]
                if not keep:
                    continue
                changing = [changing[i] for i in keep]
                tuples = [tuple(row[i] for i in keep) for row in tuples]
            aligned = _aligned_cycle(static_entry, var_prefix, changing, tuples)
            if aligned:
                if name in recovered:
                    static_entry["preview_vars"] = {
                        public(var): [format_value(row[i]) for row in aligned]
                        for i, var in enumerate(changing) if public(var) not in static_entry["vars"]}
                result[entry_key] = static_entry
            else:
                result[entry_key] = _simulated_entry(
                    sections, name, changing, tuples, canon, var_prefix, source)
                if name in actions and set(changing) == actions[name][0][1].keys():
                    result[entry_key]["presses"] = [
                        [{public(key): value for key, value in state.items()} for state in row]
                        for row in actions[name]]
        elif outcome[0] == "fixed":
            continue
        elif static_entry is not None:
            result[entry_key] = static_entry
    return result
