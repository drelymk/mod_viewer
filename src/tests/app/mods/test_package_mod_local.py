"""Opt-in check of a real package mod against a configured game install; skipped everywhere else.

Set ``MOD_VIEWER_PACKAGE_MOD_FOLDER`` to a mod folder holding IoStore containers and configure the
game folder, AES key and mappings file in the app first. CI never runs it."""

import os

import pytest

from app.bridge.package_mod_preview import PackageModPreview
from app.settings import game_folders

FOLDER = os.environ.get("MOD_VIEWER_PACKAGE_MOD_FOLDER")


class _Access:
    def mod_folder(self, path):
        return path


class _Preview:
    def clear_preview(self):
        pass

    def clear_fill(self):
        pass

    def load_built_asset(self, asset_type, root, record, *, original_root=None):
        return {"metadata": {}, "root": root, "original_root": original_root}


@pytest.mark.skipif(not FOLDER or not os.path.isdir(FOLDER), reason="no package mod folder configured")
def test_a_real_package_mod_builds_and_reports_its_characters():
    source = game_folders.load_game_source("NTE")
    if not all(source.values()):
        pytest.skip("no game folder configured")

    payload = PackageModPreview(_Access(), _Preview()).load_if_package(FOLDER)

    assert payload is not None and "error" not in payload
    assert payload["metadata"]["package_mod"]["characters"]
    assert os.path.isdir(payload["root"])
