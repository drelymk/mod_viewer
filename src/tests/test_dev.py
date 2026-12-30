"""Development command contracts using a disposable repository."""

import subprocess

import pytest

from tools import dev, quality_audit


def test_changed_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(dev, "ROOT", tmp_path)

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)

    git("init", "-q")
    for name in ("old name", "edited", "removed"):
        (tmp_path / name).write_text("initial")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", "initial")
    assert dev.changed_paths("HEAD") == []
    git("mv", "old name", "new name")
    (tmp_path / "edited").write_text("updated")
    (tmp_path / "removed").unlink()
    (tmp_path / "fresh file").touch()
    assert dev.changed_paths("HEAD") == [
        "edited", "fresh file", "new name", "old name", "removed"
    ]


@pytest.mark.parametrize("path, expected", [
    ("src/core/ini/parser.py", "core/ini"),
    ("src/core/editing/example.py", "app/session"),
    ("src/core/resource_paths.py", "app/bridge/test_access.py"),
    ("src/core/geometry/example.py", "core/geometry"),
    ("src/core/textures/example.py", "test_benchmark_texture_pipeline.py"),
    ("src/web/js/scene/example.js", "web/test_rendering.py"),
    ("src/tests/web/test_modules.py", "web/test_modules.py"),
    ("native/example/source.cpp", "build"),
    ("tools/dev.py", "test_dev.py"),
    ("src/core/mod_source.py", "core/test_mod_source.py"),
    ("src/core/mod_discovery.py", "core/test_mod_discovery.py"),
    ("src/mcp_server.py", "app/test_mcp_server.py"),
    ("src/features.ini", "app/settings/test_features.py"),
    ("src/build.ps1", "app/settings/test_features.py"),
    ("src/build.py", "build"),
    ("tools/convert_asset_animations.py", "app/assets/test_animations.py"),
    ("src/web/js/ui/preference-persistence.js", "web/test_async_lifecycle.py"),
    ("src/extract_asset.py", "app/assets/test_memory_capture.py"),
    ("src/tests/test_dev.py", "test_dev.py"),
])
def test_recommendations(path, expected):
    targets, reason = dev.recommend(path)
    assert "src/tests/" + expected in targets
    assert all((dev.ROOT / target).exists() for target in targets)
    assert ("explicit only" in reason) == ("/web/" in path)


def test_unknown_path():
    targets, reason = dev.recommend("unknown/example.txt")
    assert not targets and "unmapped" in reason


def test_suggested_command(monkeypatch, capsys):
    monkeypatch.setattr(dev.sys, "argv", ["dev.py", "affected"])
    monkeypatch.setattr(dev, "changed_paths", lambda base: [
        "tools/dev.py", "src/tests/test_dev.py", "src/tests/web/support.py",
        "src/web/js/scene/example.js", "unknown/example.txt",
    ])
    dev.main()
    output = capsys.readouterr().out
    assert "explicit only" in output and "unmapped" in output
    assert output.splitlines()[-1] == "python tools/dev.py test src/tests/test_dev.py"


def test_focused_command(monkeypatch):
    calls = []
    monkeypatch.setattr(dev, "PYTHON", dev.Path(__file__))
    monkeypatch.setattr(dev, "run", lambda *args: calls.append(args))
    monkeypatch.setenv("PATH", dev.os.environ["PATH"])
    monkeypatch.setattr(dev.sys, "argv", ["dev.py", "test"])
    with pytest.raises(SystemExit) as error:
        dev.main()
    assert error.value.code == 2
    selection = ["src/tests/test_dev.py::test_unknown_path",
                 "--test-shard", "1", "--test-shard-count", "2"]
    dev.sys.argv.extend(selection)
    dev.main()
    assert calls == [(dev.PYTHON, "-m", "pytest", "-q", *selection)]


def test_incremental_audit(tmp_path, monkeypatch):
    monkeypatch.setattr(quality_audit, "ROOT", tmp_path)
    monkeypatch.setattr(quality_audit, "check_context_budget", lambda output: 0)
    calls = {}

    def check(output, name, command, **kwargs):
        calls[name] = command
        return int(name == "eslint")

    monkeypatch.setattr(quality_audit, "run_audit", check)
    output = tmp_path / "reports"
    output.mkdir()
    js = "src/web/js/changed.js"
    py = "tools/changed.py"
    for path in (js, py, "src/web/js/other.js", "src/web/lib/vendor.js"):
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("sample")
    assert quality_audit.audit(output, ["removed.py", "src/web/lib/vendor.js"], changed=True) == 0
    assert not calls
    assert quality_audit.audit(output, [js, py], changed=True) == 1
    for name in ("eslint", "prettier"):
        assert calls[name][-1] == js and "src/web/js" not in calls[name]
    for name in ("ruff-lint", "ruff-format"):
        assert calls[name][-1] == py
    assert calls["trailing_whitespace_fixer"][-2:] == [js, py]
    assert all("src/web/js/other.js" not in args for args in calls.values())
