"""Bridge transport for repeated texture conditions and slot evidence.

Many-draw mods repeat the same few condition DNFs across every mesh's texture
variant history. Bridge mesh payloads carry them once in ``condition_table`` and
variants reference them by index; the UI expands them at the bridge boundary.
Python callers of the loaders keep receiving expanded payloads.
"""

import json

from app.mods.analysis import _VARIANT_FIELDS


def intern_variant_conditions(payload):
    """Return ``payload`` with variant conditions and slot evidence replaced by table indices.

    The input is never mutated: changed mesh entries and variant items are
    shallow copies. Payloads without either field are returned unchanged.
    """
    meshes = payload.get("meshes") if isinstance(payload, dict) else None
    if not isinstance(meshes, dict):
        return payload
    table, by_content, by_object = [], {}, {}
    slots, by_evidence = [], {}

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
        evidence = entry.get("asset_slot_evidence")
        if isinstance(evidence, list) and evidence:
            if slots and len(slots[-1]) == len(evidence) and all(a is b for a, b in zip(slots[-1], evidence)):
                changed["asset_slot_evidence"] = len(slots) - 1
            else:
                key = json.dumps(evidence, separators=(",", ":"))
                if key not in by_evidence:
                    by_evidence[key] = len(slots)
                    slots.append(evidence)
                changed["asset_slot_evidence"] = by_evidence[key]
        return {**entry, **changed} if changed else entry

    interned_meshes = {name: interned(entry) for name, entry in meshes.items()}
    if not table and not slots:
        return payload
    result = {**payload, "meshes": interned_meshes}
    if table:
        result["condition_table"] = table
    if slots:
        result["slot_evidence_table"] = slots
    return result
