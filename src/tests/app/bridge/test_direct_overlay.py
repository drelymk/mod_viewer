"""Exercise both model builders through the same profile slot and authorized package route."""

from dataclasses import replace
import threading

import pytest

from app.assets.game_extract import nte, nte_layout
from app.bridge.asset_preview import AssetPreview
from app.bridge.package_mod_preview import PackageModPreview
from app.mods.package_modules import direct_overlay, extraction_source
from app.runtime import server
from app.settings import game_folders
from tests.app.assets.test_nte_assets import CHARACTER, MESH, FakeClient, _mesh, _rows
from tests.support.package_mods import package_profile, write_container
from .test_package_mod_preview import _Access


@pytest.fixture
def package(tmp_path, monkeypatch):
    mapping = tmp_path / "mapping"
    mapping.write_bytes(b"fixture")
    folder = tmp_path / "package"
    write_container(folder, "bundle", ["HT/Content/Characters/Player/synthetic_char/synthetic_skin.uasset",
                                       "HT/Content/Characters/Player/shared/material.uasset"])
    monkeypatch.setattr(extraction_source.asset_folders, "load_registry", lambda: [])
    monkeypatch.setattr(game_folders, "load_game_source",
                        lambda _: dict(path=str(tmp_path), mappings=str(mapping), key="fixture"))
    monkeypatch.setattr(nte.package_view, "signature", lambda *_: {})
    monkeypatch.setattr(nte_layout, "LAYOUT", replace(nte_layout.LAYOUT, physics_bones=lambda *args: None))
    monkeypatch.setattr(direct_overlay, "CACHE", direct_overlay.SceneCache())
    gate = threading.Event()
    opened = []
    rows, _, texture = _rows()
    rows[MESH][0]["Properties"] = {"Skeleton": {"ObjectPath": CHARACTER + "/Skeleton.Skeleton"}}

    class Client(FakeClient):
        def preview_mesh(self, package):
            assert package == MESH
            mesh = _mesh()
            mesh["bones"] = [dict(name=f"Bone{i}", parent=i - 1, translation=[0., 0., 0.],
                                  rotation=[0., 0., 0., 1.], scale=[1., 1., 1.]) for i in range(4)]
            return mesh

        def export(self, kind, *args, **kwargs):
            assert kind == "json"
            return super().export(kind, *args, **kwargs)

        def texture(self, *args):
            assert gate.wait(5)
            return super().texture(*args)

        def close(self):
            self.files = {file.suffix for file in self.work.rglob("*") if file.is_file()}

    def mount(source, containers, work, cancel):
        client = Client(work, rows, {texture: (bytes(8), dict(format="PF_DXT1", width=4, height=4, srgb=True))},
                        {CHARACTER: [MESH]})
        opened.append(client)
        return client

    def forbidden(*args, **kwargs):
        pytest.fail("Conversion must not run during direct preview")

    monkeypatch.setattr(nte.package_view, "open_client", mount)
    monkeypatch.setattr(nte, "build_asset", forbidden)
    monkeypatch.setattr(nte.asset_index, "build_index", forbidden)
    monkeypatch.setattr(nte.pipeline, "verify_candidates", forbidden)
    monkeypatch.setattr(nte.pipeline, "capture", forbidden)
    monkeypatch.setattr(nte.package_view, "build", forbidden)
    access = _Access()
    preview = PackageModPreview(access, AssetPreview(access))
    try:
        with package_profile(tmp_path / "profiles", "direct_overlay"):
            yield preview, str(folder), opened, gate
    finally:
        gate.set()
        preview.clear_loaded_model()


@pytest.mark.parametrize("has_empty_library", [False, True])
def test_direct_geometry_texture_rig_then_cached_reopen(package, has_empty_library, monkeypatch, tmp_path):
    if has_empty_library:
        monkeypatch.setattr(extraction_source, "_asset_folders", lambda _: [(str(tmp_path), {})])
    preview, folder, opened, gate = package
    payload = preview.load_if_package(folder, progressive=True)
    info = payload["metadata"]["package_mod"]
    status = info["direct"]
    assert len(payload["meshes"]) == 3 and not payload["textures"] and not status["done"]
    assert [row["id"] for row in info["characters"]] == ["synthetic_char"]
    assert info["characters"][0]["replaced_mesh"]
    assert preview.status(status["session"], status["revision"]) == {"unchanged": True}
    gate.set()
    assert preview._direct.job.finished.wait(5)
    final = preview.status(status["session"], status["revision"])
    assert any(w["code"] == "animation_error" for w in final["warnings"]) == has_empty_library
    assert final["done"] and len(final["textures"]) == 1 and len(final["bindings"]) == 3
    assert set(final["skinned"]) == set(payload["meshes"])
    skin = preview._asset_preview.get_skinning_preview(final["rig_session"])
    assert len(skin["game_rigs"]) == 1
    metadata = preview._asset_preview.get_skinning_preview(final["rig_session"], metadata_only=True)
    assert "data" not in metadata and metadata["game_rigs"] == skin["game_rigs"]
    assert opened[0].files == {".json", ".tex"} and not opened[0].work.exists()
    previous = preview._direct.publication
    cached = preview.load_if_package(folder)
    assert len(opened) == 1
    assert cached["geometry"]["url"] != payload["geometry"]["url"]
    assert cached["textures"] != final["textures"] and len(cached["textures"]) == 1
    assert cached["metadata"]["asset"]["rig_session"] != final["rig_session"]
    assert not server._lookup_texture(previous.token, "0")
    assert not preview.clear_loaded_model(status["session"])
    assert "error" in preview.status(status["session"], 0)


def test_cancel_before_texture_completion_never_admits_cache_or_updates_replacement(package):
    preview, folder, opened, gate = package
    first = preview.load_if_package(folder, progressive=True)["metadata"]["package_mod"]["direct"]
    old = preview._direct.job
    second = preview.load_character(folder, "synthetic_char", progressive=True)
    gate.set()
    assert old.finished.wait(5) and old.cancel.is_set()
    assert preview._direct.job.finished.wait(5)
    assert "error" in preview.status(first["session"], 0)
    current = second["metadata"]["package_mod"]["direct"]
    assert preview.status(current["session"], 0)["done"]
    assert len(opened) == 2 and not any(item.work.exists() for item in opened)
    assert len(direct_overlay.CACHE._entries) == 1


def test_texture_failure_keeps_static_geometry_and_rig_without_caching_failure(package, monkeypatch):
    preview, folder, opened, gate = package
    gate.set()

    def unreadable(*args):
        raise ValueError("Unknown texture format.")

    monkeypatch.setattr(FakeClient, "texture", unreadable)
    payload = preview.load_if_package(folder)
    status = payload["metadata"]["package_mod"]["direct"]
    assert status["done"] and len(status["skinned"]) == 3 and status["rig_session"]
    assert not payload["textures"] and not any(m["texture_pending"] for m in payload["meshes"].values())
    assert any(w["code"] == "texture_error" for w in status["warnings"])
    assert not direct_overlay.CACHE._entries and not opened[0].work.exists()


def test_cache_respects_display_pin_byte_and_entry_limits():
    owner = threading.Event()
    cache = direct_overlay.SceneCache(budget=1024)
    cache.pin(0, owner)
    for key in range(6):
        cache.put(key, bytes(64), owner)
    assert cache.get(0) is not None and cache.get(1) is None
    assert len(cache._entries) == 4
    cache.put(6, bytes(800), owner)
    assert set(cache._entries) == {0, 6}
    cache.put(7, bytes(1024), owner)
    assert cache.get(7) is None
    owner.set()
    cache.put(8, bytes(950), threading.Event())
    assert set(cache._entries) == {8}
