"""Key sections whose cycle is carried by commands rather than `type = cycle`."""

from textwrap import dedent

import pytest

from app.mods.controls import build_toggle_panel
from core.editing import toggle as toggle_editing
from core.ini.document import IniDocument
from core.ini.sections import parse_sections
from core.ini.toggles import extract_toggle_keys


def _keys(text, **options):
    return extract_toggle_keys(
        parse_sections("generated.ini", text=dedent(text)), **options)


def _vars(text, **options):
    return {name: info["vars"] for name, info in _keys(text, **options).items()}


_EXTERNAL_WRAP = """
[Constants]
global persist $Slot = 0

[KeyPick]
key = no_modifiers 5
condition = $\\Pack\\Master\\swapvar == 4
run = CommandListAdvance

[CommandListAdvance]
if $\\Pack\\Master\\swapvar == 4
    $Slot = $Slot + 1
    if $Slot >= 4
        $Slot = 0
    endif
endif
"""

_TWO_FLIPS = """
[KeyBoth]
key = no_modifiers 6
run = CommandListBoth

[CommandListBoth]
$A = 1 - $A
$B = 1 - $B
"""


@pytest.mark.parametrize(
    "text, expected",
    [
        pytest.param(_EXTERNAL_WRAP, {"KeyPick": {"Slot": ["0", "1", "2", "3"]}},
                     id="helper-wrap-under-external-selector"),
        pytest.param(
            """
            [KeyFlip]
            key = F1
            $Show = 1 - $Show
            """,
            {"KeyFlip": {"Show": ["0", "1"]}}, id="inline-flip"),
        pytest.param(
            """
            [KeyMod]
            key = F1
            run = CommandListStep
            [CommandListStep]
            $Mode = ($Mode + 1) % 3
            """,
            {"KeyMod": {"Mode": ["0", "1", "2"]}}, id="helper-modulo"),
        pytest.param(
            """
            [KeyLiteral]
            key = F1
            if $Pose == 0
                $Pose = 1
            elif $Pose == 1
                $Pose = 2
            else
                $Pose = 0
            endif
            """,
            {"KeyLiteral": {"Pose": ["0", "1", "2"]}}, id="inline-literal-chain"),
        pytest.param(_TWO_FLIPS, {"KeyBoth": {"A": ["0", "1"], "B": ["0", "1"]}},
                     id="aligned-multi-variable"),
        pytest.param(
            """
            [KeyChain]
            key = F1
            run = CommandListOuter
            [CommandListOuter]
            run = CommandListInner
            [CommandListInner]
            $Look = $Look + 1
            if $Look > 2
                $Look = 0
            endif
            """,
            {"KeyChain": {"Look": ["0", "1", "2"]}}, id="nested-helpers"),
    ],
)
def test_command_driven_cycles_are_discovered(text, expected):
    assert _vars(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            """
            [KeyDrift]
            key = F1
            run = CommandListMixed
            [CommandListMixed]
            $A = 1 - $A
            $B = ($B + 1) % 3
            """, id="unequal-lengths"),
        pytest.param(
            """
            [KeyHold]
            key = F1
            type = hold
            $Show = 1 - $Show
            """, id="hold-semantics"),
        pytest.param(
            """
            [KeyOpen]
            key = F1
            run = CommandListStep
            [CommandListStep]
            $Count = $Count + 1
            """, id="no-proven-wrap"),
        pytest.param(
            """
            [KeyMissing]
            key = F1
            run = CommandListAbsent
            """, id="missing-helper"),
        pytest.param(
            """
            [KeyEffect]
            key = F1
            run = CommandListSide
            [CommandListSide]
            $Show = 1 - $Show
            if $Show == 1
                $Other = 1
            endif
            """, id="side-effects"),
        pytest.param(
            """
            [KeyLocalGate]
            key = F1
            run = CommandListGated
            [CommandListGated]
            if $Open == 1
                $Show = 1 - $Show
            else
                $Show = 0
            endif
            """, id="unproven-local-selector"),
    ],
)
def test_unproven_command_cycles_stay_hidden(text):
    assert _keys(text) == {}


_TUPLE_CYCLE = """
[KeyPair]
key = F1
run = CommandListPair

[CommandListPair]
if $A == 0 && $B == 0
    $A = 1
    $B = 0
elif $A == 1 && $B == 0
    $A = 0
    $B = 1
else
    $A = 0
    $B = 0
endif
"""


def test_multi_variable_state_chains_cycle_as_one_aligned_tuple():
    assert _vars(_TUPLE_CYCLE) == {"KeyPair": {"A": ["0", "1", "0"], "B": ["0", "0", "1"]}}
    # A state outside the single loop is not a proven cycle.
    broken = _TUPLE_CYCLE.replace("else\n    $A = 0\n    $B = 0", "else\n    $A = 1\n    $B = 1")
    assert broken != _TUPLE_CYCLE
    assert _keys(broken) == {}


_BOOKKEEPING = """
[KeyMark]
key = F1
condition = $active == 1
run = CommandListMark

[CommandListMark]
if $Show == 0
    $Show = 1
else
    $Show = 0
endif
$last_slot = 3
$last_click = time
"""


def test_ui_bookkeeping_is_ignored_only_when_no_draw_reads_it():
    assert _vars(_BOOKKEEPING) == {"KeyMark": {"Show": ["0", "1"]}}
    gated = _BOOKKEEPING + """
[TextureOverrideBody]
hash = 12345678
if $last_slot == 3
    drawindexed = 3, 0, 0
endif
"""
    assert _keys(gated) == {}


def test_declared_cycle_keys_keep_their_own_path_and_prefix():
    """`type = cycle` stays authoritative; command cycles share its identity rules."""
    keys = _keys(
        """
        [KeyDeclared]
        key = F2
        type = cycle
        $Outfit = 0,1,2
        """ + _EXTERNAL_WRAP, var_prefix="Mod::", source="mod.ini")
    declared, derived = keys["Mod::KeyDeclared"], keys["Mod::KeyPick"]
    assert declared["vars"] == {"Mod::Outfit": ["0", "1", "2"]}
    assert "readonly" not in declared
    assert derived["vars"] == {"Mod::Slot": ["0", "1", "2", "3"]}
    assert (derived["section"], derived["source"], derived["key_display"]) == (
        "KeyPick", "mod.ini", "5")
    assert derived["readonly"] is True


def test_command_cycles_are_listed_but_never_rewritten():
    keys = _keys(_EXTERNAL_WRAP)
    panel = build_toggle_panel(keys, {"Slot": "3"}, gating_vars={"Slot"})
    entry = panel["KeyPick"]
    assert entry["readonly"] is True
    assert entry["vars"] == [{"var": "Slot", "values": ["0", "1", "2", "3"],
                              "default": "3"}]

    document = IniDocument.from_string(dedent(_EXTERNAL_WRAP))
    for edit in (
        lambda: toggle_editing.edit_toggle(document, "KeyPick", key_combo="6"),
        lambda: toggle_editing.delete_toggle(document, "KeyPick"),
    ):
        with pytest.raises(toggle_editing.ToggleEditError, match="type = cycle"):
            edit()
    assert document.to_string() == dedent(_EXTERNAL_WRAP)
