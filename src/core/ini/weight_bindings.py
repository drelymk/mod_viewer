"""Path-local D3D11 references used to bind WWMI's Blend vertex slot."""

import re
from dataclasses import dataclass


_RESOURCE = r"resource[\w.\\-]+"
_ASSIGN = re.compile(rf"({_RESOURCE}|vb4)\s*=\s*(.*)")
_REFERENCE = re.compile(rf"(?:(ref(?:erence)?)\s+)?({_RESOURCE}|vb4|null)")
_NULL_COMPARE = re.compile(rf"({_RESOURCE})\s*(===|!==)\s*null")
_INPUT_COMPARE = re.compile(r"(\$[\w\\]+)\s*(==|!=)\s*(-?\d+(?:\.\d+)?)")
_INPUT_WRITE = re.compile(r"(?:local\s+)?(\$[\w\\]+)\s*(?:$|[+*/%\-]?=(?!=))")
_UNTOUCHED = object()
_UNKNOWN = object()
_DRAW_SECTIONS = ("textureoverride", "commandlist", "customshader")
OTHER_ENTRY_SECTIONS = ("present", "key", "shaderoverride", "shaderregex")


@dataclass(frozen=True, slots=True)
class Choice:
    guard: object
    yes: object
    no: object
    depth: int = 1


def _choose(guard, yes, no):
    if guard is True or yes == no:
        return yes
    if guard is False:
        return no
    if isinstance(guard, Choice):
        return _choose(guard.guard, _choose(guard.yes, yes, no), _choose(guard.no, yes, no))
    if isinstance(yes, Choice) and yes.guard == guard:
        yes = yes.yes
    if isinstance(no, Choice) and no.guard == guard:
        no = no.no
    if yes == no:
        return yes
    depth = 1 + max(getattr(yes, "depth", 0), getattr(no, "depth", 0))
    return Choice(guard, yes, no, depth) if depth <= 12 else _UNKNOWN


def _restrict(value, guard, truth):
    if not isinstance(value, Choice):
        return value
    if value.guard == guard:
        return _restrict(value.yes if truth else value.no, guard, truth)
    return _choose(value.guard, _restrict(value.yes, guard, truth), _restrict(value.no, guard, truth))


def _null_test(value, atom):
    if isinstance(value, Choice):
        return _choose(value.guard, _null_test(value.yes, atom), _null_test(value.no, atom))
    if value is _UNKNOWN or value is _UNTOUCHED:
        return atom
    return value is None


def _when(value, predicate, truth):
    if not isinstance(predicate, Choice):
        return value if isinstance(predicate, bool) else _restrict(value, predicate, truth)
    if predicate.yes is not truth and isinstance(predicate.yes, bool):
        return _when(_restrict(value, predicate.guard, False), predicate.no, truth)
    if predicate.no is not truth and isinstance(predicate.no, bool):
        return _when(_restrict(value, predicate.guard, True), predicate.yes, truth)
    yes = _when(_restrict(value, predicate.guard, True), predicate.yes, truth)
    no = _when(_restrict(value, predicate.guard, False), predicate.no, truth)
    return _choose(predicate.guard, yes, no)


@dataclass(slots=True)
class WeightBindingProgram:
    aliases: frozenset
    empty: frozenset
    input_writes: dict
    readers: frozenset
    assignments: dict
    dynamic_readers: frozenset
    pose_binders: frozenset

    @classmethod
    def from_commands(cls, commands, unknown_defaults):
        sources, roots, writes, reads, assignments = {}, set(), {}, {}, {}
        for section, lines in commands.items():
            if not section.casefold().startswith((*_DRAW_SECTIONS, *OTHER_ENTRY_SECTIONS)):
                continue
            for command in lines:
                line = command.text.casefold()
                if match := _INPUT_WRITE.match(line):
                    writes.setdefault(section, set()).add(match[1])
                if not (assignment := _ASSIGN.fullmatch(line)):
                    continue
                target, rhs = assignment.groups()
                ref = _REFERENCE.fullmatch(rhs)
                if target == "vb4":
                    if ref and ref[2].startswith("resource"):
                        roots.add(ref[2])
                        reads.setdefault(section, set()).add(ref[2])
                else:
                    assignments.setdefault(section, set()).add(target)
                    if ref and (ref[1] or ref[2] == "null"):
                        sources.setdefault(target, set()).add(ref[2])
        aliases = set()
        while roots:
            target = roots.pop()
            if target in aliases or target not in sources:
                continue
            aliases.add(target)
            roots.update(source for source in sources[target] if source and source.startswith("resource"))
        if not aliases:
            return None
        cleared = {alias for alias in aliases if "null" in sources[alias]}
        dynamic = {alias for alias in aliases
                   if len(sources[alias]) > 1 or sources[alias] & {"null", "vb4"}}
        empty = {section.casefold() for section, lines in commands.items()
                 if not lines and section.casefold() in cleared} - unknown_defaults
        readers = {section for section, names in reads.items() if names & aliases}
        dynamic_readers = {section for section, names in reads.items() if names & dynamic}
        pose_binders = {section for section in readers
                        if any(re.match(r"vs-cb[34]\s*=", command.text, re.I)
                               for command in commands[section])}
        return cls(frozenset(aliases), frozenset(empty), writes, frozenset(readers),
                   assignments, frozenset(dynamic_readers), frozenset(pose_binders))

    def writes_in(self, reachable):
        return self.aliases.intersection(
            alias for section in reachable for alias in self.assignments.get(section, ()))

    def session(self, reachable, *, entry):
        # A draw that only reads a previously published resource still uses the
        # existing generated-buffer provenance resolver.
        writes = self.writes_in(reachable)
        reads = self.dynamic_readers.intersection(reachable) or (
            self.readers.intersection(reachable) and writes)
        if reads or (entry and self.empty & writes):
            return WeightBindings(self, reachable, capture=bool(reads))
        return None


class WeightBindings:
    """Evaluate binding references while the draw scanner traverses branches."""

    def __init__(self, program, reachable, *, capture):
        self.program = program
        self.capture = capture
        self.written_inputs = set().union(*(program.input_writes.get(name, ()) for name in reachable))
        self.state = {alias: None if alias in program.empty else _UNKNOWN
                      for alias in program.aliases}

    def assign(self, line):
        assignment = _ASSIGN.fullmatch(line.casefold())
        if not assignment:
            return
        target, rhs = assignment.groups()
        if target != "vb4" and target not in self.program.aliases:
            return
        match = _REFERENCE.fullmatch(rhs)
        if match is None:
            self.state[target] = _UNKNOWN
        elif match[2] == "null":
            self.state[target] = None
        elif match[2] == "vb4":
            self.state[target] = self.state.get("vb4", _UNKNOWN)
        else:
            self.state[target] = self.state.get(match[2], match[2])

    def _predicate(self, expression, atom):
        text = expression.strip().casefold()
        null = _NULL_COMPARE.fullmatch(text)
        if null and null[1] in self.state:
            test = _null_test(self.state[null[1]], atom)
            if test is not _UNKNOWN:
                return test if null[2] == "===" else _choose(test, False, True)
        match = _INPUT_COMPARE.fullmatch(text)
        if match and match[1] not in self.written_inputs:
            key = match[1], float(match[3])
            return key if match[2] == "==" else Choice(key, False, True)
        return atom

    def open(self, frame, expression):
        frame["weights"] = (self.state.copy(), [])
        self._branch(frame, expression)

    def _branch(self, frame, expression):
        entry, arms = frame["weights"]
        self.state = entry.copy()
        for predicate, _, live in arms:
            if live:
                self.state = {key: _when(value, predicate, False) for key, value in self.state.items()}
        predicate = True if expression is None else self._predicate(expression, object())
        frame["weight_predicate"] = predicate
        self.state = {key: _when(value, predicate, True) for key, value in self.state.items()}

    def _finish_arm(self, frame):
        frame["weights"][1].append((frame["weight_predicate"], self.state, frame["live"]))

    def next_branch(self, frame, expression):
        self._finish_arm(frame)
        self._branch(frame, expression)

    def close(self, frame):
        self._finish_arm(frame)
        entry, arms = frame["weights"]
        keys = set(entry).union(*(state for _, state, _ in arms))
        joined = {}
        for key in keys:
            value = entry.get(key, _UNTOUCHED)
            for predicate, state, live in reversed(arms):
                if live:
                    value = _choose(predicate, state.get(key, _UNTOUCHED), value)
            joined[key] = value
        self.state = joined

    def snapshot(self):
        if not self.capture:
            return None
        value = self.state.get("vb4", _UNTOUCHED)
        if value is _UNTOUCHED:
            return None
        if value is None or isinstance(value, str):
            return (value,)
        return ()

    def record_pose_bind(self, section):
        if section in self.program.pose_binders:
            self.state[("pose", section.casefold())] = self.state.get("vb4", _UNKNOWN)

    def pose_snapshot(self):
        return {section.casefold(): value for section in self.program.pose_binders
                if isinstance(value := self.state.get(("pose", section.casefold())), str)}
