"""Optional cooked material hints are independent of authored texture bindings."""

import threading

import pytest

from app.assets import shader_evidence
from app.assets.game_extract.materials import MaterialReader
from app.assets.game_extract.package_original import Original
from app.assets.loader.component_metadata import unreal_references
from app.assets.loader.models import AssetMeshPart


_MATERIAL = "Client/Content/Material"
_DEFAULT = "Client/Content/Flat"


@pytest.mark.parametrize("maps, expected", [
    ([["Color", "Detail"], ["COLOR"]], {"diffuse": True, "normal_map": False}),
    ([["Color", "Tangent"], ["Color"]], {"diffuse": True}),
    ([["Other"], ["Detail"]], {"diffuse": False, "normal_map": False}),
    ([["Color"], []], {}),
    ([["Color"], ["Detail", None]], {}),
    ([["Color"]] * 17, {}),
    ([], {}),
])
def test_compiled_roles_require_unanimous_variants(maps, expected):
    parameters = {"diffuse": "Color", "normal_map": "Tangent"}
    assert shader_evidence.compiled_roles(maps, parameters) == expected


@pytest.mark.parametrize("local, expected", [
    (None, {"diffuse": True, "normal_map": False}),
    ([], None),
    ([["Tangent"]], {"diffuse": False, "normal_map": True}),
    ([["Color"], ["Tangent"]], None),
])
def test_nearest_permutation_shadows_parent_even_when_unreadable(tmp_path, local, expected):
    parent = "Client/Content/Master"
    child = dict(Type="MaterialInstanceConstant", Properties=dict(Parent=dict(ObjectPath=parent)))
    if local is not None:
        child["CompiledTextureParameters"] = local
    rows = {_MATERIAL: [child], parent: [dict(Type="Material", CompiledTextureParameters=[["Color"]])]}
    reader = MaterialReader(lambda path, folder: rows[path], tmp_path, None,
                            shader_parameters={"diffuse": "Color", "normal_map": "Tangent"})
    facts = reader.facts(_MATERIAL)
    component = dict(unreal=dict(material=_MATERIAL, textures={}, shader=facts["shader"]))
    shader = unreal_references(component).get("shader", {})
    assert shader.get("compiled") == expected
    assert not facts["params"]


def test_mounted_permutation_without_master_is_preview_only(tmp_path):
    def rows(path, folder):
        if path != _MATERIAL:
            raise ValueError("Unavailable parent")
        return [dict(Type="MaterialInstanceConstant", CompiledTextureParameters=[["Color"]],
                     Properties=dict(Parent=dict(ObjectPath="Client/Content/Missing")))]

    reader = MaterialReader(rows, tmp_path, None, shader_parameters={"diffuse": "Color"})
    with pytest.raises(ValueError, match="Unavailable parent"):
        reader.facts(_MATERIAL)
    assert reader.cached_shader(_MATERIAL) == dict(mask=None, defaults={}, compiled={"diffuse": True})


@pytest.mark.parametrize("variant, expected", [
    ("global", True), ("layer", False), ("ambiguous", False), ("unbalanced", False),
    ("subobject", False), ("other_export", False), ("wrong_type", False),
])
def test_cached_texture_group_requires_unique_global_object(variant, expected):
    info = dict(Name="Color", Association="EMaterialParameterAssociation::GlobalParameter", Index=-1)
    value = dict(AssetPathName="/Game/Flat.Flat")
    entries, values = [info], [value]
    if variant == "layer":
        info.update(Association="LayerParameter", Index=0)
    elif variant == "ambiguous":
        entries.append(dict(info, Name="COLOR"))
        values.append(value)
    elif variant == "unbalanced":
        values.clear()
    elif variant == "subobject":
        value.update(SubPathString="Other")
    elif variant == "other_export":
        value.update(AssetPathName="/Game/Flat.Other")
    group = "RuntimeEntries[1]" if variant == "wrong_type" else "RuntimeEntries[3]"
    data = {group: {"ParameterInfoSet": entries}, "TextureValues": values, "PropertyConnectedBitmask": 32}
    row = dict(Type="Material", CachedExpressionData=data)
    assert shader_evidence.extract(row, {"diffuse": "color"}) == (32, {"diffuse": _DEFAULT} if expected else {})


@pytest.mark.parametrize("mask", [True, 0, -1, 1 << 64, "32", None])
def test_invalid_masks_and_noncanonical_paths_are_not_evidence(mask):
    shader = dict(chain=[_MATERIAL], mask=mask, defaults={"diffuse": "Client/Content/../Other"})
    unreal = dict(material=_MATERIAL, textures={})
    assert unreal_references({"unreal": dict(unreal, shader=shader)}) == unreal


def test_conflicting_shader_hints_do_not_invalidate_proven_fallback():
    original = Original(None, "", threading.Event())
    unreal = dict(material=_MATERIAL, textures={"Color": _DEFAULT})
    shader = dict(chain=[_MATERIAL], mask=32, defaults={})
    parts = [AssetMeshPart(str(i), "", "", "", None, None, None, i, 0, 3, b"", b"", unreal=refs)
             for i, refs in enumerate((dict(unreal, shader=shader), unreal))]
    part = original.fallback("Mesh", 0, 3, {_MATERIAL: parts}, _MATERIAL)
    assert part.unreal == unreal
    assert parts[0].unreal["shader"] == shader
