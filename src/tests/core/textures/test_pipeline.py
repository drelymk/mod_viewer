"""Focused contracts for the shared texture subsystem."""

import io
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from core import textures
from core.textures.pipeline import _srgb_dds_as_unorm
from tests.support.dds_data import uncompressed_dds


def test_texture_keys_keep_generic_and_field_owned_roles_distinct():
    assert textures.texture_key("foo.dds", "normal_data") == (
        "normal_data::foo.dds")
    assert textures.normalize_texture_key(
        "normal_data::foo.dds", "diffuse") == "normal_data::foo.dds"
    assert textures.texture_key_for_role(
        "normal_data::foo.dds", "diffuse") == "diffuse::foo.dds"


def test_texture_keys_normalize_legacy_paths_and_unknown_roles():
    assert textures.normalize_texture_key(r"Texture\Foo.dds") == (
        "diffuse::Texture/Foo.dds")
    assert textures.normalize_texture_role("not-a-role") == "diffuse"
    assert textures.normalize_texture_key("") is None


def test_typed_srgb_dds_fallback_rewrites_only_the_decoded_copy():
    data = bytearray(148)
    data[:4] = b"DDS "
    data[84:88] = b"DX10"
    struct.pack_into("<I", data, 128, 78)

    converted = _srgb_dds_as_unorm(data)

    assert struct.unpack_from("<I", data, 128)[0] == 78
    assert struct.unpack_from("<I", converted, 128)[0] == 77


def test_typed_srgb_dds_decode_retries_with_unorm_header(tmp_path, monkeypatch):
    path = tmp_path / "typed-srgb.dds"
    data = bytearray(148)
    data[:4] = b"DDS "
    data[84:88] = b"DX10"
    struct.pack_into("<I", data, 128, 78)
    path.write_bytes(data)

    from PIL import Image

    class Decoded:
        size = (1, 1)

        def load(self):
            return None

        def convert(self, mode):
            return Image.new(mode, self.size)

    def open_image(source):
        if source == path:
            raise OSError("typed sRGB unsupported")
        assert isinstance(source, io.BytesIO)
        assert struct.unpack_from("<I", source.getvalue(), 128)[0] == 77
        return Decoded()

    monkeypatch.setattr(Image, "open", open_image)

    image = textures.load_texture_image(path)

    assert image.size == (1, 1)


def test_typed_srgb_retry_does_not_read_failed_non_dds(tmp_path, monkeypatch):
    path = tmp_path / "failed.png"
    path.write_bytes(b"not an image")

    import builtins
    from PIL import Image

    def open_image(source):
        assert source == path
        raise OSError("invalid image")

    real_open = builtins.open

    def unexpected_fallback_open(source, *args, **kwargs):
        if source == path:
            raise AssertionError("non-DDS fallback attempted")
        return real_open(source, *args, **kwargs)

    monkeypatch.setattr(Image, "open", open_image)
    monkeypatch.setattr(builtins, "open", unexpected_fallback_open)

    assert textures.load_texture_image(path) is None


def test_full_texture_decode_keeps_authored_dimensions_and_alpha(monkeypatch):
    from PIL import Image

    source = Image.new("RGBA", (4096, 1), (1, 2, 3, 129))
    monkeypatch.setattr(
        "core.textures.pipeline._open_texture_image",
        lambda *_args: source,
    )

    image = textures.load_texture_image_full("fixture.dds")

    assert image.size == (4096, 1)
    assert image.mode == "RGBA"
    assert image.getpixel((0, 0)) == (1, 2, 3, 129)


@pytest.mark.parametrize("bgra,alpha,source_kind", [
    (bgra, alpha, kind)
    for bgra, alpha, kinds in (
        (False, True, ("file", "bytes", "bytearray", "memoryview")),
        (True, True, ("file", "bytes")),
        (False, False, ("file", "bytearray")),
        (True, False, ("file", "memoryview")),
    )
    for kind in kinds
])
def test_legacy_byte_dds_uses_native_decode_with_identical_pixels(
        request, monkeypatch, bgra, alpha, source_kind):
    from PIL import Image, DdsImagePlugin

    width, height = 8, 4
    pixels = bytes(value for index in range(width * height)
                   for value in (index * 7 % 256, index * 13 % 256,
                                 index * 23 % 256, index * 29 % 256))
    # A different second mip verifies that only authored base pixels are decoded.
    data = uncompressed_dds(
        pixels + bytes([251] * 4 * 2 * 4), width=width, height=height,
        mip_count=2, bgra=bgra, alpha=alpha)
    with Image.open(io.BytesIO(data)) as reference:
        expected = reference.convert("RGBA")
    thumbnail = expected.convert("RGB")
    thumbnail.thumbnail((4, 4), Image.Resampling.LANCZOS)
    if source_kind == "file":
        path = request.getfixturevalue("tmp_path") / "sample.dds"
        path.write_bytes(data)
        source = path
    else:
        source = {"bytes": bytes, "bytearray": bytearray, "memoryview": memoryview}[source_kind](data)

    def slow_decode(*_args, **_kwargs):
        pytest.fail("standard byte layouts must not use the per-pixel decoder")

    monkeypatch.setattr(DdsImagePlugin.DdsRgbDecoder, "decode", slow_decode)
    full = textures.load_texture_image_full(source, source_name="sample.dds")
    preview = textures.load_texture_image(
        source, max_size=4, preserve_alpha=False, source_name="sample.dds")
    assert full.mode == "RGBA" and full.size == (width, height)
    assert full.tobytes() == expected.tobytes()
    assert preview.mode == "RGB" and preview.size == thumbnail.size
    assert preview.tobytes() == thumbnail.tobytes()
    assert (source.read_bytes() if source_kind == "file" else bytes(source)) == data


def test_nonstandard_dds_masks_retain_pillow_decoder(tmp_path):
    from PIL import Image

    data = bytearray(uncompressed_dds(bytes(range(64)), width=4, height=4))
    struct.pack_into("<IIII", data, 92,
                     0x000003FF, 0x000FFC00, 0x3FF00000, 0xC0000000)
    with Image.open(io.BytesIO(data)) as reference:
        expected = reference.convert("RGBA")
    path = tmp_path / "custom-masks.dds"
    path.write_bytes(data)
    result = textures.load_texture_image_full(path)
    assert result.tobytes() == expected.tobytes()


def test_texture_module_does_not_depend_on_mesh_builder():
    root = Path(__file__).resolve().parents[4]
    texture_result = subprocess.run(
        [sys.executable, "-c", (
            "import sys; sys.path.insert(0, 'src'); "
            "import core.textures; "
            "assert 'core.geometry.mesh_builder' not in sys.modules"
        )],
        cwd=root, check=False, capture_output=True, text=True)
    resource_result = subprocess.run(
        [sys.executable, "-c", (
            "import sys; sys.path.insert(0, 'src'); "
            "import core.resource_paths; "
            "assert 'core.geometry.mesh_builder' not in sys.modules; "
            "assert 'core.textures' not in sys.modules"
        )],
        cwd=root, check=False, capture_output=True, text=True)
    assert texture_result.returncode == 0, texture_result.stderr
    assert resource_result.returncode == 0, resource_result.stderr
