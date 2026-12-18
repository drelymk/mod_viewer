"""Toggle discovery by simulating the 3DMigoto/XXMI frame loop."""

from textwrap import dedent

import pytest

from core.ini.sections import canonical_var_names, parse_sections
from core.ini.simulation import discover_toggles, namespaced_initial_globals
from core.ini.simulation import discovery as simulation_discovery
from core.ini.simulation.machine import Machine
from core.ini.toggles import extract_toggle_keys


def _sections(text):
    return parse_sections("generated.ini", text=dedent(text))


def _discover(text, **options):
    sections = _sections(text)
    return discover_toggles(sections, canonical_vars=canonical_var_names(sections),
                            **options)


def _vars(text, **options):
    return {info["section"]: info["vars"] for info in _discover(text, **options).values()}


def _body(*gates):
    """A geometry override drawing one part per gate condition."""
    lines = ["[TextureOverrideBody]", "hash = 0a1b2c3d", "match_first_index = 0",
             "ib = ResourceBodyIB"]
    for index, gate in enumerate(gates):
        lines += [f"if {gate}", f"drawindexed = 10, {index * 10}, 0", "endif"]
    return "\n".join(lines) + "\n"


# A generated menu: keys raise a pulse flag, [Present] advances a once-per-frame
# latched slot, and a read helper maps the slot index to the outfit variables.
_PULSE_MENU = """
[Constants]
global persist $collar = 0
global persist $necklace = 1
global $flag = 0
global $used = 0
global persist $slot = 0
global $last_click = 0

[KeyCollar]
key = no_ctrl l
condition = $\\Pack\\Master\\swapvar == 2
$flag = 1

[Present]
if $\\Pack\\Master\\swapvar == 2
    $used = 0
    run = CommandListFrame
endif

[CommandListFrame]
if $flag == 1 && $used == 0
    $used = 1
    $flag = 0
    $last_click = time
    run = CommandListAdvance
endif

[CommandListAdvance]
$slot = $slot + 1
if $slot >= 4
    $slot = 0
endif
run = CommandListRead

[CommandListRead]
if $slot == 0
    $collar = 0
    $necklace = 1
elif $slot == 1
    $collar = 1
    $necklace = 1
elif $slot == 2
    $collar = 0
    $necklace = 0
else
    $collar = 1
    $necklace = 0
endif

[TextureOverrideBody]
if $\\Pack\\Master\\swapvar == 2
    hash = 0a1b2c3d
    match_first_index = 0
    ib = ResourceBodyIB
    if $collar == 1
        drawindexed = 10, 0, 0
    endif
    if $necklace == 1
        drawindexed = 10, 10, 0
    endif
endif
"""


def test_pulse_flag_menu_keys_cycle_as_aligned_read_only_tuples():
    assert not extract_toggle_keys(_sections(_PULSE_MENU))
    found = _discover(_PULSE_MENU)
    entry = found["KeyCollar"]
    # The row starts at the current outfit; bookkeeping (slot, flag, clock)
    # gates no draw and is not part of the toggle.
    assert entry["vars"] == {"collar": ["0", "1", "0", "1"],
                             "necklace": ["1", "1", "0", "0"]}
    assert entry["readonly"] is True
    assert entry["key"] == "no_ctrl l"


_CYCLE_RULES = [
    pytest.param("$a = 0,1,2\n$b = 0,1", ("$a == 1", "$b == 1"),
                 {"a": ["0", "1", "2"], "b": ["0", "1", "1"]},
                 id="exhausted-list-repeats-last"),
    pytest.param("$a = 0,1\n$b = 0", ("$b == 1",),
                 {"a": ["0", "1"], "b": ["0", "0"]}, id="reset-column-at-default"),
    pytest.param("$a = 0,1S", ("$a == 1",), {"a": ["0", "1"]}, id="sscanf-reads-leading-number"),
    pytest.param("$a = 0,1,", ("$a == 1",), {"a": ["0", "1"]}, id="trailing-comma-adds-nothing"),
    pytest.param("$a = 0,0.5", ("$a == 0.5",), {"a": ["0", "0.5"]}, id="float32-text"),
    pytest.param("$a = 0,1\ncondition = $missing == 1", ("$a == 1",), {"a": ["0", "1"]},
                 id="unparseable-condition-is-unconditional"),
]


@pytest.mark.parametrize("key_lines, gates, expected", _CYCLE_RULES)
def test_cycle_keys_follow_3dmigoto_value_rules(key_lines, gates, expected):
    text = ("[Constants]\nglobal persist $a = 0\nglobal persist $b = 0\n\n"
            f"[KeyPart]\nkey = no_ctrl k\ntype = cycle\n{key_lines}\n\n" + _body(*gates))
    entry = _discover(text)["KeyPart"]
    assert entry["vars"] == expected
    if "1S" in key_lines or "$b =" in key_lines:
        assert entry["readonly"]


_FLIP_HELPERS = [
    pytest.param("$a = 1 - $a\nif $a == 1\n$b = 1", {"a": ["0", "1"]},
                 id="unterminated-if-is-dropped"),
    pytest.param("run = CustomShaderPass\n$a = $b\n\n[CustomShaderPass]\npost $b = 1 - $a",
                 {"a": ["0", "1"], "b": ["0", "1"]}, id="shader-post-before-next-command"),
    pytest.param("endif\n$a = 1 - $a", {"a": ["0", "1"]}, id="stray-endif-is-ignored"),
    pytest.param("$a = 1 - $a\n$undeclared = 1\n$b = $undeclared", {"a": ["0", "1"]},
                 id="undeclared-assignments-are-skipped"),
]


@pytest.mark.parametrize("helper, expected", _FLIP_HELPERS)
def test_command_lists_follow_3dmigoto_parse_rules(helper, expected):
    text = ("[Constants]\nglobal persist $a = 0\nglobal persist $b = 0\n\n"
            "[KeyFlip]\nkey = no_ctrl f\nrun = CommandListFlip\n\n"
            f"[CommandListFlip]\n{helper}\n\n" + _body("$a == 1", "$b == 1"))
    assert _vars(text)["KeyFlip"] == expected


_FORM = """
[Constants]
global persist $form = 0
global persist $top = 0

[KeyForm]
key = no_ctrl 1
type = cycle
$form = 0,1

[KeyTop]
key = no_ctrl 2
type = cycle
condition = $form == 1
$top = 0,1,2

[KeyReset]
key = no_ctrl 3
type = cycle
$top = 0

[TextureOverrideBody]
hash = 0a1b2c3d
match_first_index = 0
ib = ResourceBodyIB
if $form == 1
    if $top == 1
        drawindexed = 10, 0, 0
    elif $top == 2
        drawindexed = 10, 10, 0
    endif
endif
"""


def test_key_inert_at_rest_cycles_after_its_precondition_and_reset_keys_drop():
    outcomes = simulation_discovery.simulate_keys(_sections(_FORM))
    assert outcomes["KeyTop"] == ("cycle", ["top"], [(0.0,), (1.0,), (2.0,)])
    found = _vars(_FORM)
    assert found["KeyForm"] == {"form": ["0", "1"]}
    assert found["KeyTop"] == {"top": ["0", "1", "2"]}
    # Setting fixed values is not a cycle, even though the static pattern lists it.
    assert "KeyReset" not in found


@pytest.mark.parametrize("values,frame", [
    ("0,0", ""),
    ("0,1", "[Present]\n$part = 0\n"),
])
def test_repeated_fixed_or_overwritten_presets_are_not_cycles(values, frame):
    text = ("[Constants]\nglobal $part = 0\n[KeyPart]\nkey = p\ntype = cycle\n"
            f"$part = {values}\n{frame}" + _body("$part == 1"))
    assert not _discover(text)


@pytest.mark.parametrize("default,values", [("0", "0,1,2"), ("0", "0,1,0"), ("2", "0,1,2")])
def test_nonwrapping_keys_keep_presets_even_when_the_slot_latches(default, values):
    sections = _sections(
        f"[Constants]\nglobal $Part = {default}\n[KeyPart]\nkey = k\nback = l\ntype = cycle\n"
        f"wrap = false\n$Part = {values}\n" + _body("$Part == 1"))
    assert discover_toggles(sections) == extract_toggle_keys(sections)


def test_simulated_cycle_keeps_draw_columns_added_by_the_key_command():
    text = ("[Constants]\nglobal $style = 0\nglobal $trim = 0\n"
            "[KeyStyle]\nkey = k\ntype = cycle\n$style = 0,1\nrun = CommandListTrim\n"
            "[CommandListTrim]\n$trim = 1 - $trim\n"
            + _body("$style == 1", "$trim == 1"))
    entry = _discover(text)["KeyStyle"]
    assert entry["vars"] == {"style": ["0", "1"], "trim": ["0", "1"]}
    assert entry["readonly"]


def test_key_condition_compares_fractional_literals_at_float32_precision():
    text = _PULSE_MENU.replace("global $flag = 0", "global $enabled = 0.1\nglobal $flag = 0")
    text = text.replace("condition = $\\Pack\\Master\\swapvar == 2",
                        "condition = $enabled == 0.1")
    assert _vars(text)["KeyCollar"]["collar"] == ["0", "1", "0", "1"]


@pytest.mark.parametrize("unguarded,expected", [
    pytest.param("", True, id="guarded-draws"),
    pytest.param("$ready = 1", True, id="state-only-setup"),
    pytest.param("draw = 3, 0", False, id="unguarded-draw"),
    pytest.param("ps-t0 = ResourceOther", False, id="unguarded-binding"),
])
def test_active_variant_guard_covers_draws_but_allows_state_setup(unguarded, expected):
    text = _PULSE_MENU.replace("global $flag = 0", "global $flag = 0\nglobal $ready = 0")
    text += (
        "\n[TextureOverrideOther]\nhash = 0a1b2c3d\nmatch_first_index = 30\n"
        "if $ready == 0\nrun = CommandListSetup\nendif\n"
        "if $\\Pack\\Master\\swapvar == 2\nvb0 = ResourceOtherVB\nendif\n"
        f"[CommandListSetup]\n{unguarded}\n")
    assert ("KeyCollar" in _discover(text)) is expected


def test_matching_static_cycles_stay_editable_and_undecided_keys_fall_back():
    text = ("[Constants]\nglobal persist $a = 0\nglobal persist $b = 0\n\n"
            "[KeyEditable]\nkey = no_ctrl e\ntype = cycle\n$a = 0,1\n\n"
            "[KeyExternal]\nkey = no_ctrl x\ntype = cycle\n"
            "condition = $\\Other\\Pack\\state == 1\n$b = 0,1\n\n"
            + _body("$a == 1", "$b == 1"))
    found = _discover(text)
    assert "readonly" not in found["KeyEditable"]
    # Another INI's state is unknown here: the static entry is kept unchanged.
    assert found["KeyExternal"]["vars"] == {"b": ["0", "1"]}
    assert "readonly" not in found["KeyExternal"]

    globals_ = namespaced_initial_globals("Other\\Pack", _sections(
        "[Constants]\nglobal persist $state = 1\nglobal $count\nlocal $temp\n"))
    assert globals_ == {"\\other\\pack\\state": "1", "\\other\\pack\\count": "0"}
    assert namespaced_initial_globals("", _sections("[Constants]\nglobal $x = 1\n")) == {}
    # Once its declared value is known the key is simulated like any other.
    assert _discover(text, mod_globals=globals_)["KeyExternal"]["vars"] == {
        "b": ["0", "1"]}


_COUNTERS = """
[Constants]
global persist $a = 0
global $frame = 0
global $wobble = 0

[KeyPart]
key = no_ctrl k
type = cycle
$a = 0,1,2

[Present]
$frame = $frame + 1
if $frame > 2
    $wobble = $frame * 2
endif

[TextureOverrideBody]
hash = 0a1b2c3d
match_first_index = 0
ib = ResourceBodyIB
if $a == 1
    drawindexed = 10, 0, 0
elif $a == 2
    drawindexed = 10, 10, 0
endif
"""


@pytest.mark.parametrize("disabled", ["slice", "havoc", "memo", "all"])
def test_speed_reductions_never_change_outcomes(monkeypatch, disabled):
    sections = _sections(_COUNTERS)
    expected = simulation_discovery.simulate_keys(sections)
    assert expected["KeyPart"] == ("cycle", ["a"], [(0.0,), (1.0,), (2.0,)])
    if disabled in ("slice", "all"):
        monkeypatch.setattr(Machine, "slice", lambda self, draw_vars: None)
    if disabled in ("havoc", "all"):
        # Without havoc the counter keeps every frame distinct, so the
        # settle loop reports it as volatile instead.
        monkeypatch.setattr(Machine, "havoc", lambda self, names: None)
    if disabled in ("memo", "all"):
        run = Machine.run

        def uncached(self, *args, **kwargs):
            self.memo.clear()
            return run(self, *args, **kwargs)

        monkeypatch.setattr(Machine, "run", uncached)
    assert simulation_discovery.simulate_keys(sections) == expected


def test_work_budget_falls_back_to_static_entries(monkeypatch):
    monkeypatch.setattr(simulation_discovery, "KEY_WORK_BUDGET", 1)
    text = ("[Constants]\nglobal persist $a = 0\n\n"
            "[KeyPart]\nkey = no_ctrl k\ntype = cycle\n$a = 0,1\n\n" + _body("$a == 1"))
    found = _discover(text)
    assert found["KeyPart"]["vars"] == {"a": ["0", "1"]}
    assert "readonly" not in found["KeyPart"]


@pytest.mark.parametrize("kind,assignment", [
    ("hold", "$Part = 1"),
    ("toggle", "$Part = 1"),
    ("cycle", "$Part = 0,1\n$\\Pack\\other = 1"),
])
def test_unsupported_key_semantics_keep_static_discovery(kind, assignment):
    sections = _sections(
        "[Constants]\nglobal $Part = 0\n[KeyPart]\nkey = k\n"
        f"type = {kind}\n{assignment}\n" + _body("$Part == 1"))
    assert simulation_discovery.simulate_keys(sections)["KeyPart"][0] == "undecided"
    assert discover_toggles(sections) == extract_toggle_keys(sections)


def test_reserved_present_stays_available_to_the_preset_editor_only():
    sections = _sections(_PULSE_MENU + "\n[KeyModViewerPresent]\nkey = p\ntype = cycle\n$collar = 1\n")
    assert "KeyModViewerPresent" not in simulation_discovery.simulate_keys(sections)
    assert discover_toggles(sections)["KeyModViewerPresent"] == (
        extract_toggle_keys(sections)["KeyModViewerPresent"])
