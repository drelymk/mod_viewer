"""Cooked archive surface evidence and optional map staging."""

import struct
from types import SimpleNamespace

import pytest

from app.assets import archive_effects
from app.assets.texture_rows import canonical_rows, row_role
from app.assets.game_extract.archive_assets import AssetState, _atlas_dds, _auxiliary_dds, _portrait, _stage_surface
from app.assets.game_extract.materials import MaterialReader, switch_value
from core.games.registry import asset_spec


def _info(name):
    return dict(Name=name, Index=-1, Association="GlobalParameter")


def test_nte_shadow_mask_uses_a_metadata_label():
    spec = asset_spec("NTE")
    assert spec.texture_slot_labels == {"LightMap": "ShadowMask"}
    assert "strand" not in spec.archive_effects["textures"]
    assert "strand_ramp" not in spec.archive_effects
    state = SimpleNamespace(slot_labels=spec.texture_slot_labels, reader=SimpleNamespace(
        facts=lambda material: dict(params={"LightMap": "Client/Content/Mask"}, references={})))
    assert AssetState.shadow_key(state, "material") == ("Client/Content/Mask", None)
    row = ["TextureExtra01", ".dds", "12345678", "mask.dds", "ShadowMask"]
    assert canonical_rows([row])[0] == row
    assert row_role(row) is None


def _strand_profile():
    profile = dict(asset_spec("NTE").archive_effects)
    profile["parents"] = dict(profile["parents"], strand="Client/Content/Hair")
    profile["textures"] = dict(profile["textures"], strand="Mask")
    profile["switches"] = dict(profile["switches"], strand="Enabled", mask="UseMask")
    profile["floats"] = dict(profile["floats"], power="Power", offset="Offset", strand_row="Row")
    profile["strand_ramp"] = dict(curve_pattern=r"(?P<row>[0-9]{2})_.+_hair(?:_w|_H)?", mask_channel="r")
    return profile


@pytest.mark.parametrize(("runtime", "expected"), [(None, True), ({}, None), ({"StaticSwitchParameters": []}, None)])
def test_runtime_switch_table_supersedes_legacy(runtime, expected):
    legacy = dict(StaticSwitchParameters=[dict(ParameterInfo=_info("Enabled"), Value=True)])
    props = dict(StaticParameters=legacy)
    if runtime is not None:
        props["StaticParametersRuntime"] = runtime
    assert switch_value(dict(Properties=props), "Enabled") is expected


@pytest.mark.parametrize("variant", ["default", "off", "inherit", "null", "mixed", "unreadable", "ambiguous"])
def test_archive_overrides_and_nearest_permutation(tmp_path, variant):
    profile = _strand_profile()
    names = profile["textures"]
    parent = profile["parents"]["strand"]
    master = "Client/Content/Master"
    child = "Client/Content/Instance"
    switch = profile["switches"]["strand"]
    data = {
        profile["switch_table"]: dict(ParameterInfoSet=[_info(switch), _info(profile["switches"]["mask"])]),
        "StaticSwitchValues": [True, True],
        "RuntimeEntries": dict(ParameterInfoSet=[_info(profile["floats"][k]) for k in ("power", "offset", "strand_row")]),
        "ScalarValues": [0.5, 0, 0],
        "RuntimeEntries[3]": dict(ParameterInfoSet=[_info(names[k]) for k in ("strand", "atlas")]),
        "TextureValues": [dict(AssetPathName="/Game/Mask.Mask"), dict(AssetPathName="/Game/Atlas.Atlas")],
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
                                    CompiledTextureParameters=[[names["strand"], names["atlas"]]]),
            master: dict(Type="Material", CachedExpressionData=data)}
    reader = MaterialReader(lambda path, folder: [rows[path]], tmp_path, None, inherit_textures=True,
                            shader_parameters=names, archive_profile=profile)
    facts = reader.facts(child)
    assert not facts["params"]
    assert facts["native"]["switches"] == ({switch: False} if variant == "off" else {})
    def texture(package, *args):
        if package.endswith("/Atlas"):
            return dict(format="PF_FloatRGBA", srgb=False, width=128, height=128,
                        data=struct.pack("<4e", 1, 1, 1, 1) * (128 * 128))
        return dict(format="PF_BC7", srgb=False, width=4, height=4, data=bytes(16))

    state = SimpleNamespace(effects=profile, texture_warnings=[], surface_budget=100000,
                            texture=texture, atlas_curves=lambda *args: [
                                dict(ObjectName="CurveLinearColor'00_sample_hair'")])
    staged = _stage_surface(state, facts, tmp_path, "paint")["archive"]
    expected = ({"strand", "atlas"} if variant in ("default", "inherit")
                else {"atlas"} if variant in ("null", "ambiguous") else set())
    assert set(staged.get("maps", {})) == expected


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
    profile = _strand_profile()
    material, package = "Client/Content/Instance", "Client/Content/Mask"
    name = profile["textures"]["strand"]
    bindings = {name.swapcase(): "Client/Content/Other" if variant == "conflicting" else package}
    if variant == "ambiguous":
        bindings[name] = package
    proof = dict(controls=dict(strand=True, mask=True, power=1, offset=0, strand_row=0),
                 compiled=dict(strand=True, atlas=True), strand_curve="00_sample_hair",
                 textures=dict(strand=dict(package=package), atlas=dict(package="Client/Content/Atlas")),
                 maps=dict(strand="Surface-" + "a" * 64 + ".dds", atlas="Surface-" + "b" * 64 + ".dds"))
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


def test_atlas_conversion_keeps_above_white_samples_regardless_of_srgb():
    data = struct.pack("<4e", 2, 1, 0, 0) * (128 * 128)
    info = dict(format="PF_FloatRGBA", width=128, height=128, data=data)
    assert _atlas_dds(dict(info, srgb=True)) == _atlas_dds(info)
    assert _atlas_dds(info)[-4:] == bytes([128, 64, 0, 255])
    with pytest.raises(ValueError, match="Unsupported curve atlas"):
        _atlas_dds(dict(info, data=data[:-1]))


@pytest.mark.parametrize("failure", ["missing", "unreadable", "budget"])
def test_surface_stages_other_maps_when_one_fails(tmp_path, monkeypatch, failure):
    slots = ["region", "atlas", "cap_two"]
    monkeypatch.setattr(archive_effects, "preview", lambda *args: dict(kind="regions", slots=slots, layers=[]))
    refs = {slot: dict(package=f"Client/Content/{slot}", export_index=None, export_name=None) for slot in slots}
    if failure == "missing":
        del refs["atlas"]

    def texture(package, reference):
        if package.endswith("atlas") and failure == "budget":
            return dict(format="PF_FloatRGBA", width=128, height=128, srgb=False,
                        data=struct.pack("<4e", 1, 1, 1, 1) * (128 * 128))
        return dict(format="PF_DXT1", width=4, height=4, srgb=False, data=package.encode()[-1:] * 8)

    state = SimpleNamespace(effects={}, texture=texture, texture_warnings=[], surface_budget=400)
    facts = dict(native=dict(parent="parent"), archive=dict(textures=refs))
    staged = _stage_surface(state, facts, tmp_path, "paint")["archive"]
    assert set(staged["maps"]) == {"region", "cap_two"}
    assert all((tmp_path / name).is_file() for name in staged["maps"].values())
    assert state.surface_budget == 400 - sum((tmp_path / name).stat().st_size for name in staged["maps"].values())
    assert len(state.texture_warnings) == (0 if failure == "missing" else 1)


@pytest.mark.parametrize(("name", "row", "valid"), [
    ("00_sample_hair", 0, True), ("01_sample_hair_w", 1, True),
    ("02_sample_hair_H", 2, True), ("02_sample_hair_H", 1, False),
    ("00_sample_body", 0, False), ("00_sample_hair", -1, False),
])
def test_strand_curve_requires_profile_and_row(name, row, valid):
    pattern = _strand_profile()["strand_ramp"]["curve_pattern"]
    assert archive_effects.strand_curve_name(name, row, pattern) is valid
    if row >= 0:
        curves = [None] * row + [dict(ObjectName=f"CurveLinearColor'{name}'")]
        if valid:
            assert archive_effects.strand_curve(curves, row, pattern) == name
        else:
            with pytest.raises(ValueError, match="strand curve"):
                archive_effects.strand_curve(curves, row, pattern)


@pytest.mark.parametrize("variant", ["valid", "no_atlas", "bad_row", "unverified_curve"])
def test_strand_ramp_requires_complete_evidence(variant):
    profile = _strand_profile()
    parent = profile["parents"]["strand"]
    controls = dict(strand=True, mask=True, power=1, offset=0, stretch=1, strand_row=0)
    compiled = dict(strand=True, atlas=True)
    if variant == "no_atlas":
        compiled["atlas"] = False
    if variant == "bad_row":
        controls["strand_row"] = 0.5
    material = "Client/Content/Instance"
    mask, atlas = "Client/Content/Mask", "Client/Content/Atlas"
    proof = dict(controls=controls, compiled=compiled,
                 textures=dict(strand=dict(package=mask), atlas=dict(package=atlas)),
                 maps=dict(strand="Surface-" + "a" * 64 + ".dds", atlas="Surface-" + "b" * 64 + ".dds"),
                 strand_curve="00_sample_hair" if variant != "unverified_curve" else "00_sample_body")
    native = dict(package=material, parent=parent, archive=proof)
    resolved = archive_effects.resolve(profile, native, dict(material=material, textures={}))
    assert bool(resolved) == (variant == "valid")
    if resolved:
        assert resolved["previews"]["highlights"]["row"] == 0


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


@pytest.mark.parametrize("variant", ["on", "off", "unknown_switch", "pattern_off", "missing_mask", "missing_pattern"])
def test_glitter_exports_independently_of_parent_switch_and_other_input(tmp_path, variant):
    profile = asset_spec("SVP").archive_effects
    names = profile["textures"]
    params = {names["glitter"]: "Client/Content/Mask", names["glitter_map"]: "Client/Content/Pattern"}
    facts = dict(native=dict(parent="Client/Content/Other", package="Client/Content/Instance"),
                 params=params, references={key: (0, value.rsplit("/", 1)[-1]) for key, value in params.items()},
                 archive=dict(controls=dict(glitter=None if variant == "unknown_switch" else variant != "off",
                                            glitter_map=variant != "pattern_off"),
                              compiled={}, textures={}))

    def texture(package, reference):
        if (variant == "missing_mask" and package.endswith("/Mask")
                or variant == "missing_pattern" and package.endswith("/Pattern")):
            raise ValueError("Unavailable")
        if package.endswith("/Mask"):
            return dict(format="PF_G8", srgb=False, width=2, height=2, data=bytes([0, 64, 128, 255]))
        return dict(format="PF_DXT1", srgb=True, width=4, height=4, data=bytes(8))

    state = SimpleNamespace(effects=profile, texture=texture, texture_warnings=[], surface_budget=4096)
    staged = _stage_surface(state, facts, tmp_path, None)["archive"]
    expected = {"glitter", "glitter_map"} - ({"glitter"} if variant == "missing_mask" else set())
    if variant == "missing_pattern":
        expected.remove("glitter_map")
    assert set(staged["maps"]) == expected
    assert all((tmp_path / name).is_file() for name in staged["maps"].values())
    native = dict(facts["native"], archive=staged)
    resolved = archive_effects.resolve(profile, native, dict(material=native["package"], textures=params))
    if variant in ("off", "unknown_switch"):
        assert resolved is None
    else:
        preview_slots = expected - ({"glitter_map"} if variant == "pattern_off" else set())
        assert set(resolved["previews"]["highlights"]["slots"]) == preview_slots


@pytest.mark.parametrize("known_star", [False, True])
def test_glitter_preview_uses_authored_vectors_from_older_assets(known_star):
    profile = asset_spec("SVP").archive_effects
    package = profile["glitter_star_texture"] if known_star else "Client/Content/Pattern"
    native = dict(package="Client/Content/Instance", parent="Client/Content/Other",
                  vectors={"Glitter1 Tilling&Offset": dict(R=200, G=200, B=0, A=0),
                           "Glitter Color1": dict(R=0.8, G=0.4, B=0.1, A=1)},
                  floats={"Glitter Color Hue Shift": 0.6, "Glitter Highlight Strength": 8},
                  archive=dict(controls=dict(glitter=True), compiled={},
                               textures=dict(glitter_map=dict(package=package)),
                               maps=dict(glitter_map="Surface-" + "a" * 64 + ".dds")))
    result = archive_effects.resolve(profile, native, dict(material=native["package"], textures={}))
    controls = result["previews"]["highlights"]["controls"]
    assert controls["glitter_tiling"] == [200, 200, 0, 0]
    assert controls["glitter_color"] == [0.8, 0.4, 0.1, 1]
    assert controls["glitter_hue"] == 0.6
    assert controls["glitter_highlight"] == 8
    assert controls.get("glitter_star", False) is known_star
    native["vectors"]["GLITTER COLOR1"] = dict(R=0, G=0, B=0, A=1)
    result = archive_effects.resolve(profile, native, dict(material=native["package"]))
    assert "glitter_color" not in result["previews"]["highlights"]["controls"]


@pytest.mark.parametrize("invalid", ["empty", "controls", "textures"])
def test_luster_needs_readable_evidence_and_a_usable_map(invalid):
    profile = asset_spec("SVP").archive_effects
    data = dict(controls=dict(anisotropy=True, direction=0, roughness=1, blend=0),
                compiled=dict(anisotropy=True), textures=dict(anisotropy=dict(export_index=0)), maps={})
    if invalid == "controls":
        data["controls"] = None
    elif invalid == "textures":
        data["textures"] = None
        data["controls"]["glitter"] = True
        data["maps"]["glitter"] = "Surface-" + "a" * 64 + ".dds"
    native = dict(package="Client/Content/Instance", parent=profile["parents"]["glitter"], archive=data)
    assert archive_effects.resolve(profile, native, dict(material=native["package"])) is None


def test_glitter_grayscale_preserves_color_space():
    info = dict(format="PF_G8", srgb=False, width=2, height=1, data=bytes([0, 128]))
    assert _auxiliary_dds("glitter", info)[-8:] == bytes([0, 0, 0, 255, 128, 128, 128, 255])
    assert struct.unpack_from("<I", _auxiliary_dds("glitter", info), 128)[0] == 28
    assert struct.unpack_from("<I", _auxiliary_dds("glitter", dict(info, srgb=True)), 128)[0] == 29


@pytest.mark.parametrize("variant", ["enabled", "disabled", "missing_mask", "wrong_family", "invalid_roughness", "missing_width"])
def test_hair_highlight_stages_only_proven_materials(tmp_path, variant):
    profile = asset_spec("SVP").archive_effects
    master = profile["parents"]["hair"]
    instance, intermediate = "Client/Content/Test/Instance", "Client/Content/Test/Intermediate"
    names = profile["floats"]
    values = dict(hair_base=1, hair_base_roughness=0.5, hair_base_shift=0.1,
                  hair_one=0, hair_two=0)
    if variant == "disabled":
        values["hair_base"] = 0
    if variant == "missing_width":
        values.update(hair_one=1, hair_one_roughness=0.5, hair_one_shift=0.1)
    if variant == "invalid_roughness":
        values["hair_base_roughness"] = 0
    props = dict(Parent=dict(ObjectPath=intermediate), ScalarParameterValues=[
        dict(ParameterInfo=_info(names[k]), ParameterValue=v) for k, v in values.items()])
    if variant != "missing_mask":
        props["TextureParameterValues"] = [dict(ParameterInfo=_info(profile["textures"]["specular_mask"]),
            ParameterValue=dict(ObjectName="Texture2D'Mask'", ObjectPath="/Game/Test/Mask.0"))]
    rows = {instance: dict(Type="MaterialInstanceConstant", Properties=props),
            intermediate: dict(Type="MaterialInstanceConstant", Properties=dict(ObjectPath="",
                Parent=dict(ObjectPath=master if variant != "wrong_family" else "Client/Content/Other")))}
    rows[master] = dict(Type="Material", Properties={})
    rows["Client/Content/Other"] = dict(Type="Material", Properties={})
    reader = MaterialReader(lambda path, folder: [rows[path]], tmp_path, None, inherit_textures=True,
                            shader_parameters=profile["textures"], archive_profile=profile)
    facts = reader.facts(instance)
    state = SimpleNamespace(effects=profile, texture_warnings=[], surface_budget=4096,
                            texture=lambda *args: dict(format="PF_DXT5", srgb=False, width=4, height=4, data=bytes(16)))
    staged = _stage_surface(state, facts, tmp_path, "paint")["archive"]
    if variant != "enabled":
        assert not staged.get("maps")
        return
    native = dict(facts["native"], archive=staged)
    resolved = archive_effects.resolve(profile, native, dict(material=instance, textures=facts["params"]))
    assert resolved["previews"]["highlights"]["kind"] == "hair_highlight"
    assert resolved["previews"]["highlights"]["lobes"] == [dict(roughness=0.5, shift=0.1, width=1)]
    assert (tmp_path / staged["maps"]["specular_mask"]).is_file()


@pytest.mark.parametrize("color,expected", [
    (dict(R=0.2, G=0.1, B=0.05), [0.2, 0.1, 0.05]),
    (dict(R=1, G=-1, B=0), None),
    (dict(R=1, G=0), None),
    (None, None),
])
def test_hair_highlight_preserves_valid_lobe_tints(color, expected):
    profile = asset_spec("SVP").archive_effects
    data = dict(hair_parent=profile["parents"]["hair"],
                textures=dict(specular_mask=dict(package="Client/Content/Test/Mask")),
                compiled={}, controls=dict(hair_base=1, hair_base_roughness=0.5, hair_base_shift=0,
                                           hair_base_color=color, hair_one=0, hair_two=0))
    lobe = archive_effects.preview(profile, profile["parents"]["hair"], data)["lobes"][0]
    assert lobe.get("color") == expected
