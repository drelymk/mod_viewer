import hashlib
import json
import struct
import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.assets import surface_effects
from app.assets.game_extract.materials import MaterialReader
from app.assets.game_extract import component_textures, unity_dds, unreal_textures
from app.assets.game_extract import pipeline, runtime
from app.assets.game_extract.unreal_materials import MaterialExport
from app.assets.loader.models import make_texture
from app.assets.material_evidence import material_id
from core.games.registry import asset_spec
from core.games.surface_effects import parse_surface_effects, surface_parameters

SPEC = asset_spec("WWMI")


@pytest.mark.parametrize(("format_id", "slot", "role"), [
    (78, "eye_mask", "diffuse"),
    (99, "matcap", "diffuse"),
    (77, "eye_mask", "light_map"),
    (98, "matcap", "light_map"),
    (None, "matcap", "diffuse"),
    (None, "glint", "light_map"),
])
def test_auxiliary_transport_preserves_dds_color_space(tmp_path, format_id, slot, role):
    header = bytearray(148 if format_id is not None else 128)
    header[:4] = b"DDS "
    for offset, value in ((4, 124), (12, 4), (16, 4), (28, 1), (76, 32), (80, 4)):
        struct.pack_into("<I", header, offset, value)
    header[84:88] = b"DX10" if format_id is not None else b"DXT1"
    if format_id is not None:
        for offset, value in ((128, format_id), (132, 3), (140, 1)):
            struct.pack_into("<I", header, offset, value)
    path = tmp_path / "texture.dds"
    path.write_bytes(header)
    assert surface_effects.auxiliary_role(path, SPEC.surface_effects["auxiliary_textures"][slot].get("legacy_srgb")) == role


def section():
    native = dict(
        parent="Client/Content/Aki/Character/MaterialInstance/Material/MI_Char_Eye",
        textures={name: dict(package="Game/" + name) for name in ("MainTex", "MatCapTex", "HeightLightMap", "EM")},
        switches=dict(UseMatCap=True, UseHeightLightShape=True),
        floats=dict(HeightLightMax=0.5, LightEmissiveInt=0.8),
    )
    row = dict(object="Object", first_index=0, index_count=3, material=material_id(native),
               geometry_hash="abcd", vertex_sha256=hashlib.sha256(b"vertices").hexdigest(),
               index_sha256=hashlib.sha256(b"indices").hexdigest())
    rows = [[f"TextureSlot{i:02}", ".dds", str(i), f"map{i}.dds", label]
            for i, label in enumerate(("Diffuse", "MatCapTex", "HeightLightMap", "EM"))]
    document = dict(game="wuwa", components=[row], materials={row["material"]: native})
    return document, rows


def test_surface_requires_exact_geometry_and_unique_material_maps():
    document, rows = section()
    key = ("Object", 0, 3)
    indexed = surface_effects.sections(document, "wuwa")
    result = surface_effects.resolve(indexed[key], "abcd", b"vertices", b"indices", rows, SPEC)
    assert result["maps"] == dict(matcap="map1.dds", glint="map2.dds", eye_mask="map3.dds")
    assert result["eyeWidth"] == [1, 1]
    assert surface_effects.resolve(indexed[key], "abcd", b"changed", b"indices", rows, SPEC) is None
    assert surface_effects.resolve(indexed[key], "other", b"vertices", b"indices", rows, SPEC) is None
    rows.append(["TextureSlot09", ".dds", "9", "other.dds", "MatCapTex"])
    result = surface_effects.resolve(indexed[key], "abcd", b"vertices", b"indices", rows, SPEC)
    assert "matcap" not in result["maps"]


def test_shared_staged_map_keeps_each_slots_capture_check():
    document, rows = section()
    evidence = surface_effects.sections(document, "wuwa")[("Object", 0, 3)]
    name = surface_effects.map_filename(b"shared")
    rows.extend([["TextureExtra01", ".dds", "", name, "MatCapTex"],
                 ["TextureExtra02", ".dds", "", name, "HeightLightMap"]])
    result = surface_effects.resolve(evidence, "abcd", b"vertices", b"indices", rows, SPEC)
    assert result["conflicts"] == {"matcap": "map1.dds", "glint": "map2.dds"}


def test_surface_rejects_changed_or_duplicate_material_evidence():
    document, rows = section()
    key = ("Object", 0, 3)
    document["materials"][document["components"][0]["material"]]["switches"]["UseMatCap"] = False
    assert surface_effects.sections(document, "wuwa")[key] is None
    document, rows = section()
    document["components"].append(document["components"][0].copy())
    assert surface_effects.sections(document, "wuwa")[key] is None
    assert not surface_effects.sections(dict(document, game="other"), "wuwa")


def test_surface_requires_switches_and_paint():
    document, rows = section()
    native = next(iter(document["materials"].values()))
    native["switches"] = {}
    native["floats"] = {}
    row = document["components"][0]
    document["materials"] = {material_id(native): native}
    row["material"] = material_id(native)
    indexed = surface_effects.sections(document, "wuwa")
    assert surface_effects.resolve(indexed[("Object", 0, 3)], "abcd", b"vertices", b"indices", rows, SPEC) is None
    document, rows = section()
    indexed = surface_effects.sections(document, "wuwa")
    assert surface_effects.resolve(indexed[("Object", 0, 3)], "abcd", b"vertices", b"indices", rows[1:], SPEC) is None


def test_surface_uses_profile_parameter_names_and_extracted_labels():
    document, rows = section()
    native = next(iter(document["materials"].values()))
    native["parent"] = "Example/Content/Materials/Eye"
    native["textures"] = {name: dict(package="Game/" + name) for name in ("Reflection", "Spark", "Stencil")}
    native["switches"] = dict(ReflectOn=True, SparkOn=True)
    native["floats"] = dict(Power=0.7, Amount=2, Width=1.5)
    row = document["components"][0]
    row["material"] = material_id(native)
    document["materials"] = {row["material"]: native}
    document["game"] = "example"
    effects = SPEC.surface_effects
    matcap = dict(effects["matcap"], texture="Reflection", switch="ReflectOn", strength="Amount")
    eye = dict(effects["eye"], mask="Stencil", width_x="Width", width_y="Width", glint_channel="g")
    spec = replace(SPEC, surface_effects=dict(matcap=matcap, eye=eye, face_parents=()),
                   portrait=tuple(dict(iris=native["parent"], glint="Spark", glintSwitch="SparkOn", glintPower="Power").items()),
                   texture_slot_labels=dict(Reflection="MatCap", Spark="EyeHighlight", Stencil="EyeMask"))
    for item, label in zip(rows, ("Diffuse", "MatCap", "EyeHighlight", "EyeMask")):
        item[4] = label
    evidence = surface_effects.sections(document, "example")[("Object", 0, 3)]
    result = surface_effects.resolve(evidence, "abcd", b"vertices", b"indices", rows, spec)
    assert result["maps"] == dict(matcap="map1.dds", glint="map2.dds", eye_mask="map3.dds")
    assert result["glintPower"] == 0.7
    assert result["matcapStrength"] == 2
    assert result["eyeWidth"] == [1.5, 1.5]
    assert result["glintChannel"] == "g"


def test_surface_export_resolves_master_defaults_and_instance_overrides(tmp_path):
    child, master = "Client/Content/Test/Child", "Client/Content/Test/Master"
    master_row = dict(Type="Material", Properties={}, CachedExpressionData=dict(Parameters={
        "RuntimeEntries": dict(ParameterInfos=[dict(Name="eyescale"), dict(Name="HeightLightMax")]),
        "ScalarValues": [0.8, 1.0],
        "RuntimeEntries[1]": dict(ParameterInfos=[dict(Name="HeightLight_Color")]),
        "VectorValues": [dict(R=1, G=0.5, B=0.25, A=1)],
    }))
    child_row = dict(Type="MaterialInstanceConstant", Properties=dict(
        Parent=dict(ObjectPath=master + ".0"),
        ScalarParameterValues=[dict(ParameterInfo=dict(Name="heightlightmax"), ParameterValue=0.45)],
    ))
    rows = {child: [child_row], master: [master_row]}
    names = surface_parameters(SPEC)
    reader = MaterialReader(lambda package, _folder: rows[package], tmp_path, None,
                            inherit_textures=True, surface_parameters=names)
    facts = reader.facts(child)
    export = MaterialExport(names)
    export.add(dict(object="Object", first_index=0, index_count=3, geometry_hash="abcd",
                    vertex_sha256="a", index_sha256="b"), "mesh", 0, facts)
    material = next(iter(export.materials.values()))
    assert material["surface_parameters"]["floats"]["eye_scale"] == 0.8
    assert material["surface_parameters"]["floats"]["eye_height_max"] == 0.45
    assert material["surface_parameters"]["vectors"]["eye_color"]["G"] == 0.5
    assert "EyeScale" not in material["floats"]


def test_surface_export_keeps_inherited_bindings_and_cleared_overrides(tmp_path):
    child, master = "Client/Content/Test/Child", "Client/Content/Test/Master"
    master_row = dict(Type="Material", Properties=dict(
        TextureParameterValues=[dict(ParameterInfo=dict(Name="MatCapTex"),
                                     ParameterValue=dict(ObjectPath="Client/Content/Test/Texture.0"))],
        StaticParameters=dict(StaticSwitchParameters=[dict(ParameterInfo=dict(Name="UseMatCap"), Value=True)]),
    ))
    child_row = dict(Type="MaterialInstanceConstant", Properties=dict(Parent=dict(ObjectPath=master + ".0")))
    rows = {child: [child_row], master: [master_row]}
    names = surface_parameters(SPEC)

    def exported():
        reader = MaterialReader(lambda package, _folder: rows[package], tmp_path, None,
                                inherit_textures=True, surface_parameters=names)
        export = MaterialExport(names)
        export.add(dict(object="Object", first_index=0, index_count=3, geometry_hash="abcd",
                        vertex_sha256="a", index_sha256="b"), "mesh", 0, reader.facts(child))
        return next(iter(export.materials.values()))

    inherited = exported()["surface_parameters"]
    assert inherited["textures"]["MatCapTex"]["package"] == "Client/Content/Test/Texture"
    assert inherited["switches"]["UseMatCap"] is True
    child_row["Properties"].update(
        TextureParameterValues=[dict(ParameterInfo=dict(Name="MatCapTex"), ParameterValue=None)],
        StaticParameters=dict(StaticSwitchParameters=[dict(ParameterInfo=dict(Name="UseMatCap"), Value=False)]),
    )
    cleared = exported()
    assert cleared["textures"]["MatCapTex"] is None
    assert cleared["switches"]["UseMatCap"] is False
    assert not cleared["surface_parameters"]["textures"]
    assert not cleared["surface_parameters"]["switches"]

    child_row["Properties"]["ScalarParameterValues"] = [
        dict(ParameterInfo=dict(Name=name), ParameterValue=value)
        for name, value in (("EyeScale", 1), ("eyesCALE", 2))
    ]
    assert exported()["surface_parameters"]["floats"]["eye_scale"] is None


def test_surface_uses_saved_authored_parameters_before_local_values():
    document, rows = section()
    native = next(iter(document["materials"].values()))
    native["surface_parameters"] = dict(
        floats=dict(matcap_strength=2, matcap_metal_strength=5, eye_scale=0.8,
                    eye_height_max=0.7, eye_position_x=0.4, eye_position_y=0.6, eye_rotation=0.25),
        vectors=dict(eye_color=dict(R=0.2, G=0.4, B=0.6, A=1)),
    )
    row = document["components"][0]
    row["material"] = material_id(native)
    document["materials"] = {row["material"]: native}
    evidence = surface_effects.sections(document, "wuwa")[("Object", 0, 3)]
    result = surface_effects.resolve(evidence, "abcd", b"vertices", b"indices", rows, SPEC)
    assert result["matcapStrength"] == 2
    assert result["matcapMetalStrength"] == 5
    assert result["glintPower"] == 0.7
    assert result["eyeScale"] == 0.8
    assert result["eyePosition"] == [0.4, 0.6]
    assert result["eyeRotation"] == 0.25
    assert result["eyeColor"] == [0.2, 0.4, 0.6]


@pytest.mark.parametrize("enabled", [True, False])
def test_surface_uses_resolved_inherited_bindings_and_overrides(enabled):
    document, rows = section()
    native = next(iter(document["materials"].values()))
    inherited = native["textures"].pop("MatCapTex")
    native["switches"].pop("UseMatCap")
    native["surface_parameters"] = dict(textures=dict(MatCapTex=inherited if enabled else None),
                                        switches=dict(UseMatCap=enabled))
    row = document["components"][0]
    row["material"] = material_id(native)
    document["materials"] = {row["material"]: native}
    evidence = surface_effects.sections(document, "wuwa")[("Object", 0, 3)]
    result = surface_effects.resolve(evidence, "abcd", b"vertices", b"indices", rows, SPEC)
    assert ("matcap" in result["maps"]) is enabled


@pytest.mark.parametrize("captured_match", [False, True])
def test_extracted_matcap_reaches_viewer_with_or_without_captured_slot(tmp_path, captured_match):
    asset = tmp_path / "Asset"
    folder = asset / "Object"
    folder.mkdir(parents=True)
    data = unity_dds.wrap(4, 4, 28, bytes(range(64)))
    rows = [["TextureSlot00", ".dds", "paint", "Components-0 t=paint.dds", "Diffuse"]]
    if captured_match:
        (folder / "Components-0 t=cap.dds").write_bytes(data)
        rows.append(["TextureSlot01", ".dds", "cap", "Components-0 t=cap.dds"])
    metadata = folder / "Metadata.json"
    metadata.write_text(json.dumps(dict(components=[dict(texture_hashes=[rows])])))
    output = tmp_path / "output"
    component_textures.stage(asset, [dict(object="Object", component_ordinal=0)],
                             {str(metadata): hashlib.sha256(metadata.read_bytes()).hexdigest()},
                             {0: {"surface": {"MatCapTex": ("cap.dds", data)}}}, output,
                             label_names={"MatCapTex": "MatCap"})
    root = output / "AssetFiles"
    if captured_match:
        (root / "Object" / "Components-0 t=cap.dds").write_bytes(data)
    staged = json.loads((root / "Object" / "Metadata.json").read_text())["components"][0]["texture_hashes"][0]
    document, _ = section()
    evidence = surface_effects.sections(document, "wuwa")[("Object", 0, 3)]
    resolved = surface_effects.resolve(evidence, "abcd", b"vertices", b"indices", staged, SPEC)
    assert resolved and "matcap" in resolved["maps"]
    part = SimpleNamespace(surface_effects=resolved, uvs=b"uv", metadata_path="Object/Metadata.json",
                           asset_path="Object", component_ordinal=0)
    entry, textures = dict(tex_key="paint"), {}
    surface_effects.register(part, entry, str(root), textures, None, make_texture)
    assert entry["material_features"]["surface"]["matcap"] and len(textures) == 1
    if not captured_match:
        (root / "Object" / resolved["maps"]["matcap"]).write_bytes(b"changed")
        entry, textures = dict(tex_key="paint"), {}
        surface_effects.register(part, entry, str(root), textures, None, make_texture)
        assert not textures


def test_surface_staging_reuses_labeled_extra(tmp_path):
    folder = tmp_path / "Object"
    folder.mkdir()
    data = unity_dds.wrap(4, 4, 28, bytes(range(64)))
    name = surface_effects.map_filename(data)
    (folder / name).write_bytes(data)
    rows = [["TextureExtra01", ".dds", "", name, "MatCap"]]
    metadata = folder / "Metadata.json"
    metadata.write_text(json.dumps(dict(components=[dict(texture_hashes=[rows])])), encoding="utf-8")
    output = tmp_path / "output"

    written = component_textures.stage(
        tmp_path, [dict(object="Object", component_ordinal=0)],
        {str(metadata): hashlib.sha256(metadata.read_bytes()).hexdigest()},
        {0: {"surface": {"MatCapTex": ("map.dds", data)}}}, output,
        label_names={"MatCapTex": "MatCap"})

    assert written == ["Object/Metadata.json"]
    assert not list((output / "AssetFiles").glob("**/*.dds"))


def test_game_texture_reader_falls_back_to_main_archives(tmp_path):
    calls = []
    client = object.__new__(runtime.Client)
    client.work, client.paks = tmp_path, tmp_path / "Paks"
    (tmp_path / "HD").mkdir()
    (tmp_path / "UHD").mkdir()

    def export(_package, _destination, tier):
        calls.append(tier)
        if tier != "base":
            raise ValueError("Texture unavailable")
        path = tmp_path / "texture.mip"
        path.write_bytes(bytes(range(64)))
        return path, dict(width=4, height=4, format="PF_R8G8B8A8", srgb=True)

    client.texture = export
    data = unreal_textures.TextureReader(client, threading.Event()).read_dds("Client/Content/Test/Texture")
    assert calls == ["HD", "UHD", "base"]
    assert data[:4] == b"DDS "
    assert not (tmp_path / "texture.mip").exists()


@pytest.mark.parametrize(("parent", "held", "switched", "expected"), [
    ("Master", False, False, True), ("Master", True, False, True),
    ("Other", False, False, False), ("Master", False, True, False),
])
def test_masked_paint_uses_section_clip_only_for_configured_parent(tmp_path, monkeypatch, parent, held, switched, expected):
    facts = dict(blend="BLEND_Masked", opacity=None, switch=switched, clip=0.37,
                 params={"Paint": "Example/Content/Test/Color"}, native=dict(parent="Example/Content/Test/" + parent))
    monkeypatch.setattr(pipeline, "MaterialReader", lambda *a, **kw: SimpleNamespace(facts=lambda _: facts))
    monkeypatch.setattr(pipeline, "mesh_sections", lambda _: (None, None))
    monkeypatch.setattr(pipeline, "section_material", lambda *a: "Example/Content/Test/Material")
    labels = {}
    objects, unread, roles = pipeline.component_opacity(
        SimpleNamespace(work=tmp_path), [dict(object="Object", first_index=0, index_count=3)],
        {0: ("mesh", 0)}, {"mesh": []}, None, None, read_texture=lambda _: b"dds",
        masked_diffuse_parameter="Paint", masked_diffuse_parent="Master", slot_label_inputs=labels,
        has_diffuse={0} if held else set())
    assert not unread
    assert objects["Object"][0].get("alpha_cutoff") == (0.37 if expected else None)
    assert ("diffuse" in roles.get(0, {})) == (expected and not held)
    assert ("Paint" in labels[0]) != expected


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("slot", ["matcap", "iris_sdf"])
def test_auxiliary_extraction_uses_effective_switch(tmp_path, monkeypatch, enabled, slot):
    binding = SPEC.surface_effects["auxiliary_textures"][slot]
    facts = dict(blend="BLEND_Opaque", opacity=None, switch=False, params={binding["parameter"]: "Client/Content/Test/Cap"},
                 effective=dict(switches={binding["switch"]: enabled}))
    monkeypatch.setattr(pipeline, "MaterialReader", lambda *a, **kw: SimpleNamespace(facts=lambda _: facts))
    monkeypatch.setattr(pipeline, "mesh_sections", lambda _: (None, None))
    monkeypatch.setattr(pipeline, "section_material", lambda *a: "Client/Content/Test/Material")
    client = SimpleNamespace(work=tmp_path)
    captured = [dict(object="Object", first_index=0, index_count=3)]
    reads = []
    _, unread, roles = pipeline.component_opacity(
        client, captured, {0: ("mesh", 0)}, {"mesh": []}, None, None,
        read_texture=lambda name: reads.append(name) or b"dds", auxiliary=SPEC.surface_effects["auxiliary_textures"])
    assert not unread
    assert bool(reads) is enabled
    assert ("surface" in roles.get(0, {})) is enabled


@pytest.mark.parametrize(("offsets", "expected", "comparison"), [
    ([4], "0", "near"),
    ([4, 0], "1", "exact"),
    ([4, 5], None, "ambiguous"),
    ([9], None, "unmatched"),
])
def test_surface_slot_labels_cannot_duplicate_game_binding(tmp_path, offsets, expected, comparison):
    folder = tmp_path / "Object"
    folder.mkdir()
    rows, labels = [], []
    for index, offset in enumerate(offsets):
        name = f"Components-0 t={index}.dds"
        (folder / name).write_bytes(unity_dds.wrap(4, 4, 28, bytes([offset]) * 64))
        rows.append([f"TextureSlot{index:02}", ".dds", str(index), name, "Reflection"])
        labels.append(dict(slot=rows[-1][0], file=name, hash=str(index),
                           parameters=[dict(name="ReflectionMap")]))
    data = unity_dds.wrap(4, 4, 28, bytes(64))
    metadata = folder / "Metadata.json"
    output = tmp_path / "output"
    for _ in range(2):
        metadata.write_text(json.dumps(dict(components=[dict(texture_hashes=[rows])])))
        report = [dict(component=0, parameter="ReflectionMap", status="unmatched")]
        component_textures.stage(tmp_path, [dict(object="Object", component_ordinal=0)],
                                 {str(metadata): hashlib.sha256(metadata.read_bytes()).hexdigest()},
                                 {0: {"surface": {"ReflectionMap": ("map.dds", data)}}}, output,
                                 label_names={"ReflectionMap": "Reflection"}, slot_labels={0: labels},
                                 diagnostics=report)
        document = json.loads((output / "AssetFiles/Object/Metadata.json").read_bytes())
        rows = document["components"][0]["texture_hashes"][0]
        assert [r[2] for r in rows if r[4:] == ["Reflection"]] == [expected or ""]
        assert len(rows) == len(offsets) + int(expected is None)
        assert report[0]["comparison"] == comparison
        assert report[0]["status"] == ("matched" if expected else "staged")


@pytest.mark.parametrize(("offset", "format_id", "enabled"), [(8, 28, True), (9, 28, False), (0, 29, False)])
def test_old_staged_and_captured_pair_requires_matching_pixels_and_color_space(tmp_path, offset, format_id, enabled):
    folder = tmp_path / "Object"
    folder.mkdir()
    data = unity_dds.wrap(4, 4, 28, bytes(64))
    name = surface_effects.map_filename(data)
    (folder / name).write_bytes(data)
    captured = "Components-0 t=abcd.dds"
    (folder / captured).write_bytes(unity_dds.wrap(4, 4, format_id, bytes([offset]) * 64))
    document, _ = section()
    evidence = surface_effects.sections(document, "wuwa")[("Object", 0, 3)]
    rows = [["TextureSlot00", ".dds", "paint", "paint.dds", "Diffuse"],
            ["TextureSlot01", ".dds", "abcd", captured, "MatCap"],
            ["TextureExtra01", ".dds", "", name, "MatCap"]]
    result = surface_effects.resolve(evidence, "abcd", b"vertices", b"indices", rows, SPEC)
    part = SimpleNamespace(surface_effects=result, uvs=b"uv", metadata_path="Object/Metadata.json",
                           asset_path="Object", component_ordinal=0)
    textures = {}
    surface_effects.register(part, dict(tex_key="paint"), str(tmp_path), textures, None, make_texture)
    assert bool(textures) is enabled


def test_profile_controls_multiple_auxiliary_maps_and_reports_unsupported(tmp_path, monkeypatch):
    profile = dict(layout="component_metadata", surface_effects=dict(auxiliary_textures={
        "first": dict(parameter="First", switch="Enabled", stage_if_missing=True),
        "second": dict(parameter="Second", switch="Enabled", stage_if_missing=True),
        "other": dict(parameter="Other", observe_only=True),
        "missing": dict(parameter="Absent", switch="Enabled"),
    }))
    effects = parse_surface_effects(profile, "example")
    facts = dict(blend="BLEND_Opaque", opacity=None, switch=False, params=dict(First="map", Second="map", Other="extra"),
                 effective=dict(switches=dict(Enabled=True)))
    monkeypatch.setattr(pipeline, "MaterialReader", lambda *a, **kw: SimpleNamespace(facts=lambda _: facts))
    monkeypatch.setattr(pipeline, "mesh_sections", lambda _: (None, None))
    monkeypatch.setattr(pipeline, "section_material", lambda *a: "Example/Content/Test/Material")
    reads, report = [], []
    _, unread, roles = pipeline.component_opacity(
        SimpleNamespace(work=tmp_path), [dict(object="Object", first_index=0, index_count=3)],
        {0: ("mesh", 0)}, {"mesh": []}, None, None, read_texture=lambda name: reads.append(name) or b"dds",
        auxiliary=effects["auxiliary_textures"], diagnostics=report)
    assert not unread and reads == ["map"]
    assert set(roles[0]["surface"]) == {"First", "Second"}
    assert {row["slot"]: row["status"] for row in report} == {
        "first": "unmatched", "second": "unmatched", "other": "unsupported", "missing": "missing"}


@pytest.mark.parametrize("srgb", [False, True])
def test_uncompressed_surface_preserves_channels_and_transfer_function(srgb):
    from core.textures.pipeline import load_texture_image_full

    data = unreal_textures.texture_dds(
        dict(width=4, height=4, format="PF_B8G8R8A8", data=bytes([20, 30, 40, 50]) * 16), srgb)
    assert surface_effects.auxiliary_role(data) == ("diffuse" if srgb else "light_map")
    assert load_texture_image_full(data, source_name="map.dds").getpixel((0, 0)) == (40, 30, 20, 50)


@pytest.mark.parametrize(("kind", "missing", "override", "enabled"), [
    ("hair", None, {}, True),
    ("hair", "hair_uv", {}, False),
    ("hair", "hair_noise", {"hair_noise": 1}, False),
    ("hair", "hair_noise", {"hair_noise": 0}, True),
    ("hair", None, {"hair_noise": 2}, False),
    ("hair", None, {"hair_width": -1}, False),
    ("relief", None, {}, True),
    ("relief", "flow_map", {}, False),
    ("relief", "coverage", {}, False),
    ("relief", None, {"relief_height": 0}, False),
    ("relief", None, {"relief_min": 0, "relief_max": 0}, False),
])
def test_preview_requires_resolved_controls_and_complete_bindings(kind, missing, override, enabled):
    effects = SPEC.surface_effects
    slots = ("hair_uv", "hair_ramp", "hair_noise") if kind == "hair" else ("flow_map", "height_map", "coverage")
    controls = {name: 1 for name in effects["previews"][kind]["controls"]}
    controls.update(override)
    native = dict(textures={}, switches={}, floats={effects["scalars"][key]: value for key, value in controls.items()})
    rows = [["TextureSlot00", ".dds", "paint", "paint.dds", "Diffuse"]]
    for i, slot in enumerate(slots, 1):
        binding = effects["auxiliary_textures"][slot]
        parameter = binding["parameter"]
        native["textures"][parameter] = dict(package="Example/Content/Map")
        native["switches"][binding["switch"]] = True
        if slot != missing:
            rows.append([f"TextureSlot{i:02}", ".dds", str(i), f"map{i}.dds", parameter])
    document, _ = section()
    evidence = (document["components"][0], native)
    result = surface_effects.resolve(evidence, "abcd", b"vertices", b"indices", rows, SPEC)
    assert bool(result and kind in result["previews"]) is enabled
    if enabled:
        assert result["previews"][kind]["controls"] == controls
        native["switches"][binding["switch"]] = False
        assert surface_effects.resolve(evidence, "abcd", b"vertices", b"indices", rows, SPEC) is None


@pytest.mark.parametrize("variant", ["valid", "switch_off", "wrong_package", "ambiguous", "wrong_parent",
                                     "swapped_mask", "wrong_paint", "wrong_export"])
def test_painted_hair_requires_native_and_labelled_mask(variant):
    spec = asset_spec("NTE")
    profile = spec.archive_effects
    parent = profile["parents"]["painted_hair"]
    packages = dict(BaseColor="Client/Content/Paint", LightMap="Client/Content/Mask")
    switches = {profile["switches"][k]: True for k in ("painted_hair", "hair_mask")}
    native = dict(package="Client/Content/Material", parent=parent, floats={}, switches=switches,
                  textures={key: dict(package=value) for key, value in packages.items()})
    unreal = dict(material=native["package"], parents=[parent, spec.solid_mask_master], textures=packages,
                  resources=dict(diffuse=dict(package=packages["BaseColor"], file="paint.dds", sha256="a" * 64),
                                 shadow_mask=dict(package=packages["LightMap"], file="mask.dds", sha256="b" * 64)))
    rows = [["TextureSlot00", ".dds", "12345678", "paint.dds", "Diffuse"],
            ["TextureExtra01", ".dds", "abcdef01", "mask.dds", "ShadowMask"]]
    if variant == "switch_off":
        switches[profile["switches"]["hair_mask"]] = False
    elif variant == "wrong_package":
        packages["LightMap"] = "Client/Content/Other"
    elif variant == "ambiguous":
        rows.append(["TextureExtra02", ".dds", "abcdef02", "other.dds", "ShadowMask"])
    elif variant == "wrong_export":
        native["textures"]["LightMap"]["export_index"] = 1
        unreal["resources"]["shadow_mask"]["export_index"] = 2
    elif variant == "swapped_mask":
        rows[1][3] = "other.dds"
    elif variant == "wrong_paint":
        unreal["resources"]["diffuse"]["package"] = "Client/Content/Other"
    elif variant == "wrong_parent":
        unreal["parents"].pop()
    row = section()[0]["components"][0]
    result = surface_effects.resolve((row, native), "abcd", b"vertices", b"indices", rows, spec, unreal)
    if variant == "valid":
        assert result["maps"] == {"band_mask": "mask.dds"}
        assert result["previews"]["masked_band"]["palette"] == profile["hair_palette"]
    else:
        assert result is None


@pytest.mark.parametrize("format_id, changed, enabled", [(98, False, True), (99, False, False), (98, True, False)])
def test_painted_mask_requires_original_linear_bc7(tmp_path, format_id, changed, enabled):
    folder = tmp_path / "Object"
    folder.mkdir()
    name = "Components-0 t=abcdef01-shadow.dds"
    mask = unity_dds.wrap(4, 4, format_id, bytes(16))
    (folder / name).write_bytes(mask[:-1] + b"x" if changed else mask)
    paint = folder / "paint.dds"
    paint.write_bytes(b"paint")
    data = dict(maps=dict(band_mask=name), mask_digest=hashlib.sha256(mask).hexdigest(),
                paint=hashlib.sha256(b"paint").hexdigest(), previews=dict(masked_band=dict(slots=["band_mask"])))
    part = SimpleNamespace(surface_effects=data, uvs=b"uv", metadata_path="Object/Metadata.json",
                           asset_path="Object", component_ordinal=0, textures=dict(diffuse=SimpleNamespace(path=paint)))
    textures = {}
    surface_effects.register(part, dict(tex_key="paint"), str(tmp_path), textures, None, make_texture)
    assert bool(textures) is enabled


def test_masked_band_uses_distinct_mask_without_ramp_maps():
    document, _ = section()
    binding = SPEC.surface_effects["auxiliary_textures"]["band_mask"]
    native = dict(textures={binding["parameter"]: dict(package="Example/Content/Mask")},
                  switches={binding["switch"]: True}, floats={})
    rows = [["TextureSlot00", ".dds", "paint", "paint.dds", "Diffuse"],
            ["TextureSlot01", ".dds", "other", "other.dds", "LightMap"]]

    def resolve():
        return surface_effects.resolve((document["components"][0], native), "abcd", b"vertices", b"indices", rows, SPEC)

    assert resolve() is None
    rows.append(["TextureSlot02", ".dds", "mask", "mask.dds", "ShadowMask"])
    result = resolve()
    assert result["maps"] == {"band_mask": "mask.dds"}
    assert result["previews"]["masked_band"]["offset_channel"] == "g"
    native["switches"][binding["switch"]] = False
    assert resolve() is None


@pytest.mark.parametrize(("key", "value"), [
    ("offset_channel", "rg"), ("start", 1), ("power", 0), ("width", 0), ("blend", float("nan")),
])
def test_profile_rejects_invalid_masked_band(key, value):
    from core.games.formats import GameProfileError

    band = dict(SPEC.surface_effects["masked_band"])
    band[key] = value
    effects = dict(masked_band=band, auxiliary_textures=dict(band_mask=dict(parameter="Map", switch="Enabled")))
    with pytest.raises(GameProfileError, match="masked_band"):
        parse_surface_effects(dict(layout="component_metadata", surface_effects=effects), "example")


def test_secondary_uvs_follow_first_use_order_and_flip_once():
    from app.assets.loader.component_metadata import _decode_uvs
    from core.geometry.migoto_format import MigotoElement

    data = b"".join(struct.pack("<Iee", 0, u, v) for u, v in [(0.25, 0.75), (0.5, 0.25), (1, 0)])
    packed = _decode_uvs(data, 3, 8, MigotoElement("TEXCOORD", 2, "R16G16_FLOAT", 4), vertices=(2, 0))
    assert struct.unpack("<4f", packed) == (1, 1, 0.25, 0.25)


@pytest.mark.parametrize(("key", "value"), [
    ("steps", 9), ("steps", True), ("direction", "xx"), ("uv", 4), ("flow_sign", [0, 1]),
    ("depth_scale", float("nan")), ("height", "rgb"),
])
def test_profile_rejects_invalid_relief_settings(key, value):
    from core.games.formats import GameProfileError

    config = json.loads(json.dumps({
        **SPEC.surface_effects["previews"]["relief"],
        "controls": dict(SPEC.surface_effects["previews"]["relief"]["controls"]),
    }))
    config[key] = value
    asset = dict(layout="component_metadata", surface_effects=dict(previews=dict(relief=config)))
    with pytest.raises(GameProfileError, match="expected|UV index"):
        parse_surface_effects(asset, "example")
