"""Pair streamless index-buffer draws with an INI's vertex stream sets.

ZZMI-style exports bind Position (with Blend) and Texcoord in TextureOverrides
keyed by the native vertex-buffer hashes, while the index-buffer override draws
without binding any stream. Which streams the native draw brings is game data,
so neither section names nor declaration order prove a pairing.

The authored files do. A stream set is the one file-backed Position and the one
Texcoord that non-drawing overrides bind with a given vertex count; two files of
either role with the same count make that count ambiguous. A drawing section
renders the set whose vertex count is exactly its highest referenced index plus
one; indices that merely fit a larger set prove nothing (an index-only override
of native geometry fits too). Anything else stays unresolved.
"""

from array import array
import sys

from ..geometry.buffers import POSITION_STRIDE, _res_get

_BLEND_STRIDE = 32
# Bounds one index-buffer read; larger files are left unresolved.
_MAX_INDEX_BYTES = 256 * 1024 * 1024


def _file_key(filename):
    return str(filename).replace("\\", "/").casefold()


def _file_reference(source, filename):
    reference = source.resolve_resource(filename) if filename else None
    return reference if reference is not None and source.is_file(reference) else None


def _vertex_count(source, filename, stride):
    reference = _file_reference(source, filename)
    if reference is None or not stride:
        return None
    size = source.size(reference)
    return size // stride if size and size % stride == 0 else None


def _max_index(source, info):
    reference = _file_reference(source, info.get("filename"))
    if reference is None or source.size(reference) > _MAX_INDEX_BYTES:
        return None
    values = array("H" if "R16" in str(info.get("format") or "").upper() else "I")
    data = source.read_bytes(reference)
    if not data or len(data) % values.itemsize:
        return None
    values.frombytes(data)
    if sys.byteorder != "little":
        values.byteswap()
    return max(values)


def _stream_sets(section_info, drawing, resources, resolve_vertex_info, source):
    """``{vertex count: set}`` for counts with exactly one file per role.

    Texcoord comes from ``vb1``; a non-Blend ``vb2`` counts only for a vertex
    count no ``vb1`` file has, since packed Blends also bind there.
    """
    positions, texcoords = {}, {1: {}, 2: {}}
    for name, info in section_info.items():
        if not name.lower().startswith("textureoverride") or name in drawing:
            continue
        history = info.get("vertex_binding_history") or ()
        companions = {}
        for item in history:
            if item["slot"] >= 2 and item["resource"]:
                companions.setdefault(item["slot"], set()).add(item["resource"])
        for item in history:
            slot, resource = item["slot"], item["resource"]
            if not resource or slot not in (0, 1, 2):
                continue
            if slot == 0:
                vertex = resolve_vertex_info(resource)
                stride = vertex.get("stride") or POSITION_STRIDE
            else:
                vertex = _res_get(resources, resource)
                stride = vertex.get("stride") or 20
                if stride == _BLEND_STRIDE:
                    continue
            count = _vertex_count(source, vertex.get("filename"), stride)
            if not count:
                continue
            files = (positions if slot == 0 else texcoords[slot]).setdefault(count, {})
            entry = files.setdefault(_file_key(vertex["filename"]), {
                "resource": resource, "companions": {}})
            if slot == 0:
                for companion_slot, names in companions.items():
                    entry["companions"].setdefault(companion_slot, set()).update(names)
    sets = {}
    for count, position_files in positions.items():
        texcoord_files = texcoords[1].get(count) or texcoords[2].get(count) or {}
        if len(position_files) != 1 or len(texcoord_files) != 1:
            continue
        position = next(iter(position_files.values()))
        texcoord = next(iter(texcoord_files.values()))["resource"]
        sets[count] = {
            "position": position["resource"],
            "texcoord": texcoord,
            # Only an unambiguous co-bound stream (the Blend) travels along.
            "vertex_resources": {
                slot: next(iter(names))
                for slot, names in position["companions"].items()
                if len(names) == 1 and next(iter(names)) != texcoord
            },
        }
    return sets


def stream_set_lookup(section_info, draw_sections, resources,
                      resolve_vertex_info, source):
    """Return ``lookup(section name, info)`` giving a data-proven stream set.

    Work is lazy: only a section the authored pairings leave unresolved reads
    file sizes and index data, each at most once per INI.
    """
    drawing = {name for name, _info in draw_sections}
    sets = None
    index_cache = {}

    def lookup(name, info):
        nonlocal sets
        if sets is None:
            sets = _stream_sets(section_info, drawing, resources,
                                resolve_vertex_info, source)
        if not sets:
            return None
        index_resources = [binding["resource"]
                           for binding in info.get("index_binding_history") or ()]
        for resource in dict.fromkeys([*index_resources, info.get("ib")]):
            if resource and resource not in index_cache:
                index_cache[resource] = _max_index(
                    source, _res_get(resources, resource))
        highest = max((value for resource in index_resources + [info.get("ib")]
                       if (value := index_cache.get(resource)) is not None), default=None)
        return sets.get(highest + 1) if highest is not None else None

    return lookup


__all__ = ["stream_set_lookup"]
