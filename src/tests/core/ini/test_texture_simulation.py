"""GPU predicates and user controls share the same per-draw slot history."""

from dataclasses import replace

import pytest

from core.ini.draw_scan import _scan_sections_for_draws
from core.ini.simulation.textures import replay_slots


@pytest.mark.parametrize("format_value", ["DXGI_FORMAT_BC7_UNORM_SRGB", "99"])
def test_shader_and_texture_guards_replay_at_each_draw(format_value):
    sections = {
        "ShaderOverrideMain": ["hash = 0123456789abcdef", "filter_index = 7"],
        "TextureOverrideColor": ["hash = abcdef01", "filter_index = 9"],
        "TextureOverrideMesh": [
            "hash = 11111111",
            "$saved = ps-t2",
            f"local $layout = ps-t2->Format == {format_value}",
            "if $layout && $saved == 9",
            "ps-t2 = ref ResourceBase",
            "endif",
            "ResourceSaved = ref ps-t2",
            "run = SnapshotInitialTextures",
            "run = CommandListSelect",
            "drawindexed = 3,0,0",
            "run = RestoreInitialTextures",
            "ps-t2 = ref ResourceAbsent unless_null",
            "drawindexed = 3,3,0",
            "if ps-t2->Format == DXGI_FORMAT_BC3_UNORM",
            "ps-t2 = ResourceLast",
            "endif",
            "drawindexed = 3,6,0",
            "ps-t2 = ref ResourceSaved",
            "drawindexed = 3,9,0",
        ],
        "CommandListSelect": [
            "if ps == 7 && $mode == 1",
            "ps-t2 = ResourceChoice",
            "elif ps == 7",
            "ps-t2 = ResourceOther",
            "else",
            "ps-t2 = ResourceWrong",
            "endif",
        ],
    }
    draws = _scan_sections_for_draws(
        sections, gating_vars={"mode"}, var_prefix="part.")["TextureOverrideMesh"]["draws"]

    def replay(draw, shaders):
        items = [replace(item, file=item.resource) for item in draw.slot_textures]
        return replay_slots(items, {"ps": shaders}, {2: ({"abcdef01"}, "bc7_srgb")},
                            lambda name: name != "ResourceAbsent", lambda _: "bc3_unorm")

    primary = {"0123456789abcdef"}
    choices, restored, final, copied = [replay(draw, primary) for draw in draws]
    assert [(item.resource, item.conditions) for item in choices] == [
        ("ResourceChoice", ((("part.mode", "1", False),),)),
        ("ResourceOther", ((("part.mode", "1", True),),)),
    ]
    assert [item.resource for item in restored] == ["ResourceBase"]
    assert [item.resource for item in final] == ["ResourceLast"]
    assert copied == restored
    assert [item.resource for item in replay(draws[0], {"fedcba9876543210"})] == ["ResourceWrong"]
    assert [item.resource for item in replay(draws[0], primary | {"fedcba9876543210"})] == [
        "ResourceChoice"
    ]


@pytest.mark.parametrize("fmt, alternate, expected", [
    ("bc7_srgb", False, ["ResourceA", "ResourceB"]),
    ("bc7_unorm", False, []),
    (None, False, ["ResourceA", "ResourceB"]),
    ("bc7_srgb", True, ["ResourceA", "ResourceB"]),
])
def test_partial_layout_uses_first_unresolved_branch(fmt, alternate, expected):
    lines = [
        "if ps-t0->format == 61 && ps-t1->format == 99 && 1",
        "if $mode == 0", "ps-t1 = ResourceA", "else", "ps-t1 = ResourceB", "endif",
    ]
    if alternate:
        lines.extend(["else", "ps-t1 = ResourceOther"])
    lines.extend(["endif", "drawindexed = 3,0,0"])
    section = "TextureOverrideMesh"
    draw, = _scan_sections_for_draws({section: lines}, gating_vars={"mode"})[section]["draws"]
    textures = {0: ({"11111111"}, None), 1: ({"22222222"}, fmt)}
    result = replay_slots(draw.slot_textures, {}, textures, bool, str)
    assert [item.resource for item in result] == expected
    if expected:
        assert [item.conditions for item in result] == [((("mode", "0", negate),),) for negate in (False, True)]


@pytest.mark.parametrize("guard", [
    "ps == 7", "vs == 8", "ps-t0 == 9", "ps-t0->format == 99", "DRAW_TYPE == 2",
])
@pytest.mark.parametrize("elif_guard", [False, True])
def test_unresolved_runtime_guard_selects_first_reachable_arm(guard, elif_guard):
    lines = ["if ps == 7", "ps-t2 = ResourceEarlier", "elif " + guard] if elif_guard else ["if " + guard]
    lines.extend(["ps-t2 = ResourceFirst", "else", "ps-t2 = ResourceLast",
                  "endif", "drawindexed = 3,0,0"])
    sections = {
        "ShaderOverrideOther": ["hash = 0123456789abcdef", "filter_index = 6"],
        "TextureOverrideMesh": lines,
    }
    draw, = _scan_sections_for_draws(sections)["TextureOverrideMesh"]["draws"]
    shaders = {"ps": {"0123456789abcdef"}} if elif_guard else {}
    if elif_guard and guard == "ps == 7":
        expected = "ResourceLast"
    else:
        expected = "ResourceFirst"
    assert [item.resource for item in replay_slots(draw.slot_textures, shaders, {}, bool, str)] == [expected]


def test_forward_replay_tracks_live_branches_restores_and_rewinds():
    sections = {
        "ShaderOverrideMain": ["hash = 0123456789abcdef", "filter_index = 7"],
        "TextureOverrideMesh": [
            "run = SnapshotInitialTextures", "ps-t2 = ResourceColor",
            "if ps == 7", "drawindexed = 3,0,0",
            "else", "drawindexed = 3,3,0", "endif",
            "drawindexed = 3,6,0", "run = RestoreInitialTextures", "drawindexed = 3,9,0",
        ],
    }
    draws = _scan_sections_for_draws(sections)["TextureOverrideMesh"]["draws"]
    cursors = {}
    for index, primary, visible in (
        (0, True, True), (1, True, False), (2, True, True), (3, True, False),
        (0, True, True), (0, False, False), (1, False, True),
    ):
        items = draws[index].slot_textures
        shaders = {"ps": {"0123456789abcdef" if primary else "fedcba9876543210"}}
        result = replay_slots(items, shaders, {}, bool, str, cursors=cursors)
        assert result == replay_slots(items, shaders, {}, bool, str)
        assert bool(result) == visible
        if result:
            assert result[0].replay == items[0].replay


def test_checked_hash_runs_variable_commands_at_the_current_binding():
    sections = {
        "TextureOverrideProbe": [
            "hash = 22222222", "filter_index = 12", "if $slot < 0 && $enabled",
            "$slot = $candidate", "endif", "post $slot = -1",
        ],
        "TextureOverrideGeometry": [
            "hash = 11111111", "$enabled = 1", "$slot = -1", "$candidate = 2",
            "checktextureoverride = ps-t2", "if $slot == 2",
            "ps-t2 = ResourceFirst", "else", "ps-t2 = ResourceOther", "endif",
            "drawindexed = 3,0,0", "$slot = -1", "checktextureoverride = ps-t2",
            "if $slot == 2", "ps-t2 = ResourceWrong", "endif", "drawindexed = 3,3,0",
        ],
    }
    draws = _scan_sections_for_draws(sections)["TextureOverrideGeometry"]["draws"]
    for draw in draws:
        bindings = [replace(item, file=item.resource) for item in draw.slot_textures]
        for texture, expected in (("22222222", "ResourceFirst"), ("33333333", "ResourceOther")):
            result = replay_slots(bindings, {}, {2: ({texture}, None)}, bool, lambda _: None)
            assert [item.resource for item in result] == [expected]


def test_many_guarded_writes_survive_snapshot_and_later_branch_joins():
    section = "TextureOverrideMesh"
    lines = ["run = SnapshotInitialTextures"]
    for i in range(48):
        lines.extend([f"if $mode == {i}", f"ps-t3 = ResourceChoice{i}", "endif"])
    lines.extend([
        "run = SnapshotInitialTextures", "ps-t3 = ResourceOther",
        "if $mode == 0", "ps-t2 = ResourceExtra", "endif",
        "run = RestoreInitialTextures", "drawindexed = 3,0,0",
    ])
    draw, = _scan_sections_for_draws({section: lines}, gating_vars={"mode"})[section]["draws"]
    result = replay_slots(draw.slot_textures, {}, {}, bool, str)
    assert [(item.slot, item.resource, item.conditions) for item in result] == [
        (3, f"ResourceChoice{i}", ((("mode", str(i), False),),)) for i in range(48)
    ]


def test_appended_slot_writes_resume_across_sibling_branches():
    section = "TextureOverrideMesh"
    lines = [
        "run = SnapshotInitialTextures", "if $mode == 1",
        "ps-t2 = ResourceA", "drawindexed = 3,0,0",
        "ps-t2 = ResourceB", "drawindexed = 3,3,0",
        "else", "ps-t2 = ResourceC", "endif", "drawindexed = 3,6,0",
    ]
    draws = _scan_sections_for_draws({section: lines}, gating_vars={"mode"})[section]["draws"]
    cursors = {}
    for draw in draws:
        items = draw.slot_textures
        result = replay_slots(items, {}, {}, bool, str, cursors=cursors)
        assert result == replay_slots(items, {}, {}, bool, str)
        if draw is draws[0]:
            cursor, = cursors.values()
        assert next(iter(cursors.values())) is cursor
    assert [(item.resource, item.conditions) for item in result] == [
        ("ResourceB", ((("mode", "1", False),),)),
        ("ResourceC", ((("mode", "1", True),),)),
    ]


def test_appended_write_outside_inferred_layout_requires_fresh_replay():
    section = "TextureOverrideMesh"
    lines = [
        "if ps-t0->format == 61 && ps-t1->format == 99",
        "ps-t1 = ResourceA", "drawindexed = 3,0,0", "endif",
        "if $mode == 1", "ps-t1 = ResourceB", "endif", "drawindexed = 3,3,0",
    ]
    draws = _scan_sections_for_draws({section: lines}, gating_vars={"mode"})[section]["draws"]
    textures = {0: ({"11111111"}, None), 1: ({"22222222"}, "bc7_srgb")}
    cursors = {}
    for draw in draws:
        items = draw.slot_textures
        result = replay_slots(items, {}, textures, bool, str, cursors=cursors)
        assert result == replay_slots(items, {}, textures, bool, str)
