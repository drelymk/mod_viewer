"""Saved texture choices select the same kind during load and semantic refresh."""

from copy import deepcopy

import pytest
from PIL import Image

from app.mods import metadata
from app.mods.loader import MaterialSession
from app.mods.enrichment import _assign_material_profiles
from app.mods.metadata import _MAP_ROLES


@pytest.mark.parametrize("selection", ["override", "clear", "mixed"])
@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
def test_shared_pool_manual_map_wins_in_either_draw_order(tmp_path, selection, reverse):
    for name in ("paint.png", *(f"{role}_{kind}.png" for role in _MAP_ROLES for kind in ("authored", "picked"))):
        Image.new("RGB", (1, 1)).save(tmp_path / name)
    authored = {role: f"{role}::{role}_authored.png" for role in _MAP_ROLES}
    picked = {role: f"{role}::{role}_picked.png" for role in _MAP_ROLES}
    bindings = {"tex_key": "diffuse::paint.png", **{role + "_key": key for role, key in authored.items()}}
    draws = {name: dict(identity={"key": name}, source="sample.ini", component="part",
                        tex_key="diffuse::paint.png", material_features={"bindings": bindings},
                        material_kind_evidence={"kind": "body", "reliable": True},
                        texture_options=[{"tex_key": "diffuse::paint.png", **authored}])
             for name in ("first", "second")}
    if reverse:
        draws = dict(reversed(list(draws.items())))
    state = dict(tex_key="paint.png", label="Pick", manual=True)
    expected = {}
    for index, role in enumerate(_MAP_ROLES):
        action = selection if selection != "mixed" else ("override", "clear", "authored")[index % 3]
        if action != "authored":
            state[role + "_manual"] = True
        if action == "override":
            state[role] = picked[role]
        expected[role] = (picked[role] if action == "override" else
                          None if action == "clear" else authored[role])
    saved = {"textures": {"first": state}}
    semantic = deepcopy(draws)
    session = MaterialSession()
    keys = {"diffuse::paint.png", *authored.values(), *picked.values()}
    payload = {"meshes": draws, "textures": {key: "/registered" for key in keys}}
    metadata.hydrate_textures(str(tmp_path), payload, saved, texture_source=lambda *_: "/registered", materials=session)
    option = session.options["sample.ini", "part"]["diffuse::paint.png"]
    published = payload["texture_pools"][draws["first"]["texture_pool_id"]][0]
    for role in _MAP_ROLES:
        assert option.get(role + "_manual", False) is (role + "_manual" in state)
        assert option.get(role) == published.get(role) == expected[role]
    assert draws["first"]["saved_texture_override"] == "diffuse::paint.png"
    metadata.project_saved_material_kinds(semantic, saved, session)
    assert draws["first"]["material_kind"] == semantic["first"]["material_kind"] == "unknown"


@pytest.mark.parametrize("normal", ["normal.png", "other-normal.png"])
def test_saved_selection_resolves_kind_without_destroying_source_proof(tmp_path, normal):
    for name in ("paint.png", "other.png", "normal.png", "other-normal.png"):
        Image.new("RGB", (1, 1)).save(tmp_path / name)
    proof = dict(id="proof", features=["face_sdf", "normal_strength"], normal_strength=0.5,
                 native_bindings={"normal_map": "Normal"},
                 textures={"Normal": "normal_map::normal.png"},
                 bindings={"tex_key": "diffuse::paint.png", "normal_map_key": "normal_map::normal.png"})
    entry = dict(identity={"key": "draw"}, component="part", drawindexed=[3, 0, 0],
                 tex_key="diffuse::paint.png", normal_map_key="normal_map::normal.png",
                 material_features=proof, material_kind_evidence={"kind": "body", "reliable": True},
                 texture_options=[{"tex_key": "diffuse::paint.png", "normal_map": "normal_map::normal.png"}])
    original = deepcopy(proof)
    saved = {"textures": {"draw": {"tex_key": "other.png", "label": "Other", "manual": True,
                                  "normal_map": normal, "normal_map_manual": True}}}
    semantic = deepcopy(entry)
    payload = {"meshes": {"draw": entry}, "textures": {}}
    session = MaterialSession()
    metadata.hydrate_textures(str(tmp_path), payload, saved, texture_source=lambda *_: "/registered", materials=session)
    metadata.project_saved_material_kinds({"draw": semantic}, saved, session)
    game = {"id": "wuwa", "texture_api": "rabbitfx"}
    profiles = _assign_material_profiles(payload["meshes"], game)
    _assign_material_profiles({"draw": semantic}, game)
    for current in (entry, semantic):
        assert current["material_kind"] == "unknown"
        assert not current["material_kind_reliable"]
        assert current["material_profile_id"] == "wuwa:rabbitfx"
        assert current["material_source_profile_id"] == "wuwa:rabbitfx:body"
        assert current["material_features"] == original
    assert "wuwa:rabbitfx:body" in profiles
    assert proof == original


def test_saved_selection_preserves_explicit_kind_override(tmp_path):
    entry = dict(identity={"key": "draw"}, material_kind_override="hair",
                 material_kind_evidence={"kind": "hair", "reliable": True},
                 material_features={"bindings": {"tex_key": "diffuse::paint"}})
    metadata.project_saved_material_kinds({"draw": entry}, {
        "textures": {"draw": {"tex_key": "other.png", "manual": True, "label": "Other"}}},
        MaterialSession(options={(None, None): {}}, published={"diffuse::other.png"}))
    assert entry["material_kind_evidence"]["kind"] == "hair"
    assert "material_source_kind" not in entry


@pytest.mark.parametrize("diffuse", ["paint.png", "missing.png", "../../outside.png"])
def test_semantic_projection_ignores_missing_or_unchanged_selection(tmp_path, diffuse):
    Image.new("RGB", (1, 1)).save(tmp_path / "paint.png")
    entry = dict(identity={"key": "draw"}, tex_key="diffuse::paint.png",
                 normal_map_key="normal_map::normal.png",
                 material_kind_evidence={"kind": "body", "reliable": True},
                 material_features={"bindings": {"tex_key": "diffuse::paint.png",
                                                "normal_map_key": "normal_map::normal.png"}})
    saved = {"textures": {"draw": {"tex_key": diffuse, "label": "Pick", "manual": True}}}
    entry["component"] = "part"
    original = deepcopy(entry)
    option = {"tex_key": "diffuse::paint.png", "normal_map": "normal_map::normal.png"}
    session = MaterialSession(options={(None, "part"): {option["tex_key"]: option}}, published=set(option.values()))
    metadata.project_saved_material_kinds({"draw": entry}, saved, session)
    assert entry == original


def test_semantic_projection_uses_only_published_or_native_picked_roles():
    entry = dict(identity={"key": "draw"}, component="part", tex_key="diffuse::paint",
                 normal_map_key="normal_map::normal", material_kind_evidence={"kind": "body", "reliable": True},
                 material_features={"bindings": {"tex_key": "diffuse::paint", "normal_map_key": "normal_map::normal"}})
    options = {f"diffuse::{key}": {"tex_key": f"diffuse::{key}", "normal_map": f"normal_map::{normal}"}
               for key, normal in (("paint", "normal"), ("other", "other"))}
    session = MaterialSession(options={(None, "part"): options},
                              published={value for option in options.values() for value in option.values()})
    saved = {"textures": {"draw": {"tex_key": "paint", "label": "Pick", "manual": True,
                                  "normal_map": "other", "normal_map_manual": True}}}
    changed = deepcopy(entry)
    metadata.project_saved_material_kinds({"draw": changed}, saved, session)
    assert changed["material_kind"] == "unknown"
    saved["textures"]["draw"].update(tex_key="picked", normal_map="missing")
    rejected = deepcopy(entry)
    metadata.project_saved_material_kinds({"draw": rejected}, saved, session)
    assert rejected == entry
    accepted = deepcopy(entry)
    session.published.add("diffuse::picked")
    metadata.project_saved_material_kinds({"draw": accepted}, saved, session)
    assert accepted["material_kind"] == "unknown"
