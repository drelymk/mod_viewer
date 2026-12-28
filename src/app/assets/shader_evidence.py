"""Small, optional Unreal material hints. Never treat a connected input as a binding."""

import re


# UE5 EMaterialProperty. Keep the entire uint64, including properties above bit 31.
_BITS = {"diffuse": 5, "normal_map": 10}


def valid_unreal_package(value):
    return (isinstance(value, str) and len(value) <= 1024
            and re.fullmatch(r"Client/Content/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+", value) is not None)


def _mask(value):
    return value if type(value) is int and 0 < value < 1 << 64 else None


def connected(mask, role):
    return None if not _mask(mask) else bool(mask & (1 << _BITS[role]))


def linked(unreal, replacements):
    shader = (unreal or {}).get("shader")
    if shader and not any(path.casefold() in replacements for path in shader["chain"]):
        return shader
    return None


def read(raw, material):
    if not isinstance(raw, dict):
        return None
    chain = raw.get("chain")
    if (not isinstance(chain, list) or not 1 <= len(chain) <= 16 or chain[0] != material
            or not all(map(valid_unreal_package, chain)) or len(set(map(str.casefold, chain))) != len(chain)):
        return None
    defaults = raw.get("defaults")
    if not isinstance(defaults, dict):
        return None
    defaults = {r: defaults[r] for r in _BITS if valid_unreal_package(defaults.get(r))}
    mask = _mask(raw.get("mask"))
    result = dict(chain=chain, mask=mask, defaults=defaults)
    compiled = raw.get("compiled")
    if isinstance(compiled, dict):
        roles = {r: compiled[r] for r in _BITS if type(compiled.get(r)) is bool}
        if roles:
            result["compiled"] = roles
    return result if mask or defaults or "compiled" in result else None


def compiled_roles(maps, parameters):
    """Only unanimous global 2D parameter presence or absence is useful across quality levels."""
    if not isinstance(maps, list) or not 1 <= len(maps) <= 16:
        return {}
    variants = []
    for names in maps:
        if (not isinstance(names, list) or not 1 <= len(names) <= 512
                or not all(isinstance(n, str) and 0 < len(n) <= 1024 for n in names)):
            return {}
        variants.append(set(map(str.casefold, names)))
    roles = {}
    for role, name in parameters.items():
        present = {name.casefold() in variant for variant in variants}
        if len(present) == 1:
            roles[role] = present.pop()
    return roles


def _default(value):
    if not isinstance(value, dict) or value.get("SubPathString"):
        return None
    path = value.get("AssetPathName")
    if not isinstance(path, str) or not path.startswith("/Game/"):
        return None
    package, _, export = path.partition(".")
    virtual = "Client/Content/" + package[6:]
    if valid_unreal_package(virtual) and export == virtual.rsplit("/", 1)[-1]:
        return virtual
    return None


def extract(row, parameters):
    """Join only the global texture group. Vectors can have the same parameter names."""
    data = row.get("CachedExpressionData")
    if not isinstance(data, dict):
        return None, {}
    mask = _mask(data.get("PropertyConnectedMask", data.get("PropertyConnectedBitmask")))
    group, values = data.get("RuntimeEntries[3]"), data.get("TextureValues")
    infos = group.get("ParameterInfoSet") if isinstance(group, dict) else None
    if (row["Type"] != "Material" or not isinstance(infos, list) or not isinstance(values, list)
            or len(infos) != len(values) or len(values) > 4096):
        return mask, {}
    defaults = {}
    for role, name in parameters.items():
        matches = [v for info, v in zip(infos, values)
                   if isinstance(info, dict) and isinstance(info.get("Name"), str)
                   and info["Name"].casefold() == name.casefold() and type(info.get("Index")) is int and info["Index"] == -1
                   and info.get("Association") in ("GlobalParameter", "EMaterialParameterAssociation::GlobalParameter")]
        if len(matches) == 1 and (package := _default(matches[0])):
            defaults[role] = package
    return mask, defaults


def resolve(chain, parameters):
    mask = None
    compiled = None
    shadowed = set()
    for row, values in chain.values():
        local, defaults = values["shader"]
        mask = mask or local
        if compiled is None:
            # An unreadable local permutation blocks inheriting its parent's shader.
            compiled = values.get("compiled")
        for entry in row["Properties"].get("TextureParameterValues") or []:
            info = entry.get("ParameterInfo") if isinstance(entry, dict) else None
            if not isinstance(info, dict) or not isinstance(info.get("Name"), str):
                return None
            shadowed.add(info["Name"].casefold())
        if row["Type"] == "Material":
            defaults = {r: p for r, p in defaults.items() if parameters[r].casefold() not in shadowed}
            return read(dict(chain=list(chain), mask=mask, defaults=defaults, compiled=compiled), next(iter(chain)))
    return None
