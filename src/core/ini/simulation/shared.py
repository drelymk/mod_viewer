"""Build execution-only views. Resource tables and draw scans stay local."""

from .discovery import _firing_overrides
from .program import global_initial_values


def _combine(records):
    sections, names, declared = {}, {}, set()
    for record in records:
        local = record["sections"]
        variables = global_initial_values(local)
        if declared.intersection(variables):
            return None
        declared.update(variables)
        for name, lines in local.items():
            low = name.casefold()
            if not low.startswith(("constants", "present", "key", "commandlist",
                                   "customshader", "textureoverride", "shaderoverride")):
                continue
            if low in names and low not in ("constants", "present"):
                return None
            sections.setdefault(names.setdefault(low, name), []).extend(lines)
    return sections


def bind_control_scopes(groups):
    """Project shared controls onto the unique geometry owner, retaining SrcLines."""
    for group in groups.values():
        if len(group) < 2:
            continue
        owners = [r for r in group if _firing_overrides(r["sections"])]
        if len(owners) == 1 and (combined := _combine(group)):
            owners[0]["control_scope"] = combined
