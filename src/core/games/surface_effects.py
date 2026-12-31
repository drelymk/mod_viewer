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
    config = _object(value, source, path, ("matcap", "eye", "face_parents", "scalars", "vectors"))
    result = {}

    def name(value, field):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
            _fail(source, field, "expected a shader parameter name")

    def number(value, field, low, high):
        if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
            _fail(source, field, f"expected a finite number in [{low}, {high}]")

    for kind, fields in (
        ("matcap", ("texture", "switch", "strength", "strength_default", "strength_max")),
        ("eye", ("mask", "width_x", "width_y", "width_default", "width_min", "width_max",
                 "glint_channel", "mask_channel", "cutout_channel", "power_default", "power_max")),
    ):
        if kind not in config:
            continue
        item = _object(config[kind], source, f"{path}.{kind}", fields)
        if set(item) != set(fields):
            _fail(source, f"{path}.{kind}", "all effect fields are required")
        if kind == "matcap":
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
            name(value, f"{path}.{kind}.{key}")
        result[kind] = MappingProxyType(dict(mapping))
    return MappingProxyType(result)


def surface_parameters(spec):
    """Return semantic names and native parameters to preserve during extraction."""
    effects = spec.surface_effects if spec else None
    if not effects:
        return None
    scalars = dict(effects.get("scalars", {}))
    textures, switches = {}, {}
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
