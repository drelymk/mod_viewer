"""Profile-selected Unreal archive effects, separate from paint and package overrides."""

import math
import re

from core.games.archive_extraction import unique_parameters

from . import shader_evidence


def defaults(row, profile):
    """Only join global master parameters with aligned cooked value tables."""
    data = row.get("CachedExpressionData")
    result = {}
    if not isinstance(data, dict):
        return result
    for key, field, table in (("floats", "ScalarValues", "RuntimeEntries"),
                              ("switches", "StaticSwitchValues", profile["switch_table"])):
        group = data.get(table)
        infos = group.get("ParameterInfoSet") if isinstance(group, dict) else None
        values = data.get(field)
        if not isinstance(infos, list) or not isinstance(values, list) or not 0 < len(infos) == len(values) <= 4096:
            continue
        for role, name in profile[key].items():
            matches = [value for info, value in zip(infos, values)
                       if isinstance(info, dict) and str(info.get("Name")).casefold() == name.casefold() and info.get("Index") == -1
                       and info.get("Association") in ("GlobalParameter", "EMaterialParameterAssociation::GlobalParameter")]
            if len(matches) == 1:
                value = matches[0]
                if (key == "switches" and type(value) is bool) or (key == "floats" and _number(value)):
                    result[role] = value
    return result


def _number(value):
    return type(value) in (int, float) and abs(value) <= 1e6 and math.isfinite(value)


def _scoped_names(chain):
    """Layered parameters cannot establish a global binding or inherit its default."""
    from .game_extract.unreal_materials import switch_entries

    names = set()
    for row, _ in chain.values():
        props = row["Properties"]
        for group in (switch_entries(props), props.get("TextureParameterValues"), props.get("ScalarParameterValues"),
                      props.get("VectorParameterValues")):
            for entry in group or ():
                info = entry["ParameterInfo"]
                if info.get("Index", -1) != -1 or info.get("Association", "GlobalParameter") not in (
                        "GlobalParameter", "EMaterialParameterAssociation::GlobalParameter"):
                    names.add(info["Name"].casefold())
    return names


def evidence(chain, facts, profile):
    if not facts.get("complete_chain") or not facts.get("native"):
        return None
    master = next(reversed(chain.values()))[1]
    compiled = next((values["compiled"] for _, values in chain.values() if "compiled" in values), {})
    result = dict(compiled={k: compiled[k] for k in profile["textures"] if k in compiled},
                  controls=dict(master.get("archive_defaults", {})), textures={})
    hair = profile["parents"].get("hair")
    if hair and hair in facts.get("ancestors", ()):
        result["hair_parent"] = hair
    effective = facts["effective"]
    invalid = _scoped_names(chain).union(facts.get("ambiguous", ()))
    for group in ("switches", "floats", "vectors", "textures"):
        for role, name in profile[group].items():
            dest = result["textures" if group == "textures" else "controls"]
            if name.casefold() in invalid:
                dest.pop(role, None)
                continue
            match = next((k for k in effective[group] if k.casefold() == name.casefold()), None)
            if match:
                dest[role] = effective[group][match]
            elif group == "textures" and (package := master["shader"][1].get(role)):
                dest[role] = dict(package=package, export_index=None, export_name=None)
    return result


REGIONS = (("cap_two", 50), ("cap_three", 100), ("cap_four", 150))


def _regions(c, used):
    if not all(used.get(k) is True for k in ("region", "atlas")):
        return None
    layers = []
    for slot, code in REGIONS:
        row = c.get(slot + "_row")
        if not _number(row) or not 0 <= row < 128 or int(row) != row:
            continue
        layer = dict(code=code, row=int(row))
        values = {k: c.get(slot + "_" + k) for k in ("low", "high", "gain")}
        if (used.get(slot) is True and c.get(slot) is True and values["gain"]
                and all(_number(v) and abs(v) <= 16 for v in values.values())):
            layer.update(slot=slot, **values)
        layers.append(layer)
    if not layers or len({layer["row"] for layer in layers}) != len(layers):
        return None
    slots = ["region", "atlas"] + [layer["slot"] for layer in layers if "slot" in layer]
    return dict(kind="regions", slots=slots, uv=0, layers=layers)


def _luster(family, c, used, refs):
    slots, controls = [], {}

    def include(maps, fields):
        if not all(used.get(k) is True and isinstance(refs.get(k), dict)
                   and type(refs[k].get("export_index")) is int and refs[k]["export_index"] >= 0 for k in maps):
            return
        if not all(_number(c.get(k)) for k in fields):
            return
        slots.extend(maps)
        controls.update({k: max(-16, min(16, c[k])) for k in fields})

    if c.get("anisotropy") is True:
        include(["anisotropy"], ["direction", "roughness", "blend"])
        if slots and c.get("second") is True:
            include([], ["direction_two", "roughness_two", "offset_two", "power_two"])
    if family == "glitter" and c.get("glitter") is True:
        include(["glitter"], ["glitter_gain", "seed", "scale_one", "camera_speed"])
    if family in ("gem", "weapon_gem") and c.get("gem") is True:
        include(["crystal", "sparkle"], ["scatter", "distortion"])
    if slots:
        return dict(kind="luster", slots=slots, uv=0, controls=controls)
    return None


def _glitter(data, c):
    """Use available glitter inputs for a preview, independently of the parent."""
    if c.get("glitter") is False:
        return None
    available = data.get("maps", data.get("textures", {}))
    if not isinstance(available, dict):
        return None
    slots = [slot for slot in ("glitter", "glitter_map") if available.get(slot)
             and not (slot == "glitter_map" and c.get("glitter_map") is False)]
    if not slots:
        return None
    defaults = dict(glitter_gain=1, seed=0, scale_one=1, camera_speed=1)
    controls = {key: c[key] if _number(c.get(key)) else value for key, value in defaults.items()}
    for key in ("glitter_color", "glitter_tiling"):
        value = c.get(key)
        if isinstance(value, dict) and all(_number(value.get(channel)) for channel in "RGBA"):
            controls[key] = [value[channel] for channel in "RGBA"]
    for key in ("glitter_hue", "glitter_highlight", "glitter_speed", "glitter_mask"):
        if _number(c.get(key)):
            controls[key] = c[key]
    return dict(kind="luster", slots=slots, uv=0, controls=controls)


def preview(profile, parent, data):
    """Resolve preview controls separately from extraction of authored glitter inputs."""
    if not profile or not parent or not isinstance(data, dict):
        return None
    c, used = data.get("controls"), data.get("compiled")
    if not isinstance(c, dict) or not isinstance(used, dict):
        return None
    parents = profile["parents"]
    if parents.get("hair") and data.get("hair_parent") == parents["hair"]:
        refs = data.get("textures")
        ref = refs.get("specular_mask") if isinstance(refs, dict) else None
        if not isinstance(ref, dict) or not shader_evidence.valid_unreal_package(ref.get("package")):
            return None
        lobes = []
        for name in ("hair_base", "hair_one", "hair_two"):
            enabled = c.get(name)
            if not _number(enabled) or enabled not in (0, 1):
                return None
            if not enabled:
                continue
            roughness, shift = c.get(name + "_roughness"), c.get(name + "_shift")
            width = c.get(name + "_width") if name + "_width" in profile["floats"] else 1
            if not all(_number(v) for v in (roughness, shift, width)) or not 0 < roughness <= 1 or width <= 0:
                return None
            lobe = dict(roughness=roughness, shift=max(-1, min(1, shift)), width=min(width, 4))
            color = c.get(name + "_color")
            if isinstance(color, dict) and all(_number(color.get(channel)) and 0 <= color[channel] <= 1
                                               for channel in "RGB"):
                lobe["color"] = [color[channel] for channel in "RGB"]
            lobes.append(lobe)
        if lobes:
            return dict(kind="hair_highlight", slots=["specular_mask"], uv=0, lobes=lobes)
        return None
    families = [key for key, value in parents.items() if value == parent]
    glitter = _glitter(data, c) if "glitter" not in profile["switches"] or c.get("glitter") is True else None
    if glitter:
        refs = data.get("textures")
        if not isinstance(refs, dict):
            return None
        pattern = refs.get("glitter_map")
        if ("glitter_map" in glitter["slots"] and isinstance(pattern, dict) and profile.get("glitter_star_texture")
                and pattern.get("package") == profile["glitter_star_texture"]):
            glitter["controls"]["glitter_star"] = True
        if len(families) == 1 and (families[0] == "glitter" or families[0].startswith("fabric")):
            luster = _luster(families[0], c, used, refs)
            if luster:
                slots = [slot for slot in luster["slots"] if slot not in ("glitter", "glitter_map")]
                glitter["slots"] = list(dict.fromkeys(slots + glitter["slots"]))
                glitter["controls"].update(luster["controls"])
        return glitter
    if len(families) != 1:
        return None
    family = families[0]
    if family.startswith("regional"):
        return _regions(c, used)
    if family.startswith("fabric") or family in ("glitter", "gem", "weapon_gem"):
        refs = data.get("textures")
        if data.get("constant_anisotropy") is True and isinstance(refs, dict):
            refs = dict(refs, anisotropy=None)
        return _luster(family, c, used, refs) if isinstance(refs, dict) else None
    if family == "single" and c.get("single") is True:
        if not all(used.get(k) is False for k in ("region", "cap_two", "cap_three", "cap_four", "cap_five", "cap_six")):
            return None
        kind, slots, fields = "single", ["single"], ("gain", "low", "high")
    elif family == "strand" and c.get("strand") is True and c.get("mask", c.get("red")) is True:
        kind, slots, fields = "strand", ["strand"], ("power", "offset")
    elif family in ("coat", "offset_coat") and c.get("coat") is True:
        kind, slots, fields = "coat", ["coat", "reflection"], ("thickness", "normal", "scale", "lit", "shade")
    else:
        return None
    if not all(used.get(k) is True for k in slots) or not all(_number(c.get(k)) for k in fields):
        return None
    if kind == "coat" and any(c[k] < 0 for k in fields):
        return None
    if kind == "strand":
        if c["power"] <= 0:
            return None
        if _number(c.get("stretch")):
            fields += ("stretch",)
        if "strand_ramp" in profile:
            row = c.get("strand_row")
            if (not _number(row) or not 0 <= row < 128 or int(row) != row
                    or used.get("atlas") is not True):
                return None
            return dict(kind=kind, slots=["strand", "atlas"], uv=0, row=int(row),
                        mask_channel=profile["strand_ramp"]["mask_channel"],
                        controls={k: max(-16, min(16, c[k])) for k in fields})
    if kind == "single" and (not c["gain"] or c["high"] == c["low"]):
        return None
    return dict(kind=kind, slots=slots, uv=0, controls={k: max(-16, min(16, c[k])) for k in fields})


def strand_curve_name(name, row, pattern):
    """Validate the authored curve name and its index against the profile."""
    if not isinstance(name, str) or not isinstance(row, int) or isinstance(row, bool):
        return False
    match = re.fullmatch(pattern, name)
    digits = match.group("row") if match else None
    return bool(digits and re.fullmatch(r"[0-9]{1,3}", digits) and int(digits) == row)


def strand_curve(curves, row, pattern):
    if not isinstance(curves, list) or not 0 <= row < len(curves):
        raise ValueError("Unverified strand curve.")
    curve = curves[row]
    name = curve.get("ObjectName") if isinstance(curve, dict) else None
    match = re.fullmatch(r"CurveLinearColor'([^']+)'", name) if isinstance(name, str) else None
    if not match or not strand_curve_name(match[1], row, pattern):
        raise ValueError("Unverified strand curve.")
    return match[1]


def curve_rows(config):
    return {str(layer["row"]): layer["code"] for layer in config["layers"]}


def resolve(profile, native, unreal):
    data = native.get("archive")
    if isinstance(data, dict) and profile:
        controls = data.get("controls")
        if not isinstance(controls, dict):
            return None
        controls = controls.copy()
        for group in ("floats", "vectors"):
            values = native.get(group, {})
            if not isinstance(values, dict):
                continue
            parameters = unique_parameters(values.items())
            for role, name in profile.get(group, {}).items():
                if name.casefold() in parameters:
                    controls.setdefault(role, parameters[name.casefold()])
        data = dict(data, controls=controls)
    if not unreal or unreal.get("material") != native.get("package"):
        return None
    config = preview(profile, native.get("parent"), data)
    if not config or not isinstance(data.get("maps"), dict):
        return None
    if config["kind"] == "luster" and "anisotropy" in config["slots"] and "anisotropy" not in data["maps"]:
        config = dict(config, slots=[slot for slot in config["slots"] if slot != "anisotropy"])
        if not config["slots"]:
            return None
    if config["kind"] == "regions" and data.get("curve_rows") != curve_rows(config):
        return None
    if config["kind"] == "strand" and "strand_ramp" in profile and not strand_curve_name(
            data.get("strand_curve"), config["row"], profile["strand_ramp"]["curve_pattern"]):
        return None
    maps = {k: data["maps"].get(k) for k in config["slots"]}
    if not all(isinstance(v, str) and re.fullmatch(r"Surface-[0-9a-f]{64}\.dds", v) for v in maps.values()):
        return None
    refs = data.get("textures")
    if not isinstance(refs, dict):
        return None
    bindings = unique_parameters(unreal.get("textures", {}).items())
    for slot in maps:
        ref = refs.get(slot)
        if not isinstance(ref, dict) or not shader_evidence.valid_unreal_package(ref.get("package")):
            return None
        if slot not in profile["textures"]:
            return None
        name = profile["textures"][slot].casefold()
        if name in bindings and bindings[name] != ref["package"]:
            return None
    result = dict(maps=maps, previews=dict(highlights=config))
    if data.get("paint"):
        result["paint"] = data["paint"]
    return result
