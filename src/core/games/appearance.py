"""Closed set of optional material responses. Native values use the surface semantic tables."""

import re
from types import MappingProxyType

from .formats import _fail, _object

_GRADIENT = dict(invert=bool, strength=(0, 1), tint="rgb", scale=(0.001, 256))
_MODELS = {
    "uv_gradient": dict(_GRADIENT, uv=int, channel=("x", "y"), switch=str),
    "vertex_gradient": dict(_GRADIENT, channel=tuple("rgba"), switch=str, blend=("multiply", "replace")),
    "material_regions": dict(body="parent", switch=str, mask_switch=str, fabric_switch=str, channel=tuple("rgba"),
                             fabric_min=(0, 1), skin_min=(0, 1), u=(0.001, 64), v=(0.001, 64), strength=(0, 1)),
    "shadow_palette": dict(body="parent", strength=(0, 1), saturation=(0, 2)),
    "shadow_response": dict(body="parent", switch=str, alpha_switch=str, channel=tuple("rgba"),
                            strength=(0, 1), offset=(-1, 1), padding=(0, 1)),
    "material_outline": dict(width=(0, 2), intensity=(0, 1)),
    "depth_rim": dict(switch=str, require_band=bool, width=(0.25, 6), threshold=(0.1, 64), strength=(0, 1), tint="rgb"),
    "projected_hair_shadow": dict(caster="parent", offset=(0, 32), softness=(0, 8), strength=(0, 1), tint="rgb"),
    "directional_specular": dict(switch=str, region_switch=str, uv=int, strength=(0, 1)),
    "surface_decal": dict(switch=str, rotation_switch=str, uv=int, channel=tuple("rgba"), softness=(0.001, 1)),
}
_SCALARS = {
    "uv_gradient": "gradient_enabled gradient_process gradient_scale gradient_intensity gradient_saturation",
    "vertex_gradient": "vertex_strength vertex_start vertex_intensity vertex_saturation",
    "material_regions": "fabric_gain gradient_skin",
    "shadow_palette": "shadow_saturation",
    "shadow_response": "shadow_process shadow_width shadow_by_id",
    "material_outline": "outline_width",
    "directional_specular": "anisotropy_u anisotropy_v",
    "surface_decal": "decal_enabled decal_x decal_y decal_scale_x decal_scale_y decal_threshold",
}
_VECTORS = {"uv_gradient": "gradient_color", "shadow_palette": "shadow_color skin_shadow",
            "material_outline": "outline_color", "surface_decal": "decal_color"}


def _valid(value, rule):
    if rule is bool:
        return type(value) is bool
    if rule is int:
        return type(value) is int and 0 <= value <= 3
    if rule is str:
        return isinstance(value, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value)
    if rule == "parent":
        return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_]+/Content/[A-Za-z0-9_/]+", value)
    if rule == "rgb":
        return isinstance(value, list) and len(value) == 3 and all(_valid(v, (0, 1)) for v in value)
    if isinstance(rule[0], str):
        return value in rule
    return type(value) in (int, float) and rule[0] <= value <= rule[1]


def parse_appearance(raw, source, effects):
    path = "asset.surface_effects.appearance"
    result = {}
    for model, config in _object(raw, source, path, tuple(_MODELS)).items():
        field = f"{path}.{model}"
        rules = _MODELS[model]
        _object(config, source, field, tuple(rules))
        for key, rule in rules.items():
            if not _valid(config.get(key), rule):
                _fail(source, f"{field}.{key}", "missing or invalid appearance setting")
        for group, table in (("scalars", _SCALARS), ("vectors", _VECTORS)):
            for name in table.get(model, "").split():
                if name not in effects[group]:
                    _fail(source, field, f"missing {group} mapping for {name}")
        if model == "material_regions" and config["fabric_min"] >= config["skin_min"]:
            _fail(source, field, "expected non-overlapping material regions")
        if (model == "depth_rim" and config["require_band"] or model == "projected_hair_shadow") and "masked_band" not in effects:
            _fail(source, field, "requires masked_band")
        slot = {"shadow_response": "body_mask", "surface_decal": "decal", "material_regions": "type_mask"}.get(model)
        if slot and effects["auxiliary_textures"].get(slot, {}).get("switch") != config["switch"]:
            _fail(source, field, f"requires matching switched {slot} binding")
        result[model] = MappingProxyType({k: tuple(v) if isinstance(v, list) else v for k, v in config.items()})
    return MappingProxyType(result)
