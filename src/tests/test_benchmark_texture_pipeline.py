import json
import subprocess
import sys

import pytest

from tools import benchmark_texture_pipeline as benchmark


@pytest.mark.parametrize(("options", "worker_options", "channel"), [
    ([], ["--browser-channel", "msedge"], "msedge"),
    (["--native"], ["--native"], "pywebview-webview2"),
])
def test_benchmark_repeats_forward_mode(tmp_path, monkeypatch, capsys, options, worker_options, channel):
    commands = []

    def worker(command, **_kwargs):
        commands.append(command[command.index("--worker") + 1:])
        return subprocess.CompletedProcess(command, 0, stdout="{}", stderr="")

    monkeypatch.setattr(benchmark.subprocess, "run", worker)
    monkeypatch.setattr(sys, "argv", ["benchmark", str(tmp_path), "--repeats", "2", *options])
    benchmark.main()
    report = json.loads(capsys.readouterr().out)
    assert commands == [worker_options, worker_options]
    assert report["browser_channel"] == channel
    assert report["summary"]["repeats"] == 2


def test_native_metrics_separate_transport_render_and_texture_completion():
    timing = {
        "success": True, "active_meshes": 2, "total_seconds": 4.0,
        "first_model_frame_seconds": 5.0, "textures_settled_seconds": 6.0,
        "stages": {"bridge_load_mod": 3.5, "warm_shaders": 1.25},
    }
    browser = benchmark._native_metrics(timing, 3.0)
    assert browser["browser_display_seconds"] == 5.0
    summary = benchmark._summarize_runs([{"browser": browser}])["timings"]
    assert summary["browser.native_bridge_overhead_seconds"]["median"] == 0.5
    assert summary["browser.first_model_frame_seconds"]["median"] == 5.0
    assert summary["browser.textures_settled_seconds"]["median"] == 6.0
    assert summary["browser.warm_shaders_seconds"]["median"] == 1.25


@pytest.mark.parametrize("invalid", [
    {"success": False}, {"active_meshes": 0}, {"first_model_frame_seconds": None},
])
def test_native_metrics_reject_missing_model_frame(invalid):
    timing = {"success": True, "active_meshes": 1, "first_model_frame_seconds": 1.0,
              "stages": {}, **invalid}
    with pytest.raises(RuntimeError, match="visible model"):
        benchmark._native_metrics(timing, 0.5)


@pytest.mark.parametrize(
    ("times", "expected_median", "expected_min", "expected_max"),
    [([1.0, 2.0], 1.5, 1.0, 2.0), ([2.5, 3.5], 3.0, 2.5, 3.5)],
)
def test_summarize_runs_reports_timing_statistics(
        times, expected_median, expected_min, expected_max):
    runs = [{"backend": {"api_load_seconds": seconds}} for seconds in times]
    summary = benchmark._summarize_runs(runs)
    assert summary["repeats"] == 2
    assert summary["timings"]["backend.api_load_seconds"] == {
        "median": expected_median, "min": expected_min, "max": expected_max,
    }


def test_summarize_runs_reports_geometry_packing_substages():
    run = {
        "backend": {
            "pack_draw_geometry_seconds": 10.0,
            "prepare_draw_vertices_seconds": 4.0,
            "index_decode_seconds": 1.0,
            "decode_normals_seconds": 2.0,
            "build_shape_buffers_seconds": 1.5,
            "pack_other_seconds": 2.5,
        },
    }

    summary = benchmark._summarize_runs([run])

    for field, value in {
        "backend.pack_draw_geometry_seconds": 10.0,
        "backend.prepare_draw_vertices_seconds": 4.0,
        "backend.index_decode_seconds": 1.0,
        "backend.decode_normals_seconds": 2.0,
        "backend.build_shape_buffers_seconds": 1.5,
        "backend.pack_other_seconds": 2.5,
    }.items():
        assert summary["timings"][field] == {
            "median": value,
            "min": value,
            "max": value,
        }
