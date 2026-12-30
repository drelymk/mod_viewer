"""Security contracts for build-time downloaded and extracted inputs."""

import io
import hashlib
import importlib.util
import os
from pathlib import Path
import tarfile

import pytest

import build


def test_game_key_build_download_checksums_and_cache(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[3] / "tools/build_game_extract.py"
    spec = importlib.util.spec_from_file_location("game_extract_build", script)
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    data = b'{"mainKey":"synthetic key","dynamicKeys":[]}'
    url = "https://example.invalid/fixed-revision/keys.json"
    monkeypatch.setattr(builder, "PINS", {"keys": (url, hashlib.sha256(data).hexdigest())})
    requests = []
    monkeypatch.setattr(builder, "urlopen", lambda url, **_: requests.append(url) or io.BytesIO(data))
    assert builder.download("keys", tmp_path) == data and requests == [url]
    assert builder.download("keys", tmp_path) == data and requests == [url]
    (tmp_path / "keys.download").write_bytes(b"tampered cache")
    monkeypatch.setattr(builder, "urlopen", lambda *_args, **_kwargs: io.BytesIO(b"modified key response"))
    with pytest.raises(ValueError, match="checksum mismatch"):
        builder.download("keys", tmp_path)
    assert (tmp_path / "keys.download").read_bytes() == b"tampered cache"


class _Response:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.data


def _archive(tmp_path, members):
    filename = tmp_path / "fixture.tar"
    with tarfile.open(filename, "w") as archive:
        for member in members:
            archive.addfile(member[0], io.BytesIO(member[1]))
    return filename


def _file(name, data=b"content"):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    return info, data


def _directory(name):
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    return info, b""


def test_safe_extract_tar_allows_regular_files_and_directories(tmp_path):
    archive = _archive(tmp_path, [_directory("pkg"), _file("pkg/file.txt")])
    destination = tmp_path / "extract"
    destination.mkdir()

    with tarfile.open(archive) as stream:
        build.safe_extract_tar(stream, destination)

    assert (destination / "pkg" / "file.txt").read_bytes() == b"content"


@pytest.mark.parametrize("name", [
    "../outside.txt",
    "/absolute.txt",
    r"X:\fixture\absolute.txt",
])
def test_safe_extract_tar_rejects_path_escape(tmp_path, name):
    archive = _archive(tmp_path, [_file(name)])
    destination = tmp_path / "extract"
    destination.mkdir()

    with tarfile.open(archive) as stream:
        with pytest.raises(RuntimeError, match="unsafe archive member"):
            build.safe_extract_tar(stream, destination)

    assert not (tmp_path / "outside.txt").exists()


@pytest.mark.parametrize("member_type", [
    tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE,
])
def test_safe_extract_tar_rejects_links_and_special_files(tmp_path, member_type):
    info = tarfile.TarInfo("bad-entry")
    info.type = member_type
    info.linkname = "outside" if member_type != tarfile.FIFOTYPE else ""
    archive = _archive(tmp_path, [(info, b"")])
    destination = tmp_path / "extract"
    destination.mkdir()

    with tarfile.open(archive) as stream:
        with pytest.raises(RuntimeError, match="unsupported archive member"):
            build.safe_extract_tar(stream, destination)


def test_hash_helpers_are_sha256(tmp_path):
    data = b"security fixture"
    assert build.sha256_bytes(data) == (
        "e029e559fb16a5d205decc4fc424ecc89923e1e78c7241834299d22376f1abca")
    filename = tmp_path / "x"
    filename.write_bytes(data)
    assert build.sha256_file(filename) == build.sha256_bytes(data)


def test_transform_controls_is_pinned_in_asset_manifest():
    spec = build.ASSET_FILES["addons/controls/TransformControls.js"]

    assert spec["url"] == (
        f"https://cdn.jsdelivr.net/npm/three@{build.THREE_VERSION}/"
        "examples/jsm/controls/TransformControls.js")
    assert spec["sha256"] == (
        "151befe25bb0d68626f9a6b033625b7b0cf6848e39ba71623b7bed8e3df565d6")


def test_pyinstaller_command_bundles_third_party_notices(monkeypatch):
    commands = []
    monkeypatch.setattr(build, "write_baked_features", lambda _features: None)
    monkeypatch.setattr(build, "clean_baked_features", lambda: None)
    monkeypatch.setattr(build, "write_version_file", lambda: "version.txt")
    monkeypatch.setattr(build, "prepare_packaged_assets", lambda _destination: None)
    monkeypatch.setattr(build, "run", lambda command: commands.append(command))

    build.build(python="python", onedir=True, console=True)

    command = commands[0]
    notice_data = f"{build.THIRD_PARTY_NOTICES}{os.pathsep}."
    first_data = command.index("--add-data")
    notice_index = command.index("--add-data", first_data + 1)
    assert command[notice_index:notice_index + 2] == [
        "--add-data", notice_data]
    for source, target in ((build.GAME_PROFILES, "profiles"), (build.GAME_FORMATS, "format_profiles")):
        data = f"{source}{os.pathsep}{os.path.join('core', 'games', target)}"
        assert any(command[index:index + 2] == ["--add-data", data]
                   for index in range(len(command) - 1))
    assert not any(command[index:index + 2] == ["--exclude-module", "numpy"]
                   for index in range(len(command) - 1))
    for name in ("cryptography", "setuptools", "PIL._avif", "PIL.AvifImagePlugin"):
        assert any(command[index:index + 2] == ["--exclude-module", name]
                   for index in range(len(command) - 1))
    specpath_index = command.index("--specpath")
    assert command[specpath_index:specpath_index + 2] == [
        "--specpath", os.path.join(build.HERE, "build")]
    metadata_index = command.index("--copy-metadata")
    assert command[metadata_index:metadata_index + 2] == ["--copy-metadata", "numpy"]


def test_clean_keeps_other_version_builds(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "HERE", str(tmp_path))
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "x").write_text("work")
    dist = tmp_path / "dist"
    (dist / build.BUILD_NAME).mkdir(parents=True)
    (dist / build.BUILD_NAME / "a").write_text("onedir")
    (dist / (build.BUILD_NAME + ".exe")).write_text("onefile")
    (dist / "OtherApp-0.0.1.exe").write_text("other")
    (tmp_path / f"{build.BUILD_NAME}.spec").write_text("spec")

    build.clean()

    assert not (tmp_path / "build").exists()
    assert not (dist / build.BUILD_NAME).exists()
    assert not (dist / (build.BUILD_NAME + ".exe")).exists()
    assert not (tmp_path / f"{build.BUILD_NAME}.spec").exists()
    assert (dist / "OtherApp-0.0.1.exe").read_text() == "other"


def test_fetch_assets_rejects_tampered_cached_asset(tmp_path, monkeypatch):
    data = b"verified asset" * 100
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "asset.js").write_bytes(b"tampered")
    monkeypatch.setattr(build, "ASSETS", str(assets))
    monkeypatch.setattr(build, "ASSET_FILES", {
        "asset.js": {"url": "https://example.invalid/asset.js",
                      "sha256": build.sha256_bytes(data)},
    })

    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        build.fetch_assets()
    assert (assets / "asset.js").read_bytes() == b"tampered"


def test_fetch_assets_does_not_replace_asset_after_bad_refresh(tmp_path,
                                                                monkeypatch):
    good = b"verified asset" * 100
    bad = b"untrusted asset" * 100
    assets = tmp_path / "assets"
    assets.mkdir()
    destination = assets / "asset.js"
    destination.write_bytes(b"known good")
    monkeypatch.setattr(build, "ASSETS", str(assets))
    monkeypatch.setattr(build, "ASSET_FILES", {
        "asset.js": {"url": "https://example.invalid/asset.js",
                      "sha256": build.sha256_bytes(good)},
    })
    monkeypatch.setattr(build.urllib.request, "urlopen",
                        lambda *args, **kwargs: _Response(bad))

    with pytest.raises(RuntimeError, match="downloaded asset.*SHA-256 mismatch"):
        build.fetch_assets(refresh=True)
    assert destination.read_bytes() == b"known good"


def test_prepare_web_only_verifies_local_application_assets(monkeypatch):
    events = []
    monkeypatch.setattr(build.sys, "argv", ["build.py", "--prepare-web"])
    monkeypatch.setattr(build.os, "chdir", lambda _path: None)
    monkeypatch.setattr(build, "fetch_assets", lambda refresh: events.append(("fetch", refresh)))
    monkeypatch.setattr(build, "verify_assets", lambda: events.append("pins"))
    monkeypatch.setattr(build, "verify_web", lambda: events.append("ui"))
    monkeypatch.setattr(build, "run", lambda *_: pytest.fail("Unexpected helper build"))
    build.main()
    assert events == [("fetch", False), "pins", "ui"]
