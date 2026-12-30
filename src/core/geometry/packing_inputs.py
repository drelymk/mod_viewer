"""Geometry records, stream resolution and shape setup shared by both packers."""

import os
import struct
from dataclasses import dataclass

from ..resource_paths import safe_resource_path


@dataclass
class PackedShapeTarget:
    var: str
    positions: bytes
    low_positions: bytes | None = None
    mode: str | None = None


@dataclass
class PackedDrawGeometry:
    positions: bytes
    indices: bytes
    texcoords: bytes | None
    normals: bytes | None
    shape_targets: list[PackedShapeTarget]
    # Backend-only source mapping retained by the model builder for Weight.
    # This is deliberately not part of the application payload.
    used_vertices: tuple[int, ...] = ()
    bounds_min: tuple[float, float, float] | None = None
    bounds_max: tuple[float, float, float] | None = None


def _resolve_vertex_streams(draw, group, *, mod_dir, default_streams, buffers,
                            source=None):
    """Resolve one draw's streams for both packing implementations."""
    resolve = source.resolve_resource if source is not None \
        else lambda value: safe_resource_path(mod_dir, value)
    exists = source.is_file if source is not None else os.path.exists
    draw_pos_path = resolve(draw.position_file)
    draw_tc_path = resolve(draw.texcoord_file)
    if not (draw_pos_path and draw_tc_path
            and exists(draw_pos_path) and exists(draw_tc_path)):
        return None
    position_stride = (draw.position_stride if draw.position_stride is not None
                       else default_streams.position_stride)
    texcoord_stride = (draw.texcoord_stride if draw.texcoord_stride is not None
                       else default_streams.texcoord_stride)
    same = source.same_reference if source is not None \
        else lambda left, right: left == right
    if (not same(draw_pos_path, resolve(group["position_file"]))
            or not same(draw_tc_path, resolve(group["texcoord_file"]))
            or position_stride != default_streams.position_stride
            or texcoord_stride != default_streams.texcoord_stride):
        streams = buffers.vertex_streams(
            draw_pos_path, position_stride, draw_tc_path, texcoord_stride,
            packed_half_uvs=default_streams.packed_half_uvs, uv_layouts=default_streams.uv_layouts)
    else:
        streams = default_streams
    return streams, draw_pos_path, draw_tc_path


@dataclass
class _ShapeBuffer:
    shape: dict
    target_data: bytes | dict
    sparse: bool
    low_data: bytes | None = None
    target_bytes: bytearray | None = None
    low_bytes: bytearray | None = None


def _decode_sparse_shape(shape, *, buffers, mod_dir, sparse_shape_cache,
                         source=None):
    """Decode one WWMI sparse shape into raw-vertex deltas.

    The padded key id and batch entry offset are authored by the same shape
    analysis used for ordinary sliders.  Animation packing calls this helper
    too, so both paths retain the exact WWMI id -> sparse-entry mapping.
    """
    if shape.get("shape_id") is None:
        return None
    resolve = source.resolve_resource if source is not None else \
        lambda value: safe_resource_path(mod_dir, value)
    exists = source.is_file if source is not None else os.path.exists
    try:
        paths = tuple(resolve(shape[key]) for key in
                      ("offset_file", "vertex_id_file", "vertex_offset_file"))
        key_id = shape.get(
            "buffer_shape_id",
            int(shape["shape_id"]) + int(shape["shape_id"]) // 127)
        entry_offset = int(shape.get("sparse_entry_offset", 0))
    except (KeyError, TypeError, ValueError):
        return None
    if not all(path and exists(path) for path in paths):
        return None
    cache_key = paths + (key_id, entry_offset)
    if cache_key in sparse_shape_cache:
        return sparse_shape_cache[cache_key]
    offsets, vertex_ids, deltas = (buffers.raw(path) for path in paths)
    if (key_id + 2) * 4 > len(offsets):
        return None
    begin, end = struct.unpack_from("<II", offsets, key_id * 4)
    begin += entry_offset
    end += entry_offset
    limit = min(end, len(vertex_ids) // 4, len(deltas) // 12)
    sparse = {}
    for index in range(begin, limit):
        vertex_id = struct.unpack_from("<I", vertex_ids, index * 4)[0]
        delta = struct.unpack_from("<eee", deltas, index * 12)
        prior = sparse.get(vertex_id, (0., 0., 0.))
        sparse[vertex_id] = tuple(
            prior[j] + delta[j] for j in range(3))
    sparse_shape_cache[cache_key] = sparse
    return sparse


def _build_shape_buffers(shape_sliders, mod_dir, effective_pos_path,
                         buffers, sparse_shape_cache, source=None, used=None):
    """Load shape inputs; each packer owns its output allocation.

    A sparse key that moves none of the draw's ``used`` vertices would emit an
    all-rest target, so it is omitted for that draw.
    """
    shape_buffers = []
    for shape in shape_sliders or []:
        resolve = source.resolve_resource if source is not None \
            else lambda value: safe_resource_path(mod_dir, value)
        exists = source.is_file if source is not None else os.path.exists
        shape_base_path = resolve(shape["base_file"])
        same = source.same_reference if source is not None \
            else lambda left, right: os.path.normcase(os.path.normpath(left or "")) == \
                os.path.normcase(os.path.normpath(right or ""))
        if not same(shape_base_path, effective_pos_path):
            continue
        if shape.get("shape_id") is not None:
            sparse = _decode_sparse_shape(
                shape, buffers=buffers, mod_dir=mod_dir,
                sparse_shape_cache=sparse_shape_cache, source=source)
            if sparse is None or (
                    used is not None and sparse.keys().isdisjoint(used)):
                continue
            shape_buffers.append(_ShapeBuffer(shape, sparse, True))
        else:
            target_path = resolve(shape["target_file"])
            if not target_path or not exists(target_path):
                continue
            target_data = buffers.raw(target_path)
            low_data = None
            if shape.get("low_file"):
                low_path = resolve(shape["low_file"])
                if not low_path or not exists(low_path):
                    continue
                low_data = buffers.raw(low_path)
            shape_buffers.append(_ShapeBuffer(
                shape, target_data, False, low_data))
    return shape_buffers
