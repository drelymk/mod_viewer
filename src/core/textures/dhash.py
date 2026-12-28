"""CPU replay of XXMI's texture dHash and ``[Filter...]`` slot matching.

XXMI binds ``ps-t[FilterName] = ref Resource`` to the pixel-shader slot whose
originally bound texture is most similar to the Filter's ``match_dhash``. The
runtime hashes one mip on the GPU: the smallest mip whose shorter side is at
least 256 texels (else mip 0), viewed in the SRV format (sRGB decoded to
linear), sampled bilinearly at the centres of a 9x8 grid, each sample the
equal-weight mean of RGBA. Bit ``i`` (least significant first) is set when a
sample is brighter than its right neighbour; an all-zero result falls back to
16-bit thermometer codes of the centre colour. A candidate qualifies within
``floor((1 - confidence) * 64)`` differing bits (default confidence 0.75), the
best distance wins and ties bind every tied slot.

For captures with only mip 0, rebuild the preferred mip by box reduction.
The resulting approximation is close to, not always equal
to, the runtime value; callers rely on the runtime's own nearest-match rule and
must keep ties or misses unresolved.
"""

from __future__ import annotations

import functools
import math
import os
import struct

from .dds import inspect_dds, inspect_dds_layout

DEFAULT_CONFIDENCE = 0.75
PREFERRED_MIP_SIZE = 256

# DXGI names a Filter may declare, mapped to ``core.textures.dds`` format names.
_DXGI_NAMES = {
    "R8G8B8A8_UNORM": "rgba8_unorm",
    "R8G8B8A8_UNORM_SRGB": "rgba8_srgb",
    "B8G8R8A8_UNORM": "bgra8_unorm",
    "B8G8R8A8_UNORM_SRGB": "bgra8_srgb",
    "B8G8R8X8_UNORM": "bgrx8_unorm",
    "B8G8R8X8_UNORM_SRGB": "bgrx8_srgb",
    "BC1_UNORM": "bc1_unorm",
    "BC1_UNORM_SRGB": "bc1_srgb",
    "BC2_UNORM": "bc2_unorm",
    "BC2_UNORM_SRGB": "bc2_srgb",
    "BC3_UNORM": "bc3_unorm",
    "BC3_UNORM_SRGB": "bc3_srgb",
    "BC4_UNORM": "bc4_unorm",
    "BC4_SNORM": "bc4_snorm",
    "BC5_UNORM": "bc5_unorm",
    "BC5_SNORM": "bc5_snorm",
    "BC6H_UF16": "bc6h_ufloat",
    "BC6H_SF16": "bc6h_float",
    "BC7_UNORM": "bc7_unorm",
    "BC7_UNORM_SRGB": "bc7_srgb",
}


def filter_format_name(value):
    """Return the DDS format name for a Filter's ``match_format``, else None."""
    text = str(value or "").strip().upper()
    if text.startswith("DXGI_FORMAT_"):
        text = text[len("DXGI_FORMAT_"):]
    return _DXGI_NAMES.get(text)


def parse_dhash(value):
    """Return a 64-bit dHash from 16 hex digits, else None."""
    text = str(value or "").strip().lower()
    if len(text) != 16 or any(char not in "0123456789abcdef" for char in text):
        return None
    return int(text, 16)


def max_distance(confidence=DEFAULT_CONFIDENCE):
    """The runtime's inclusive Hamming-distance limit for a confidence."""
    try:
        confidence = float(confidence)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(confidence):
        return None
    confidence = min(1.0, max(0.0, confidence))
    return int(math.floor((1.0 - confidence) * 64.0))


def hamming(left, right):
    """Differing bits; a zero hash is maximally far from any non-zero hash."""
    if (left == 0) != (right == 0):
        return 64
    return (left ^ right).bit_count()


def _preferred_level(width, height):
    level = 0
    while min(width >> (level + 1), height >> (level + 1)) >= PREFERRED_MIP_SIZE:
        level += 1
    return level


def _bilinear(pixels, u, v):
    height, width = pixels.shape[:2]
    x, y = u * width - 0.5, v * height - 0.5
    x0, y0 = math.floor(x), math.floor(y)
    fx, fy = x - x0, y - y0

    def texel(column, row):
        return pixels[min(max(row, 0), height - 1), min(max(column, 0), width - 1)]

    top = texel(x0, y0) * (1 - fx) + texel(x0 + 1, y0) * fx
    bottom = texel(x0, y0 + 1) * (1 - fx) + texel(x0 + 1, y0 + 1) * fx
    return top * (1 - fy) + bottom * fy


def _thermometer(value):
    return (1 << int(value)) - 1


def dhash_pixels(pixels, *, srgb):
    """Hash an RGBA float array in [0, 1] (sRGB-encoded when ``srgb``)."""
    import numpy as np

    pixels = np.asarray(pixels, dtype=np.float64)
    if srgb:
        rgb = pixels[..., :3]
        rgb = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
        pixels = np.concatenate([rgb, pixels[..., 3:]], axis=-1)
    samples = [[float(_bilinear(pixels, (x + 0.5) / 9.0, (y + 0.5) / 8.0).mean())
                for x in range(9)] for y in range(8)]
    value = 0
    for bit, (row, column) in enumerate((row, column) for row in range(8) for column in range(8)):
        if samples[row][column] > samples[row][column + 1]:
            value |= 1 << bit
    if value == 0:
        centre = np.clip(_bilinear(pixels, 0.5, 0.5), 0.0, 1.0)
        red, green, blue, alpha = (_thermometer(math.floor(channel * 16.0 + 0.5))
                                   for channel in centre)
        value = ((blue << 16) | alpha) | (((red << 16) | green) << 32)
    return value


def texture_dhash(path):
    """Return ``(dds_format, dhash)`` for a DDS file, else None.

    Cached per file state, so an edited texture is hashed again.
    """
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return _cached_dhash(os.path.abspath(path), stat.st_mtime_ns, stat.st_size)


@functools.lru_cache(maxsize=512)
def _cached_dhash(path, _mtime_ns, _size):
    return _compute(path)


def _load_mip(path, layout, level):
    """Expose one validated mip to the shared decoder as a standalone DDS."""
    from .pipeline import load_texture_image_full

    if not level:
        return load_texture_image_full(path, preserve_alpha=True)
    mip = layout.mips[level]
    try:
        with open(path, "rb") as stream:
            header = bytearray(stream.read(layout.data_offset))
            stream.seek(mip.offset)
            data = stream.read(mip.length)
    except OSError:
        return None
    if len(header) != layout.data_offset or len(data) != mip.length:
        return None
    pitch = mip.length if layout.info.compressed else mip.units_x * mip.bytes_per_unit
    struct.pack_into("<III", header, 12, mip.height, mip.width, pitch)
    struct.pack_into("<I", header, 28, 1)
    return load_texture_image_full(header + data, preserve_alpha=True, source_name=path)


def _compute(path):
    import numpy as np

    layout = inspect_dds_layout(path)
    if layout is None:
        return None
    info = layout.info
    preferred = _preferred_level(info.width, info.height)
    level = min(preferred, info.mip_count - 1)
    image = _load_mip(path, layout, level)
    if image is None:
        return None
    pixels = np.asarray(image.convert("RGBA"))
    factor = 1 << preferred if info.mip_count == 1 else 1
    if factor > 1:
        # Straight (not premultiplied) box mean per channel, like a mip chain;
        # Pillow's RGBA reduction weights colour by alpha. Reduce the 8-bit
        # texels directly so only the small mip is ever held as floats.
        height, width = (pixels.shape[0] // factor, pixels.shape[1] // factor)
        pixels = pixels[:height * factor, :width * factor].reshape(
            height, factor, width, factor, 4).mean(axis=(1, 3))
    pixels = np.asarray(pixels, dtype=np.float64) / 255.0
    return info.format, dhash_pixels(pixels, srgb=info.format.endswith("_srgb"))


def match_filter(reference, candidates, *, format_name=None,
                 confidence=DEFAULT_CONFIDENCE):
    """Replay the runtime's Filter choice over ``(key, path)`` candidates.

    Return ``(keys, distance)`` for every candidate tied at the best qualifying
    distance, or None when none qualifies or the Filter is malformed. Other
    formats are excluded from the DDS header before any texture is decoded.
    """
    limit = max_distance(confidence)
    if reference is None or limit is None:
        return None
    scored = []
    for key, path in candidates:
        if format_name and getattr(inspect_dds(path), "format", None) != format_name:
            continue
        hashed = texture_dhash(path)
        if hashed:
            distance = hamming(reference, hashed[1])
            if distance <= limit:
                scored.append((distance, key))
    if not scored:
        return None
    best = min(distance for distance, _key in scored)
    return tuple(key for distance, key in scored if distance == best), best


__all__ = [
    "DEFAULT_CONFIDENCE", "dhash_pixels", "filter_format_name", "hamming",
    "match_filter", "max_distance", "parse_dhash", "texture_dhash",
]
