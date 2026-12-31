"""Native Unity top-mip evidence and DDS delivery."""

import hashlib
import struct
import threading
from types import SimpleNamespace

import pytest

from app.assets import material_evidence, unity_preview
from app.assets.game_extract import unity_dds, unity_materials, unity_prop_textures, unity_surface


@pytest.mark.parametrize("fmt,dxgi,srgb", [(3, 28, False), (3, 29, True), (17, 10, False), (17, 10, True)])
def test_native_pixels_and_dds_mip_boundaries(fmt, dxgi, srgb):
    pixels = bytes(range(6 if fmt == 3 else 16))
    expected = b"\x00\x01\x02\xff\x03\x04\x05\xff" if fmt == 3 else pixels
    data = unity_dds.encode(2, 1, fmt, pixels + b"tail", srgb=srgb)
    assert struct.unpack_from("<I", data, 128)[0] == dxgi
    assert data[148:] == unity_dds.top_mip(data + b"tail") == expected
    assert unity_dds.top_mip(data[:-1]) is None
    with pytest.raises(ValueError, match="incomplete"):
        unity_dds.encode(2, 1, fmt, pixels[:-1], srgb=srgb)


def _describe(tmp_path, fmt, copies, slot):
    def read(locator):
        data = copies[locator["offset"]]
        if data is None:
            raise ValueError("Read failed")
        if data != "missing":
            (tmp_path / "image.bin").write_bytes(data)
        return dict(width=2, height=1, format=fmt, file="image.bin")

    cancel = threading.Event()
    client = SimpleNamespace(work=tmp_path, read=read)
    index = SimpleNamespace(files={"images": [("block", i, 0, "images") for i in range(len(copies))]})
    reader = unity_prop_textures.Reader(client, index, cancel)
    stage = unity_surface.Staging(tmp_path, cancel)
    owner = dict(block="block", offset=0, cab="owner", file_ordinal=0, path_id=1)
    item = dict(name=slot, texture=dict(cab="images", path_id=2))
    material = dict(name="Sample", textures=[item], floats=dict(_UseShadowRamp=1))
    facts = unity_materials._describe(reader, owner, material, stage)
    return facts, stage


@pytest.mark.parametrize("fmt,copies,reason", [
    (3, [], "unresolved-reference"),
    (3, [bytes(6)] * 5, "copy-limit"),
    (3, ["missing"], "image-read-failed"),
    (None, [bytes(6)], "invalid-metadata"),
    (3, [None], "native-read-failed"),
    (999, [bytes(16)], "unsupported-format"),
    (17, [bytes(15)], "truncated"),
    (17, [bytes(16), bytes(15) + b"1"], "conflicting-copies"),
    (3, [bytes(6), None], "native-read-failed"),
])
def test_unresolved_images_keep_failure_reason(tmp_path, fmt, copies, reason):
    facts, stage = _describe(tmp_path, fmt, copies, "_LightTex")
    assert facts["textures"] == {"_LightTex": None}
    failure, = stage.texture_failures
    assert (failure["slot"], failure["reason"]) == ("_LightTex", reason)
    assert not (tmp_path / "image.bin").exists()


def test_half_float_copies_ignore_lower_mips_and_keep_native_hash(tmp_path):
    pixels = bytes(range(16))
    facts, stage = _describe(tmp_path, 17, [pixels + b"a", pixels + b"b"], "_LightTex")
    assert facts["textures"]["_LightTex"]["sha256"] == hashlib.sha256(pixels).hexdigest()
    stage.plan({}, dict(object="part", first_index=0), dict(facts, floats={}))
    assert not stage.texture_failures and not stage.files


def test_rgb24_staged_ramp_checks_native_rgb_and_opaque_alpha(tmp_path):
    slot = "_PackedShadowRampTex"
    pixels = bytes(range(6))
    facts, stage = _describe(tmp_path, 3, [pixels + b"tail"], slot)
    expected = (2, 1, 3, hashlib.sha256(pixels).hexdigest())
    assert unity_surface.fingerprint(facts["textures"][slot]) == expected
    row = dict(object="part", first_index=0)
    stage.plan({}, row, facts)
    stage.publish()
    path, = stage.output.glob("*.dds")
    assert material_evidence._fingerprint(path, None)[2] == 4

    def registered():
        return unity_preview._image(str(tmp_path), "AssetFiles", row, slot, expected, {},
                                    material_evidence.Resolver()._image)

    assert registered()
    raw = path.read_bytes()
    for offset in (-1, -2):
        altered = bytearray(raw)
        altered[offset] ^= 1
        digest = hashlib.sha256(altered).hexdigest()
        (stage.output / unity_surface.filename(digest)).write_bytes(altered)
        row["surface_maps"][slot] = digest
        assert registered() is None
