"""Validate profile declarations for optional, shared surface effects."""

import math
import re
from types import MappingProxyType

from .formats import _fail, _object


def parse_surface_effects(asset, source):
    value = asset.get("surface_effects")
    if value is None:
        return None
    path = "asset.surface_effects"
    if asset.get("layout") != "component_metadata":
        _fail(source, path, "requires the component_metadata layout")
    config = _object(value, source, path, ("matcap", "eye", "face_parents", "scalars", "vectors",
                                            "auxiliary_textures", "limits", "previews", "masked_band", "appearance"))
    result = {}

    def name(value, field):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
            _fail(source, field, "expected a shader parameter name")

    def number(value, field, low, high):
        if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
            _fail(source, field, f"expected a finite number in [{low}, {high}]")

    previews = {}
    for kind, raw in _object(config.get("previews", {}), source, path + ".previews", ("hair", "relief")).items():
        field = f"{path}.previews.{kind}"
        hair = kind == "hair"
        fields = (("noise", "rows", "blend", "strength", "mask_gain", "noise_gain") if hair
                  else ("height", "depth_scale", "steps", "flow_sign"))
        keys = ("controls", "uv", "direction", "mask", *fields)
        item = _object(raw, source, field, keys)
        if set(item) != set(keys) or type(item["uv"]) is not int or not 0 <= item["uv"] <= 3:
            _fail(source, field, "all preview fields and a UV index from 0 to 3 are required")
        controls = (("hair_center", "hair_width", "hair_gain", "hair_noise") if hair else
                    ("relief_height", "relief_scale", "relief_flow", "flow_scale", "relief_min", "relief_max", "coverage_gain"))
        if not hair and item["mask"] is None:
            controls = controls[:-1]
        bounds = _object(item["controls"], source, field + ".controls", controls)
        for key in controls:
            pair = bounds.get(key)
            if not isinstance(pair, list) or len(pair) != 2:
                _fail(source, field, "expected lower and upper bounds for each control")
            number(pair[0], field, 0, 1024)
            number(pair[1], field, pair[0], 1024)
        item = dict(item, controls=MappingProxyType({k: tuple(v) for k, v in bounds.items()}))
        for key in ("mask", "noise" if hair else "height"):
            if not hair and key == "mask" and item[key] is None:
                continue
            if item[key] not in ("r", "g", "b", "a"):
                _fail(source, field, "expected an RGBA channel")
        if item["direction"] not in ("rg", "gr", "ba", "ab"):
            _fail(source, field, "expected a direction channel pair")
        if hair:
            rows, modes = item["rows"], item["blend"]
            if (not isinstance(rows, list) or not isinstance(modes, list) or not 1 <= len(rows) <= 4
                    or len(rows) != len(modes) or any(m not in ("multiply", "screen", "add") for m in modes)):
                _fail(source, field, "expected one to four ramp rows with matching blend modes")
            for row in rows:
                number(row, field, 0, 1)
            for key in ("strength", "mask_gain", "noise_gain"):
                number(item[key], field + "." + key, 0, 4)
        else:
            number(item["depth_scale"], field, 0, 0.05)
            signs = item["flow_sign"]
            if (type(item["steps"]) is not int or not 1 <= item["steps"] <= 8 or not isinstance(signs, list)
                    or len(signs) != 2 or any(type(v) is not int or v not in (-1, 1) for v in signs)):
                _fail(source, field, "expected 1 to 8 steps and two direction signs")
        previews[kind] = MappingProxyType({k: tuple(v) if isinstance(v, list) else v for k, v in item.items()})
    result["previews"] = MappingProxyType(previews)
    limits = _object(config.get("limits", {}), source, path + ".limits",
                     ("matcap_metal_strength", "eye_scale", "eye_position", "eye_color"))
    for key, limit in limits.items():
        number(limit, f"{path}.limits.{key}", 0, 256)
    result["limits"] = MappingProxyType(dict(limits))
    auxiliary = {}
    if not isinstance(config.get("auxiliary_textures", {}), dict):
        _fail(source, path + ".auxiliary_textures", "expected a map of texture declarations")
    for key, raw in config.get("auxiliary_textures", {}).items():
        field = f"{path}.auxiliary_textures.{key}"
        name(key, field)
        item = _object(raw, source, field, ("parameter", "switch", "stage_if_missing", "legacy_srgb", "observe_only"))
        name(item.get("parameter"), field + ".parameter")
        if item.get("observe_only"):
            if key == "matcap" or set(item) != {"parameter", "observe_only"}:
                _fail(source, field, "observed parameters cannot define rendering or staging settings")
        else:
            name(item.get("switch"), field + ".switch")
        for flag in ("stage_if_missing", "legacy_srgb", "observe_only"):
            if type(item.get(flag, False)) is not bool:
                _fail(source, field + "." + flag, "expected a boolean")
        auxiliary[key] = MappingProxyType(dict(item))
    if "masked_band" in config:
        field = path + ".masked_band"
        channels = ("offset_channel", "highlight_channel")
        values = ("start", "power", "offset", "cutoff", "threshold", "bias", "width", "blend", "highlight_gain")
        band = _object(config["masked_band"], source, field, (*channels, *values))
        if not auxiliary.get("band_mask", {}).get("switch"):
            _fail(source, field, "requires a switched band_mask texture")
        for key in channels:
            if band.get(key) not in ("r", "g", "b", "a"):
                _fail(source, field + "." + key, "expected a single RGBA channel")
        for key in values:
            number(band.get(key), field + "." + key, 0, 8 if key == "power" else 1)
        if band["start"] >= 1 or not band["power"] or not band["width"]:
            _fail(source, field, "requires start below one and positive power and width")
        result["masked_band"] = MappingProxyType(dict(band))
    for kind, fields in (
        ("matcap", ("texture", "switch", "strength", "strength_default", "strength_max")),
        ("eye", ("mask", "width_x", "width_y", "width_default", "width_min", "width_max",
                 "glint_channel", "mask_channel", "cutout_channel", "power_default", "power_max")),
    ):
        if kind not in config:
            continue
        item = _object(config[kind], source, f"{path}.{kind}", fields)
        if kind == "matcap" and kind in auxiliary:
            binding = auxiliary[kind]
            if "texture" in item or "switch" in item:
                _fail(source, f"{path}.{kind}", "declare texture and switch only in auxiliary_textures")
            item = dict(item, texture=binding["parameter"], switch=binding["switch"])
        if set(item) != set(fields):
            _fail(source, f"{path}.{kind}", "all effect fields are required")
        if kind == "matcap":
            auxiliary.setdefault(kind, MappingProxyType(dict(parameter=item["texture"], switch=item["switch"],
                                                             stage_if_missing=True)))
            for key in ("texture", "switch", "strength"):
                name(item[key], f"{path}.{kind}.{key}")
            number(item["strength_max"], f"{path}.{kind}.strength_max", 0, 16)
            number(item["strength_default"], f"{path}.{kind}.strength_default", 0, item["strength_max"])
        else:
            portrait = asset.get("portrait")
            if not isinstance(portrait, dict) or not all(portrait.get(k) for k in ("iris", "glint", "glintSwitch")):
                _fail(source, f"{path}.eye", "requires an iris parent, highlight and switch in asset.portrait")
            for key in ("mask", "width_x", "width_y"):
                name(item[key], f"{path}.{kind}.{key}")
            for key in ("glint_channel", "mask_channel", "cutout_channel"):
                if item[key] not in ("r", "g", "b", "a"):
                    _fail(source, f"{path}.{kind}.{key}", "expected an RGBA channel")
            number(item["width_min"], f"{path}.{kind}.width_min", 0.001, 16)
            number(item["width_max"], f"{path}.{kind}.width_max", item["width_min"], 16)
            number(item["width_default"], f"{path}.{kind}.width_default", item["width_min"], item["width_max"])
            number(item["power_max"], f"{path}.{kind}.power_max", 0, 16)
            number(item["power_default"], f"{path}.{kind}.power_default", 0, item["power_max"])
        result[kind] = MappingProxyType(dict(item))
    result["auxiliary_textures"] = MappingProxyType(auxiliary)
    parents = config.get("face_parents", [])
    if (not isinstance(parents, list) or any(not isinstance(p, str) or not re.fullmatch(r"[A-Za-z0-9_]+/Content/[A-Za-z0-9_/]+", p)
                                            for p in parents) or len(set(parents)) != len(parents)):
        _fail(source, f"{path}.face_parents", "expected unique native material package paths")
    result["face_parents"] = tuple(parents)
    for kind in ("scalars", "vectors"):
        mapping = config.get(kind, {})
        if not isinstance(mapping, dict):
            _fail(source, f"{path}.{kind}", "expected semantic-to-parameter names")
        for key, value in mapping.items():
            name(key, f"{path}.{kind}")
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_]+", value):
                _fail(source, f"{path}.{kind}.{key}", "expected a native parameter name")
        result[kind] = MappingProxyType(dict(mapping))
    for kind, preview in previews.items():
        required = ["hair_ramp", "hair_uv", "hair_noise"] if kind == "hair" else ["height_map", "flow_map"]
        if kind == "relief" and preview["mask"]:
            required.append("coverage")
        for key in required:
            if not auxiliary.get(key, {}).get("switch"):
                _fail(source, f"{path}.previews.{kind}", f"missing switched auxiliary texture {key}")
        for key in preview["controls"]:
            if key not in result["scalars"]:
                _fail(source, f"{path}.previews.{kind}", f"missing scalar mapping {key}")
    if "appearance" in config:
        from .appearance import parse_appearance

        result["appearance"] = parse_appearance(config["appearance"], source, result)
    return MappingProxyType(result)


def surface_parameters(spec):
    """Return semantic names and native parameters to preserve during extraction."""
    effects = spec.surface_effects if spec else None
    if not effects:
        return None
    scalars = dict(effects.get("scalars", {}))
    textures, switches = {}, {}
    for binding in effects.get("auxiliary_textures", {}).values():
        textures[binding["parameter"]] = binding["parameter"]
        if "switch" in binding:
            switches[binding["switch"]] = binding["switch"]
    for item in effects.get("appearance", {}).values():
        for key in ("switch", "alpha_switch", "rotation_switch", "mask_switch", "fabric_switch", "region_switch"):
            if key in item:
                switches[item[key]] = item[key]
    if matcap := effects.get("matcap"):
        scalars["matcap_strength"] = matcap["strength"]
        textures[matcap["texture"]] = matcap["texture"]
        switches[matcap["switch"]] = matcap["switch"]
    if eye := effects.get("eye"):
        scalars.update(eye_width_x=eye["width_x"], eye_width_y=eye["width_y"])
        textures[eye["mask"]] = eye["mask"]
        if power := dict(spec.portrait).get("glintPower"):
            scalars["eye_height_max"] = power
    portrait = dict(spec.portrait)
    for key in ("glint", "shadow"):
        if parameter := portrait.get(key):
            textures[parameter] = parameter
    for key in ("glintSwitch", "eyeSwitch", "faceSwitch"):
        if parameter := portrait.get(key):
            switches[parameter] = parameter
    return dict(floats=scalars, vectors=dict(effects.get("vectors", {})), textures=textures, switches=switches)
