"""The ps-t69 effects mask: trusted only when an unparsed library call consumes it."""

import pytest

from core.geometry.texture_bindings import apply_draw_texture_bindings
from core.ini.draw_groups import build_draw_groups
from core.ini.draw_scan import _scan_sections_for_draws
from core.ini.effects_mask import calls_after_write, mask_bindings_at_draw
from core.ini.sections import extract_resources, parse_sections
from tests.support.model_data import standard_component_resources

_HEADER = """[KeyChoice]
type = cycle
$choice = 1,2
[TextureOverrideComponent]
hash = 0badf00d
match_first_index = 0
ib = ResourceComponentIB
"""


def _scan(body):
    sections = parse_sections("source-01.ini", text=_HEADER + body)
    return _scan_sections_for_draws(sections, None, {"choice"})["TextureOverrideComponent"]


def _masks(info):
    return [[(item["resource"], item["conditions"]) for item in draw.effects_mask] for draw in info["draws"]]


def test_mask_follows_its_own_library_call_through_rebinding_and_branches():
    info = _scan(r"""run = CommandList\Lib\Prepare
ps-t69 = ResourceMaskA
$\Lib\a = 3
$\Lib\b = 0
$\Lib\c = 0
run = CommandList\Lib\Draw
ps-t69 = null
run = CommandList\Lib\Prepare
if $choice == 1
    ps-t69 = ResourceMaskB
    $\Lib\a = 6
    $\Lib\b = 3
    $\Lib\c = 0
    run = CommandList\Lib\Draw
endif
""")

    first, second = _masks(info)
    assert first == [("ResourceMaskA", [])]
    assert [(resource, [[(c["var"], c["value"]) for c in group] for group in cond])
            for resource, cond in second] == [("ResourceMaskB", [[("choice", "1")]])]


@pytest.mark.parametrize("body", [
    # No library call at all after the bind.
    "ps-t69 = ResourceMaskA\ndrawindexed = 3, 0, 0\n",
    # The only call came before the bind.
    "run = CommandList\\Lib\\Prepare\nps-t69 = ResourceMaskA\ndrawindexed = 3, 0, 0\n",
    # A built-in is not a library.
    "ps-t69 = ResourceMaskA\nrun = BuiltInCommandListUnbindAllRenderTargets\ndrawindexed = 3, 0, 0\n",
    # The call sits in a sibling branch of the draw.
    "ps-t69 = ResourceMaskA\nif $choice == 1\n    run = CommandList\\Lib\\Go\nelse\n    drawindexed = 3, 0, 0\nendif\n",
    # A later rebinding to null leaves nothing bound.
    "ps-t69 = ResourceMaskA\nrun = CommandList\\Lib\\Go\nps-t69 = null\ndrawindexed = 3, 0, 0\n",
    # Another slot is not the mask.
    "ps-t68 = ResourceMaskA\nrun = CommandList\\Lib\\Go\ndrawindexed = 3, 0, 0\n",
])
def test_mask_is_unresolved_without_a_consumer_the_mod_shows(body):
    assert _masks(_scan(body)) == [[]]


def test_call_before_a_draw_in_the_same_scope_proves_the_mask():
    info = _scan("ps-t69 = ResourceMaskA\nrun = CommandList\\Lib\\Go\ndrawindexed = 3, 0, 0\n")
    assert _masks(info) == [[("ResourceMaskA", [])]]


def test_alternatives_never_overlap_and_a_null_branch_removes_its_share():
    history = [
        {"resource": "A", "conditions": []},
        {"resource": None, "conditions": [[{"var": "x", "value": "1", "negate": False}]]},
        {"resource": "B", "conditions": [[{"var": "x", "value": "2", "negate": False}]]},
    ]

    result = mask_bindings_at_draw(history, [])

    assert [item["resource"] for item in result] == ["A", "B"]
    assert result[1]["conditions"] == history[2]["conditions"]
    # A is live only where neither the null nor B's branch covers it.
    assert all(any(c["var"] == "x" and c["negate"] for c in group) for group in result[0]["conditions"])


def test_mask_reaches_the_entry_as_an_opacity_map_role_and_flags_the_part():
    sections = parse_sections("mod.ini", text=r"""[TextureOverrideComponent01]
hash = 0123abcd
match_first_index = 0
match_index_count = 6
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
ps-t0 = ResourceComponent01Diffuse
ps-t69 = ResourceMask
run = CommandList\Lib\Go
drawindexed = 3, 0, 0
ps-t69 = null
drawindexed = 3, 3, 0

[ResourceMask]
filename = mask.dds
""" + standard_component_resources())

    draws = build_draw_groups(sections, extract_resources(sections))[0]["draws"]

    masked, plain = sorted(draws, key=lambda draw: draw.start)
    assert masked.texture_default("opacity_map") == "mask.dds"
    assert plain.texture_default("opacity_map") is None and not plain.texture_rules("opacity_map")

    class _Registry:
        profile = type("Profile", (), {"normal_y_sign": -1, "bind_normal_map": True,
                                      "normal_transport_role": "normal_map"})()

        def resolve(self, filename):
            return filename

        def ensure(self, path, role="diffuse", identity=None):
            return f"{role}::{path}" if path else None

    entries = {}
    for name, draw in (("masked", masked), ("plain", plain)):
        entries[name] = {}
        apply_draw_texture_bindings(entries[name], draw, registry=_Registry())
    assert entries["masked"]["opacity_map_key"] == "opacity_map::mask.dds"
    assert entries["masked"]["opacity_mask"] is True
    assert "opacity_mask" not in entries["plain"]


def test_component_drawn_by_a_shared_auto_keeps_its_mask_only_after_a_library_call():
    def masks(member_body):
        sections = parse_sections("mod.ini", text=f"""[TextureOverrideShared]
hash = 0badf00d
handling = skip
drawindexed = auto

[TextureOverrideComponent01]
hash = 0badf00d
match_first_index = 0
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
{member_body}

[ResourceMask]
filename = mask.dds
""" + standard_component_resources())
        groups = build_draw_groups(sections, extract_resources(sections))
        return [draw.texture_default("opacity_map") for group in groups for draw in group["draws"]]

    assert masks("ps-t69 = ResourceMask\nrun = CommandList\\Lib\\Transparency") == ["mask.dds"]
    assert masks("ps-t69 = ResourceMask") == [None]
    assert masks("run = CommandList\\Lib\\Transparency\nps-t69 = ResourceMask") == [None]


_TWO_TOGGLES = """[KeySkirt]
type = cycle
$skirt = 0,1
[KeySleeves]
type = cycle
$sleeves = 0,1
[TextureOverrideComponent]
hash = 0badf00d
match_first_index = 0
ib = ResourceComponentIB
"""

_ARMS_THEN_DRAWS = """if $skirt == 0 && $sleeves == 0
    ps-t69 = ResourceMaskA
    {call_a}
else if $skirt == 0 && $sleeves == 1
    ps-t69 = ResourceMaskB
    {call_b}
else if $skirt == 1 && $sleeves == 0
    ps-t69 = ResourceMaskC
    {call_c}
endif
{tail}
if $skirt == 0
    drawindexed = 3, 0, 0
endif
if $sleeves == 0
    drawindexed = 3, 3, 0
endif
"""

_CALL = r"run = CommandList\Lib\Transparency"


def _scan_arms(call_a=_CALL, call_b=_CALL, call_c=_CALL, tail=""):
    body = _ARMS_THEN_DRAWS.format(call_a=call_a, call_b=call_b, call_c=call_c, tail=tail)
    sections = parse_sections("source-01.ini", text=_TWO_TOGGLES + body)
    info = _scan_sections_for_draws(sections, None, {"skirt", "sleeves"})["TextureOverrideComponent"]
    return [sorted(item["resource"] for item in draw.effects_mask) for draw in info["draws"]]


def test_sibling_arm_calls_prove_the_mask_for_draws_in_a_later_block():
    # Every path to either draw ran a library call in one of the arms, and each arm's own
    # bind survives the sibling arms' later binds.
    assert _scan_arms() == [["ResourceMaskA", "ResourceMaskB"], ["ResourceMaskA", "ResourceMaskC"]]


@pytest.mark.parametrize("calls, expected", [
    # The arm that binds B never calls the library: the skirt draw can run through it.
    ({"call_b": ""}, [[], ["ResourceMaskA", "ResourceMaskC"]]),
    # A call under a guard the parser cannot trace proves nothing for that arm.
    ({"call_a": "if DRAW_TYPE == 1\n        " + _CALL + "\n    endif"},
     [[], []]),
    # A call under a tracked guard its arm never satisfies still leaves the sleeves draw's path
    # through that arm uncovered, while the skirt draw (arms A and B only) stays proven.
    ({"call_c": "if $sleeves == 1\n        " + _CALL + "\n    endif"},
     [["ResourceMaskA", "ResourceMaskB"], []]),
    # An unconditional rebinding after the chain starts the proof over.
    ({"tail": "ps-t69 = ResourceMaskD"}, [[], []]),
])
def test_arm_calls_do_not_prove_paths_they_did_not_cover(calls, expected):
    assert _scan_arms(**calls) == expected


def test_a_write_too_wide_to_negate_voids_every_earlier_call():
    # NOT of eight two-clause alternatives exceeds the DNF growth cap and fails open to "always";
    # that must not let an unconditional call survive the write as if it still ran everywhere.
    wide_write = [[{"var": f"a{i}", "value": "1", "negate": False},
                   {"var": f"b{i}", "value": "1", "negate": False}] for i in range(8)]
    assert calls_after_write([("main", (), [])], wide_write) == []
    narrow_write = [[{"var": "a", "value": "1", "negate": False}]]
    assert calls_after_write([("main", (), [])], narrow_write) == [
        ("main", None, [[{"var": "a", "value": "1", "negate": True}]])]
