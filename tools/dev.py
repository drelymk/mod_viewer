"""Windows development commands. Run from the checkout root."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".venv-test-312"
PYTHON = ENV / "Scripts/python.exe"
NODE = ENV / "node_modules/node-win-x64/bin"
TESTS = ROOT / "src/tests"


def run(*args, cwd=None, capture=False):
    return subprocess.run(
        args, cwd=cwd or ROOT, check=True, capture_output=capture, encoding="utf-8"
    ).stdout


def setup():
    if sys.version_info[:2] != (3, 12):
        raise SystemExit("Run py -3.12 tools/dev.py setup")
    if not PYTHON.exists():
        run(sys.executable, "-m", "venv", ENV)
    if not run(PYTHON, "--version", capture=True).startswith("Python 3.12."):
        raise SystemExit("Expected Python 3.12 in .venv-test-312")
    run(PYTHON, "-m", "pip", "install", "-r", "tools/requirements-dev.txt")
    run(PYTHON, "-m", "pip", "check")
    npm = shutil.which("npm.cmd")
    if not npm:
        raise SystemExit("Install Node.js with npm first")
    if not shutil.which("node") or not run("node", "-v", capture=True).startswith(
        "v24."
    ):
        run(
            npm,
            "install",
            "--prefix",
            ENV,
            "--no-save",
            "--package-lock=false",
            "--ignore-scripts",
            "--no-audit",
            "--no-fund",
            "node-win-x64@24",
        )
    run(npm, "--prefix", "tools", "ci", "--ignore-scripts")


def changed_paths(base):
    commands = [
        ("diff", "--name-only", "--no-renames", "-z", "--end-of-options", base, "--"),
        ("ls-files", "--others", "--exclude-standard", "-z"),
    ]
    return sorted(
        {
            p
            for args in commands
            for p in run("git", *args, capture=True).split("\0")
            if p
        }
    )


# Include consumers whose behavior is not covered by the mirrored unit directory.
RELATED = {
    "core/ini": "core/editing app/bridge/test_toggle.py integration",
    "core/editing": "core/ini/test_document.py app/session app/bridge/test_ini.py app/bridge/test_toggle.py app/bridge/test_menu.py app/bridge/test_mesh_edit.py",
    "app/session": "core/editing app/bridge",
    "core/resource_paths.py": "core/test_resource_paths.py app/bridge/test_access.py integration/test_resource_resolution.py",
    "core/geometry": "integration/test_load_pipeline.py integration/test_skinning_preview.py",
    "core/textures": "integration/test_slotfix_roles.py test_benchmark_texture_pipeline.py",
}
DIRECT = {
    "src/core/mod_source.py": "core/test_mod_source.py app/bridge/test_zip_mod.py app/runtime/test_server.py integration",
    "src/core/mod_discovery.py": "core/test_mod_discovery.py app/bridge/test_zip_mod.py integration",
    "src/core/sevenzip.py": "core/test_sevenzip.py integration",
    "src/core/realpath_cache.py": "core/test_realpath_cache.py",
    "src/mcp_server.py": "app/test_mcp_server.py",
    "src/features.ini": "app/settings/test_features.py build",
    "src/build.ps1": "build app/settings/test_features.py",
    "src/build.py": "build app/settings/test_features.py",
    "src/extract_asset.py": "app/assets/test_memory_capture.py app/assets/test_extraction.py app/assets/test_extraction_permissions.py",
    "tools/convert_asset_animations.py": "app/assets/test_animations.py",
    "tools/audit_mod_browser.py": "test_audit_mod_library.py",
}
WEB = {
    "i18n": "i18n",
    "textures": "asset_texture_export rendering",
    "export": "model_export",
    "scene": "rendering rig_animation",
    "weight-rig": "game_rig rig_animation",
    "editing": "app_flow ui",
    "mesh": "app_flow rendering",
}


def recommend(path):
    """Return repository-relative targets and a reason. Never execute tests."""
    file = Path(path)
    if path in DIRECT:
        reason = (
            "also verify affected native helper builds"
            if path.startswith("src/build.")
            else "related contracts"
        )
        return ["src/tests/" + item for item in DIRECT[path].split()], reason
    if path.startswith("src/tests/"):
        if file.name.startswith("test_") and (ROOT / file).is_file():
            if path.startswith("src/tests/web/"):
                return [path], "browser (explicit only)"
            return [path], "changed test"
        if path.startswith("src/tests/web/"):
            return ["src/tests/web"], "shared browser fixtures (explicit only)"
        return [], "shared or removed test code, inspect consumers"
    if path.startswith("src/web/"):
        area = path.split("/")[3] if path.startswith("src/web/js/") else ""
        names = WEB.get(area, "app_flow ui rendering")
        return [
            f"src/tests/web/test_{name}.py"
            for name in ["modules", "async_lifecycle", *names.split()]
        ], "browser (explicit only)"
    if path.startswith(
        (
            "native/",
            "tools/build_game_extract",
            "tools/build_zzz_extract",
            "tools/pack_game_extract",
        )
    ):
        return ["src/tests/build"], "also verify affected native helper builds"
    if path.startswith(("src/core/", "src/app/")):
        area = "/".join(path.split("/")[1:3])
        targets = RELATED.get(area, "").split()
        if (TESTS / area).is_dir():
            targets.insert(0, area)
        if targets:
            return ["src/tests/" + t for t in targets], f"{area} and related contracts"
    if path in {"tools/dev_doctor.py", "tools/quality_audit.py", "pyproject.toml"}:
        return ["src/tests/test_dev.py"], "development workflow"
    direct = TESTS / f"test_{file.stem}.py"
    if (
        path.startswith(("tools/", "src/"))
        and file.suffix == ".py"
        and direct.is_file()
    ):
        return [direct.relative_to(ROOT).as_posix()], "matching test module"
    return [], "unmapped, review manually"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup")
    commands.add_parser("audit")
    commands.add_parser("check").add_argument(
        "--changed", action="store_true", required=True
    )
    doctor = commands.add_parser("doctor")
    doctor.add_argument("--browser", action="store_true")
    doctor.add_argument("--webgpu", action="store_true")
    commands.add_parser("affected").add_argument("--base", default="HEAD")
    test = commands.add_parser("test")
    test.add_argument("target")
    test.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.command == "affected":
        paths = changed_paths(args.base)
        if not paths:
            print("No changes")
        selected = set()
        for path in paths:
            targets, reason = recommend(path)
            print(f"{path} ({reason})", *targets)
            for target in targets:
                if not (ROOT / target).exists():
                    print("Missing target, review manually", target)
                elif not re.fullmatch(r"[\w./-]+", target):
                    print("Select this path manually with shell quoting")
                elif not target.startswith("src/tests/web"):
                    selected.add(target)
        if selected:
            focused = [
                t
                for t in sorted(selected)
                if not any(t.startswith(parent + "/") for parent in selected)
            ]
            print("Suggested local command")
            print("python tools/dev.py test", *focused)
        return
    os.environ["PATH"] = str(NODE) + os.pathsep + os.environ["PATH"]
    if args.command == "setup":
        setup()
    elif args.command == "doctor":
        run(
            PYTHON if PYTHON.exists() else sys.executable,
            "-B",
            "tools/dev_doctor.py",
            *(["--browser"] if args.browser else []),
            *(["--webgpu"] if args.webgpu else []),
        )
    elif not PYTHON.exists():
        raise SystemExit("Run py -3.12 tools/dev.py setup")
    elif args.command == "check":
        run(PYTHON, "tools/quality_audit.py", "--changed")
    elif args.command == "audit":
        run(PYTHON, "tools/quality_audit.py")
    else:
        if not (ROOT / args.target.split("::")[0]).exists() or args.target.startswith(
            "-"
        ):
            parser.error("Provide a test path or node ID first")
        run(PYTHON, "-m", "pytest", "-q", args.target, *args.args)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        if error.stderr:
            print(error.stderr, file=sys.stderr)
        sys.exit(error.returncode)
    except OSError as error:
        sys.exit(str(error))
