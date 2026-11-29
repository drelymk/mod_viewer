"""WWMI Metadata texture rows: a permanent slot label first, an optional role last.

A row is ``[slot_label, extension, hash, file]`` or the same plus a trailing role
label. The slot label names the captured shader slot (``TextureSlot02``), another
captured pass (``TextureSlot02Variant001``) or a chosen file that was never
captured (``TextureExtra01``). It never changes once written. Only the trailing
role moves: extraction sets it where it proves a role, and a saved choice moves
it onto the row holding the chosen file.

Older Metadata used the role as the first element. ``canonical_rows`` reads that
shape too, so old Assets keep loading and migration is one function.
"""

import re

from .metadata import ROLE_LABELS, labelled_slots, texture_role


_CAPTURED = re.compile(r"TextureSlot(\d+)(Variant\d+)?", re.I)
_EXTRA = re.compile(r"TextureExtra\d+", re.I)


def slot_label(slot):
    return f"TextureSlot{slot:02d}"


def role_label(role):
    """The label a role takes in WWMI metadata (normal data is a NormalMap)."""
    return ROLE_LABELS["normal_map" if role == "normal_data" else role]


def is_row_label(label):
    return isinstance(label, str) and bool(_CAPTURED.fullmatch(label) or _EXTRA.fullmatch(label))


def row_slot(item):
    """Shader slot of a primary-pass row, else None (variants and extras have none)."""
    match = _CAPTURED.fullmatch(item[0]) if isinstance(item, list) and item and isinstance(item[0], str) else None
    return int(match[1]) if match and not match[2] else None


def is_extra(item):
    return isinstance(item, list) and bool(item) and isinstance(item[0], str) and bool(_EXTRA.fullmatch(item[0]))


def row_role(item):
    """Role key carried by a new-shape row's trailing label, else None."""
    return texture_role(item[4]) if isinstance(item, list) and len(item) > 4 else None


def captured_row(texture, extension, reference):
    """The row for one extracted texture: slot label first, proven role last."""
    label = texture["role"]
    if _CAPTURED.fullmatch(label):
        return [label, extension, texture["hash"], reference]
    row = [slot_label(texture["slot"]), extension, texture["hash"], reference]
    return [*row, role_label(texture_role(label))] if texture_role(label) else row


def _row(label, item, role):
    row = [label, item[1], item[2], item[3] if len(item) > 3 else None]
    return [*row, role_label(role)] if role else row


def _order(row):
    slot = row_slot(row)
    return (0, slot) if slot is not None else (2, 0) if is_extra(row) else (1, 0)


def _same_hash(left, right):
    return bool(left and right) and str(left).casefold() == str(right).casefold()


def set_role(rows, target, role):
    """Move ``role`` onto ``target``, taking it from any row that held it."""
    for item in rows:
        if len(item) > 4 and texture_role(item[4]) == texture_role(role_label(role)):
            del item[4:]
    if target is not None:
        del target[4:]
        target.append(role_label(role))


def next_extra_label(rows):
    used = {int(label[len("TextureExtra"):]) for label in (r[0] for r in rows) if _EXTRA.fullmatch(label)}
    return f"TextureExtra{next(n for n in range(1, len(used) + 2) if n not in used):02d}"


def canonical_rows(rows, *, slot_of=None, drop_unmatched=False):
    """Return ``rows`` in the slot-first shape, reading either shape.

    A role row at a proven position takes that slot (``slot_of(index, item)`` may
    prove it from an extraction log instead). A role row with no slot is a later
    choice: it moves onto the one primary-pass row with the same hash, otherwise
    it becomes an ``TextureExtra`` row, or is dropped with ``drop_unmatched``.
    Empty role rows were explicit clears, recorded by the authored roles instead.
    """
    rows = rows if isinstance(rows, list) else []
    proven = labelled_slots(rows)
    result, chosen = [], []
    for index, item in enumerate(rows):
        if not isinstance(item, list) or len(item) < 3 or not isinstance(item[0], str):
            continue
        label = item[0]
        if is_row_label(label):
            result.append(_row(label, item, row_role(item)))
            continue
        candidate = label.casefold() == "texturecandidate"
        role = row_role(item) if candidate else texture_role(label)
        slot = proven.get(index)
        if slot is None and slot_of is not None:
            slot = slot_of(index, item)
        if slot is not None:
            held = next((row for row in result if row[0] == slot_label(slot)), None)
            if held is None:
                result.append(_row(slot_label(slot), item, role))
            elif role and len(held) < 5 and _same_hash(held[2], item[2]):
                set_role(result, held, role)
        elif role and not candidate:
            if item[2] or (len(item) > 3 and item[3]):
                chosen.append((role, item))
        else:
            # A record without a role or a provable slot stays as hash evidence.
            result.append(_row(label, item, None))
    for role, item in chosen:
        matches = [row for row in result if row_slot(row) is not None and _same_hash(row[2], item[2])]
        if len(matches) == 1 and (len(matches[0]) < 5 or row_role(matches[0]) == role):
            set_role(result, matches[0], role)
        elif not drop_unmatched:
            extra = _row(next_extra_label(result), item, None)
            result.append(extra)
            set_role(result, extra, role)
    # Primary slots ascend, then other passes, then chosen files; ties keep order.
    result.sort(key=_order)
    return result
