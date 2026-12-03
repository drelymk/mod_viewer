"""
Build 3DMigoto Mod Viewer into a standalone portable app.
---------------------------------------------------------
Produces a self-contained executable that needs no Python install and, because
Three.js is vendored, no internet connection.

    py -3 build.py                # single-file portable .exe (default)
    py -3 build.py --onedir       # folder build (much faster startup)
    py -3 build.py --skip-deps    # don't touch pip
    py -3 build.py --refresh-assets   # re-download pinned browser assets
    py -3 build.py --rebuild-bootloader   # recompile PyInstaller's bootloader
    py -3 build.py --rebuild-helpers   # rebuild native helpers even if unchanged

--rebuild-bootloader compiles PyInstaller's bootloader from source in an
isolated venv. The stock prebuilt bootloader is byte-identical across every
PyInstaller app in the world, so antivirus heuristics key on it; a locally
compiled one usually clears those false positives. Requires a C compiler
(MinGW-w64 gcc or MSVC).

Output lands in dist/.
"""

import argparse
import configparser
import glob
import hashlib
import importlib.util
import ntpath
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

_STARTED = time.monotonic()

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from app.settings.paths import APP_VERSION

ASSETS = os.path.join(HERE, "assets")
WEB = os.path.join(HERE, "web")
GAME_PROFILES = os.path.join(HERE, "core", "games", "profiles")
GAME_FORMATS = os.path.join(HERE, "core", "games", "format_profiles")
THIRD_PARTY_NOTICES = os.path.join(HERE, "..", "docs", "THIRD_PARTY_NOTICES.md")
FEATURES_FILE = os.path.join(HERE, "features.ini")
# Generated at build time from FEATURES_FILE and deleted again right after --
# see resolve_features()/write_baked_features()/clean_baked_features(). Never
# bundled as data and never committed (see .gitignore): the resolved flags are
# compiled into the exe as ordinary Python code instead of shipping
# features.ini itself, so there's no plain, end-user-editable config file
# sitting next to a distributed build.
BAKED_FEATURES_MODULE = os.path.join(
    HERE, "app", "settings", "_baked_features.py")
# Last packed native-helper archive, keyed by its inputs (see prepare_packaged_assets).
PACKED_HELPERS_CACHE = os.path.join(HERE, "..", ".quality-reports", "packed-helpers")
APP_NAME = "3DMigotoModViewer"
APP_PUBLISHER = "3DMigoto Mod Viewer"
APP_DESCRIPTION = "3DMigoto Mod Viewer - preview mod meshes in 3D"
ENTRY = "viewer_app.py"
# Actual PyInstaller --name / dist/ output name -- version is baked into the
# build folder and exe filename so more than one build can sit in dist/ at once.
BUILD_NAME = f"{APP_NAME}-{APP_VERSION}"
REQUIREMENTS_FILE = os.path.join(HERE, "requirements.txt")
MIN_PYTHON = (3, 10, 1)

# Modules PyInstaller would otherwise collect but the app never uses. Each entry
# is only reachable through an optional code path:
#   cryptography -- pywebview's ssl=True certificate generation (we serve plain localhost)
#   setuptools/pkg_resources -- cffi's compile-time shim; clr_loader only uses cffi at runtime
#   PIL.AvifImagePlugin/PIL._avif -- AVIF codec (~7.5 MB); Pillow skips plugins that fail to import
EXCLUDED_MODULES = ("tkinter", "matplotlib", "pytest", "cryptography", "setuptools",
                    "pkg_resources", "PIL.AvifImagePlugin", "PIL._avif")

# Pinned so the compiled bootloader always matches the PyInstaller doing the
# packaging — a mismatch produces subtly broken executables.
PYINSTALLER_VERSION = "6.21.0"
PYINSTALLER_SDIST_SHA256 = (
    "bb9fab705983e393a2d1cac77d6972513057ad800215fd861dc15ff5272e98fd")

# Venv used only for --rebuild-bootloader, so patching PyInstaller's bootloader
# never touches the user's system Python.
VENV_DIR = os.path.join(HERE, ".venv-build")

# Kept in sync with THREE_VERSION in app/runtime/server.py. The layout below mirrors the
# CDN so the import map can resolve the WebGPU and TSL entry points entirely
# offline.
THREE_VERSION = "0.186.1"
ASSET_FILES = {
    "addons/exporters/GLTFExporter.js": {
        "url": f"https://cdn.jsdelivr.net/npm/three@{THREE_VERSION}/examples/jsm/exporters/GLTFExporter.js",
        "sha256": "d766b04f233fa8bc72bfaebacaac5ecb832c30ca3695ce8d84bbb7dccccdc842",
    },
    "three.core.js": {
        "url": f"https://cdn.jsdelivr.net/npm/three@{THREE_VERSION}/build/three.core.js",
        "sha256": "9edde002b066a9a05676a6127f67735b62baf399bdea529f2f7e31657da769e6",
    },
    "three.webgpu.js": {
        "url": f"https://cdn.jsdelivr.net/npm/three@{THREE_VERSION}/build/three.webgpu.js",
        "sha256": "15cfce5c653541704fd9a3463c39d3e8b854bb6265ccd854d7cfe74090625cc6",
    },
    "three.tsl.js": {
        "url": f"https://cdn.jsdelivr.net/npm/three@{THREE_VERSION}/build/three.tsl.js",
        "sha256": "6e6b92d8ce467818944f73815a96abadc6392fb34de577d479a23810b6aeeed0",
    },
    "addons/controls/ArcballControls.js": {
        "url": f"https://cdn.jsdelivr.net/npm/three@{THREE_VERSION}/examples/jsm/controls/ArcballControls.js",
        "sha256": "5212985773f5d460c8e091d7ab6ff6ef886afd92536b3269686e364955af0ccd",
    },
    "addons/controls/TransformControls.js": {
        "url": f"https://cdn.jsdelivr.net/npm/three@{THREE_VERSION}/examples/jsm/controls/TransformControls.js",
        "sha256": "151befe25bb0d68626f9a6b033625b7b0cf6848e39ba71623b7bed8e3df565d6",
    },
    "addons/objects/SkyMesh.js": {
        "url": f"https://cdn.jsdelivr.net/npm/three@{THREE_VERSION}/examples/jsm/objects/SkyMesh.js",
        "sha256": "453215002329fa8a84920045898fcb7c274795992eb6fba43576f41cfacd8585",
    },
    "addons/tsl/display/SSAONode.js": {
        "url": f"https://cdn.jsdelivr.net/npm/three@{THREE_VERSION}/examples/jsm/tsl/display/SSAONode.js",
        "sha256": "50221225f9f337028e1a2b951962e44dc9a6fbf435f86fb4361d79cc0ca8717a",
    },
    "addons/tsl/display/depthAwareBlur.js": {
        "url": f"https://cdn.jsdelivr.net/npm/three@{THREE_VERSION}/examples/jsm/tsl/display/depthAwareBlur.js",
        "sha256": "63adcf205b903ca202a0a2c3b0ed4d230ddac1e761b580e76e23ab3ed18cf80e",
    },
    "addons/tsl/display/BloomNode.js": {
        "url": f"https://cdn.jsdelivr.net/npm/three@{THREE_VERSION}/examples/jsm/tsl/display/BloomNode.js",
        "sha256": "f28a279656a37cf44bc09e45fd2de5df93a17cffad77f6da0a5bcd979cfd6525",
    },
    "LICENSE": {
        "url": f"https://cdn.jsdelivr.net/npm/three@{THREE_VERSION}/LICENSE",
        "sha256": "8b378ebe60e2fe500158cb0ac71cb5e8b7d92953c2abcc63a0eb90499653b5bc",
    },
}

def log(msg):
    print(f"[build] [{time.monotonic() - _STARTED:5.0f}s] {msg}", flush=True)


def run(cmd, env=None, cwd=None):
    log(" ".join(cmd))
    subprocess.check_call(cmd, env=env, cwd=cwd)


def install_deps():
    run([sys.executable, "-m", "pip", "install", "--upgrade", "-r",
         REQUIREMENTS_FILE])
    run([sys.executable, "-m", "pip", "install",
         f"pyinstaller=={PYINSTALLER_VERSION}"])


def sha256_bytes(data):
    """Return the lowercase SHA-256 digest for an in-memory artifact."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    """Return the lowercase SHA-256 digest for a file."""
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_path(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def _within_path(target, root):
    try:
        return os.path.commonpath([target, root]) == root
    except ValueError:
        return False


def safe_extract_tar(tar, destination):
    """Extract only regular files and directories under *destination*."""
    root = _canonical_path(destination)
    for member in tar.getmembers():
        name = member.name
        if (os.path.isabs(name) or ntpath.isabs(name)
                or os.path.splitdrive(name)[0]
                or ntpath.splitdrive(name)[0]):
            raise RuntimeError(f"unsafe archive member: {name!r}")

        # Validate both separators so a Windows archive cannot smuggle a
        # traversal through a POSIX build host, or vice versa.
        normalized_name = name.replace("\\", "/")
        target = _canonical_path(os.path.join(root, normalized_name))
        if not _within_path(target, root):
            raise RuntimeError(f"unsafe archive member: {name!r}")

        if (member.issym() or member.islnk() or member.isdev()
                or not (member.isfile() or member.isdir())):
            raise RuntimeError(f"unsupported archive member: {name!r}")

        # Some PyInstaller test fixtures contain names Windows cannot create.
        # All security checks above must happen before this compatibility path.
        try:
            tar.extract(member, destination)
        except (OSError, ValueError):
            continue


# ── Bootloader rebuild ────────────────────────────────────────────────────────
# Every stock PyInstaller install ships the *same* prebuilt bootloader binary.
# Because that exact byte pattern appears in real malware built with
# PyInstaller, heuristic AV engines flag it (e.g. Trend Micro
# "Troj.Win32.TRX.*"). Recompiling it locally yields a binary that doesn't match
# those signatures and usually clears the false positive.

# WinLibs MinGW-w64 installs here via winget but doesn't join PATH immediately.
_WINGET_MINGW_GLOB = os.path.join(
    os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages",
    "BrechtSanders.WinLibs*", "mingw64", "bin")


def find_compiler():
    """Return (kind, extra_path_dir) for an available C compiler, else None.

    Prefers gcc since it needs no environment priming; MSVC is only reported
    when cl.exe is already on PATH (i.e. a Developer Command Prompt).
    """
    if shutil.which("gcc"):
        return "gcc", None
    for cand in glob.glob(_WINGET_MINGW_GLOB):
        if os.path.isfile(os.path.join(cand, "gcc.exe")):
            return "gcc", cand
    if shutil.which("cl"):
        return "msvc", None
    return None


def _venv_python():
    return os.path.join(VENV_DIR, "Scripts" if os.name == "nt" else "bin", "python.exe"
                        if os.name == "nt" else "python")


def _compile_bootloader(py, env, workdir):
    """Download the pinned PyInstaller sdist and compile its bootloader.

    Returns the directory holding the freshly built binaries.

    Note: `pip install --no-binary pyinstaller` is NOT sufficient — the sdist
    ships the prebuilt bootloaders and reuses them, producing byte-identical
    output. waf must be invoked explicitly.
    """
    log(f"downloading PyInstaller {PYINSTALLER_VERSION} source")
    run([py, "-m", "pip", "download", "--no-binary", "pyinstaller", "--no-deps",
         "--no-cache-dir", "-d", workdir, f"pyinstaller=={PYINSTALLER_VERSION}"], env=env)

    expected_tarball = os.path.join(
        workdir, f"pyinstaller-{PYINSTALLER_VERSION}.tar.gz")
    tarballs = [path for path in glob.glob(expected_tarball)
                if os.path.isfile(path)]
    if len(tarballs) != 1:
        raise RuntimeError(
            "expected exactly one PyInstaller source tarball: "
            f"{expected_tarball}")
    actual_hash = sha256_file(tarballs[0])
    if actual_hash != PYINSTALLER_SDIST_SHA256:
        raise RuntimeError(
            "PyInstaller source SHA-256 mismatch: "
            f"expected {PYINSTALLER_SDIST_SHA256}, got {actual_hash}")

    log("extracting source")
    with tarfile.open(tarballs[0]) as tf:
        safe_extract_tar(tf, workdir)

    src = os.path.join(workdir, f"pyinstaller-{PYINSTALLER_VERSION}")
    bootloader_src = os.path.join(src, "bootloader")
    if not os.path.isdir(bootloader_src):
        raise RuntimeError(f"bootloader sources missing at {bootloader_src}")

    built = os.path.join(src, "PyInstaller", "bootloader", "Windows-64bit-intel")
    before = {}
    for f in glob.glob(os.path.join(built, "*.exe")):
        with open(f, "rb") as fh:
            before[os.path.basename(f)] = fh.read()

    log("compiling bootloader (this takes a minute)")
    run([py, "waf", "all", "--gcc"], env=env, cwd=bootloader_src)

    # Prove the binaries actually changed — a silent no-op here would leave the
    # stock, AV-flagged bootloader in place while appearing to succeed.
    changed = []
    for f in sorted(glob.glob(os.path.join(built, "*.exe"))):
        with open(f, "rb") as fh:
            data = fh.read()
        name = os.path.basename(f)
        if before.get(name) != data:
            changed.append(f"{name} ({len(data):,} B)")
    if not changed:
        raise RuntimeError("bootloader compile produced no changes — still the stock binary")
    log("rebuilt: " + ", ".join(changed))
    return built


def prepare_bootloader_venv(force=False):
    """Create an isolated venv whose PyInstaller uses a locally compiled
    bootloader, and return its python executable."""
    py = _venv_python()
    stamp = os.path.join(VENV_DIR, "bootloader.stamp")
    # Compiling takes minutes, so reuse a venv that already holds a custom
    # bootloader for this exact PyInstaller version.
    if not force and os.path.isfile(py) and os.path.isfile(stamp):
        with open(stamp, encoding="utf-8") as fh:
            if fh.read().strip() == PYINSTALLER_VERSION:
                log(f"reusing build venv with custom bootloader ({VENV_DIR})")
                return py

    found = find_compiler()
    if not found:
        raise RuntimeError(
            "no C compiler found — --rebuild-bootloader needs MinGW-w64 or MSVC.\n"
            "        install with:  winget install BrechtSanders.WinLibs.POSIX.UCRT\n"
            "        then open a new terminal so PATH updates.")
    kind, extra_path = found
    log(f"using {kind} compiler" + (f" from {extra_path}" if extra_path else ""))
    if kind == "msvc":
        raise RuntimeError(
            "MSVC detected, but waf needs gcc for this path.\n"
            "        install MinGW-w64:  winget install BrechtSanders.WinLibs.POSIX.UCRT")

    env = dict(os.environ)
    if extra_path:
        env["PATH"] = extra_path + os.pathsep + env.get("PATH", "")

    if os.path.isdir(VENV_DIR):
        log("removing stale build venv")
        shutil.rmtree(VENV_DIR, ignore_errors=True)
    log("creating isolated build venv")
    run([sys.executable, "-m", "venv", VENV_DIR])
    py = _venv_python()

    run([py, "-m", "pip", "install", "--upgrade", "-q", "pip", "setuptools", "wheel"], env=env)
    run([py, "-m", "pip", "install", "-q", "-r", REQUIREMENTS_FILE], env=env)
    run([py, "-m", "pip", "install", "-q",
         f"pyinstaller=={PYINSTALLER_VERSION}"], env=env)

    with tempfile.TemporaryDirectory(prefix="pyi-bootloader-") as workdir:
        built = _compile_bootloader(py, env, workdir)
        dest = subprocess.check_output(
            [py, "-c",
             "import os,PyInstaller;print(os.path.join(os.path.dirname("
             "PyInstaller.__file__),'bootloader','Windows-64bit-intel'))"],
            env=env, text=True).strip()
        log(f"installing bootloader into {dest}")
        for f in glob.glob(os.path.join(built, "*.exe")):
            shutil.copy2(f, dest)

    with open(stamp, "w", encoding="utf-8") as fh:
        fh.write(PYINSTALLER_VERSION)
    return py


def download_verified_file(dest, spec, *, refresh=False, label=None):
    """Download one pinned artifact with atomic replacement and hash checks."""
    label = label or os.path.basename(dest)
    if os.path.isfile(dest) and not refresh:
        actual = sha256_file(dest)
        if actual != spec["sha256"]:
            raise RuntimeError(
                f"asset {label} SHA-256 mismatch: expected "
                f"{spec['sha256']}, got {actual}; use --refresh-assets "
                "if replacement is intentional")
        log(f"asset verified: {label}")
        return
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    log(f"downloading {label}")
    with urllib.request.urlopen(spec["url"], timeout=60) as resp:
        data = resp.read()
    if len(data) < 1024:
        raise RuntimeError(f"suspiciously small download for {label} ({len(data)} bytes)")
    actual = sha256_bytes(data)
    if actual != spec["sha256"]:
        raise RuntimeError(
            f"downloaded asset {label} SHA-256 mismatch: expected "
            f"{spec['sha256']}, got {actual}; existing asset was not "
            "replaced")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="wb", dir=os.path.dirname(dest),
                prefix=f".{os.path.basename(dest)}.",
                suffix=".tmp", delete=False) as fh:
            temporary = fh.name
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temporary, dest)
        temporary = None
    finally:
        if temporary and os.path.exists(temporary):
            os.remove(temporary)
    log(f"  {len(data):,} bytes")


def fetch_assets(refresh=False):
    """Download Three.js so the built app runs fully offline."""
    for rel, spec in ASSET_FILES.items():
        dest = os.path.join(ASSETS, *rel.split("/"))
        download_verified_file(dest, spec, refresh=refresh, label=rel)


def verify_assets():
    missing = []
    mismatched = []
    for rel, spec in ASSET_FILES.items():
        path = os.path.join(ASSETS, *rel.split("/"))
        if not os.path.isfile(path):
            missing.append(rel)
        else:
            actual = sha256_file(path)
            if actual != spec["sha256"]:
                mismatched.append(
                    f"{rel} (expected {spec['sha256']}, got {actual})")
    if missing:
        raise RuntimeError(f"missing vendored assets: {missing}")
    if mismatched:
        raise RuntimeError(f"vendored asset SHA-256 mismatch: {mismatched}")


def verify_web():
    """The UI is data, not code, so PyInstaller can't catch a missing file for
    us — a typo'd path would only surface as a blank window at runtime."""
    required = [
        "index.html", "css/app.css", "js/main.js",
        "js/i18n/index.js", "js/i18n/locales/en.js",
        "js/i18n/locales/zh-CN.js",
        "js/i18n/locales/ja.js", "js/i18n/locales/ko.js",
        "js/i18n/locales/es.js", "js/i18n/locales/ru.js",
        "js/scene/environment.js",
        "lib/ace/ace.js", "lib/ace/mode-ini.js",
        "lib/ace/theme-tomorrow_night.js", "lib/ace/ext-searchbox.js",
        "lib/ace/LICENSE",
    ]
    missing = [rel for rel in required
               if not os.path.isfile(os.path.join(WEB, *rel.split("/")))]
    if missing:
        raise RuntimeError(f"missing web UI files: {missing}")


def verify_features():
    """Require feature config so a missing file cannot silently enable every action."""
    if not os.path.isfile(FEATURES_FILE):
        raise RuntimeError(f"missing feature-flags config: {FEATURES_FILE}")


_FEATURE_DEFAULTS = {
    "export": True,
    "modify_toggle": True,
    "open_disabled_mod": True,
    "edit_mesh": True,
}


def resolve_features(ini_path):
    """Parse feature flags, defaulting missing or invalid values to enabled."""
    flags = dict(_FEATURE_DEFAULTS)
    parser = configparser.ConfigParser()
    read_ok = parser.read(ini_path, encoding="utf-8")
    if not read_ok or not parser.has_section("features"):
        return flags
    for key in flags:
        # ConfigParser lowercases option names on read (its default
        # optionxform), so ini keys are looked up here in lowercase.
        if parser.has_option("features", key):
            try:
                flags[key] = parser.getboolean("features", key)
            except ValueError:
                pass  # keep the safe default
    return flags


def write_baked_features(flags, path=BAKED_FEATURES_MODULE):
    """Write resolved flags to the temporary module collected by PyInstaller."""
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(
            "# Auto-generated by build.py from features.ini -- do not edit or\n"
            "# commit this file. It is deleted again immediately after each\n"
            "# build (see build()'s finally); .gitignore also excludes it as\n"
            "# a safety net should a build ever be interrupted first.\n"
            f"EXPORT = {flags['export']!r}\n"
            f"MODIFY_TOGGLE = {flags['modify_toggle']!r}\n"
            f"OPEN_DISABLED_MOD = {flags['open_disabled_mod']!r}\n"
            f"EDIT_MESH = {flags['edit_mesh']!r}\n"
        )


def clean_baked_features(path=BAKED_FEATURES_MODULE):
    if os.path.isfile(path):
        os.remove(path)


def write_version_file():
    """Emit a Windows version resource.

    An executable with no CompanyName/ProductName/FileVersion is a real input to
    antivirus heuristics — "unsigned, no metadata, self-extracting" scores far
    worse than the same binary with proper identification. This does not
    eliminate false positives (only code signing reliably does), but it removes
    one of the cheap signals.
    """
    parts = APP_VERSION.split(".")
    while len(parts) < 4:
        parts.append("0")
    quad = ", ".join(parts[:4])
    path = os.path.join(HERE, "build", "version_info.txt")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({quad}), prodvers=({quad}),
    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable('040904B0', [
        StringStruct('CompanyName',      {APP_PUBLISHER!r}),
        StringStruct('FileDescription',  {APP_DESCRIPTION!r}),
        StringStruct('FileVersion',      {APP_VERSION!r}),
        StringStruct('InternalName',     {APP_NAME!r}),
        StringStruct('OriginalFilename', {BUILD_NAME + '.exe'!r}),
        StringStruct('ProductName',      {APP_PUBLISHER!r}),
        StringStruct('ProductVersion',   {APP_VERSION!r}),
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""")
    return path


def clean():
    """Remove the work directory and this version's outputs; other versions in dist/ stay."""
    def relative(path):
        return os.path.relpath(path, HERE).replace(os.sep, "/")

    work = os.path.join(HERE, "build")
    if os.path.isdir(work):
        log(f"removing {relative(work)}/")
        shutil.rmtree(work, ignore_errors=True)
    dist = os.path.join(HERE, "dist")
    for name in (BUILD_NAME, BUILD_NAME + ".exe"):
        path = os.path.join(dist, name)
        if os.path.isdir(path):
            log(f"removing {relative(path)}/")
            shutil.rmtree(path, ignore_errors=True)
        elif os.path.isfile(path):
            log(f"removing {relative(path)}")
            os.remove(path)
    spec = os.path.join(HERE, f"{BUILD_NAME}.spec")
    if os.path.isfile(spec):
        log(f"removing {relative(spec)}")
        os.remove(spec)


def prepare_packaged_assets(destination):
    """Keep browser assets intact and store identical helper files only once."""
    script = os.path.join(HERE, "..", "tools", "pack_game_extract.py")
    spec = importlib.util.spec_from_file_location("pack_game_extract", script)
    packer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(packer)
    for name in os.listdir(ASSETS):
        if name in (*packer.KINDS, "extractors.zip"):
            continue
        source = os.path.join(ASSETS, name)
        target = os.path.join(destination, name)
        if os.path.isdir(source):
            shutil.copytree(source, target)
        else:
            shutil.copy2(source, target)
    target = os.path.join(destination, "extractors.zip")
    # LZMA-packing ~200 MiB of helpers dominates an otherwise quick build, so reuse
    # the archive while the packer and every helper manifest (which pins each
    # file's SHA-256) are unchanged.
    key = hashlib.sha256()
    for path in (script, *(os.path.join(ASSETS, kind, "runtime.json")
                           for kind in packer.KINDS)):
        key.update(sha256_file(path).encode() + b"\n")
    cached = os.path.join(PACKED_HELPERS_CACHE, key.hexdigest() + ".zip")
    if os.path.isfile(cached):
        shutil.copy2(cached, target)
        log(f"Native helper payload: reused {os.path.getsize(target) / 1048576:.1f} MiB "
            "archive (helpers unchanged)")
        return
    result = packer.pack_helpers(ASSETS, target)
    log(f"Native helper payload: {result['original'] / 1048576:.1f} MiB -> "
        f"{result['packed'] / 1048576:.1f} MiB (shared compressed files)")
    if os.path.isdir(PACKED_HELPERS_CACHE):
        shutil.rmtree(PACKED_HELPERS_CACHE, ignore_errors=True)
    os.makedirs(PACKED_HELPERS_CACHE, exist_ok=True)
    staging = cached + ".tmp"
    shutil.copy2(target, staging)
    os.replace(staging, cached)


def build(onedir=False, console=False, python=None, *, distpath=None, workpath=None):
    write_baked_features(resolve_features(FEATURES_FILE))
    packaged = None
    try:
        packaged = tempfile.TemporaryDirectory(prefix="mod-viewer-build-assets-")
        prepare_packaged_assets(packaged.name)
        cmd = [
            python or sys.executable, "-m", "PyInstaller",
            "--noconfirm", "--clean",
            "--name", BUILD_NAME,
            "--onedir" if onedir else "--onefile",
            "--console" if console else "--windowed",
            # Identify the binary. Blank version metadata is an antivirus heuristic
            # signal, so always stamp it.
            "--version-file", write_version_file(),
            # UPX-packed executables are flagged aggressively by AV engines; never
            # compress, even if upx happens to be on PATH.
            "--noupx",
            # Three.js, served to the webview from a localhost port at runtime.
            "--add-data", f"{packaged.name}{os.pathsep}assets",
            # Make the third-party license notice available beside the packaged
            # application rather than only in the source checkout.
            "--add-data", f"{THIRD_PARTY_NOTICES}{os.pathsep}.",
            # The HTML/CSS/JS UI, served from that same port.
            "--add-data", f"{WEB}{os.pathsep}web",
            # Bundled game profiles, read beside core.games.registry.
            "--add-data", f"{GAME_PROFILES}{os.pathsep}{os.path.join('core', 'games', 'profiles')}",
            # Bundled format profiles, read beside core.games.formats.
            "--add-data", f"{GAME_FORMATS}{os.pathsep}{os.path.join('core', 'games', 'format_profiles')}",
            # Pulled in dynamically by the WebView2 backend, so PyInstaller's static
            # analysis can miss them.
            "--hidden-import", "webview.platforms.edgechromium",
            "--hidden-import", "clr_loader",
            "--hidden-import", "lzma",
            # Include the installed NumPy distribution's license notices.
            "--copy-metadata", "numpy",
            # Trimming these keeps the single-file payload from ballooning.
            *[arg for name in EXCLUDED_MODULES for arg in ("--exclude-module", name)],
            os.path.join(HERE, ENTRY),
        ]
        icon = os.path.join(HERE, "icon.ico")
        if distpath:
            cmd += ["--distpath", os.fspath(distpath)]
        # Keep the generated .spec with the work directory instead of in src/.
        work = os.fspath(workpath) if workpath else os.path.join(HERE, "build")
        cmd += ["--workpath", work, "--specpath", work]
        if os.path.isfile(icon):
            cmd += ["--icon", icon]
        run(cmd)
    finally:
        clean_baked_features()
        if packaged is not None:
            packaged.cleanup()


def report(onedir):
    dist = os.path.join(HERE, "dist")
    target = os.path.join(dist, BUILD_NAME) if onedir else os.path.join(dist, BUILD_NAME + ".exe")
    if not os.path.exists(target):
        raise RuntimeError(f"expected build output not found: {target}")
    if onedir:
        size = sum(os.path.getsize(os.path.join(r, f))
                   for r, _, fs in os.walk(target) for f in fs)
        log(f"OK  folder: {target}  ({size / 1048576:.1f} MB)")
        log(f"    launch: {os.path.join(target, BUILD_NAME + '.exe')}")
    else:
        log(f"OK  portable exe: {target}  ({os.path.getsize(target) / 1048576:.1f} MB)")


def main():
    ap = argparse.ArgumentParser(description="Build the portable 3DMigoto Mod Viewer.")
    ap.add_argument("--onedir", action="store_true",
                    help="build a folder instead of one file (starts much faster)")
    ap.add_argument("--console", action="store_true",
                    help="keep a console window open (useful for debugging)")
    ap.add_argument("--skip-deps", action="store_true", help="skip pip install")
    ap.add_argument("--refresh-assets", action="store_true",
                    help="re-download pinned browser assets")
    ap.add_argument("--dotnet", default="dotnet",
                    help="dotnet executable providing the required SDK (default: PATH)")
    ap.add_argument("--rebuild-bootloader", action="store_true",
                    help="recompile PyInstaller's bootloader in an isolated venv "
                         "(clears most antivirus false positives; needs a C compiler). "
                         "Reuses the existing build environment if already compiled; "
                         "remove it to redo.")
    ap.add_argument("--rebuild-helpers", action="store_true",
                    help="rebuild the native extraction helpers even when their inputs are unchanged")
    args = ap.parse_args()
    if os.path.dirname(args.dotnet):
        args.dotnet = os.path.abspath(args.dotnet)

    if sys.version_info < MIN_PYTHON:
        sys.exit("Python 3.10.1+ required.")

    os.chdir(HERE)
    helpers = [os.path.join(HERE, "..", "tools", name)
               for name in ("build_game_extract.py", "build_zzz_extract.py")]
    for helper in helpers:
        run([sys.executable, helper, "--check-sdk", "--dotnet", args.dotnet])
    python = None
    if args.rebuild_bootloader:
        python = prepare_bootloader_venv()
    elif not args.skip_deps:
        install_deps()
    fetch_assets(refresh=args.refresh_assets)
    verify_assets()
    verify_web()
    verify_features()
    for helper in helpers:
        run([sys.executable, helper, "--verify-format", "--dotnet", args.dotnet,
             *(["--force"] if args.rebuild_helpers else [])])
    clean()
    build(onedir=args.onedir, console=args.console, python=python)
    report(args.onedir)
    if args.rebuild_bootloader:
        log("built with a locally compiled bootloader")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(f"[build] FAILED: command exited with {exc.returncode}")
    except Exception as exc:
        sys.exit(f"[build] FAILED: {exc}")
