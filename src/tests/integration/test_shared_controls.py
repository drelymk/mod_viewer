"""Execution across INI boundaries must not merge resource identities."""

import pytest

from app.mods.analysis import analyze_mod_inis
from app.mods.controls import build_menu_panel


MODEL = """namespace = Display
[Constants]
global $Style = 0
global $detail = 0
global $trim = 0
[TextureOverrideMesh]
hash = 12345678
if $Style == 1
    drawindexed = 3, 0, 0
endif
if $detail == 2
    drawindexed = 3, 3, 0
endif
if $trim == 1
    drawindexed = 3, 6, 0
endif
"""

PANEL = """namespace = DISPLAY
[Constants]
global $down = 0
global $last = 0
global $edge = 0
global $mx = 0
global $my = 0
global $origin = 0
global $scale = 1
global $saved = 0
[KeyMouse]
key = VK_LBUTTON
type = hold
$down = 1
[KeyTrim]
key = T
run = CommandListFlip
[CommandListFlip]
$trim = 1 - $trim
[Present]
$edge = 0
if $down == 1 && $last == 0
    $edge = 1
endif
$last = $down
$mx = (cursor_x - $origin) / $scale
$my = cursor_y / $scale
run = CustomShaderMenu
[CustomShaderMenu]
run = CommandListActions
[CommandListActions]
if $mx >= 10 && $mx < 20 && $my >= 0 && $my < 10 && $edge == 1
    $detail = 2
endif
if $mx >= 20 && $mx < 30 && $my >= 0 && $my < 10 && $edge == 1
    $detail = 0
endif
if $mx >= 0 && $mx < 10 && $my >= 0 && $my < 10
    if $edge == 1
        $saved = $style
        $style = 1 - $style
    endif
endif
"""


def _analyze(tmp_path, panel):
    paths = [str(tmp_path / name) for name in ("model.ini", "panel.ini")]
    return analyze_mod_inis(paths, str(tmp_path), overrides=dict(zip(paths, (MODEL, panel))),
                            toggle_discovery_id="xxmi_simulation")


def test_shared_clicks_and_helper_key(tmp_path):
    parsed = _analyze(tmp_path, PANEL)
    assert {item["var"]: item["values"] for item in parsed.menu.values()} == {
        "model::Style": ["0", "1"], "model::detail": ["2", "0"]}
    assert all(item["ini_path"] == str(tmp_path / "panel.ini") for item in parsed.menu.values())
    panel = build_menu_panel(parsed.menu, parsed.defaults)
    assert [entry["var"] for entry in panel.values()] == ["model::detail", "model::Style"]
    key = parsed.toggles["model::KeyTrim"]
    assert key["readonly"] and key["vars"] == {"model::trim": ["0", "1"]}


@pytest.mark.parametrize("old,new", [
    ("namespace = DISPLAY", ""),
    ("namespace = DISPLAY", "namespace = separate"),
    ("global $saved = 0", "global $Style = 0"),
    ("$last = $down", "$last = 0"),
    ("$last == 0", "$last == 1"),
    ("type = hold", "type = toggle"),
    ("$down = 1", "$down = 0\n[KeyOther]\nkey = VK_RBUTTON\ntype = toggle\n$down = 1"),
    ("[CommandListFlip]", "[TextureOverrideMesh]"),
    ("cursor_y", "cursor_x"),
    ("run = CustomShaderMenu", "run = CommandListMissing"),
    ("$mx < 30", "$mx < 20"),
])
def test_unproven_cross_file_menu_is_not_published(tmp_path, old, new):
    assert not _analyze(tmp_path, PANEL.replace(old, new)).menu
