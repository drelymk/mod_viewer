"""Aggregated per-mod semantic analysis regressions."""

import os
import tempfile

import pytest

from app.mods.analysis import analyze_mod_inis, build_mod_ini_snapshot
from app.mods.controls import build_menu_panel
from core.ini.document import IniDocument
from core.ini.sections import extract_ini_namespace


def test_caller_control_evidence_is_per_ini_and_follows_staged_documents(tmp_path):
    text = """[Constants]
global persist $Mode = 0
[KeyForward]
key = VK_LBUTTON
$Step = 1
run = CommandList Actions
[CommandList Actions]
if $Chosen == 11
$Mode = $Mode + $Step
if $Mode > 2
$Mode = 0
endif
elif $Chosen == 19
$Aux = 1 - $Aux
elif $Chosen == 27
$Anchor = 1 - $Anchor
endif
[CommandList Paint]
$ID = 11
ps-t23 = ResourceBadge
run = CommandList Tile
[CommandList Tile]
if $Hit
$Chosen = $ID
endif
run = CustomShader Paint
[CustomShader Paint]
draw = 4, 0
[ResourceBadge]
filename = icons/badge.dds
"""
    paths = [str(tmp_path / folder / 'config.ini') for folder in ('first', 'second')]
    documents = {path: IniDocument.from_string(text, path=path) for path in paths}

    def analyze(docs):
        snapshot = build_mod_ini_snapshot(paths, str(tmp_path), docs)
        return analyze_mod_inis(snapshot)

    original = analyze(documents)
    modes = [item for item in original.menu.values() if item['name'] == 'Mode']
    assert len(modes) == 2 and len({item['var'] for item in modes}) == 2
    assert {item['image_file'].replace('\\', '/') for item in modes} == {
        'first/icons/badge.dds', 'second/icons/badge.dds'}
    staged_text = text.replace('$Step = 1', '$Step = time')
    staged_docs = {**documents, paths[0]: IniDocument.from_string(staged_text, path=paths[0])}
    staged = analyze(staged_docs)
    staged_modes = [item for item in staged.menu.values() if item['name'] == 'Mode']
    assert len(staged_modes) == 1 and staged_modes[0]['ini_path'] == paths[1]
    assert [item for item in staged.menu.values() if item['name'] == 'Aux']
    assert len([item for item in original.menu.values() if item['name'] == 'Mode']) == 2


def test_nested_sibling_ini_state_stays_isolated():
    ini = """[Constants]
global persist $swapvar = 0
global persist ${0} = 0
global persist $dummy = 0
global $clickedSlot
global $hoveredSlot
[KeySwap]
key = x
type = cycle
$swapvar = 0,1
[CommandListClickedSlot]
$clickedSlot = $hoveredSlot
if $clickedSlot == 1
    ${0} = 1 - ${0}
elif $clickedSlot == 2
    $dummy = 1 - $dummy
endif
[CommandListIcon1]
ps-t100 = ResourceIcon
[ResourceIcon]
filename = {1}.dds
"""
    with tempfile.TemporaryDirectory() as root:
        nested = os.path.join(root, "nested")
        os.makedirs(nested)
        paths = []
        for stem in ("component01", "component02"):
            path = os.path.join(nested, f"{stem}.ini")
            with open(path, "w", encoding="utf-8") as stream:
                stream.write(ini.format(stem, stem))
            paths.append(path)

        parsed = analyze_mod_inis(paths, root)
        assert set(parsed.toggles) == {
            "nested/component01::KeySwap", "nested/component02::KeySwap",
        }
        assert set(parsed.defaults) >= {
            "nested/component01::swapvar", "nested/component02::swapvar",
        }
        assert {item.get("source") for item in parsed.toggles.values()} == {
            "nested",
        }
        images = {
            os.path.basename(info["ini_path"]): info.get("image_file")
            for info in parsed.menu.values()
            if info.get("slot") == 1
        }

        assert images == {
            "component01.ini": os.path.join("nested", "component01.dds"),
            "component02.ini": os.path.join("nested", "component02.dds"),
        }


def test_namespace_preamble_reads_disk_text_and_staged_documents():
    text = "\n  NAMESPACE =   SomeMod  ; authored metadata\n\n[Constants]\n"
    assert extract_ini_namespace(text=text) == "SomeMod"
    document = IniDocument.from_string(text, path="staged.ini")
    assert extract_ini_namespace(document=document) == "SomeMod"
    assert extract_ini_namespace(
        text="[Constants]\nnamespace = ignored\n") is None


def _forwarded_fixture(tmp_path, controller, target_var="style",
                       target_default="1", target_namespace="Target"):
    menu_path = tmp_path / "Menu.ini"
    target_path = tmp_path / "mod(5).ini"
    menu_path.write_text(controller, encoding="utf-8")
    target_path.write_text(f"""namespace = {target_namespace}

[Constants]
global ${target_var} = {target_default}

[TextureOverrideComponent01]
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
if ${target_var} == 1
    drawindexed = 3, 0, 0
endif

[ResourceComponent01IB]
filename = component01.ib
format = DXGI_FORMAT_R32_UINT

[ResourceComponent01Position]
filename = component01-position.buf
stride = 12

[ResourceComponent01Texcoord]
filename = component01-texcoord.buf
stride = 8
""", encoding="utf-8")
    return analyze_mod_inis([str(menu_path), str(target_path)], str(tmp_path))


def test_snapshot_forwarding_keeps_menu_draw_and_provenance(tmp_path,
                                                            monkeypatch):
    _forwarded_fixture(tmp_path, """
[Constants]
global persist $value = 1
[CommandListButton]
$value = 1 - $value
[Present]
$\\Target\\style = $value
""")
    paths = [str(tmp_path / name) for name in ("Menu.ini", "mod(5).ini")]
    documents = {path: IniDocument.load(path) for path in paths}
    expected = analyze_mod_inis(paths, str(tmp_path), documents=documents)
    snapshot = build_mod_ini_snapshot(paths, str(tmp_path), documents,
                                      require_documents=True)
    monkeypatch.setattr("core.ini.sections.merge_sections", lambda *_a, **_k:
                        (_ for _ in ()).throw(AssertionError("merged INIs")))
    parsed = analyze_mod_inis(snapshot)
    assert parsed.menu == expected.menu
    assert parsed.toggles == expected.toggles
    assert parsed.defaults == expected.defaults
    assert parsed.groups == expected.groups
    assert parsed.groups[0]["draws"][0].conditions == [[{
        "var": "mod(5)::style", "value": "1", "negate": False}]]
    line = snapshot.records[1].sections["TextureOverrideComponent01"][0]
    assert line.source() == {"ini_path": paths[1], "line_no": 7,
                             "section": "TextureOverrideComponent01"}


def test_forwarded_button_images_follow_pulse_or_state_variables(tmp_path):
    menu_path = tmp_path / "Menu.ini"
    target_path = tmp_path / "mod(5).ini"
    menu_path.write_text(r"""
[Constants]
global $localA = 0
global $pulseA = 0
global $localB = 0
global $pulseB = 0

[CommandListAdvanceA]
$pulseA = 1 - $pulseA

[CommandListAdvanceB]
$pulseB = 1 - $pulseB

[CommandListArtworkA]
if $pulseA == 0
    ps-t100 = ResourceNormalA
else
    ps-t100 = ResourcePressedA
endif

[CommandListArtworkB]
if $localB == 1 || $localB == 2
    ps-t100 = ResourceNormalB
else
    ps-t100 = ResourcePressedB
endif

[Present]
$\Target\styleA = $localA
$localA = $localA + $pulseA
if $localA > 1
    $localA = 0
endif
$\Target\styleB = $localB
$localB = $localB + $pulseB
if $localB > 1
    $localB = 0
endif

[ResourceNormalA]
filename = ui/a.dds

[ResourcePressedA]
filename = ui/a.dds

[ResourceNormalB]
filename = ui/b.dds

[ResourcePressedB]
filename = ui/b.dds
""", encoding="utf-8")
    target_path.write_text("""namespace = Target

[Constants]
global $styleA = 0
global $styleB = 0

[TextureOverrideComponent01]
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
if $styleA == 1
    drawindexed = 3, 0, 0
endif
if $styleB == 1
    drawindexed = 3, 0, 0
endif

[ResourceComponent01IB]
filename = component01.ib
format = DXGI_FORMAT_R32_UINT

[ResourceComponent01Position]
filename = component01-position.buf
stride = 12

[ResourceComponent01Texcoord]
filename = component01-texcoord.buf
stride = 8
""", encoding="utf-8")

    parsed = analyze_mod_inis(
        [str(menu_path), str(target_path)], str(tmp_path))
    controls = {
        info["var"]: info for info in parsed.menu.values()
        if info.get("_pulse_var") is not None
    }

    assert {info["slot"] for info in controls.values()} == {1, 2}
    assert set(controls) == {"mod(5)::styleA", "mod(5)::styleB"}
    assert controls["mod(5)::styleA"]["image_file"] == "ui/a.dds"
    assert controls["mod(5)::styleB"]["image_file"] == "ui/b.dds"


@pytest.mark.parametrize("art_variable", ["clickPulse", "localState"])
def test_forwarded_button_image_uses_first_state_artwork(tmp_path, art_variable):
    parsed = _forwarded_fixture(tmp_path, rf"""
[Constants]
global $localState = 0
global $clickPulse = 0

[CommandListAdvance]
if cursor_x > $left && cursor_x < ($left + $width)
    if cursor_y > $top && cursor_y < ($top + $height)
        $clickPulse = 1 - $clickPulse
    endif
endif

[CommandListBackdrop]
x87 = $panelWidth
y87 = $panelHeight
z87 = $panelLeft
w87 = $panelTop
if ${art_variable} == 0
    ps-t100 = ResourceBackdrop
endif

[CommandListArtwork]
x87 = $width
y87 = $height
z87 = $left
w87 = $top
if ${art_variable} == 0
    ps-t100 = ResourceNormal
else
    ps-t100 = ResourcePressed
endif

[Present]
$\Target\style = $localState
$localState = $localState + $clickPulse
if $localState > 1
    $localState = 0
endif

[ResourceNormal]
filename = ui/on.dds

[ResourcePressed]
filename = ui/off.dds

[ResourceBackdrop]
filename = ui/backdrop.dds
""", target_var="style", target_default="0")

    control = next(iter(parsed.menu.values()))
    assert control["image_file"] == "ui/on.dds"


def _qualified_draw_ini(condition):
    return f"""[TextureOverrideComponent01]
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
if {condition}
    drawindexed = 3, 0, 0
endif

[ResourceComponent01IB]
filename = component01.ib
format = DXGI_FORMAT_R32_UINT

[ResourceComponent01Position]
filename = component01-position.buf
stride = 12

[ResourceComponent01Texcoord]
filename = component01-texcoord.buf
stride = 8
"""


def test_qualified_reads_resolve_owner_controls_without_colliding_with_animation(
        tmp_path):
    master = tmp_path / "Source01.ini"
    cv = tmp_path / "Source02.ini"
    og = tmp_path / "Source03.ini"
    master.write_text("""namespace = Fixture01\\Master

[Constants]
global persist $swapvar = 2

[KeySwap]
key = x
type = cycle
$swapvar = 1,2
""", encoding="utf-8")
    cv.write_text("""[Constants]
global $fps = 60
global $frameStart = 0
global $frameEnd = 2
global $swapvar = 0

[KeyCloth]
key = c
type = cycle
$cloth = 0,1

[Present]
if $\\Fixture01\\Master\\swapvar == 1
    $swapvar = (time * $fps % ($frameEnd - $frameStart + 1) + $frameStart) // 1
endif

[TextureOverrideComponent01]
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
if $\\Fixture01\\Master\\swapvar == 1
    Resource\\ZZMI\\Diffuse = ResourceCVDiffuse
elif $\\Fixture01\\Master\\swapvar == 2
    Resource\\ZZMI\\Diffuse = ResourceCVAltDiffuse
endif
if $cloth == 1 && $\\Fixture01\\Master\\swapvar == 1
    drawindexed = 3, 0, 0
endif

[ResourceComponent01IB]
filename = cv.ib
format = DXGI_FORMAT_R32_UINT

[ResourceComponent01Position]
filename = cv-position.buf
stride = 12

[ResourceComponent01Texcoord]
filename = cv-texcoord.buf
stride = 8

[ResourceCVDiffuse]
filename = cv.dds

[ResourceCVAltDiffuse]
filename = cv-alt.dds
""", encoding="utf-8")
    og.write_text(_qualified_draw_ini(
        r"$\Fixture01\Master\swapvar == 2"), encoding="utf-8")

    parsed = analyze_mod_inis(
        [str(master), str(cv), str(og)], str(tmp_path))
    master_toggle = next(
        info for info in parsed.toggles.values()
        if info["vars"].get("Source01::swapvar") == ["1", "2"])
    assert master_toggle["vars"] == {
        "Source01::swapvar": ["1", "2"],
    }

    cv_group = next(group for group in parsed.groups
                    if group["identity_source"].endswith(cv.name))
    cv_draw = cv_group["draws"][0]
    assert {(clause["var"], clause["value"])
            for clause in cv_draw.conditions[0]} == {
        ("Source02::cloth", "1"),
        ("Source01::swapvar", "1"),
    }
    assert cv_draw.texture_default("diffuse") == "cv.dds"
    assert cv_draw.texture_rules("diffuse") == []

    og_group = next(group for group in parsed.groups
                    if group["identity_source"].endswith(og.name))
    assert og_group["draws"][0].conditions == [[{
        "var": "Source01::swapvar", "value": "2",
        "negate": False,
    }]]

    cv_clock = next(clock for clock in parsed.animations
                    if clock.frame_var ==
                    "Source02::swapvar")
    assert cv_clock.conditions == [[{
        "var": "Source01::swapvar", "value": "1",
        "negate": False,
    }]]
    assert cv_clock.frame_var != "Source01::swapvar"


def test_unknown_and_ambiguous_qualified_reads_fail_open(tmp_path):
    consumer = tmp_path / "Consumer.ini"
    consumer.write_text(_qualified_draw_ini(
        r"$\DoesNotExist\Master\swapvar == 1"), encoding="utf-8")
    parsed = analyze_mod_inis([str(consumer)], str(tmp_path))
    assert parsed.groups[0]["draws"][0].conditions == []

    first = tmp_path / "First.ini"
    second = tmp_path / "Second.ini"
    first.write_text("""namespace = Same\\Master
[KeySwap]
key = x
type = cycle
$swapvar = 1,2
""", encoding="utf-8")
    second.write_text(first.read_text(encoding="utf-8"), encoding="utf-8")
    consumer.write_text(_qualified_draw_ini(
        r"$\Same\Master\swapvar == 1"), encoding="utf-8")
    parsed = analyze_mod_inis(
        [str(consumer), str(first), str(second)], str(tmp_path))
    assert parsed.groups[0]["draws"][0].conditions == []


def test_unsupported_forwarding_keeps_target_gate_fail_open(tmp_path):
    parsed = _forwarded_fixture(tmp_path, """
[Constants]
global $source = 1

[Present]
$\\Target\\style = $source
""", target_default="0")
    assert parsed.menu == {}
    assert parsed.groups[0]["draws"][0].conditions == []


def test_forwarded_state_cycle_uses_controller_default_and_wrap_limit(tmp_path):
    parsed = _forwarded_fixture(tmp_path, """
[Constants]
global persist $state = 3
global $pulse = 0

[CommandListButton]
$pulse = 1 - $pulse

[Present]
if $state > 3
    $state = 0
else
    $state = $state + $pulse
endif
$pulse = 0
$\\Target\\style = $state
""")
    controls = list(parsed.menu.values())
    assert len(controls) == 1
    assert controls[0]["values"] == ["0", "1", "2", "3"]
    assert parsed.defaults["mod(5)::style"] == "3"
    panel = build_menu_panel(parsed.menu, parsed.defaults)
    assert next(iter(panel.values()))["default"] == "3"


def test_sibling_pixel_draw_lists_use_the_names_callers_resolve():
    from app.mods.analysis import _sibling_pixel_draw_lists
    from core.ini.sections import parse_sections

    shine = "[CommandListShine]\nps-t11 = ResourceCube\ndrawindexed = 3, 0, 0\n[CommandListBind]\nvb0 = ResourceCube\n"
    records = [{"namespace": r"Mod\Shine", "sections": parse_sections("shine-01.ini", text=shine)},
               {"namespace": None, "sections": parse_sections("global-01.ini", text="[CommandListGlow]\nps = glow.hlsl\n")},
               {"namespace": None, "sections": parse_sections("global-02.ini", text="[CommandListDup]\nps = a.hlsl\n")},
               {"namespace": None, "sections": parse_sections("global-03.ini", text="[CommandListDup]\nps = b.hlsl\n")}]
    targets = {r"mod\shine": records[0]}
    assert _sibling_pixel_draw_lists(records, targets) == {r"commandlist\mod\shine\shine", "commandlistglow"}


_TRIMMED_BLEND_INI = """[TextureOverridePartA]
hash = 22222222
match_first_index = 0
ib = ResourcePartIB
vb0 = ResourcePartPosition
vb1 = ResourcePartTexcoord
vb2 = ResourcePartBlend
{binding}drawindexed = 6, 0, 0

[ResourcePartPosition]
type = Buffer
stride = 40
filename = part-position.buf

[ResourcePartTexcoord]
type = Buffer
stride = 20
filename = part-texcoord.buf

[ResourcePartBlend]
type = Buffer
stride = 16
filename = part-blend.buf

[ResourcePartIB]
type = Buffer
format = DXGI_FORMAT_R32_UINT
filename = part.ib
"""


@pytest.mark.parametrize("binding, expected", [
    pytest.param("\tResource\\ZZMI\\Diffuse = ref ResourcePartDiffuse\n"
                 "\trun = CommandList\\ZZMI\\SetTextures\n",
                 ("gimi_f32_u32_2", 2), id="zzmi-declares-two-influence-blend"),
    pytest.param("", ("wwmi_u8_8", 8), id="nothing-detected-keeps-packed-default"),
])
def test_unformatted_blend_encoding_follows_the_detected_format(tmp_path, binding, expected):
    ini_path = tmp_path / "part.ini"
    ini_path.write_text(_TRIMMED_BLEND_INI.format(binding=binding), encoding="utf-8")

    parsed = analyze_mod_inis([str(ini_path)], str(tmp_path))

    sources = {(draw.skinning_source.encoding, draw.skinning_source.influence_count)
               for group in parsed.groups for draw in group["draws"]}
    assert sources == {expected}
