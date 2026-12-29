"""Control-panel projections and lightweight semantic reads."""

from types import SimpleNamespace
import struct

import pytest

from app.mods.analysis import ParsedModAnalysis, build_mod_ini_snapshot
from app.mods.controls import (
    _gating_vars, _gating_vars_from_groups, load_control_state,
    load_present_state, unwired_pending_sections,
)
from app.mods.loader import load_mod, load_semantic_state
from core.ini.document import IniDocument
from tests.support_snapshot import snapshot_context

from app.mods.controls import build_toggle_panel


def test_resource_conditioned_copy_preserves_authored_order_and_preview_values():
    from core.ini.analysis import analyze_ini
    from core.ini.sections import parse_sections
    from core.ini.simulation import discover_toggles

    sections = parse_sections("generated.ini", text="""
        [Constants]
        global $source = 1
        global $shown = 0
        global $distance = 0
        [FilterSample]
        match_dhash = 12345678abcdef01
        [KeyChange]
        key = P
        condition = $distance == 0
        type = cycle
        $source = 0,1,2
        [Present]
        run = CommandListCopy
        [CommandListCopy]
        if ps-t5->format == 42
            $distance = ps-t5->HammingDistance(FilterSample)
        else
            $distance = -1
        endif
        $shown = 2 - $source
        [TextureOverridePart]
        hash = 12345678
        if $shown == 2
            drawindexed = 3,0,0
        endif
    """)
    analysis = analyze_ini(sections, toggle_discovery=discover_toggles, var_prefix="a.")
    entry = analysis.toggles["a.KeyChange"]
    assert entry["vars"] == {"a.source": ["0", "1", "2"]}
    assert "a.shown" in analysis.gating_vars
    panel = build_toggle_panel(analysis.toggles, analysis.defaults, {"a.shown"})
    item = panel["a.KeyChange"]
    assert not item["readonly"]
    assert [(v["var"], v["values"]) for v in item["cycle_vars"]] == [
        ("a.source", ["0", "1", "2"]), ("a.shown", ["2", "1", "0"])]


def test_shader_only_choices_preserve_guarded_assignments_across_draws():
    from core.geometry.draw_call import SlotTextureBinding

    key = {"name": "Tint", "key": "T", "key_display": "", "source": None,
           "vars": {"tint": ["0", "1"]}}
    slots = [SlotTextureBinding(4, f"Resource{i}", f"{i}.dds", replay=(1,),
                                conditions=((("tint", str(i), False),),)) for i in range(2)]
    groups = [{"draws": [{"slot_textures": slots}] * 2}]
    panel = build_toggle_panel({"KeyTint": key}, {}, set(), groups=groups)
    assert panel["KeyTint"]["shader_choices"] == [
        {"slot": 4, "resource": item.resource, "conditions": item.dnf} for item in slots]


def test_unwired_pending_sections_uses_full_staged_snapshot(tmp_path,
                                                          monkeypatch):
    menu_path = tmp_path / "nested" / "Menu.ini"
    draw_path = tmp_path / "Component01.ini"
    menu = IniDocument.from_string(
        "namespace = Controls\n"
        "[Constants]\nglobal persist $style = 0\n"
        "[KeyStyle]\ntype = cycle\n$style = 0,1\n",
        path=str(menu_path))
    draw = IniDocument.from_string(
        "[TextureOverrideComponent01]\n"
        "ib = ResourceIB\nvb0 = ResourcePosition\n"
        "vb1 = ResourceTexcoord\n"
        "if $\\Controls\\style == 1\ndrawindexed = 3,0,0\nendif\n"
        "[ResourceIB]\nfilename = component01.ib\nformat = R32_UINT\n"
        "[ResourcePosition]\nfilename = position.buf\nstride = 12\n"
        "[ResourceTexcoord]\nfilename = texcoord.buf\nstride = 8\n",
        path=str(draw_path))
    paths = [str(menu_path), str(draw_path)]
    snapshot = build_mod_ini_snapshot(
        paths, str(tmp_path), {paths[0]: menu, paths[1]: draw},
        require_documents=True)
    from app.mods import controls
    real_analyze = controls.analyze_mod_inis
    analyzed = []

    def analyze(current):
        analyzed.append(current)
        return real_analyze(current)

    monkeypatch.setattr(controls, "analyze_mod_inis", analyze)
    assert unwired_pending_sections(snapshot, {
        "nested/Menu.ini": ["KeyStyle"]}) == {}
    assert analyzed == [snapshot]

    unwired_draw = IniDocument.from_string(
        draw.to_string().replace("$\\Controls\\style", "$other"),
        path=str(draw_path))
    changed = build_mod_ini_snapshot(
        paths, str(tmp_path), {paths[0]: menu, paths[1]: unwired_draw},
        require_documents=True)
    assert unwired_pending_sections(changed, {
        "nested/Menu.ini": ["KeyStyle"]}) == {
            "nested/Menu.ini": ["KeyStyle"]}


def test_indirect_controls_survive_load_staged_reload_and_dependency_cycles(tmp_path):
    text = """[Present]
if $Style < 2
$stage = 1
else
$stage = 0
endif
if $stage == 1
$visible = 1
else
$visible = 0
endif
if $visible == 1
$stage = 1
endif
[Constants]
global persist $Style = 0
global $stage = 0
global $visible = 0
global persist $Unused = 0
[KeyStyle]
type = cycle
$Style = 0,1,2
[KeyUnused]
type = cycle
$Unused = 0,1
[TextureOverrideComponent01]
vb0 = ResourcePosition
vb1 = ResourceTexcoord
ib = ResourceComponent01IB
if $visible == 1
drawindexed = 3,0,0
endif
[ResourcePosition]
filename = position.buf
stride = 12
[ResourceTexcoord]
filename = texcoord.buf
stride = 8
[ResourceComponent01IB]
filename = component01.ib
format = R32_UINT
"""
    path = tmp_path / "mod.ini"
    path.write_text(text, encoding="utf-8")
    original = path.read_bytes()
    (tmp_path / "position.buf").write_bytes(struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0))
    (tmp_path / "texcoord.buf").write_bytes(struct.pack("<6f", 0, 0, 1, 0, 0, 1))
    (tmp_path / "component01.ib").write_bytes(struct.pack("<3I", 0, 1, 2))
    context = snapshot_context(str(tmp_path), [str(path)])
    full = load_mod(context=context)
    assert not full.get("error")
    assert set(full["controls"]["toggles"]) == {"KeyStyle"}
    assert full["state"]["defaults"]["stage"] == "0"
    assert len(full["meshes"]) == 1
    active = set(full["meshes"])
    for state in (load_control_state(context, active_mesh_keys=active),
                  load_semantic_state(context, active_mesh_keys=active)):
        assert state["controls"] == full["controls"]
    staged = text.replace("if $stage == 1", "if $Unused == 1")
    staged_context = snapshot_context(
        str(tmp_path), [str(path)],
        {str(path): IniDocument.from_string(staged, path=str(path))})
    updated = load_control_state(staged_context, active_mesh_keys=active)
    assert set(updated["controls"]["toggles"]) == {"KeyUnused"}
    restored = load_control_state(context, active_mesh_keys=active)
    assert restored["controls"] == full["controls"]
    assert path.read_bytes() == original


def _key(name, varvals, key="", key_display="", source=None, ini_path="mod.ini"):
    return {
        "name": name, "key": key, "key_display": key_display,
        "vars": dict(varvals), "source": source,
        "ini_path": ini_path, "section": f"Key{name}",
    }


def test_gating_variable_collection_covers_draw_and_variant_conditions():
    draw = {
        "conditions": [[{"var": "draw", "value": "1", "negate": False}]],
        "texture_variants": [{"conditions": [[{
            "var": "texture", "value": "1", "negate": False,
        }]]}],
        "normal_map_variants": [{"conditions": [[{
            "var": "normal", "value": "1", "negate": False,
        }]]}],
        "normal_data_variants": [{"conditions": [[{
            "var": "normal_data", "value": "1", "negate": False,
        }]]}],
        "light_map_variants": [{"conditions": [[{
            "var": "light", "value": "1", "negate": False,
        }]]}],
        "material_map_variants": [{"conditions": [[{
            "var": "material", "value": "1", "negate": False,
        }]]}],
    }
    expected = {"draw", "texture", "normal", "normal_data", "light", "material"}

    assert _gating_vars({"Component01-1": draw}) == expected
    assert _gating_vars_from_groups([{"draws": [draw]}]) == expected


def test_wired_toggle_shows_only_its_gating_vars():
    """Wired sections show gating vars but retain the full record tuple."""
    master = "\\Some\\Master\\State"
    toggle_keys = {"KeyUpper": _key("Upper", {
        "Upper": ["0", "1"], master: ["0", "1", "2"],
    })}
    panel = build_toggle_panel(toggle_keys, {}, gating_vars={"Upper"}, mod_dir=None)
    assert "KeyUpper" in panel
    entry = panel["KeyUpper"]
    assert entry["wired"] is True
    assert [v["var"] for v in entry["vars"]] == ["Upper"]
    assert [v["var"] for v in entry["cycle_vars"]] == ["Upper", master]
    assert entry["cycle_vars"][1]["values"] == ["0", "1", "2"]


@pytest.mark.parametrize(
    "ini_path, variables, pending, expected_vars",
    [
        ("mod.ini", {"Fresh": ["0", "1", "2"]},
         {"mod.ini": {"KeyNew"}}, ["Fresh"]),
        ("mod.ini", {"Fresh": ["0", "1"]}, None, None),
        ("other.ini", {"Fresh": ["0", "1"]},
         {"mod.ini": {"KeyNew"}}, None),
        ("mod.ini", {
            "Local": ["0", "1"],
            "\\Mod\\Master\\swapvar": ["0", "1", "2"],
        }, {"mod.ini": {"KeyNew"}}, ["Local"]),
    ],
    ids=("pending-same-ini", "not-pending", "pending-other-ini",
         "namespaced-vars-excluded"),
)
def test_unwired_toggle_visibility_policy(
        ini_path, variables, pending, expected_vars):
    toggle_keys = {"KeyNew": _key("New", variables, ini_path=ini_path)}
    panel = build_toggle_panel(
        toggle_keys, {}, gating_vars=set(), mod_dir=None,
        pending_new_sections=pending,
    )
    if expected_vars is None:
        assert panel == {}
    else:
        assert panel["KeyNew"]["wired"] is False
        assert [item["var"] for item in panel["KeyNew"]["vars"]] == expected_vars


def test_present_state_does_not_build_geometry(
        tmp_path, monkeypatch):
    ini_path = tmp_path / "mod.ini"
    ini_path.write_text(
        "[KeyModViewerPresent]\n"
        "key = p\n"
        "type = cycle\n"
        "$Input01 = 0,1\n",
        encoding="utf-8",
    )
    context = snapshot_context(str(tmp_path), [str(ini_path)])

    monkeypatch.setattr(
        "app.mods.load_modules.default.build_mesh_semantics",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("PRESENT reads must not build mesh semantics")),
    )
    present = load_present_state(context)

    assert present["item"]["key_raw"] == "p"
    assert present["item"]["count"] == 2


def test_control_state_does_not_build_geometry(
        tmp_path, monkeypatch):
    (tmp_path / "icon.dds").write_bytes(b"texture source")
    (tmp_path / "Component01Choice.png").write_bytes(b"synthetic texture")
    parsed = ParsedModAnalysis(
        groups=[{"name": "Component01", "draws": [{"conditions": [[{
            "var": "Input01", "value": "1", "negate": False,
        }]], "texture_variants": []}]}],
        toggles={"KeyInput01": {
            "name": "Input01", "key_display": "", "key": "",
            "source": None, "ini_path": str(tmp_path / "mod.ini"),
            "section": "KeyInput01", "vars": {"Input01": ["0", "1"]},
        }},
        menu={"Menu01": {
            "name": "Option01", "slot": 1, "source": None, "section": "CommandListMenu",
            "var": "option01", "values": ["0", "1"], "effects": [], "image_file": "icon.dds",
        }}, defaults={"Input01": "0"}, state_rules=[], present={},
        game=SimpleNamespace(game="unknown"),
    )
    context = snapshot_context(str(tmp_path), [str(tmp_path / "mod.ini")])
    monkeypatch.setattr(
        "app.mods.controls.analyze_mod_inis", lambda *args, **kwargs: parsed)

    semantic_calls = []

    def build_semantics(*args, **kwargs):
        semantic_calls.append((args, kwargs))
        return {"Component01-1": {"conditions": [[{
            "var": "Input01", "value": "1", "negate": False,
        }]]}}

    monkeypatch.setattr("app.mods.load_modules.default.build_mesh_semantics", build_semantics)

    result = load_control_state(
        context, active_mesh_keys={"Component01-1"},
        menu_image_source=lambda _path: "/texture/test/0.dds")

    assert semantic_calls
    assert [item["file"] for item in parsed.groups[0]["texture_candidates"]] == [
        "Component01Choice.png"]
    assert not parsed.groups[0]["draws"][0].get("texture_default_file")
    assert set(result["controls"]["toggles"]) == {"KeyInput01"}
    assert result["controls"]["menu"]["Menu01"]["image"] == "/texture/test/0.dds"
    detached = load_control_state(context, active_mesh_keys={"Component01-1"})
    assert "image" not in detached["controls"]["menu"]["Menu01"]


def test_rule_derived_wwmi_shape_keys_deform_meshes_without_menu_controls(tmp_path):
    text = r"""
[Constants]
global $shapekey_vertex_offset_batch0 = 0
global persist $outfit = 0
global $fitShape
global $farShape

[KeyOutfit]
key = vk_f1
type = cycle
$outfit = 0,1

[Present]
run = CommandListSetShapes

[CommandListSetShapes]
$\WWMIv1\shapekey_id = 0
$\WWMIv1\shapekey_value = $fitShape
$\WWMIv1\shapekey_id = 1
$\WWMIv1\shapekey_value = $farShape

[TextureOverrideComponent01]
hash = 00000001
ib = ResourceComponent01IB
vb0 = ResourcePosition
vb1 = ResourceTexcoord
if $outfit == 0
    $fitShape = 1
    $farShape = 1
else
    $fitShape = 0
    $farShape = 0
endif
drawindexed = 3, 0, 0

[CommandListSetupShapeKeysBatch]
cs-t33 = ResourceShapeKeyOffsetBuffer
[CommandListLoadShapeKeysBatch]
cs-t0 = ResourceShapeKeyVertexIdBuffer
cs-t1 = ResourceShapeKeyVertexOffsetBuffer

[ResourcePosition]
filename = position.buf
stride = 12
[ResourceTexcoord]
filename = texcoord.buf
stride = 8
[ResourceComponent01IB]
filename = component01.ib
format = R32_UINT
[ResourceShapeKeyOffsetBuffer]
filename = offsets.buf
[ResourceShapeKeyVertexIdBuffer]
filename = ids.buf
[ResourceShapeKeyVertexOffsetBuffer]
filename = deltas.buf
"""
    path = tmp_path / "mod.ini"
    path.write_text(text, encoding="utf-8")
    (tmp_path / "position.buf").write_bytes(
        struct.pack("<12f", 0, 0, 0, 1, 0, 0, 0, 1, 0, 1, 1, 0))
    (tmp_path / "texcoord.buf").write_bytes(struct.pack("<8f", *([0.] * 8)))
    (tmp_path / "component01.ib").write_bytes(struct.pack("<3I", 0, 1, 2))
    # Key 0 moves drawn vertex 1; key 1 only moves the undrawn vertex 3.
    (tmp_path / "offsets.buf").write_bytes(struct.pack("<3I", 0, 1, 2))
    (tmp_path / "ids.buf").write_bytes(struct.pack("<2I", 1, 3))
    (tmp_path / "deltas.buf").write_bytes(
        struct.pack("<3e6x3e6x", .5, .25, -.5, 1., 1., 1.))
    full = load_mod(context=snapshot_context(str(tmp_path), [str(path)]))
    assert not full.get("error")
    assert full["controls"]["menu"] == {}
    assert [source["vars"] for source in
            full["controls"]["present"]["target_inis"]] == [["outfit"]]
    assert {(rule["var"], rule["value"]) for rule in full["state"]["rules"]} == {
        ("fitShape", "1"), ("fitShape", "0"), ("farShape", "1"), ("farShape", "0")}
    (mesh,) = full["meshes"].values()
    assert [target["var"] for target in mesh["shape_targets"]] == ["fitShape"]
