"""Full-resolution comparison for texture bindings.

DDS files can contain different valid BC encodings of the same source image;
the relaxed matcher is kept separate from the original strict matcher.
"""

from math import log10

from PIL import ImageChops

from core.textures.pipeline import load_texture_image_full

NEAR_LEVELS = 8
NEAR_MAX_LEVELS = 96
NEAR_MIN_REENCODED_OUTLIER = 32
NEAR_SINGLE_OUTLIER_COVERAGE = 0.999
NEAR_PIXEL_COVERAGE = 0.98
NEAR_PSNR_DB = 44.5


def match(left, right):
    """Match decoded pixels with the existing per-channel near threshold."""
    delta = _difference(left, right)
    if delta is None:
        return None
    peak = max(high for _, high in delta.getextrema())
    return "exact" if not peak else "near" if peak <= NEAR_LEVELS else None


def match_reencoded(left, right):
    """Match equal-source images that were independently BC-compressed.

    Exact and ordinary near matches retain :func:`match` semantics. The
    fallback permits a small number of higher-error BC7 texels only when the
    whole image remains high quality and the outliers stay bounded.
    """
    delta = _difference(left, right)
    if delta is None:
        return None
    peak = max(high for _, high in delta.getextrema())
    if not peak:
        return "exact"
    if peak <= NEAR_LEVELS:
        return "near"

    # BC7 encoders may choose different valid endpoints and indices for the
    # same visual source. A single worst texel is therefore too strict, but a
    # permissive average alone could hide a damaged patch. Require all three:
    # a bounded outlier, high per-pixel coverage, and a high full-image PSNR.
    if peak > NEAR_MAX_LEVELS:
        return None
    # Histograms avoid allocating full-resolution floating-point RGBA arrays.
    r, g, b, a = delta.split()
    worst = ImageChops.lighter(ImageChops.lighter(r, g), ImageChops.lighter(b, a))
    count = delta.width * delta.height
    coverage = sum(worst.histogram()[:NEAR_LEVELS + 1]) / count
    if peak < NEAR_MIN_REENCODED_OUTLIER and coverage < NEAR_SINGLE_OUTLIER_COVERAGE:
        return None
    if coverage < NEAR_PIXEL_COVERAGE:
        return None
    squared_error = sum((i % 256) ** 2 * n for i, n in enumerate(delta.histogram()))
    psnr = 10 * log10(4 * count * 255 ** 2 / squared_error)
    return "near" if psnr >= NEAR_PSNR_DB else None


def _difference(left, right):
    if left is None or right is None or left.size != right.size:
        return None
    left = left if left.mode == "RGBA" else left.convert("RGBA")
    right = right if right.mode == "RGBA" else right.convert("RGBA")
    return ImageChops.difference(left, right)


def equivalent(path, other):
    return bool(match(load_texture_image_full(path), load_texture_image_full(other)))
