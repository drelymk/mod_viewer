"""Time real configured game indexes in disposable storage. Run from the repository:

    python tools/benchmark_game_index.py [GIMI ZZMI WWMI NTE SVP] [--rebuild] [--stale]

One JSON line per sample. Phase seconds are exclusive wall times. Native timings
are inclusive diagnostics (parallel worker seconds can exceed wall time).
Archive listing times are included in their named phases. Native overhead is
a subset of native time. Export counts cover validated root
files, not all scratch I/O. Cold means empty application cache. NTE always discovers
characters. Rebuild forces fresh discovery but retains WuWa animation libraries.
Use --stale to simulate an invalidated fingerprint in the disposable cache only.
This exercises the update path without changing the installed archive contents.
"""

import argparse
from collections import Counter
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from tools.benchmark_texture_pipeline import _ProcessSampler  # noqa: E402
from app.assets.game_extract import (  # noqa: E402
    archive_index,
    backends,
    game_index,
    gi_index,
    gi_runtime,
    runtime,
    shared_library,
    unity_index,
    zzz_index,
    zzz_runtime,
)
from app.settings import config, game_folders, paths  # noqa: E402


class Metrics:
    def __init__(self):
        self.seconds = Counter()
        self.native = Counter()
        self.overhead = Counter()
        self.discovery = Counter()
        self.counts = Counter()
        self.lock = threading.Lock()
        self.phase = None
        self.mounted = False

    @contextmanager
    def measure(self, label):
        parent = self.phase
        self.phase = label
        start = perf_counter()
        try:
            yield
        finally:
            elapsed = perf_counter() - start
            self.seconds[label] += elapsed
            if parent:
                self.seconds[parent] -= elapsed
            self.phase = parent

    def instrument(self, stack, owner, name, label):
        original = getattr(owner, name)

        def timed(*args, **kwargs):
            with self.measure(label):
                result = original(*args, **kwargs)
                if label == "asset_build":
                    self.counts["assets_built"] += 1
                return result

        stack.enter_context(patch.object(owner, name, timed))

    def install(self, stack):
        def dumps(value, *args, **kwargs):
            if isinstance(value, dict) and "fingerprint" in value:
                with self.measure("serialize"):
                    return json.dumps(value, *args, **kwargs)
            return json.dumps(value, *args, **kwargs)

        # Only intercept index JSON. Native protocol requests may contain secrets.
        codec = SimpleNamespace(**(vars(json) | {"dumps": dumps}))
        for module in (gi_index, zzz_index, game_index, archive_index):
            stack.enter_context(patch.object(module, "json", codec))
        for module in (gi_index, zzz_index):
            self.instrument(stack, module, "scan_batches", "block_scan")
            self.instrument(stack, module, "limit", "dependencies")
            self.instrument(stack, module, "valid_rows", "validation")
        # Include client validation and each independent inventory snapshot.
        for module in (gi_runtime, zzz_runtime):
            original_archives = module.archives

            def archives(root, discover=original_archives):
                start = perf_counter()
                files = discover(root)
                self.discovery[self.phase] += perf_counter() - start
                self.counts["archive_passes"] += 1
                return files

            stack.enter_context(patch.object(module, "archives", archives))
        self.instrument(stack, game_index, "fingerprint", "fingerprint")
        self.instrument(stack, unity_index, "block_snapshot", "fingerprint")
        for module, name, label in (
            (gi_index, "_clip_files", "controllers"),
            (zzz_index, "_pack_rows", "pack_bones"),
            (game_index, "list_packages", "mesh_discovery"),
            (shared_library, "build", "shared_planning"),
            (shared_library, "_metadata", "shared_metadata"),
            (shared_library, "_convert", "shared_conversion"),
            (shared_library, "_install", "shared_install"),
            (archive_index, "_snapshot", "fingerprint"),
            (archive_index, "_animation_packages", "animation_discovery"),
            (archive_index, "payload_digest", "asset_digest"),
            (config, "write_bytes_atomic", "publish"),
        ):
            self.instrument(stack, module, name, label)
        original = runtime.Client.call
        budget = runtime.Client._check_output_budget
        read_text = Path.read_text
        exported = runtime.Client._files

        def files(result, destination):
            outputs = exported(result, destination)
            self.counts["export_files"] += len(outputs)
            self.counts["export_bytes"] += sum(path.stat().st_size for path in outputs)
            return outputs

        def check(client):
            start = perf_counter()
            budget(client)
            with self.lock:
                self.overhead["output_budget"] += perf_counter() - start

        def read(path, *args, **kwargs):
            if not (path.name.startswith("command-") and path.suffix == ".json"):
                return read_text(path, *args, **kwargs)
            start = perf_counter()
            text = read_text(path, *args, **kwargs)
            size = path.stat().st_size
            with self.lock:
                self.overhead["response_read"] += perf_counter() - start
                self.counts["response_bytes"] += size
            return text

        stack.enter_context(patch.object(runtime.Client, "_check_output_budget", check))
        stack.enter_context(patch.object(runtime.Client, "_files", staticmethod(files)))
        stack.enter_context(patch.object(Path, "read_text", read))

        def call(client, operation, **kwargs):
            label = operation
            if operation in ("folders", "search") and not self.mounted:
                self.mounted = True
                label = "mount_and_first_query"
            start = perf_counter()
            try:
                if operation == "batch" and self.phase == "build":
                    with self.measure("mesh_export"):
                        return original(client, operation, **kwargs)
                return original(client, operation, **kwargs)
            finally:
                elapsed = perf_counter() - start
                with self.lock:
                    self.native[label] += elapsed
                    self.counts[label] += 1
                    if "blocks" in kwargs:
                        self.counts["blocks"] += len(kwargs["blocks"])
                    if "paths" in kwargs:
                        self.counts["packages"] += len(kwargs["paths"])

        stack.enter_context(patch.object(runtime.Client, "call", call))


def run_job(adapter, source, work, sample, metrics):
    cancel = threading.Event()
    folder = source["path"]
    if hasattr(adapter, "indexed_characters"):
        with ExitStack() as hooks:
            for name, label in (
                ("list_characters", "discovery"),
                ("build_indexed_meshes", "asset_build"),
                ("open_source_client", "setup"),
            ):
                if hasattr(adapter, name):
                    metrics.instrument(hooks, adapter, name, label)
            return len(adapter.indexed_characters(source, work, cancel))
    if sample == "warm":
        status = adapter.index_status(folder)
        if status["state"] != "ready":
            raise ValueError("Cache unavailable")
        return status["meshes"]
    with metrics.measure("setup"):
        client = adapter.open_client(folder, work, cancel)
    try:
        if hasattr(adapter, "build_index"):
            if sample == "stale":
                adapter.ensure_index(client, folder, lambda *_: None, cancel)
                return None
            return adapter.build_index(client, folder, lambda *_: None, cancel)[1]
        with metrics.measure("discovery"):
            return len(adapter.list_characters(client, cancel))
    finally:
        client.close()


def invalidate(cache):
    # Only the private game index is eligible. Leave shared libraries intact.
    (index,) = cache.glob("game-*.json")
    value = json.loads(index.read_bytes())
    value["fingerprint"] = "benchmark-stale"
    index.write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")


def benchmark(kind, rebuild, stale=False):
    adapter = backends.require_backend(kind)
    source = game_folders.load_game_source(kind)
    with TemporaryDirectory(prefix="game-bench-") as temp, ExitStack() as isolation:
        root = Path(temp)
        assets = root / "assets"
        assets.mkdir()
        isolation.enter_context(
            patch.object(game_index, "shared_roots", lambda: [str(assets)])
        )
        samples = ["cold"]
        if hasattr(adapter, "build_index") or hasattr(adapter, "indexed_characters"):
            samples.append("warm")
            if stale:
                samples.append("stale")
        if rebuild:
            samples.append("rebuild")
        for sample in samples:
            cache = root / (
                "fresh"
                if sample == "rebuild" and hasattr(adapter, "indexed_characters")
                else "cache"
            )
            work = root / sample
            work.mkdir()
            if sample == "stale":
                invalidate(cache)
            metrics = Metrics()
            sampler = _ProcessSampler()
            with ExitStack() as stack:
                stack.enter_context(
                    patch.object(paths, "asset_index_dir", lambda: str(cache))
                )
                metrics.install(stack)
                start = perf_counter()
                sampler.start()
                try:
                    with metrics.measure("cache_read" if sample == "warm" else "build"):
                        count = run_job(adapter, source, work, sample, metrics)
                finally:
                    sampler.stop()
                if sample == "warm" and metrics.native:
                    raise ValueError("Unexpected cache miss")
            end = perf_counter()
            if sample == "stale" and count is None:
                with patch.object(paths, "asset_index_dir", lambda: str(cache)):
                    status = adapter.index_status(source["path"])
                    if status["state"] != "ready":
                        raise ValueError("Cache unavailable after rebuild")
                    count = status["meshes"]
            yield dict(
                game=kind,
                sample=sample,
                count=count,
                seconds=round(sum(metrics.seconds.values()), 4),
                unit="meshes" if hasattr(adapter, "build_index") else "characters",
                phases=rounded(metrics.seconds),
                archive_listing_within_phases=rounded(metrics.discovery),
                native_seconds=rounded(metrics.native),
                native_overhead_seconds=rounded(metrics.overhead),
                counts=metrics.counts,
                index_bytes=sum(p.stat().st_size for p in cache.glob("*.json")),
                peak_rss_mb=sampler.window(start, end)["peak_rss_mb"],
            )


def rounded(values):
    return {key: round(value, 4) for key, value in values.items() if value > 0}


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "games", nargs="*", help="Game IDs (default: all configured games)"
    )
    parser.add_argument(
        "--rebuild", action="store_true", help="Also force a fresh build"
    )
    parser.add_argument("--stale", action="store_true", help="Also test a stale cache")
    args = parser.parse_args()
    failed = False
    games = args.games or list(game_folders.load_game_folders())
    if not games:
        parser.error("No game folders configured")
    if any(kind not in game_folders.GAME_KINDS for kind in games):
        parser.error("Unknown game")
    for kind in games:
        try:
            for result in benchmark(kind, args.rebuild, args.stale):
                print(json.dumps(result), flush=True)
        except Exception as error:
            print(json.dumps(dict(game=kind, error=type(error).__name__)), flush=True)
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
