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
_LOCAL = re.compile(r"^local\s+\$([\w\\]+)", re.I)
_UNKNOWN = frozenset([False, True])
_MAX_COMBINATIONS = 256


def _join(states, exact_prefixes=()):
    keys = set(states[0]).intersection(*states[1:])
    joined = {}
    for key in keys:
        first = states[0][key]
        merged = (first if all(state[key] is first for state in states)
                  else first.union(*(state[key] for state in states[1:])))
        if len(merged) <= 16 or key.startswith(exact_prefixes):
            joined[key] = merged
    return joined


class PathValues:
    """Known internal variable values and branch liveness for one root scan."""

    exact_prefixes = ()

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

    def _truth(self, node, state):
        result = self._value(node, state)
        return frozenset(bool(value) for value in result) if result else _UNKNOWN

    @staticmethod
    def active(cond_stack):
        return all(frame.get("live", True) for frame in cond_stack)

    def _reaching(self, frame, node):
        """Partition surviving entry assignments once per guard.

        An unknown test admits both outcomes. Expand only newly read variables,
        but charge the full Cartesian product against the original scan limit.
        """
        entry = frame["entry"]
        remaining = frame["remaining"]
        if remaining is None:
            return dict(entry)
        names = frame["names"]
        if node is not None:
            new = sorted({"$" + name.casefold() for name in node.variables()
                          if "$" + name.casefold() in entry} - names)
            if new:
                names.update(new)
                if math.prod(len(entry[name]) for name in names) > _MAX_COMBINATIONS:
                    frame["remaining"] = None
                    return dict(entry)
                additions = [dict(zip(new, (frozenset([value]) for value in combo)))
                             for combo in itertools.product(*(sorted(entry[name]) for name in new))]
                remaining = [base | extra for base in remaining for extra in additions]
            reached, pending = [], []
            for combo in remaining:
                truth = self._truth(node, entry | combo if combo else entry)
                if True in truth:
                    reached.append(combo)
                if False in truth:
                    pending.append(combo)
            frame["remaining"] = pending
        else:
            reached = remaining
        if not reached:
            return None
        return entry | (_join(reached) if names else {})

    def open(self, frame, cond_stack, expression):
        """Start an ``if`` chain; ``cond_stack`` excludes the new frame."""
        frame.update(outer=self.active(cond_stack), entry=dict(self.values),
                     outs=[], remaining=[{}], names=set(), has_else=False)
        self._branch(frame, self._node(expression))

    def _branch(self, frame, node):
        reached = self._reaching(frame, node) if frame["outer"] else None
        frame["live"] = reached is not None
        # The branch runs with the values that reach it.
        self.values = reached if reached is not None else dict(frame["entry"])

    def _close_branch(self, frame):
        if frame.get("live"):
            frame["outs"].append(dict(self.values))
        self.values = dict(frame["entry"])

    def next_branch(self, frame, expression=None):
        """Enter an ``elif`` (with ``expression``) or ``else`` branch."""
        self._close_branch(frame)
        if expression is None:
            frame["has_else"] = True
        self._branch(frame, None if expression is None else self._node(expression))
        if expression is None and frame["remaining"] is not None:
            frame["remaining"] = []

    def close(self, frame):
        """Join live exits and report whether the entry can fall through."""
        self._close_branch(frame)
        outs = frame["outs"]
        fallthrough = None
        if frame["outer"] and not frame["has_else"]:
            fallthrough = self._reaching(frame, None)
            if fallthrough is not None:
                outs.append(fallthrough)
        if outs:
            self.values = _join(outs, self.exact_prefixes)
        return fallthrough is not None

    def assign(self, line):
        """Track a variable write."""
        declared = _DECLARE.match(line)
        if declared:
            self.values.pop("$" + declared.group(1).casefold(), None)
            return
        match = _WRITE.match(line)
        if not match:
            return
        name = "$" + match.group(2).casefold()
        value = (self._value(self._node(match.group(4).strip()), self.values)
                 if match.group(3) == "=" and name not in self.tracked else None)
        if value:
            self.values[name] = value
        else:
            self.values.pop(name, None)

    def discard(self, names):
        """Forget variables a call has consumed."""
        for name in names:
            self.values.pop(name, None)

    def forget(self):
        """An unscanned call may write any variable."""
        self.values = {}

    @staticmethod
    def locals_of(commands):
        return {"$" + match.group(1).casefold() for command in commands
                if (match := _LOCAL.match(command.text))}

    def enter_scope(self, names):
        return {name: self.values.pop(name, None) for name in names}

    def leave_scope(self, saved):
        for name, value in saved.items():
            if value is None:
                self.values.pop(name, None)
            else:
                self.values[name] = value
