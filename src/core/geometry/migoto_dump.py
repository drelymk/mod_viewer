"""Bounded, format-tolerant readers for 3DMigoto text dumps.

3DMigoto dump headers have changed slightly between tools and game forks.  The
semantic names and the values themselves are the stable contract, so this
parser keys off those declarations instead of a hard-coded vertex stride.
"""

from dataclasses import dataclass
import math
import os
import re
import struct

from .transport import canonicalize_uvs


MAX_TEXT_FILE_BYTES = 512 * 1024 * 1024
MAX_VERTEX_COUNT = 5_000_000
MAX_INDEX_COUNT = 15_000_000
MAX_LINE_LENGTH = 16_384
MAX_SEMANTIC_VALUES = 8
MAX_SEMANTICS = 128


class MigotoDumpError(ValueError):
    """A malformed, unsupported, or unsafe text dump."""


@dataclass(frozen=True, slots=True)
class DumpSemantic:
    name: str
    index: int
    offset: int | None = None
    format: str | None = None


@dataclass(frozen=True, slots=True)
class DumpVertexLayout:
    stride: int
    vertex_count: int
    semantics: tuple[DumpSemantic, ...]


@dataclass(frozen=True, slots=True)
class ParsedVertexDump:
    layout: DumpVertexLayout
    positions: bytes | None
    normals: bytes | None
    uvs: bytes | None
    blend_data: bytes | None = None


@dataclass(frozen=True, slots=True)
class ParsedIndexDump:
    indices: tuple[int, ...]
    first_index: int
    index_count: int | None
    index_format: str | None
    topology: str | None

    def __iter__(self):
        return iter(self.indices)

    def __len__(self):
        return len(self.indices)

    def __getitem__(self, item):
        return self.indices[item]


_SEMANTIC_RE = re.compile(
    r"\b(POSITION|NORMAL|TEXCOORD|BLENDWEIGHTS?|BLENDINDICES)(\d*)\b", re.I)
_INDEX_RE = re.compile(r"(?:vb\d+\s*\[\s*(\d+)\s*\]|vertex\s*(\d+)|"
                       r"\b(?:v|vertex)\s*[:=]?\s*(\d+))", re.I)
_NUMBER_RE = re.compile(
    r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?|"
    r"[-+]?(?:nan|inf(?:inity)?)", re.I)
_HEADER_INT = re.compile(
    r"^\s*(stride|vertex\s*count|vertices|count)\s*[:=]\s*(\d+)\b",
    re.I)
_OFFSET_RE = re.compile(
    r"(?:aligned[_ ]byte[_ ]offset|byte[_ ]offset|offset)\s*[:=]\s*(\d+)",
    re.I)
_FORMAT_RE = re.compile(r"\bformat\s*[:=]\s*([A-Za-z0-9_]+)", re.I)
_ELEMENT_RE = re.compile(r"^element\[\d+\]\s*:\s*$", re.I)
_SEMANTIC_INDEX_RE = re.compile(r"^SemanticIndex\s*:\s*(\d+)\s*$", re.I)
_INDEX_HEADER_RE = re.compile(
    r"^\s*(byte\s+offset|first\s+index|index\s+count)\s*[:=]\s*(\d+)\b",
    re.I)
_TOPOLOGY_RE = re.compile(r"^\s*topology\s*[:=]\s*(\S+)", re.I)
_FORMAT_HEADER_RE = re.compile(r"^\s*format\s*[:=]\s*(\S+)", re.I)
# Canonical 3DMigoto rows (``vb0[12]+024 NORMAL: x, y, z`` and ``0 1 2``)
# take a single-match fast path; anything else uses the tolerant readers.
_CANONICAL_VERTEX_ROW_RE = re.compile(
    r"vb\d+\[(\d+)\]\+\d+ ([A-Za-z]+)(\d*): (.*)", re.A)
_CANONICAL_INDEX_ROW_RE = re.compile(r"\d+(?: \d+)*", re.A)
_DUMP_SEMANTICS = frozenset(
    ("POSITION", "NORMAL", "TEXCOORD", "BLENDWEIGHT", "BLENDWEIGHTS", "BLENDINDICES"))
_INDEX_ROW_PREFIX_RE = re.compile(
    r"^(?:\d+|index\s*\d+|ib\d*\s*\[\s*\d+\s*\]"
    r"(?:\s*\+\s*\d+)?)\s*$", re.I)


def _readable_path(path):
    if not isinstance(path, (str, os.PathLike)):
        raise MigotoDumpError("Dump path is invalid.")
    path = os.fspath(path)
    try:
        size = os.path.getsize(path)
    except OSError as error:
        raise MigotoDumpError(f"Dump is missing: {os.path.basename(path)}.") from error
    if size > MAX_TEXT_FILE_BYTES:
        raise MigotoDumpError("Dump exceeds the text-file safety limit.")
    return path


def _semantic_from_line(line):
    match = _SEMANTIC_RE.search(line)
    if not match:
        return None
    name = match.group(1).upper()
    index = int(match.group(2) or 0)
    return name, index


def _float_values(text):
    # A plain comma list parses directly. float() also accepts digit-group
    # underscores, which the tolerant reader splits, so those stay on it.
    if "_" not in text:
        try:
            values = [float(value) for value in text.split(",")]
        except ValueError:
            pass
        else:
            if not all(map(math.isfinite, values)):
                raise MigotoDumpError("Dump contains a non-finite vertex value.")
            return values
    values = []
    for value in _NUMBER_RE.findall(text):
        try:
            parsed = float(value)
        except ValueError:
            continue
        if not math.isfinite(parsed):
            raise MigotoDumpError("Dump contains a non-finite vertex value.")
        values.append(parsed)
    return values


def _vertex_index(line):
    match = _INDEX_RE.search(line)
    if not match:
        return None
    for value in match.groups():
        if value is not None:
            return int(value)
    return None


def _finish_layout_element(semantics, state):
    element = state.pop("element", None)
    if not element or not element.get("semantic"):
        return
    name, index = element["semantic"]
    index = element.get("index", index)
    if len(semantics) >= MAX_SEMANTICS and (name, index) not in semantics:
        raise MigotoDumpError("Dump semantic declaration exceeds the safety limit.")
    semantics[(name, index)] = DumpSemantic(
        name, index, element.get("offset"), element.get("format"))


def _layout_declaration(line, semantics, state):
    header = _HEADER_INT.match(line)
    if header:
        key, value = header.group(1).casefold(), int(header.group(2))
        if key == "stride":
            state["stride"] = value
        else:
            state["count"] = value
            if value > MAX_VERTEX_COUNT:
                raise MigotoDumpError("Dump vertex count exceeds the safety limit.")
        return
    if _ELEMENT_RE.match(line):
        _finish_layout_element(semantics, state)
        state["element"] = {}
        return
    if line.casefold() == "vertex-data:":
        _finish_layout_element(semantics, state)
        return
    if "element" in state:
        element = state["element"]
        if re.match(r"^SemanticName\s*:", line, re.I):
            element["semantic"] = _semantic_from_line(line)
        index_match = _SEMANTIC_INDEX_RE.match(line)
        offset_match = _OFFSET_RE.search(line)
        format_match = _FORMAT_RE.search(line)
        if index_match:
            element["index"] = int(index_match.group(1))
        if offset_match:
            element["offset"] = int(offset_match.group(1))
        if format_match:
            element["format"] = format_match.group(1)
        return
    semantic = _semantic_from_line(line)
    if not semantic:
        return
    name, index = semantic
    # A declaration is distinguished from a vertex row by the absence of a
    # concrete vertex index.  Compact declarations such as
    # `POSITION0: offset 0` are supported alongside element blocks.
    if _vertex_index(line) is not None:
        return
    offset_match = _OFFSET_RE.search(line)
    format_match = _FORMAT_RE.search(line)
    if len(semantics) >= MAX_SEMANTICS and (name, index) not in semantics:
        raise MigotoDumpError("Dump semantic declaration exceeds the safety limit.")
    semantics[(name, index)] = DumpSemantic(
        name, index,
        int(offset_match.group(1)) if offset_match else None,
        format_match.group(1) if format_match else None)


def parse_vertex_dump(path, *, max_vertices=MAX_VERTEX_COUNT, include_skinning=False,
                      skinning_only=False):
    """Stream one text VB dump and return canonical XYZ/UV byte arrays.

    ``skinning_only`` implies ``include_skinning`` and skips the position,
    normal and UV rows; those fields of the result are then ``None``.
    """
    include_skinning = include_skinning or skinning_only
    path = _readable_path(path)
    max_vertices = min(int(max_vertices), MAX_VERTEX_COUNT)
    state = {"stride": 0, "count": None}
    declarations = {}
    values = {"POSITION": {}, "NORMAL": {}, "TEXCOORD": {}}
    if include_skinning:
        values.update(BLENDWEIGHTS={}, BLENDWEIGHT={}, BLENDINDICES={})
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as stream:
            for line_number, raw_line in enumerate(stream, 1):
                if len(raw_line) > MAX_LINE_LENGTH:
                    raise MigotoDumpError(
                        f"Dump line {line_number} exceeds the safety limit.")
                line = raw_line.strip()
                if not line or line.startswith(("#", ";", "//")):
                    continue
                canonical = _CANONICAL_VERTEX_ROW_RE.fullmatch(line)
                if canonical:
                    vertex = int(canonical.group(1))
                    name = canonical.group(2).upper()
                    semantic = ((name, int(canonical.group(3) or 0))
                                if name in _DUMP_SEMANTICS else None)
                else:
                    vertex = _vertex_index(line)
                    if vertex is None:
                        _layout_declaration(line, declarations, state)
                        continue
                    semantic = _semantic_from_line(line)
                if "element" in state:
                    _finish_layout_element(declarations, state)
                if not semantic:
                    continue
                name, index = semantic
                if name not in values or index != 0:
                    continue
                if skinning_only and not name.startswith("BLEND"):
                    continue
                if canonical:
                    text = canonical.group(4)
                else:
                    text = line.split(":", 1)[1] if ":" in line else line
                parsed = _float_values(text)
                needed = 1 if name.startswith("BLEND") else 2 if name == "TEXCOORD" else 3
                if len(parsed) < needed:
                    raise MigotoDumpError(
                        f"Dump line {line_number} has an incomplete {name} value.")
                if vertex < 0 or vertex >= max_vertices:
                    raise MigotoDumpError("Dump vertex count exceeds the safety limit.")
                if len(values[name]) >= max_vertices and vertex not in values[name]:
                    raise MigotoDumpError("Dump vertex count exceeds the safety limit.")
                values[name][vertex] = tuple(parsed if name.startswith("BLEND") else parsed[:needed])
    except OSError as error:
        raise MigotoDumpError(f"Could not read dump: {error}") from error

    _finish_layout_element(declarations, state)
    declared_count = state["count"]
    highest = max((index for group in values.values() for index in group), default=-1)
    vertex_count = declared_count or highest + 1
    if vertex_count <= 0 or vertex_count > max_vertices:
        raise MigotoDumpError("Dump contains no usable vertices.")
    if state["count"] is not None and highest >= vertex_count:
        raise MigotoDumpError("Dump contains a vertex outside its declared range.")
    positions = values["POSITION"]
    if not skinning_only and (len(positions) < vertex_count
                              or any(i not in positions for i in range(vertex_count))):
        raise MigotoDumpError("Dump is missing POSITION0 values.")

    def pack(name, width):
        source = values[name]
        if not source or any(i not in source for i in range(vertex_count)):
            return None
        result = bytearray(vertex_count * width * 4)
        for index in range(vertex_count):
            struct.pack_into(f"<{width}f", result, index * width * 4,
                             *source[index])
        packed = bytes(result)
        return canonicalize_uvs(packed) if name == "TEXCOORD" else packed

    semantic_items = tuple(declarations.values())
    layout = DumpVertexLayout(
        int(state["stride"] or 0), vertex_count, semantic_items)
    blend = None
    if include_skinning and values["BLENDINDICES"]:
        ids = values["BLENDINDICES"]
        weights = values["BLENDWEIGHTS"] or values["BLENDWEIGHT"]
        blend = bytearray(vertex_count * 32)
        rigid = next((semantic for semantic in semantic_items if semantic.name == "BLENDINDICES" and semantic.index == 0), None)
        rigid_layout = (rigid is not None and (rigid.format or "").removeprefix("DXGI_FORMAT_") == "R32_UINT"
                        and not any(semantic.name in ("BLENDWEIGHT", "BLENDWEIGHTS") for semantic in semantic_items))
        for vertex in range(vertex_count):
            indices = ids.get(vertex, ())
            amounts = weights.get(vertex, ())
            if not amounts and len(indices) == 1 and rigid_layout:
                amounts = (1.0,)
            if (not 1 <= len(indices) <= 4 or len(amounts) != len(indices)
                    or any(v != int(v) or not 0 <= v < 2 ** 32 for v in indices)
                    or any(not 0 <= v <= 1 for v in amounts)):
                raise MigotoDumpError("Dump contains an incomplete or invalid skin-weight record.")
            struct.pack_into("<4f4I", blend, vertex * 32,
                             *amounts, *([0] * (4 - len(amounts))),
                             *(int(v) for v in indices), *([0] * (4 - len(indices))))
        blend = bytes(blend)
    return ParsedVertexDump(layout, pack("POSITION", 3),
                             pack("NORMAL", 3), pack("TEXCOORD", 2), blend)


def _index_row_values(line):
    if ":" in line:
        prefix, values = line.split(":", 1)
        return values if _INDEX_ROW_PREFIX_RE.match(prefix) else None
    if "=" in line:
        prefix, values = line.split("=", 1)
        return values if _INDEX_ROW_PREFIX_RE.match(prefix) else None
    marker = re.match(
        r"^\s*ib\d*\s*\[\s*\d+\s*\]\s*\+\s*\d+\s+(.*)$",
        line, re.I)
    if marker:
        return marker.group(1)
    if re.fullmatch(r"\s*[-+]?\d+(?:\s+[-+]?\d+)*\s*", line):
        return line
    return None


def parse_index_dump(path, *, vertex_count=None, max_indices=MAX_INDEX_COUNT):
    """Stream a text IB dump, keeping complete valid triangles only."""
    path = _readable_path(path)
    values = []
    topology = None
    first_index = 0
    declared_count = None
    index_format = None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as stream:
            for line_number, raw_line in enumerate(stream, 1):
                if len(raw_line) > MAX_LINE_LENGTH:
                    raise MigotoDumpError(
                        f"Index dump line {line_number} exceeds the safety limit.")
                line = raw_line.strip()
                if not line or line.startswith(("#", ";", "//")):
                    continue
                if _CANONICAL_INDEX_ROW_RE.fullmatch(line):
                    # Unsigned rows: no header matches a leading digit.
                    values.extend(map(int, line.split()))
                    if len(values) > max_indices:
                        raise MigotoDumpError("Index count exceeds the safety limit.")
                    continue
                topology_match = _TOPOLOGY_RE.match(line)
                if topology_match:
                    topology = re.sub(
                        r"[\s_-]", "", topology_match.group(1).casefold())
                    continue
                header_match = _INDEX_HEADER_RE.match(line)
                if header_match:
                    key = re.sub(r"\s+", " ", header_match.group(1).casefold())
                    value = int(header_match.group(2))
                    if key == "byte offset":
                        continue
                    if key == "first index":
                        first_index = value
                    else:
                        declared_count = value
                        if value > max_indices:
                            raise MigotoDumpError(
                                "Index count exceeds the safety limit.")
                    continue
                format_match = _FORMAT_HEADER_RE.match(line)
                if format_match:
                    index_format = format_match.group(1).upper()
                    continue
                row = _index_row_values(line)
                if row is None:
                    continue
                numbers = re.findall(r"[-+]?\d+", row)
                for raw_value in numbers:
                    value = int(raw_value)
                    if value < 0:
                        raise MigotoDumpError("Index dump contains a negative index.")
                    values.append(value)
                    if len(values) > max_indices:
                        raise MigotoDumpError("Index count exceeds the safety limit.")
    except OSError as error:
        raise MigotoDumpError(f"Could not read index dump: {error}") from error
    if topology and topology not in {"trianglelist", "triangles"}:
        raise MigotoDumpError("Index dump is not triangle-list topology.")
    usable = len(values) - (len(values) % 3)
    values = values[:usable]
    valid = []
    for start in range(0, len(values), 3):
        triangle = values[start:start + 3]
        if vertex_count is not None and any(index >= vertex_count for index in triangle):
            continue
        valid.extend(triangle)
    if declared_count is not None and declared_count < len(valid):
        valid = valid[:declared_count - declared_count % 3]
    if not valid:
        raise MigotoDumpError("Index dump contains no complete valid triangles.")
    return ParsedIndexDump(
        tuple(valid), first_index,
        declared_count if declared_count is not None else len(valid),
        index_format, topology)


def pack_indices(indices):
    values = tuple(int(value) for value in indices)
    if len(values) % 3 or any(value < 0 for value in values):
        raise MigotoDumpError("Canonical indices must contain complete triangles.")
    return struct.pack(f"<{len(values)}I", *values)


# Short aliases keep the transport layer convenient for format adapters and
# preserve the vocabulary used by existing 3DMigoto tooling.
parse_vb_dump = parse_vertex_dump
parse_ib_dump = parse_index_dump


__all__ = [
    "DumpSemantic", "DumpVertexLayout", "MigotoDumpError",
    "ParsedIndexDump", "ParsedVertexDump", "pack_indices", "parse_index_dump",
    "parse_ib_dump", "parse_vb_dump", "parse_vertex_dump",
]
