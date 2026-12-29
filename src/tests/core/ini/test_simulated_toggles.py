"""Toggle discovery by simulating the 3DMigoto/XXMI frame loop."""

from textwrap import dedent

import pytest

from core.ini.analysis import analyze_ini
from core.ini.sections import canonical_var_names, parse_sections
from core.ini.state import control_dependencies
from core.ini.simulation import discover_toggles, namespaced_initial_globals
from core.ini.simulation import discovery as simulation_discovery
from core.ini.simulation.machine import Machine
from core.ini.toggles import extract_toggle_keys


def _sections(text):
    return parse_sections("generated.ini", text=dedent(text))


def test_draw_copy_then_override_follows_controls_and_conditional_command():
    sections = _sections("""
        [Constants]
        global persist $mode = 1
        global persist $hide = 0
        global $part = 0
        [KeyMode]
        key = M
        type = cycle
        $mode = 0,1,2
        [KeyHide]
        key = H
        type = cycle
        $hide = 0,1
        [KeyPair]
        key = P
        run = CommandListPair
        [CommandListPair]
        if $hide == 0
            $hide = 1
            if $mode > 0
                $mode = 2
            endif
        else
            $hide = 0
            if $mode > 0
                $mode = 1
            endif
        endif
        [TextureOverrideBody]
        hash = 0a1b2c3d
        ib = ResourceBodyIB
        $part = $mode
        if $hide == 1
            $part = 3
        endif
        if $part == 1
            drawindexed = 3, 0, 0
        endif
    """)
    toggles = discover_toggles(sections, var_prefix="a:")
    pair = next(t for t in toggles.values() if t["section"] == "KeyPair")
    assert set(pair["vars"]) == {"a:mode", "a:hide"}
    assert [{"a:mode": "0", "a:hide": "0"}, {"a:mode": "0", "a:hide": "1"}] in pair["presses"]
    parsed = analyze_ini(sections, var_prefix="a:", toggle_discovery=discover_toggles)
    assert control_dependencies({"a:part"}, parsed.state_rules) == {"a:part", "a:mode", "a:hide"}
    for rule in parsed.state_rules:
        inputs = {c["var"]: c["value"] for c in rule["conditions"][0]}
        assert rule["value"] == ("3" if inputs["a:hide"] == "1" else inputs["a:mode"])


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


@pytest.mark.parametrize("extra_override", [
    pytest.param("", id="single-override"),
    pytest.param("""
        [TextureOverrideAccessory]
        hash = 0a1b2c3d
        if $used == 0
            $last_click = time
        endif
        if $\\Pack\\Master\\swapvar == 2
            vb0 = ResourceAccessoryVB
        endif
        """, id="setup-before-variant-guard"),
])
def test_pulse_flag_menu_keys_cycle_as_aligned_read_only_tuples(extra_override):
    text = _PULSE_MENU + dedent(extra_override)
    assert not extract_toggle_keys(_sections(text))
    found = _discover(text)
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


def test_matching_static_cycles_stay_editable_and_undecided_keys_fall_back():
    text = ("[Constants]\nglobal persist $a = 0\nglobal persist $b = 0\n\n"
            "[KeyEditable]\nkey = no_ctrl e\ntype = cycle\n$a = 0,1\n\n"
            "[KeyExternal]\nkey = no_ctrl x\ntype = cycle\n"
            "condition = $\\Other\\Pack\\state == 1\n$b = 0,1\n\n"
            + _body("$a == 1", "$b == 1"))
    found = _discover(text)
    assert "readonly" not in found["KeyEditable"]
    assert simulation_discovery.simulate_keys(_sections(text))["KeyExternal"][0] == "cycle"
    disabled = {"\\other\\pack\\state": "0"}
    assert simulation_discovery.simulate_keys(
        _sections(text), disabled)["KeyExternal"][0] == "inert"
    assert found["KeyExternal"]["vars"] == {"b": ["0", "1"]}
    assert "readonly" not in found["KeyExternal"]

    globals_ = namespaced_initial_globals("Other\\Pack", _sections(
        "[Constants]\nglobal persist $state = 1\nglobal $count\nlocal $temp\n"))
    assert globals_ == {"\\other\\pack\\state": "1", "\\other\\pack\\count": "0"}
    assert namespaced_initial_globals("", _sections("[Constants]\nglobal $x = 1\n")) == {}
    # Once its declared value is known the key is simulated like any other.
    assert _discover(text, mod_globals=globals_)["KeyExternal"]["vars"] == {
        "b": ["0", "1"]}


def test_editable_keys_drive_shared_visibility_dormant_at_rest():
    sections = _sections(r"""
        [Constants]
        global $first = 0
        global $second = 0
        global $visible = 0
        global $ready = 0
        [KeyFirst]
        key = x
        condition = $\Engine\enabled
        type = cycle
        $first = 0,1
        [KeySecond]
        key = y
        type = cycle
        $second = 0,1
        [TextureOverridePart]
        hash = 1234abcd
        ib = ResourcePart
        if !$ready
            run = CommandListUpdate
        endif
        if $visible
            drawindexed = 3,0,0
        endif
        [CommandListUpdate]
        if $\Engine\enabled
            $ready = 1
            $visible = 0
            if $first == 1 && $second == 1
                $visible = 1
            endif
        endif
        [Present]
        post $ready = 0
    """)
    parsed = analyze_ini(sections, var_prefix="a:", toggle_discovery=discover_toggles)
    assert parsed.toggles["a:KeyFirst"]["vars"] == {"a:first": ["0", "1"]}
    assert all("readonly" not in entry for entry in parsed.toggles.values())
    assert control_dependencies({"a:visible"}, parsed.state_rules) == {
        "a:first", "a:second", "a:visible"}
    reset, show = parsed.state_rules
    assert reset == {"var": "a:visible", "value": "0", "conditions": []}
    assert show["value"] == "1"
    assert show["conditions"] == [[
        {"var": "a:first", "value": "1", "negate": False},
        {"var": "a:second", "value": "1", "negate": False}]]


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


@pytest.mark.parametrize("host, expected", [
    ({}, True),
    ({r"\wwmiv1\wwmi_version": "0.8"}, False),
    ({r"\wwmiv1\mod_id": "-1"}, False),
])
def test_external_registration_controls_key_discovery(host, expected):
    text = r"""
[Constants]
global $active = 0
global $choice = 0
global $result = -1
global $request = 1
[Present]
if !$active
    $\WWMIv1\required_wwmi_version = $request
    run = CommandList\WWMIv1\RegisterMod
    $result = $\WWMIv1\mod_id
    if $result >= 0
        $active = 1
    endif
endif
[KeyChoice]
key = a
condition = $active
run = CommandListStep
[CommandListStep]
$choice = 1 - $choice
"""
    result = simulation_discovery.simulate_keys(_sections(text + _body("$choice == 1")), host)
    assert result["KeyChoice"][0] == ("cycle" if expected else "inert")
