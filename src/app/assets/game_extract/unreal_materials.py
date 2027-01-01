"""Native Unreal material parameters for proven mesh sections, independent of preview roles."""

import math

from app.assets import material_evidence, opacity


def _number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("Invalid material parameter.")
    return value


def cached_parameters(material, requested):
    """Read only requested defaults from a cooked master with aligned parameter tables."""
    result = dict(floats={}, vectors={})
    cached = material.get("CachedExpressionData")
    if isinstance(cached, dict) and "Parameters" in cached:
        cached = cached["Parameters"]
    cached = cached if isinstance(cached, dict) else {}
    for field, table, values in (("floats", "RuntimeEntries", "ScalarValues"),
                                 ("vectors", "RuntimeEntries[1]", "VectorValues")):
        names = {name.casefold() for name in (requested or {}).get(field, {}).values()}
        entries = cached.get(table)
        infos = (entries.get("ParameterInfos", entries.get("ParameterInfoSet"))
                 if isinstance(entries, dict) else None)
        defaults = cached.get(values)
        if not names or not isinstance(infos, list) or not isinstance(defaults, list) or len(infos) != len(defaults):
            continue
        seen = {}
        for info, value in zip(infos, defaults):
            name = info.get("Name") if isinstance(info, dict) else None
            if (not isinstance(name, str) or name.casefold() not in names
                    or info.get("Association", "GlobalParameter") != "GlobalParameter" or info.get("Index", -1) != -1):
                continue
            folded = name.casefold()
            if folded in seen:
                result[field].pop(seen[folded], None)
                continue
            seen[folded] = name
            try:
                result[field][name] = (_number(value) if field == "floats"
                                       else {c: _number(value[c]) for c in "RGBA"})
            except (ValueError, TypeError, KeyError):
                continue
    return result


def switch_entries(props):
    """Runtime tables are authoritative where present, including an empty override list."""
    source = props.get("StaticParametersRuntime", props.get("StaticParameters"))
    return (source.get("StaticSwitchParameters") or []) if isinstance(source, dict) else []


def describe(package, props, facts):
    """Keep instance overrides separate from resolved blend settings. Reject ambiguous parameters."""
    from .pipeline import package_name

    result = dict(name=package.rsplit("/", 1)[-1], package=package, blend=facts["blend"], clip=facts["clip"],
                  parent=package_name((props.get("Parent") or {}).get("ObjectPath")) or None)
    for kind, field in (("Scalar", "floats"), ("Vector", "vectors"), ("Texture", "textures"), ("StaticSwitch", "switches")):
        parameters = result[field] = {}
        entries = switch_entries(props) if kind == "StaticSwitch" else props.get(kind + "ParameterValues")
        for entry in entries or []:
            name = entry["ParameterInfo"]["Name"]
            if not isinstance(name, str) or not name or name in parameters:
                return None
            value = entry.get("ParameterValue")
            if kind == "Scalar":
                parameters[name] = _number(value)
            elif kind == "Vector":
                parameters[name] = {channel: _number(value[channel]) for channel in "RGBA"}
            elif kind == "StaticSwitch":
                if entry.get("bOverride", True):
                    if type(entry.get("Value")) is not bool:
                        return None
                    parameters[name] = entry["Value"]
            else:
                path = facts["params"].get(name)
                index, export = facts["references"].get(name, (None, None))
                parameters[name] = dict(package=path, export_index=index, export_name=export) if path else None
    return result


class MaterialExport:
    def __init__(self, surface_parameters=None):
        self.surface_parameters = surface_parameters
        self.materials = {}
        self.components = []
        self.unread = []

    def add(self, component, mesh, first, facts):
        row = {key: component[key] for key in ("object", "first_index", "index_count")}
        native = facts.get("native")
        if native is None:
            self.unread.append(row)
            return
        if self.surface_parameters and facts.get("effective"):
            selected = {}
            for field, names in self.surface_parameters.items():
                values = {name.casefold(): value for name, value in facts["effective"].get(field, {}).items()}
                local = native.get(field, {})
                selected[field] = {}
                for semantic, name in names.items():
                    # Suppress ambiguous local values even on the legacy fallback path.
                    folded = name.casefold()
                    if folded not in values:
                        if name in local:
                            selected[field][semantic] = None
                    elif semantic != name or name not in local or local[name] != values[folded]:
                        selected[field][semantic] = values[folded]
            native = dict(native, surface_parameters=selected)
        if facts.get("archive"):
            native = dict(native, archive=facts["archive"])
        key = material_evidence.material_id(native)
        self.materials[key] = native
        self.components.append(dict(row, material=key, mesh=mesh, native_first_index=first,
                                    geometry_hash=component["geometry_hash"], vertex_sha256=component["vertex_sha256"],
                                    index_sha256=component["index_sha256"]))

    def write(self, output, objects, game, *, unreal=None):
        evidence = dict(materials=self.materials, components=self.components, coverage_resolved=True)
        if unreal:
            try:
                opacity.write(output, objects, game=game, evidence=dict(evidence, unreal=unreal))
                return dict(material_components=len(self.components), unread_materials=self.unread)
            except (OverflowError, ValueError):
                # Optional hierarchy must not displace the proven component evidence.
                pass
        try:
            opacity.write(output, objects, game=game, evidence=evidence)
        except OverflowError:
            # Optional native parameters must never displace usable blend settings.
            self.unread.extend({k: row[k] for k in ("object", "first_index", "index_count")} for row in self.components)
            for entries in objects.values():
                for row in entries:
                    row.pop("shading_ramp", None)
            self.components.clear()
            self.materials.clear()
            opacity.write(output, objects, game=game, evidence=evidence)
        return dict(material_components=len(self.components), unread_materials=self.unread)
