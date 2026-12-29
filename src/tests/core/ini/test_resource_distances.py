"""XXMI resource comparisons and offline key discovery."""

from textwrap import dedent

import pytest

from core.ini.sections import parse_sections
from core.ini.simulation.discovery import simulate_keys
from core.ini.simulation.distances import preview_inputs
from core.ini.simulation.program import UNKNOWN, compile_expression


def _sections(text):
    return parse_sections("generated.ini", text=dedent(text))


@pytest.mark.parametrize(("reference", "expected"), [
    ("0", 64), ("ffffffffffffffff", 63), ("0000000000000001", 0),
])
def test_slot_reads_share_one_hash_and_remain_unknown_without_evidence(reference, expected):
    sections = _sections(f"""
        [FilterA]
        match_dhash = 1
        [FilterB]
        match_dhash = {reference}
        [Present]
        $a = vs-t6->HammingDistance(FilterA)
        $b = vs-t6->HammingDistance(FilterB)
    """)
    expr = compile_expression("VS-T6->HammingDistance(filterB) + 1", set())
    assert expr.evaluate({}) is UNKNOWN
    inputs = next(row for row in preview_inputs(sections) if row["@distance_vs_6_filtera"] == 0)
    assert expr.evaluate(inputs) == expected + 1


@pytest.mark.parametrize(("filters", "expected"), [
    ("match_dhash = 0xabcdef", "cycle"),
    ("match_dhash = invalid", "undecided"),
    ("match_dhash = 1\n        match_dhash = invalid", "undecided"),
    ("match_dhash = 10000000000000000", "undecided"),
])
def test_key_condition_requires_valid_filter_evidence(filters, expected):
    sections = _sections(f"""
        [Constants]
        global $mode = 0
        [FilterTest]
        {filters}
        [KeySwitch]
        key = M
        type = cycle
        condition = cs-t4->HammingDistance(FilterTest) == 0
        $mode = 0,1
    """)
    assert simulate_keys(sections)["KeySwitch"][0] == expected


def test_conflicting_preview_cycles_are_inconclusive():
    sections = _sections("""
        [Constants]
        global $x = 0
        global $y = 0
        [FilterA]
        match_dhash = 1
        [FilterB]
        match_dhash = 3
        [KeySwitch]
        key = P
        run = CommandListStep
        [CommandListStep]
        if ps-t2->HammingDistance(FilterA) == 0
            $x = 1 - $x
        elif ps-t2->HammingDistance(FilterB) == 0
            $y = 1 - $y
        endif
        [TextureOverridePart]
        hash = 12345678
        if $x || $y
            draw = 3,0
        endif
    """)
    assert simulate_keys(sections)["KeySwitch"][0] == "undecided"
