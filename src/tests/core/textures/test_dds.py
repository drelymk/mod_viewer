"""DDS eligibility and payload-shape regressions for native transport."""

import struct

import pytest

from core.textures.dds import (inspect_dds,
                               inspect_dds_header, inspect_dds_layout,
                               native_dds_info, native_dds_info_from_header,
                               dds_layout_for_info)


_DXGI = {
    "rgba8_unorm": 28, "rgba8_srgb": 29,
    "bgra8_unorm": 87, "bgrx8_unorm": 88,
    "bgra8_srgb": 91, "bgrx8_srgb": 93,
    "bc1_unorm": 71, "bc1_srgb": 72,
    "bc2_unorm": 74, "bc2_srgb": 75,
    "bc3_unorm": 77, "bc3_srgb": 78,
    "bc4_unorm": 80, "bc4_snorm": 81,
    "bc5_unorm": 83, "bc5_snorm": 84,
    "bc6h_ufloat": 95, "bc6h_float": 96,
    "bc7_unorm": 98, "bc7_srgb": 99,
}


def _level_size(width, height, format_name):
    if format_name.startswith(("bc1", "bc4")):
        block_bytes = 8
    elif format_name.startswith("bc"):
        block_bytes = 16
    else:
        return width * height * 4
    return ((width + 3) // 4) * ((height + 3) // 4) * block_bytes


def _dds(width=4, height=4, format_name="bc7_unorm", mip_count=1,
         array_size=1, cube=False, volume=False, payload=True, fourcc=None):
    compressed = format_name.startswith("bc")
    is_dx10 = format_name in _DXGI and fourcc is None
    header_size = 148 if is_dx10 else 128
    data = bytearray(header_size)
    data[:4] = b"DDS "
    struct.pack_into("<I", data, 4, 124)
    struct.pack_into("<I", data, 8, 0x21007)
    struct.pack_into("<II", data, 12, height, width)
    struct.pack_into("<II", data, 24, 0, mip_count)
    struct.pack_into("<I", data, 76, 32)
    if is_dx10:
        struct.pack_into("<II", data, 80, 4, int.from_bytes(b"DX10", "little"))
        struct.pack_into("<IIIII", data, 128, _DXGI[format_name], 3,
                         4 if cube else 0, array_size, 0)
    elif compressed:
        struct.pack_into("<II", data, 80, 4,
                         int.from_bytes(fourcc.encode("ascii"), "little"))
    else:
        struct.pack_into("<II", data, 80, 0x41, 0)
        struct.pack_into("<I", data, 88, 32)
        masks = (0x000000FF, 0x0000FF00, 0x00FF0000, 0xFF000000)
        if format_name.startswith("bg"):
            masks = (0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000)
        if "x8" in format_name:
            masks = (*masks[:3], 0)
            struct.pack_into("<I", data, 80, 0x40)
        struct.pack_into("<IIII", data, 92, *masks)
    caps2 = (0x200 if cube else 0) | (0x200000 if volume else 0)
    struct.pack_into("<I", data, 112, caps2)
    if payload:
        w, h = width, height
        for _ in range(max(1, mip_count)):
            data.extend(bytes(_level_size(w, h, format_name)))
            w, h = max(1, w // 2), max(1, h // 2)
    return bytes(data)


@pytest.mark.parametrize("format_name,dxgi", _DXGI.items(), ids=_DXGI.keys())
def test_dx10_formats_are_reported_with_canonical_ids(format_name, dxgi):
    from core.textures.dds import dxgi_format_id

    header = _dds(8, 12, format_name=format_name, mip_count=3, payload=False)
    size = len(header) + sum(_level_size(w, h, format_name) for w, h in ((8, 12), (4, 6), (2, 3)))
    info = inspect_dds_header(header, size)
    assert info.format == format_name
    assert info.compressed is format_name.startswith("bc")
    assert struct.unpack_from("<I", header, 128)[0] == dxgi
    assert dxgi_format_id(format_name) == dxgi
    assert native_dds_info_from_header(header, size, source_name="texture.dds").format == format_name


@pytest.mark.parametrize("format_name", [
    "bc1_unorm", "bc4_snorm", "bc7_srgb", "rgba8_unorm", "rgba8_srgb",
    "bgra8_unorm", "bgrx8_srgb",
])
def test_dx10_layout_and_truncation(format_name, tmp_path):
    path = tmp_path / "texture.dds"
    data = _dds(8, 12, format_name=format_name, mip_count=3)
    path.write_bytes(data)
    info = inspect_dds(path)
    assert info == inspect_dds_header(data[:148], len(data))
    assert native_dds_info(path) == info
    layout = inspect_dds_layout(path)
    assert layout.data_offset == 148
    assert layout.payload_end == len(data)
    assert dds_layout_for_info(info) == layout
    for mip in layout.mips:
        truncated = data[:mip.offset + mip.length - 1]
        assert inspect_dds(truncated) is None
        assert inspect_dds_header(truncated[:148], len(truncated)) is None


def test_legacy_compressed_formats_are_supported(tmp_path):
    path = tmp_path / "DXT1.dds"
    path.write_bytes(_dds(format_name="bc1_unorm", fourcc="DXT1"))
    assert inspect_dds(path).format == "bc1_unorm"
    assert inspect_dds_layout(path).data_offset == 128


@pytest.mark.parametrize("kwargs", [
    {"payload": False},
    {"cube": True},
    {"format_name": "bc7_srgb", "mip_count": 4},
])
def test_invalid_or_unsafe_dds_is_rejected(tmp_path, kwargs):
    path = tmp_path / "unsafe.dds"
    path.write_bytes(_dds(**kwargs))
    assert inspect_dds(path) is None
    assert native_dds_info(path) is None


def test_size_cap_disables_native_delivery(tmp_path):
    path = tmp_path / "normal.dds"
    path.write_bytes(_dds())
    assert native_dds_info(path, max_size=2) is None


@pytest.mark.parametrize("field,value", [
    (80, 0),  # Missing FOURCC flag
    (128, 27),  # RGBA typeless
    (128, 30),  # Integer RGBA
    (128, 90),  # BGRA typeless
    (128, 92),  # BGRX typeless
    (128, 97),  # BC7 typeless
    (128, 2),  # Unsupported DXGI format
    (132, 4),  # Volume resource
    (140, 2),  # Array resource
    (136, 4),  # Cube resource
])
def test_unsupported_dx10_headers_are_rejected(tmp_path, field, value):
    path = tmp_path / "unsupported.dds"
    data = bytearray(_dds())
    struct.pack_into("<I", data, field, value)
    path.write_bytes(data)
    assert inspect_dds(path) is None


def test_malformed_and_truncated_dds_are_rejected(tmp_path):
    path = tmp_path / "broken.dds"
    for data in (b"DDS ", _dds()[:-1], b"BAD " + _dds()[4:]):
        path.write_bytes(data)
        assert inspect_dds(path) is None


@pytest.mark.parametrize("dimension,format_name,accepted", [
    (8192, "bc7_unorm", True), (8193, "bc7_unorm", False), (8192, "rgba8", True),
    (8192, "rgba8_srgb", True), (8193, "rgba8_srgb", False),
])
def test_model_limit_uses_header_and_payload_size(dimension, format_name, accepted):
    header = _dds(dimension, dimension, format_name, payload=False)
    file_size = len(header) + _level_size(dimension, dimension, format_name)
    assert inspect_dds_header(header, file_size) is not None
    assert (native_dds_info_from_header(
        header, file_size, source_name="large.dds") is not None) is accepted


@pytest.mark.parametrize("file_size", [None, -1, 0, "invalid", float("inf")])
def test_native_header_requires_a_known_valid_file_size(file_size):
    assert native_dds_info_from_header(
        _dds(payload=False), file_size, source_name="texture.dds") is None


@pytest.mark.parametrize(("format_name", "width", "height", "expected"), [
    ("rgba8", 3, 5, [(3, 5, 60, 128), (1, 2, 8, 188), (1, 1, 4, 196)]),
    ("rgba8_srgb", 3, 5, [(3, 5, 60, 148), (1, 2, 8, 208), (1, 1, 4, 216)]),
    ("bc1_unorm", 5, 7, [(5, 7, 32, 148), (2, 3, 8, 180), (1, 1, 8, 188)]),
])
def test_layout_reports_exact_odd_dimension_mip_offsets(
        tmp_path, format_name, width, height, expected):
    path = tmp_path / "layout.dds"
    path.write_bytes(_dds(width, height, format_name, mip_count=3))

    layout = inspect_dds_layout(path)

    assert layout is not None
    assert [(mip.width, mip.height, mip.length, mip.offset)
            for mip in layout.mips] == expected
    assert layout.payload_end == len(path.read_bytes())


@pytest.mark.parametrize("format_name", [
    # One format for each layout branch: 8-byte BC, 16-byte BC, and the two
    # uncompressed channel-mask layouts.
    "bc1_unorm", "bc7_unorm", "rgba8", "bgra8", "rgbx8", "bgrx8",
])
def test_layout_uses_format_specific_unit_sizes(tmp_path, format_name):
    path = tmp_path / f"{format_name}.dds"
    path.write_bytes(_dds(5, 7, format_name, mip_count=2))

    layout = inspect_dds_layout(path)
    assert layout.info.format == format_name
    assert layout.info.compressed is format_name.startswith("bc")
    bytes_per_unit = (4 if not format_name.startswith("bc")
                      else 8 if format_name.startswith("bc1") else 16)

    assert [mip.bytes_per_unit for mip in layout.mips] == [
        bytes_per_unit, bytes_per_unit]
    units = ([(2, 2), (1, 1)] if format_name.startswith("bc")
             else [(5, 7), (2, 3)])
    assert [mip.length for mip, (units_x, units_y) in zip(
        layout.mips, units)] == [
            units_x * units_y * bytes_per_unit
            for units_x, units_y in units]
