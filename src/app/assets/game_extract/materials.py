"""Material-instance facts shared by the game extractors.

A section's material instance supplies its blend family, alpha-mask clip value, the game's opacity
scalar and its texture parameters. The blend family, masked cutoff and a named static switch follow the
instance's parent chain; the scalar and texture parameters come from the instance itself.
"""

import hashlib
import re

from . import unreal_materials


MAX_MATERIAL_DEPTH = 4
DEFAULT_CLIP = 0.3333
OPAQUE_BLEND = "BLEND_Opaque"
MASKED_BLEND = "BLEND_Masked"


def blend_mode(blend):
    """The viewer blend mode of an engine blend name: ``opaque``, ``masked`` or ``translucent`` (every other family)."""
    return {OPAQUE_BLEND: "opaque", MASKED_BLEND: "masked"}.get(blend, "translucent")


def properties(row):
    value = row.get("Properties") if isinstance(row, dict) else None
    return value if isinstance(value, dict) else {}


def _material(rows):
    candidates = [row for row in rows if isinstance(row, dict) and row.get("Type") in ("MaterialInstanceConstant", "Material")]
    if len(candidates) != 1:
        raise ValueError("The package does not identify a unique material.")
    return candidates[0]


def overrides(row):
    value = properties(row).get("BasePropertyOverrides")
    return value if isinstance(value, dict) else {}


def blend_name(value):
    return value.rsplit("::", 1)[-1] if isinstance(value, str) and value else None


def unit(value):
    """*value* as a float when it is a number in [0, 1], else None."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1:
        return float(value)
    return None


def mesh_sections(rows):
    """``({BaseIndex: section}, material slots)`` of a SkeletalMesh's first level of detail, from its exported rows."""
    skeletal = [row for row in rows if isinstance(row, dict) and row.get("Type") == "SkeletalMesh"]
    lods = skeletal[0].get("LODModels") if len(skeletal) == 1 else None
    sections = lods[0].get("Sections") if isinstance(lods, list) and lods and isinstance(lods[0], dict) else None
    slots = skeletal[0].get("SkeletalMaterials") if len(skeletal) == 1 else None
    if not isinstance(sections, list) or not isinstance(slots, list):
        raise ValueError("The game mesh metadata is incomplete.")
    return {section.get("BaseIndex"): section for section in sections if isinstance(section, dict)}, slots


def section_material(sections, slots, first):
    """The material package of the section starting at index *first*, or None for an empty slot."""
    from .pipeline import package_name

    section = sections.get(first)
    slot = section.get("MaterialIndex") if section else None
    if type(slot) is not int or not 0 <= slot < len(slots):
        raise ValueError("The game mesh sections do not match its material slots.")
    return package_name(((slots[slot] or {}).get("Material") or {}).get("ObjectPath")) or None


def switch_value(row, name):
    """The overriding value of static switch *name* on one instance row, or None when it does not set one."""
    for entry in (properties(row).get("StaticParameters") or {}).get("StaticSwitchParameters") or []:
        if isinstance(entry, dict) and (entry.get("ParameterInfo") or {}).get("Name") == name and entry.get("bOverride", True):
            value = entry.get("Value")
            return value if isinstance(value, bool) else None
    return None


class MaterialReader:
    """Cached facts of material packages: ``blend``, ``clip``, ``params`` (texture name -> package), ``opacity``
    and ``switch`` (the effective value of the static switch *switch*, child before parent; None when unset).

    *rows* is ``rows(package, folder)`` returning a package's exported rows; *opacity_scalar* names the
    game's opacity scalar parameter."""

    def __init__(self, rows, work, opacity_scalar, switch=None):
        self._rows, self._work, self._opacity_scalar, self._switch = rows, work, opacity_scalar, switch
        self._cache = {}

    def facts(self, package):
        from .pipeline import package_name

        if package in self._cache:
            return self._cache[package]
        folder = self._work / "materials" / hashlib.sha256(package.encode("utf-8")).hexdigest()[:12]
        material = _material(self._rows(package, folder))
        props = properties(material)
        params, references, opacity = {}, {}, None
        for entry in props.get("ScalarParameterValues") or []:
            if isinstance(entry, dict) and (entry.get("ParameterInfo") or {}).get("Name") == self._opacity_scalar:
                opacity = unit(entry.get("ParameterValue"))
        for entry in props.get("TextureParameterValues") or []:
            if not isinstance(entry, dict):
                continue
            name = (entry.get("ParameterInfo") or {}).get("Name")
            ref = entry.get("ParameterValue") or {}
            path = ref.get("ObjectPath")
            value = package_name(path)
            if isinstance(name, str) and value:
                params[name] = value
                index = re.search(r"\.([0-9]{1,9})'?$", path)
                obj = re.fullmatch(r"Texture2D'([^']+)'", str(ref.get("ObjectName")))
                references[name] = (int(index[1]) if index else None, obj[1] if obj else None)
        blend, clip, switch, current = None, None, None, material
        for depth in range(MAX_MATERIAL_DEPTH):
            base = current["Type"] == "Material"
            settings = properties(current) if base else overrides(current)
            if switch is None and self._switch:
                switch = switch_value(current, self._switch)
            if blend is None and settings.get("bOverride_BlendMode", True):
                blend = blend_name(settings.get("BlendMode"))
            if clip is None and settings.get("bOverride_OpacityMaskClipValue", True):
                clip = unit(settings.get("OpacityMaskClipValue"))
            resolved = blend is not None and (blend != MASKED_BLEND or clip is not None)
            if base or (resolved and (switch is not None or not self._switch)):
                break
            parent = package_name((properties(current).get("Parent") or {}).get("ObjectPath"))
            if not parent or depth == MAX_MATERIAL_DEPTH - 1:
                break
            current = _material(self._rows(parent, folder))
        facts = dict(blend=blend or OPAQUE_BLEND, clip=DEFAULT_CLIP if clip is None else clip,
                     params=params, references=references, opacity=opacity, switch=switch)
        try:
            facts["native"] = unreal_materials.describe(package, props, facts)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            facts["native"] = None
        self._cache[package] = facts
        return facts
