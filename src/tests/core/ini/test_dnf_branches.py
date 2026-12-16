"""Incremental elif/else negation must equal re-negating every earlier branch."""

import pytest

from core.ini import dnf
from core.ini.dnf import (DNF_TRUE, dnf_and, dnf_not, dnf_or, next_branch,
                          open_branch, parse_condition_dnf)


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


def test_clause_dedup_keeps_dict_equality_for_unusual_clauses():
    extra = [[{"var": "a", "value": "1", "negate": False, "note": "x"}]]
    plain = [[{"var": "a", "value": "1", "negate": False}]]

    assert dnf_and(extra, plain) == [[extra[0][0], plain[0][0]]]
    assert dnf_or(plain, plain + extra) == plain + extra
    assert dnf_and(DNF_TRUE, plain) == plain
