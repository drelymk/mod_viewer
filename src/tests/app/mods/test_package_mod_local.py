"""Opt-in check of a real package mod without access to an installed game."""

import os
from time import perf_counter

import pytest

from app.bridge.asset_preview import AssetPreview
from app.bridge.package_mod_preview import PackageModPreview
from app.settings import game_folders
from tests.support.package_mods import package_profile

FOLDER = os.environ.get("MOD_VIEWER_PACKAGE_MOD_FOLDER")


class _Access:
    def mod_folder(self, path):
        return path


@pytest.mark.skipif(not FOLDER or not os.path.isdir(FOLDER), reason="no package mod folder configured")
@pytest.mark.parametrize("builder", ["extraction_overlay", "direct_overlay"])
def test_a_real_package_mod_builds_and_reports_its_characters(tmp_path, builder, monkeypatch):
    monkeypatch.setattr(game_folders, "load_game_source", lambda *_: pytest.fail("Unexpected game access"))
    access = _Access()
    preview = PackageModPreview(access, AssetPreview(access))
    _, profile = preview.detect(FOLDER)
    if builder == "extraction_overlay" and (not profile or profile.asset.unreal_archive):
        pytest.skip("This adapter uses direct preview only")
    with package_profile(tmp_path / "profiles", builder):
        try:
            for iteration in ("initial", "repeat"):
                start = perf_counter()
                payload = preview.load_if_package(FOLDER, progressive=True)
                geometry = perf_counter() - start
                assert payload is not None and "error" not in payload
                info = payload["metadata"]["package_mod"]
                assert info["characters"] and payload["geometry"] and payload["meshes"]
                if builder == "direct_overlay":
                    assert preview._direct.job.finished.wait(600)
                    status = preview.status(info["direct"]["session"], 0)
                    assert status["done"]
                else:
                    assert "direct" not in info
                print(f"{builder} {iteration} geometry {geometry:.3f}s total {perf_counter() - start:.3f}s")
        finally:
            preview.clear_loaded_model()
