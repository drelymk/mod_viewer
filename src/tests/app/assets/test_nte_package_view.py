"""The view-only package build of the NTE adapter and the original-root catalog lookup."""

import json

import pytest

from app.assets import animations
from app.assets.animations import AnimationSessions
from app.assets.game_extract import nte


@pytest.fixture
def build(tmp_path, monkeypatch):
    """Run ``package_view.build`` with fake helper stages; ``outcomes`` maps an original root to an error or None."""
    calls = {"pipeline": [], "outcomes": {}, "indexed": {}}
    assets = tmp_path / "view" / "assets"
    assets.mkdir(parents=True)

    monkeypatch.setattr(nte, "build_asset", lambda client, character, directory, cancel: directory.mkdir(exist_ok=True))
    monkeypatch.setattr(nte.skin_reuse, "indexed_assets", lambda root, _game: calls["indexed"].get(root, []))
    monkeypatch.setattr(nte, "_asset_type", lambda: "NTE")
    monkeypatch.setattr(nte.asset_index, "build_index", lambda *_args: {"assets": []})
    monkeypatch.setattr(nte.asset_index, "find_asset_by_path", lambda _index, path: {"path": path})

    def fake_build(_client, root, record, stage, query, _progress, _cancel, **kwargs):
        calls["pipeline"].append((kwargs["originals_root"], kwargs["always_reuse"], query))
        error = calls["outcomes"].get(kwargs["originals_root"])
        if error:
            raise ValueError(error)
        stage.mkdir()
        (stage / "Rig.json").write_text("{}")

    monkeypatch.setattr(nte.pipeline, "build", fake_build)

    def run(roots):
        return nte.package_view.build(None, "001_synthetic", assets, roots, None, lambda *_args: None)

    return calls, assets, run


def test_rig_build_scenarios(build):
    calls, assets, run = build

    # No extracted original anywhere: a static model, no rig attempt, no warning.
    assert run(["a"]) == ([], None)
    assert calls["pipeline"] == []

    # The first root that proves the rig wins; earlier failures stay silent; the original always plays.
    calls["indexed"].update({"a": [1], "b": [1]})
    calls["outcomes"]["a"] = "rig does not match"
    warnings, root = run(["a", "b"])
    assert (warnings, root) == ([], "b")
    assert calls["pipeline"] == [("a", True, "Player/001_synthetic/"), ("b", True, "Player/001_synthetic/")]
    assert (assets / "001_synthetic" / "Rig.json").is_file()
    assert not (assets.parent / "rig-stage").exists()

    # Every root failing keeps the model and reports the first reason.
    calls["outcomes"]["b"] = "other reason"
    (assets / "001_synthetic" / "Rig.json").unlink()
    warnings, root = run(["a", "b"])
    assert root is None
    assert warnings == [{"code": "rig_error", "character": "001_synthetic", "message": "rig does not match"}]


def test_catalog_resolves_the_original_in_the_given_root(tmp_path, monkeypatch):
    rig = {"id": "rig01", "bones": [{"name": "Root", "parent": -1}] * 2}
    animation = tmp_path / "built" / "Asset01" / "Animation"
    animation.mkdir(parents=True)
    (animation / "manifest.json").write_text(json.dumps({
        "format": "mod-viewer-animations", "version": 1, "skeleton_id": "rig01", "clips": [],
        "original": {"asset": "Original01"}}))
    seen = []
    monkeypatch.setattr(animations.shared_animations, "from_original",
                        lambda root, pointer, _rig: seen.append((root, pointer)))

    AnimationSessions().catalog(str(tmp_path / "built"), "Asset01", rig, lambda: True, original_root="registered")
    AnimationSessions().catalog(str(tmp_path / "built"), "Asset01", rig, lambda: True)

    assert seen == [("registered", {"asset": "Original01"}), (str(tmp_path / "built"), {"asset": "Original01"})]
