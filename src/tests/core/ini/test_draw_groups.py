"""Resolved draw-group assembly regressions."""

import pytest

from core.geometry.draw_call import AuthoredDrawCall
from core.ini import analysis
from core.ini.draw_scan import _buffer_resource_at_draw, _partition_binding_guards

from core.ini.draw_groups import (
    _BranchCompatibility, _resolved_texture_assignments, build_draw_groups)
from core.ini.draw_scan import _run_target_name, _scan_sections_for_draws
from core.ini.sections import extract_resources, parse_sections
from tests.support.model_data import standard_component_resources
from tests.support.provenance import visible


def _toggle_group(var, value="1"):
    return [{"var": var, "value": value, "negate": False}]


def test_control_only_ini_skips_draw_scan_but_keeps_controls(monkeypatch):
    sections = parse_sections("controls.ini", text="""[Constants]
global $mode = 1
[KeyMode]
key = K
type = cycle
$mode = 0, 1
[CommandListPanel]
if $mode
ps-t1 = ResourceIcon
endif
""")
    with monkeypatch.context() as patch:
        patch.setattr(analysis, "_scan_sections_for_draws",
                      lambda *args, **kwargs: pytest.fail("unexpected draw scan"))
        result = analysis.analyze_ini(sections)
    assert result.toggles and "mode" in result.gating_vars
    assert not result.draw_groups

    # Even an override without a draw can provide a replacement for another INI.
    sections["tEXtureOverrideMap"] = ["hash = 12345678", "this = ResourceIcon"]
    result = analysis.analyze_ini(sections)
    assert "12345678" in result.texture_override_index.replacements_by_hash


def test_wide_binding_partition_preserves_guard_and_last_write():
    guards = [_toggle_group("show") + _toggle_group("mode", str(i)) for i in range(72)]
    draw = AuthoredDrawCall(3, 0, 0, binding_conditions=guards + [guards[0]])
    history = [{"resource": "base", "conditions": []},
               {"resource": "alt", "conditions": [_toggle_group("a") + _toggle_group("b")]},
               {"resource": None, "conditions": [_toggle_group("clear")]}]
    parts = _partition_binding_guards(draw, [history], {"show", "mode", "a", "b", "clear"})
    assert all(0 < len(part.conditions) <= 128 for part in parts)
    for mode in ("0", "71", "72"):
        for show in ("0", "1"):
            for a, b, clear, resource in (("0", "1", "0", "base"), ("1", "0", "0", "base"),
                                          ("1", "1", "0", "alt"), ("1", "1", "1", None)):
                state = dict(mode=mode, show=show, a=a, b=b, clear=clear)
                active = [_buffer_resource_at_draw(history, part.binding_conditions, "missing")
                          for part in parts if visible(part.conditions, state)]
                assert active == ([resource] if show == "1" and mode != "72" else [])


def test_shared_branch_compatibility_matches_uncached_resolution():
    assignments = [
        {"cond": [_toggle_group("$branch_a")], "res": "ResourceA"},
        {"cond": [_toggle_group("$branch_b")], "res": "ResourceB"},
        {"cond": [], "res": "ResourceC"},
    ]
    resolve = lambda res: res.lower() + ".dds"  # noqa: E731
    disjoint = [_toggle_group("$branch_a", "0")]
    selected = [_toggle_group("$branch_a")]
    selected_copy = [_toggle_group("$branch_a")]
    compatibility = _BranchCompatibility()

    for draw_conditions in (disjoint, selected, selected_copy, disjoint):
        cached = _resolved_texture_assignments(
            assignments, resolve, draw_conditions, compatibility)
        assert cached == _resolved_texture_assignments(assignments, resolve, draw_conditions)
    assert [item["file"] for item in cached] == ["resourceb.dds", "resourcec.dds"]
    assert [item["file"] for item in _resolved_texture_assignments(
        assignments, resolve, selected, compatibility)] == [
        "resourcea.dds", "resourceb.dds", "resourcec.dds"]


@pytest.mark.parametrize("change,accepted", [
    ("stock", True), ("guarded", True), ("legacy", True), ("unconditional", True),
    ("pixel_helper", True), ("multiple", True), ("ui_shader", True), ("compute", True),
    ("local_binder", True), ("conditional_position", True), ("input_aliases", True),
    ("wrong_phase", False), ("different_blend", True), ("alias", False), ("outgoing_alias", False),
    ("writable_buffer", False),
    ("second_writer", True), ("compute_blend", False), ("sibling", False),
    # The drawing override runs after the Blend pass skinned the stream, so its
    # helpers and shader state never change the palette.
    ("matrix", True), ("unknown_helper", True), ("local_shadow", True),
    # A packed 8-byte Blend bound to the stream indexes the same native palette.
    ("packed_blend", True),
])
def test_stock_zzz_palette_proof_retains_native_hash_only_for_supported_programs(change, accepted):
    from core.ini.binding_history_palette import binding_history_palette_sources

    text = """[TextureOverrideComponent01Blend]
hash = 33333333
handling = skip
if DRAW_TYPE == 2 || DRAW_TYPE == 4
vb1 = ResourceComponent01Texcoord
vb2 = ResourceComponent01Blend
checktextureoverride = ib
elif DRAW_TYPE == 1
vb0 = ResourceComponent01Position
vb2 = ResourceComponent01Blend
draw = 4, 0
endif
[TextureOverrideComponent01A]
hash = 22222222
match_first_index = 0
match_index_count = 3
ib = ResourceComponent01IB
drawindexed = 6, 0, 0
[ResourceComponent01Blend]
type = Buffer
stride = 32
filename = blend.buf
""" + standard_component_resources(position_stride=40) + "\n[TextureOverrideComponent01Texcoord]\nvb1 = ResourceComponent01Texcoord\n"
    if change == "guarded":
        text = text.replace("handling = skip", "if $enabled == 1\nhandling = skip\n$active = 1")
        text = text.replace("[TextureOverrideComponent01A]", "endif\n[TextureOverrideComponent01A]")
    elif change in ("legacy", "unconditional"):
        binder = ("handling = skip\nvb2 = ResourceComponent01Blend\nif DRAW_TYPE == 1\n"
                  "vb0 = ResourceComponent01Position\ndraw = 4, 0\nendif\n") if change == "legacy" else (
                  "vb0 = ResourceComponent01Position\nvb2 = ResourceComponent01Blend\nhandling = skip\ndraw = 4, 0\n")
        text = "[TextureOverrideComponent01Blend]\nhash = 33333333\n" + binder + text[text.index("[TextureOverrideComponent01A]"):]
    elif change == "wrong_phase":
        text = text.replace("checktextureoverride = ib", "post checktextureoverride = ib")
    elif change == "different_blend":
        text = text.replace("vb0 = ResourceComponent01Position\nvb2 = ResourceComponent01Blend",
                            "vb0 = ResourceComponent01Position\nvb2 = ResourceOtherBlend")
    elif change == "alias":
        text += "\n[CommandListOther]\nResourceComponent01Blend = copy ResourceOther\n"
    elif change == "outgoing_alias":
        text += "\n[CommandListOther]\nResourceOther = ref ResourceComponent01Blend\n"
    elif change == "packed_blend":
        text = text.replace("stride = 32\nfilename = blend.buf", "stride = 8\nfilename = blend.buf")
    elif change == "writable_buffer":
        text = text.replace("type = Buffer", "type = RWStructuredBuffer")
    elif change == "multiple":
        text += text.replace("Component01", "Component02").replace("component01", "component02").replace("blend.buf", "blend02.buf")
    elif change == "local_binder":
        first, rest = text.split("[TextureOverrideComponent01A]", 1)
        binder = first[first.index("handling = skip"):]
        text = "[TextureOverrideComponent01Blend]\nhash = 33333333\nrun = CommandListBinder\n[TextureOverrideComponent01A]" + rest
        text += "\n[CommandListBinder]\n" + binder
    elif change == "conditional_position":
        text = text.replace("vb0 = ResourceComponent01Position", "if $mode == 1\nvb0 = ResourceAlternatePosition\nelse\nvb0 = ResourceComponent01Position\nendif")
        text += "\n[ResourceAlternatePosition]\nfilename = alternate.buf\nstride = 40\n"
    elif change == "input_aliases":
        text += "\n[TextureOverrideOriginalPosition]\nhash = 11111111\nvb0 = ResourceComponent01Position\nvb2 = ResourceComponent01Blend\n"
    elif change == "second_writer":
        text += "\n[CommandListOther]\nvb2 = ResourceComponent01Blend\n"
    elif change == "matrix":
        text = text.replace("drawindexed = 6, 0, 0", "run = CommandListOther\ndrawindexed = 6, 0, 0")
        text += "\n[CommandListOther]\npost vs-cb0 = ResourceOther\n"
    elif change == "compute":
        text += "\n[CustomShaderOther]\ncs = shader.hlsl\n"
    elif change == "compute_blend":
        text += "\n[CustomShaderOther]\ncs-u0 = ResourceComponent01Blend\n"
    elif change == "ui_shader":
        text += "\n[CustomShaderMenu]\nvs = menu.hlsl\n"
    elif change in ("pixel_helper", "unknown_helper", "local_shadow"):
        target = r"CommandList\ZZMI\SetTextures" if change != "unknown_helper" else r"CommandList\Other\Run"
        text = text.replace("drawindexed = 6, 0, 0", f"run = {target}\ndrawindexed = 6, 0, 0")
        if change == "local_shadow":
            text += f"\n[{target}]\nrun = CommandListMissing\n"
    sections = parse_sections("source-01.ini", text=text)
    if change == "sibling":
        sections.update(parse_sections("source-02.ini", text="[CommandListOther]\n$active = 1\n"))
    from core.ini.draw_resources import _resolve_component_buffers

    resources = extract_resources(sections)
    scanned = _scan_sections_for_draws(sections, resources=resources)
    buffers = _resolve_component_buffers(scanned, resources, {}, sections=sections)
    hashes, _positions = binding_history_palette_sources(sections, resources, scanned, buffers["resolve_vertex_info"])
    if change == "multiple":
        assert len(hashes) == 2
    source = build_draw_groups(sections, extract_resources(sections))[0]["draws"][0].skinning_source
    proven = source.native_palette_hashes if source is not None else ()
    expected = ("11111111", "33333333") if change == "input_aliases" else ("33333333",)
    assert (proven == expected) is accepted, (change, hashes, proven)


@pytest.mark.parametrize("guard", ["$mode == 1", "$Ready == 1"])
@pytest.mark.parametrize("initial", [False, True])
def test_index_branch_join_keeps_sources_and_untouched_fallback(guard, initial):
    initial_ib = "ib = ResourceComponent01IB" if initial else (
        "if $mode == 0\nib = ResourceComponent01IB\nendif")
    text = f"""[TextureOverrideComponent01Position]
vb0 = ResourceComponent01Position
[TextureOverrideComponent01Texcoord]
vb1 = ResourceComponent01Texcoord
[TextureOverrideComponent01A]
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
{initial_ib}
if {guard}
run = CommandListAlternate
endif
drawindexed = 3, 0, 0
post ib = ResourceComponent01IB
post drawindexed = 3, 3, 0
[CommandListAlternate]
ib = ResourceAlternateIB
[ResourceAlternateIB]
filename = alternate.ib
format = R16_UINT
""" + standard_component_resources()
    sections = parse_sections("source-01.ini", text=text)
    draws = build_draw_groups(sections, extract_resources(sections),
                              gating_vars={"mode"})[0]["draws"]
    scanned = _scan_sections_for_draws(sections, gating_vars={"mode"})[
        "TextureOverrideComponent01A"]["draws"]
    for mode in (0, 1, 2):
        state = {"mode": str(mode)}
        expected = "component01.ib" if initial or mode == 0 else None
        if guard == "$mode == 1" and mode == 1:
            expected = "alternate.ib"
        authored = [draw for draw in scanned if draw.start == 0 and visible(draw.conditions, state)]
        assert len(authored) == 1
        assert authored[0].occurrence.ordinal == 0
        assert authored[0].index_resource == (
            "ResourceAlternateIB" if expected == "alternate.ib" else
            "ResourceComponent01IB" if expected else None)
        active = [draw for draw in draws if visible(draw.conditions, state)]
        assert [(draw.ib_file, draw.start) for draw in active] == (
            [(expected, 0)] if expected else []) + [("component01.ib", 3)]
        if expected:
            assert active[0].index_size == (2 if expected == "alternate.ib" else 4)
        assert [draw.occurrence.ordinal for draw in active] == ([0] if expected else []) + [1]
        for draw in active:
            line = text.splitlines()[draw.sources[0]["line_no"] - 1]
            assert line.endswith(f"drawindexed = 3, {draw.start}, 0")


def test_buffer_lookup_skips_expansion_for_uncovered_draw_branch(monkeypatch):
    from core.ini import draw_scan

    def unexpected_expansion(*args):
        pytest.fail("An uncovered draw alternative should rule out the write directly")

    monkeypatch.setattr(draw_scan, "_binding_difference", unexpected_expansion)
    modes = [_toggle_group("$mode", str(i)) for i in range(48)]
    history = [{"resource": "replacement", "conditions": modes}]
    draw = [modes[0], _toggle_group("$other")]
    assert draw_scan._buffer_resource_at_draw(history, draw, "base") == "base"


@pytest.mark.parametrize(("draw", "binding", "expected"), [
    ([], [], "replacement"),
    ([], ["!1"], "base"),
    (["2"], ["!1"], "replacement"),
    (["!2"], ["!1"], "base"),
    (["!2"], ["1", "!1"], "replacement"),
    (["1", "2"], ["1", "2"], "replacement"),
    (["1", "2"], ["1"], "base"),
])
def test_buffer_lookup_requires_full_guard_coverage(draw, binding, expected):
    from core.ini.draw_scan import _buffer_resource_at_draw

    def guards(values):
        return [[{"var": "$mode", "value": v.lstrip("!"), "negate": v.startswith("!")}]
                for v in values]

    history = [{"resource": "replacement", "conditions": guards(binding)}]
    assert _buffer_resource_at_draw(history, guards(draw), "base") == expected


def test_repeated_buffer_split_preserves_visibility_and_texture_order(monkeypatch):
    from core.ini import draw_scan

    sections = parse_sections("source.ini", text="""[TextureOverrideComponent01]
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
if $Mode == 1
vb0 = ResourceAlternate
endif
ps-t0 = ResourceFirst
if $Show == 1
drawindexed = 3, 0, 0
endif
ps-t0 = ResourceSecond
if $Show == 2
drawindexed = 3, 3, 0
endif
if $Mode == 1
drawindexed = 3, 6, 0
endif
vb0 = null
if $Show == 1
drawindexed = 3, 9, 0
endif
vb0 = ResourceComponent01Position
[ResourceAlternate]
filename = alternate.buf
stride = 12
[ResourceFirst]
filename = first.dds
[ResourceSecond]
filename = second.dds
""" + standard_component_resources())
    partitions = []
    partition = draw_scan._partition_binding_guards

    def record(draw, histories, visible_vars):
        partitions.append(draw.start)
        return partition(draw, histories, visible_vars)

    monkeypatch.setattr(draw_scan, "_partition_binding_guards", record)
    draws = build_draw_groups(sections, extract_resources(sections), gating_vars={"Mode", "Show"})[0]["draws"]
    assert partitions == [0, 6, 9]
    for mode in ("0", "1"):
        for show in ("1", "2"):
            active = [draw for draw in draws if visible(draw.conditions, {"Mode": mode, "Show": show})]
            assert [draw.start for draw in active] == ([0] if show == "1" else [3]) + (
                [6] if mode == "1" else []) + ([9] if show == "1" else [])
            first = active[0]
            assert first.position_file == ("alternate.buf" if mode == "1" else "component01-position.buf")
            assert first.slot_textures[-1].file == ("first.dds" if show == "1" else "second.dds")
            assert first.occurrence.ordinal == int(show) - 1
            if show == "1":
                assert active[-1].position_file is None


@pytest.mark.parametrize("switch_index", [False, True])
def test_branch_join_restores_matching_direct_vertex_slots(switch_index):
    alternate_ib = "ib = ResourceAlternateIB" if switch_index else ""
    sections = parse_sections("source-01.ini", text=f"""[TextureOverrideComponent01]
ib = ResourceComponent01IB
if $Mode == 0
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
else
{alternate_ib}
vb0 = ResourceAlternatePosition
vb1 = ResourceAlternateTexcoord
endif
drawindexed = 3, 0, 0
post vb0 = null
post drawindexed = 3, 3, 0
[ResourceAlternateIB]
filename = alternate.ib
format = R16_UINT
[ResourceAlternatePosition]
filename = alternate-position.buf
stride = 12
[ResourceAlternateTexcoord]
filename = alternate-texcoord.buf
stride = 8
""" + standard_component_resources())
    draws = build_draw_groups(sections, extract_resources(sections),
                              gating_vars={"Mode"})[0]["draws"]
    for mode in (0, 1):
        active = [draw for draw in draws if visible(draw.conditions, {"Mode": str(mode)})]
        assert len(active) == 2
        first, null = active
        assert (first.ib_file, first.position_file, first.texcoord_file) == (
            ("alternate.ib" if switch_index else "component01.ib",
             "alternate-position.buf", "alternate-texcoord.buf") if mode else
            ("component01.ib", "component01-position.buf", "component01-texcoord.buf"))
        assert null.position_file is None
        assert [draw.occurrence.ordinal for draw in active] == [0, 1]


@pytest.mark.parametrize("command", [
    "drawindexed = auto", "run = CommandListComponent01IB",
    "post drawindexed = auto", "post run = CommandListComponent01IB",
])
def test_hash_family_auto_keeps_parts_and_replacement_bindings_separate(command):
    sections = parse_sections("source-01.ini", text=f"""[TextureOverrideComponent01IB]
hash = 10101010
{command}
[CommandListComponent01IB]
drawindexed = auto
[TextureOverrideComponent01A]
hash = 10101010
match_first_index = 0
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
ps-t0 = ResourceComponent01Diffuse
[TextureOverrideComponent01B]
hash = 10101010
match_first_index = 3
ib = ResourceComponent02IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
ps-t0 = ResourceComponent02Diffuse
[TextureOverrideComponent02]
hash = 20202020
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
[TextureOverrideComponent01Unsupported]
hash = 10101010
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
drawindexed = $runtime, 0, 0
[ResourceComponent02IB]
filename = component02.ib
format = DXGI_FORMAT_R32_UINT
[ResourceComponent01Diffuse]
filename = component01-diffuse.dds
[ResourceComponent02Diffuse]
filename = component02-diffuse.dds
""" + standard_component_resources())
    groups = build_draw_groups(sections, extract_resources(sections))
    assert [group["name"] for group in groups] == ["Component01A", "Component01B"]
    draws = [group["draws"][0] for group in groups]
    assert [(draw.count, draw.start, draw.base) for draw in draws] == [
        (None, 0, 0), (None, 0, 0)]
    assert [draw.geometry_match.first_index for draw in draws] == [0, 3]
    assert [draw.ib_file for draw in draws] == ["component01.ib", "component02.ib"]
    assert [draw.texture_default_file for draw in draws] == [
        "component01-diffuse.dds", "component02-diffuse.dds"]
    for draw in draws:
        source = draw.sources[0]
        assert sections[source["section"]][0 if "run" in command else 1].strip().endswith("auto")
        assert source["occurrence"]["ordinal"] == 0
        assert source["phase"] == ("post" if command.startswith("post draw") else "pre")
        assert bool(source["occurrence"]["path"]) == ("run" in command)
        # The unresolved same-hash sibling prevents editing, not rendering.
        assert draw.auto_draw is None


def test_part_specific_auto_does_not_draw_same_hash_sibling():
    sections = parse_sections("source-01.ini", text="""[TextureOverrideComponent01A]
hash = 10101010
match_first_index = 0
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
drawindexed = auto
[TextureOverrideComponent01B]
hash = 10101010
match_first_index = 3
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
""" + standard_component_resources())
    groups = build_draw_groups(sections, extract_resources(sections))
    assert [group["name"] for group in groups] == ["Component01A"]
    assert groups[0]["draws"][0].count is None
    assert groups[0]["draws"][0].sources[0]["line_no"] == 7
    assert groups[0]["draws"][0].occurrence.ordinal == 0


def test_draw_texture_history_keeps_only_applicable_branches_in_execution_order():
    sections = parse_sections("source-01.ini", text=r"""[TextureOverrideComponent01]
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
Resource\GIMI\Diffuse = ResourceBase
if $mode == 0
Resource\GIMI\Diffuse = ResourceRed
drawindexed = 3, 0, 0
Resource\GIMI\Diffuse = ResourceBase
drawindexed = 3, 3, 0
else
drawindexed = 3, 6, 0
endif
drawindexed = 3, 9, 0

[ResourceBase]
filename = base.dds
[ResourceRed]
filename = red.dds
""" + standard_component_resources())
    draws = build_draw_groups(
        sections, extract_resources(sections), gating_vars={"mode"})[0]["draws"]

    assert [(draw.start, [item["file"] for item in draw.texture_rules("diffuse")])
            for draw in draws] == [
        (0, ["base.dds", "red.dds"]),
        (3, ["base.dds", "red.dds", "base.dds"]),
        (6, []),
        (9, ["base.dds", "red.dds", "base.dds"]),
    ]
    assert draws[2].texture_default("diffuse") == "base.dds"


def test_draw_scanner_keeps_geometry_and_texture_hash_evidence_separate():
    sections = parse_sections("source-01.ini", text="""[TextureOverrideComponent01]
hash = 0x10101010
match_first_index = 12
match_index_count = 24
Resource\\GIMI\\Diffuse = ResourceDiffuseOpaque
Resource\\GIMI\\LightMap = ResourceUnproven_33333333
ps-t1 = ResourceMystery
drawindexed = 3, 0, 0

[TextureOverrideDiffuse]
hash = 11111111
this = ResourceDiffuseOpaque

[TextureOverrideMystery]
hash = 22222222
this = ResourceMystery
""")

    draw = _scan_sections_for_draws(sections)["TextureOverrideComponent01"][
        "draws"][0]

    assert (draw.geometry_match.hash,
            draw.geometry_match.first_index,
            draw.geometry_match.index_count) == ("10101010", 12, 24)
    assert [(item.slot, item.resource, item.texture_hashes)
            for item in draw.slot_textures] == [
                (1, "ResourceMystery", ("22222222",))]
    assert draw.diffuse_variants[0]["texture_hashes"] == ("11111111",)
    assert "texture_hashes" not in draw.auxiliary_maps["light_map"]["variants"][0]


def test_texture_checks_keep_call_conditions_bound_resource_and_draw_order():
    sections = parse_sections("source-01.ini", text="""[TextureOverrideComponent01]
ps-t3 = ResourceBase
drawindexed = 3,0,0
if $mode == 1
run = CommandListCheck Part \u03a9
endif
ps-t3 = ResourceAlternate
drawindexed = 3,3,0
post checktextureoverride = ps-t6
run = CommandListUnknownRuntime
drawindexed = 3,6,0
[CommandListCheck Part \u03a9]
checktextureoverride = ps-t3
[TextureOverrideBase]
hash = 11111111
this = ResourceBase
[CommandListUnused]
checktextureoverride = ps-t8
""")
    draws = _scan_sections_for_draws(sections, gating_vars={"mode"})[
        "TextureOverrideComponent01"]["draws"]
    assert draws[0].texture_checks == []
    assert draws[1].texture_checks == [{
        "slot": 3, "resource": "ResourceBase", "texture_hashes": ("11111111",),
        "conditions": [[{"var": "mode", "value": "1", "negate": False}]],
    }]
    assert draws[1].slot_textures[0].resource == "ResourceAlternate"
    assert draws[2].texture_checks is None

    implicit = parse_sections("source-02.ini", text="""[TextureOverrideComponent01]
drawindexed = 3,0,0
[CommandListUnused]
checktextureoverride = ps-t3
""")
    assert _scan_sections_for_draws(implicit)["TextureOverrideComponent01"][
        "draws"][0].texture_checks is None
    shader_scope = parse_sections("source-01.ini", text="""[TextureOverrideComponent01]
checktextureoverride = ps-t4
drawindexed = 3,0,0
[ShaderOverrideRuntime]
run = CommandListShaderChecks
[CommandListShaderChecks]
checktextureoverride = ps-t3
""")
    assert _scan_sections_for_draws(shader_scope)["TextureOverrideComponent01"][
        "draws"][0].texture_checks is None
    for body, uncertain in (("x140 = 0", False), ("run = CommandListExternal", True)):
        shader_scope["CommandListShaderChecks"] = [body]
        checks = _scan_sections_for_draws(shader_scope)["TextureOverrideComponent01"][
            "draws"][0].texture_checks
        assert (checks is None) == uncertain
        if not uncertain:
            assert [check["slot"] for check in checks] == [4]


def test_conditional_slot_history_and_checks_keep_their_execution_state():
    text = """[TextureOverrideComponent01]
ps-t4 = ResourceBase
drawindexed = 3,0,0
if $mode == 1
ps-t4 = ResourceAlternate
endif
checktextureoverride = ps-t4
drawindexed = 3,3,0
if $mode == 1
ps-t4 = null
endif
checktextureoverride = ps-t4
drawindexed = 3,6,0
ps-t4 = ResourceReset
drawindexed = 3,9,0
[TextureOverrideBase]
hash = 11111111
this = ResourceBase
[TextureOverrideAlternate]
hash = 22222222
this = ResourceAlternate
"""
    draws = _scan_sections_for_draws(parse_sections("source-01.ini", text=text),
                                     gating_vars={"mode"})["TextureOverrideComponent01"]["draws"]
    assert [len(draw.slot_textures) for draw in draws] == [1, 2, 3, 1]
    for value, expected in (("0", "ResourceBase"), ("1", "ResourceAlternate")):
        assert next(item.resource for item in reversed(draws[1].slot_textures)
                    if visible(item.dnf, {"mode": value})) == expected
        checks = [check for check in draws[1].texture_checks
                  if visible(check["conditions"], {"mode": value})]
        assert [check["resource"] for check in checks] == [expected]
    assert draws[2].slot_textures[-1].resource is None
    # The second check sees null in mode 1; it cannot activate another override.
    assert len(draws[2].texture_checks) == len(draws[1].texture_checks) + 1
    assert draws[3].slot_textures[0].resource == "ResourceReset"
    assert draws[1].slot_textures[0].role_hint is None


@pytest.mark.parametrize("target", ["CommandListSkinTexture", r"CommandList\ZZMIv1\SkinTexture"])
def test_documented_external_texture_checks_do_not_override_local_sections(target):
    text = f"""[TextureOverrideComponent01]
run = {target}
drawindexed = 3,0,0
[TextureOverrideComponent02]
drawindexed = 3,0,0
"""
    scanned = _scan_sections_for_draws(parse_sections("source-01.ini", text=text))
    assert [check["slot"] for check in scanned["TextureOverrideComponent01"][
        "draws"][0].texture_checks] == list(range(1, 11))
    assert scanned["TextureOverrideComponent02"]["draws"][0].texture_checks == []
    local = parse_sections("source-01.ini", text=text + f"\n[{target}]\nps-t4 = ResourceOther\n")
    assert _scan_sections_for_draws(local)["TextureOverrideComponent01"][
        "draws"][0].texture_checks is None


@pytest.mark.parametrize("phase", ["", "pre ", "PoSt\t"])
def test_texture_override_index_preserves_conditions_and_resolves_files(phase):
    sections = parse_sections("source-01.ini", text=f"""[KeyStyle]
type = cycle
$Style = 0,1

[TextureOverrideComponent01]
vb0 = ResourcePosition
vb1 = ResourceTexcoord
ib = ResourceComponent01IB
drawindexed = 3, 0, 0

[TextureOverrideOriginal]
hash = 11111111
if $Style == 0
{phase}this = ResourceA ; replacement
else
{phase}this = ResourceB
endif

[ResourcePosition]
filename = position.buf
stride = 40

[ResourceTexcoord]
filename = texcoord.buf
stride = 20

[ResourceComponent01IB]
filename = component01.ib
format = DXGI_FORMAT_R32_UINT

[ResourceA]
filename = textures/a.dds

[ResourceB]
filename = textures/b.dds
""")
    scanned = _scan_sections_for_draws(sections)
    replacements = scanned.texture_override_index.replacements_by_hash[
        "11111111"]

    assert [(item.resource, item.dnf) for item in replacements] == [
        ("ResourceA", [[{
            "var": "Style", "value": "0", "negate": False}]]),
        ("ResourceB", [[{
            "var": "Style", "value": "0", "negate": True}]])]
    assert scanned.texture_override_index.hashes_by_resource == {
        "resourcea": ("11111111",), "resourceb": ("11111111",)}

    group = build_draw_groups(sections, extract_resources(sections))[0]
    resolved = group["_texture_override_index"].replacements_by_hash[
        "11111111"]
    assert [item.file for item in resolved] == [
        "textures/a.dds", "textures/b.dds"]


def test_draw_groups_keep_clean_display_names_with_shared_seen_labels():
    sections = parse_sections("source-01.ini", text="""[TextureOverrideComponent01]
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
drawindexed = 3, 0, 0
""" + standard_component_resources())
    resources = extract_resources(sections)
    seen = {}

    first = build_draw_groups(sections, resources, seen=seen)[0]
    second = build_draw_groups(sections, resources, seen=seen)[0]

    assert (first["name"], first["display_name"],
            second["name"], second["display_name"]) == (
        "Component01", "Component01", "Component01_2", "Component01")


def test_per_draw_ib_switch_uses_hash_geometry_when_component_is_unknown():
    sections = parse_sections("source-01.ini", text="""
[TextureOverride_a2a2a2a2_Position]
vb0 = Resourcea2a2a2a2Position

[TextureOverride_a2a2a2a2_Texcoord]
vb1 = Resourcea2a2a2a2Texcoord

[TextureOverride_b2b2b2b2_Position]
vb0 = Resourceb2b2b2b2Position

[TextureOverride_b2b2b2b2_Texcoord]
vb1 = Resourceb2b2b2b2Texcoord

[TextureOverride_LOD0.a2a2a2a2_6_0]
ib = Resource_LOD0.a2a2a2a2_6_0_Index
drawindexed = 3, 0, 0
ib = Resource_LOD0.b2b2b2b2_9_0_Index
vb0 = ResourceComponent01VB_b2b2b2b2_0
vb1 = Resourceb2b2b2b2Texcoord
vb2 = Resourceb2b2b2b2Blend
drawindexed = 3, 0, 0

[Resource_LOD0.a2a2a2a2_6_0_Index]
filename = a2a2a2a2-index.buf
format = DXGI_FORMAT_R32_UINT

[Resource_LOD0.b2b2b2b2_9_0_Index]
filename = b2b2b2b2-index.buf
format = DXGI_FORMAT_R32_UINT

[Resourcea2a2a2a2Position]
filename = a2a2a2a2-position.buf
stride = 40

[Resourcea2a2a2a2Texcoord]
filename = a2a2a2a2-texcoord.buf
stride = 20

[Resourceb2b2b2b2Position]
filename = b2b2b2b2-position.buf
stride = 40

[Resourceb2b2b2b2Texcoord]
filename = b2b2b2b2-texcoord.buf
stride = 20

[ResourceComponent01VB_b2b2b2b2_0]
stride = 40

[Resourceb2b2b2b2Blend]
filename = b2b2b2b2-blend.buf
stride = 32
""")
    groups = build_draw_groups(sections, extract_resources(sections))
    draws = groups[0]["draws"]

    assert [(draw.ib_file, draw.position_file, draw.texcoord_file)
            for draw in draws] == [
                ("a2a2a2a2-index.buf", "a2a2a2a2-position.buf",
                 "a2a2a2a2-texcoord.buf"),
                ("b2b2b2b2-index.buf", "b2b2b2b2-position.buf",
                 "b2b2b2b2-texcoord.buf"),
            ]


def test_per_draw_ib_switch_prefers_component_geometry_over_hash_fallback():
    sections = parse_sections("source-01.ini", text="""
[TextureOverrideComponent01]
ib = ResourceComponent01IB
drawindexed = 3, 0, 0
ib = ResourceAltComponent01IB
drawindexed = 3, 0, 0
drawindexed = 3, 3, 0

[TextureOverrideComponent01Position]
vb0 = ResourceComponent01Position

[TextureOverrideComponent01Texcoord]
vb1 = ResourceComponent01Texcoord

[TextureOverrideAltComponent01Position]
vb0 = ResourceAltComponent01Position

[TextureOverrideAltComponent01Texcoord]
vb1 = ResourceAltComponent01Texcoord

[TextureOverrideComponent01Blend]
run = CommandListComponent01Blend

[CommandListComponent01Blend]
if $frame == 0
vb0 = ResourceComponent01Frame0
elif $frame == 1
vb0 = ResourceComponent01Frame1
endif

[TextureOverrideAltComponent01Blend]
run = CommandListAltComponent01Blend

[CommandListAltComponent01Blend]
if $frame == 0
vb0 = ResourceAltComponent01Frame0
elif $frame == 1
vb0 = ResourceAltComponent01Frame1
endif

[ResourceComponent01IB]
filename = component01-index.buf
format = DXGI_FORMAT_R32_UINT

[ResourceAltComponent01IB]
filename = alt-component01-index.buf
format = DXGI_FORMAT_R32_UINT

[ResourceComponent01Position]
filename = component01-position.buf
stride = 40

[ResourceComponent01Texcoord]
filename = component01-texcoord.buf
stride = 20

[ResourceAltComponent01Position]
filename = component01-position.buf
stride = 40

[ResourceAltComponent01Texcoord]
filename = alt-component01-texcoord.buf
stride = 20

[ResourceComponent01Frame0]
filename = component01-frame-0.buf
stride = 40
[ResourceComponent01Frame1]
filename = component01-frame-1.buf
stride = 40
[ResourceAltComponent01Frame0]
filename = alt-component01-frame-0.buf
stride = 40
[ResourceAltComponent01Frame1]
filename = alt-component01-frame-1.buf
stride = 40
""")
    groups = build_draw_groups(
        sections, extract_resources(sections), animation_vars={"frame"})
    draws = groups[0]["draws"]

    assert [(draw.ib_file, draw.position_file, draw.texcoord_file)
            for draw in draws] == [
                ("component01-index.buf", "component01-position.buf", "component01-texcoord.buf"),
                ("alt-component01-index.buf", "component01-position.buf",
                 "alt-component01-texcoord.buf"),
                ("alt-component01-index.buf", "component01-position.buf",
                 "alt-component01-texcoord.buf"),
            ]
    assert [(item["ib_file"], item["position_file"], item["file"])
            for item in groups[0]["animation_vertex_bindings"]] == [
                ("component01-index.buf", "component01-position.buf", "component01-frame-0.buf"),
                ("component01-index.buf", "component01-position.buf", "component01-frame-1.buf"),
                ("alt-component01-index.buf", "component01-position.buf",
                 "alt-component01-frame-0.buf"),
                ("alt-component01-index.buf", "component01-position.buf",
                 "alt-component01-frame-1.buf"),
            ]


def test_draw_groups_resolve_the_scanner_snapshot_for_inline_execution():
    sections = parse_sections("source-01.ini", text="""[TextureOverrideComponent01]
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
hash = 0123abcd
match_first_index = 9
match_index_count = 3
if $mode == 1
run = CommandListComponent01
endif
drawindexed = 3, 3, 0

[CommandListComponent01]
vb0 = ResourceComponent01PositionAlt
vb1 = ResourceComponent01Texcoord
Resource\\GIMI\\Diffuse = ResourceComponent01Diffuse
Resource\\GIMI\\LightMap = ResourceComponent01LightMap
drawindexed = 3, 0, 0

[ResourceComponent01PositionAlt]
filename = component01-position-alt.buf
stride = 12

[ResourceComponent01Diffuse]
filename = component01-diffuse.dds

[ResourceComponent01LightMap]
filename = component01-light-map.dds
""" + standard_component_resources())
    authored = _scan_sections_for_draws(sections, gating_vars={"mode"})[
        "TextureOverrideComponent01"]["draws"]
    for mode in (0, 1):
        active = [draw for draw in authored if visible(draw.conditions, {"mode": str(mode)})]
        assert [(draw.start, draw.vertex_resources) for draw in active] == (
            [(start, {0: "ResourceComponent01PositionAlt", 1: "ResourceComponent01Texcoord"})
             for start in (0, 3)] if mode else
            [(3, {0: "ResourceComponent01Position"})])
    groups = build_draw_groups(
        sections, extract_resources(sections), gating_vars={"mode"})
    draws = groups[0]["draws"]

    assert [(item.start, item.position_file) for item in draws] == [
        (0, "component01-position-alt.buf"),
        (3, "component01-position.buf"),
        (3, "component01-position-alt.buf")]
    assert draws[0].texture_default("diffuse") == "component01-diffuse.dds"
    assert draws[0].texture_default("light_map") == "component01-light-map.dds"
    assert draws[0].texture_rules("light_map") == []
    assert draws[1].texture_default("light_map") is None
    assert (draws[0].geometry_match.hash,
            draws[0].geometry_match.first_index,
            draws[0].geometry_match.index_count) == ("0123abcd", 9, 3)


@pytest.mark.parametrize("namespace, expected", [("RabbitFX", "component01-glow.dds"), ("GIMI", None)])
def test_glow_map_emission_requires_supported_namespace(namespace, expected):
    sections = parse_sections("source-01.ini", text=r"""[TextureOverrideComponent01]
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
Resource\RabbitFX\Diffuse = ref ResourceComponent01Diffuse
Resource\RabbitFX\GlowMap = ref ResourceComponent01Glow
drawindexed = 3, 0, 0

[ResourceComponent01Diffuse]
filename = component01-diffuse.dds

[ResourceComponent01Glow]
filename = component01-glow.dds
""".replace("RabbitFX", namespace) + standard_component_resources())
    groups = build_draw_groups(sections, extract_resources(sections))

    assert groups[0]["draws"][0].texture_default("emission_map") == expected


def test_draw_groups_do_not_infer_blend_from_shared_position_provenance():
    sections = parse_sections("source-01.ini", text="""
[TextureOverridePotato]
hash = 11111111
vb0 = ResourceAlpha
vb7 = ResourceAuthoredBlendStream

[TextureOverrideBanana]
hash = 22222222
ib = ResourceIndex
vb0 = ResourceAlpha
vb1 = ResourceTexcoord
drawindexed = 3, 0, 0

[ResourceIndex]
filename = index.buf
format = DXGI_FORMAT_R32_UINT

[ResourceAlpha]
filename = position.buf
stride = 40

[ResourceTexcoord]
filename = texcoord.buf
stride = 20

[ResourceAuthoredBlendStream]
filename = skin-data.bin
stride = 32
""")

    draw = build_draw_groups(
        sections, extract_resources(sections))[0]["draws"][0]

    assert draw.skinning_source is None


def test_draw_groups_keep_draw_time_vertex_state_ordered():
    sections = parse_sections("source-01.ini", text="""
[TextureOverridePosition]
vb0 = ResourcePosition
vb4 = ResourceFallbackBlend

[TextureOverrideComponent01]
ib = ResourceIndex
vb0 = ResourcePosition
vb1 = ResourceTexcoord
drawindexed = 3, 0, 0
vb4 = ResourceDirectBlend
drawindexed = 3, 3, 0

[ResourceIndex]
filename = index.buf
format = DXGI_FORMAT_R32_UINT

[ResourcePosition]
filename = position.buf
stride = 40

[ResourceTexcoord]
filename = texcoord.buf
stride = 20

[ResourceFallbackBlend]
filename = fallback.bin
stride = 32

[ResourceDirectBlend]
filename = direct.bin
stride = 32
""")

    draws = build_draw_groups(
        sections, extract_resources(sections))[0]["draws"]

    assert draws[0].skinning_source is None
    assert draws[1].skinning_source.file == "direct.bin"
    assert draws[1].skinning_resolution["resolution_source"] == "direct"


@pytest.mark.parametrize("prefix,target,starts,suffix", [
    ("", "CommandListPart", [0, 3, 6, 9], ""),
    ("pre ", "CommandListPart", [0, 6, 3, 9], " Part 01"),
    ("post ", "CommandListPart", [3, 0, 6, 9], " Part \u03a9"),
    ("", "CustomShaderPart", [0, 6, 3, 9], " Part \u03a9"),
    ("pre ", "CustomShaderPart", [0, 6, 3, 9], ""),
    ("PoSt\t", "CustomShaderPart", [3, 0, 6, 9], " Part 01"),
    ("", "CommandListPart", [0, 3, 6, 9], " Part \u03a9"),
    ("PoSt\t", "CustomShaderPart", [3, 0, 6, 9], " Part \u03a9"),
])
def test_nested_run_phases_preserve_order_guards_and_authored_sources(
        prefix, target, starts, suffix):
    target += suffix
    nested_target = "CommandListNested" + suffix
    text = f"""[TextureOverrideComponent01]
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
post run = CommandListEmpty
if $mode == 1
{prefix}run = {target.swapcase()}   ; retain the call's authored ordinal
endif
drawindexed = 3, 3, 0
post drawindexed = 3, 9, 0
[{target}]
run = {nested_target.swapcase()}
[{nested_target}]
drawindexed = 3, 0, 0
post drawindexed = 3, 6, 0
post run = {target}
run = ResourceIgnored Block
[ResourceIgnored Block]
drawindexed = 3, 12, 0
[CommandListEmpty]
""" + standard_component_resources()
    sections = parse_sections("source-01.ini", text=text)
    draws = build_draw_groups(
        sections, extract_resources(sections), gating_vars={"mode"})[0]["draws"]

    assert [draw.start for draw in draws] == starts
    by_start = {draw.start: draw for draw in draws}
    for start, ordinal in [(0, 0), (6, 1)]:
        draw = by_start[start]
        assert draw.conditions == [[{"var": "mode", "value": "1", "negate": False}]]
        assert draw.occurrence.section == nested_target
        assert draw.occurrence.ordinal == ordinal
        assert draw.occurrence.path == (
            ("TextureOverrideComponent01", 1), (target, 0))
        source = draw.sources[0]
        assert source["ini_path"] == "source-01.ini"
        assert text.splitlines()[source["line_no"] - 1].endswith(
            f"drawindexed = 3, {start}, 0")
    assert not by_start[3].conditions
    assert not by_start[9].conditions
    assert [by_start[start].occurrence.ordinal for start in (3, 9)] == [0, 1]


@pytest.mark.parametrize("command,expected", [
    ("run = CommandListPart", "CommandListPart"),
    ("PoSt run = commandlistpart block 01  ; trailing comment", "CommandListPart Block 01"),
    ("run = CommandListPart Block 01 Missing", None),
    ("run = CommandListPart\tBlock 01", None),
    ("run = ResourceIgnored Block", None),
    ("run = ; no target", None),
])
def test_run_targets_require_the_complete_section_name(command, expected):
    lookup = {name.lower(): name for name in (
        "CommandListPart", "CommandListPart Block 01", "ResourceIgnored Block")}
    assert _run_target_name(command, lookup) == expected


def _variant_branches(lines_for):
    """Return an if/else-if chain binding one resource set per variant."""
    text = ""
    for variant in ("Base", "Alt", "Extra"):
        keyword = "if" if variant == "Base" else "else if"
        text += f"{keyword} $variant == {('Base', 'Alt', 'Extra').index(variant)}\n"
        text += "".join(f"{line.format(variant=variant)}\n" for line in lines_for)
    return text + "endif\n"


@pytest.mark.parametrize("layout", ["zzz_blend_binds_position", "gimi_command_lists"])
def test_shared_auto_draw_pairs_blend_with_its_rendered_variant(layout):
    resources = "".join(
        f"\n[ResourceComponent01{role}{variant}]\nfilename = {role.lower()}-{variant.lower()}.buf\n"
        f"stride = {stride}\n"
        for variant in ("Base", "Alt", "Extra")
        for role, stride in (("Position", 40), ("Texcoord", 20), ("Blend", 32))
    ) + "".join(
        f"\n[ResourceComponent01AIB{variant}]\nfilename = part-{variant.lower()}.ib\n"
        "format = DXGI_FORMAT_R32_UINT\n"
        for variant in ("Base", "Alt", "Extra"))
    blend_slot = 2 if layout == "zzz_blend_binds_position" else 1
    if layout == "zzz_blend_binds_position":
        # The Blend override binds every alternative, then its vb0 partner.
        binders = ("[TextureOverrideComponent01Blend]\nhash = 33333333\nhandling = skip\n"
                   + _variant_branches([f"vb{blend_slot} = ResourceComponent01Blend{{variant}}"])
                   + "if DRAW_TYPE == 1\n"
                   + _variant_branches(["vb0 = ResourceComponent01Position{variant}", "draw = 4, 0"])
                   + "endif\n")
    else:
        binders = "".join(
            f"[TextureOverrideComponent01{role}]\nhash = {hash_value}\nrun = CommandListComponent01{role}\n"
            f"[CommandListComponent01{role}]\n" + _variant_branches([line])
            for role, hash_value, line in (
                ("Position", "44444444", "vb0 = ResourceComponent01Position{variant}"),
                ("Blend", "33333333", f"vb{blend_slot} = ResourceComponent01Blend{{variant}}")))
    sections = parse_sections("source-01.ini", text=(
        "[Constants]\nglobal persist $variant = 0\n" + binders
        + "[TextureOverrideComponent01Texcoord]\nhash = 55555555\n"
        + _variant_branches(["vb1 = ResourceComponent01Texcoord{variant}"])
        + "[TextureOverrideComponent01IB]\nhash = 22222222\nhandling = skip\ndrawindexed = auto\n"
        + "[TextureOverrideComponent01A]\nhash = 22222222\nmatch_first_index = 0\n"
        + _variant_branches(["ib = ResourceComponent01AIB{variant}"])
        + resources))

    draw = build_draw_groups(sections, extract_resources(sections))[0]["draws"][0]

    # The draw's own guard cannot choose a variant, so it renders the first
    # IB/Position pair. Its weights must come from that pair's Blend, not the
    # Blend listed last in the binder.
    assert (draw.ib_file, draw.position_file) == ("part-base.ib", "position-base.buf")
    assert draw.skinning_source.file == "blend-base.buf"
    assert draw.skinning_resolution["resolution_source"] == "legacy_component"


_STREAM_SET_INI = """
[TextureOverride001]
hash = 11111111
vb0 = ref Resource001
vb2 = ref Resource002
handling = skip
draw = 4, 0

[TextureOverride002]
hash = 22222222
vb1 = ref Resource003

[TextureOverride003]
hash = 33333333
vb0 = ref Resource011
vb2 = ref Resource012
handling = skip
draw = 5, 0

[TextureOverride004]
hash = 44444444
vb1 = ref Resource013

[TextureOverride005]
hash = 55555555
handling = skip
ib = ref Resource004
drawindexed = 3, 0, 0
ib = ref Resource005
drawindexed = 3, 0, 0

[TextureOverride006]
hash = 66666666
handling = skip
ib = ref Resource014
drawindexed = 3, 0, 0

[Resource001]
stride = 40
filename = a-position.buf
[Resource002]
stride = 32
filename = a-blend.buf
[Resource003]
stride = 20
filename = a-texcoord.buf
[Resource004]
format = DXGI_FORMAT_R32_UINT
filename = a-part-one.buf
[Resource005]
format = DXGI_FORMAT_R32_UINT
filename = a-part-two.buf
[Resource011]
stride = 40
filename = b-position.buf
[Resource012]
stride = 8
filename = b-blend.buf
[Resource013]
stride = 20
filename = b-texcoord.buf
[Resource014]
format = DXGI_FORMAT_R32_UINT
filename = b-index.buf
"""


@pytest.mark.parametrize("change,expected", [
    # Each IB section's highest index ends exactly at one set's last vertex;
    # the 8-byte packed Blend at vb2 is not a second Texcoord candidate.
    ("stock", {"a": "a-position.buf", "b": "b-position.buf"}),
    # Indices that merely fit a set prove nothing.
    ("loose_fit", {"b": "b-position.buf"}),
    ("missing_texcoord", {"b": "b-position.buf"}),
    # A second Position file with the same vertex count makes it ambiguous.
    ("ambiguous_position", {"b": "b-position.buf"}),
])
def test_streamless_ib_sections_take_the_stream_set_their_indices_prove(
        tmp_path, change, expected):
    from core.mod_source import DirectoryModSource

    text = _STREAM_SET_INI
    files = {
        "a-position.buf": 4 * 40, "a-blend.buf": 4 * 32, "a-texcoord.buf": 4 * 20,
        "b-position.buf": 5 * 40, "b-blend.buf": 5 * 8, "b-texcoord.buf": 5 * 20,
    }
    indices = {"a-part-one.buf": (0, 1, 2), "a-part-two.buf": (1, 2, 3),
               "b-index.buf": (0, 2, 4)}
    if change == "loose_fit":
        indices["a-part-two.buf"] = (0, 1, 2)
    elif change == "missing_texcoord":
        del files["a-texcoord.buf"]
    elif change == "ambiguous_position":
        text += ("[TextureOverride007]\nhash = 77777777\nvb0 = ref Resource021\n"
                 "[Resource021]\nstride = 40\nfilename = other-position.buf\n")
        files["other-position.buf"] = 4 * 40
    for name, size in files.items():
        (tmp_path / name).write_bytes(bytes(size))
    for name, values in indices.items():
        (tmp_path / name).write_bytes(b"".join(
            value.to_bytes(4, "little") for value in values))
    sections = parse_sections(str(tmp_path / "source-01.ini"), text=text)
    found = []
    groups = build_draw_groups(sections, extract_resources(sections),
                               resource_source=DirectoryModSource(tmp_path),
                               diagnostics=found)

    # Only a count several files share is reported; an unmatched count is not.
    if change == "ambiguous_position":
        assert [(item["code"], item["section"], item["vertex_count"],
                 item["position_resources"], item["texcoord_resources"])
                for item in found] == [(
                    "ambiguous_vertex_streams", "TextureOverride005", 4,
                    ["Resource001", "Resource021"], ["Resource003"])]
    else:
        assert found == []
    resolved = {group["name"]: group["draws"] for group in groups}
    sections_by_set = {"a": "005", "b": "006"}
    assert set(resolved) == {sections_by_set[key] for key in expected}
    for key, position in expected.items():
        draws = resolved[sections_by_set[key]]
        assert {draw.position_file for draw in draws} == {position}
        assert {draw.texcoord_file for draw in draws} == {f"{key}-texcoord.buf"}
    if "a" in expected:
        draws = resolved["005"]
        assert [draw.ib_file for draw in draws] == ["a-part-one.buf", "a-part-two.buf"]
        # The Blend bound with the proven Position skins the inferred draws.
        assert {draw.skinning_source.file for draw in draws} == {"a-blend.buf"}


_GUARDED_STREAMS_INI = """
[Constants]
global $mode = 0
global $other = 0

[TextureOverrideVertex]
hash = 11111111
{binding}
vb1 = ref Resource003

[TextureOverrideDraw]
hash = 22222222
handling = skip
ib = ref Resource004
drawindexed = 3, 0, 0
drawindexed = 3, 0, 0

[Resource001]
stride = 40
filename = one-position.buf
[Resource002]
stride = 40
filename = two-position.buf
[Resource003]
stride = 20
filename = texcoord.buf
[Resource004]
format = DXGI_FORMAT_R32_UINT
filename = index.buf
"""


@pytest.mark.parametrize("binding,resolved", [
    # Alternatives selected by one variable: each draw repeats per file, guarded.
    ("if $mode == 0\n vb0 = ref Resource001\nelse\n vb0 = ref Resource002\nendif", True),
    ("if $mode == 0\n vb0 = ref Resource001\nelif $mode == 1\n vb0 = ref Resource002\nendif", True),
    # Guards that can hold together prove no alternative.
    ("if $mode == 0\n vb0 = ref Resource001\nendif\nif $other == 0\n vb0 = ref Resource002\nendif", False),
    # A file that is also bound unguarded is not a guarded alternative.
    ("vb0 = ref Resource001\nif $mode == 0\n vb0 = ref Resource002\nendif", False),
])
def test_exclusively_guarded_streams_become_guarded_draw_variants(tmp_path, binding, resolved):
    from core.mod_source import DirectoryModSource

    for name, size in (("one-position.buf", 3 * 40), ("two-position.buf", 3 * 40),
                       ("texcoord.buf", 3 * 20)):
        (tmp_path / name).write_bytes(bytes(size))
    (tmp_path / "index.buf").write_bytes(b"".join(
        value.to_bytes(4, "little") for value in (0, 1, 2)))
    sections = parse_sections(
        str(tmp_path / "source-01.ini"),
        text=_GUARDED_STREAMS_INI.replace("{binding}", binding))
    found = []
    groups = build_draw_groups(sections, extract_resources(sections),
                               resource_source=DirectoryModSource(tmp_path),
                               diagnostics=found)

    if not resolved:
        assert groups == []
        assert [item["code"] for item in found] == ["ambiguous_vertex_streams"]
        return
    assert found == []
    draws = groups[0]["draws"]
    assert [(draw.position_file, draw.start) for draw in draws] == [
        ("one-position.buf", 0), ("two-position.buf", 0),
        ("one-position.buf", 0), ("two-position.buf", 0)]
    # Each variant is visible only under its own stream's guard.
    first, second, third, fourth = (
        {(clause["var"], clause["value"], clause["negate"])
         for clause in draw.conditions[0]} for draw in draws)
    assert ("mode", "0", False) in first and ("mode", "0", False) not in second
    assert (first, second) == (third, fourth)
    assert len({draw.label for draw in draws}) == 4


_COMPUTE_SKIN_INI = """
[TextureOverride001]
hash = 11111111
run = CommandListSkin

[CommandListSkin]
cs-t0 = copy vs-t0
cs-t1 = copy Resource001
cs-t2 = copy Resource002
cs-u0 = copy Resource003
run = CustomShaderSkin
Resource003 = copy cs-u0
cs-u0 = null

[TextureOverride002]
hash = 22222222
handling = skip
vb0 = Resource003
vb1 = Resource004
ib = Resource005
drawindexed = 3, 0, 0

[Resource001]
stride = 40
filename = position.buf
[Resource002]
stride = 32
filename = blend.buf
[Resource003]
type = Buffer
stride = 40
[Resource004]
stride = 20
filename = texcoord.buf
[Resource005]
format = DXGI_FORMAT_R32_UINT
filename = index.buf
[Resource006]
stride = 32
filename = other-blend.buf
"""


@pytest.mark.parametrize("change,expected", [
    # The draw renders the dispatch's copied-back UAV: the dispatch's Blend skins it.
    ("stock", "blend.buf"),
    # Two dispatches with different Blends write the same output: nothing is proven.
    ("two_blends", None),
    # Without the format's handler the compute edge proves no skinning.
    ("handler_off", None),
])
def test_compute_skinned_draw_takes_its_dispatch_blend(tmp_path, change, expected):
    from core.games.handlers import HANDLER_IDS
    from core.mod_source import DirectoryModSource

    text = _COMPUTE_SKIN_INI
    if change == "two_blends":
        text += ("[CommandListSkinAlt]\ncs-t1 = copy Resource001\ncs-t2 = copy Resource006\n"
                 "cs-u0 = copy Resource003\nrun = CustomShaderSkin\nResource003 = copy cs-u0\n")
    handlers = HANDLER_IDS - {"compute_copy_skin"} if change == "handler_off" else HANDLER_IDS
    for name in ("position.buf", "blend.buf", "texcoord.buf", "index.buf", "other-blend.buf"):
        (tmp_path / name).write_bytes(bytes(96))
    sections = parse_sections(str(tmp_path / "source-01.ini"), text=text)
    groups = build_draw_groups(sections, extract_resources(sections),
                               resource_source=DirectoryModSource(tmp_path), handlers=handlers)

    [draw] = [draw for group in groups for draw in group["draws"]]
    assert draw.position_file == "position.buf"
    assert getattr(draw.skinning_source, "file", None) == expected


def test_branches_dead_under_path_assigned_values_draw_nothing():
    """Values the execution path assigned prove branches dead; unknowns never do."""
    sections = parse_sections("source-01.ini", text="""
[TextureOverride001]
hash = 11111111
$mode = 0
run = CommandListPick

[TextureOverride002]
hash = 22222222
$mode = 3
if $runtime == 1
    $mode = 0
endif
run = CommandListPick

[TextureOverride003]
hash = 33333333
$mode = 0
run = CommandList\\external\\helper
run = CommandListPick

[TextureOverride004]
hash = 44444444
$mode = 1
run = CommandListLocal
run = CommandListPick

[TextureOverride005]
hash = 55555555
if $runtime == 1
    $mode = 3
else
    $mode = 0
endif
if $mode == 3
    run = CommandListPick
endif

[CommandListLocal]
local $mode = 3

[CommandListPick]
if $mode == 3
    drawindexed = 3, 0, 0
elif $mode == 0
    drawindexed = 3, 3, 0
else
    drawindexed = 3, 6, 0
endif
""")
    scanned = _scan_sections_for_draws(sections)

    starts = {name[-3:]: [draw.start for draw in info["draws"]]
              for name, info in scanned.items() if name.startswith("TextureOverride")}
    assert starts == {
        "001": [3],  # a known value selects one branch
        "002": [0, 3],  # joined {3, 0}: the else branch is dead
        "003": [0, 3, 6],  # an unscanned call may write any variable
        "004": [6],  # a callee's local does not leak into the caller
        "005": [0],  # the guard narrows the value inside its branch
    }


def test_runtime_index_buffers_stay_unresolved_beside_a_file_backed_one(tmp_path):
    """A dominating ``ib`` binding proves the draw's IB despite runtime guards."""
    from core.mod_source import DirectoryModSource

    text = _STREAM_SET_INI.replace("""[TextureOverride006]
hash = 66666666
handling = skip
ib = ref Resource014
drawindexed = 3, 0, 0
""", """[TextureOverride006]
hash = 66666666
handling = skip
ib = ref ResourceRuntimeIB
drawindexed = 3, 0, 0
local $derived = $first == 2 && !$second
if (($first == 1) || ($third && ($second == 1))) || $derived
    if (($first == 1) || ($third && ($second == 1)))
        run = CommandListPart
    endif
endif

[CommandListPart]
if $third
    ResourceSavedIB = ref ib
    ib = ref ResourceRuntimeIB
    drawindexed = 3, 6, 0
    ib = ref ResourceSavedIB
else
    ib = ref Resource014
    drawindexed = 3, 0, 0
endif

[ResourceSavedIB]
[ResourceRuntimeIB]
type = RWBuffer
format = R32_UINT
array = 64
""")
    for name, size in {"a-position.buf": 160, "a-blend.buf": 128,
                       "a-texcoord.buf": 80, "b-position.buf": 200,
                       "b-blend.buf": 40, "b-texcoord.buf": 100}.items():
        (tmp_path / name).write_bytes(bytes(size))
    for name, values in {"a-part-one.buf": (0, 1, 2), "a-part-two.buf": (1, 2, 3),
                         "b-index.buf": (0, 2, 4)}.items():
        (tmp_path / name).write_bytes(b"".join(
            value.to_bytes(4, "little") for value in values))
    sections = parse_sections(str(tmp_path / "source-01.ini"), text=text)
    scanned = _scan_sections_for_draws(sections)["TextureOverride006"]["draws"]
    groups = build_draw_groups(sections, extract_resources(sections),
                               resource_source=DirectoryModSource(tmp_path))

    assert [(draw.start, draw.index_resource) for draw in scanned] == [
        (0, "ResourceRuntimeIB"), (6, "ResourceRuntimeIB"), (0, "Resource014")]
    draws = next(group["draws"] for group in groups if group["name"] == "006")
    assert [(draw.ib_file, draw.position_file) for draw in draws] == [
        ("b-index.buf", "b-position.buf")]


@pytest.mark.parametrize("prefix", ["", "ref "])
def test_index_buffer_assignment_accepts_the_optional_ref_keyword(prefix):
    sections = parse_sections("source-01.ini", text=f"""
[TextureOverrideWholePosition]
vb0 = ResourceWholePosition

[TextureOverrideWholeTexcoord]
vb1 = ResourceWholeTexcoord

[TextureOverrideWholeIB]
hash = 33333333
ib = {prefix}ResourceWholeIB
drawindexed = 3, 0, 0

[ResourceWholePosition]
type = Buffer
stride = 40
filename = whole-position.buf

[ResourceWholeTexcoord]
type = Buffer
stride = 20
filename = whole-texcoord.buf

[ResourceWholeIB]
format = DXGI_FORMAT_R32_UINT
filename = whole-index.buf
""")
    groups = build_draw_groups(sections, extract_resources(sections))

    assert [draw.ib_file for group in groups for draw in group["draws"]] == [
        "whole-index.buf"]


_RUN_PART = "run = CommandListPart"
_NESTED_PART = "if ib == 7001\n    run = CommandListPart\nendif"


@pytest.mark.parametrize("guard, body, part_range, extra, expected", [
    # The filter marker names the IB; FIRST_INDEX/INDEX_COUNT name its range.
    ("(DRAW_TYPE == 2 || DRAW_TYPE == 4) && ib == 7001 && @vb0 != 0", _RUN_PART,
     "FIRST_INDEX == 30 && INDEX_COUNT == 12", "", ("bbbbbbbb", 30, 12)),
    ("ib == 7001", _RUN_PART, "DRAW_TYPE == 2", "", ("bbbbbbbb", None, None)),
    ("DRAW_TYPE == 2", _NESTED_PART, "FIRST_INDEX == 30", "", ("bbbbbbbb", 30, None)),
    # An alternative, a rebound IB, an ambiguous marker or conflicting ranges prove nothing.
    ("ib == 7001 && @vb0 != 0 || DRAW_TYPE == 4", _RUN_PART, "FIRST_INDEX == 30", "", ("aaaaaaaa", None, None)),
    ("DRAW_TYPE == 2", "ib = ResourcePartIB\n" + _NESTED_PART, "FIRST_INDEX == 30", "",
     ("aaaaaaaa", None, None)),
    ("ib == 7001", _RUN_PART, "FIRST_INDEX == 30",
     "[TextureOverrideOtherIB]\nhash = cccccccc\nfilter_index = 7001", ("aaaaaaaa", None, None)),
    ("ib == 7001 && FIRST_INDEX == 30", _RUN_PART, "FIRST_INDEX == 33", "", ("aaaaaaaa", None, None)),
])
def test_ib_filter_guard_names_the_drawn_component(guard, body, part_range, extra, expected):
    sections = parse_sections("source-01.ini", text=f"""[TextureOverrideStreamBlend]
hash = aaaaaaaa
if DRAW_TYPE == 1
    vb0 = ResourceStreamPosition
elif {guard}
{body}
endif

[CommandListPart]
if {part_range}
    ib = ResourcePartIB
    drawindexed = 12, 0, 0
endif

[TextureOverridePartIB]
hash = bbbbbbbb
filter_index = 7001

{extra}

[ResourcePartIB]
type = Buffer
format = DXGI_FORMAT_R32_UINT
filename = part.ib
""")

    draw, = _scan_sections_for_draws(sections)["TextureOverrideStreamBlend"]["draws"]

    match = draw.geometry_match
    assert (match.hash, match.first_index, match.index_count) == expected


@pytest.mark.parametrize("discovery", ["static", "simulation"])
def test_inherited_toggle_streams_follow_draw_and_shared_guards(discovery):
    from core.ini.analysis import analyze_ini
    from core.ini.simulation import discover_toggles

    resources = standard_component_resources() + """
[ResourceComponent01Blend]
stride = 32
filename = component01-blend.buf
"""
    sections = parse_sections("source.ini", text="""[Constants]
global $Mode = 0
[KeyMode]
key = k
type = cycle
$Mode = 0, 1
[CommandListDefaults]
vb0 = ResourceComponent02Position
vb1 = ResourceComponent02Texcoord
[TextureOverrideGroupBlend]
hash = 11111111
if $mode == 1
    vb2 = ResourceComponent02Blend
    if DRAW_TYPE == 1
        vb0 = ResourceComponent02Position
    endif
else
    vb2 = ResourceComponent01Blend
    if DRAW_TYPE == 1
        vb0 = ResourceComponent01Position
    endif
endif
[TextureOverrideGroupTexcoord]
hash = 22222222
if $mode == 1
    vb1 = ResourceComponent02Texcoord
else
    vb1 = ResourceComponent01Texcoord
endif
[TextureOverrideGroupA]
hash = 33333333
ib = ResourceComponent01IB
drawindexed = 3, 0, 0
if $mode == 1
    ib = ResourceComponent02IB
    drawindexed = 3, 3, 0
else
    drawindexed = 3, 6, 0
endif
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
vb2 = null
drawindexed = 3, 9, 0
""" + resources + resources.replace("01", "02"))
    options = {"toggle_discovery": discover_toggles} if discovery == "simulation" else {}
    draws = analyze_ini(sections, var_prefix="scope.", **options).draw_groups[0]["draws"]
    for mode, stem, start in (("0", "component01", 6), ("1", "component02", 3)):
        shared, guarded, direct = [draw for draw in draws if visible(draw.conditions, {"scope.Mode": mode})]
        assert (shared.start, guarded.start, direct.start) == (0, start, 9)
        assert shared.ib_file == "component01.ib"
        assert guarded.ib_file == stem + ".ib"
        for draw in (shared, guarded):
            assert draw.position_file == stem + "-position.buf"
            assert draw.texcoord_file == stem + "-texcoord.buf"
            assert draw.skinning_source.file == stem + "-blend.buf"
        assert direct.position_file == "component01-position.buf"
        assert direct.texcoord_file == "component01-texcoord.buf"
        assert direct.skinning_source is None
