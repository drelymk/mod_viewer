"""Coverage cache follows staged document revisions and selection."""

from app.session import edit
from app.bridge.mod_preview import ModPreview
from core.geometry.component_coverage import AuthoredComponentOverride
import pytest


def test_coverage_cache_is_scoped_to_revision_and_selection(tmp_path):
    path = tmp_path / "mod.ini"
    path.write_text("[TextureOverridePart]\nhash = aaaaaaaa\n", encoding="utf-8")
    folder, ini = str(tmp_path), str(path)
    edit.load_documents(folder, [ini])
    token = edit.snapshot_token(folder)
    epoch = edit.component_coverage_epoch(folder)
    coverage = (AuthoredComponentOverride("aaaaaaaa", None, None, ini, "TextureOverridePart"),)
    edit.cache_component_overrides(folder, token, [ini], coverage, epoch=epoch)
    assert edit.cached_component_overrides(folder, token, [ini]) == coverage
    assert edit.cached_component_overrides(folder, token, []) is None

    with edit.transaction(folder, [ini]) as transaction:
        transaction.document(ini).replace_lines(1, 2, ["hash = bbbbbbbb"])
    current = edit.snapshot_token(folder)
    assert current != token
    assert edit.cached_component_overrides(folder, current, [ini]) is None
    edit.cache_component_overrides(folder, token, [ini], coverage, epoch=epoch)
    assert edit.cached_component_overrides(folder, current, [ini]) is None


def test_leaving_preview_releases_coverage_without_discarding_edits(tmp_path):
    path = tmp_path / "mod.ini"
    path.write_text("[TextureOverridePart]\nhash = aaaaaaaa\n", encoding="utf-8")
    folder, ini = str(tmp_path), str(path)
    edit.load_documents(folder, [ini])
    with edit.transaction(folder, [ini]) as transaction:
        transaction.document(ini).replace_lines(1, 2, ["hash = bbbbbbbb"])
    token = edit.snapshot_token(folder)
    epoch = edit.component_coverage_epoch(folder)
    coverage = (AuthoredComponentOverride("bbbbbbbb", None, None, ini, "TextureOverridePart"),)
    edit.cache_component_overrides(folder, token, [ini], coverage, epoch=epoch)

    ModPreview(None).clear_loaded_model()
    assert edit.has_pending(folder)
    assert edit.snapshot_token(folder) == token
    assert edit.cached_component_overrides(folder, token, [ini]) is None
    edit.cache_component_overrides(folder, token, [ini], coverage, epoch=epoch)
    assert edit.cached_component_overrides(folder, token, [ini]) is None

    new_epoch = edit.component_coverage_epoch(folder)
    edit.cache_component_overrides(folder, token, [ini], coverage, epoch=new_epoch)
    assert edit.cached_component_overrides(folder, token, [ini]) == coverage


def test_switching_mods_rejects_late_coverage_even_after_reopen(tmp_path):
    folders = [tmp_path / name for name in ("first", "second")]
    paths = []
    for folder in folders:
        folder.mkdir()
        path = folder / "mod.ini"
        path.write_text("[TextureOverridePart]\nhash = aaaaaaaa\n", encoding="utf-8")
        paths.append(str(path))
    first, second = map(str, folders)
    preview = ModPreview(None)
    edit.load_documents(first, [paths[0]])
    token = edit.snapshot_token(first)
    epoch = edit.component_coverage_epoch(first)
    edit.cache_component_overrides(first, token, [paths[0]], (), epoch=epoch)
    assert edit.cached_component_overrides(first, token, [paths[0]]) == ()

    preview.clear_loaded_model()
    edit.load_documents(second, [paths[1]])
    preview.clear_loaded_model()
    edit.load_documents(first, [paths[0]])
    current = edit.snapshot_token(first)
    edit.cache_component_overrides(first, token, [paths[0]], (), epoch=epoch)
    assert current != token
    assert edit.cached_component_overrides(first, current, [paths[0]]) is None


def test_rollback_does_not_restore_cleared_preview_cache(tmp_path):
    path = tmp_path / "mod.ini"
    path.write_text("[TextureOverridePart]\nhash = aaaaaaaa\n", encoding="utf-8")
    folder, ini = str(tmp_path), str(path)
    edit.load_documents(folder, [ini])
    token = edit.snapshot_token(folder)
    epoch = edit.component_coverage_epoch(folder)
    edit.cache_component_overrides(folder, token, [ini], (), epoch=epoch)
    with pytest.raises(ValueError), edit.transaction(folder, [ini]):
        edit.clear_component_coverage()
        raise ValueError("cancel")
    assert edit.cached_component_overrides(folder, token, [ini]) is None
