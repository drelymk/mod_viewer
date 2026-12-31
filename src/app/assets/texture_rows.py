"""Asset texture rows: a permanent slot label first, an optional role last.

A row is ``[slot_label, extension, hash, file]`` or the same plus a texture label.
The slot label names the captured shader slot (``TextureSlot02``), another
captured pass (``TextureSlot02Variant001``) or a chosen file that was never
captured (``TextureExtra01``). It never changes once written. Only the trailing
role moves: extraction sets it where it proves a role, and a saved choice moves
it onto the row holding the chosen file.

Older metadata used the role as the first element. ``canonical_rows`` reads that
shape too, so old Assets keep loading without a manual migration.
"""

import re

from .metadata import ROLE_LABELS, texture_role


_CAPTURED = re.compile(r"TextureSlot(\d+)(Variant\d+)?", re.I)
_EXTRA = re.compile(r"TextureExtra(\d+)", re.I)


def _label(item):
    return item[0] if isinstance(item, list) and item and isinstance(item[0], str) else None


def slot_label(slot):
    return f"TextureSlot{slot:02d}"


def row_slot(item):
    """Shader slot of a primary-pass row, else None (variants and extras have none)."""
    match = _CAPTURED.fullmatch(_label(item) or "")
    return int(match[1]) if match and not match[2] else None


def is_extra(item):
    return bool(_EXTRA.fullmatch(_label(item) or ""))


def row_role(item):
    """Role from a slot-first row or a legacy role-first row."""
    label = _label(item)
    if label is None or len(item) < 3:
        return None
    if _CAPTURED.fullmatch(label) or _EXTRA.fullmatch(label):
        return texture_role(item[4]) if len(item) > 4 else None
    return texture_role(label)


def labelled_slots(row):
    """Map row index to shader slot for role-labelled entries of an old-shape row.

    Old rows list the primary pass in slot order, naming unlabelled entries
    ``TextureSlotNN`` and labelled ones by role (other passes trail as
    ``...VariantNNN``). A labelled entry's slot is proven only between named
    neighbours with no hidden gap; otherwise it stays unknown.
    """
    named = {index: slot for index, item in enumerate(row) if (slot := row_slot(item)) is not None}
    slots = {}
    for index, item in enumerate(row):
        label = _label(item)
        if label is None or not (texture_role(label) or label.casefold() == "texturecandidate"):
            continue
        before = max((i for i in named if i < index), default=None)
        after = min((i for i in named if i > index), default=None)
        if (before is not None and after is not None
                and named[after] - named[before] == after - before):
            slots[index] = named[before] + index - before
    return slots


def captured_row(texture, extension, reference):
    """The row for one extracted texture: slot label first, proven role last."""
    label = texture["role"]
    if _CAPTURED.fullmatch(label):
        return [label, extension, texture["hash"], reference]
    row = [slot_label(texture["slot"]), extension, texture["hash"], reference]
    role = texture_role(label)
    return [*row, ROLE_LABELS[role]] if role else row


def _row(label, item, role):
    row = [label, item[1], item[2], item[3] if len(item) > 3 else None]
    return [*row, ROLE_LABELS[role]] if role else row


def _order(row):
    slot = row_slot(row)
    return (0, slot) if slot is not None else (2, 0) if is_extra(row) else (1, 0)


def _same_hash(left, right):
    return bool(left and right) and str(left).casefold() == str(right).casefold()


def set_role(rows, target, role):
    """Move ``role`` onto ``target``, taking it from any row that held it."""
    for item in rows:
        if row_role(item) == role:
            del item[4:]
    if target is not None:
        del target[4:]
        target.append(ROLE_LABELS[role])


def next_extra_label(rows):
    used = {int(match[1]) for item in rows if (match := _EXTRA.fullmatch(_label(item) or ""))}
    return f"TextureExtra{next(n for n in range(1, len(used) + 2) if n not in used):02d}"


def canonical_rows(rows, *, component_metadata=True):
    """Return ``rows`` in the slot-first shape, reading either shape.

    A role row at a proven position takes that slot. A role row with no slot is a
    later choice: it moves onto the one primary-pass row with the same hash,
    otherwise it becomes a ``TextureExtra`` row. Empty role rows were explicit
    clears, recorded by the authored roles instead.
    """
    rows = rows if isinstance(rows, list) else []
    proven = labelled_slots(rows) if component_metadata else {}
    result, chosen = [], []
    for index, item in enumerate(rows):
        label = _label(item)
        if label is None or len(item) < 3:
            continue
        candidate = label.casefold() == "texturecandidate"
        role = texture_role(item[4]) if candidate and len(item) > 4 else row_role(item)
        if component_metadata and role == "normal_data":
            role = "normal_map"
        if _CAPTURED.fullmatch(label) or _EXTRA.fullmatch(label):
            row = _row(label, item, role)
            if len(item) > 4 and isinstance(item[4], str) and item[4] and not texture_role(item[4]):
                row = row[:4] + [item[4]]
            result.append(row)
            continue
        slot = proven.get(index)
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
        reference = item[3] if len(item) > 3 else None
        matches = [row for row in result if row_slot(row) is not None and _same_hash(row[2], item[2])
                   and (reference is None or row[3] == reference)]
        if len(matches) == 1 and (len(matches[0]) < 5 or row_role(matches[0]) == role):
            set_role(result, matches[0], role)
        else:
            extra = _row(next_extra_label(result), item, None)
            result.append(extra)
            set_role(result, extra, role)
    if component_metadata and (proven or chosen):
        # Order newly converted legacy roles with the corresponding slots.
        result.sort(key=_order)
    return result
