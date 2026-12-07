import pytest

from app.bridge.api import ModViewerAPI
from app.settings import mod_folders
from app.settings import paths


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "config_path", lambda: str(tmp_path / "config.json"))
    api = ModViewerAPI()
    api.events = []
    api.focused = []
    monkeypatch.setattr(api, "_emit_ui_event", lambda name, detail: api.events.append((name, detail)))
    api._launches._emit = api._emit_ui_event
    api._launches._focus = lambda: api.focused.append(True)
    return api


def test_forwarded_request_lifecycle_queues_then_pushes_and_authorizes(api, tmp_path):
    first = tmp_path / "first-mod"
    second = tmp_path / "second-mod"
    third = tmp_path / "third-mod"
    for folder in (first, second, third):
        folder.mkdir()

    # Before the page consumes its startup request, the latest request replaces it.
    api._receive_launch_request({"path": str(first), "disabled_ini": False})()
    api._receive_launch_request({"path": str(second), "disabled_ini": True})()
    assert api.events == []
    assert api.consume_startup_request() == {
        "path": mod_folders.normalize_path(str(second)),
        "disabled_ini": True,
    }
    assert api.consume_startup_request() is None

    # Afterwards each request is pushed to the running page as an event.
    api._receive_launch_request({"path": str(third), "disabled_ini": False})()
    assert api.events == [
        (
            "mod-viewer-launch-request",
            {"path": mod_folders.normalize_path(str(third)), "disabled_ini": False},
        )
    ]
    assert api._access.mod_folder(str(third)) == mod_folders.normalize_path(str(third))
    assert api._access.was_picker_selected(str(third)) is False

    # A focus-only request touches neither the startup request nor the page.
    api.events.clear()
    api._receive_launch_request({"path": None, "disabled_ini": False})()
    assert api.events == []
    assert len(api.focused) == 4


def test_forwarded_request_for_an_unusable_path_is_rejected_without_authorizing(api, tmp_path):
    missing = tmp_path / "missing-mod"

    assert api._receive_launch_request({"path": str(missing), "disabled_ini": False}) is None
    assert api._receive_launch_request({"path": "relative", "disabled_ini": False}) is None
    with pytest.raises(PermissionError):
        api._access.mod_folder(str(missing))
    assert api.consume_startup_request() is None
