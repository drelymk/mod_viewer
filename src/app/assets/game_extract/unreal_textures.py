"""Bounded Unreal texture reads and stored top-mip conversion."""

from pathlib import Path

from app.assets.texture_match import NEAR_LEVELS as NEAR_LEVELS

from . import unity_dds
from .native import read_limited
from .runtime import ExtractionCancelled, check_cancelled

TIERS = ("HD", "UHD", "base")
# Unreal pixel format -> (DXGI unorm, DXGI sRGB, bytes per 4x4 block or None for 4 bytes per pixel).
FORMATS = {
    "PF_DXT1": (71, 72, 8), "PF_DXT5": (77, 78, 16), "PF_BC4": (80, 80, 8), "PF_BC5": (83, 83, 16),
    "PF_BC6H": (95, 95, 16), "PF_BC7": (98, 99, 16), "PF_B8G8R8A8": (87, 91, None), "PF_R8G8B8A8": (28, 29, None),
}
MAX_TEXTURE_READS = 96
MAX_TEXTURE_BYTES = 96 * 1024 * 1024


class TextureReader:
    """Bounded, cached tier texture reads keeping each texture's stored top mip."""

    def __init__(self, client, cancel):
        self.client, self.cancel, self.cache, self.reads = client, cancel, {}, 0

    def read(self, tier, package):
        key = (tier, package)
        if key not in self.cache:
            check_cancelled(self.cancel)
            if self.reads >= MAX_TEXTURE_READS:
                raise ValueError("The materials need too many texture reads.")
            self.reads += 1
            value = None
            try:
                file, texture = self.client.texture(package, self.client.work / "textures", tier)
            except ExtractionCancelled:
                raise
            except (ValueError, KeyError, TypeError, OSError):
                pass
            else:
                try:
                    value = {**texture, "data": read_limited(file, MAX_TEXTURE_BYTES, "Native texture")}
                except ValueError:
                    value = None
                finally:
                    Path(file).unlink(missing_ok=True)
            self.cache[key] = value
        return self.cache[key]

    def read_dds(self, package):
        for tier in TIERS:
            texture = self.read(tier, package)
            if texture is not None:
                return texture_dds(texture, texture["srgb"])
        raise ValueError("The game texture could not be read from any archive tier.")


def texture_dds(texture, srgb):
    if texture["format"] not in FORMATS:
        raise ValueError("Unsupported texture format.")
    unorm, srgb_format, block = FORMATS[texture["format"]]
    width, height = texture["width"], texture["height"]
    size = ((width + 3) // 4) * ((height + 3) // 4) * block if block else width * height * 4
    if len(texture["data"]) != size:
        raise ValueError("The texture data is incomplete.")
    data = texture["data"]
    # Pillow cannot decode DX10 BGRA on every supported runtime. Preserve alpha
    # and the transfer function while normalizing to portable DX10 RGBA.
    if texture["format"] == "PF_B8G8R8A8":
        rgba = bytearray(data)
        rgba[0::4], rgba[2::4] = data[2::4], data[0::4]
        data = rgba
        unorm, srgb_format, _ = FORMATS["PF_R8G8B8A8"]
    return unity_dds.wrap(width, height, srgb_format if srgb else unorm, data)
