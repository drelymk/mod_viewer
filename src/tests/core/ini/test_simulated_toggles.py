"""Toggle discovery by simulating the 3DMigoto/XXMI frame loop."""

from textwrap import dedent

import pytest

from core.ini.sections import canonical_var_names, parse_sections
from core.ini.simulation import discover_toggles, namespaced_initial_globals
from core.ini.simulation import discovery as simulation_discovery
from core.ini.simulation.machine import Machine
from core.ini.simulation.runtime import FrameSample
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


def test_draw_clock_refreshes_key_window_until_the_draw_stops():
    sections = _sections("""
        [Constants]
        global $seen = -10
        global $part = 0
        global $draw = 1

        [KeyPart]
        key = k
        condition = $seen > time - 0.05
        run = CommandListPart

        [CommandListPart]
        $part = 1 - $part

        [TextureOverrideBody]
        hash = 0a1b2c3d
        if $draw == 1
            $seen = time
            if $part == 1
                drawindexed = 10, 0, 0
            endif
        endif
    """)
    assert simulation_discovery.simulate_keys(sections)["KeyPart"] == (
        "cycle", ["part"], [(0.0,), (1.0,)])
    machine = Machine(sections, draw_sections=["textureoverridebody"],
                      draw_types=[2], work_budget=1000)
    state = machine.initial()
    machine.frame(state, press="KeyPart")
    assert state["part"] == 1
    state["draw"] = 0
    machine.frame(state, press="KeyPart")
    assert state["part"] == 0  # The previous draw is still recent.
    machine.frame(state, press="KeyPart", frame_seconds=0.1)
    assert state["part"] == 0
    state["draw"] = 1
    machine.frame(state, press="KeyPart")
    assert state["part"] == 1


def test_back_cycle_runs_pre_before_values_and_post_after_values():
    sections = _sections("""
        [Constants]
        global $part = -1
        global $before = -1
        global $after = -1

        [KeyPart]
        back = k
        type = cycle
        wrap = off
        transition = 0, 0, 0
        $part = 0, 1
        run = CommandListRead

        [CommandListRead]
        pre $before = $part
        post $after = $part
    """)
    machine = Machine(sections, draw_sections=[], draw_types=[], work_budget=1000)
    state = machine.initial()
    for expected in [(1, -1, 1), (1, 1, 1), (0, 1, 0), (0, 1, 0)]:
        machine.frame(state, press="KeyPart")
        assert (state["part"], state["before"], state["after"]) == expected


def test_strict_float_comparison_and_rounding_control_distinct_draw_states():
    text = ("[Constants]\nx = 0\nglobal $visible = 0\nglobal $plain = 0\n"
            "[KeyPart]\nkey = k\ntype = cycle\nx = 0, -0\n$plain = 0, -0\nsmart = false\n"
            "run = CommandListPart\n"
            "[CommandListPart]\npost $visible = x === -0 && $plain === 0 && 16777216 + 1 == 16777216\n"
            + _body("$visible == 1"))
    assert simulation_discovery.simulate_keys(_sections(text))["KeyPart"] == (
        "cycle", ["plain", "visible"], [(0.0, 0.0), (0.0, 1.0)])


def test_timed_presets_discover_settled_values_and_do_not_publish_intermediate_states(monkeypatch):
    text = ("[Constants]\nglobal $a = 0\n"
            "[KeyPart]\nkey = k\ntype = cycle\n$a = 0, 1\ntransition = 0, 100\n"
            + _body("$a == 1"))
    sections = _sections(text)
    assert simulation_discovery.simulate_keys(sections)["KeyPart"] == (
        "cycle", ["a"], [(0.0,), (1.0,)])
    monkeypatch.setattr("core.ini.simulation.machine.MAX_PENDING_FRAMES", 1)
    assert simulation_discovery.simulate_keys(sections)["KeyPart"][0] == "undecided"
    assert _discover(text) == extract_toggle_keys(sections)


def test_sampled_clock_matches_xxmi_draw_present_key_and_post_phases():
    sections = _sections("""
        [Constants]
        global $drawTime = 0
        global $drawFrame = 0
        global $preFrame = 0
        global $postFrame = 0
        global $keyTime = 0
        global $frameDuration = 0

        [TextureOverrideBody]
        $drawTime = time
        $drawFrame = frame_number

        [Present]
        pre $preFrame = frame_number
        post $postFrame = frame_number
        $frameDuration = frame_time

        [KeySample]
        key = k
        condition = time > 0.01
        run = CommandListSample

        [CommandListSample]
        $keyTime = time
    """)
    machine = Machine(sections, draw_sections=["textureoverridebody"], draw_types=[2],
                      work_budget=1000)
    state = machine.initial(launch_us=1_000_000)
    machine.frame(state, press="KeySample", sample=FrameSample(1_020_000, 50, 51))
    assert state["drawtime"] == 0
    assert state["keytime"] == pytest.approx(0.02)
    assert state["frameduration"] == pytest.approx(1.02)  # XXMI's previous system tick starts at zero.
    assert (state["drawframe"], state["preframe"], state["postframe"]) == (0, 0, 1)
    machine.frame(state, sample=FrameSample(1_053_000, 83, 84))
    assert state["drawtime"] == pytest.approx(0.02)
    assert state["@time"] == pytest.approx(0.053)
    assert state["frameduration"] == pytest.approx(0.033)
    assert (state["drawframe"], state["preframe"], state["postframe"]) == (1, 1, 2)


def test_timed_transitions_use_input_ticks_and_smart_cycles_match_active_targets():
    sections = _sections("""
        [Constants]
        global $linear = 0
        global $cosine = 0
        global $before = 0
        global $after = 0

        [KeyLinear]
        key = l
        type = cycle
        transition = 100
        $linear = 0, 8, 4
        run = CommandListRead

        [CommandListRead]
        pre $before = $linear
        post $after = $linear

        [KeyCosine]
        key = c
        transition = 100
        transition_type = cosine
        $cosine = 8
    """)
    machine = Machine(sections, draw_sections=[], draw_types=[], work_budget=1000)
    state = machine.initial(launch_us=0)
    both = (("KeyLinear", "down"), ("KeyCosine", "down"))
    machine.frame(state, events=both, sample=FrameSample(10_000, 100, 125))
    assert (state["before"], state["linear"], state["after"]) == (0, 2, 2)
    assert state["cosine"] == pytest.approx(1.1715729)
    machine.frame(state, sample=FrameSample(50_000, 150, 150))
    assert (state["linear"], state["cosine"], state["after"]) == (4, 4, 2)
    machine.frame(state, press="KeyLinear", sample=FrameSample(60_000, 160, 185))
    assert (state["before"], state["linear"], state["after"]) == (4, 4, 4)
    machine.frame(state, sample=FrameSample(160_000, 260, 260))
    assert (state["linear"], state["cosine"]) == (4, 8)


def test_hold_and_toggle_share_saved_targets_and_restore_in_release_order():
    text = """
        [Constants]
        global $value = 2
        global $enabled = 1
        global $releaseSaw = 0

        [KeyLatch]
        key = l
        type = toggle
        condition = $enabled == 1
        transition = 64
        release_transition = 64
        release_transition_type = cosine
        $value = 10
        run = CommandListObserve

        [CommandListObserve]
        post $releaseSaw = $value

        [KeyHold]
        key = h
        type = hold
        $value = 20

    """
    sections = _sections(dedent(text) + _body("$value == 20"))
    machine = Machine(sections, draw_sections=[], draw_types=[], work_budget=1000)
    state = machine.initial()
    machine.frame(state, press="KeyLatch")
    assert (state["value"], state["releasesaw"]) == (2, 0)
    machine.frame(state, press="KeyHold")
    assert state["value"] == 20
    machine.frame(state, events=(("KeyHold", "up"),))
    assert state["value"] == 10  # Save took the unfinished transition's target.
    state["enabled"] = 0
    machine.frame(state, press="KeyLatch")
    assert (state["value"], state["releasesaw"]) == (10, 0)
    state["enabled"] = 1
    machine.frame(state, press="KeyLatch")
    assert (state["value"], state["releasesaw"]) == (10, 10)
    machine.frame(state, frame_seconds=0.032)
    assert state["value"] == 6
    machine.frame(state, frame_seconds=0.032)
    assert state["value"] == 2

    machine.frame(state, press="KeyHold")
    machine.frame(state, press="KeyLatch")
    machine.frame(state, events=(("KeyHold", "up"),))
    assert state["value"] == 2  # The first release uses its own saved value.
    machine.frame(state, press="KeyLatch")
    machine.frame(state, frame_seconds=0.064)
    assert state["value"] == 2  # The last release uses the original global value.

    found = simulation_discovery.simulate_keys(sections)
    assert found["KeyLatch"] == ("cycle", ["value"], [(2.0,), (10.0,)])
    assert found["KeyHold"] == ("inert",)
    assert _discover(dedent(text) + _body("$value == 20"))["KeyLatch"]["readonly"]


def test_polled_hold_delay_cancels_short_presses_and_delays_releasing():
    sections = _sections("""
        [Constants]
        global $value = 0
        global $enabled = 1

        [KeyHold]
        key = h
        type = hold
        condition = $enabled == 1
        delay = 32
        release_delay = 32
        $value = 1
    """)
    machine = Machine(sections, draw_sections=[], draw_types=[], work_budget=1000)
    state = machine.initial()
    machine.frame(state, buttons=(("KeyHold", "down"),))
    machine.frame(state, buttons=(("KeyHold", "up"),))
    machine.frame(state, frame_seconds=0.064)
    assert state["value"] == 0
    machine.frame(state, buttons=(("KeyHold", "down"),))
    machine.frame(state)
    assert state["value"] == 0
    machine.frame(state)
    assert state["value"] == 1
    state["enabled"] = 0
    machine.frame(state, buttons=(("KeyHold", "up"),))
    machine.frame(state)
    assert state["value"] == 1
    machine.frame(state)
    assert state["value"] == 0


def test_activate_evaluates_full_numeric_expressions_before_the_key_is_pressed():
    sections = _sections("""
        [Constants]
        global $part = 0
        global $unset = 0

        [KeyPart]
        key = k
        $part = 1 + 2
        $unset = 1garbage
    """)
    machine = Machine(sections, draw_sections=[], draw_types=[], work_budget=1000)
    state = machine.initial()
    machine.frame(state, press="KeyPart")
    assert (state["part"], state["unset"]) == (3, 0)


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


def test_cross_ini_key_writes_keep_static_discovery():
    sections = _sections(
        "[Constants]\nglobal $Part = 0\n[KeyPart]\nkey = k\ntype = cycle\n"
        "$Part = 0,1\n$\\Pack\\other = 1\n" + _body("$Part == 1"))
    assert simulation_discovery.simulate_keys(sections)["KeyPart"][0] == "undecided"
    assert discover_toggles(sections) == extract_toggle_keys(sections)


def test_reserved_present_stays_available_to_the_preset_editor_only():
    sections = _sections(_PULSE_MENU + "\n[KeyModViewerPresent]\nkey = p\ntype = cycle\n$collar = 1\n")
    assert "KeyModViewerPresent" not in simulation_discovery.simulate_keys(sections)
    assert discover_toggles(sections)["KeyModViewerPresent"] == (
        extract_toggle_keys(sections)["KeyModViewerPresent"])
