from types import SimpleNamespace
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import threading

import pytest

from app.bridge.mod_preview import ModPreview
from core.geometry.skinning import SkinningSource
from core.ini.document import IniDocument
from tests.support_snapshot import snapshot_context
from app.session import edit as edit_session
from app.mods import loader, metadata
from core.geometry.mesh_builder import GeometryBlob
from tests.support.model_data import basic_model_ini, triangle_geometry
from app.runtime import server


@pytest.mark.parametrize("reload", [False, True])
@pytest.mark.parametrize("loaded", [False, True])
def test_texture_pick_cannot_publish_into_reloaded_model(tmp_path, monkeypatch, reload, loaded):
    preview = ModPreview(_Access())
    folder = str(tmp_path)
    publication = server.begin_texture_publication(folder)
    publication.commit()
    session = loader.MaterialSession()
    if loaded:
        preview._current_model_folder = folder
        preview._materials[folder] = session
    started, resume = threading.Event(), threading.Event()

    def encode(*args, texture_source, **kwargs):
        assert texture_source is not None
        started.set()
        assert resume.wait(5)
        return dict(uri="/registered", tex_key="diffuse::picked.png")

    monkeypatch.setattr("app.bridge.mod_preview.encode_texture_file", encode)
    window = SimpleNamespace(create_file_dialog=lambda *a, **kw: ["picked.png"])
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            pick = executor.submit(preview.pick_texture_file, window, folder)
            assert started.wait(5)
            if reload:
                preview.clear_loaded_model()
                publication = server.begin_texture_publication(folder)
                publication.commit()
                preview._current_model_folder = folder
                preview._materials[folder] = loader.MaterialSession()
            resume.set()
            result = pick.result(timeout=5)
        if reload:
            assert result is None
            assert not preview._materials[folder].published
            assert not session.published
        elif loaded:
            assert result["tex_key"] in session.published
        else:
            assert result["tex_key"] == "diffuse::picked.png"
            assert not session.published
    finally:
        resume.set()
        publication.release()


class _Access:
    def mod_folder(self, path):
        return path


def test_diagnostics_reuses_matching_analysis_findings_and_rechecks_after_edit(tmp_path, monkeypatch):
    path = tmp_path / "mod.ini"
    path.write_text("[TextureOverridePart]\nhash = aaaaaaaa\n", encoding="utf-8")
    folder, ini = str(tmp_path), str(path)
    edit_session.load_documents(folder, [ini])
    token = edit_session.snapshot_token(folder)
    epoch = edit_session.component_coverage_epoch(folder)
    findings = [{"code": "initial"}]
    edit_session.cache_component_overrides(folder, token, [ini], (), epoch=epoch,
                                           draw_diagnostics=findings)
    findings[0]["code"] = "changed"
    scans = []
    monkeypatch.setattr("app.bridge.mod_preview.analyze_mod_inis", lambda *a, **kw:
                        scans.append(True) or SimpleNamespace(draw_diagnostics=[{"code": "fresh"}]))
    monkeypatch.setattr("app.bridge.mod_preview.analyze_mod", lambda *a, **kw:
                        {"findings": kw["draw_diagnostics"]})
    preview = ModPreview(_Access())
    assert preview.get_diagnostics(folder) == {"findings": [{"code": "initial"}]}
    assert not scans

    with edit_session.transaction(folder, [ini]) as transaction:
        transaction.document(ini).replace_lines(1, 2, ["hash = bbbbbbbb"])
    assert preview.get_diagnostics(folder) == {"findings": [{"code": "fresh"}]}
    assert scans == [True]
    edit_session.discard(folder)


class _Publication:
    def __init__(self, events):
        self.events = events
        self.game_profile = "unknown"

    def register(self, *args, **kwargs):
        return "/texture/0"

    def register_menu_image(self, path):
        return "/texture/menu.png"

    def set_game_profile(self, value):
        self.events.append(("profile", value))
        self.game_profile = value

    def commit(self, **kwargs):
        self.events.append(("commit", kwargs))

    def discard(self):
        self.events.append(("discard",))


def _context(paths=()):
    return snapshot_context("mod", paths)


def test_ini_removal_lifecycle_preserves_siblings_staged_edits_and_source_files(
        api_root, tmp_path, monkeypatch):
    preview = ModPreview(_Access())
    monkeypatch.setattr(preview, "_load_asset_folders", lambda: [])
    original = basic_model_ini()
    relatives = ["Root.ini", "one/Part.ini", "two/Part.ini"]
    for relative in relatives:
        ini = tmp_path / relative
        ini.parent.mkdir(parents=True, exist_ok=True)
        ini.write_text(original, encoding="utf-8")
        for name, data in triangle_geometry().items():
            (ini.parent / name).write_bytes(data)
    metadata_path = tmp_path / ".mod_viewer.json"
    metadata_path.write_text(json.dumps({"mesh_names": {"fixture": "Label"}}))

    def load():
        _, _, context = preview.authoritative_context(api_root)
        result = loader.load_mod(context=context, geometry=GeometryBlob())
        assert "error" not in result
        return context, result

    context, result = load()
    assert {mesh["identity"]["source"] for mesh in result["meshes"].values()} == set(relatives)
    staged_text = original + "\n; pending edit\n"
    edit_session.update_text(api_root, "two/Part.ini", staged_text)
    staged_doc = edit_session.document(api_root, "two/Part.ini")[1]
    edit_session.cache_diagnostics(api_root, {"fixture": True}, edit_session.diagnostics_snapshot(api_root)[0])

    assert preview.remove_ini(api_root, "one/Part.ini")["saved"]
    assert edit_session.cached_diagnostics(api_root) is None
    context, result = load()
    assert [record.relative_path for record in context.ini.records] == ["Root.ini", "two/Part.ini"]
    assert {mesh["identity"]["source"] for mesh in result["meshes"].values()} == {"Root.ini", "two/Part.ini"}
    assert edit_session.list_documents(api_root) == ["Root.ini", "two/Part.ini"]
    assert edit_session.document(api_root, "two/Part.ini")[1] is staged_doc
    assert edit_session.editable_text(staged_doc) == staged_text
    assert edit_session.dirty_documents(api_root) == {"two/Part.ini"}

    assert preview.remove_ini(api_root, "Root.ini")["saved"]
    edit_session.discard(api_root)
    context, result = load()
    assert [record.relative_path for record in context.ini.records] == ["two/Part.ini"]
    assert len(result["meshes"]) == 1
    assert preview.remove_ini(api_root, "two/Part.ini")["saved"]
    assert load()[1]["meshes"] == {}
    edit_session.discard(api_root)
    assert load()[1]["meshes"] == {}
    saved = json.loads(metadata_path.read_text())
    assert saved["removed_inis"] == ["one/Part.ini", "Root.ini", "two/Part.ini"]
    assert saved["mesh_names"] == {"fixture": "Label"}
    for relative in relatives:
        assert (tmp_path / relative).read_text() == original
    assert not list(tmp_path.rglob("*.BAK"))
    # Remaining utility INIs are valid even when all geometry INIs are excluded.
    (tmp_path / "Utility.ini").write_text("[Constants]\nglobal $value = 1\n")
    edit_session.discard(api_root)
    context, result = load()
    assert [record.relative_path for record in context.ini.records] == ["Utility.ini"]
    assert result["meshes"] == {}


def test_removing_last_disabled_ini_does_not_switch_to_active_selection(
        api_root, tmp_path, monkeypatch):
    for name in ["Active.ini", "DISABLEDPart.ini"]:
        (tmp_path / name).write_text(basic_model_ini())
    preview = ModPreview(_Access())
    monkeypatch.setattr(preview, "_load_asset_folders", lambda: [])
    _, _, context = preview.authoritative_context(api_root, disabled_ini=True)
    assert [record.relative_path for record in context.ini.records] == ["DISABLEDPart.ini"]
    assert preview.remove_ini(api_root, "DISABLEDPart.ini")["saved"]
    _, _, context = preview.authoritative_context(api_root)
    assert context.ini_paths == []
    result = loader.load_mod(context=context, geometry=GeometryBlob())
    assert "error" not in result
    assert result["meshes"] == {}


def test_ini_removal_failed_metadata_replace_keeps_ini_active(
        api_root, tmp_path, monkeypatch):
    ini = tmp_path / "Part.ini"
    ini.write_text(basic_model_ini())
    sidecar = tmp_path / ".mod_viewer.json"
    sidecar.write_text('{"fixture": true}\n')
    previous = sidecar.read_bytes()
    preview = ModPreview(_Access())
    edit_session.load_documents(api_root, [str(ini)])
    def fail(*_args):
        raise OSError("synthetic replacement failure")
    with monkeypatch.context() as patch:
        patch.setattr("app.mods.metadata_storage.os.replace", fail)
        assert "error" in preview.remove_ini(api_root, "Part.ini")
    assert sidecar.read_bytes() == previous
    assert edit_session.list_documents(api_root) == ["Part.ini"]
    assert preview.remove_ini(api_root, "Part.ini")["saved"]
    assert edit_session.list_documents(api_root) == []


@pytest.mark.parametrize("ini_name", ["../Other.ini", "nested/../Part.ini", "Unknown.ini"])
def test_ini_removal_rejects_unloaded_browser_paths(api_root, tmp_path, ini_name):
    ini = tmp_path / "Part.ini"
    ini.write_text(basic_model_ini())
    edit_session.load_documents(api_root, [str(ini)])
    assert "error" in ModPreview(_Access()).remove_ini(api_root, ini_name)
    assert not (tmp_path / metadata.METADATA_NAME).exists()


@pytest.mark.parametrize(
    "disabled_ini, expected_name",
    [(False, "Active.ini"), (True, "DISABLEDActive.ini")],
)
def test_authoritative_context_discovers_only_selected_ini_mode(
        disabled_ini, expected_name, monkeypatch):
    preview = ModPreview(_Access())
    discovered = []
    serialized = []
    ini_path = f"mod/{expected_name}"
    document = IniDocument.from_string("[Constants]\n", path=ini_path)

    def discover(folder, *, disabled=False, documents=None):
        discovered.append(disabled)
        documents[ini_path] = document
        return [ini_path]

    monkeypatch.setattr(
        "app.bridge.mod_preview.discover_ini_paths",
        discover,
    )
    monkeypatch.setattr(
        "app.bridge.mod_preview.edit_session.document_paths",
        lambda _folder: [],
    )
    monkeypatch.setattr(
        "app.bridge.mod_preview.edit_session.load_documents",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "app.bridge.mod_preview.edit_session.overrides_for",
        lambda _folder: serialized.append(True) or {},
    )
    monkeypatch.setattr(
        "app.bridge.mod_preview.edit_session.new_sections_for",
        lambda _folder: {},
    )
    monkeypatch.setattr(
        "app.bridge.mod_preview.edit_session.documents_for",
        lambda _folder: {ini_path: document},
    )
    monkeypatch.setattr(
        "app.bridge.mod_preview.metadata.load",
        lambda _folder: {},
    )
    monkeypatch.setattr(
        "app.bridge.mod_preview.asset_folders.load_registry",
        lambda: [],
    )

    _folder, _pending, context = preview.authoritative_context(
        "mod", disabled_ini=disabled_ini)

    assert discovered == [disabled_ini]
    assert context.ini_paths == [ini_path]
    assert serialized == []


def test_authoritative_context_reuses_discovery_document_on_reopen(
        tmp_path, monkeypatch):
    root = tmp_path / "Root.ini"
    nested = tmp_path / "nested" / "Child.ini"
    nested.parent.mkdir()
    root.write_text(
        "[TextureOverrideComponent01]\ndrawindexed = 3,0,0\n",
        encoding="utf-8")
    nested.write_text("[Constants]\nglobal $style = 0\n",
                      encoding="utf-8")
    original_load = IniDocument.load
    loads = []

    def load(path):
        loads.append(str(path))
        return original_load(path)

    monkeypatch.setattr(IniDocument, "load", load)
    from app.bridge import mod_preview
    original_discover = mod_preview.discover_ini_paths
    discovered = {}

    def discover(*args, **kwargs):
        paths = original_discover(*args, **kwargs)
        discovered.update(kwargs["documents"])
        return paths

    monkeypatch.setattr(mod_preview, "discover_ini_paths", discover)
    preview = ModPreview(_Access())
    folder = str(tmp_path)
    try:
        _folder, _pending, context = preview.authoritative_context(folder)
        assert Counter(loads) == {str(root): 1, str(nested): 1}
        assert context.ini.records[0].document is discovered[str(root)]
        assert edit_session.documents_for(folder)[str(root)] is discovered[str(root)]
        assert str(nested) not in discovered

        staged = context.ini.records[0].document
        with edit_session.transaction(folder, [str(root)]) as transaction:
            transaction.document(str(root)).replace_lines(
                1, 2, ["drawindexed = 6,0,0"])
        _folder, _pending, reopened = preview.authoritative_context(folder)
        assert Counter(loads) == {str(root): 1, str(nested): 1}
        assert reopened.ini.records[0].document is edit_session.peek(folder, str(root))
        assert reopened.ini.records[0].document is not staged
        assert "drawindexed = 6,0,0" not in staged.to_string()
        assert reopened.ini.records[0].sections[
            "TextureOverrideComponent01"] == ["drawindexed = 6,0,0"]
    finally:
        edit_session.discard(folder)


def test_diagnostics_first_reuses_discovery_document_on_open(tmp_path,
                                                            monkeypatch):
    root = tmp_path / "Root.ini"
    nested = tmp_path / "nested" / "Child.ini"
    nested.parent.mkdir()
    root.write_text(
        "[TextureOverrideComponent01]\ndrawindexed = 3,0,0\n",
        encoding="utf-8")
    nested.write_text("[Constants]\nglobal $style = 0\n",
                      encoding="utf-8")
    original_load = IniDocument.load
    loads = []

    def load(path):
        loads.append(str(path))
        return original_load(path)

    monkeypatch.setattr(IniDocument, "load", load)
    preview = ModPreview(_Access())
    folder = str(tmp_path)
    try:
        assert "summary" in preview.get_diagnostics(folder)
        assert Counter(loads) == {str(root): 1, str(nested): 1}
        discovered = edit_session.documents_for(folder)[str(root)]
        _folder, _pending, context = preview.authoritative_context(folder)
        assert context.ini.records[0].document is discovered
        assert Counter(loads) == {str(root): 1, str(nested): 1}
    finally:
        edit_session.discard(folder)


def test_diagnostics_reads_staged_documents_without_serializing(monkeypatch):
    preview = ModPreview(_Access())
    document = object()
    source = object()
    captured = {}

    monkeypatch.setattr(
        "app.bridge.mod_preview.edit_session.cached_diagnostics",
        lambda _folder: None)
    monkeypatch.setattr(
        "app.bridge.mod_preview.edit_session.diagnostics_snapshot",
        lambda _folder: (None, ["mod.ini"], source, {"mod.ini": document}))
    monkeypatch.setattr(
        "app.bridge.mod_preview.edit_session.overrides_for",
        lambda _folder: (_ for _ in ()).throw(
            AssertionError("diagnostics must not serialize staged documents")),
    )

    monkeypatch.setattr(edit_session, "cache_diagnostics", lambda folder, report, token: report)

    def analyze(_folder, **kwargs):
        captured.update(kwargs)
        return {"summary": {"issues": 0}, "issues": []}

    monkeypatch.setattr("app.bridge.mod_preview.analyze_mod", analyze)

    result = preview.get_diagnostics("mod")

    assert result["summary"]["issues"] == 0
    assert captured["overrides"] == {}
    assert captured["documents"] == {"mod.ini": document}


def test_model_skinning_preview_includes_validated_saved_bones(monkeypatch):
    preview = ModPreview(_Access())
    context = _context()
    context.metadata = {
        "weight": {"selected_bones": [{
            "source": "Component02\\Component02Blend.buf", "bone_id_offset": 0,
            "bone_ids": [9, True, -1, 7, 9],
        }]},
    }
    monkeypatch.setattr(
        preview, "authoritative_context",
        lambda _folder: ("mod", {}, context))
    result = preview.get_model_skinning_preview("mod")

    assert result["status"] == "error"
    assert result["code"] == "model_not_loaded"
    preview._skinning_manifests["mod"] = {}
    loaded_empty = preview.get_model_skinning_preview("mod")
    assert loaded_empty["status"] == "error"
    assert loaded_empty["saved_bones"] == result["saved_bones"]
    assert result["saved_bones"] == [{
        "source": "Component02/Component02Blend.buf", "bone_id_offset": 0,
        "source_key": "component02/component02blend.buf|offset=0",
        "bone_ids": [7, 9],
    }]


def test_single_and_bulk_skin_entries_share_source_descriptor():
    draw = SimpleNamespace(skinning_source=SkinningSource(
        file=r"Component02\Component02Blend.buf", stride=8, influence_count=4,
        encoding="wwmi_u8_4", bone_id_offset=24))
    decoded = SimpleNamespace(
        indices=b"index", weights=b"weight", vertex_count=1,
        influence_count=1, bone_ids=(45,), diagnostics={})

    single, _single_blob = ModPreview._skin_entry(decoded, draw, 0)
    bulk, _bulk_blob = ModPreview._skin_entry(decoded, draw, 11)

    assert single["source"] == bulk["source"] == {
        "key": "component02/component02blend.buf|offset=24",
        "file": "Component02/Component02Blend.buf",
        "bone_id_offset": 24,
        "bone_ids_model_wide": False,
    }


def test_load_commits_texture_publication_after_geometry(monkeypatch):
    events = []
    publication = _Publication(events)
    preview = ModPreview(_Access())
    context = _context()
    manifest = {"Component01-1": object()}
    monkeypatch.setattr(
        preview, "authoritative_context",
        lambda _folder, **_kwargs: ("mod", {}, context))
    monkeypatch.setattr(
        "app.bridge.mod_preview.server.begin_texture_publication",
        lambda _folder: publication)
    def load_model(**kwargs):
        kwargs["context"].skinning_manifest = manifest
        return {
            "meshes": {"Component01-1": {"identity": {"key": "mesh-identity-01"}}},
            "metadata": {"game": {"id": "genshin"}},
            "controls": {"present": {}},
        }

    monkeypatch.setattr(
        "app.bridge.mod_preview.mod_loader.load_mod", load_model)
    monkeypatch.setattr(
        "app.bridge.mod_preview.metadata.hydrate_textures",
        lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        "app.bridge.mod_preview.metadata.hydrate_present",
        lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        "app.bridge.mod_preview.server.publish_payload_geometry",
        lambda *_args, **_kwargs: events.append(("publish",)),
    )

    result = preview.load_mod("mod")

    assert result["meshes"] == {
        "Component01-1": {"identity": {"key": "mesh-identity-01"}}}
    assert [event[0] for event in events] == ["profile", "publish", "commit"]
    assert preview._active_mesh_keys == {"mod": {"Component01-1"}}
    assert preview._skinning_manifests == {"mod": manifest}


def test_load_forwards_disabled_mode_to_authoritative_context(monkeypatch):
    publication = _Publication([])
    preview = ModPreview(_Access())
    context = _context(["mod/DISABLEDActive.ini"])
    captured = {}

    def authoritative_context(_folder, *, disabled_ini=False, defer_assets=False):
        captured["disabled_ini"] = disabled_ini
        captured["defer_assets"] = defer_assets
        return "mod", {}, context

    monkeypatch.setattr(preview, "authoritative_context", authoritative_context)
    monkeypatch.setattr(
        "app.bridge.mod_preview.server.begin_texture_publication",
        lambda _folder: publication)

    def load_model(**kwargs):
        captured["context"] = kwargs["context"]
        return {
            "meshes": {"Component01-1": {"identity": {"key": "mesh-identity-01"}}},
            "metadata": {"game": {"id": "genshin"}},
            "controls": {"present": {}},
        }

    monkeypatch.setattr(
        "app.bridge.mod_preview.mod_loader.load_mod", load_model)
    monkeypatch.setattr(
        "app.bridge.mod_preview.metadata.hydrate_textures",
        lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        "app.bridge.mod_preview.metadata.hydrate_present",
        lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        "app.bridge.mod_preview.server.publish_payload_geometry",
        lambda *_args, **_kwargs: None,
    )

    preview.load_mod("mod", disabled_ini=True)

    assert captured["disabled_ini"] is True
    assert captured["defer_assets"] is True
    assert captured["context"].ini_paths == ["mod/DISABLEDActive.ini"]


def test_load_reports_disabled_ini_error_when_discovery_is_empty(monkeypatch):
    publication = _Publication([])
    preview = ModPreview(_Access())
    context = _context()
    monkeypatch.setattr(
        preview, "authoritative_context",
        lambda _folder, **_kwargs: ("mod", {}, context))
    monkeypatch.setattr(
        "app.bridge.mod_preview.server.begin_texture_publication",
        lambda _folder: publication)
    monkeypatch.setattr(
        "app.bridge.mod_preview.mod_loader.load_mod",
        lambda **_kwargs: {
            "error": "No active .ini files found in this folder.",
        })

    result = preview.load_mod("mod", disabled_ini=True)

    assert result["error"] == "No disabled .ini files found in this folder."
    assert publication.events == [("discard",)]


def test_failed_load_discards_publication_and_clears_active_meshes(monkeypatch):
    events = []
    publication = _Publication(events)
    preview = ModPreview(_Access())
    preview._active_mesh_keys["mod"] = {"old"}
    preview._skinning_manifests["mod"] = {"old": object()}
    monkeypatch.setattr(
        preview, "authoritative_context",
        lambda _folder, **_kwargs: ("mod", {}, _context()))
    monkeypatch.setattr(
        "app.bridge.mod_preview.server.begin_texture_publication",
        lambda _folder: publication)
    monkeypatch.setattr(
        "app.bridge.mod_preview.mod_loader.load_mod",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("load failed")),
    )

    with pytest.raises(RuntimeError, match="load failed"):
        preview.load_mod("mod")

    assert events == [("discard",)]
    assert "mod" not in preview._active_mesh_keys
    assert "mod" not in preview._skinning_manifests


def test_clear_loaded_model_releases_all_model_private_state():
    preview = ModPreview(_Access())
    preview._current_model_folder = "mod"
    preview._active_mesh_keys["mod"] = {"Component01-1"}
    preview._skinning_manifests["mod"] = {"Component01-1": object()}

    preview.clear_loaded_model()

    assert preview._current_model_folder is None
    assert preview._active_mesh_keys == {}
    assert preview._skinning_manifests == {}


def test_skinning_publications_follow_model_generation_and_fetch_lifecycle(
        monkeypatch):
    preview = ModPreview(_Access())
    blobs = {}
    released = []
    published = 0

    def publish(blob, *, replace=True):
        nonlocal published
        published += 1
        url = f"/geometry/test-{published}"
        blobs[url] = bytes(blob)
        return url

    def release(url):
        released.append(url)
        return blobs.pop(url, None) is not None

    monkeypatch.setattr(
        "app.bridge.mod_preview.server.publish_geometry", publish)
    monkeypatch.setattr(
        "app.bridge.mod_preview.server.release_geometry", release)

    generation = preview._model_generation
    first = preview._publish_skinning_geometry(b"old-model", generation)
    assert first in blobs
    preview.clear_loaded_model()
    assert first in released
    assert blobs == {}

    stale = preview._publish_skinning_geometry(b"stale-model", generation)
    assert stale is None
    assert stale not in blobs

    current = preview._publish_skinning_geometry(
        b"current-model", preview._model_generation)
    assert current in blobs
    blobs.pop(current)
    preview.clear_loaded_model()

    assert released == [first, "/geometry/test-2", current]
    assert blobs == {}
    assert preview._pending_skinning_geometry_urls == set()


def test_stale_skinning_publications_do_not_accumulate_under_repeated_reload(
        monkeypatch):
    preview = ModPreview(_Access())
    blobs = {}
    released = []

    def publish(blob, *, replace=True):
        url = f"/geometry/test-{len(blobs)}-{len(released)}"
        blobs[url] = bytes(blob)
        return url

    def release(url):
        released.append(url)
        blobs.pop(url, None)
        return True

    monkeypatch.setattr(
        "app.bridge.mod_preview.server.publish_geometry", publish)
    monkeypatch.setattr(
        "app.bridge.mod_preview.server.release_geometry", release)

    generation = preview._model_generation
    preview.clear_loaded_model()
    for _ in range(32):
        assert preview._publish_skinning_geometry(
            b"stale-model", generation) is None

    assert blobs == {}
    assert len(released) == 32
    assert preview._pending_skinning_geometry_urls == set()


def test_memory_diagnostics_report_resource_retention(monkeypatch):
    preview = ModPreview(_Access())
    preview._pending_skinning_geometry_urls.add("/geometry/weight")
    preview._last_weight_blob_bytes = 17
    monkeypatch.setattr(
        "app.bridge.mod_preview.server.geometry_stats",
        lambda: {"pending_blob_count": 2, "pending_blob_bytes": 23})
    assert preview.get_memory_diagnostics() == {
        "geometry": {"pending_blob_count": 2, "pending_blob_bytes": 23},
        "weight": {
            "pending_skinning_publication_count": 1,
            "last_weight_blob_bytes": 17,
        },
        "dds": {
            "cached_folder_count": 0,
            "classification_entry_count": 0,
        },
    }


def test_semantic_control_read_reuses_active_mesh_keys(monkeypatch):
    preview = ModPreview(_Access())
    preview._active_mesh_keys["mod"] = {"Component01-1"}
    captured = []
    monkeypatch.setattr(
        preview, "authoritative_context",
        lambda _folder: ("mod", {"KeyNew"}, _context()))
    monkeypatch.setattr(
        "app.bridge.mod_preview.mod_loader.load_control_state",
        lambda *args, **kwargs: captured.append((args, kwargs)) or {
            "controls": {"present": {}},
        })
    monkeypatch.setattr(
        "app.bridge.mod_preview.metadata.hydrate_present",
        lambda *_args, **_kwargs: None)

    result = preview.get_control_state("mod")

    assert result["controls"]["present"] == {}
    assert captured[0][1]["active_mesh_keys"] == {"Component01-1"}


def test_save_texture_color_forwards_complete_target_request(monkeypatch):
    preview = ModPreview(_Access())
    preview._active_mesh_keys["mod"] = {"Component01-1", "Component01-2"}
    context = _context()
    captured = []
    monkeypatch.setattr(
        preview, "authoritative_context",
        lambda _folder: ("mod", {}, context))
    monkeypatch.setattr(
        "app.bridge.mod_preview.save_texture_color",
        lambda *args, **kwargs: captured.append((args, kwargs)) or {
            "status": "ok", "tex_key": "diffuse::component01.dds",
            "saved_meshes": [{
                "semantic_key": "Component01-1", "metadata_key": "Component01::one",
            }],
        })
    targets = [{
        "semantic_key": "Component01-1", "metadata_key": "Component01::one",
        "adjustment": {"hue": 30},
    }]
    usage = [{
        "semantic_key": "Component01-1",
        "texture_keys": {
            "diffuse": "diffuse::component01.dds", "normal_map": None,
            "normal_data": None, "light_map": None,
            "material_map": None, "emission_map": None,
        },
    }]
    result = preview.save_texture_color(
        "mod", "diffuse::component01.dds", targets, usage)

    assert result["status"] == "ok"
    assert captured[0][0] == (
        context, {"Component01-1", "Component01-2"},
        "diffuse::component01.dds", targets, usage)
    assert captured[0][1] == {}


def test_save_texture_color_forwards_progress_callback(monkeypatch):
    preview = ModPreview(_Access())
    preview._active_mesh_keys["mod"] = {"Component01-1"}
    context = _context()
    callback = object()
    captured = []
    monkeypatch.setattr(
        preview, "authoritative_context",
        lambda _folder: ("mod", {}, context))
    monkeypatch.setattr(
        "app.bridge.mod_preview.save_texture_color",
        lambda *args, **kwargs: captured.append((args, kwargs)) or {
            "status": "error",
        })

    preview.save_texture_color(
        "mod", "diffuse::component01.dds", [], [], progress_callback=callback)

    assert captured[0][1] == {"progress_callback": callback}
def test_verified_shared_selection_migration_is_scoped_and_idempotent():
    from dataclasses import replace
    from types import SimpleNamespace

    from app.bridge.mod_preview import ModPreview
    from core.geometry.skinning import SkinningSource, skinning_source_descriptor

    old = SkinningSource("part/stream.blend", 8, 4, "wwmi_u8_4", 7)
    shared = replace(old, bone_id_namespace="wwmi_merged", bone_id_domain="a" * 64)
    old_key = skinning_source_descriptor(old)["key"]
    shared_key = skinning_source_descriptor(shared)["key"]
    saved = [{"source": old.file, "source_key": old_key, "bone_id_offset": 7, "bone_ids": [8, 10]},
             {"source": "other/stream.blend", "source_key": "other/stream.blend|offset=0",
              "bone_id_offset": 0, "bone_ids": [20]}]
    manifest = {"Mesh01": SimpleNamespace(skinning_source=shared)}
    migrated = ModPreview._migrate_merged_weight_selection(saved, manifest)
    assert next(row for row in migrated if row["source_key"] == shared_key)["bone_ids"] == [1, 3]
    assert not any(row["source_key"] == old_key for row in migrated)
    assert saved[0]["bone_ids"] == [8, 10]
    assert saved[1] in migrated
    assert ModPreview._migrate_merged_weight_selection(migrated, manifest) == migrated
    manifest["Mesh02"] = SimpleNamespace(skinning_source=old)
    both = ModPreview._migrate_merged_weight_selection(saved, manifest)
    assert saved[0] in both
    assert ModPreview._migrate_merged_weight_selection(both, manifest) == both


def test_diagnostics_discovery_cannot_replace_another_mods_staged_edits(tmp_path, monkeypatch):
    from app.bridge import mod_preview

    first = tmp_path / "first"
    first.mkdir()
    (first / "model.ini").write_text("; first")
    other = tmp_path / "other"
    other.mkdir()
    path = other / "model.ini"
    path.write_text("; other")
    discover = mod_preview.discover_ini_paths

    def switch_during_discovery(*args, **kwargs):
        paths = discover(*args, **kwargs)
        edit_session.load_documents(str(other), [str(path)])
        edit_session.update_text(str(other), path.name, "; staged")
        return paths

    monkeypatch.setattr(mod_preview, "discover_ini_paths", switch_during_discovery)
    try:
        report = ModPreview(_Access()).get_diagnostics(str(first))
        assert report["issues"][0]["code"] == "health_check_failed"
        assert edit_session.has_pending(str(other))
        assert edit_session.documents_for(str(other))[str(path)].to_string() == "; staged"
    finally:
        edit_session.discard(str(other))
        edit_session.discard(str(first))


@pytest.mark.parametrize("reopen", [False, True])
def test_late_diagnostics_retry_after_session_change(tmp_path, monkeypatch, reopen):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    path = tmp_path / "model.ini"
    path.write_text("; first")
    folder = str(tmp_path)
    preview = ModPreview(_Access())
    barrier = Barrier(2, timeout=10)
    seen = []

    def analyze(_folder, **kwargs):
        doc = kwargs["documents"][str(path)]
        if not seen:
            barrier.wait()
            barrier.wait()
        seen.append(doc.to_string())
        if reopen and len(seen) == 1:
            raise ValueError("stale failure")
        return {"text": seen[-1]}

    monkeypatch.setattr("app.bridge.mod_preview.analyze_mod", analyze)
    edit_session.load_documents(folder, [str(path)])
    try:
        with ThreadPoolExecutor() as workers:
            pending = workers.submit(preview.get_diagnostics, folder)
            barrier.wait()
            if reopen:
                edit_session.discard(folder)
                path.write_text("; second")
                edit_session.load_documents(folder, [str(path)])
            else:
                edit_session.update_text(folder, path.name, "; second")
            barrier.wait()
            report = pending.result()
        assert seen == ["; first", "; second"]
        assert report == {"text": "; second"}
        report.clear()
        assert preview.get_diagnostics(folder) == {"text": "; second"}
    finally:
        edit_session.discard(folder)


@pytest.mark.parametrize("reopen", [False, True])
def test_delayed_snapshot_keeps_its_own_documents_and_token(api_root, tmp_path, monkeypatch, reopen):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from app.bridge import mod_preview

    ini = tmp_path / "mod.ini"
    original = "[Constants]\n$active = 0\n"
    edited = original.replace("0", "1")
    ini.write_bytes(original.encode())
    preview = ModPreview(_Access())
    monkeypatch.setattr(preview, "_load_asset_folders", lambda: [])
    captured, resume = Event(), Event()
    build = mod_preview.build_mod_ini_snapshot

    def paused(*args, **kwargs):
        captured.set()
        assert resume.wait(5)
        return build(*args, **kwargs)

    monkeypatch.setattr(mod_preview, "build_mod_ini_snapshot", paused)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(preview.authoritative_context, api_root)
        try:
            assert captured.wait(5)
            if reopen:
                edit_session.discard(api_root)
                ini.write_bytes(edited.encode())
                edit_session.load_documents(api_root, [str(ini)])
            else:
                edit_session.update_text(api_root, ini.name, edited)
        finally:
            resume.set()
        _, _, old = pending.result()
    assert old.docs[str(ini)].to_string() == original
    current = edit_session.snapshot_token(api_root)
    assert current != old.snapshot_token
    edit_session.cache_texture_rules(api_root, old.snapshot_token, old.ini_paths, ([], ()))
    assert edit_session.cached_texture_rules(api_root, current, old.ini_paths) is None
