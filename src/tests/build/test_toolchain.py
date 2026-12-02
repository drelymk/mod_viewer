"""Portable build prerequisite checks and explicit SDK selection."""

import hashlib
import importlib.util
import json
import re
from pathlib import Path
import struct
import subprocess
import sys
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("installed,explicit,expected", [
    ("10.0.100", None, "installed"),
    (None, None, None),
    ("10.0.101", None, "installed"),
    ("11.0.100", None, "installed"),
    ("9.0.100", None, None),
    ("11.0.100-preview.1", None, None),
    (None, "10.0.100", "explicit"),
    ("10.0.100", "10.0.101", "explicit"),
    ("11.0.100", "9.0.100", None),
])
def test_native_sdk_selection_accepts_stable_roll_forward_and_explicit_override(
        tmp_path, monkeypatch, installed, explicit, expected):
    script = Path(__file__).resolve().parents[3] / "tools/build_game_extract.py"
    spec = importlib.util.spec_from_file_location("native_sdk_build", script)
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    (project / "global.json").write_text(json.dumps(dict(sdk=dict(version="10.0.100", rollForward="major", allowPrerelease=False))))
    name = "dotnet.exe" if builder.os.name == "nt" else "dotnet"
    executables = dict(installed=tmp_path / "installed" / name,
                       portable=tmp_path / ".quality-reports/toolchains/dotnet-10.0.100" / name,
                       explicit=tmp_path / "chosen-sdk" / name)
    # An existing local SDK cache must never become an implicit prerequisite.
    executables["portable"].parent.mkdir(parents=True)
    executables["portable"].write_bytes(b"unused cached SDK")
    versions = {str(executables[key]): version for key, version in
                (("installed", installed), ("portable", "10.0.100"), ("explicit", explicit))}
    probes = []
    def which(candidate):
        return str(executables["installed"]) if candidate == "dotnet" else candidate if candidate in versions else None
    def probe(command, **options):
        assert command[1:] == ["--version"] and options["cwd"] == project
        probes.append(command[0])
        version = versions[command[0]]
        return SimpleNamespace(returncode=0 if version else 2147516561, stdout=(version or "") + "\n")
    monkeypatch.setattr(builder.shutil, "which", which)
    monkeypatch.setattr(builder.subprocess, "run", probe)
    requested = str(executables["explicit"]) if explicit else "dotnet"
    if expected:
        assert builder.resolve_dotnet(project, requested) == str(executables[expected])
    else:
        with pytest.raises(builder.MissingDotnetSdk, match=".NET SDK 10.0.100 or a newer stable SDK"):
            builder.resolve_dotnet(project, requested)
    assert str(executables["portable"]) not in probes
    if explicit:
        assert probes == [str(executables["explicit"])]


@pytest.mark.parametrize("script,arguments", [
    ("tools/build_game_extract.py", []),
    ("tools/build_game_extract.py", ["--check-sdk"]),
    ("tools/build_zzz_extract.py", []),
    ("tools/build_zzz_extract.py", ["--check-sdk"]),
    ("src/build.py", []),
])
def test_missing_sdk_cli_warns_before_build_work(tmp_path, script, arguments):
    root = Path(__file__).resolve().parents[3]
    result = subprocess.run([sys.executable, str(root / script), *arguments,
                             "--dotnet", str(tmp_path / "missing-sdk" / "dotnet")],
                            cwd=tmp_path, capture_output=True, text=True, timeout=30)
    message = result.stdout + result.stderr
    assert result.returncode == 1
    assert "WARNING:" in message and ".NET SDK 10.0.100 or a newer stable SDK" in message
    assert "Install a compatible SDK" in message and "PATH" in message
    assert "Traceback" not in message and "pip install" not in message
    assert "Determining projects to restore" not in message


def test_helper_rebuild_skips_only_unchanged_intact_publish(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[3] / "tools/build_game_extract.py"
    spec = importlib.util.spec_from_file_location("helper_rebuild_build", script)
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/THIRD_PARTY_NOTICES.md").write_text("notices")
    project = tmp_path / "project"
    (project / "locks").mkdir(parents=True)
    program = project / "Program.cs"
    lock = project / "locks/viewer.json"
    program.write_text("original source")
    lock.write_text("original lock")

    def fingerprint(sdk="10.0.100"):
        return builder.inputs_fingerprint(project, sdk)

    original = fingerprint()
    assert fingerprint() == original

    # Build outputs and restored lock copies must not invalidate the helper.
    (project / "bin").mkdir()
    (project / "bin/out.dll").write_text("binary")
    (project / "obj").mkdir()
    (project / "obj/x.cache").write_text("cache")
    (project / "packages.lock.json").write_text("restored lock")
    assert fingerprint() == original

    # Each real input changes the fingerprint on its own.
    program.write_text("edited source")
    edited_source = fingerprint()
    assert edited_source != original
    program.write_text("original source")
    lock.write_text("edited lock")
    edited_lock = fingerprint()
    assert edited_lock not in (original, edited_source)
    lock.write_text("original lock")
    assert fingerprint() == original
    assert fingerprint("10.0.101") != original

    dest = tmp_path / "publish"
    dest.mkdir()
    helper = dest / "Helper.dll"
    helper.write_bytes(b"helper bytes")
    (tmp_path / "escape.dll").write_bytes(b"outside")

    def write_manifest(**overrides):
        files = {"Helper.dll": hashlib.sha256(b"helper bytes").hexdigest()}
        manifest = dict(version="v", parser="p", inputs=original,
                        format_verified=False, files=files)
        manifest.update(overrides)
        (dest / "runtime.json").write_text(json.dumps(manifest))

    write_manifest()
    assert builder.up_to_date(dest, original) is True
    assert builder.up_to_date(dest, original, verify_format=True) is False
    assert builder.up_to_date(dest, "other") is False

    write_manifest(files={"../escape.dll": hashlib.sha256(b"outside").hexdigest()})
    assert builder.up_to_date(dest, original) is False
    write_manifest()

    helper.write_bytes(b"tampered bytes")
    assert builder.up_to_date(dest, original) is False
    helper.write_bytes(b"helper bytes")

    (dest / "runtime.json").unlink()
    assert builder.up_to_date(dest, original) is False
    (dest / "runtime.json").write_text("[]")
    assert builder.up_to_date(dest, original) is False


def _pe(imports, delay=()):
    """Minimal PE32+ image whose import and delay-import tables name the given DLLs."""
    image = bytearray(0x600)
    image[0:2] = b"MZ"
    struct.pack_into("<I", image, 0x3C, 0x40)
    image[0x40:0x44] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", image, 0x44, 0x8664, 1, 0, 0, 0, 240, 0x22)
    optional = 0x58
    struct.pack_into("<H", image, optional, 0x20B)
    struct.pack_into("<I", image, optional + 108, 16)
    directories = optional + 112
    # Section-relative layout: import descriptors at 0x000, delay descriptors at 0x100, names at 0x200.
    section = bytearray(0x400)
    names = {}
    cursor = 0x200
    for name in (*imports, *delay):
        encoded = name.encode("ascii") + b"\0"
        section[cursor:cursor + len(encoded)] = encoded
        names[name] = 0x1000 + cursor
        cursor += len(encoded)
    for index, name in enumerate(imports):
        struct.pack_into("<I", section, 20 * index + 12, names[name])
    for index, name in enumerate(delay):
        struct.pack_into("<II", section, 0x100 + 32 * index, 1, names[name])
    struct.pack_into("<II", image, directories + 8 * 1, 0x1000, 20 * (len(imports) + 1))
    if delay:
        struct.pack_into("<II", image, directories + 8 * 13, 0x1100, 32 * (len(delay) + 1))
    struct.pack_into("<8sIIII", image, optional + 240, b".idata\0\0", 0x400, 0x1000, 0x400, 0x200)
    image[0x200:0x600] = section
    return bytes(image)


@pytest.mark.parametrize("files,expected", [
    pytest.param({"helper.exe": (["Native.dll", "KERNEL32.dll"], ()),
                  "native.dll": (["api-ms-win-crt-runtime-l1-1-0.dll"], ())},
                 None, id="bundled-dependency-resolves"),
    pytest.param({"helper.exe": (["oodle.dll"], ()),
                  "oodle.dll": (["VCRUNTIME140.dll"], ())},
                 "oodle.dll: VCRUNTIME140.dll", id="missing-vc-runtime-fails"),
    pytest.param({"helper.exe": ([], ["custom.dll"])},
                 "helper.exe: custom.dll", id="delay-import-counts"),
    pytest.param({"helper.exe": (["oodle.dll"], ()),
                  "oodle.dll": (["VCRUNTIME140.dll"], ()),
                  "vcruntime140.dll": (["KERNEL32.dll"], ())},
                 None, id="bundled-vcruntime-satisfies-import"),
])
def test_helper_import_scan_requires_bundled_or_windows_dependencies(tmp_path, files, expected):
    script = Path(__file__).resolve().parents[3] / "tools/build_game_extract.py"
    spec = importlib.util.spec_from_file_location("native_import_scan_build", script)
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    for name, (imports, delay) in files.items():
        (tmp_path / name).write_bytes(_pe(imports, delay))
    if expected is None:
        builder.check_native_imports(tmp_path)
    else:
        with pytest.raises(ValueError, match=re.escape(expected)):
            builder.check_native_imports(tmp_path)
    with pytest.raises(ValueError):
        builder.pe_imports(b"MZ" + b"\0" * 62)
