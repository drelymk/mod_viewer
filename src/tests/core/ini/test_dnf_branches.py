"""Incremental elif/else negation must equal re-negating every earlier branch."""

import pytest

from core.ini import dnf
from core.ini.dnf import (DNF_TRUE, dnf_and, dnf_not, dnf_or, next_branch,
                          open_branch, parse_branch_dnf, parse_condition_dnf)


@pytest.mark.parametrize("size, reverse", [(12, False), (128, True)])
def test_wide_repeated_disjunction_keeps_its_guard(size, reverse):
    guards = [[{"var": f"gate{i}", "value": "1", "negate": False}] for i in range(size)]
    assert dnf_and(guards, guards[::-1] if reverse else guards) == guards


def _reference_chain(branches):
    """The original per-branch formulation: re-negate all earlier branches."""
    cur = seen = branches[0]
    results = [cur]
    for branch in branches[1:]:
        cur = dnf_and(dnf_not(seen), branch)
        seen = dnf_or(seen, branch)
        results.append(cur)
    results.append(dnf_not(seen))
    return results


def _incremental_chain(branches):
    frame = open_branch(branches[0])
    results = [frame["cur"]]
    for branch in branches[1:]:
        next_branch(frame, branch)
        results.append(frame["cur"])
    next_branch(frame)
    results.append(frame["cur"])
    return results


@pytest.mark.parametrize("guards", [
    [f"$v == {value}" for value in range(12)],
    ["$a == 1 && $b == 0", "$a == 1 || $c == 2", "$a == 1 && $b == 0",
     "!($c == 2)", "$b != 1"],
    # With the lowered cap below, wide alternatives hit the growth cap.
    ["($a == 0 || $b == 0 || $c == 0) && ($d == 0 || $e == 0)",
     "($a == 1 || $b == 1 || $c == 1) && ($d == 1 || $e == 1 || $f == 1)",
     "($a == 2 || $b == 2) && ($c == 2 || $d == 2 || $e == 2 || $f == 2)",
     "$g == 1"],
], ids=["long-chain", "repeated-branch", "growth-cap"])
def test_incremental_branch_negation_matches_reference(
        request, monkeypatch, guards):
    branches = [parse_condition_dnf(guard, {}) for guard in guards]
    if request.node.callspec.id == "growth-cap":
        monkeypatch.setattr(dnf, "_MAX_DNF_GROUPS", 4)
        assert dnf_or(branches[0], branches[1]) is DNF_TRUE

    assert _incremental_chain(branches) == _reference_chain(branches)


@pytest.mark.parametrize("guards, expected_else", [
    (["$a == 1", "@ps-t3 && @ps-t4"],
     [[{"var": "a", "value": "1", "negate": True}]]),
    (["@ps-t3 && $a == 1"], DNF_TRUE),
    (["!@ps-t5 && $a == 1"], DNF_TRUE),
    (["$a == 1 || DRAW_TYPE == 1"],
     [[{"var": "a", "value": "1", "negate": True}]]),
], ids=["untraceable-elif", "untraceable-and", "negated-untraceable", "untraceable-or"])
def test_untraceable_guard_keeps_later_branches_and_nested_toggles(
        guards, expected_else):
    frame = open_branch(*parse_branch_dnf(guards[0], {}))
    for guard in guards[1:]:
        next_branch(frame, *parse_branch_dnf(guard, {}))
    next_branch(frame)

    assert frame["cur"] == expected_else


def test_elif_expands_new_inputs_only_for_surviving_assignments():
    from core.ini.path_values import PathValues

    values = PathValues(set())
    both = frozenset({0, 1})
    values.values = {"$a": both, "$b": both}
    frame = {}
    values.open(frame, [], "$a == 0")
    values.assign("$b = 9")
    values.next_branch(frame, "$b == 1 && $unknown")
    assert values.values == {"$a": {1}, "$b": {1}}
    values.next_branch(frame, "$b == 0")
    assert values.values == {"$a": {1}, "$b": {0}}
    values.next_branch(frame)
    assert values.values == {"$a": {1}, "$b": {1}}
    values.close(frame)
    assert values.values == {"$a": both, "$b": {0, 1, 9}}
