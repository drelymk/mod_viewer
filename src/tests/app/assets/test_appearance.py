"""Evidence and transport contracts for optional material appearance."""

import hashlib

import pytest

from app.assets import surface_effects
from app.assets.loader.component_metadata import _vertex_colors
from core.games.formats import GameProfileError
from core.games.registry import asset_spec
from core.games.surface_effects import parse_surface_effects, surface_parameters
from core.geometry.migoto_format import MigotoElement

SPEC = asset_spec("WWMI")
MODELS = SPEC.surface_effects["appearance"]
NAMES = surface_parameters(SPEC)


def _resolve(native, *labels):
    row = dict(geometry_hash="geometry", vertex_sha256=hashlib.sha256(b"v").hexdigest(),
               index_sha256=hashlib.sha256(b"i").hexdigest())
    rows = [[f"TextureSlot{i:02}", ".dds", str(i), f"map{i}.dds", label]
            for i, label in enumerate(("Diffuse", *labels))]
    result = surface_effects.resolve((row, native), "geometry", b"v", b"i", rows, SPEC)
    return result["previews"] if result else {}


@pytest.mark.parametrize(("field", "value"), [
    ("gradient_enabled", 0), ("gradient_process", None), ("gradient_scale", -1),
    ("gradient_intensity", True), ("gradient_saturation", float("inf")),
])
def test_gradient_requires_bounded_effective_parameters(field, value):
    switch = MODELS["uv_gradient"]["switch"]
    controls = dict(gradient_enabled=1, gradient_process=0.1, gradient_intensity=2, gradient_saturation=1)
    saved = dict(floats=controls, switches={switch: True})
    native = dict(textures={}, floats={}, switches={}, surface_parameters=saved)
    assert _resolve(native)["uv_gradient"]["uv"] == 3
    assert not _resolve(dict(native, complete_chain=False))
    saved["switches"][switch] = False
    assert not _resolve(native)
    saved["switches"][switch] = True
    controls[field] = value
    assert not _resolve(native)


def test_bangs_require_exact_parent_and_complete_native_offset_tuple():
    projection = MODELS["projected_hair_shadow"]
    mask = SPEC.surface_effects["auxiliary_textures"]["band_mask"]
    settings = dict(band_power=2, band_strength=0.5, band_start=0.9, band_offset=0.4)
    native = dict(textures={mask["parameter"]: dict(package="Game/Content/Map")}, floats={},
                  switches={mask["switch"]: True}, surface_parameters=dict(floats=settings))
    assert "projected_hair_shadow" not in _resolve(native, "ShadowMask")
    native["parent"] = projection["caster"]
    assert not _resolve(native, "LightMap")
    result = _resolve(native, "ShadowMask")
    assert result["projected_hair_shadow"]["role"] == "caster"
    assert result["masked_band"]["offset"] == pytest.approx(0.1)
    assert result["depth_rim"]["require_band"]
    settings["band_offset"] = None
    assert _resolve(native, "ShadowMask")["masked_band"]["offset"] == SPEC.surface_effects["masked_band"]["offset"]
    native["parent"] = dict(SPEC.portrait)["face"]
    native["switches"].clear()
    assert _resolve(native)["projected_hair_shadow"]["role"] == "receiver"


def test_body_response_requires_declared_source_and_uniform_width():
    config = MODELS["shadow_response"]
    mask = SPEC.surface_effects["auxiliary_textures"]["body_mask"]["parameter"]
    flags = {config["switch"]: True, config["alpha_switch"]: False}
    params = dict(shadow_process=0.5, shadow_width=0.2)
    native = dict(parent=config["body"], textures={mask: dict(package="Game/Content/Map")},
                  floats={}, switches=flags, surface_parameters=dict(floats=params))
    assert not _resolve(native, "LightMap")
    assert not _resolve(dict(native, parent="Other/Content/Parent"), "ShadowMask")
    assert _resolve(native, "ShadowMask")["shadow_response"]["slots"] == ["body_mask"]
    flags[config["alpha_switch"]] = True
    assert _resolve(native)["shadow_response"]["alpha"]
    params["shadow_by_id"] = 1
    assert not _resolve(native)


def test_masked_fabric_and_skin_require_their_own_verified_mask():
    config = MODELS["material_regions"]
    mask = SPEC.surface_effects["auxiliary_textures"]["type_mask"]["parameter"]
    flags = {config[key]: True for key in ("switch", "mask_switch", "fabric_switch")}
    colors = dict(shadow_color=dict(R=1, G=0, B=0), skin_shadow=dict(R=0, G=1, B=0))
    native = dict(parent=config["body"], textures={mask: dict(package="Game/Content/Map")},
                  floats={}, switches=flags, surface_parameters=dict(floats=dict(fabric_gain=0.5), vectors=colors))
    assert "directional_specular" not in _resolve(native, "ShadowMask")
    effects = _resolve(native, "LightMap")
    assert effects["directional_specular"]["masked"]
    assert effects["shadow_palette"]["skin"] == [0, 1, 0]
    flags[config["fabric_switch"]] = False
    assert "directional_specular" not in _resolve(native, "LightMap")
    native["textures"][mask] = None
    assert "skin" not in _resolve(native, "LightMap")["shadow_palette"]


def test_static_decal_needs_positive_control_and_unrotated_binding():
    config = MODELS["surface_decal"]
    mask = SPEC.surface_effects["auxiliary_textures"]["decal"]["parameter"]
    flags = {config["switch"]: True, config["rotation_switch"]: False}
    controls = dict(decal_enabled=1, decal_scale_x=1, decal_scale_y=1, decal_x=0, decal_y=0, decal_threshold=0.5)
    saved = dict(floats=controls, vectors=dict(decal_color=dict(R=0, G=0, B=0)))
    native = dict(textures={mask: dict(package="Game/Content/Map")}, floats={}, switches=flags, surface_parameters=saved)
    assert not _resolve(native)
    assert _resolve(native, mask)["surface_decal"]["slots"] == ["decal"]
    flags[config["rotation_switch"]] = True
    assert not _resolve(native, mask)
    flags[config["rotation_switch"]] = False
    controls["decal_enabled"] = 0
    assert not _resolve(native, mask)


def test_outline_and_directional_controls_respect_zero_and_region_switch():
    config = MODELS["directional_specular"]
    flags = {config["switch"]: True, config["region_switch"]: False}
    controls = dict(anisotropy_u=1, anisotropy_v=2, outline_width=0)
    native = dict(textures={}, switches=flags, floats={NAMES["floats"][k]: v for k, v in controls.items()},
                  vectors={NAMES["vectors"]["outline_color"]: dict(R=1, G=0, B=0)})
    assert _resolve(native)["material_outline"]["width"] == 0
    assert _resolve(native)["directional_specular"]["v"] == 2
    flags[config["region_switch"]] = True
    assert "directional_specular" not in _resolve(native)


def test_optional_vertex_attribute_remaps_bytes_and_rejects_truncation():
    element = MigotoElement("COLOR", 0, "R8G8B8A8_UNORM", 4)
    data = bytes(range(24))
    assert _vertex_colors(data, 8, element, (2, 0)) == data[20:24] + data[4:8]
    assert _vertex_colors(data[:-1], 8, element, (2,)) is None
    assert _vertex_colors(data, 7, element, (0,)) is None
    assert _vertex_colors(data, 8, None, (0,)) is None


@pytest.mark.parametrize(("model", "field", "value"), [
    ("uv_gradient", "channel", "z"), ("uv_gradient", "uv", True), ("depth_rim", "threshold", 0),
    ("material_outline", "width", 3), ("projected_hair_shadow", "tint", [0, 1, 2]),
    ("shadow_palette", "saturation", -1), ("directional_specular", "uv", 4), ("surface_decal", "softness", 0),
])
def test_appearance_profile_rejects_invalid_values(model, field, value):
    config = {k: list(v) if isinstance(v, tuple) else v for k, v in MODELS[model].items()}
    config[field] = value
    asset = dict(layout="component_metadata", surface_effects=dict(appearance={model: config}))
    with pytest.raises(GameProfileError, match=field):
        parse_surface_effects(asset, "example")
