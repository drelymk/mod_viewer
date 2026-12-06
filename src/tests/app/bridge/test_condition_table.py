"""Bridge condition-table transport regressions with synthetic payloads."""

import copy

import pytest

from app.bridge.condition_table import intern_variant_conditions
from app.mods.analysis import _VARIANT_FIELDS


def _toggle(var, value="1"):
    return [[{"var": var, "value": value, "negate": False}]]


def _expand(payload):
    """Inverse of interning: put each referenced condition back inline."""
    table = payload["condition_table"]
    expanded = {key: value for key, value in payload.items() if key != "condition_table"}
    meshes = {}
    for name, entry in payload["meshes"].items():
        if not isinstance(entry, dict):
            meshes[name] = entry
            continue
        restored = dict(entry)
        for field in _VARIANT_FIELDS:
            if field in entry:
                restored[field] = [
                    {**item, "conditions": table[item["conditions"]]}
                    if isinstance(item, dict) and "conditions" in item else item
                    for item in entry[field]]
        meshes[name] = restored
    expanded["meshes"] = meshes
    return expanded


def test_variant_conditions_are_interned_once_and_expand_back_exactly():
    first = _toggle("toggle_a")
    second = _toggle("toggle_b")
    payload = {
        "meshes": {
            "mesh_one": {
                "texture_variants": [
                    {"conditions": first, "file": "a.dds"},
                    {"conditions": [], "file": "b.dds"},
                ],
                "normal_map_variants": [{"conditions": first, "file": "c.dds"}],
            },
            "mesh_two": {
                "light_map_variants": [
                    {"conditions": copy.deepcopy(first), "file": "d.dds"},
                    {"conditions": second, "file": "e.dds"},
                ],
            },
            "broken": {"error": "fixture failure"},
        },
        "summary": 2,
    }
    original = copy.deepcopy(payload)

    result = intern_variant_conditions(payload)

    assert payload == original
    assert result["condition_table"] == [first, [], second]
    assert result["meshes"]["mesh_two"]["light_map_variants"][0]["conditions"] == 0
    assert result["meshes"]["broken"] is payload["meshes"]["broken"]
    assert _expand(result) == original


@pytest.mark.parametrize("payload", [
    {"ok": True},
    {"error": "fixture failure"},
    {"meshes": {}},
    {"meshes": {"mesh": {"texture_variants": []}}},
])
def test_payloads_without_conditioned_variants_are_returned_unchanged(payload):
    assert intern_variant_conditions(payload) is payload
