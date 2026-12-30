from concurrent.futures import ThreadPoolExecutor
from threading import Event, current_thread, main_thread
from types import SimpleNamespace

import pytest

from app.bridge.asset_preview import AssetPreview
from app.bridge.mod_preview import ModPreview
from app.session import edit as edit_session


class _Access:
    def asset_folder(self, path):
        return path

    def mod_folder(self, path):
        return path


class _Publication:
    def __init__(self, events):
        self.events = events

    def register(self, *args, **kwargs):
        return "/texture/0"

    def commit(self, **kwargs):
        self.events.append(("commit", kwargs))
        return True

    def release(self):
        self.events.append(("release",))

    def discard(self):
        self.events.append(("discard",))


def test_direct_asset_load_publishes_geometry_before_commit(monkeypatch):
    events = []
    publication = _Publication(events)
    preview = AssetPreview(_Access())
    monkeypatch.setattr(
        preview, "_asset_selection",
        lambda _folder: ("asset", {"type": "GIMI", "path": "root"},
                         {}, {"path": "asset-01"}),
    )
    monkeypatch.setattr(
        "app.bridge.asset_preview.server.begin_texture_publication",
        lambda _folder: publication)
    monkeypatch.setattr(
        "app.bridge.asset_preview.asset_loader.load_asset",
        lambda *_args, **_kwargs: SimpleNamespace(
            payload={"meshes": {"Component01": {}}}),
    )
    monkeypatch.setattr(
        "app.bridge.asset_preview.server.publish_payload_geometry",
        lambda *_args, **_kwargs: events.append(("publish",)),
    )

    result = preview.load_asset("asset")

    assert result == {"meshes": {"Component01": {}}}
    assert [event[0] for event in events] == ["publish", "commit"]


@pytest.fixture
def fill(api_root, tmp_path, monkeypatch):
    events, plans = [], []
    preview = AssetPreview(_Access())
    mod = ModPreview(_Access())
    monkeypatch.setattr(mod, "_load_asset_folders", lambda: [])
    path = tmp_path / "active.ini"
    path.write_bytes(b"; active")
    (tmp_path / "DISABLEDPart.ini").write_bytes(b"; disabled")

    class Plan:
        status = "ready"
        asset_type = "GIMI"
        root = "asset-root"
        asset = {"path": "asset-01"}
        missing_parts = ("hair",)

        def to_dict(self):
            return {"status": self.status, "coverage": {}}

    def plan(context, *, component_overrides):
        plans.append([doc.to_string() for doc in context.docs.values()])
        return Plan()

    monkeypatch.setattr("app.bridge.asset_preview.plan_missing_asset_parts", plan)
    monkeypatch.setattr(
        "app.bridge.asset_preview.server.begin_texture_publication",
        lambda _folder, source=None: _Publication(events))
    monkeypatch.setattr(
        "app.bridge.asset_preview.asset_loader.load_asset_parts",
        lambda *_args, **_kwargs: SimpleNamespace(parts=["hair"], warnings=[]),
    )
    monkeypatch.setattr(
        "app.bridge.asset_preview.build_asset_fill_payload",
        lambda *_args, **_kwargs: {"geometry": {"url": "/geometry/fill"},
                                   "meshes": {"Component02": {}},
                                   "metadata": {"asset": {}}},
    )
    published = []
    monkeypatch.setattr(
        "app.bridge.asset_preview.server.publish_payload_geometry",
        lambda *_args, **kwargs: published.append(kwargs),
    )
    monkeypatch.setattr(
        "app.bridge.asset_preview.analyze_mod_inis",
        lambda _ini: SimpleNamespace(
            texture_override_indexes=[], component_texture_bindings=[], component_overrides=(),
            draw_diagnostics=[]))

    monkeypatch.setattr("app.bridge.asset_preview.server.release_geometry",
                        lambda url: events.append(("geometry", url)))
    monkeypatch.setattr("app.bridge.asset_preview.AnimationSessions",
                        lambda: SimpleNamespace(clear=lambda: events.append(("animations",))))

    def load():
        return preview.load_missing_asset_parts(api_root, mod.authoritative_context)

    yield SimpleNamespace(preview=preview, mod=mod, load=load, path=path,
                          events=events, plans=plans, published=published)
    preview.clear_fill()


def test_fill_replans_on_reopen_and_selected_ini_change(api_root, fill):
    result = fill.load()
    assert result["status"] == "loaded"
    assert fill.published == [{"replace": False}]
    assert fill.events == [("commit", {"replace": False})]
    assert fill.load()["fill_id"] == result["fill_id"]
    fill.preview.clear_fill(api_root)
    edit_session.discard(api_root)
    fill.path.write_bytes(b"; changed")
    assert fill.load()["fill_id"] != result["fill_id"]
    edit_session.discard(api_root)
    fill.mod.authoritative_context(api_root, disabled_ini=True)
    assert fill.load()["status"] == "loaded"
    assert fill.plans == [["; active"], ["; changed"], ["; disabled"]]


@pytest.mark.parametrize("action", ["switch", "clear", "remove", "reload"])
def test_invalidation_during_fill_authorization(api_root, fill, monkeypatch, tmp_path, action):
    started, resume = Event(), Event()

    def authorize(path):
        if current_thread() is not main_thread():
            started.set()
            assert resume.wait(5)
        return path

    monkeypatch.setattr(fill.preview._access, "mod_folder", authorize)
    other = tmp_path / "other"
    other.mkdir()
    path = other / "second.ini"
    path.write_bytes(b"; original")
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(fill.load)
        try:
            assert started.wait(5)
            if action == "switch":
                fill.preview.clear_fill()
                edit_session.load_documents(str(other), [str(path)])
                edit_session.update_text(str(other), path.name, "; pending")
            elif action == "clear":
                fill.preview.clear_fill(api_root)
            elif action == "remove":
                fill.preview.remove_missing_asset_parts(api_root)
            else:
                assert fill.load()["status"] == "loaded"
        finally:
            resume.set()
        assert pending.result() == {"status": "stale"}
    if action == "switch":
        assert edit_session.has_pending(str(other))
    assert len(fill.plans) == int(action == "reload")


@pytest.mark.parametrize("action", ["clear", "replace", "edit", "reopen"])
def test_late_fill_never_publishes_after_invalidation(api_root, fill, monkeypatch, action):
    started, resume = Event(), Event()
    bind = fill.preview._bind_fill_texture_rules

    def pause(*args):
        bind(*args)
        if not started.is_set():
            started.set()
            assert resume.wait(5)

    monkeypatch.setattr(fill.preview, "_bind_fill_texture_rules", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(fill.load)
        try:
            assert started.wait(5)
            if action == "clear":
                fill.preview.clear_fill()
            elif action == "edit":
                edit_session.update_text(api_root, fill.path.name, "; edited")
            elif action == "reopen":
                edit_session.discard(api_root)
                fill.mod.authoritative_context(api_root)
            else:
                winner = fill.load()
                assert winner["status"] == "loaded"
        finally:
            resume.set()
        assert pending.result() == {"status": "stale"}
    if action == "replace":
        assert fill.load()["fill_id"] == winner["fill_id"]
        fill.preview.clear_fill()
        assert fill.published == [{"replace": False}]
        assert fill.events == [("commit", {"replace": False}), ("discard",), ("release",),
                               ("geometry", "/geometry/fill"), ("animations",)]
    else:
        assert fill.events == [("discard",)]
        assert not fill.published


def test_delayed_remove_cannot_detach_replacement(api_root, fill, monkeypatch):
    first = fill.load()
    started, resume = Event(), Event()
    lock = fill.preview._preview_lock

    class PausedLock:
        def __enter__(self):
            if current_thread() is not main_thread():
                started.set()
                assert resume.wait(5)
            lock.acquire()

        def __exit__(self, *_):
            lock.release()

    monkeypatch.setattr(fill.preview, "_preview_lock", PausedLock())
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(fill.preview.remove_missing_asset_parts, api_root, first["fill_id"])
        try:
            assert started.wait(5)
            fill.preview.clear_fill(api_root)
            replacement = fill.load()
        finally:
            resume.set()
        assert pending.result()["stale"]
    assert fill.load()["fill_id"] == replacement["fill_id"]
    assert fill.events.count(("release",)) == 1
