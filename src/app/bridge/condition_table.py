"""Bridge transport that sends each texture-variant condition once.

Many-draw mods repeat the same few condition DNFs across every mesh's texture
variant history. Bridge mesh payloads carry them once in ``condition_table`` and
variants reference them by index; the UI expands them at the bridge boundary.
Python callers of the loaders keep receiving expanded payloads.
"""

import json

from app.mods.analysis import _VARIANT_FIELDS


def intern_variant_conditions(payload):
    """Return ``payload`` with variant conditions replaced by table indices.

    The input is never mutated: changed mesh entries and variant items are
    shallow copies. Payloads without mesh variants are returned unchanged.
    """
    meshes = payload.get("meshes") if isinstance(payload, dict) else None
    if not isinstance(meshes, dict):
        return payload
    table, by_content, by_object = [], {}, {}

    def index_of(conditions):
        # Shared objects skip re-encoding; holding them pins their ids.
        if id(conditions) not in by_object:
            key = json.dumps(conditions, separators=(",", ":"))
            if key not in by_content:
                by_content[key] = len(table)
                table.append(conditions)
            by_object[id(conditions)] = (conditions, by_content[key])
        return by_object[id(conditions)][1]

    def interned(entry):
        if not isinstance(entry, dict):
            return entry
        changed = {
            field: [{**item, "conditions": index_of(item["conditions"])}
                    if isinstance(item, dict) and "conditions" in item else item
                    for item in entry[field]]
            for field in _VARIANT_FIELDS
            if isinstance(entry.get(field), list) and entry[field]}
        return {**entry, **changed} if changed else entry

    interned_meshes = {name: interned(entry) for name, entry in meshes.items()}
    if not table:
        return payload
    return {**payload, "meshes": interned_meshes, "condition_table": table}
