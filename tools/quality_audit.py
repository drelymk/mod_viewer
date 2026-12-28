"""Run check-only audits; hygiene fixers operate on disposable file copies."""

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
VENDOR = "src/web/lib/"
CONTEXT_INDEX = "context.md"
CONTEXT_DIR = "context"
CONTEXT_INDEX_MAX_BYTES = 6_000
CONTEXT_AREA_MAX_BYTES = 16_000


def context_size(path):
    """Count bytes with LF line endings so checkouts measure alike."""
    return len(path.read_bytes().replace(b"\r\n", b"\n"))


def check_context_budget(output):
    """Keep agent-read context files small and every area file indexed."""
    findings = []
    index = ROOT / CONTEXT_INDEX
    index_text = index.read_text(encoding="utf-8") if index.is_file() else ""
    index_size = context_size(index) if index_text else 0
    if not index_text:
        findings.append(f"{CONTEXT_INDEX}: missing or empty")
    elif index_size > CONTEXT_INDEX_MAX_BYTES:
        findings.append(
            f"{CONTEXT_INDEX}: {index_size} bytes exceeds {CONTEXT_INDEX_MAX_BYTES}"
        )
    areas = sorted((ROOT / CONTEXT_DIR).glob("*.md"))
    for area in areas:
        name = f"{CONTEXT_DIR}/{area.name}"
        size = context_size(area)
        if size > CONTEXT_AREA_MAX_BYTES:
            findings.append(f"{name}: {size} bytes exceeds {CONTEXT_AREA_MAX_BYTES}")
        if f"({name})" not in index_text:
            findings.append(f"{name}: not linked from {CONTEXT_INDEX}")
    for link in sorted(set(re.findall(r"\((context/[^)]+\.md)\)", index_text))):
        if not (ROOT / link).is_file():
            findings.append(f"{CONTEXT_INDEX}: links missing {link}")
    (output / "context-budget.txt").write_text(
        "".join(f"{finding}\n" for finding in findings),
        encoding="utf-8",
    )
    print(f"context-budget: {'findings' if findings else 'clean'}")
    return int(bool(findings))


def run_audit(output, name, command, *, cwd=ROOT):
    result = subprocess.run(
        command,
        cwd=cwd,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    (output / f"{name}.txt").write_text(
        result.stdout + result.stderr,
        encoding="utf-8",
    )
    print(f"{name}: {'clean' if result.returncode == 0 else 'findings'}")
    return result.returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output")
    parser.add_argument(
        "--changed",
        action="store_true",
        help="Check only working tree changes against HEAD",
    )
    args = parser.parse_args()
    default = ".quality-reports/changed" if args.changed else ".quality-reports"
    output = (ROOT / (args.output or default)).resolve()
    output.mkdir(parents=True, exist_ok=True)
    if args.changed:
        if __package__:
            from .dev import changed_paths
        else:
            from dev import changed_paths

        candidates = changed_paths("HEAD")
        print(f"Incremental checks only. Reports in {output}")
    else:
        candidates = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=ROOT,
            capture_output=True,
            encoding="utf-8",
            check=True,
        ).stdout.split("\0")
    return audit(output, candidates, changed=args.changed)


def audit(output, candidates, *, changed):
    files = [
        name
        for name in dict.fromkeys(candidates)
        if name and not name.startswith(VENDOR) and (ROOT / name).is_file()
    ]
    if changed:
        print(f"{len(files)} changed files plus context budget")
        files = [
            "./" + name if name.startswith(("-", "@", "!")) else name for name in files
        ]
    python_files = [name for name in files if name.endswith(".py")]
    ruff_format_files = [name for name in python_files if name.startswith("tools/")]
    prettier_files = [
        name
        for name in files
        if (name.startswith("src/web/js/") and Path(name).suffix == ".js")
        or name == "tools/config/eslint.config.mjs"
    ]
    python = sys.executable
    ruff = [python, "-m", "ruff"]
    eslint = ["node", "tools/node_modules/eslint/bin/eslint.js"]
    js_files = (
        [name for name in prettier_files if name.startswith("src/web/js/")]
        if changed
        else ["src/web/js"]
    )

    def selected_check(name, command, paths, *, cwd=ROOT):
        if not paths:
            print(f"{name}: no matching files")
            (output / f"{name}.txt").write_text("No matching files\n", encoding="utf-8")
            return None
        return run_audit(output, name, [*command, *paths], cwd=cwd)

    audits = {
        "ruff-lint": selected_check(
            "ruff-lint",
            [
                *ruff,
                "check",
                "--config",
                "pyproject.toml",
                "--no-cache",
                "--output-format=json",
            ],
            python_files,
        ),
        "ruff-format": selected_check(
            "ruff-format",
            [
                *ruff,
                "format",
                "--config",
                "pyproject.toml",
                "--no-cache",
                "--check",
            ],
            ruff_format_files,
        ),
        "prettier": selected_check(
            "prettier",
            [
                "node",
                "tools/node_modules/prettier/bin/prettier.cjs",
                "--config",
                "tools/package.json",
                "--ignore-path",
                "tools/config/prettierignore",
                "--check",
            ],
            prettier_files,
        ),
        "eslint": selected_check(
            "eslint",
            [
                *eslint,
                "--config",
                "tools/config/eslint.config.mjs",
                "--max-warnings=0",
                "--format=json",
            ],
            js_files,
        ),
    }
    failures = {
        "audit-tool-errors": int(
            any(status > 1 for status in audits.values() if status is not None)
        ),
        "python-lint": int(bool(audits["ruff-lint"])),
        "python-format": int(bool(audits["ruff-format"])),
        "web-format": int(bool(audits["prettier"])),
        "javascript-lint": int(bool(audits["eslint"])),
        "context-budget": check_context_budget(output),
    }
    text_files = []
    for name in files:
        data = (ROOT / name).read_bytes()
        if b"\0" in data:
            continue
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError:
            continue
        text_files.append(name)
    failures["codespell"] = selected_check(
        "codespell",
        [
            python,
            "-m",
            "codespell_lib",
            "--toml=pyproject.toml",
        ],
        text_files,
    )
    failures["check_merge_conflict"] = selected_check(
        "check_merge_conflict",
        [
            python,
            "-m",
            "pre_commit_hooks.check_merge_conflict",
            "--assume-in-merge",
        ],
        text_files,
    )
    hooks = {
        "trailing_whitespace_fixer": ([], text_files),
        "end_of_file_fixer": ([], text_files),
        "mixed_line_ending": (["--fix=no"], text_files),
        "check_json": ([], [name for name in files if name.endswith(".json")]),
        "check_yaml": (
            [],
            [name for name in files if name.endswith((".yml", ".yaml"))],
        ),
    }
    with tempfile.TemporaryDirectory(prefix="quality-audit-") as temporary:
        copies = Path(temporary)
        for name in text_files:
            target = copies / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        for hook, (options, selected) in hooks.items():
            failures[hook] = selected_check(
                hook,
                [python, "-m", f"pre_commit_hooks.{hook}", *options],
                selected,
                cwd=copies,
            )
    (output / "summary.json").write_text(
        json.dumps({"audits": audits, "required_checks": failures}, indent=2) + "\n",
        encoding="utf-8",
    )
    return int(any(failures.values()))


if __name__ == "__main__":
    raise SystemExit(main())
