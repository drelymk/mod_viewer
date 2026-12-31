"""Command blocks, key bindings and compiled expressions for the frame simulator.

Parsing follows 3DMigoto/XXMI's command-list rules where they decide which
commands exist at all:

- ``if``/``elif``/``else if``/``else``/``endif`` nest; a stray ``else``,
  ``elif`` or ``endif`` is ignored, and an ``if`` whose ``endif`` never comes
  is dropped together with everything it encloses (the outermost open one).
- Ordinary commands run in the pre phase unless prefixed with ``pre``/``post``;
  an unprefixed ``run = CommandList...`` takes part in both phases and an
  explicitly phased call runs both target phases (``command_phases``).
- A condition or assignment that reads an undeclared plain variable does not
  parse: such an ``if`` runs every branch body, such an assignment is skipped,
  and such a key condition leaves the key unconditional.
- Key value lists split like ``KeyOverrideCycleParam::next`` and read numbers
  like ``sscanf("%f")``; an exhausted list repeats its last entry.
"""

import math
import re
import struct
from dataclasses import dataclass, field

from .. import condition as C
from ..command_phases import parse_command_line, run_target_phases


class _Unknown:
    __slots__ = ()

    def __repr__(self):
        return "?"


UNKNOWN = _Unknown()
MISSING = object()

_ASSIGN = re.compile(r"(?:local\s+)?\$([\w\\]+)\s*=\s*(.+)$", re.I)
_LOCAL = re.compile(r"local\s+\$(\w+)\s*$", re.I)
_RUN = re.compile(r"run\s*=\s*(.+?)\s*$", re.I)
_STORE = re.compile(r"store\s*=\s*\$([\w\\]+)", re.I)
_PARAM = re.compile(r"([xyzw]\d*)\s*=\s*(.+)$", re.I)
_CONST = re.compile(r"(?:global\s+)?(?:persist\s+)?\$(\w+)(?:\s*=\s*(.+))?$", re.I)
_GLOBAL = re.compile(r"global\s+(?:persist\s+)?\$(\w+)(?:\s*=\s*(.+))?$", re.I)
_LOCAL_DECL = re.compile(r"(?:(?:pre|post)\s+)?local\s+\$(\w+)", re.I)
# Commands that draw, select geometry or bind a texture: their enclosing
# conditions are what makes a variable a draw variable.
_EFFECT = re.compile(r"(?:draw\w*|ib|vb\d+|this|handling|match_first_index|"
                     r"override_vertex_count|override_byte_stride|[pv]s-t\d+|"
                     r"resource[\w\\.]*)\s*=", re.I)
_ELIF = re.compile(r"(?:elif|else\s+if)\s+(.+)$", re.I)
_SSCANF = re.compile(r"\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)")
_FALSE_WORDS = ("0", "false", "no")

COMMAND_ROOTS = ("commandlist", "customshader", "textureoverride", "shaderoverride",
                 "shaderregex", "present", "constants")


def f32(value):
    """Round to the float32 3DMigoto stores; non-finite values are unknown."""
    if value is UNKNOWN or not math.isfinite(value):
        return UNKNOWN
    try:
        rounded = struct.unpack("f", struct.pack("f", value))[0]
    except OverflowError:
        return UNKNOWN
    return rounded if math.isfinite(rounded) else UNKNOWN


def format_value(value):
    """Shortest text that reads back as the same float32."""
    if float(value).is_integer():
        return str(int(value))
    for digits in range(1, 10):
        text = f"{value:.{digits}g}"
        if f32(float(text)) == value:
            return text
    return repr(value)


def sscanf_float(text):
    """``sscanf("%f")``: a leading number, or None for blank/non-numeric text."""
    match = _SSCANF.match(text or "")
    return float(match.group(1)) if match else None


def split_cycle(text):
    """``KeyOverrideCycleParam::next``: entries end at a comma or the end of the
    text, so a trailing comma adds no entry while ``1,,0`` keeps a blank one."""
    if not text:
        return []
    return [part.strip(" ") for part in text.removesuffix(",").split(",")]


# -- expressions ---------------------------------------------------------------

def _binary(fn, zero_guard=False):
    def op(left, right):
        def run(st):
            a, b = left(st), right(st)
            if a is UNKNOWN or b is UNKNOWN or (zero_guard and b == 0):
                return UNKNOWN
            return fn(a, b)
        return run
    return op


_OPS = {
    "==": _binary(lambda a, b: float(a == b)), "===": _binary(lambda a, b: float(a == b)),
    "!=": _binary(lambda a, b: float(a != b)), "!==": _binary(lambda a, b: float(a != b)),
    "<": _binary(lambda a, b: float(a < b)), ">": _binary(lambda a, b: float(a > b)),
    "<=": _binary(lambda a, b: float(a <= b)), ">=": _binary(lambda a, b: float(a >= b)),
    "+": _binary(lambda a, b: a + b), "-": _binary(lambda a, b: a - b),
    "*": _binary(lambda a, b: a * b),
    "/": _binary(lambda a, b: a / b, True),
    "//": _binary(lambda a, b: float(math.floor(a / b)), True),
    "%": _binary(math.fmod, True),
}


def _operand(node, reads):
    text, negative = node.text, False
    if text.startswith("-"):
        text, negative = text[1:], True
    if text.startswith("$"):
        name = text[1:].casefold()
    else:
        try:
            value = float(int(text, 16)) if text.lower().startswith("0x") else float(text)
        except ValueError:
            name = "@" + text.casefold()     # ini parameter or runtime word (time, ...)
        else:
            value = -value if negative else value
            value = f32(value)
            return lambda st: value
    reads.add(name)
    if negative:
        return lambda st: (UNKNOWN if (v := st.get(name, UNKNOWN)) is UNKNOWN else -v)
    return lambda st: st.get(name, UNKNOWN)


def _compile(node, reads):
    if isinstance(node, C.Paren):
        return _compile(node.inner, reads)
    if isinstance(node, C.Operand):
        return _operand(node, reads)
    if isinstance(node, C.Not):
        inner = _compile(node.operand, reads)
        return lambda st: (UNKNOWN if (v := inner(st)) is UNKNOWN else float(v == 0))
    if isinstance(node, (C.And, C.Or)):
        parts = [_compile(part, reads) for part in node.parts]
        decisive = (lambda v: v == 0) if isinstance(node, C.And) else (lambda v: v != 0)
        result = 0.0 if isinstance(node, C.And) else 1.0

        def junction(st):
            unknown = False
            for part in parts:
                v = part(st)
                if v is UNKNOWN:
                    unknown = True
                elif decisive(v):
                    return result
            return UNKNOWN if unknown else 1.0 - result
        return junction
    return _OPS[node.op](_compile(node.left, reads), _compile(node.right, reads))


@dataclass(frozen=True, slots=True)
class Expression:
    """A compiled expression; ``valid`` is False when 3DMigoto would not parse it."""

    valid: bool
    evaluate: object
    reads: frozenset


_INVALID = Expression(False, None, frozenset())
SLOT_FORMAT = re.compile(r"\bps-t(\d+)\s*->\s*format\b", re.I)
DISTANCE = re.compile(
    r"(?<![\w$])([vphdgc]s)-t(\d+)\s*->\s*hammingdistance\(\s*(filter\w+)\s*\)", re.I)


def distance_operand(match):
    stage, slot, target = match.groups()
    return f"distance_{stage}_{slot}_{target}".casefold()


def runtime_expression(text):
    """Keep resource reads unknown in frames without GPU evidence."""
    return DISTANCE.sub(distance_operand, SLOT_FORMAT.sub(r"format_t\1", text.lower()))


def compile_expression(text, declared):
    try:
        node = C.parse(runtime_expression(text))
    except C.ConditionError:
        return _INVALID
    if node is None:
        return _INVALID
    return compile_node(node, declared)


def compile_node(node, declared=None):
    """Compile a parsed condition, optionally checking declared globals."""
    reads = set()
    evaluate = _compile(node, reads)
    undeclared = declared is not None and any(
        not name.startswith(("\\", "@")) and name not in declared for name in reads)
    return Expression(not undeclared, evaluate, frozenset(reads))


# -- command blocks ------------------------------------------------------------

def declared_variables(sections):
    """Plain variables 3DMigoto knows: [Constants] globals and every ``local``."""
    declared = set()
    for name, lines in sections.items():
        constants = name.casefold() == "constants"
        for raw in lines:
            text = str(raw).strip()
            match = _CONST.fullmatch(text) if constants else None
            if match:
                declared.add(match.group(1).casefold())
            match = _LOCAL_DECL.match(text)
            if match:
                declared.add(match.group(1).casefold())
    return declared


def global_initial_values(sections):
    """``{var: literal text}`` for [Constants] globals (no initializer reads 0)."""
    out = {}
    for name, lines in sections.items():
        if name.casefold() != "constants":
            continue
        for raw in lines:
            match = _GLOBAL.fullmatch(str(raw).strip())
            if match:
                out[match.group(1).casefold()] = (match.group(2) or "0").strip()
    return out


def parse_block(lines, section):
    """Parse one command section into nested if/set/run nodes (dicts)."""
    root, ifs = [], []
    stack = [root]
    constants = section == "constants"
    for raw in lines:
        command = parse_command_line(str(raw))
        line, phase = command.text, command.phase
        if not line:
            continue
        low = line.casefold()
        if constants:
            match = _CONST.fullmatch(line)
            if match:
                line = f"${match.group(1)} = {match.group(2) if match.group(2) is not None else '0'}"
                low = line.casefold()
        if low.startswith("if ") or low.startswith("if\t"):
            node = {"t": "if", "br": [[line[2:].strip(), []]]}
            stack[-1].append(node)
            ifs.append(node)
            stack.append(node["br"][0][1])
            continue
        match = _ELIF.fullmatch(line)
        if match or low == "else":
            if ifs:
                stack.pop()
                ifs[-1]["br"].append([match.group(1) if match else None, []])
                stack.append(ifs[-1]["br"][-1][1])
            continue
        if low == "endif":
            if ifs:
                stack.pop()
                ifs.pop()
            continue
        match = _RUN.fullmatch(line)
        if match:
            target = match.group(1).casefold()
            calls = {p: run_target_phases(command, target, p) if command.runs_in(p) else ()
                     for p in ("pre", "post")}
            stack[-1].append({"t": "run", "target": target, "calls": calls})
            continue
        match = _LOCAL.fullmatch(line)
        if match:
            stack[-1].append({"t": "set", "var": match.group(1).casefold(), "expr": "0",
                              "phase": phase or "pre"})
            continue
        match = _ASSIGN.fullmatch(line)
        if match:
            stack[-1].append({"t": "set", "var": match.group(1).casefold(),
                              "expr": match.group(2), "phase": phase or "pre"})
            continue
        match = _STORE.match(line)
        if match:
            stack[-1].append({"t": "set", "var": match.group(1).casefold(), "expr": None,
                              "phase": phase or "pre"})
            continue
        match = _PARAM.fullmatch(line)
        if match:
            stack[-1].append({"t": "set", "var": "@" + match.group(1).casefold(),
                              "expr": match.group(2), "phase": phase or "pre"})
            continue
        if _EFFECT.match(line):
            # Draws and bindings change no variable; kept only to find draw gates.
            stack[-1].append({"t": "effect", "phase": phase or "pre"})
    if ifs:
        # With an open branch, the last top-level node is its outermost if.
        root.pop()
    return root


# -- keys ----------------------------------------------------------------------

@dataclass(slots=True)
class KeySpec:
    section: str
    key: str = ""
    back: str = ""
    type: str = "activate"
    vars: dict = field(default_factory=dict)      # casefolded var -> raw list text
    spelling: dict = field(default_factory=dict)  # casefolded var -> authored name
    condition: str = ""
    run: str = ""
    wrap: bool = True
    smart: bool = True

    @property
    def slot(self):
        return "#cycle:" + self.section.casefold()


def parse_key(section, lines):
    spec = KeySpec(section)
    for raw in lines:
        lhs, sep, value = str(raw).partition("=")
        if not sep:
            continue
        lhs, value = lhs.strip(), value.strip()
        low = lhs.casefold()
        if low in ("key", "back"):
            if not getattr(spec, low):
                setattr(spec, low, value)
        elif low == "type":
            spec.type = value.casefold()
        elif low in ("condition", "run"):
            setattr(spec, low, value)
        elif low in ("wrap", "smart"):
            setattr(spec, low, value.casefold() not in _FALSE_WORDS)
        elif lhs.startswith("$"):
            name = lhs[1:].strip()
            spec.vars[name.casefold()] = value
            spec.spelling[name.casefold()] = name
    return spec


@dataclass(frozen=True, slots=True)
class Preset:
    values: tuple         # ((var, float32 value), ...) for entries that parse
    condition: str
    run: str


def presets(spec):
    """One preset per cycle position (``activate`` and others have one)."""
    lists = {var: split_cycle(text) for var, text in spec.vars.items()}
    conditions, runs = split_cycle(spec.condition), split_cycle(spec.run)

    def pick(seq, index):
        return seq[min(index, len(seq) - 1)] if seq else ""

    if spec.type != "cycle":
        count, first_only = 1, True
    else:
        count = max([len(v) for v in lists.values()] + [len(conditions), len(runs), 0])
        first_only = False
    out = []
    for index in range(count):
        values = []
        for var, entries in lists.items():
            parsed = sscanf_float(pick(entries, index))
            value = UNKNOWN if parsed is None else f32(parsed)
            if value is not UNKNOWN:
                values.append((var, value))
        out.append(Preset(tuple(values),
                          spec.condition if first_only else pick(conditions, index),
                          spec.run if first_only else pick(runs, index)))
    return out
