import struct

import pytest

from core.package_mods import iostore, read_toc
from tests.support.package_mods import directory_index, toc_bytes

FILES = ["Game/Content/Characters/Hero/Hero.uasset", "Game/Content/Characters/Hero/Hero.uexp",
         "Game/Content/Common/Shared.uasset"]


def _read(tmp_path, data):
    path = tmp_path / "pack.utoc"
    path.write_bytes(data)
    return read_toc(path)


@pytest.mark.parametrize("version", range(2, 13))
def test_valid_container_lists_every_package_file_sorted(tmp_path, version):
    data = bytearray(toc_bytes(FILES, version=version, entry_count=3, seeds=2 if version >= 4 else 0,
                               block_count=1))
    if version < 4:
        struct.pack_into("<I", data, 84, 0xFFFFFFFF)
    if version < 5:
        struct.pack_into("<I", data, 96, 0xFFFFFFFF)
    else:
        struct.pack_into("<I", data, 96, 1)
        offset = 144 + 3 * 22 + 2 * 4
        data[offset:offset] = bytes(4)
    toc = _read(tmp_path, data)
    assert toc.files == tuple(sorted(FILES))
    assert toc.version == version


def test_each_file_reports_the_package_id_of_its_chunk(tmp_path):
    ids = (0x1122334455667788, 0x99, 0xFFFFFFFFFFFFFFFF)
    data = bytearray(toc_bytes(FILES, entry_count=3))
    for number, value in enumerate(ids):
        struct.pack_into("<Q", data, 144 + number * 12, value)

    assert _read(tmp_path, data).package_ids == ids
    assert _read(tmp_path, toc_bytes(FILES)).package_ids == (None, None, None)


@pytest.mark.parametrize("prefix", ["Game/", "Game/Content/", "Game/Content/Characters/Hero/"])
def test_nested_mount_preserves_virtual_paths(tmp_path, prefix):
    files = [path.removeprefix(prefix) for path in FILES[:2]]
    toc = _read(tmp_path, toc_bytes(files, mount="../../../" + prefix, version=2))
    assert toc.files == tuple(FILES[:2])


@pytest.mark.parametrize("version", [11, 12])
def test_signed_patch_skips_signature_and_patch_tables(tmp_path, version):
    index = directory_index(FILES)
    header = toc_bytes([], version=version, flags=8 | 4 | 32, entry_count=3, block_count=2, index=index)
    signatures = struct.pack("<i", 20) + bytes(40) + bytes(2 * 20)
    toc = _read(tmp_path, header[:-len(index)] + signatures + bytes(3) + index)
    assert toc.files == tuple(sorted(FILES))


@pytest.mark.parametrize("data, fragment", [
    pytest.param(toc_bytes(FILES, flags=8 | 2), "Encrypted", id="encrypted-flag"),
    pytest.param(toc_bytes(FILES, encryption=1), "Encrypted", id="encryption-method"),
    pytest.param(toc_bytes(FILES, flags=0), "directory index", id="not-indexed"),
    pytest.param(toc_bytes(FILES, version=1), "no directory index", id="old-version"),
    pytest.param(toc_bytes(FILES, version=13), "version 13", id="future-version"),
    pytest.param(toc_bytes(FILES, mount="../../Game/"), "mount point", id="wrong-root"),
    pytest.param(toc_bytes(FILES, mount="../../../Game"), "mount point", id="missing-separator"),
    pytest.param(toc_bytes(FILES, mount="../../../Game/../"), "unsafe", id="mount-traversal"),
    pytest.param(toc_bytes(FILES, mount="../../../../"), "unsafe", id="extra-parent"),
    pytest.param(toc_bytes(FILES, mount="../../../Game//"), "unsafe", id="empty-segment"),
    pytest.param(toc_bytes(FILES, mount="../../../Game\\Content/"), "unsafe", id="mount-backslash"),
    pytest.param(toc_bytes(FILES, mount="../../../C:/"), "unsafe", id="mount-drive"),
    pytest.param(toc_bytes(["Game/../Escape.uasset"]), "unsafe", id="traversal-segment"),
    pytest.param(toc_bytes(["Game/a:b.uasset"]), "unsafe", id="colon"),
    pytest.param(toc_bytes(["Game/a\\b.uasset"]), "unsafe", id="backslash"),
    pytest.param(toc_bytes(["Game/A.uasset", "game/a.UASSET"]), "twice", id="case-duplicate"),
    pytest.param(toc_bytes(FILES, truncate=10), "truncated", id="truncated-index"),
    pytest.param(b"not a container" * 20, "IoStore", id="bad-magic"),
    pytest.param(toc_bytes(FILES)[:100], "IoStore", id="short-header"),
    pytest.param(toc_bytes(FILES, entry_count=2_000_000), "too large", id="too-many-entries"),
    pytest.param(toc_bytes(FILES, index=struct.pack("<i", 2000) + b"A" * 2000), "oversized", id="long-string"),
])
def test_unsupported_or_unsafe_containers_are_rejected(tmp_path, data, fragment):
    with pytest.raises(ValueError) as excinfo:
        _read(tmp_path, data)
    assert fragment.lower() in str(excinfo.value).lower()
    assert str(tmp_path) not in str(excinfo.value)


def test_oversize_file_is_rejected_without_parsing(tmp_path, monkeypatch):
    monkeypatch.setattr(iostore, "MAX_TOC_BYTES", 64)
    with pytest.raises(ValueError, match="too large"):
        _read(tmp_path, toc_bytes(FILES))
