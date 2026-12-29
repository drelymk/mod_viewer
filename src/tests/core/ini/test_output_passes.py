"""Output-target branches and visible geometry identity."""

import pytest

from core.geometry.semantics import deduplicate_draws
from core.ini.draw_groups import build_draw_groups
from core.ini.sections import extract_resources, parse_sections
from tests.support.model_data import standard_component_resources
from tests.support.provenance import visible


def _draws(depth_guard="o0 === null && od !== null", *, color="drawindexed = 3,0,0",
           depth="drawindexed = 3,0,0", branch="else if"):
    text = f"""[TextureOverrideComponent01]
hash = 12345678
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
if (O0->format == 28 && ps-t4->format == 98)
run = CommandListFirst
{branch} {depth_guard}
run = CommandListSecond
endif
[CommandListFirst]
{color}
[CommandListSecond]
vb1 = ResourceOtherTexcoord
{depth}
[ResourceOtherTexcoord]
filename = other-uv.buf
stride = 8
[ResourceOtherPosition]
filename = other-position.buf
stride = 12
""" + standard_component_resources()
    sections = parse_sections("generated.ini", text=text)
    group, = build_draw_groups(sections, extract_resources(sections), gating_vars={"mode"})
    return deduplicate_draws(group)


def test_nested_pass_keeps_color_stream_and_ordered_guarded_sources():
    draw, = _draws(depth="if $mode == 1\ndrawindexed = 3,0,0\nendif")
    assert draw.texcoord_file == "component01-texcoord.buf"
    assert [s["section"] for s in draw.sources] == ["CommandListFirst", "CommandListSecond"]
    assert visible(draw.conditions, {"mode": "0"})
    assert not visible(draw.sources[1]["conditions"], {"mode": "0"})
    assert visible(draw.sources[1]["conditions"], {"mode": "1"})


@pytest.mark.parametrize("changes", [
    {"depth_guard": "o0 === null"},
    {"depth_guard": "o0 === null && od !== null && o1 !== null"},
    {"depth_guard": "o0 === null || od !== null"},
    {"depth_guard": "o0->format == 87"},
    {"branch": "endif\nif"},
    {"depth": "vb0 = ResourceOtherPosition\ndrawindexed = 3,0,0"},
    {"depth": "drawindexed = 3,3,0"},
    {"color": "if $mode == 1\ndrawindexed = 3,0,0\nendif"},
])
def test_unproven_pass_or_distinct_geometry_stays_visible(changes):
    first, second = _draws(**changes)
    assert first.texcoord_file == "component01-texcoord.buf"
    assert second.texcoord_file == "other-uv.buf"
