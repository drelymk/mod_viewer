"""Header-only DDS inspection for conservative native texture publication."""

from dataclasses import dataclass
import os
import struct


_DDS_MAGIC = b"DDS "
_DDS_HEADER_SIZE = 124
_PIXEL_FORMAT_SIZE = 32
_DX10_FOURCC = b"DX10"
_DDPF_RGB = 0x40
_DDPF_FOURCC = 0x4
_DDSCAPS2_CUBEMAP = 0x200
_DDSCAPS2_VOLUME = 0x200000
_D3D10_RESOURCE_DIMENSION_TEXTURE2D = 3
_D3D10_RESOURCE_MISC_TEXTURECUBE = 0x4
_MAX_DDS_DIMENSION = 65536
MAX_MODEL_DDS_SIZE = 8192


@dataclass(frozen=True)
class DDSInfo:
    """The validated DDS properties needed by the two texture transports."""

    width: int
    height: int
    mip_count: int
    format: str
    compressed: bool


@dataclass(frozen=True)
class DDSMipLayout:
    """Byte layout and edit-unit grid for one DDS mip level."""

    level: int
    width: int
    height: int
    offset: int
    length: int
    units_x: int
    units_y: int
    bytes_per_unit: int


@dataclass(frozen=True)
class DDSLayout:
    """Validated payload layout for every mip in a 2D DDS texture."""

    info: DDSInfo
    data_offset: int
    mips: tuple[DDSMipLayout, ...]

    @property
    def payload_length(self):
        return sum(mip.length for mip in self.mips)

    @property
    def payload_end(self):
        return self.data_offset + self.payload_length


_DXGI_FORMATS = {
    28: "rgba8_unorm",
    29: "rgba8_srgb",
    71: "bc1_unorm",
    72: "bc1_srgb",
    74: "bc2_unorm",
    75: "bc2_srgb",
    77: "bc3_unorm",
    78: "bc3_srgb",
    80: "bc4_unorm",
    81: "bc4_snorm",
    83: "bc5_unorm",
    84: "bc5_snorm",
    87: "bgra8_unorm",
    88: "bgrx8_unorm",
    91: "bgra8_srgb",
    93: "bgrx8_srgb",
    95: "bc6h_ufloat",
    96: "bc6h_float",
    98: "bc7_unorm",
    99: "bc7_srgb",
}

_COMPRESSED_FORMATS = frozenset(
    name for name in _DXGI_FORMATS.values() if name.startswith("bc"))


def dxgi_format_id(name):
    """Return the numeric DXGI value for a supported DDS format."""
    return next((code for code, label in _DXGI_FORMATS.items() if label == name), None)


def _u32(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


def _fourcc(data, offset):
    return bytes(data[offset:offset + 4])


def _mip_count(raw_count, width, height):
    count = max(1, raw_count)
    max_dimension = max(width, height)
    # A full chain has one level for each bit in the largest dimension. More
    # levels cannot describe a 2D image and usually indicate corrupt headers.
    if count > max_dimension.bit_length():
        return None
    return count


def _info(width, height, mip_count, format_name):
    compressed = format_name in _COMPRESSED_FORMATS
    return DDSInfo(width, height, mip_count, format_name, compressed)


def _bytes_per_unit(format_name):
    if not format_name.startswith("bc"):
        return 4
    return 8 if format_name.startswith(("bc1", "bc4")) else 16


def _layout(info, data_offset):
    """Build the one authoritative DDS payload layout from validated info."""
    offset = int(data_offset)
    width, height = info.width, info.height
    bytes_per_unit = _bytes_per_unit(info.format)
    mips = []
    for level in range(info.mip_count):
        units_x = ((width + 3) // 4) if info.compressed else width
        units_y = ((height + 3) // 4) if info.compressed else height
        length = units_x * units_y * bytes_per_unit
        mips.append(DDSMipLayout(
            level=level, width=width, height=height, offset=offset,
            length=length, units_x=units_x, units_y=units_y,
            bytes_per_unit=bytes_per_unit))
        offset += length
        width = max(1, width // 2)
        height = max(1, height // 2)
    return DDSLayout(info=info, data_offset=data_offset, mips=tuple(mips))


def dds_layout_for_info(info, data_offset=None):
    """Build a layout for validated metadata without rereading a file."""
    if data_offset is None:
        data_offset = 148 if info.format in _DXGI_FORMATS.values() else 128
    return _layout(info, data_offset)


def _inspect_header(header):
    if len(header) < 128 or header[:4] != _DDS_MAGIC:
        return None
    if _u32(header, 4) != _DDS_HEADER_SIZE:
        return None
    if _u32(header, 76) != _PIXEL_FORMAT_SIZE:
        return None

    height = _u32(header, 12)
    width = _u32(header, 16)
    if not (0 < width <= _MAX_DDS_DIMENSION
            and 0 < height <= _MAX_DDS_DIMENSION):
        return None
    if _u32(header, 24) > 1:
        return None
    mip_count = _mip_count(_u32(header, 28), width, height)
    if mip_count is None:
        return None

    caps2 = _u32(header, 112)
    if caps2 & (_DDSCAPS2_CUBEMAP | _DDSCAPS2_VOLUME):
        return None

    pixel_flags = _u32(header, 80)
    fourcc = _fourcc(header, 84)
    if fourcc == _DX10_FOURCC:
        if not (pixel_flags & _DDPF_FOURCC) or len(header) < 148:
            return None
        dxgi_format = _u32(header, 128)
        format_name = _DXGI_FORMATS.get(dxgi_format)
        if format_name is None:
            return None
        if _u32(header, 132) != _D3D10_RESOURCE_DIMENSION_TEXTURE2D:
            return None
        if _u32(header, 140) != 1:
            return None
        if _u32(header, 136) & _D3D10_RESOURCE_MISC_TEXTURECUBE:
            return None
        return _info(width, height, mip_count, format_name)

    legacy_formats = {
        b"DXT1": "bc1_unorm",
        b"DXT3": "bc2_unorm",
        b"DXT5": "bc3_unorm",
        b"ATI1": "bc4_unorm",
        b"BC4U": "bc4_unorm",
        b"BC4S": "bc4_snorm",
        b"ATI2": "bc5_unorm",
        b"BC5U": "bc5_unorm",
        b"BC5S": "bc5_snorm",
    }
    if fourcc in legacy_formats:
        if not (pixel_flags & _DDPF_FOURCC):
            return None
        return _info(width, height, mip_count, legacy_formats[fourcc])

    if not (pixel_flags & _DDPF_RGB) or _u32(header, 88) != 32:
        return None
    masks = tuple(_u32(header, offset) for offset in (92, 96, 100, 104))
    if masks == (0x000000FF, 0x0000FF00, 0x00FF0000, 0xFF000000):
        return _info(width, height, mip_count, "rgba8")
    if masks == (0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000):
        return _info(width, height, mip_count, "bgra8")
    if masks == (0x000000FF, 0x0000FF00, 0x00FF0000, 0):
        return _info(width, height, mip_count, "rgbx8")
    if masks == (0x00FF0000, 0x0000FF00, 0x000000FF, 0):
        return _info(width, height, mip_count, "bgrx8")
    return None


def inspect_dds(path):
    """Inspect only the DDS header and return ``None`` for unsafe inputs."""
    layout = inspect_dds_layout(path)
    return layout.info if layout is not None else None


def _header_and_size(path):
    if isinstance(path, (bytes, bytearray, memoryview)):
        data = bytes(path)
        return data[:148], len(data)
    try:
        with open(path, "rb") as stream:
            return stream.read(148), os.fstat(stream.fileno()).st_size
    except (OSError, TypeError):
        return None, None


def inspect_dds_layout(path):
    """Inspect a DDS and return the exact byte layout of its mip payload."""
    header, file_size = _header_and_size(path)
    if header is None:
        return None
    info = _inspect_header(header)
    if info is None:
        return None
    header_size = 148 if _fourcc(header, 84) == _DX10_FOURCC else 128
    layout = _layout(info, header_size)
    if file_size < layout.payload_end:
        return None
    return layout


def inspect_dds_header(header, file_size=None):
    """Inspect a DDS header without requiring the full payload in memory."""
    if not isinstance(header, (bytes, bytearray, memoryview)):
        return None
    info = _inspect_header(bytes(header))
    if info is None:
        return None
    if file_size is not None:
        try:
            file_size = int(file_size)
        except (TypeError, ValueError):
            return None
        data_offset = 148 if _fourcc(header, 84) == _DX10_FOURCC else 128
        if file_size < _layout(info, data_offset).payload_end:
            return None
    return info


def native_dds_info(path, max_size=MAX_MODEL_DDS_SIZE, source_name=None):
    """Return metadata for a valid model DDS within the dimension limit."""
    try:
        path_string = (source_name if isinstance(source_name, str)
                       else os.fsdecode(os.fspath(path)))
    except (TypeError, ValueError):
        return None
    if (not isinstance(path, (str, bytes, os.PathLike))
            or not path_string.lower().endswith(".dds")):
        return None
    header, file_size = _header_and_size(path)
    return native_dds_info_from_header(
        header, file_size, max_size, source_name=path_string)


def native_dds_info_from_header(header, file_size,
                                max_size=MAX_MODEL_DDS_SIZE,
                                source_name=None):
    """Return native-delivery metadata from a bounded header read."""
    try:
        path_string = (source_name if isinstance(source_name, str)
                       else os.fsdecode(os.fspath(source_name)))
    except (TypeError, ValueError):
        return None
    if not path_string.lower().endswith(".dds"):
        return None
    try:
        max_size = int(max_size)
        file_size = int(file_size)
    except (TypeError, ValueError, OverflowError):
        return None
    if max_size <= 0 or file_size <= 0:
        return None
    info = inspect_dds_header(header, file_size)
    if info is None or max(info.width, info.height) > max_size:
        return None
    # Core WebGPU requires compressed base dimensions to cover whole blocks.
    # Smaller mip levels may still end in partial blocks.
    if info.compressed and (info.width % 4 or info.height % 4):
        return None
    return info


__all__ = [
    "MAX_MODEL_DDS_SIZE", "DDSInfo", "DDSMipLayout", "DDSLayout",
    "dds_layout_for_info",
    "inspect_dds", "inspect_dds_header", "inspect_dds_layout",
    "native_dds_info", "native_dds_info_from_header",
]
