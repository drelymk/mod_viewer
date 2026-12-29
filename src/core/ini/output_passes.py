"""Pair sibling output-target passes before publishing visible draw groups."""

import re

from . import condition as C


_FORMAT = re.compile(r"\b(o[0-7]|[vphdgc]s-t\d+)\s*->\s*format\b")


def _terms(node):
    if isinstance(node, C.Paren):
        yield from _terms(node.inner)
    elif isinstance(node, C.And):
        for part in node.parts:
            yield from _terms(part)
    else:
        yield node.render()


def output_pass(guard):
    """Only mandatory output comparisons establish pass evidence."""
    guard = guard.casefold()
    if "o0" not in guard or "_outputformat" in guard:
        return None
    try:
        terms = set(_terms(C.parse(_FORMAT.sub(r"\1_outputformat", guard))))
    except (C.ConditionError, RecursionError):
        return None
    # XXMI returns negative format sentinels for absent or unknown resources.
    color = any(re.fullmatch(r"o0_outputformat ===? [1-9]\d*", term)
                or term in ("o0 !== null", "o0 != null") for term in terms)
    absent = bool(terms & {"o0 === null", "o0 == null"})
    if color and not absent:
        return "color"
    if absent and not color and terms & {"od !== null", "od != null"}:
        # A different active color attachment can still receive pixels.
        if all(not re.search(r"\bo[1-7](?:\b|_outputformat)", term)
               or re.fullmatch(r"o[1-7] ===? null", term) for term in terms):
            return "depth"
    return None


def _covers(color, depth):
    """Each depth alternative must imply a visible color alternative."""
    if (color.skinning_source != depth.skinning_source
            or color.skinning_merged_layout != depth.skinning_merged_layout):
        return False
    return all(any(all(clause in row for clause in required)
                   for required in color.conditions or [[]])
               for row in depth.conditions or [[]])


def pair_output_passes(draws, passes):
    """Keep the color bindings and the ordered sources of both executions."""
    colors = {}
    depths = []
    for index, (scope, kind) in passes.items():
        draw = draws[index]
        if (draw.count is None or not draw.ib_file or not draw.position_file
                or any(draw.animation_conditions) or draw.animation_bindings):
            continue
        key = (scope, draw.ib_file, draw.index_size, draw.start, draw.count, draw.base,
               draw.position_file, draw.position_stride, draw.position_bias)
        if kind == "color":
            colors.setdefault(key, []).append(index)
        else:
            depths.append((key, index))

    merged = {}
    hidden = set()
    for key, index in depths:
        matches = [i for i in colors.get(key, ()) if _covers(draws[i], draws[index])]
        if len(matches) == 1:
            owner = matches[0]
            merged.setdefault(owner, [owner]).append(index)
            hidden.add(index)
    for owner, indices in merged.items():
        draws[owner].sources = [
            source if i == owner else {**source, "conditions": draws[i].conditions}
            for i in sorted(indices) for source in draws[i].sources]
    return [draw for i, draw in enumerate(draws) if i not in hidden]
