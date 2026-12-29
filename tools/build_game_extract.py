"""Build the small direct CUE4Parse helper; never executed by runtime extraction."""

import argparse
import gzip
import hashlib
import io
import json
import os
import re
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
from urllib.request import urlopen
import xml.etree.ElementTree as ET
import zipfile


ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "native/game-extract"
PARSER_COMMIT = "cb909733773daea9015a67f6955d6f2ec24d3629"
VERSION = "direct-32-" + PARSER_COMMIT[:12]
PINS = {
    "keys": (
        "https://raw.githubusercontent.com/yarik0chka/wuwa-keys/21757cc025d5c7660fa4ad485411f4c5e35aa025/keys.json",
        "a7c1e540b93e14b829967c2c5cb7e46d57d6a701cb7087e904ebe1c3f67679b5",
    ),
    "parser": (
        f"https://codeload.github.com/FabianFG/CUE4Parse/zip/{PARSER_COMMIT}",
        "c9e44e1c2ce76d4332d97e75b2d16fb99120a7c521ca24b88c0361402842792f",
    ),
    "acl": (
        "https://codeload.github.com/nfrechette/acl/zip/414689d5cff4286a7898487a46dc5e48005d38da",
        "39b71afe930388067b127d8deaf7cd00021b89b8428d73664af06ae1551a3fda",
    ),
    "rtm": (
        "https://codeload.github.com/nfrechette/rtm/zip/d7982f2b2524feeb322f424b29cf43df30b5d5b7",
        "734c5665f2b49d6213b6e235c20b741aa73c48ca2ffdf390ea11bccf75eb4c19",
    ),
    "oodle": (
        "https://github.com/WorkingRobot/OodleUE/releases/download/2026-06-04-1357/clang-cl-x64-release.zip",
        "37f816a3e8f5a65a11f6defc8c28c0508287602767741ba4803c6a21a62a877b",
    ),
    "zlib": (
        "https://github.com/NotOfficer/Zlib-ng.NET/releases/download/1.0.0/zlib-ng2.dll.gz",
        "e11f814f64821c482fb81c05fb20d9e5a3be0feb0e2f8fd9480d1f341163e2c1",
    ),
    # Microsoft-signed app-local VC++ runtime (vcruntime140.dll 14.42) for the prebuilt
    # Oodle and zlib-ng DLLs, taken from CPython's redistributable embeddable package.
    "vcruntime": (
        "https://www.python.org/ftp/python/3.14.2/python-3.14.2-embed-amd64.zip",
        "f05e28d161c6b15af64a7cb7f08b4a22b3a6b03eee71baee24ea557b3bdd5798",
    ),
}


def download(name, cache):
    url, digest = PINS[name]
    target = cache / (name + ".download")
    if (
        not target.is_file()
        or hashlib.sha256(target.read_bytes()).hexdigest() != digest
    ):
        with urlopen(url, timeout=60) as response:
            data = response.read(128 * 1024 * 1024 + 1)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Pinned {name} download checksum mismatch")
        target.write_bytes(data)
    return target.read_bytes()


def source(name, cache):
    data = download(name, cache)
    destination = cache / name
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for entry in archive.infolist():
            target = (destination / entry.filename.replace("\\", "/")).resolve()
            if (
                not target.is_relative_to(destination.resolve())
                or entry.external_attr >> 16 & 0o170000 == 0o120000
            ):
                raise ValueError("Unsafe source archive member")
        archive.extractall(destination)
    return next(path for path in destination.iterdir() if path.is_dir())


# Windows components every supported system provides. Anything else a helper binary
# imports must ship beside it, so the portable app never needs a runtime install.
SYSTEM_DLLS = frozenset(
    {
        "advapi32.dll",
        "bcrypt.dll",
        "crypt32.dll",
        "dbghelp.dll",
        "fontsub.dll",
        "iphlpapi.dll",
        "kernel32.dll",
        "mscoree.dll",
        "msvcrt.dll",
        "ntdll.dll",
        "ole32.dll",
        "oleaut32.dll",
        "rpcrt4.dll",
        "secur32.dll",
        "shell32.dll",
        "sspicli.dll",
        "ucrtbase.dll",
        "user32.dll",
        "version.dll",
        "winmm.dll",
        "ws2_32.dll",
    }
)


def bundle_vc_runtime(cache, output):
    """Place the pinned app-local VC++ runtime beside the helper's native DLLs."""
    with zipfile.ZipFile(io.BytesIO(download("vcruntime", cache))) as archive:
        (Path(output) / "vcruntime140.dll").write_bytes(
            archive.read("vcruntime140.dll")
        )


def pe_imports(data):
    """DLL names in a PE image's import and delay-import tables."""
    try:
        pe = struct.unpack_from("<I", data, 0x3C)[0]
        if data[pe : pe + 4] != b"PE\0\0":
            raise ValueError("Malformed PE image")
        section_count = struct.unpack_from("<H", data, pe + 6)[0]
        optional_size = struct.unpack_from("<H", data, pe + 20)[0]
        optional = pe + 24
        magic = struct.unpack_from("<H", data, optional)[0]
        if magic == 0x10B:
            directories = optional + 96
        elif magic == 0x20B:
            directories = optional + 112
        else:
            raise ValueError("Malformed PE image")
        sections = []
        table = optional + optional_size
        for index in range(section_count):
            _, virtual_size, virtual_address, raw_size, raw_pointer = (
                struct.unpack_from("<8sIIII", data, table + 40 * index)
            )
            sections.append((virtual_address, max(virtual_size, raw_size), raw_pointer))

        def offset(rva):
            for start, span, raw_pointer in sections:
                if start <= rva < start + span:
                    return rva - start + raw_pointer
            raise ValueError("Malformed PE image")

        names = []
        for directory, stride, name_field in ((1, 20, 12), (13, 32, 4)):
            rva = struct.unpack_from("<I", data, directories + 8 * directory)[0]
            if not rva:
                continue
            position = offset(rva)
            while True:
                name_rva = struct.unpack_from("<I", data, position + name_field)[0]
                if not name_rva:
                    break
                start = offset(name_rva)
                end = data.index(b"\0", start)
                names.append(data[start:end].decode("ascii"))
                position += stride
        return names
    except (struct.error, IndexError, UnicodeDecodeError) as error:
        raise ValueError("Malformed PE image") from error


def check_native_imports(output):
    """Fail the build when a helper binary needs a DLL that is neither bundled nor Windows."""
    output = Path(output)
    # Windows resolves dependencies from the executable's directory, so only top-level files count.
    bundled = {path.name.lower() for path in output.iterdir() if path.is_file()}
    unresolved = {}
    for path in sorted(output.rglob("*")):
        if path.suffix.lower() not in (".dll", ".exe") or not path.is_file():
            continue
        missing = sorted(
            {
                name
                for name in pe_imports(path.read_bytes())
                if name.lower() not in bundled
                and name.lower() not in SYSTEM_DLLS
                and not name.lower().startswith(("api-ms-win-", "ext-ms-"))
            },
            key=str.lower,
        )
        if missing:
            unresolved[path.relative_to(output).as_posix()] = missing
    if unresolved:
        raise ValueError(
            "Helper binaries import DLLs that are neither bundled nor part of Windows: "
            + "; ".join(
                f"{file}: {', '.join(names)}" for file, names in unresolved.items()
            )
        )


def run(command, **options):
    subprocess.run([str(part) for part in command], check=True, **options)


class MissingDotnetSdk(RuntimeError):
    """A required build prerequisite is unavailable."""


def resolve_dotnet(project, requested="dotnet"):
    """Verify the SDK selected by .NET under the project's global.json policy."""
    version = json.loads((project / "global.json").read_text(encoding="utf-8"))["sdk"][
        "version"
    ]
    resolved = shutil.which(str(requested))
    if resolved:
        resolved = str(Path(resolved).resolve())
        try:
            result = subprocess.run(
                [resolved, "--version"],
                cwd=project,
                capture_output=True,
                text=True,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                env={**os.environ, "DOTNET_CLI_TELEMETRY_OPTOUT": "1"},
            )
        except (OSError, subprocess.TimeoutExpired):
            result = None
        if (
            result is not None
            and result.returncode == 0
            and re.fullmatch(r"\d+\.\d+\.\d+", result.stdout.strip())
            and tuple(map(int, result.stdout.strip().split(".")))
            >= tuple(map(int, version.split(".")))
        ):
            selected = result.stdout.strip()
            print(f"Using .NET SDK {selected}: {resolved}", flush=True)
            return resolved
    raise MissingDotnetSdk(
        f".NET SDK {version} or a newer stable SDK allowed by global.json is required to build the native helpers. "
        "Install a compatible SDK and make dotnet available on PATH, or pass --dotnet <path-to-dotnet>. "
        "A runtime-only installation or an older SDK cannot build the helpers."
    )


def sdk_version(dotnet, project):
    """Return the SDK version .NET selects in *project* (part of the build inputs)."""
    result = subprocess.run(
        [str(dotnet), "--version"],
        cwd=project,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env={**os.environ, "DOTNET_CLI_TELEMETRY_OPTOUT": "1"},
    )
    return result.stdout.strip()


def inputs_fingerprint(project, sdk, scripts=()):
    """Digest everything that determines a helper publish.

    Covers the project's sources and dependency locks, the pinned upstream
    downloads, the build scripts and bundled notices, and the selected SDK.
    Build outputs (bin/obj) and the lock copies restore writes are excluded.
    """
    project = Path(project)
    digest = hashlib.sha256()
    digest.update(json.dumps({"sdk": sdk, "pins": PINS}, sort_keys=True).encode())
    named = [
        ("tool:" + Path(path).name, Path(path))
        for path in (Path(__file__), *scripts, ROOT / "docs/THIRD_PARTY_NOTICES.md")
    ]
    for path in sorted(project.rglob("*")):
        relative = path.relative_to(project)
        if (
            path.is_file()
            and not {"bin", "obj"} & set(relative.parts[:-1])
            and not path.name.endswith("packages.lock.json")
        ):
            named.append((relative.as_posix(), path))
    for name, path in named:
        digest.update(
            name.encode()
            + b"\0"
            + hashlib.sha256(path.read_bytes()).hexdigest().encode()
            + b"\n"
        )
    return digest.hexdigest()


def up_to_date(destination, fingerprint, verify_format=False):
    """True when *destination* holds an intact publish built from *fingerprint*."""
    destination = Path(destination)
    try:
        manifest = json.loads(
            (destination / "runtime.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return False
    if not isinstance(manifest, dict):
        return False
    files = manifest.get("files")
    if (
        manifest.get("inputs") != fingerprint
        or not isinstance(files, dict)
        or not files
        or (verify_format and manifest.get("format_verified") is not True)
    ):
        return False
    root = destination.resolve()
    for relative, expected in files.items():
        path = (destination / relative).resolve()
        if (
            not path.is_relative_to(root)
            or not path.is_file()
            or hashlib.sha256(path.read_bytes()).hexdigest() != expected
        ):
            return False
    return True


def dependency_notices(package_cache, output):
    """Keep upstream license texts and package metadata alongside the helper."""
    notices = output / "licenses/packages"
    inventory = []
    for package in sorted(package_cache.glob("*/*/*.nupkg")):
        with zipfile.ZipFile(package) as archive:
            spec_name = next(
                name for name in archive.namelist() if name.endswith(".nuspec")
            )
            spec = ET.fromstring(archive.read(spec_name))
            metadata = next(node for node in spec if node.tag.endswith("metadata"))
            fields = {node.tag.rsplit("}", 1)[-1]: node.text for node in metadata}
            identity = fields["id"] + "-" + fields["version"]
            directory = notices / identity
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "package.nuspec").write_bytes(archive.read(spec_name))
            for name in archive.namelist():
                leaf = Path(name).name
                if any(
                    term in leaf.lower() for term in ("license", "notice", "copying")
                ):
                    (directory / leaf).write_bytes(archive.read(name))
            inventory.append(
                {
                    key: fields.get(key)
                    for key in ("id", "version", "license", "licenseUrl", "projectUrl")
                }
            )
    (output / "licenses/packages.json").write_text(
        json.dumps(inventory, indent=2) + "\n", encoding="utf-8"
    )


def build(dotnet="dotnet", *, update_locks=False, verify_format=False, force=False):
    dotnet = resolve_dotnet(PROJECT, dotnet)
    sdk = sdk_version(dotnet, PROJECT)
    destination = ROOT / "src/assets/game-extract"
    if not (force or update_locks) and up_to_date(
        destination, inputs_fingerprint(PROJECT, sdk), verify_format
    ):
        print(f"Helper {VERSION} is up to date; skipping rebuild", flush=True)
        return
    cache = ROOT / ".quality-reports/game-extract-build"
    cache.mkdir(parents=True, exist_ok=True)
    parser, acl, rtm = (source(name, cache) for name in ("parser", "acl", "rtm"))
    # Standalone mods do not ship the engine script table. Allow a provider to
    # supply only the standard classes it can identify by their script imports.
    for name, before, after in (
        # Let the helper inspect only the inline material tail the parser skips.
        # Do not enable full shader deserialization or retain bytecode on exports.
        (
            "UE4/Assets/Exports/Material/UMaterialInterface.cs",
            "public bool bUseMobileSpecular;",
            "public static Func<FAssetArchive, long, string[][]>? ReadTextureUniforms;\n"
            "    public string[][]? TextureUniforms;\n"
            "    public bool bUseMobileSpecular;",
        ),
        *(
            (
                f"UE4/Assets/Exports/Material/{kind}.cs",
                "Ar.Position = validPos;",
                "TextureUniforms = ReadTextureUniforms?.Invoke(Ar, validPos);\n"
                "                Ar.Position = validPos;",
            )
            for kind in ("UMaterial", "UMaterialInstance")
        ),
        # Keep the package identity even when the imported file is not mounted.
        (
            "UE4/Assets/IoPackage.cs",
            "public readonly FPackageObjectIndex[] ImportMap;",
            "public readonly FPackageObjectIndex[] ImportMap;\n"
            "    public readonly FPackageId[] ImportedPackageIds;",
        ),
        (
            "UE4/Assets/IoPackage.cs",
            "ImportedPackages = new Lazy<IoPackage?[]>(() =>",
            "ImportedPackageIds = importedPackageIds;\n"
            "        ImportedPackages = new Lazy<IoPackage?[]>(() =>",
        ),
        (
            "UE4/IO/IoGlobalData.cs",
            "public IoGlobalData(IoStoreReader globalReader)",
            "public IoGlobalData(FNameEntrySerialized[] names) => GlobalNameMap = names;\n"
            "    public IoGlobalData(IoStoreReader globalReader)",
        ),
        (
            "FileProvider/Vfs/AbstractVfsFileProvider.cs",
            "public IoGlobalData? GlobalData { get; private set; }",
            "public IoGlobalData? GlobalData { get; protected set; }",
        ),
    ):
        target = parser / "CUE4Parse" / name
        original = target.read_text(encoding="utf-8")
        if original.count(before) != 1:
            raise ValueError(f"Pinned parser contract changed in {name}")
        target.write_text(original.replace(before, after), encoding="utf-8")
    # Expose the decoder's original additive samples before it bakes them onto
    # a reference animation. Ordinary exporters retain their original behavior.
    converter = parser / "CUE4Parse-Conversion/Legacy/AnimConverter.cs"
    code = converter.read_text(encoding="utf-8")
    for before, after in (
        (
            "private static CAnimSequence ConvertSequence(this UAnimSequence animSequence, USkeleton skeleton)",
            "public static CAnimSequence ConvertSequence(this UAnimSequence animSequence, USkeleton skeleton, bool rawLayer = false)",
        ),
        (
            "if (animSequence.IsValidAdditive()) animSeq = animSeq.ConvertAdditive(skeleton);",
            "if (!rawLayer && animSequence.IsValidAdditive()) animSeq = animSeq.ConvertAdditive(skeleton);",
        ),
    ):
        if code.count(before) != 1:
            raise ValueError("Pinned parser additive conversion contract changed")
        code = code.replace(before, after)
    converter.write_text(code, encoding="utf-8")
    # The viewer uses the package store and redirects, but does not consume
    # the trailing soft-reference table. Let an archive profile omit that table.
    container_header = parser / "CUE4Parse/UE4/IO/Objects/FIoContainerHeader.cs"
    header_source = container_header.read_text(encoding="utf-8")
    marker = (
        "            if (Version == EIoContainerHeaderVersion.SoftPackageReferences)"
    )
    if header_source.count(marker) != 1:
        raise ValueError(
            "Pinned parser container header no longer matches the soft-reference option"
        )
    container_header.write_text(
        header_source.replace(
            marker,
            "            if (Version == EIoContainerHeaderVersion.SoftPackageReferences\n"
            '                && Ar.Versions.Options.GetValueOrDefault("IoStore.ReadContainerSoftReferences", true))',
        ),
        encoding="utf-8",
    )
    environment = {
        **os.environ,
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
        "DOTNET_CLI_HOME": str(cache / "dotnet-home"),
        "NUGET_PACKAGES": str(cache / "nuget"),
        "CUE4ParseRoot": str(parser),
    }
    # Preserve the established wrapper's security patch without changing parser code.
    # Upstream compiler warnings are silenced so the build log stays readable; package
    # vulnerability advisories (NU19xx) are not compiler warnings and remain visible.
    (parser / "Directory.Build.targets").write_text(
        "<Project><PropertyGroup><WarningLevel>0</WarningLevel>"
        "<RunAnalyzers>false</RunAnalyzers></PropertyGroup>"
        '<ItemGroup><PackageReference Include="Microsoft.Bcl.Memory" '
        'VersionOverride="9.0.14" /></ItemGroup></Project>\n',
        encoding="utf-8",
    )
    projects = {
        "viewer": PROJECT,
        "parser": parser / "CUE4Parse",
        "conversion": parser / "CUE4Parse-Conversion",
    }
    locks = PROJECT / "locks"
    for name, directory in projects.items():
        if not update_locks:
            shutil.copyfile(locks / (name + ".json"), directory / "packages.lock.json")
    properties = [
        f"-p:CUE4ParseRoot={parser}",
        "-p:CUE4PARSE_SKIP_NATIVE=true",
        "-p:RestorePackagesWithLockFile=true",
    ]
    run(
        [dotnet, "restore", *properties, *([] if update_locks else ["--locked-mode"])],
        cwd=PROJECT,
        env=environment,
    )
    if update_locks:
        locks.mkdir(exist_ok=True)
        for name, directory in projects.items():
            (locks / (name + ".json")).write_text(
                (directory / "packages.lock.json").read_text(encoding="utf-8").rstrip()
                + "\n",
                encoding="utf-8",
                newline="\n",
            )
    if verify_format:
        run(
            [
                dotnet,
                "format",
                "whitespace",
                "--no-restore",
                "--verify-no-changes",
                "--include",
                "Program.cs",
                "ArchiveProvider.cs",
                "TextureUniforms.cs",
            ],
            cwd=PROJECT,
            env=environment,
        )
    decoder = cache / "decoder"
    run(
        [
            "cmake",
            "-S",
            PROJECT / "decoder",
            "-B",
            decoder,
            f"-DPARSER={parser}",
            f"-DACL={acl}",
            f"-DRTM={rtm}",
        ]
    )
    run(["cmake", "--build", decoder, "--config", "Release"])
    output = Path(tempfile.mkdtemp(prefix="publish-", dir=cache))
    run(
        [dotnet, "publish", "-c", "Release", "--no-restore", "-o", output, *properties],
        cwd=PROJECT,
        env=environment,
    )
    native = next(decoder.rglob("CUE4Parse-Natives.dll"))
    shutil.copyfile(native, output / native.name)
    with zipfile.ZipFile(io.BytesIO(download("oodle", cache))) as archive:
        (output / "oodle-data-shared.dll").write_bytes(
            archive.read("bin/oodle-data-shared.dll")
        )
    (output / "zlib-ng2.dll").write_bytes(gzip.decompress(download("zlib", cache)))
    bundle_vc_runtime(cache, output)
    (output / "keys.json").write_bytes(download("keys", cache))
    notices = output / "licenses"
    notices.mkdir(exist_ok=True)
    for name, directory in (("CUE4Parse", parser), ("ACL", acl), ("RTM", rtm)):
        license_file = next(directory.glob("LICENSE*"))
        shutil.copyfile(license_file, notices / (name + "-LICENSE.txt"))
    shutil.copyfile(
        ROOT / "docs/THIRD_PARTY_NOTICES.md", notices / "THIRD_PARTY_NOTICES.md"
    )
    dependency_notices(Path(environment["NUGET_PACKAGES"]), output)
    check_native_imports(output)
    run([output / "ModViewer.GameExtract.exe", "--self-test"])
    files = {
        path.relative_to(output).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in sorted(output.rglob("*"))
        if path.is_file() and path.name != "runtime.json"
    }
    (output / "runtime.json").write_text(
        json.dumps(
            {
                "version": VERSION,
                "parser": PARSER_COMMIT,
                "inputs": inputs_fingerprint(PROJECT, sdk),
                "format_verified": bool(verify_format),
                "files": files,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    # Replace only this generated asset directory after all build checks pass.
    if not destination.resolve().is_relative_to(ROOT.resolve()):
        raise ValueError("Generated helper directory escaped the workspace")
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(output, destination)
    print(f"Built {VERSION}: {len(files)} bundled files")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dotnet", default="dotnet")
    ap.add_argument(
        "--update-locks",
        action="store_true",
        help="explicit dependency-lock maintenance",
    )
    ap.add_argument("--verify-format", action="store_true")
    ap.add_argument(
        "--check-sdk",
        action="store_true",
        help="check the required SDK without building",
    )
    ap.add_argument(
        "--force",
        action="store_true",
        help="rebuild even when the published helper matches its inputs",
    )
    args = ap.parse_args()
    try:
        if args.check_sdk:
            resolve_dotnet(PROJECT, args.dotnet)
        else:
            build(
                args.dotnet,
                update_locks=args.update_locks,
                verify_format=args.verify_format,
                force=args.force,
            )
    except MissingDotnetSdk as error:
        ap.exit(1, f"[build] WARNING: {error}\n")


if __name__ == "__main__":
    main()
