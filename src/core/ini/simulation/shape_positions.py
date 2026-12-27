"""Rest-position provenance for WWMI's external shape-key dispatch."""

import re


APPLIER = r"customshader\wwmiv1\shapekeyapplier"
_BIND = re.compile(r"(cs-[tu]6)\s*=\s*(.*)")
_RESOURCE = re.compile(r"(?:(ref(?:erence)?|copy)\s+)?(resource\S+)")


class ShapePositions:
    """Follow bindings in the draw scanner's call, phase and branch order."""

    def __init__(self, copies):
        self.copies = copies
        self.state = {}

    def enter(self, frame):
        frame["shape_entry"] = self.state.copy()
        frame["shape_exits"] = []

    def branch(self, frame):
        if frame["live"]:
            frame["shape_exits"].append(self.state)
        self.state = frame["shape_entry"].copy()

    def close(self, frame, fallthrough):
        exits = frame["shape_exits"]
        if frame["live"]:
            exits.append(self.state)
        if fallthrough:
            exits.append(frame["shape_entry"])
        if exits:
            self.state = {key: value for key, value in exits[0].items()
                          if all(other.get(key) == value for other in exits[1:])}

    def command(self, line):
        binding = _BIND.fullmatch(line)
        if binding:
            slot, rhs = binding.groups()
            resource = _RESOURCE.fullmatch(rhs)
            # A copied UAV is scratch storage, not a write to its source.
            if resource and not (slot == "cs-u6" and resource[1] == "copy"):
                self.state[slot] = resource[2]
            else:
                self.state.pop(slot, None)
        elif line.startswith("resource") and "=" in line:
            name, rhs = map(str.strip, line.split("=", 1))
            source = _RESOURCE.fullmatch(rhs)
            base = source and self.state.get(source[2])
            self.state.pop(name, None)
            if base:
                self.copies.setdefault(name, set()).add(base)

    def dispatch(self, shader):
        # The framework reads float3 positions, adds sparse deltas in place
        # by vertex ID, then unbinds u6. Only the rest stream is needed here.
        output = self.state.pop("cs-u6", None)
        if output:
            self.state.pop(output, None)
            if shader == APPLIER and "cs-t6" in self.state:
                self.state[output] = self.state["cs-t6"]
        if shader != APPLIER:
            # An opaque shader may replace either binding.
            self.state.pop("cs-t6", None)
