"""Infer bounded preview inputs from XXMI constant-buffer filter markers."""

import re

from .. import condition as C
from .program import COMMAND_ROOTS, UNKNOWN, f32, parse_block, sscanf_float

_NUMBER = r"-?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?"
_SLOT = re.compile(r"[vphdgc]s-cb\d+", re.I)
_FIELD = re.compile(r"(hash|filter_index|match_priority)\s*=\s*(.+)", re.I)


def _comparisons(expression):
    """Yield complete slot/literal comparisons from a condition tree."""
    try:
        root = C.parse(expression)
    except C.ConditionError:
        return

    def unwrap(node):
        while isinstance(node, C.Paren):
            node = node.inner
        return node

    def visit(node):
        node = unwrap(node)
        if isinstance(node, C.Cmp) and node.op in ("==", "!=", "===", "!=="):
            left, right = unwrap(node.left), unwrap(node.right)
            if isinstance(left, C.Operand) and isinstance(right, C.Operand):
                for slot, number in ((left.text, right.text), (right.text, left.text)):
                    if _SLOT.fullmatch(slot) and re.fullmatch(_NUMBER, number, re.I):
                        yield slot.casefold(), f32(sscanf_float(number))
        elif isinstance(node, (C.And, C.Or)):
            for part in node.parts:
                yield from visit(part)
        elif isinstance(node, C.Not):
            yield from visit(node.operand)

    yield from visit(root)


def _conditions(sections, roots):
    """Visit conditions in reachable command lists and key actions."""
    lookup = {name.casefold(): lines for name, lines in sections.items()
              if name.casefold().startswith((*COMMAND_ROOTS, "key"))}
    todo = list(lookup) if roots is None else list(roots)
    seen = set()
    while todo:
        name = todo.pop().casefold()
        if name in seen or name not in lookup:
            continue
        seen.add(name)
        lines = lookup[name]
        if name.startswith("key"):
            for raw in lines:
                match = re.fullmatch(r"condition\s*=\s*(.+)", str(raw).strip(), re.I)
                if match:
                    yield match[1]

        def visit(nodes):
            for node in nodes:
                if node["t"] == "if":
                    for condition, body in node["br"]:
                        if condition:
                            yield condition
                        yield from visit(body)
                elif node["t"] == "run":
                    todo.append(node["target"])

        yield from visit(parse_block(lines, name))


def cb_filter_inputs(sections, roots=None):
    """Preview unique metadata-only hash markers used in slot comparisons.

    XXMI reads the matching override's filter index from the bound resource.
    Native buffers are unavailable to the viewer. A unique declared marker
    supplies a preview value for a slot that explicitly compares against it.
    Ambiguous hashes, indices and executable overrides remain unresolved.
    """
    markers, hashes = {}, {}
    for name, lines in sections.items():
        if not name.casefold().startswith("textureoverride"):
            continue
        fields = {}
        metadata_only = True
        for raw in lines:
            match = _FIELD.fullmatch(str(raw).strip())
            if not match or match[1].casefold() in fields:
                metadata_only = False
                continue
            fields[match[1].casefold()] = match[2].strip().casefold()
        # Count every hash declaration, including ones with commands or
        # additional match constraints, when checking for ambiguity.
        hash_values = [m[1].casefold() for raw in lines
                       if (m := re.fullmatch(r"hash\s*=\s*([0-9a-f]{8})", str(raw).strip(), re.I))]
        for value in hash_values:
            hashes[value] = hashes.get(value, 0) + 1
        if (metadata_only and len(hash_values) == 1 and "filter_index" in fields
                and re.fullmatch(_NUMBER, fields["filter_index"], re.I)):
            value = f32(sscanf_float(fields["filter_index"]))
            if value is not UNKNOWN and value != 0:
                markers.setdefault(value, []).append(hash_values[0])

    if not markers:
        return {}
    candidates = {}
    for condition in _conditions(sections, roots):
        for slot, value in _comparisons(condition):
            if value in markers:
                candidates.setdefault(slot, set()).add(value)
    return {"@" + slot: value for slot, values in candidates.items() if len(values) == 1
            for value in values if len(markers[value]) == 1 and hashes[markers[value][0]] == 1}
