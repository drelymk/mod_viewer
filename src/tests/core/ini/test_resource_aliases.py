from dataclasses import replace

import pytest

from core.ini.draw_groups import build_draw_groups
from core.ini.draw_scan import _scan_sections_for_draws
from core.ini.sections import extract_resources, parse_sections
from core.ini.simulation.textures import replay_slots
from tests.support.model_data import standard_component_resources
from tests.support.provenance import visible


def test_semantic_resource_clear_preserves_bound_texture(tmp_path):
    sections = parse_sections(str(tmp_path / "mod.ini"), text=r"""
[TextureOverridePart]
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
Resource\GIMI\Diffuse = ref ResourceColor
Resource\GIMI\LightMap = ref ResourceLight
ps-t0 = ref Resource\GIMI\Diffuse
ps-t1 = ref Resource\GIMI\LightMap
Resource\GIMI\Diffuse = null
Resource\GIMI\LightMap = null
drawindexed = 3,0,0
[ResourceColor]
filename = color.dds
[ResourceLight]
filename = light.dds
""" + standard_component_resources())
    draw = build_draw_groups(sections, extract_resources(sections))[0]["draws"][0]
    assert draw.texture_default("diffuse") == "color.dds"
    assert draw.texture_default("light_map") == "light.dds"


@pytest.mark.parametrize("replacement, expected", [
    ("ResourceOther", "other.dds"),
    ("null", None),
    (r"Resource\GIMI\Diffuse unless_null", "color.dds"),
])
def test_explicit_slot_rebind_overrides_semantic_snapshot(tmp_path, replacement, expected):
    sections = parse_sections(str(tmp_path / "mod.ini"), text=rf"""
[TextureOverridePart]
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
Resource\GIMI\Diffuse = ref ResourceColor
ps-t0 = ref Resource\GIMI\Diffuse
Resource\GIMI\Diffuse = null
ps-t0 = {replacement}
drawindexed = 3,0,0
[ResourceColor]
filename = color.dds
[ResourceOther]
filename = other.dds
""" + standard_component_resources())
    draw = build_draw_groups(sections, extract_resources(sections))[0]["draws"][0]
    assert draw.texture_default("diffuse") == expected


def test_slot_rebind_uses_only_roles_visible_in_its_branch(tmp_path):
    sections = parse_sections(str(tmp_path / "mod.ini"), text=r"""
[TextureOverridePart]
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
Resource\GIMI\Diffuse = ref ResourceFirst
Resource\GIMI\LightMap = ref ResourceSecond
if $mode == 1
ps-t0 = ref Resource\GIMI\Diffuse
else
ps-t0 = ref Resource\GIMI\LightMap
ps-t0 = ref ResourceOther
endif
drawindexed = 3,0,0
[ResourceFirst]
filename = first.dds
[ResourceSecond]
filename = second.dds
[ResourceOther]
filename = other.dds
""" + standard_component_resources())
    draw = build_draw_groups(sections, extract_resources(sections), gating_vars={"mode"})[0]["draws"][0]
    files = [rule["file"] for rule in draw.texture_rules("light_map")
             if visible(rule["conditions"], {"mode": "0"})]
    assert files[-1] == "other.dds"


def test_semantic_alias_preserves_conditional_sources(tmp_path):
    sections = parse_sections(str(tmp_path / "mod.ini"), text=r"""
[TextureOverridePart]
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
if $mode == 1
Resource\GIMI\Diffuse = ref ResourceFirst
else
Resource\GIMI\Diffuse = ref ResourceSecond
endif
ps-t0 = ref Resource\GIMI\Diffuse
Resource\GIMI\Diffuse = null
drawindexed = 3,0,0
[ResourceFirst]
filename = first.dds
[ResourceSecond]
filename = second.dds
""" + standard_component_resources())
    draw = build_draw_groups(sections, extract_resources(sections), gating_vars={"mode"})[0]["draws"][0]
    for mode, expected in (("0", "second.dds"), ("1", "first.dds")):
        files = [rule["file"] for rule in draw.texture_rules("diffuse")
                 if visible(rule["conditions"], {"mode": mode})]
        assert files[-1] == expected


@pytest.mark.parametrize("slot", [0, 4, 9])
def test_indirect_role_sources_survive_layout_binding(tmp_path, slot):
    sections = parse_sections(str(tmp_path / "mod.ini"), text=rf"""
[TextureOverridePart]
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
if $mode == 1
ResourceTemp = ref ResourcePartDiffuseA
else
ResourceTemp = ref ResourcePartDiffuseB
endif
run = CommandListBind
ResourceTemp = null
drawindexed = 3,0,0
[CommandListBind]
ps-t{slot} = ref ResourceTemp
[ResourcePartDiffuseA]
filename = first.dds
[ResourcePartDiffuseB]
filename = second.dds
""" + standard_component_resources())
    draw = build_draw_groups(sections, extract_resources(sections), gating_vars={"mode"})[0]["draws"][0]
    for mode, expected in (("0", "second.dds"), ("1", "first.dds")):
        files = [rule["file"] for rule in draw.texture_rules("diffuse")
                 if visible(rule["conditions"], {"mode": mode})]
        assert files[-1] == expected
    assert not draw.texture_rules("normal_map")


@pytest.mark.parametrize("native_slot, expected", [(2, "first.dds"), (0, "second.dds")])
def test_replay_snapshots_aliases_at_binding(native_slot, expected):
    sections = {
        "TextureOverrideNative": ["hash = abcdef01", "filter_index = 9"],
        "TextureOverridePart": [
            "if ps-t2 == 9",
            r"Resource\GIMI\Diffuse = ref ResourceFirst",
            r"ps-t0 = ref Resource\GIMI\Diffuse",
            "else",
            r"Resource\GIMI\Diffuse = ref ResourceSecond",
            r"ps-t0 = ref Resource\GIMI\Diffuse",
            "endif",
            r"Resource\GIMI\Diffuse = ref ResourceThird",
            "ps-t1 = ref Resource\\GIMI\\Diffuse",
            r"Resource\GIMI\Diffuse = null",
            "drawindexed = 3,0,0",
        ],
        "ResourceFirst": ["filename = first.dds"],
        "ResourceSecond": ["filename = second.dds"],
        "ResourceThird": ["filename = third.dds"],
    }
    draw, = _scan_sections_for_draws(sections, resources=extract_resources(sections))[
        "TextureOverridePart"]["draws"]
    bindings = [replace(item, file=(extract_resources(sections).get_ci(item.resource) or {}).get("filename"))
                for item in draw.slot_textures]
    textures = {2: ({"12345678"}, None), native_slot: ({"abcdef01"}, None)}
    result = replay_slots(bindings, {}, textures, bool, str)
    assert [(item.slot, item.file) for item in result] == [(0, expected), (1, "third.dds")]


def test_replay_reference_chain_and_unless_null():
    sections = {
        "TextureOverridePart": [
            "ResourceTemp = ref ResourceFirst",
            "ResourceAlias = ref ResourceTemp",
            "ResourceTemp = ref ResourceSecond",
            "ps-t0 = ref ResourceAlias",
            "ResourceAlias = null",
            "ps-t0 = ref ResourceAlias unless_null",
            "ps-t1 = ref ResourceTemp",
            "ResourceTemp = null",
            "drawindexed = 3,0,0",
        ],
        "ResourceFirst": ["filename = first.dds"],
        "ResourceSecond": ["filename = second.dds"],
    }
    resources = extract_resources(sections)
    draw, = _scan_sections_for_draws(sections, resources=resources)["TextureOverridePart"]["draws"]
    bindings = [replace(item, file=resources.get_ci(item.resource).get("filename"))
                for item in draw.slot_textures]
    result = replay_slots(bindings, {}, {}, bool, str)
    assert [(item.slot, item.file) for item in result] == [(0, "first.dds"), (1, "second.dds")]


def test_replay_does_not_leak_aliases_across_branches():
    sections = {
        "TextureOverridePart": [
            "ResourceTemp = ref ResourceFirst",
            "if $mode == 1",
            "ResourceTemp = ref ResourceSecond",
            "ps-t0 = ref ResourceTemp",
            "else",
            "ps-t1 = ref ResourceTemp",
            "endif",
            "ps-t2 = ref ResourceTemp",
            "drawindexed = 3,0,0",
        ],
        "ResourceFirst": ["filename = first.dds"],
        "ResourceSecond": ["filename = second.dds"],
    }
    resources = extract_resources(sections)
    draw, = _scan_sections_for_draws(sections, gating_vars={"mode"}, resources=resources)[
        "TextureOverridePart"]["draws"]
    bindings = [replace(item, file=resources.get_ci(item.resource).get("filename"))
                for item in draw.slot_textures]
    result = replay_slots(bindings, {}, {}, bool, str)
    assert [(item.slot, item.file) for item in result[:2]] == [(0, "second.dds"), (1, "first.dds")]
    for mode, expected in (("0", "first.dds"), ("1", "second.dds")):
        assert [item.file for item in result if item.slot == 2 and visible(item.dnf, {"mode": mode})] == [expected]


@pytest.mark.parametrize("fmt, slot", [("bc3_unorm", 4), ("bc7_srgb", 9)])
def test_replay_resolves_conditional_alias_at_format_selected_slot(fmt, slot):
    sections = {
        "TextureOverridePart": [
            "if $mode == 1", "ResourceTemp = ref ResourceFirst",
            "else", "ResourceTemp = ref ResourceSecond", "endif",
            "local $format", "$format = ps-t6->format",
            "if $format == 77", "ps-t4 = ref ResourceTemp",
            "else", "ps-t9 = ref ResourceTemp", "endif",
            "ResourceTemp = null", "drawindexed = 3,0,0",
        ],
        "ResourceFirst": ["filename = first.dds"],
        "ResourceSecond": ["filename = second.dds"],
    }
    resources = extract_resources(sections)
    draw, = _scan_sections_for_draws(sections, gating_vars={"mode"}, resources=resources)[
        "TextureOverridePart"]["draws"]
    bindings = [replace(item, file=resources.get_ci(item.resource).get("filename"))
                for item in draw.slot_textures]
    result = replay_slots(bindings, {}, {6: ({"12345678"}, fmt)}, bool, str)
    for mode, expected in (("0", "second.dds"), ("1", "first.dds")):
        assert [(item.slot, item.file) for item in result if visible(item.dnf, {"mode": mode})] == [
            (slot, expected)]


def test_unless_null_preserves_previous_alias_on_only_null_paths():
    sections = {
        "TextureOverridePart": [
            "ResourceTemp = ref ResourceFirst",
            "if $mode == 1", "ResourceSource = ref ResourceSecond",
            "else", "ResourceSource = null", "endif",
            "ResourceTemp = ref ResourceSource unless_null",
            "ps-t0 = ref ResourceTemp", "drawindexed = 3,0,0",
        ],
        "ResourceFirst": ["filename = first.dds"],
        "ResourceSecond": ["filename = second.dds"],
    }
    resources = extract_resources(sections)
    draw, = _scan_sections_for_draws(sections, gating_vars={"mode"}, resources=resources)[
        "TextureOverridePart"]["draws"]
    bindings = [replace(item, file=resources.get_ci(item.resource).get("filename"))
                for item in draw.slot_textures]
    result = replay_slots(bindings, {}, {}, bool, str)
    for mode, expected in (("0", "first.dds"), ("1", "second.dds")):
        assert [item.file for item in result if visible(item.dnf, {"mode": mode})] == [expected]
