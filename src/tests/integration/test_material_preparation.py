"""Exercise dispatched material preparation through the publication boundary."""

from app.bridge.mod_preview import ModPreview
from app.mods import load_modules, loader
from app.runtime import server
from app.mods.enrichment import _assign_material_profiles
from tests.support.material_model import prepare_verified_model


def test_publication_preserves_dispatched_materials_and_saved_selection(tmp_path, monkeypatch):
    context, initial, _ = prepare_verified_model(tmp_path, monkeypatch)
    original = next(iter(initial["meshes"].values()))
    assert original["material_kind"] == "face"
    assert original["material_source_kind"]["kind"] == "face"
    assert original["material_base_profile_id"] in initial["metadata"]["material_profiles"]
    label = next(iter(initial["meshes"]))
    context.metadata = {"textures": {original["identity"]["key"]: {
        "tex_key": "other.dds", "label": "Other", "manual": True}}}
    calls = []
    resolve = load_modules.resolve

    class SelectedMaterialModule:
        def assign(self, meshes, game):
            calls.append("assign")
            table = resolve(game, "material_profiles").assign(meshes, game)
            base_id = next(iter(meshes.values()))["material_base_profile_id"]
            table[base_id]["selected_module_marker"] = True
            table["test-profile"] = {"id": "test-profile"}
            return table

    monkeypatch.setattr(load_modules, "resolve", lambda game, slot:
        SelectedMaterialModule() if slot == "material_profiles" else resolve(game, slot))
    events = []

    class Publication:
        register = staticmethod(lambda *_: "/registered")
        register_menu_image = staticmethod(lambda *_: "/menu")
        set_game_profile = staticmethod(lambda *_: None)
        commit = staticmethod(lambda: events.append("commit"))
        discard = staticmethod(lambda: events.append("discard"))

    preview = ModPreview(None)
    monkeypatch.setattr(preview, "authoritative_context", lambda *_args, **_kw: (str(tmp_path), {}, context))
    monkeypatch.setattr(server, "begin_texture_publication", lambda *_: Publication())
    monkeypatch.setattr(server, "publish_payload_geometry", lambda *_: events.append("geometry"))
    result = preview.load_mod(str(tmp_path))
    assert calls == ["assign"]
    assert events == ["geometry", "commit"]
    assert "test-profile" in result["metadata"]["material_profiles"]
    selected = result["meshes"][label]
    assert selected["material_kind"] == "unknown"
    assert selected["material_source_kind"]["kind"] == "face"
    assert selected["material_base_profile_id"] in result["metadata"]["material_profiles"]
    assert result["metadata"]["material_profiles"][selected["material_base_profile_id"]]["selected_module_marker"]
    assert selected["material_source_profile_id"] in result["metadata"]["material_profiles"]
    semantic = loader.load_mesh_semantics(context, {label})
    assert calls == ["assign", "assign"]
    assert semantic["meshes"][label]["material_kind"] == "unknown"
    assert semantic["meshes"][label]["material_source_kind"] == selected["material_source_kind"]
    assert preview._materials[str(tmp_path)] is context.materials
    monkeypatch.setattr(loader, "load_mod", lambda **kwargs: {"error": "load failed"})
    assert preview.load_mod(str(tmp_path)) == {"error": "load failed"}
    assert events[-1] == "discard"
    assert not preview._materials


def test_exact_kind_retains_base_and_deduplicates_source_profiles():
    # A synthetic binding-dependent classification exercises an exact-kind rule.
    def draw():
        return {"material_kind_evidence": {"kind": "body", "reliable": True},
                "material_features": {"bindings": {"tex_key": "diffuse::paint"}}}

    meshes = {"a": draw(), "b": draw()}
    profiles = _assign_material_profiles(meshes, {"id": "wuwa", "texture_api": "rabbitfx"})
    assert set(profiles) == {"wuwa:rabbitfx", "wuwa:rabbitfx:body"}
    for entry in meshes.values():
        assert entry["material_profile_id"] == entry["material_source_profile_id"] == "wuwa:rabbitfx:body"
        assert entry["material_base_profile_id"] == "wuwa:rabbitfx"
