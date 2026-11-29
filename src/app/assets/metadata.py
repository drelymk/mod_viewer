"""Read-only conventions shared by native Asset metadata adapters."""

import re

from core.textures import TEXTURE_ROLES


ROLE_LABELS = dict(zip(TEXTURE_ROLES, (
    "Diffuse", "NormalMap", "NormalData", "LightMap", "MaterialMap", "EmissionMap")))
_ROLES = {label.casefold(): role for role, label in ROLE_LABELS.items()}


def entries(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ("objects", "components", "entries", "records"):
            if isinstance(value.get(key), list):
                return value[key]
    return []


def texture_role(label):
    return _ROLES.get(str(label).replace("_", "").replace(" ", "").casefold())


_SLOT_LABEL = re.compile(r"TextureSlot(\d+)", re.I)


def labelled_slots(row):
    """Map row index to shader slot for role-labelled entries of the primary pass.

    Metadata rows list that pass in slot order, naming unlabelled entries
    ``TextureSlotNN`` and labelled ones by role (other passes trail as
    ``...VariantNNN``). A labelled entry's slot is proven only between named
    neighbours with no hidden gap; otherwise it stays unknown.
    """
    labels = [item[0] if isinstance(item, list) and item else None for item in row]
    named = {index: int(match[1]) for index, label in enumerate(labels)
             if isinstance(label, str) and (match := _SLOT_LABEL.fullmatch(label))}
    slots = {}
    for index, label in enumerate(labels):
        if index in named or not isinstance(label, str):
            continue
        before = max((i for i in named if i < index), default=None)
        after = min((i for i in named if i > index), default=None)
        if (before is not None and after is not None
                and named[after] - named[before] == after - before):
            slots[index] = named[before] + index - before
    return slots


def authored_roles(entry, position):
    ranges = entry.get("texture_assignment_roles")
    roles = ranges.get(str(position)) if isinstance(ranges, dict) else None
    return tuple(role for role in roles if role in TEXTURE_ROLES) if isinstance(roles, list) else ()


def authored_range(entry, position):
    return bool(authored_roles(entry, position))


def authored_role(entry, position, role):
    return role in authored_roles(entry, position)
