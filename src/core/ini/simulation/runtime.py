"""XXMI frame samples and per-value override transitions."""

import math
from dataclasses import dataclass, replace

from .program import UNKNOWN, Timestamp, f32


@dataclass(frozen=True, slots=True)
class FrameSample:
    """Steady-clock microseconds and transition tick milliseconds for one Present."""

    present_us: int
    input_ms: int
    update_ms: int


@dataclass(frozen=True, slots=True)
class Transition:
    start: object
    target: object
    duration_ms: int
    cosine: bool
    age_ms: int


_TRANSITION = "#transition:"
_TARGETS = "#transition_targets"
_SAVED_KEY = "#active:"
_SAVED_VALUE = "#saved:"
_BUTTONS = "#buttons"


def poll_buttons(st, keys, edges, elapsed_ms):
    """Convert sampled button levels into ordered XXMI input callbacks."""
    buttons = dict(st.pop(_BUTTONS, ()))
    changed = {}
    for name, event in edges:
        direction = "back" if event in ("back", "back_up") else "down"
        changed[name, direction] = event in ("back", "down")
    events = []
    waiting = False
    for binding in sorted(buttons.keys() | changed.keys(), key=lambda item: (item[0].casefold(), item[1])):
        name, direction = binding
        raw, effective, age = buttons.get(binding, (False, False, 0))
        sampled = changed.get(binding, raw)
        spec = keys[name]
        limit = spec.delay_ms if sampled else spec.release_delay_ms
        age = 0 if sampled != raw or sampled == effective else age + elapsed_ms
        if sampled != effective and limit >= 0 and age >= limit:
            effective = sampled
            if effective or direction != "back":
                events.append((name, direction if effective else "up"))
        if sampled or effective:
            waiting |= sampled != effective
            buttons[binding] = sampled, effective, age if sampled != effective else 0
        else:
            buttons.pop(binding, None)
    if buttons:
        st[_BUTTONS] = tuple(sorted(buttons.items()))
    return events, waiting


def current_value(st, var):
    return st.get(var, 0.0 if var.startswith("@") else UNKNOWN)


def target_value(st, var):
    transition = st.get(_TRANSITION + var)
    if transition is not None and transition.duration_ms != -1:
        return transition.target
    return current_value(st, var)


def is_active(st, name):
    return _SAVED_KEY + name in st


def save_values(st, name, values):
    saved = tuple((var, target_value(st, var)) for var, _value in values)
    st[_SAVED_KEY + name] = saved
    for var, value in saved:
        slot = _SAVED_VALUE + var
        original, count = st.get(slot, (value, 0))
        st[slot] = original, count + 1


def restore_values(st, name):
    values = []
    for var, saved in st.pop(_SAVED_KEY + name):
        slot = _SAVED_VALUE + var
        original, count = st[slot]
        if count == 1:
            st.pop(slot)
            saved = original
        else:
            st[slot] = original, count - 1
        values.append((var, saved))
    return values


def schedule(st, values, duration_ms, style, age_ms):
    targets = set(st.get(_TARGETS, ()))
    for var, target in values:
        targets.add(var)
        st[_TRANSITION + var] = Transition(
            current_value(st, var), target, duration_ms, style == "cosine", age_ms)
    if targets:
        st[_TARGETS] = frozenset(targets)


def rebase_timestamps(st, seconds):
    def shift(value):
        return Timestamp(value.offset - seconds) if isinstance(value, Timestamp) else value

    for var, value in st.items():
        if isinstance(value, Timestamp):
            st[var] = shift(value)
        elif var.startswith(_TRANSITION):
            st[var] = replace(value, start=shift(value.start), target=shift(value.target))
        elif var.startswith(_SAVED_VALUE):
            st[var] = shift(value[0]), value[1]
        elif var.startswith(_SAVED_KEY):
            st[var] = tuple((saved_var, shift(saved)) for saved_var, saved in value)


def update_transitions(st, elapsed_ms):
    """Apply one tick and report whether any transition still has work."""
    pending = set()
    for var in st.pop(_TARGETS, ()):
        slot = _TRANSITION + var
        transition = st[slot]
        age = transition.age_ms + elapsed_ms
        duration = transition.duration_ms
        percent = f32(f32(age) / f32(duration)) if duration else 1.0
        if duration == -1:
            value = 3.4028234663852886e38  # XXMI's inactive transition sentinel
            del st[slot]
        elif percent >= 1.0:
            value = transition.target
            del st[slot]
        else:
            st[slot] = replace(transition, age_ms=age)
            start, target = transition.start, transition.target
            if not isinstance(start, (int, float)) or not isinstance(target, (int, float)):
                value = start if percent == 0.0 else UNKNOWN
            else:
                if transition.cosine:
                    percent = f32((1 - math.cos(percent * math.pi)) / 2)
                value = f32(f32(target * percent) + f32(start * f32(1 - percent)))
            pending.add(var)
        # XXMI writes INI parameters unconditionally but only writes a global
        # variable when the float value compares unequal (including signed zero).
        if var.startswith("@") or current_value(st, var) != value:
            st[var] = value
    if pending:
        st[_TARGETS] = frozenset(pending)
    return bool(pending)
