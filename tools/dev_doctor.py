"""Read-only checks run by dev.py inside the project environment."""

from importlib.metadata import PackageNotFoundError, version
import os
from pathlib import Path
import shutil
import sys

from dev import PYTHON, ROOT, run


def requirements(path):
    from packaging.requirements import Requirement

    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.partition("#")[0].strip()
        if line.startswith("-r "):
            yield from requirements(path.parent / line[3:])
        elif line:
            req = Requirement(line)
            if not req.marker or req.marker.evaluate():
                yield req


def dependencies():
    missing = []
    for req in requirements(ROOT / "tools/requirements-dev.txt"):
        try:
            if version(req.name) in req.specifier:
                continue
        except PackageNotFoundError:
            pass
        missing.append(str(req))
    if missing:
        raise ValueError(", ".join(missing))
    return run(PYTHON, "-m", "pip", "check", capture=True).strip()


def probe_browser(webgpu):
    from playwright.sync_api import sync_playwright

    from tests.web import EDGE_ARGS

    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(channel="msedge", args=EDGE_ARGS)
        try:
            page = browser.new_page()
            page.route(
                "**/*",
                lambda route: route.fulfill(
                    content_type="text/html", body="<html></html>"
                ),
            )
            page.goto("http://127.0.0.1/")
            if not webgpu:
                return "headless Edge launched"
            if not page.evaluate(
                "async () => !!navigator.gpu && !!await navigator.gpu.requestAdapter({featureLevel:'core'})"
            ):
                raise ValueError("No core adapter")
            return "core adapter available"
        finally:
            browser.close()


def main():
    sys.path.insert(0, str(ROOT / "src"))
    from app.settings.paths import has_vendored_three

    failed = False

    def check(label, probe, hint, required=True):
        nonlocal failed
        try:
            result = probe()
            if not result:
                raise ValueError("unavailable")
            print(f"OK {label} - {result}")
        except Exception as error:
            failed |= required
            detail = (
                getattr(error, "stderr", None)
                or getattr(error, "stdout", None)
                or str(error)
            )
            print(
                "FAIL" if required else "OPTIONAL",
                label,
                "-",
                (detail.strip() or type(error).__name__).splitlines()[0],
                "-",
                hint,
            )

    setup = "run py -3.12 tools/dev.py setup"
    print("Python", sys.version.split()[0], sys.executable)
    check(
        "environment",
        lambda: (
            Path(sys.prefix) == PYTHON.parent.parent and sys.version_info[:2] == (3, 12)
        ),
        setup,
    )
    check("Python packages", dependencies, setup)
    check("Node 24", node_version, setup)
    npm = shutil.which("npm.cmd")
    check("npm", lambda: npm and run(npm, "-v", capture=True).strip(), "install npm")
    check(
        "JS packages",
        lambda: (
            npm
            and (
                run(npm, "--prefix", "tools", "ls", "--depth=0", "--json", capture=True)
                and "installed"
            )
        ),
        setup,
    )
    for project in ("game-extract", "zzz-extract"):
        check(
            project,
            lambda: run(
                "dotnet", "--version", cwd=ROOT / "native" / project, capture=True
            ).strip(),
            "install the SDK from global.json",
            False,
        )
    check(
        "MinGW g++",
        compiler_target,
        "install MinGW x64",
        False,
    )
    check("Playwright", lambda: version("playwright"), setup)
    check(
        "Edge",
        lambda: (
            shutil.which("msedge")
            or next(
                (
                    p
                    for key in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA")
                    if key in os.environ
                    and (
                        p := Path(os.environ[key])
                        / "Microsoft/Edge/Application/msedge.exe"
                    ).is_file()
                ),
                None,
            )
        ),
        "install Edge",
        False,
    )
    gpu = "--webgpu" in sys.argv
    browser = gpu or "--browser" in sys.argv
    check(
        "Three.js", has_vendored_three, "run python src/build.py --prepare-web", browser
    )
    if browser:
        check(
            "WebGPU" if gpu else "Browser",
            lambda: probe_browser(gpu),
            "check Edge and GPU support",
        )
    return int(failed)


def compiler_target():
    target = run("g++", "-dumpmachine", capture=True).strip()
    if not target.startswith("x86_64-") or "mingw" not in target:
        raise ValueError(target)
    return target


def node_version():
    value = run("node", "-v", capture=True).strip()
    if not value.startswith("v24."):
        raise ValueError(value)
    return value


if __name__ == "__main__":
    sys.exit(main())
