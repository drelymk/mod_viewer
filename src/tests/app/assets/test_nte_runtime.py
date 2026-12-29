import struct
import threading

import pytest

from app.assets.game_extract import archive_runtime, preview_mesh, nte_runtime, runtime

KEY = "0x" + "ab" * 32
MAGIC = b"\xc4\x30"


@pytest.mark.parametrize("key", [KEY, "0x" + "AB" * 32, "  " + KEY + "\n"])
def test_validate_key_accepts_hex_keys_and_strips_space(key):
    assert archive_runtime.validate_key(key) == key.strip()


@pytest.mark.parametrize("key", [
    "", None, 5, "0x" + "ab" * 31, "0x" + "ab" * 33, "ab" * 32, "0x" + "zz" * 32, "0X" + "ab" * 32])
def test_validate_key_rejects_malformed_keys_without_echoing_them(key):
    with pytest.raises(ValueError) as error:
        archive_runtime.validate_key(key)
    assert not (isinstance(key, str) and key and key.strip() in str(error.value))


@pytest.mark.parametrize("name, content, message", [
    ("game.usmap", MAGIC + b"payload", None),
    ("GAME.USMAP", MAGIC + b"payload", None),
    ("game.bin", MAGIC + b"payload", "Choose the game's .usmap"),
    ("game.usmap", b"XX" + b"payload", "not an Unreal mappings"),
    ("game.usmap", b"", "Choose the game's .usmap"),
])
def test_validate_mappings_checks_suffix_magic_and_size(tmp_path, name, content, message):
    file = tmp_path / name
    file.write_bytes(content)
    if message is None:
        assert archive_runtime.validate_mappings(str(file)) == str(file.resolve())
    else:
        with pytest.raises(ValueError, match=message):
            archive_runtime.validate_mappings(str(file))


def test_validate_mappings_rejects_oversized_and_relative_paths(tmp_path, monkeypatch):
    file = tmp_path / "game.usmap"
    file.write_bytes(MAGIC + b"payload")
    monkeypatch.setattr(archive_runtime, "MAX_MAPPINGS_BYTES", 4)
    with pytest.raises(ValueError, match="Choose the game's .usmap"):
        archive_runtime.validate_mappings(str(file))
    with pytest.raises(ValueError, match="Choose the game's .usmap"):
        archive_runtime.validate_mappings("game.usmap")


@pytest.mark.parametrize("layout", [
    ("Client", "WindowsNoEditor", "HT", "Content"),
    ("WindowsNoEditor", "HT", "Content"),
    ("HT", "Content"),
    (),
])
def test_find_content_accepts_each_install_layout(tmp_path, layout):
    content = tmp_path.joinpath(*layout)
    (content / "Paks").mkdir(parents=True)
    (content / "Paks" / "main.pak").write_bytes(b"pak")
    assert nte_runtime.find_content(str(tmp_path)) == content.resolve()


def test_find_content_rejects_folders_without_archives(tmp_path):
    mods = tmp_path / "Client" / "WindowsNoEditor" / "HT" / "Content" / "Paks" / "Mods"
    mods.mkdir(parents=True)
    (mods / "replacement.utoc").touch()
    with pytest.raises(ValueError, match="installation folder"):
        nte_runtime.find_content(str(tmp_path))


def _client(tmp_path, monkeypatch, calls, overlay=()):
    content = tmp_path / "HT" / "Content" / "Paks"
    content.mkdir(parents=True)
    (content / "main.pak").write_bytes(b"pak")
    mappings = tmp_path / "game.usmap"
    mappings.write_bytes(MAGIC + b"payload")

    def fake_call(self, operation, *, timeout=600, **arguments):
        calls.append((operation, arguments))
        return {"ok": True}

    monkeypatch.setattr(runtime.Client, "call", fake_call)
    return nte_runtime.Client(tmp_path / "helper.exe", str(tmp_path), str(mappings), KEY,
                              tmp_path / "work", threading.Event(), overlay=overlay)


def test_client_sends_the_key_first_and_never_on_the_command_line(tmp_path, monkeypatch):
    calls = []
    client = _client(tmp_path, monkeypatch, calls)

    client.call("search", query="synthetic", type="SkeletalMesh", under="Client/Content")

    assert calls[0] == ("key", {"key": KEY})
    assert calls[1][0] == "search"
    assert KEY not in " ".join(client.command())
    assert client.command()[:4] == [str(tmp_path / "helper.exe"), "--game", "nte", "--content"]


def test_client_failures_never_echo_the_key(tmp_path, monkeypatch):
    calls = []
    client = _client(tmp_path, monkeypatch, calls)

    def failing_call(self, operation, *, timeout=600, **arguments):
        if operation == "key":
            return {"ok": True}
        raise ValueError("Game data could not be extracted. Check that the installation is complete.")

    monkeypatch.setattr(runtime.Client, "call", failing_call)
    with pytest.raises(ValueError) as error:
        client.call("search", query="synthetic", type="SkeletalMesh", under="Client/Content")
    assert KEY not in str(error.value)


def _container(folder, name="mod_P", *, ucas=True):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.utoc").write_bytes(b"toc")
    if ucas:
        (folder / f"{name}.ucas").write_bytes(b"cas")
    return folder / f"{name}.utoc"


def test_overlay_is_mounted_after_the_key_and_before_any_operation(tmp_path, monkeypatch):
    calls = []
    toc = _container(tmp_path / "mods")
    client = _client(tmp_path, monkeypatch, calls, overlay=[toc])

    client.call("search", query="synthetic", type="SkeletalMesh", under="Client/Content")

    assert [name for name, _ in calls[:3]] == ["key", "overlay", "search"]
    assert calls[1][1] == {"containers": [str(toc)]}


@pytest.mark.parametrize("make", [
    lambda folder: "relative/mod_P.utoc",
    lambda folder: str(folder / "mod_P.pak"),
    lambda folder: str(_container(folder, "bare", ucas=False)),
    lambda folder: str(folder / "absent.utoc"),
    lambda folder: 7,
])
def test_overlay_rejects_unusable_containers(tmp_path, make):
    with pytest.raises(ValueError, match="package mod container"):
        nte_runtime.validate_overlay([make(tmp_path / "mods")])


def test_overlay_is_capped(tmp_path):
    toc = _container(tmp_path / "mods")
    assert nte_runtime.validate_overlay([toc] * nte_runtime.MAX_OVERLAY_CONTAINERS) == (str(toc),) * nte_runtime.MAX_OVERLAY_CONTAINERS
    with pytest.raises(ValueError, match="at most"):
        nte_runtime.validate_overlay([toc] * (nte_runtime.MAX_OVERLAY_CONTAINERS + 1))


def _preview():
    descriptor = dict(version=1, name="Surface", package="Client/Content/Surface", level=2,
                      vertices=3, channels=2, indices=3, sections=1, bones=["Root", "Joint"],
                      influences=3, morphs=[dict(name="Shape", count=1)])
    data = bytearray()
    for x, y in ((0, 0), (1, 0), (0, 1)):
        data.extend(struct.pack("<8f", x, y, 0, 0, 0, 1, x, y))
    data.extend(struct.pack("<6f3I2i", 1, 1, 0, 1, 1, 0, 0, 1, 2, 0, 3))
    for parent in (-1, 0):
        data.extend(struct.pack("<i10f", parent, 1, 2, 3, 0, 0, 0, 1, 1, 1, 1))
    for index in range(3):
        data.extend(struct.pack("<HIf", 1, index, 1))
    data.extend(struct.pack("<6fI", 1, 0, 0, 0, 0, 0, 2))
    return descriptor, data


@pytest.mark.parametrize("field,limit", [("vertices", 2), ("indices", 2), ("uv_values", 5)])
def test_preview_respects_profile_counts(field, limit):
    descriptor, data = _preview()
    limits = preview_mesh.PreviewLimits(**{field: limit})
    with pytest.raises(ValueError, match="Invalid native preview mesh"):
        preview_mesh.decode(descriptor["package"], descriptor, data, limits)


def test_preview_buffer_limit_reaches_helper_and_file_reader(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch, [])
    client.work.mkdir()
    output = client.work / "preview.bin"
    descriptor, _ = _preview()
    limits = preview_mesh.PreviewLimits(buffer_mib=1)

    def reply(operation, **args):
        assert args["limits"]["buffer_mib"] == 1
        with output.open("wb") as stream:
            stream.truncate(1024 * 1024 + 1)
        return descriptor

    monkeypatch.setattr(client, "call", reply)
    with pytest.raises(ValueError, match="exceeds its size limit"):
        client.preview_mesh(descriptor["package"], limits=limits)
    assert not output.exists()


def test_preview_mesh_reads_one_owned_buffer_and_releases_it_on_error(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch, [])
    client.work.mkdir()
    output = client.work / "preview.bin"
    descriptor, data = _preview()

    def reply(operation, **args):
        assert operation == "previewMesh" and args == {
            "path": descriptor["package"],
            "limits": dict(vertices=500000, indices=3000000, uv_values=1000000, buffer_mib=64),
        }
        output.write_bytes(data)
        return descriptor

    monkeypatch.setattr(client, "call", reply)
    mesh = client.preview_mesh(descriptor["package"])
    assert not output.exists()
    assert mesh["level"] == 2 and mesh["sections"] == [(0, 3)] and mesh["indices"] == [0, 1, 2]
    assert mesh["positions"][1] == (1, 0, 0) and mesh["normals"][2] == (0, 0, 1)
    assert mesh["uv"][0][0] == (0, 0) and mesh["uv"][1][0] == (1, 1)
    assert mesh["bones"][1] == dict(name="Joint", parent=0, translation=[1, 2, 3],
                                    rotation=[0, 0, 0, 1], scale=[1, 1, 1])
    assert mesh["weights"] == [[(1, 255)]] * 3
    assert mesh["morphs"] == {"Shape": [(1, 0, 0, 0, 0, 0, 2)]}
    data.pop()
    with pytest.raises(ValueError, match="Invalid native preview mesh"):
        client.preview_mesh(descriptor["package"])
    assert not output.exists()


@pytest.mark.parametrize("change", [
    {"version": True}, {"version": 2}, {"vertices": 250001}, {"channels": 0},
    {"package": "Client/Content/Other"}, {"morphs": []}, {"influences": 25},
])
def test_preview_mesh_rejects_invalid_descriptor_or_trailing_data(change):
    descriptor, data = _preview()
    with pytest.raises(ValueError, match="Invalid native preview mesh"):
        preview_mesh.decode(descriptor["package"], descriptor | change, data)


@pytest.mark.parametrize("offset,fmt,value", [
    (0, "f", float("nan")), (96, "f", float("inf")), (120, "I", 3),
    (132, "i", 1), (136, "i", 2), (184, "i", 1), (228, "H", 2),
    (230, "I", 3), (234, "f", -1), (-28, "f", float("nan")), (-4, "I", 3),
])
def test_preview_mesh_rejects_corrupt_span(offset, fmt, value):
    descriptor, data = _preview()
    struct.pack_into("<" + fmt, data, offset, value)
    with pytest.raises(ValueError, match="Invalid native preview mesh"):
        preview_mesh.decode(descriptor["package"], descriptor, data)
