"""A CustomShader section's blend state as the constant opacity of its draws."""

import pytest

import struct

from core.geometry.blend import apply_mod_opacity
from core.geometry.winding import visible_side
from core.ini.blend_state import custom_shader_blend, custom_shader_opacity
from core.ini.draw_groups import build_draw_groups
from core.ini.sections import extract_resources, parse_sections
from tests.support.model_data import standard_component_resources

_HALF = ["blend_factor[0] = 0.5", "blend_factor[1] = 0.5", "blend_factor[2] = 0.5", "blend_factor[3] = 1"]


@pytest.mark.parametrize("lines, expected", [
    ([], (False, None)),
    (["handling = skip", "drawindexed = 3, 0, 0"], (False, None)),
    (["blend = ADD BLEND_FACTOR INV_BLEND_FACTOR", *_HALF], (True, 0.5)),
    (["Blend = add Blend_Factor Inv_Blend_Factor", "BLEND_FACTOR[0]=0.25", "blend_factor[1] = 0.25",
      "blend_factor[2] = 0.25"], (True, 0.25)),
    (["blend = D3D11_BLEND_OP_ADD D3D11_BLEND_BLEND_FACTOR D3D11_BLEND_INV_BLEND_FACTOR", *_HALF], (True, 0.5)),
    # The mirrored equation keeps the complement of the factor.
    (["blend = ADD INV_BLEND_FACTOR BLEND_FACTOR", "blend_factor[0] = 0.25", "blend_factor[1] = 0.25",
      "blend_factor[2] = 0.25"], (True, 0.75)),
    # XXMI defaults an unset factor of a blending section to 0.
    (["blend = ADD BLEND_FACTOR INV_BLEND_FACTOR"], (True, 0.0)),
    (["blend = ADD BLEND_FACTOR INV_BLEND_FACTOR", "blend_factor[0] = 4", "blend_factor[1] = 4",
      "blend_factor[2] = 4"], (True, None)),
    # The alpha equation and factor never change the colour.
    (["blend = ADD BLEND_FACTOR INV_BLEND_FACTOR", "alpha = ADD ONE ONE", *_HALF], (True, 0.5)),
    # Everything the viewer cannot prove stays unresolved while still declaring a blend.
    (["blend = ADD BLEND_FACTOR INV_BLEND_FACTOR", "blend_factor[0] = 0.5", "blend_factor[1] = 0.25",
      "blend_factor[2] = 0.5"], (True, None)),
    (["blend = ADD SRC_ALPHA INV_SRC_ALPHA"], (True, None)),
    (["blend = ADD ONE ONE", *_HALF], (True, None)),
    (["blend = SUBTRACT BLEND_FACTOR INV_BLEND_FACTOR", *_HALF], (True, None)),
    (["blend = disable", *_HALF], (True, None)),
    (["blend[0] = ADD BLEND_FACTOR INV_BLEND_FACTOR", *_HALF], (True, 0.5)),
    (["blend = ADD BLEND_FACTOR INV_BLEND_FACTOR", "blend_state_merge = 1", *_HALF], (True, None)),
    # XXMI's indexed pass resets an absent mask[0] to the full write mask.
    (["blend = ADD BLEND_FACTOR INV_BLEND_FACTOR", "mask = 0x7", *_HALF], (True, 0.5)),
    (["blend = ADD BLEND_FACTOR INV_BLEND_FACTOR", "mask[0] = 0x7", *_HALF], (True, None)),
    (["blend = ADD BLEND_FACTOR INV_BLEND_FACTOR", "mask = 0xf", *_HALF], (True, 0.5)),
    (["blend = ADD BLEND_FACTOR INV_BLEND_FACTOR", "blend_factor[0] = high", "blend_factor[1] = 0.5",
      "blend_factor[2] = 0.5"], (True, None)),
])
def test_custom_shader_blend_resolves_only_a_constant_opacity(lines, expected):
    assert custom_shader_opacity(lines) == expected


@pytest.mark.parametrize("overrides, expected", [
    (["blend[1] = ADD ONE ZERO", "blend[7] = ADD ONE ZERO"], 0.5),
    (["blend[0] = ADD INV_BLEND_FACTOR BLEND_FACTOR"], 0.5),
    (["blend[0] = ADD ONE ZERO"], None),
    (["mask[1] = 0", "alpha[0] = ADD ONE ZERO"], 0.5),
    (["mask[0] = 0x7"], None),
    (["mask = 0x7", "mask[0] = 0xf"], 0.5),
    (["blend[8] = ADD ONE ZERO"], 0.5),
    ([f"blend[{'9' * 5000}] = ADD ONE ZERO"], 0.5),
])
def test_target_overrides_apply_after_global_settings_regardless_of_line_order(overrides, expected):
    base = ["blend = ADD BLEND_FACTOR INV_BLEND_FACTOR", *_HALF]
    for lines in (overrides + base, base + overrides):
        assert custom_shader_opacity(lines) == (True, expected)


def test_primary_target_can_replace_the_global_equation():
    lines = ["blend[0] = ADD INV_BLEND_FACTOR BLEND_FACTOR",
             "blend = ADD BLEND_FACTOR INV_BLEND_FACTOR",
             "blend_factor[0] = 0.25", "blend_factor[1] = 0.25", "blend_factor[2] = 0.25"]
    assert custom_shader_opacity(lines) == (True, 0.75)


def test_destination_only_pass_is_not_a_color_draw_when_all_targets_preserve_color():
    base = ["blend = ADD ZERO ONE", "alpha = ADD ZERO ONE", "mask = 0"]
    assert custom_shader_blend(base) == (True, None, True)
    assert custom_shader_blend(base + ["blend[1] = ADD ONE ZERO"]) == (True, None, False)
    assert custom_shader_blend(["blend = ADD ZERO ONE"]) == (True, None, False)
    assert custom_shader_blend(base + ["blend_state_merge = 1"]) == (True, None, False)


def test_global_disable_does_not_inherit_an_unparsed_alpha_equation():
    lines = ["blend = disable", "alpha = ADD ZERO ONE"]
    lines.extend(f"blend[{index}] = ADD ZERO ONE" for index in range(8))
    assert custom_shader_blend(lines) == (True, None, False)
    lines.extend(f"alpha[{index}] = ADD ZERO ONE" for index in range(8))
    assert custom_shader_blend(lines) == (True, None, True)


def test_depth_pass_does_not_duplicate_the_translucent_color_draw():
    sections = parse_sections("mod.ini", text="""[TextureOverrideComponent01]
hash = 0123abcd
match_first_index = 0
match_index_count = 3
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
if $fade == 1
    run = CustomShaderDepth
    run = CustomShaderColor
else
    drawindexed = 3, 0, 0
endif
[CustomShaderDepth]
blend = ADD ZERO ONE
alpha = ADD ZERO ONE
mask = 0
drawindexed = 3, 0, 0
[CustomShaderColor]
blend = ADD BLEND_FACTOR INV_BLEND_FACTOR
blend[1] = ADD ONE ZERO
blend_factor[0] = 0.9
blend_factor[1] = 0.9
blend_factor[2] = 0.9
drawindexed = 3, 0, 0
""" + standard_component_resources())
    draws = build_draw_groups(sections, extract_resources(sections), gating_vars={"fade"})[0]["draws"]
    assert sorted((draw.mod_opacity for draw in draws), key=repr) == sorted([None, 0.9], key=repr)


def test_mod_blend_reaches_exactly_the_draws_issued_through_its_custom_shader():
    sections = parse_sections("mod.ini", text="""[TextureOverrideComponent01]
hash = 0123abcd
match_first_index = 0
match_index_count = 6
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
if $faded == 0
    drawindexed = 3, 0, 0
else
    run = CustomShaderFade
    run = CustomShaderOuter
    drawindexed = 3, 3, 0
endif

[CustomShaderFade]
blend = ADD BLEND_FACTOR INV_BLEND_FACTOR
blend_factor[0] = 0.4
blend_factor[1] = 0.4
blend_factor[2] = 0.4
blend_factor[3] = 1
handling = skip
drawindexed = 3, 0, 0
run = CommandListSharedDraw

[CustomShaderOuter]
blend = ADD BLEND_FACTOR INV_BLEND_FACTOR
blend_factor[0] = 0.5
blend_factor[1] = 0.5
blend_factor[2] = 0.5
run = CustomShaderInner
drawindexed = 3, 6, 0

[CustomShaderInner]
handling = skip
drawindexed = 3, 9, 0

[CommandListSharedDraw]
drawindexed = 3, 12, 0
""" + standard_component_resources())
    draws = build_draw_groups(sections, extract_resources(sections), gating_vars={"faded"})[0]["draws"]

    # The inner section sets no blend key and inherits the outer one; a command list keeps the state of the
    # section that runs it, and the draws the TextureOverride issues itself are unaffected by what it calls.
    assert sorted(((draw.start, draw.mod_opacity) for draw in draws), key=repr) == sorted([
        (0, None), (0, 0.4), (3, None), (6, 0.5), (9, 0.5), (12, 0.4)], key=repr)
    plain, faded = (next(draw for draw in draws if draw.start == 0 and draw.mod_opacity == value)
                    for value in (None, 0.4))
    # The same range with and without the blend is two different renders, not one deduplicated draw.
    assert plain.render_identity() != faded.render_identity()


def test_mod_opacity_replaces_the_assets_blend_with_a_constant_alpha():
    entry = {"blend_mode": "masked", "opacity": 0.9, "depth_write": True, "translucent_mask": {"source": "light_map"}}
    apply_mod_opacity(entry, 0.5, 3, "back")
    assert entry == {
        "blend_mode": "translucent", "opacity": 0.5, "opacity_constant": True, "blend_rank": 3,
        "visible_side": "back"}


def _shell(windings, normal_z=1.0, with_normals=True):
    """Unit triangles in the XY plane (counter-clockwise or clockwise) with vertex normals along +Z."""
    positions, indices, normals = [], [], []
    for number, clockwise in enumerate(windings):
        base = number * 3
        positions += [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
        indices += [base, base + 2, base + 1] if clockwise else [base, base + 1, base + 2]
        normals += [(0, 0, normal_z)] * 3
    return (b"".join(struct.pack("<3f", *point) for point in positions),
            struct.pack(f"<{len(indices)}I", *indices),
            b"".join(struct.pack("<3f", *point) for point in normals) if with_normals else None)


@pytest.mark.parametrize("windings, normal_z, with_normals, expected", [
    ([False] * 20, 1.0, True, "front"),
    ([True] * 20, 1.0, True, "back"),
    ([False] * 20, -1.0, True, "back"),
    # A shell whose inner surface is wound the other way keeps the decisive outer side only when it dominates.
    ([False] * 19 + [True], 1.0, True, "front"),
    ([False] * 10 + [True] * 10, 1.0, True, None),
    ([False] * 20, 1.0, False, None),
    ([], 1.0, True, None),
])
def test_visible_side_follows_the_winding_that_agrees_with_authored_normals(
        windings, normal_z, with_normals, expected):
    assert visible_side(*_shell(windings, normal_z, with_normals)) == expected


def test_visible_side_rejects_indices_outside_the_vertex_data():
    positions, _indices, normals = _shell([False])
    assert visible_side(positions, struct.pack("<3I", 0, 1, 7), normals) is None
