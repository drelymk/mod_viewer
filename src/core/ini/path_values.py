"""Path-local values of internal variables during one draw execution scan.

A root override starts with every variable unknown: other sections, keys and
[Present] change globals between draws. Only a value the same execution path
has already assigned is known, as a finite set joined over branches. Viewer
controls stay symbolic. A branch is dead only when its guard is proven false
for every known value, so an unknown or unsupported guard never hides a draw.
"""

import itertools
import math
import re

from . import condition
from .control_flow import numeric_value

_WRITE = re.compile(
    r"^(local\s+|global\s+(?:persist\s+)?)?\$([\w\\]+)\s*(=(?!=)|\+=|-=|\*=|/=|%=|//=)\s*(.*)$",
    re.I)
_DECLARE = re.compile(r"^local\s+\$([\w\\]+)\s*$", re.I)
_UNKNOWN = frozenset([False, True])
_TRUE = condition.parse("1")
_MAX_COMBINATIONS = 256


def _join(states):
    keys = set().union(*states)
    joined = {}
    for key in keys:
        values = [state.get(key) for state in states]
        if all(value is not None for value in values):
            merged = frozenset().union(*values)
            if len(merged) <= 16:
                joined[key] = merged
    return joined


class PathValues:
    """Known internal variable values and branch liveness for one root scan."""

    def __init__(self, tracked):
        self.tracked = {"$" + str(name).casefold() for name in tracked}
        self.values = {}
        self._parsed = {}

    def _node(self, expression):
        if expression not in self._parsed:
            try:
                self._parsed[expression] = (condition.parse(expression)
                                            if len(expression) <= 2048 else None)
            except (condition.ConditionError, RecursionError, ValueError):
                self._parsed[expression] = None
        return self._parsed[expression]

    @staticmethod
    def _value(node, state):
        if node is None:
            return None
        try:
            return numeric_value(node, state) or None
        except (ArithmeticError, TypeError, ValueError, RecursionError):
            return None

    @classmethod
    def _truth(cls, node, state):
        result = cls._value(node, state)
        return frozenset(bool(value) for value in result) if result else _UNKNOWN

    @staticmethod
    def active(cond_stack):
        return all(frame.get("live", True) for frame in cond_stack)

    def _combinations(self, nodes, state):
        """Singleton states over the known variables ``nodes`` read, or None."""
        names = sorted({"$" + name.casefold() for node in nodes if node is not None
                        for name in node.variables()} & set(state))
        if math.prod(len(state[name]) for name in names) > _MAX_COMBINATIONS:
            return None
        return [dict(zip(names, (frozenset([value]) for value in combo)))
                for combo in itertools.product(*(sorted(state[name]) for name in names))]

    def _reaching(self, frame, node, is_branch=True):
        """Known values under which the chain can enter its next branch.

        ``node`` is the branch guard (None for ``else``); with ``is_branch``
        false it asks for the implicit fall-through past every guard. Returns
        None when no assignment of the known values reaches it.
        """
        entry = frame["entry"]
        guards = frame["guards"]
        combos = self._combinations([*guards, node], entry)
        if combos is None:
            return dict(entry)
        reached = []
        for combo in combos:
            state = {**entry, **combo}
            if any(False not in self._truth(guard, state) for guard in guards):
                continue
            if is_branch and node is not None and True not in self._truth(node, state):
                continue
            reached.append(combo)
        if not reached:
            return None
        return {**entry, **_join(reached)}

    def open(self, frame, cond_stack, expression):
        """Start an ``if`` chain; ``cond_stack`` excludes the new frame."""
        frame.update(outer=self.active(cond_stack), entry=dict(self.values),
                     outs=[], guards=[], has_else=False)
        self._branch(frame, self._node(expression), False)

    def _branch(self, frame, node, is_else):
        reached = self._reaching(frame, None if is_else else node) if frame["outer"] else None
        frame["live"] = reached is not None
        # The branch runs with the values that reach it.
        self.values = reached if reached is not None else dict(frame["entry"])
        frame["guards"].append(_TRUE if is_else else node)

    def _close_branch(self, frame):
        if frame.get("live"):
            frame["outs"].append(dict(self.values))
        self.values = dict(frame["entry"])

    def next_branch(self, frame, expression=None):
        """Enter an ``elif`` (with ``expression``) or ``else`` branch."""
        if "entry" not in frame:
            return
        self._close_branch(frame)
        if expression is None:
            frame["has_else"] = True
        self._branch(frame, None if expression is None else self._node(expression),
                     expression is None)

    def close(self, frame):
        if "entry" not in frame:
            return
        self._close_branch(frame)
        outs = frame["outs"]
        if frame["outer"] and not frame["has_else"]:
            fallthrough = self._reaching(frame, None, is_branch=False)
            if fallthrough is not None:
                outs.append(fallthrough)
        if outs:
            self.values = _join(outs)

    def assign(self, line):
        """Track a variable write; return True when ``line`` is one."""
        declared = _DECLARE.match(line)
        if declared:
            self.values.pop("$" + declared.group(1).casefold(), None)
            return True
        match = _WRITE.match(line)
        if not match:
            return False
        name = "$" + match.group(2).casefold()
        value = (self._value(self._node(match.group(4).strip()), self.values)
                 if match.group(3) == "=" and name not in self.tracked else None)
        if value:
            self.values[name] = value
        else:
            self.values.pop(name, None)
        return True

    def forget(self):
        """An unscanned call may write any variable."""
        self.values = {}

    @staticmethod
    def locals_of(commands):
        names = set()
        for command in commands:
            match = re.match(r"^local\s+\$([\w\\]+)", command.text, re.I)
            if match:
                names.add("$" + match.group(1).casefold())
        return names

    def enter_scope(self, names):
        saved = {name: self.values.pop(name, None) for name in names}
        return saved

    def leave_scope(self, saved):
        for name, value in saved.items():
            if value is None:
                self.values.pop(name, None)
            else:
                self.values[name] = value
