"""Bounded preview inputs for XXMI resource filter comparisons."""

import re

from ...textures.dhash import hamming
from .program import COMMAND_ROOTS, DISTANCE, distance_operand, parse_block, parse_key

_HASH = re.compile(r"match_dhash\s*=\s*(.*)", re.I)
_FORMAT = re.compile(r"\bps-t(\d+)\s*->\s*format\s*==\s*(\d+)\b", re.I)
_LIMIT = 16


def _expressions(nodes, guards=()):
    for node in nodes:
        if node["t"] == "set" and node["expr"]:
            yield node["expr"], guards
        elif node["t"] == "if":
            for condition, body in node["br"]:
                local = guards
                if condition:
                    local += tuple((f"@format_t{i}", float(v)) for i, v in _FORMAT.findall(condition))
                    yield condition, local
                yield from _expressions(body, local)


def _reads(name, lines):
    if name.startswith("key"):
        condition = parse_key(name, lines).condition
        if condition:
            yield condition, ()
    elif name.startswith(COMMAND_ROOTS):
        yield from _expressions(parse_block(lines, name))


def preview_inputs(sections):
    """Try one bound texture at a time. All comparisons on it share one hash."""
    hashes = {}
    slots = {}
    formats = {}
    for name, lines in sections.items():
        if name.casefold().startswith("filter"):
            values = [m[1] for line in lines if (m := _HASH.fullmatch(line.strip()))]
            if len(values) == 1 and re.fullmatch(r"(?:0x)?[0-9a-f]{1,16}", values[0], re.I):
                hashes[name.casefold()] = int(values[0], 16)
        if not any("hammingdistance" in line.lower() for line in lines):
            continue
        for line, guards in _reads(name.casefold(), lines):
            for match in DISTANCE.finditer(line):
                slot = match[1].lower(), match[2]
                slots.setdefault(slot, {})["@" + distance_operand(match)] = match[3].casefold()
                formats.setdefault(slot, set()).add(guards)
                if sum(map(len, slots.values())) > _LIMIT or len(formats[slot]) > _LIMIT:
                    return
    candidates = []
    for (stage, index), refs in slots.items():
        for value in sorted({hashes[target] for target in refs.values() if target in hashes}):
            inputs = {key: float(hamming(value, hashes[target]))
                      for key, target in refs.items() if target in hashes}
            for guard in sorted(formats[stage, index]):
                candidates.append(inputs | dict(guard))
                if len(candidates) > _LIMIT:
                    return
    yield from candidates
