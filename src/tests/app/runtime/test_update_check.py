import io
import json

import pytest

from app.runtime import update_check
from app.settings import paths

PAGE = update_check.RELEASES_URL + "/tag/v9.0.0"


@pytest.mark.parametrize(
    ("current", "latest", "expected"),
    [
        ("4.0.0", ("v4.0.1", PAGE), True),
        ("4.0.0", ("v10.0.0", PAGE), True),
        ("4.0.0", ("v4.0", PAGE), False),
        ("4.0.0", ("v3.9.9", PAGE), False),
        ("4.0.0", None, False),
        ("not-a-version", ("v9.0.0", PAGE), False),
    ],
)
def test_find_update_compares_numeric_versions(monkeypatch, current, latest, expected):
    monkeypatch.setattr(update_check, "fetch_latest_release", lambda: latest)
    found = update_check.find_update(current)

    assert (found is not None) is expected


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"tag_name": "v9.0.0", "html_url": PAGE}, ("v9.0.0", PAGE)),
        # A reply may never redirect the browser off this project's releases.
        (
            {"tag_name": "v9.0.0", "html_url": "https://example.invalid/x"},
            ("v9.0.0", update_check.RELEASES_URL),
        ),
        ({"tag_name": "v9.0.0", "html_url": PAGE, "prerelease": True}, None),
        ({"tag_name": "v9.0.0", "html_url": PAGE, "draft": True}, None),
        ({"tag_name": "nightly", "html_url": PAGE}, None),
        (["unexpected"], None),
    ],
)
def test_fetch_latest_release_validates_reply(monkeypatch, payload, expected):
    monkeypatch.setattr(
        update_check.urllib.request,
        "urlopen",
        lambda *a, **k: io.BytesIO(json.dumps(payload).encode()),
    )

    assert update_check.fetch_latest_release() == expected


def test_fetch_latest_release_is_silent_when_offline(monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr(update_check.urllib.request, "urlopen", fail)

    assert update_check.fetch_latest_release() is None


def _check(monkeypatch, find=lambda: ("v9.0.0", PAGE), skipped=None):
    opened, saved = [], []
    monkeypatch.setattr(update_check, "find_update", find)
    monkeypatch.setattr(update_check.webbrowser, "open", opened.append)
    monkeypatch.setattr(update_check, "load_skipped_version", lambda: skipped)
    monkeypatch.setattr(update_check, "save_skipped_version", saved.append)
    return update_check.UpdateCheck(), opened, saved


@pytest.mark.parametrize(
    ("skipped", "offered"),
    [(None, True), ("v8.0.0", True), ("v9.0.0", False), ("v9.1.0", False)],
)
def test_skipped_version_hides_only_that_release(monkeypatch, skipped, offered):
    check, _, _ = _check(monkeypatch, skipped=skipped)

    result = check.check()

    assert result == (
        {"tag": "v9.0.0", "current": update_check.APP_VERSION} if offered else None
    )


def test_open_and_skip_act_only_on_the_offered_release(monkeypatch):
    check, opened, saved = _check(monkeypatch)

    # Nothing was offered yet, so neither action may do anything.
    assert (check.open_page(), check.skip()) == (False, False)
    check.check()
    assert (check.open_page(), check.skip()) == (True, True)
    assert (opened, saved) == ([PAGE], ["v9.0.0"])

    # A later check that finds nothing withdraws the offer.
    monkeypatch.setattr(update_check, "find_update", lambda: None)
    assert check.check() is None
    assert (check.open_page(), check.skip()) == (False, False)
    assert (opened, saved) == ([PAGE], ["v9.0.0"])


def test_check_swallows_failures(monkeypatch):
    def boom():
        raise RuntimeError("boom")

    check, _, _ = _check(monkeypatch, find=boom)

    assert check.check() is None


def test_skip_is_persisted_without_losing_other_config(tmp_path, monkeypatch):
    config_file = tmp_path / "config.json"
    config_file.write_text(
        json.dumps({"version": 1, "modFolders": [], "other": {"keep": True}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(paths, "config_path", lambda: str(config_file))

    assert update_check.load_skipped_version() is None
    update_check.save_skipped_version("v9.0.0")

    stored = json.loads(config_file.read_text(encoding="utf-8"))
    assert stored["other"] == {"keep": True}
    assert update_check.load_skipped_version() == "v9.0.0"

    config_file.write_text("{ not json", encoding="utf-8")
    update_check.save_skipped_version("v10.0.0")
    assert config_file.read_text(encoding="utf-8") == "{ not json"
    assert update_check.load_skipped_version() is None
