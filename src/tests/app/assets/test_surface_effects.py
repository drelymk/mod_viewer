import hashlib
import struct
from dataclasses import replace

import pytest

from app.assets import surface_effects
from app.assets.game_extract.materials import MaterialReader
from app.assets.game_extract.unreal_materials import MaterialExport
from app.assets.material_evidence import material_id
from core.games.registry import asset_spec
from core.games.surface_effects import surface_parameters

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
    assert surface_effects.auxiliary_role(path, slot) == role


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
        "RuntimeEntries": dict(ParameterInfos=[dict(Name="EyeScale"), dict(Name="HeightLightMax")]),
        "ScalarValues": [0.8, 1.0],
        "RuntimeEntries[1]": dict(ParameterInfos=[dict(Name="HeightLight_Color")]),
        "VectorValues": [dict(R=1, G=0.5, B=0.25, A=1)],
    }))
    child_row = dict(Type="MaterialInstanceConstant", Properties=dict(
        Parent=dict(ObjectPath=master + ".0"),
        ScalarParameterValues=[dict(ParameterInfo=dict(Name="HeightLightMax"), ParameterValue=0.45)],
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


def test_surface_uses_saved_authored_parameters_before_local_values():
    document, rows = section()
    native = next(iter(document["materials"].values()))
    native["surface_parameters"] = dict(
        floats=dict(matcap_strength=2, matcap_metal_strength=5, eye_scale=0.8,
                    eye_height_max=0.7, eye_position_x=0.4, eye_position_y=0.6),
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
