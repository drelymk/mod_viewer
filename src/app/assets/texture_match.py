"""Full-resolution comparison for auxiliary texture bindings."""

from PIL import ImageChops

from core.textures.pipeline import load_texture_image_full

NEAR_LEVELS = 8


def match(left, right):
    if left is None or right is None or left.size != right.size:
        return None
    delta = ImageChops.difference(left if left.mode == "RGBA" else left.convert("RGBA"),
                                  right if right.mode == "RGBA" else right.convert("RGBA"))
    peak = max(high for _, high in delta.getextrema())
    return "exact" if not peak else "near" if peak <= NEAR_LEVELS else None


def equivalent(path, other):
    return bool(match(load_texture_image_full(path), load_texture_image_full(other)))
