"""Draws issued by an external command list from variable-held arguments."""

import pytest

from core.ini.draw_scan import _scan_sections_for_draws
from core.ini.helper_draws import helper_draw_arguments, note_helper_assignment
from core.ini.sections import parse_sections

_HEADER = """[KeyChoice]
type = cycle
$choice = 1,2
[TextureOverrideComponent]
hash = 0badf00d
match_first_index = 0
ib = ResourceComponentIB
"""


def _scan(body, library=r"CommandList\Lib\Entry"):
    text = _HEADER + body.replace("CALL", f"run = {library}")
    sections = parse_sections("source-01.ini", text=text)
    return _scan_sections_for_draws(sections, None, {"choice"})[
        "TextureOverrideComponent"]


def _ranges(info):
    return [(draw.count, draw.start, draw.base) for draw in info["draws"]]


def test_command_list_reference_follows_nested_calls_and_resets_in_order():
    info = _scan("""
if $choice == 1
    CommandListSlot = ref CommandListPart A
    run = CommandListDispatch
    CommandListSlot = null
    run = CommandListDispatch
else
    CommandListSlot = ref CommandListPart B
    run = CommandListDispatch
endif
[CommandListDispatch]
run = CommandListSlot
[CommandListSlot]
[CommandListPart A]
drawindexed = 3,0,0
[CommandListPart B]
drawindexed = 6,3,0
""")
    assert _ranges(info) == [(3, 0, 0), (6, 3, 0)]
    assert [draw.conditions[0][0]["negate"] for draw in info["draws"]] == [False, True]


def test_external_call_draws_variable_ranges_under_their_guards():
    info = _scan(r"""$\Lib\a = 300
$\Lib\b = 0
$\Lib\c = 0
CALL
if $choice == 1
    $\Lib\a = 12
    $\Lib\b = 300
    $\Lib\c = 0
    CALL
endif
if $choice == 2
    $\Lib\a = 6
    $\Lib\b = 312
    $\Lib\c = 4
    CALL
endif
""")

    assert _ranges(info) == [(300, 0, 0), (12, 300, 0), (6, 312, 4)]
    assert not info.get("unresolved_draws")
    # The call line, never an authored drawindexed, is the draw's provenance,
    # and each call keeps its own occurrence.
    sources = [draw.source for draw in info["draws"]]
    assert len({source["line_no"] for source in sources}) == 3
    assert len({str(draw.occurrence) for draw in info["draws"]}) == 3
    assert [bool(draw.conditions) for draw in info["draws"]] == [False, True, True]
    assert {item["var"] for group in info["draws"][1].conditions
            for item in group} == {"choice"}


def test_arguments_are_consumed_and_a_later_call_draws_nothing():
    info = _scan(r"""$\Lib\a = 30
$\Lib\b = 0
$\Lib\c = 0
CALL
run = CommandList\Other\Textures
""")

    assert _ranges(info) == [(30, 0, 0)]


@pytest.mark.parametrize("assignments", [
    [r"$\Lib\a = 30", r"$\Lib\b = 0"],
    [r"$\Lib\a = 30", r"$\Lib\b = 0", r"$\Lib\c = 0", r"$\Lib\d = 0"],
    [r"$\Lib\a = 30", r"$\Other\b = 0", r"$\Lib\c = 0"],
    [r"$\Lib\a = 0", r"$\Lib\b = 0", r"$\Lib\c = 0"],
])
def test_other_shapes_draw_nothing_and_do_not_hide_the_section(assignments):
    info = _scan("\n".join(assignments) + "\nCALL\ndrawindexed = auto\n")

    assert info["draws"] == []
    assert not info.get("unresolved_draws")


@pytest.mark.parametrize("values", [
    ("31", "0", "0"), ("30", "1", "0"), ("30", "0", "-3"), ("-30", "0", "0"),
    ("3.5", "0", "0"), ("$runtime", "0", "0"),
])
def test_same_namespace_triples_that_are_not_triangle_ranges_stay_unresolved(values):
    a, b, c = values
    info = _scan("\n".join([rf"$\Lib\a = {a}", rf"$\Lib\b = {b}",
                            rf"$\Lib\c = {c}", "CALL", ""]))

    assert info["draws"] == []
    assert info["unresolved_draws"] is True


def test_branch_dependent_values_stay_unresolved():
    info = _scan(r"""if $choice == 1
    $\Lib\a = 30
endif
$\Lib\b = 0
$\Lib\c = 0
CALL
""")

    assert info["draws"] == []
    assert info["unresolved_draws"] is True


def test_helper_arguments_follow_authored_write_order():
    pending = []
    for line in (r"$\Lib\count = 9", r"local $\Lib\first = 3", r"$\Lib\count = 9",
                 r"$\Lib\base = 1", r"$plain = 4", r"$\Lib\x == 4"):
        note_helper_assignment(pending, line)
    known = {key: frozenset([float(index)])
             for index, key in zip((9, 3, 1), pending)}

    assert pending == [r"$\lib\count", r"$\lib\first", r"$\lib\base"]
    assert helper_draw_arguments(pending, known)[1] == (9, 3, 1)
