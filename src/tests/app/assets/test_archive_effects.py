"""Cooked archive surface evidence and optional map staging."""

import struct
from types import SimpleNamespace

import pytest

from app.assets import archive_effects
from app.assets.game_extract.archive_assets import _atlas_dds, _auxiliary_dds, _portrait, _stage_surface
from app.assets.game_extract.materials import MaterialReader, switch_value
from core.games.registry import asset_spec


def _info(name):
    return dict(Name=name, Index=-1, Association="GlobalParameter")


@pytest.mark.parametrize(("runtime", "expected"), [(None, True), ({}, None), ({"StaticSwitchParameters": []}, None)])
def test_runtime_switch_table_supersedes_legacy(runtime, expected):
    legacy = dict(StaticSwitchParameters=[dict(ParameterInfo=_info("Enabled"), Value=True)])
    props = dict(StaticParameters=legacy)
    if runtime is not None:
        props["StaticParametersRuntime"] = runtime
    assert switch_value(dict(Properties=props), "Enabled") is expected


@pytest.mark.parametrize("variant", ["default", "off", "inherit", "null", "mixed", "unreadable", "ambiguous"])
def test_archive_overrides_and_nearest_permutation(tmp_path, variant):
    profile = asset_spec("NTE").archive_effects
    names = profile["textures"]
    parent = profile["parents"]["strand"]
    master = "Client/Content/Master"
    child = "Client/Content/Instance"
    switch = profile["switches"]["strand"]
    data = {
        profile["switch_table"]: dict(ParameterInfoSet=[_info(switch), _info(profile["switches"]["red"])]),
        "StaticSwitchValues": [True, True],
        "RuntimeEntries": dict(ParameterInfoSet=[_info(profile["floats"][k]) for k in ("power", "offset")]),
        "ScalarValues": [0.5, 0],
        "RuntimeEntries[3]": dict(ParameterInfoSet=[_info(names["strand"])]),
        "TextureValues": [dict(AssetPathName="/Game/Mask.Mask")],
    }
    props = dict(Parent=dict(ObjectPath=parent))
    row = dict(Type="MaterialInstanceConstant", Properties=props)
    if variant in ("off", "inherit"):
        entry = dict(ParameterInfo=_info(switch), Value=False, bOverride=variant == "off")
        props["StaticParametersRuntime"] = dict(StaticSwitchParameters=[entry])
    if variant in ("null", "ambiguous"):
        keys = [names["strand"]]
        if variant == "ambiguous":
            keys.append(keys[0].upper())
        props["TextureParameterValues"] = [dict(ParameterInfo=_info(k), ParameterValue=None) for k in keys]
    if variant in ("mixed", "unreadable"):
        row["CompiledTextureParameters"] = [[names["strand"]], ["Other"]] if variant == "mixed" else []
    rows = {child: row, parent: dict(Type="MaterialInstanceConstant", Properties=dict(Parent=dict(ObjectPath=master)),
                                    CompiledTextureParameters=[[names["strand"]]]),
            master: dict(Type="Material", CachedExpressionData=data)}
    reader = MaterialReader(lambda path, folder: [rows[path]], tmp_path, None, inherit_textures=True,
                            shader_parameters=names, archive_profile=profile)
    facts = reader.facts(child)
    assert not facts["params"]
    assert facts["native"]["switches"] == ({switch: False} if variant == "off" else {})
    state = SimpleNamespace(effects=profile, texture_warnings=[], surface_budget=4096,
                            texture=lambda *args: dict(format="PF_BC7", srgb=False, width=4, height=4, data=bytes(16)))
    staged = _stage_surface(state, facts, tmp_path, "paint")["archive"]
    assert bool(staged.get("maps")) == (variant in ("default", "inherit"))


@pytest.mark.parametrize("active", [True, False, None])
def test_emission_needs_compiled_texture(tmp_path, active):
    profile = asset_spec("SVP")
    portrait = dict(profile.portrait)
    state = SimpleNamespace(portrait=portrait, effects=profile.archive_effects, texture_warnings=[],
                            texture=lambda *args: dict(format="PF_DXT1", srgb=True, width=4, height=4, data=bytes(8)))
    binding = dict(package="Client/Content/Glow", export_index=0, export_name="Glow")
    proof = dict(compiled=dict(glow=active), controls=dict(glow_gain=0.3), textures=dict(glow=binding))
    facts = dict(archive=proof, native=dict(parent=portrait["cornea"], floats={}), params={}, blend="BLEND_Translucent")
    result = _portrait(state, facts, tmp_path, "paint.dds")
    assert ("glow" in result["maps"]) == bool(active)
    if active:
        assert result["glowGain"] == 0.3


@pytest.mark.parametrize("variant", ["matching", "conflicting", "ambiguous"])
def test_archive_map_checks_unreal_names_case_insensitively(variant):
    profile = asset_spec("NTE").archive_effects
    material, package = "Client/Content/Instance", "Client/Content/Mask"
    name = profile["textures"]["strand"]
    bindings = {name.swapcase(): "Client/Content/Other" if variant == "conflicting" else package}
    if variant == "ambiguous":
        bindings[name] = package
    proof = dict(controls=dict(strand=True, red=True, power=1, offset=0), compiled=dict(strand=True),
                 textures=dict(strand=dict(package=package)), maps=dict(strand="Surface-" + "a" * 64 + ".dds"))
    native = dict(package=material, parent=profile["parents"]["strand"], archive=proof)
    result = archive_effects.resolve(profile, native, dict(material=material, textures=bindings))
    assert bool(result) == (variant == "matching")


def test_single_reflection_excludes_regions_and_unproven_slots():
    profile = asset_spec("NTE").archive_effects
    parent = profile["parents"]["single"]
    used = dict.fromkeys(profile["textures"], False)
    used["single"] = True
    proof = dict(controls=dict(single=True, gain=1, low=0, high=1), compiled=used)
    assert archive_effects.preview(profile, parent, proof)["slots"] == ["single"]
    used["region"] = True
    assert archive_effects.preview(profile, parent, proof) is None
    del used["region"]
    assert archive_effects.preview(profile, parent, proof) is None


def test_region_needs_both_permutation_and_switch_for_reflection():
    profile = asset_spec("NTE").archive_effects
    controls = dict(cap_two=True, cap_two_row=9, cap_two_low=0, cap_two_high=1, cap_two_gain=1)
    used = dict(region=True, atlas=True, cap_two=True)
    proof = dict(compiled=used, controls=controls)
    parent = profile["parents"]["regional"]
    assert archive_effects.preview(profile, parent, proof)["slots"] == ["region", "atlas", "cap_two"]
    controls["cap_two"] = False
    assert archive_effects.preview(profile, parent, proof)["slots"] == ["region", "atlas"]
    used["atlas"] = False
    assert archive_effects.preview(profile, parent, proof) is None


def test_curve_rows_require_matching_labels_and_keep_above_white_samples():
    curves = [None] * 9 + [dict(ObjectName="CurveLinearColor'Sample_50'")]
    data = struct.pack("<4e", 2, 1, 0, 0) * (128 * 128)
    info = dict(format="PF_FloatRGBA", width=128, height=128, data=data)
    assert _atlas_dds(info, curves, {"9": 50})[-4:] == bytes([128, 64, 0, 255])
    with pytest.raises(ValueError, match="region"):
        _atlas_dds(info, curves, {"9": 100})


def test_glitter_survives_unbound_anisotropy_default():
    profile = asset_spec("SVP").archive_effects
    controls = dict(glitter=True, glitter_gain=2, seed=1, scale_one=0.25, camera_speed=0.5,
                    anisotropy=True, direction=0, roughness=1, blend=0)
    refs = dict(glitter=dict(export_index=0), anisotropy=dict(export_index=None))
    proof = dict(compiled=dict(glitter=True, anisotropy=True), controls=controls, textures=refs)
    parent = profile["parents"]["glitter"]
    assert archive_effects.preview(profile, parent, proof)["slots"] == ["glitter"]
    controls["glitter"] = False
    assert archive_effects.preview(profile, parent, proof) is None


def test_glitter_requires_linear_grayscale():
    info = dict(format="PF_G8", srgb=False, width=2, height=1, data=bytes([0, 128]))
    assert _auxiliary_dds("glitter", info)[-8:] == bytes([0, 0, 0, 255, 128, 128, 128, 255])
    with pytest.raises(ValueError, match="linear"):
        _auxiliary_dds("glitter", dict(info, srgb=True))
