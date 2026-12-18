import threading

import pytest

from app.assets.game_extract import nte_runtime, runtime

KEY = "0x" + "ab" * 32
MAGIC = b"\xc4\x30"


@pytest.mark.parametrize("key", [KEY, "0x" + "AB" * 32, "  " + KEY + "\n"])
def test_validate_key_accepts_hex_keys_and_strips_space(key):
    assert nte_runtime.validate_key(key) == key.strip()


@pytest.mark.parametrize("key", [
    "", None, 5, "0x" + "ab" * 31, "0x" + "ab" * 33, "ab" * 32, "0x" + "zz" * 32, "0X" + "ab" * 32])
def test_validate_key_rejects_malformed_keys_without_echoing_them(key):
    with pytest.raises(ValueError) as error:
        nte_runtime.validate_key(key)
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
        assert nte_runtime.validate_mappings(str(file)) == str(file.resolve())
    else:
        with pytest.raises(ValueError, match=message):
            nte_runtime.validate_mappings(str(file))


def test_validate_mappings_rejects_oversized_and_relative_paths(tmp_path, monkeypatch):
    file = tmp_path / "game.usmap"
    file.write_bytes(MAGIC + b"payload")
    monkeypatch.setattr(nte_runtime, "MAX_MAPPINGS_BYTES", 4)
    with pytest.raises(ValueError, match="Choose the game's .usmap"):
        nte_runtime.validate_mappings(str(file))
    with pytest.raises(ValueError, match="Choose the game's .usmap"):
        nte_runtime.validate_mappings("game.usmap")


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
    (tmp_path / "Client" / "WindowsNoEditor" / "HT" / "Content" / "Paks").mkdir(parents=True)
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
