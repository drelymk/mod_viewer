import numpy as np
import pytest

from core.textures import dhash
from tests.support.dds_data import uncompressed_dds


@pytest.mark.parametrize(("confidence", "limit"), [
    (0.75, 16), (0.80, 12), (0.85, 9), (0.90, 6), (0.95, 3), (0.98, 1),
    (0.99, 0), (1.0, 0), (0.0, 64), ("0.9", 6), ("high", None), (float("nan"), None),
])
def test_confidence_becomes_the_runtime_distance_limit(confidence, limit):
    assert dhash.max_distance(confidence) == limit


@pytest.mark.parametrize(("left", "right", "distance"), [
    (0x8cb4796369a42c84, 0x8cb4796369a42cbb, 6),
    (0, 0, 0), (0, 1, 64), (1 << 63, 0, 64), (0xff, 0xff, 0),
])
def test_hamming_treats_a_zero_hash_as_maximally_far(left, right, distance):
    assert dhash.hamming(left, right) == distance


@pytest.mark.parametrize(("value", "expected"), [
    ("BC7_UNORM_SRGB", "bc7_srgb"), ("DXGI_FORMAT_BC1_UNORM", "bc1_unorm"),
    ("bc3_unorm_srgb", "bc3_srgb"), ("R8G8B8A8_UNORM", "rgba8_unorm"),
    ("BC7", None), ("", None), (None, None),
])
def test_filter_format_names_map_to_dds_formats(value, expected):
    assert dhash.filter_format_name(value) == expected


@pytest.mark.parametrize(("value", "expected"), [
    ("ce2eac602eaab82c", 0xce2eac602eaab82c), ("00000000000000FF", 0xff),
    ("ce2eac602eaab82", None), ("ce2eac602eaab82g", None), (None, None),
])
def test_dhash_literals_are_exactly_sixteen_hex_digits(value, expected):
    assert dhash.parse_dhash(value) == expected


def _grid(left, right):
    """A 9x8 RGBA image whose first column differs from the other eight."""
    pixels = np.empty((8, 9, 4))
    pixels[:, :] = right
    pixels[:, 0] = left
    return pixels


def test_bits_compare_left_to_right_and_pack_least_significant_first():
    first_column = 0x0101010101010101
    assert dhash.dhash_pixels(_grid((1, 1, 1, 1), (0, 0, 0, 1)), srgb=False) == first_column
    ramp = np.repeat(np.linspace(1, 0, 9)[None, :, None], 8, axis=0).repeat(4, axis=2)
    assert dhash.dhash_pixels(ramp, srgb=False) == (1 << 64) - 1
    # An all-zero comparison falls back to RGBA thermometer codes of the centre.
    flat = np.broadcast_to(np.array([1.0, 0.5, 0.0, 1.0]), (8, 9, 4))
    assert dhash.dhash_pixels(flat, srgb=False) == 0xffff00ff_0000ffff


def test_srgb_views_compare_linear_light():
    # Encoded means favour the grey column; linear light favours the red one.
    pixels = _grid((0.6, 0.6, 0.6, 1.0), (1.0, 0.3, 0.3, 1.0))
    assert dhash.dhash_pixels(pixels, srgb=False) == 0x0101010101010101
    assert dhash.dhash_pixels(pixels, srgb=True) == 0xffff0001_0001ffff


def _rgba8_dds(path, pixels):
    data = (np.clip(pixels, 0, 1) * 255).round().astype(np.uint8)
    height, width = data.shape[:2]
    path.write_bytes(uncompressed_dds(data.tobytes(), width=width, height=height,
                                      dxgi_format=28))


def test_texture_hash_reduces_to_the_preferred_mip_and_caches_by_file_state(tmp_path, monkeypatch):
    path = tmp_path / "ramp.dds"
    ramp = np.repeat(np.linspace(1, 0, 512)[None, :, None], 512, axis=0).repeat(4, axis=2)
    ramp[..., 3] = 1
    _rgba8_dds(path, ramp)
    decoded = (np.clip(ramp, 0, 1) * 255).round() / 255
    reduced = decoded.reshape(256, 2, 256, 2, 4).mean(axis=(1, 3))
    assert dhash.texture_dhash(str(path)) == ("rgba8_unorm", dhash.dhash_pixels(reduced, srgb=False))
    monkeypatch.setattr(dhash, "_compute", lambda _path: pytest.fail("cache miss"))
    assert dhash.texture_dhash(str(path))[1] == (1 << 64) - 1
    monkeypatch.undo()
    _rgba8_dds(path, ramp[:, ::-1][:256, :256])
    assert dhash.texture_dhash(str(path))[1] != (1 << 64) - 1
    assert dhash.texture_dhash(str(tmp_path / "missing.dds")) is None


@pytest.mark.parametrize(("size", "count"), [(512, 3), (1024, 2)])
def test_hash_uses_smallest_eligible_embedded_mip(tmp_path, size, count):
    path = tmp_path / "chain.dds"
    side = size // 2
    ramp = np.linspace(255, 0, side, dtype=np.uint8)
    pixels = np.broadcast_to(ramp[None, :, None], (side, side, 4))
    payload = bytes(size * size * 4) + pixels.tobytes()
    if count == 3:
        payload += bytes(128 * 128 * 4)
    path.write_bytes(uncompressed_dds(payload, width=size, height=size,
                                      mip_count=count, dxgi_format=28))
    assert dhash.texture_dhash(path) == ("rgba8_unorm", (1 << 64) - 1)


def test_filter_match_replays_format_limit_best_distance_and_ties(monkeypatch):
    from types import SimpleNamespace

    hashes = {"a": ("bc7_srgb", 0b0001), "b": ("bc7_srgb", 0b0011),
              "c": ("bc7_unorm", 0b0001), "d": ("bc7_srgb", 0b0001), "z": None}
    monkeypatch.setattr(dhash, "texture_dhash", hashes.get)
    monkeypatch.setattr(dhash, "inspect_dds", lambda key: hashes[key] and SimpleNamespace(
        format=hashes[key][0]))
    candidates = [(key, key) for key in hashes]

    def match(reference, **options):
        return dhash.match_filter(reference, candidates, **options)

    assert match(0b0001, format_name="bc7_srgb") == (("a", "d"), 0)
    assert match(0b0001) == (("a", "c", "d"), 0)
    assert match(0b0010, format_name="bc7_srgb", confidence=0.99) is None
    assert match(0b0010, format_name="bc7_srgb", confidence=0.98) == (("b",), 1)
    assert match(0b0001, format_name="bc1_unorm") is None
    assert match(None) is None
    assert match(0b0001, confidence=None) is None
