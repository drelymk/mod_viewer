"""Project self-contained draw-section assignments onto their source controls."""

from collections import defaultdict
from itertools import product
from math import prod

from ..dnf import _MAX_DNF_GROUPS
from .program import UNKNOWN, format_value


def _assignments(nodes):
    for node in nodes:
        if node["t"] == "if":
            for _, branch in node["br"]:
                yield from _assignments(branch)
        elif node["t"] == "set":
            yield node


def _pure(nodes, target):
    for node in nodes:
        if node["t"] == "if":
            if not all(c is None or c.valid for c in node["cc"]):
                return False
            if not all(_pure(body, target) for _, body in node["br"]):
                return False
        elif (node["t"] != "set" or node["var"] != target
              or node["mode"] != "eval" or node["phase"] != "pre"):
            return False
    return True


def draw_flags(machine, base, gates, actions):
    """Only replay complete reset/write sequences preceding their consumers.

    Evaluate the original nested branches, including copies and self reads,
    with the same float32 interpreter as a key press. Unknown inputs or a
    second writer outside the sequence disqualify the entire projection.
    """
    domains = defaultdict(set)
    for presets in machine.presets.values():
        for preset in presets:
            for name, value in preset.values:
                domains[name].add(value)
    writers = defaultdict(list)
    for section, nodes in machine.blocks.items():
        if section != "constants":
            for node in _assignments(nodes):
                writers[node["var"]].append(node)
    for name in domains:
        if base.get(name, UNKNOWN) is not UNKNOWN:
            domains[name].add(base[name])
        for node in writers[name]:
            if node.get("mode") != "eval" or machine.expression(node["expr"]).reads:
                domains[name].clear()
                break
            value = node["fn"]({})
            if value is UNKNOWN:
                domains[name].clear()
                break
            domains[name].add(value)

    for name, spec in machine.keys.items():
        if spec.type == "activate" and spec.run and not spec.vars:
            target = spec.run.casefold()
            written = machine.key_writes(name)
            if len(written) < 2 or not written.issubset(domains):
                continue
            inputs = sorted(machine.section_reads(target, "pre") | machine.section_reads(target, "post"))
            if not inputs or not set(inputs).issubset(written):
                continue
            if not 0 < prod(len(domains[key]) for key in inputs) <= _MAX_DNF_GROUPS:
                continue
            # A command can leave columns untouched when another key has
            # moved them off the loop observed during discovery.
            rows = []
            for values in product(*(sorted(domains[key]) for key in inputs)):
                state = dict(zip(inputs, values))
                for phase in ("pre", "post"):
                    machine.run(target, state, phase)
                if any(state.get(key, UNKNOWN) is UNKNOWN for key in written):
                    break
                rows.append((dict(zip(inputs, map(format_value, values))),
                             {key: format_value(state[key]) for key in sorted(written)}))
            else:
                actions[name] = rows
    for section in machine.draw_sections:
        nodes = machine.blocks[section]
        # A root may wrap the program in a settled preview readiness check.
        for node in nodes:
            if node["t"] == "if" and len(node["br"]) == 1:
                test = node["cc"][0]
                if (test.valid and not test.reads.intersection(domains)
                        and test.evaluate(base) not in (UNKNOWN, 0)):
                    yield from _programs(machine, node["br"][0][1], gates, domains, writers)
        yield from _programs(machine, nodes, gates, domains, writers)


def _programs(machine, nodes, gates, domains, writers):
    for start, first in enumerate(nodes):
        if first["t"] != "set":
            continue
        target = first["var"]
        if target not in gates or target in domains or len(writers[target]) < 2:
            continue
        if writers[target][0] is not first or target in machine.reads(nodes[:start], "pre"):
            continue
        end = start
        while end < len(nodes) and _pure([nodes[end]], target):
            end += 1
        program = nodes[start:end]
        if len(list(_assignments(program))) != len(writers[target]):
            continue
        inputs = sorted(machine.reads(program, "pre") - {target})
        if not inputs or not all(domains.get(key) for key in inputs):
            continue
        if prod(len(domains[key]) for key in inputs) > _MAX_DNF_GROUPS:
            continue
        rows = []
        for values in product(*(sorted(domains[key]) for key in inputs)):
            state = dict(zip(inputs, values))
            machine.exec(program, state, "pre", 0)
            if state.get(target, UNKNOWN) is UNKNOWN:
                break
            rows.append((tuple(map(format_value, values)), format_value(state[target])))
        else:
            yield target, inputs, rows
