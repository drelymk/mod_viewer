"""The ps-t69 effects mask: trusted only when an unparsed library call consumes it."""

import pytest

from core.geometry.texture_bindings import apply_draw_texture_bindings
from core.ini.draw_groups import build_draw_groups
from core.ini.draw_scan import _scan_sections_for_draws
from core.ini.effects_mask import mask_bindings_at_draw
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
