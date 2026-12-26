from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

from tools import benchmark_game_index as bench


def test_exclusive_timing(monkeypatch):
    ticks = iter([0, 1, 4, 6])
    monkeypatch.setattr(bench, "perf_counter", lambda: next(ticks))
    metrics = bench.Metrics()
    with metrics.measure("build"):
        with metrics.measure("search"):
            pass
    assert metrics.seconds == {"build": 3, "search": 3}


def test_isolated_index_lifecycle(monkeypatch):
    closed = []
    locations = []
    original = bench.paths.asset_index_dir

    def build(client, folder, progress, cancel):
        cache = Path(bench.paths.asset_index_dir())
        assets = Path(bench.game_index.shared_roots()[0])
        locations.append((cache, assets))
        assert cache.parent == assets.parent == client.work.parent
        cache.mkdir(exist_ok=True)
        (cache / "game-sample.json").write_text(
            bench.game_index.json.dumps({"fingerprint": "sample"})
        )
        return None, 2

    def status(folder):
        assert (Path(bench.paths.asset_index_dir()) / "game-sample.json").is_file()
        return {"state": "ready", "meshes": 2}

    def ensure(client, folder, progress, cancel):
        file = Path(bench.paths.asset_index_dir()) / "game-sample.json"
        assert bench.json.loads(file.read_bytes())["fingerprint"] != "sample"
        build(client, folder, progress, cancel)

    adapter = SimpleNamespace(
        open_client=lambda folder, work, cancel: SimpleNamespace(
            work=work, close=lambda: closed.append(work)
        ),
        build_index=build,
        ensure_index=ensure,
        index_status=status,
    )
    monkeypatch.setattr(bench.backends, "require_backend", lambda kind: adapter)
    monkeypatch.setattr(
        bench.game_folders, "load_game_source", lambda kind: {"path": "sample"}
    )
    results = list(bench.benchmark("sample", True, stale=True))
    assert [row["sample"] for row in results] == ["cold", "warm", "stale", "rebuild"]
    assert all(row["count"] == 2 and row["index_bytes"] for row in results)
    assert locations[0] == locations[1]
    assert len(closed) == 3 and not locations[0][0].parent.exists()
    assert bench.paths.asset_index_dir is original


def test_native_diagnostics_omit_payloads(monkeypatch, tmp_path):
    def request(client, operation, **kwargs):
        response = tmp_path / "command-1.json"
        response.write_bytes(b"{}")
        return response.read_text()

    monkeypatch.setattr(bench.runtime.Client, "call", request)
    metrics = bench.Metrics()
    with ExitStack() as stack:
        metrics.install(stack)
        bench.runtime.Client.call(None, "key", key="private")
        bench.runtime.Client.call(None, "search", query="private")
        bench.runtime.Client.call(None, "search", query="private")
    assert metrics.counts == {
        "response_bytes": 6,
        "key": 1,
        "mount_and_first_query": 1,
        "search": 1,
    }
    assert bench.runtime.Client.call is request


def test_character_catalog_reuse_and_failure_cleanup(monkeypatch):
    calls = []
    original = bench.paths.asset_index_dir

    def discover(source, work, cancel):
        cache = Path(bench.paths.asset_index_dir())
        calls.append(cache)
        if work.name == "rebuild":
            assert cache != calls[0]
            raise ValueError("sensitive failure")
        if work.name == "cold":
            cache.mkdir()
            (cache / "game-sample.json").write_text('{"fingerprint":"current"}')
        assert (cache / "game-sample.json").exists()
        return [{"id": "sample"}]

    adapter = SimpleNamespace(
        indexed_characters=discover,
        list_characters=None,
        build_indexed_meshes=None,
        open_source_client=None,
    )
    monkeypatch.setattr(bench.backends, "require_backend", lambda kind: adapter)
    monkeypatch.setattr(
        bench.game_folders, "load_game_source", lambda kind: {"path": "sample"}
    )
    monkeypatch.setattr(bench.game_folders, "GAME_KINDS", ("sample",))
    monkeypatch.setattr(bench.sys, "argv", ["benchmark", "sample", "--rebuild"])
    lines = []
    monkeypatch.setattr(
        bench, "print", lambda text, **kwargs: lines.append(text), raising=False
    )
    assert bench.main() == 1
    cold, warm, failure = map(bench.json.loads, lines)
    assert cold["count"] == warm["count"] == 1
    assert failure == {"game": "sample", "error": "ValueError"}
    assert calls[0] == calls[1] and not calls[0].parent.exists()
    assert bench.paths.asset_index_dir is original
