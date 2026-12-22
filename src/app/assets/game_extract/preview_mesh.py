"""Read the bounded Unreal preview buffer. Spans are contiguous in protocol order."""

import math
import struct

from .native import MAX_INFLUENCES, MAX_MESH_BYTES, MAX_UV_VALUES

# Match the direct preview writer independently of the UEFormat reader.
MAX_VERTICES = 500_000
MAX_INDICES = 3_000_000


def _require(valid):
    if not valid:
        raise ValueError("Invalid native preview mesh.")


def _count(value, limit, minimum=1):
    _require(type(value) is int and minimum <= value <= limit)
    return value


def _name(value):
    _require(isinstance(value, str) and 0 < len(value) <= 1024 and "\x00" not in value)
    return value


def _finite(row):
    _require(all(map(math.isfinite, row)))


def decode(package, descriptor, data):
    """Return the native mesh fields plus the selected source level of detail."""
    _require(isinstance(descriptor, dict) and len(data) <= MAX_MESH_BYTES)
    _count(descriptor.get("version"), 1)
    _require(_name(descriptor.get("package")).casefold() == package.casefold())
    name = _name(descriptor.get("name"))
    level = _count(descriptor.get("level"), 0xffffffff, 0)
    vertices = _count(descriptor.get("vertices"), MAX_VERTICES)
    channels = _count(descriptor.get("channels"), 16)
    _require(vertices * channels <= MAX_UV_VALUES)
    index_count = _count(descriptor.get("indices"), MAX_INDICES)
    section_count = _count(descriptor.get("sections"), 4096)
    names = descriptor.get("bones")
    _require(isinstance(names, list) and 0 < len(names) <= 4096)
    influence_count = _count(descriptor.get("influences"), vertices * MAX_INFLUENCES)
    targets = descriptor.get("morphs")
    _require(isinstance(targets, list) and len(targets) <= 256)
    buffer = memoryview(data)
    offset = 0

    def span(fmt, count):
        nonlocal offset
        layout = struct.Struct("<" + fmt)
        start = offset
        offset += layout.size * count
        _require(offset <= len(buffer))
        return layout.iter_unpack(buffer[start:offset])

    positions, normals, uv = [], [], [[]]
    for row in span("8f", vertices):
        _finite(row)
        positions.append(row[:3])
        normals.append(row[3:6])
        uv[0].append(row[6:])
    for _ in range(channels - 1):
        channel = list(span("2f", vertices))
        for pair in channel:
            _finite(pair)
        uv.append(channel)
    indices = [index for index, in span("I", index_count)]
    _require(max(indices) < vertices)
    sections = list(span("ii", section_count))
    end = 0
    for first, count in sorted(sections):
        _require(first == end and count > 0 and count % 3 == 0)
        end += count
    _require(end == index_count)

    bones = []
    for i, (parent, *values) in enumerate(span("i10f", len(names))):
        _require(parent == -1 if i == 0 else 0 <= parent < i)
        _finite(values)
        bones.append(dict(name=_name(names[i]), parent=parent, translation=values[:3],
                          rotation=values[3:7], scale=values[7:]))
    weights = [[] for _ in range(vertices)]
    counts = bytearray(vertices)
    for bone, vertex, weight in span("HIf", influence_count):
        _require(bone < len(bones) and vertex < vertices and 0 <= weight <= 1)
        counts[vertex] += 1
        _require(counts[vertex] <= MAX_INFLUENCES)
        quantized = round(weight * 255)
        if quantized:
            weights[vertex].append((bone, quantized))

    morphs = {}
    total = 0
    for target in targets:
        _require(isinstance(target, dict))
        label = _name(target.get("name"))
        count = _count(target.get("count"), vertices)
        total += count
        _require(label not in morphs and total <= MAX_VERTICES * MAX_INFLUENCES)
        rows = []
        seen = set()
        for row in span("6fI", count):
            vertex = row[-1]
            _require(vertex < vertices and vertex not in seen and all(abs(v) <= 1e6 for v in row[:6]))
            seen.add(vertex)
            rows.append(row)
        morphs[label] = rows
    _require(offset == len(buffer))
    return dict(name=name, package=package, level=level, positions=positions, normals=normals, uv=uv,
                indices=indices, sections=sections, bones=bones, weights=weights, morphs=morphs)
