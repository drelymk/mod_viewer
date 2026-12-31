"""Checked constant-buffer merge previews follow XXMI filter semantics."""

from core.ini.analysis import analyze_ini
from core.ini.sections import parse_sections
from core.ini.simulation import discover_toggles
from core.ini.simulation.cb_filters import cb_filter_inputs
from core.ini.simulation.discovery import _draw_types, _firing_overrides
from core.ini.simulation.machine import Machine
from core.ini.simulation.program import compile_expression, f32


_INI = r"""
[Constants]
global $enabled = 1
global $detected = 0
global $ready = 0
global $a = 0
global $b = 0
global $status = 0
global persist $part = 1

[KeyPart]
key = P
type = cycle
$part = 0,1

[TextureOverrideMarker]
hash = 12345678
filter_index = 1234.5678

[CommandListBones]
if $status <= 0
    if vs-cb4 == 1234.5678
        cs-cb8 = ref vs-cb4
        cs-u6 = ResourceMain
        $\WWMIv1\custom_mesh_scale = 1.0
        run = CustomShader\WWMIv1\SkeletonMerger
        $status = 1
    elif vs-cb3 == 1234.5678 && $status == 0
        cs-cb8 = ref vs-cb3
        cs-u6 = ResourceMain
        $\WWMIv1\custom_mesh_scale = 1.0
        run = CustomShader\WWMIv1\SkeletonMerger
        $status = -1
    endif
endif
if $status == 1 && vs-cb4 == 1234.5678 && vs-cb3 == 1234.5678
    cs-cb8 = ref vs-cb3
    cs-u6 = ResourceExtra
    $\WWMIv1\custom_mesh_scale = 1.0
    run = CustomShader\WWMIv1\SkeletonMerger
    $status = 2
endif

[TextureOverrideFirst]
hash = abcdef01
match_first_index = 0
match_index_count = 3
$detected = 1
if $enabled
    checktextureoverride = vs-cb3
    checktextureoverride = vs-cb4
    if $a != 2
        $\WWMIv1\vg_offset = 0
        $\WWMIv1\vg_count = 4
        $status = $a
        run = CommandListBones
        $a = $status
    endif
endif

[TextureOverrideSecond]
hash = abcdef01
match_first_index = 3
match_index_count = 3
$detected = 1
if $enabled
    checktextureoverride = vs-cb3
    checktextureoverride = vs-cb4
    if $b != 2
        $\WWMIv1\vg_offset = 4
        $\WWMIv1\vg_count = 4
        $status = $b
        run = CommandListBones
        $b = $status
    endif
    if $ready
        ib = ResourceIndex
        vb0 = ResourcePosition
        if $part
            drawindexed = 3, 0, 0
        endif
    endif
endif

[Present]
if $detected
    if $enabled
        post $detected = 0
        if $a != 0 && $b != 0
            $ready = 1
        else
            $ready = 0
        endif
        $a = 0
        $b = 0
    endif
else
    $ready = 0
    $a = 0
    $b = 0
endif
"""


def _sections(text=_INI):
    return parse_sections("generated.ini", text=text)


def _satisfied(groups, values):
    return not groups or any(all(
        clause["var"] not in values
        or ((values[clause["var"]] == clause["value"]) != clause["negate"])
        for clause in group) for group in groups)


def test_checked_merge_publishes_ready_for_draws():
    sections = _sections()
    machine = Machine(sections, draw_sections=_firing_overrides(sections),
                      draw_types=_draw_types(sections), work_budget=2_000_000)
    state, volatile = machine.settle(machine.initial())
    assert not volatile
    assert state["ready"] == 1
    assert state["status"] == 2
    analysis = analyze_ini(sections, toggle_discovery=discover_toggles)
    assert analysis.toggles.frame_flags == {"ready"}
    assert analysis.defaults["ready"] == "1"
    assert all(rule["var"] != "ready" for rule in analysis.state_rules)
    values = dict(analysis.defaults)
    for rule in analysis.state_rules:
        if _satisfied(rule["conditions"], values):
            values[rule["var"]] = rule["value"]
    draw = analysis.section_info["TextureOverrideSecond"]["draws"][0]
    assert _satisfied(draw.conditions, values)
    values["part"] = "0"
    assert not _satisfied(draw.conditions, values)
    assert "KeyPart" in analysis.toggles


def test_filter_comparison_uses_xxmi_float_precision():
    expression = compile_expression("vs-cb4 == 1234.5678", set())
    assert expression.evaluate({"@vs-cb4": f32(1234.5678)}) == 1
    assert expression.evaluate({"@vs-cb4": f32(1234.5681)}) == 0


def test_filter_inputs_follow_slot_comparisons_and_reject_conflicts():
    sections = _sections("""
        [TextureOverrideTag]
        hash = 12345678
        filter_index = 17.25
        [TextureOverrideOther]
        hash = 87654321
        filter_index = 23.5
        [CommandListCheck]
        if 17.25 == ps-cb2 && vs-cb5 == 23.5
        endif
    """)
    assert cb_filter_inputs(sections) == {"@ps-cb2": 17.25, "@vs-cb5": 23.5}
    sections["CommandListCheck"].extend(["if ps-cb2 == 23.5", "endif"])
    assert cb_filter_inputs(sections) == {"@vs-cb5": 23.5}


def test_filter_inputs_only_use_reachable_complete_comparisons():
    sections = _sections("""
        [TextureOverrideTag]
        hash = 12345678
        filter_index = 17.25
        [TextureOverrideOther]
        hash = 87654321
        filter_index = 23.5
        [TextureOverrideDraw]
        run = CommandListCheck
        [CommandListCheck]
        if (vs-cb2) != (17.25)
        endif
        if ps-cb3 == 23.5 + 1
        endif
        [CommandListUnused]
        if vs-cb2 == 23.5
        endif
    """)
    assert cb_filter_inputs(sections, ["TextureOverrideDraw"]) == {"@vs-cb2": 17.25}


def test_key_controlled_gate_is_not_published_as_a_frame_flag():
    sections = _sections(_INI.replace("$part = 0,1", "$ready = 0,1"))
    analysis = analyze_ini(sections, toggle_discovery=discover_toggles)
    assert "ready" not in analysis.toggles.frame_flags


def test_explicit_nonmatching_cb_inputs_are_preserved():
    sections = _sections()
    machine = Machine(sections, draw_sections=_firing_overrides(sections),
                      draw_types=_draw_types(sections), work_budget=2_000_000,
                      assume={"@vs-cb3": 0, "@vs-cb4": 0})
    state, _ = machine.settle(machine.initial())
    assert state["ready"] == 0


def test_filter_preview_requires_unambiguous_metadata():
    for text in (
        _INI.replace("hash = 12345678", "hash = 12345678\nmatch_first_index = 1"),
        _INI + "\n[TextureOverrideCollision]\nhash = 12345678\nfilter_index = 9\n",
        _INI + "\n[TextureOverrideOther]\nhash = 87654321\nfilter_index = 1234.5678\n",
        _INI + "\n[TextureOverrideOther]\nhash = 87654321\nfilter_index = 1234.5678\nmatch_first_index = 1\n",
        _INI.replace("filter_index = 1234.5678", "filter_index = 1234.5678\n$enabled = 0"),
    ):
        sections = _sections(text)
        assert cb_filter_inputs(sections) == {}


def test_frame_gate_does_not_require_a_particular_merger_or_variable_name():
    sections = _sections(r"""
        [Constants]
        global $available = 0
        global $seen = 0
        global persist $part = 1
        [KeyPart]
        key = P
        type = cycle
        $part = 0,1
        [TextureOverrideTag]
        hash = 12345678
        filter_index = 17.25
        [TextureOverrideDraw]
        hash = abcdef01
        ib = ResourceIndex
        if vs-cb2 == 17.25
            $seen = 1
        endif
        if $available && $part
            drawindexed = 3, 0, 0
        else
            drawindexed = 3, 3, 0
        endif
        [Present]
        if $seen
            $available = 1
        else
            $available = 0
        endif
        $seen = 0
    """)
    analysis = analyze_ini(sections, toggle_discovery=discover_toggles)
    assert analysis.toggles.frame_flags == {"available"}
    assert "KeyPart" in analysis.toggles
    first, alternate = analysis.section_info["TextureOverrideDraw"]["draws"]
    assert _satisfied(first.conditions, analysis.defaults)
    assert not _satisfied(alternate.conditions, analysis.defaults)
    disabled = {**analysis.defaults, "part": "0"}
    assert not _satisfied(first.conditions, disabled)
    assert _satisfied(alternate.conditions, disabled)
    unavailable = {**analysis.defaults, "available": "0"}
    assert not _satisfied(first.conditions, unavailable)
    assert _satisfied(alternate.conditions, unavailable)


def test_numeric_frame_gate_without_keys_uses_its_settled_value():
    sections = _sections("""
        [Constants]
        global $mode = 0
        global $seen = 0
        [TextureOverrideTag]
        hash = 12345678
        filter_index = 17.25
        [TextureOverrideDraw]
        hash = abcdef01
        ib = ResourceIndex
        if vs-cb2 == 17.25
            $seen = 1
        endif
        if $mode == 2
            drawindexed = 3, 0, 0
        else
            drawindexed = 3, 3, 0
        endif
        [Present]
        if $seen
            $mode = 2
        else
            $mode = 0
        endif
        $seen = 0
    """)
    analysis = analyze_ini(sections, var_prefix="mod:", toggle_discovery=discover_toggles)
    assert analysis.toggles.frame_values == {"mode": "2"}
    assert analysis.defaults["mod:mode"] == "2"
    first, alternate = analysis.section_info["TextureOverrideDraw"]["draws"]
    assert _satisfied(first.conditions, analysis.defaults)
    assert not _satisfied(alternate.conditions, analysis.defaults)
