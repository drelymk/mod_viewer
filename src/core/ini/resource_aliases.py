"""Guarded snapshots of custom resources used by texture bindings."""

import re

from .dnf import dnf_and
from .texture_roles import _condition_difference, _condition_group_is_consistent

RESOURCE_ASSIGNMENT = re.compile(
    r"^(Resource[\w\\./-]+)\s*=\s*(?:(?:ref|copy)\s+)?(Resource[\w\\./-]+|null)"
    r"(?:\s+(unless_null))?\s*$", re.I)


def guard_overlap(left, right):
    """Return None for disjoint guards and [] for unconditional execution."""
    groups = [g for g in dnf_and(left or [[]], right or [[]])
              if _condition_group_is_consistent(g)]
    return [] if [] in groups else groups or None


class ResourceAliases:
    """Track values at assignment time, independently of shader slot bindings."""

    def __init__(self):
        self.values = {}
        self.bound = {}
        self.slot_roles = {}

    def read(self, name, guard):
        remaining = guard or []
        result = []
        for value, condition in reversed(self.values.get(name.casefold(), ())):
            overlap = guard_overlap(remaining, condition)
            if overlap is not None:
                result.append((value, overlap))
            remaining = _condition_difference(remaining, condition)
            if remaining is None:
                break
        if remaining is not None:
            result.append((name, remaining))
        return list(reversed(result))

    def assign(self, destination, source, guard, *, unless_null=False):
        values = self.read(source, guard) if source.casefold() in self.values else [(source, guard)]
        if unless_null:
            values = [(value, path) for value, path in values if value.casefold() != "null"]
        history = self.values.setdefault(destination.casefold(), [])
        for value in values:
            if not history or history[-1] != value:
                history.append(value)
        return values

    def forget(self, name):
        self.values.pop(name.casefold(), None)

    def mark_bound(self, name, guard):
        guards = self.bound.setdefault(name.casefold(), [])
        if guard not in guards:
            guards.append(guard)

    def mark_slot(self, slot, role, guard):
        bindings = self.slot_roles.setdefault(slot, [])
        if (role, guard) not in bindings:
            bindings.append((role, guard))

    def role_at_slot(self, slot, guard):
        active = None
        paths = []
        for role, bound in self.slot_roles.get(slot, ()):
            overlap = guard_overlap(guard, bound)
            if overlap is None:
                continue
            if active is not None and active != role:
                return None
            active = role
            paths.extend(overlap or [[]])
        return (active, [] if [] in paths else paths) if active else None

    def unbound(self, name, guard):
        for bound in self.bound.get(name.casefold(), ()):
            guard = _condition_difference(guard, bound)
            if guard is None:
                return None
        return guard
