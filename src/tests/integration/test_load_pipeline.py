"""Focused checks for the load pipeline's cross-module contracts."""

import os
import struct
import tempfile
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.session import edit as edit_session
from app.mods import metadata as metadata
from app.mods import loader as mod_loader
from app.mods.load_modules import default as load_default
from app.mods import analysis as mod_analysis
from app.mods import controls as mod_controls
from app.mods import enrichment as mod_enrichment
from app.bridge import present as present_api
from app.runtime import server as server
from app.assets.resolver import AssetComponentBinding
from app.bridge.api import ModViewerAPI
from core.ini.analysis import analyze_ini
from core.ini.document import IniDocument
from core.ini.parser import TextureOverrideIndex, TextureReplacement
from core.ini.sections import (extract_resources, sections_from_document)
from core.geometry.draw_call import DrawCall
from core.geometry.mesh_builder import (GeometryBlob, MeshBuildResult,
                               build_mesh_result,
                               build_mesh_semantics)
from tests.support_snapshot import snapshot_context
from tests.support.model_data import basic_model_ini, triangle_geometry


@pytest.mark.parametrize("suffix", ["", " Part \u03a9"])
def test_deferred_component_loads_geometry_and_staged_reload_preserves_disk(tmp_path, suffix):
    text = basic_model_ini().replace("drawindexed = 3, 0, 0", """if $mode == 1
post run = CommandListReplacement
endif
drawindexed = 3, 0, 0
""") + """[Constants]
global persist $mode = 1
[KeyMode]
type = cycle
$mode = 0,1
[CommandListReplacement]
vb0 = ResourceReplacementPosition
run = CustomShaderReplacement
[CustomShaderReplacement]
drawindexed = 3, 0, 0
[ResourceReplacementPosition]
filename = replacement.buf
stride = 12
"""
    text = text.replace("CommandListReplacement", "CommandListReplacement" + suffix)
    text = text.replace("CustomShaderReplacement", "CustomShaderReplacement" + suffix)
    ini = tmp_path / "mod.ini"
    ini.write_text(text, encoding="utf-8")
    for name, data in triangle_geometry().items():
        (tmp_path / name).write_bytes(data)
    (tmp_path / "replacement.buf").write_bytes(struct.pack(
        "<9f", 10, 0, 0, 11, 0, 0, 10, 1, 0))

    payload = mod_loader.load_mod(str(tmp_path), geometry=GeometryBlob())
    assert not payload.get("error")
    meshes = list(payload["meshes"].values())
    assert len(meshes) == 2
    assert meshes[0]["identity"] != meshes[1]["identity"]
    assert meshes[0]["sources"][0]["section"] == "TextureOverrideComponent01"
    assert meshes[1]["sources"][0]["section"] == "CustomShaderReplacement" + suffix
    assert meshes[1]["conditions"] == [
        [{"var": "mode", "value": "1", "negate": False}]]
    assert all(mesh["pos"]["length"] > 0 for mesh in meshes)
    assert not edit_session.has_pending(str(tmp_path))

    staged = text.replace("post run = CommandListReplacement" + suffix, "; deferred call removed")
    payload = mod_loader.load_mod(
        str(tmp_path), overrides={str(ini): staged}, geometry=GeometryBlob())
    assert not payload.get("error")
    assert len(payload["meshes"]) == 1
    assert next(iter(payload["meshes"].values()))["identity"] == meshes[0]["identity"]
    assert ini.read_text(encoding="utf-8") == text


def test_nested_ini_resources_are_relative_to_their_ini():
    ini = """[TextureOverride{0}Position]
vb0 = Resource{0}Position
[TextureOverride{0}Texcoord]
vb1 = Resource{0}Texcoord
[TextureOverride{0}]
ib = Resource{0}IB
drawindexed = 3,0,0
[Resource{0}Position]
filename = p.buf
stride = 12
[Resource{0}Texcoord]
filename = t.buf
stride = 8
[Resource{0}IB]
filename = i.buf
format = R32_UINT
"""
    with tempfile.TemporaryDirectory() as root:
        for relative, name in (("", "Root"), ("nested", "Nested")):
            folder = os.path.join(root, relative)
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, f"{name.lower()}.ini"), "w",
                      encoding="utf-8") as stream:
                stream.write(ini.format(name))
            with open(os.path.join(folder, "i.buf"), "wb") as stream:
                stream.write(struct.pack("<3I", 0, 1, 2))
            with open(os.path.join(folder, "p.buf"), "wb") as stream:
                stream.write(struct.pack(
                    "<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0))
            with open(os.path.join(folder, "t.buf"), "wb") as stream:
                stream.write(struct.pack("<6f", 0, 0, 1, 0, 0, 1))

        payload = mod_loader.load_mod(root)
        meshes = list(payload.get("meshes", {}).values())

        assert not payload.get("error")
        assert len(meshes) == 2
        assert {mesh.get("source") for mesh in meshes} == {"root", "nested"}
        source_inis = {
            source.get("ini")
            for mesh in meshes
            for source in mesh.get("sources", [])
        }
        assert "nested/nested.ini" in source_inis

        semantic = mod_loader.load_mesh_semantics(
            snapshot_context(
                root, mod_loader.find_inis(root), {}, {}))
        assert {
            name: entry["identity"]
            for name, entry in payload["meshes"].items()
        } == {
            name: entry["identity"]
            for name, entry in semantic["meshes"].items()
        }
        assert {entry["identity"]["source"] for entry in meshes} == {
            "root.ini", "nested/nested.ini",
        }
        keys = [entry["identity"]["key"] for entry in meshes]
        assert len(keys) == len(set(keys)) == 2


def test_mesh_identity_uses_relative_ini_paths_not_ui_source_labels(tmp_path):
    ini = """[TextureOverrideComponent01]
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
drawindexed = 3, 0, 0

[ResourceComponent01IB]
filename = component01.ib
format = R32_UINT
[ResourceComponent01Position]
filename = component01.buf
stride = 12
[ResourceComponent01Texcoord]
filename = component01-uv.buf
stride = 8
"""

    def write_ini(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(ini, encoding="utf-8")

    root_ini = tmp_path / "Root.ini"
    write_ini(root_ini)
    single = mod_analysis.analyze_mod_inis([str(root_ini)], str(tmp_path))
    single_result = build_mesh_semantics(single.groups, str(tmp_path))
    single_identity = next(iter(single_result.values()))["identity"]

    variants = [tmp_path / "variants" / name for name in ("A.ini", "B.ini")]
    for path in variants:
        write_ini(path)
    sibling_analysis = mod_analysis.analyze_mod_inis(
        [str(path) for path in variants], str(tmp_path))
    sibling_result = build_mesh_semantics(
        sibling_analysis.groups, str(tmp_path))
    sibling_identities = [
        entry["identity"] for entry in sibling_result.values()]

    assert {identity["source"] for identity in sibling_identities} == {
        "variants/A.ini", "variants/B.ini",
    }
    sibling_keys = [identity["key"] for identity in sibling_identities]
    assert len(sibling_keys) == len(set(sibling_keys)) == 2

    sibling_ini = tmp_path / "Sibling.ini"
    write_ini(sibling_ini)
    with_sibling = mod_analysis.analyze_mod_inis(
        [str(root_ini), str(sibling_ini)], str(tmp_path))
    with_sibling_result = build_mesh_semantics(
        with_sibling.groups, str(tmp_path))
    root_identity = next(
        entry["identity"] for entry in with_sibling_result.values()
        if entry["identity"]["source"] == "Root.ini")

    assert single_identity["source"] == "Root.ini"
    assert root_identity == single_identity


def test_source_qualified_identity_avoids_legacy_metadata_collision(tmp_path):
    groups = [{
        "name": "Component01", "display_name": "Component01", "source": "A.ini",
        "draws": [DrawCall(label="Component01-1", count=100, start=0, base=0)],
    }, {
        "name": "Component01_2", "display_name": "Component01", "source": "B.ini",
        "draws": [DrawCall(label="Component01_2-1", count=100, start=0, base=0)],
    }]

    result = build_mesh_semantics(groups, str(tmp_path))
    entries = list(result.values())

    assert len({metadata._legacy_mesh_key(name, entry)
                for name, entry in result.items()}) == 1
    keys = [entry["identity"]["key"] for entry in entries]
    assert len(keys) == len(set(keys)) == 2


def test_document_projection_keeps_authoritative_text_and_source():
    path = os.path.join(tempfile.gettempdir(), "staged-refactor.ini")
    doc = IniDocument.from_string(
        "[TextureOverrideComponent01]\n"
        "drawindexed = 3, 0, 0 ; inline comment\n",
        path=path)
    sections = sections_from_document(doc)
    line = sections["TextureOverrideComponent01"][0]
    assert (str(line) == "drawindexed = 3, 0, 0"), ("document projection uses the staged line text")
    assert (line.ini_path == path and line.line_no == 2), ("document projection retains one-based source provenance")


def test_semantic_analysis_shares_one_canonical_scan():
    sections = {"Constants": ["global $Component01 = 0"]}
    with patch("core.ini.analysis.canonical_var_names",
               wraps=lambda value: {"component01": "Component01"}) as canonical:
        analysis = analyze_ini(sections, resources=extract_resources(sections))
    assert (canonical.call_count == 1), ("one semantic analysis computes canonical variables once")
    assert (analysis.canonical_vars == {"component01": "Component01"}), ("analysis exposes the shared canonical spelling map")
    assert (analysis.toggles == {} and analysis.menu == {} and analysis.draw_groups == []), ("one analysis handles control-free INIs without synthetic geometry")


def test_mod_analysis_reuses_control_discovery_for_compute(tmp_path):
    from core.ini import toggles, menu, dnf
    path = tmp_path / "mod.ini"
    path.write_text("[Constants]\nglobal persist $Style = 0\n"
                    "[KeyStyle]\ntype = cycle\n$Style = 0,1\n", encoding="utf-8")
    with patch("app.mods.load_modules.default.extract_toggle_keys", wraps=toggles.extract_toggle_keys) as keys, \
         patch("core.ini.analysis.extract_menu_toggles", wraps=menu.extract_menu_toggles) as menus, \
         patch("core.ini.analysis.build_bool_alias_map", wraps=dnf.build_bool_alias_map) as aliases, \
         patch("core.ini.animation_clocks.build_bool_alias_map", side_effect=AssertionError("duplicate condition discovery")), \
         patch("core.ini.animation_compute.build_bool_alias_map", side_effect=AssertionError("duplicate condition discovery")):
        mod_analysis.analyze_mod_inis([str(path)], str(tmp_path))
    assert keys.call_count == menus.call_count == aliases.call_count == 1


def test_geometry_blob_bypasses_base64_intermediate():
    # Body is the production weak material hint exercised by this transport contract.
    with tempfile.TemporaryDirectory() as root:
        with open(os.path.join(root, "p.buf"), "wb") as fh:
            fh.write(struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0))
        with open(os.path.join(root, "t.buf"), "wb") as fh:
            fh.write(struct.pack("<6f", 0, 0, 1, 0, 0, 1))
        with open(os.path.join(root, "i.buf"), "wb") as fh:
            fh.write(struct.pack("<3I", 0, 1, 2))
        ini_path = os.path.join(root, "mod.ini")
        with open(ini_path, "w", encoding="utf-8") as fh:
            fh.write(
                "[TextureOverrideBodyPosition]\n"
                "vb0 = ResourceBodyPosition\n"
                "[TextureOverrideBodyTexcoord]\n"
                "vb1 = ResourceBodyTexcoord\n"
                "[TextureOverrideBody]\n"
                "ib = ResourceBodyIB\n"
                "drawindexed = 3, 0, 0\n"
                "[ResourceBodyPosition]\nfilename = p.buf\nstride = 12\n"
                "[ResourceBodyTexcoord]\nfilename = t.buf\nstride = 8\n"
                "[ResourceBodyIB]\nfilename = i.buf\nformat = R32_UINT\n")
        groups = [{
            "name": "Body", "display_name": "Body",
            "position_file": "p.buf", "texcoord_file": "t.buf",
            "position_stride": 12, "texcoord_stride": 8,
            "ib_file": "i.buf", "index_size": 4,
            "draws": [{"label": "Body-1", "count": 3,
                        "start": 0, "base": 0, "conditions": []}],
        }]
        geometry = GeometryBlob()
        built = build_mesh_result(groups, root, geometry=geometry)
        entry = built.meshes["Body-1"]
        assert (isinstance(built, MeshBuildResult) and built.geometry is geometry), ("the mesh pipeline returns a named result with its geometry owner")
        assert (isinstance(entry["pos"], dict) and isinstance(entry["idx"], dict)), ("binary geometry fields are offsets, not base64 strings")
        assert (len(geometry) == (entry["pos"]["length"] +
                                entry["idx"]["length"] +
                                entry["uv"]["length"])), ("all mesh buffers append into one shared blob")
        view_payload = {
            "meshes": built.meshes,
            "textures": built.textures,
        }
        server.publish_payload_geometry(view_payload, geometry)
        assert (view_payload["geometry"]["length"] == len(geometry)), ("the server publishes the builder-owned binary blob directly")

        owned = build_mesh_result(groups, root)
        assert isinstance(owned.geometry, GeometryBlob)
        assert owned.geometry.data == geometry.data
        assert owned.meshes["Body-1"]["pos"] == entry["pos"]

        reference = entry["pos"]
        positions = geometry.data[
            reference["offset"]:reference["offset"] + reference["length"]]
        assert struct.unpack("<9f", positions) == (
            0, 0, 0, 1, 0, 0, 0, 1, 0)

        context = snapshot_context(
            root, [ini_path], {ini_path: IniDocument.load(ini_path)}, {})
        loaded_geometry = GeometryBlob()
        loaded = mod_loader.load_mod(context=context, geometry=loaded_geometry)
        assert ({"meshes", "textures", "controls", "state", "geometry",
               "metadata", "health"}.issubset(loaded)), ("the application loader returns the structured payload contract")
        assert (not loaded.get("error") and
              isinstance(loaded["meshes"]["Body-1"]["pos"], dict)), ("the context-based loader keeps authoritative documents and raw geometry refs")
        loaded_entry = loaded["meshes"]["Body-1"]
        assert (loaded_entry["material_kind"] == "body"
                and loaded_entry["material_kind_reliable"] is False
                and loaded_entry["material_profile_id"] == "none"), ("mesh material identity is assigned conservatively")
        assert set(loaded["metadata"]["material_profiles"]) == {"none"}, ("profile metadata is deduplicated at payload scope")


def test_full_and_semantic_material_resolution_are_in_parity(tmp_path):
    from core.materials.game_profile import GameDetection

    parsed = mod_loader.ParsedModAnalysis(
        groups=[{"name": "Component01", "draws": [SimpleNamespace()]}],
        toggles={}, menu={}, defaults={}, state_rules=[], present={},
        game=GameDetection(
            game="wuwa", runtime="rabbitfx", texture_api="rabbitfx",
            confidence="high", scores={}),
    )
    context = snapshot_context(
        str(tmp_path), [str(tmp_path / "Root.ini")], {}, {
            "component_material_kinds": {"Root.ini": {"Component01": "body"}},
        })

    def semantic_meshes(*_args, **_kwargs):
        return {"Component01-1": {"source": "Root.ini", "component": "Component01"}}

    with patch.object(mod_loader, "analyze_mod_inis", return_value=parsed), \
            patch.object(load_default, "enrich_mod_analysis",
                         return_value=([], {"index_status": "unavailable"})), \
            patch.object(load_default, "build_mesh_semantics",
                         side_effect=semantic_meshes), \
            patch.object(load_default, "build_mesh_result",
                         return_value=SimpleNamespace(
                             meshes=semantic_meshes(), textures={}, geometry=b"")):
        semantic_result = mod_loader.load_mesh_semantics(context)
        full_result = mod_loader.load_mod(context=context)

    semantic_mesh = semantic_result["meshes"]["Component01-1"]
    full_mesh = full_result["meshes"]["Component01-1"]
    for field in (
            "material_kind", "material_kind_reliable",
            "material_kind_reason", "material_kind_override",
            "material_profile_id"):
        assert semantic_mesh[field] == full_mesh[field]
    profile_id = semantic_mesh["material_profile_id"]
    assert semantic_result["material_profiles"][profile_id] == \
        full_result["metadata"]["material_profiles"][profile_id]
    assert not {"pos", "idx", "uv", "normal", "shape_targets"}.intersection(
        semantic_mesh)


def test_wuwa_candidates_reach_texture_pool_without_changing_draw_default(
        tmp_path):
    (tmp_path / "Components-0 t=candidate.dds").write_bytes(
        b"synthetic texture")
    (tmp_path / "existing.dds").write_bytes(b"synthetic texture")
    (tmp_path / "p.buf").write_bytes(struct.pack(
        "<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0))
    (tmp_path / "t.buf").write_bytes(struct.pack(
        "<6f", 0, 0, 1, 0, 0, 0))
    (tmp_path / "i.buf").write_bytes(struct.pack("<3I", 0, 1, 2))

    replacement = TextureReplacement(
        "aaaaaaaa", "ResourceCandidate", (),
        "TextureOverrideGenerated", "Components-0 t=candidate.dds")
    draw = DrawCall(
        label="Component0-1", count=3, start=0, base=0,
        ib_file="i.buf", index_size=4,
        position_file="p.buf", position_stride=12,
        texcoord_file="t.buf", texcoord_stride=8,
        texture_default_file="existing.dds")
    group = {
        "name": "Component0", "display_name": "Component0",
        "position_file": "p.buf", "position_stride": 12,
        "texcoord_file": "t.buf", "texcoord_stride": 8,
        "ib_file": "i.buf", "index_size": 4,
        "texture_candidates": [{"res": "ResourceExisting",
                                 "file": "existing.dds"}],
        "draws": [draw],
        "_texture_override_index": TextureOverrideIndex(
            replacements_by_hash={"aaaaaaaa": (replacement,)}),
    }
    parsed = mod_analysis.ParsedModAnalysis(
        groups=[group], toggles={}, menu={}, defaults={}, state_rules=[],
        present={}, game=SimpleNamespace(game="wuwa"),
        resource_files=[replacement.file])
    context = snapshot_context(str(tmp_path), [], {}, {})

    mod_enrichment._apply_texture_enrichment(
        parsed, context, [[]], complete_index=False)

    def register(path, role):
        return f"/texture/{role}/{os.path.basename(path)}"

    built = build_mesh_result(
        parsed.groups, str(tmp_path), geometry=GeometryBlob(),
        texture_source=register, game_profile="wuwa")
    payload = {"meshes": built.meshes, "textures": built.textures}
    metadata.hydrate_textures(
        str(tmp_path), payload, texture_profile="wuwa")

    entry = payload["meshes"]["Component0-1"]
    pool = payload["texture_pools"][entry["texture_pool_id"]]
    assert entry["tex_key"] == "diffuse::existing.dds"
    assert [item["file"] for item in pool] == [
        "existing.dds", "Components-0 t=candidate.dds"]


def test_hash_replacements_reach_texture_manager_and_refreshed_toggles(
        tmp_path, monkeypatch):
    for filename, data in triangle_geometry().items():
        (tmp_path / filename).write_bytes(data)
    for filename in ("base.dds", "variant.dds"):
        (tmp_path / filename).write_bytes(b"texture")
    ini = basic_model_ini().replace(
        "ib = ResourceComponent01IB", "hash = 10101010\nib = ResourceComponent01IB")
    path = tmp_path / "mod.ini"
    path.write_text(ini + """[KeyVariant]
type = cycle
$variant = 0,1
[TextureOverrideColor]
hash = 11111111
this = ResourceBase
if $variant == 1
this = ResourceVariant
endif
[ResourceBase]
filename = base.dds
[ResourceVariant]
filename = variant.dds
""", encoding="utf-8")
    asset_dir = tmp_path / "assets" / "Asset01"
    asset_dir.mkdir(parents=True)
    (asset_dir / "hash.json").write_text(json.dumps([{
        "ib": "10101010", "object_indexes": [0],
        "texture_hashes": [[["Diffuse", ".dds", "11111111"]]],
    }]), encoding="utf-8")
    binding = AssetComponentBinding(
        status="exact", component_status="exact", range_status="exact",
        asset_type="ZZMI", asset="Asset01", root=str(asset_dir.parent),
        geometry_hash="10101010", first_index=0, metadata="Asset01/hash.json")
    monkeypatch.setattr(mod_enrichment.asset_resolver, "resolve_groups",
                        lambda groups, *_args, **_kwargs: [[binding] for _ in groups])
    context = snapshot_context(str(tmp_path), [path])
    full = mod_loader.load_mod(
        context=context, geometry=GeometryBlob(),
        texture_source=lambda _path, role: f"/texture/test/{role}")
    assert not full.get("error")
    metadata.hydrate_textures(str(tmp_path), full, data={})
    mesh = full["meshes"]["Component01-1"]
    pool = full["texture_pools"][mesh["texture_pool_id"]]
    assert [item["file"] for item in pool] == ["base.dds", "variant.dds"]
    assert mesh["tex_key"] in full["textures"]
    assert set(full["controls"]["toggles"]) == {"KeyVariant"}
    for refresh in (mod_loader.load_control_state, mod_loader.load_semantic_state):
        state = refresh(context, active_mesh_keys=set(full["meshes"]))
        assert state["controls"] == full["controls"]


def _migration_payload(ambiguous=False):
    meshes = {}
    for ordinal in range(2 if ambiguous else 1):
        key = (f'mesh:[5,"source-{ordinal + 1:02}.ini","Component01",null,null,'
               '[3,0,0],[null,null,null,null,null,null,null]]')
        meshes[f"component-{ordinal + 1:02}"] = {
            "identity": {"version": 5, "key": key},
            "component": "Component01", "drawindexed": [3, 0, 0],
            "texture_options": [],
        }
    return {"meshes": meshes, "textures": {}}


def _migration_value(kind, label):
    if kind == "mesh_names":
        return label
    if kind == "mesh_color_adjustments":
        return {"hue": 30 if label == "Canonical" else 60,
                "saturation": 1, "brightness": 1, "contrast": 1,
                "red": 1, "green": 1, "blue": 1, "tint": None}
    return {"tex_key": f"{label.lower()}.png", "label": label, "manual": True}


def _hydrate_migration(tmp_path, kind, payload, data):
    if kind != "textures":
        return getattr(metadata, f"hydrate_{kind}")(payload, data)
    return metadata.hydrate_textures(str(tmp_path), payload, data)


@pytest.mark.parametrize("kind", ["textures", "mesh_names", "mesh_color_adjustments"])
def test_metadata_migration_prefers_identity_key(tmp_path, kind):
    payload = _migration_payload()
    key = payload["meshes"]["component-01"]["identity"]["key"]
    canonical = _migration_value(kind, "Canonical")
    data = {kind: {"Component01::3,0,0": _migration_value(kind, "Legacy"),
                   key: canonical}}
    restored = _hydrate_migration(tmp_path, kind, payload, data)
    assert set(restored) == {key}
    if kind == "textures":
        assert restored[key]["label"] == "Canonical"
        assert payload["meshes"]["component-01"]["saved_texture_override"] == "diffuse::canonical.png"
    else:
        assert restored[key] == canonical


@pytest.mark.parametrize("kind", ["textures", "mesh_names", "mesh_color_adjustments"])
def test_metadata_migration_reads_compatible_legacy_key(tmp_path, kind):
    payload = _migration_payload()
    key = payload["meshes"]["component-01"]["identity"]["key"]
    legacy = _migration_value(kind, "Legacy")
    restored = _hydrate_migration(tmp_path, kind, payload,
                                 {kind: {"Component01::3,0,0": legacy}})
    assert set(restored) == {key}
    if kind == "textures":
        assert restored[key]["label"] == "Legacy"
    else:
        assert restored[key] == legacy


@pytest.mark.parametrize("kind", ["textures", "mesh_names", "mesh_color_adjustments"])
def test_metadata_migration_rejects_ambiguous_legacy_key(tmp_path, kind):
    payload = _migration_payload(ambiguous=True)
    restored = _hydrate_migration(tmp_path, kind, payload,
        {kind: {"Component01::3,0,0": _migration_value(kind, "Legacy")}})
    assert restored == {}
    assert all("saved_texture_override" not in mesh
               for mesh in payload["meshes"].values())


def test_saved_manual_texture_is_dropped_when_its_file_is_gone(tmp_path):
    """A stale pin must not hide the automatic texture it no longer matches."""
    (tmp_path / "kept.png").write_bytes(b"synthetic image")
    payload = _migration_payload()
    payload["meshes"]["component-02"] = {
        "identity": {"version": 5, "key": (
            'mesh:[5,"source-02.ini","Component02",null,null,'
            '[3,0,0],[null,null,null,null,null,null,null]]')},
        "component": "Component02", "drawindexed": [3, 0, 0],
        "texture_options": [],
    }
    keys = {name: entry["identity"]["key"]
            for name, entry in payload["meshes"].items()}
    saved = {"textures": {
        keys["component-01"]: {"tex_key": "kept.png", "label": "Kept",
                               "manual": True},
        keys["component-02"]: {"tex_key": "gone.png", "label": "Gone",
                               "manual": True},
    }}

    def publish(path, _role):
        return "/texture/kept" if os.path.isfile(path) else None

    metadata.hydrate_textures(
        str(tmp_path), payload, saved, texture_source=publish)
    assert payload["meshes"]["component-01"]["saved_texture_override"] == \
        "diffuse::kept.png"
    assert "saved_texture_override" not in payload["meshes"]["component-02"]


def test_mesh_semantics_include_conditional_texture_roles_without_geometry(
        tmp_path):
    for name in ("base.png", "alt.png", "normal.png", "normal-alt.png",
                 "light.png", "light-alt.png", "material.png",
                 "material-alt.png"):
        (tmp_path / name).touch()
    condition = [{"var": "skin", "value": "1", "negate": False}]
    groups = [{
        "name": "Component01", "draws": [{
            "label": "Component01-1", "count": 3, "start": 0, "base": 0,
            "conditions": [],
            "texture_default_file": "base.png",
            "texture_assignments": [
                {"conditions": [], "file": "base.png"},
                {"conditions": [condition], "file": "alt.png"},
            ],
            "normal_map_default_file": "normal.png",
            "normal_map_variants": [{"conditions": [condition], "file": "normal-alt.png"}],
            "light_map_default_file": "light.png",
            "light_map_variants": [{"conditions": [condition], "file": "light-alt.png"}],
            "material_map_default_file": "material.png",
            "material_map_variants": [{"conditions": [condition], "file": "material-alt.png"}],
        }],
        "ib_file": "i.buf", "index_size": 4,
        "position_file": "p.buf", "position_stride": 12,
        "texcoord_file": "t.buf", "texcoord_stride": 8,
    }]

    entry = build_mesh_semantics(groups, str(tmp_path), game_profile="wuwa")["Component01-1"]

    assert entry["tex_key"] == "diffuse::base.png"
    assert {variant["tex_key"] for variant in entry["texture_variants"]} == {
        "diffuse::base.png", "diffuse::alt.png"}
    assert entry["normal_map_key"] is None
    assert entry["normal_data_key"] == "normal_data::normal.png"
    assert entry["normal_data_variants"][0]["tex_key"] == "normal_data::normal-alt.png"
    assert entry["light_map_key"] == "light_map::light.png"
    assert entry["material_map_key"] == "material_map::material.png"


def test_mesh_semantics_returns_asset_resolution_summary(tmp_path):
    draw = DrawCall(label="Component01-1")
    parsed = mod_analysis.ParsedModAnalysis(
        groups=[{"name": "Component01", "draws": [draw]}],
        toggles={}, menu={}, defaults={}, state_rules=[], present={},
        game=SimpleNamespace(game="genshin"),
    )
    binding = AssetComponentBinding(
        status="exact", component_status="exact", range_status="exact",
        asset_type="GIMI", asset="Asset01", component_name="Component01",
        first_index=10, index_count=20)

    def resolve(_groups, _game, _entries, *, availability):
        availability.update({
            "asset_type": "GIMI", "configured_roots": 1,
            "ready_roots": 1, "unavailable_roots": 0,
        })
        return [[binding]]

    context = snapshot_context(
        str(tmp_path), [str(tmp_path / "mod.ini")], {}, {})
    with patch.object(mod_loader, "analyze_mod_inis", return_value=parsed), \
            patch.object(mod_enrichment.asset_resolver, "resolve_groups",
                         side_effect=resolve), \
            patch.object(mod_enrichment.asset_enrichment, "apply"), \
            patch.object(load_default, "build_mesh_semantics",
                         return_value={"Component01-1": {}}), \
            patch.object(load_default, "_assign_material_profiles",
                         return_value={}):
        result = mod_loader.load_mesh_semantics(context)

    assert result["meshes"] == {
        "Component01-1": {"material_kind_override": None}}
    assert result["asset_resolution"]["index_status"] == "ready"
    assert result["asset_resolution"]["exact_draws"] == 1


def test_control_semantics_filter_wired_toggles_to_displayed_meshes(
        tmp_path):
    def toggle_info(section, variable):
        return {
            "name": section, "key_display": "", "key": "",
            "source": None, "ini_path": str(tmp_path / "mod.ini"),
            "section": section, "vars": {variable: ["0", "1"]},
        }

    parsed = mod_analysis.ParsedModAnalysis(
        groups=[{"draws": []}],
        toggles={
            "KeyVisible": toggle_info("KeyVisible", "visible"),
            "KeyPhantom": toggle_info("KeyPhantom", "phantom"),
        },
        menu={}, defaults={"visible": "0", "phantom": "0"},
        state_rules=[], present={},
        game=SimpleNamespace(game="unknown"),
    )
    context = snapshot_context(
        str(tmp_path), [str(tmp_path / "mod.ini")], {}, {})
    with patch.object(mod_controls, "analyze_mod_inis", return_value=parsed), \
            patch.object(load_default, "build_mesh_semantics", return_value={
                "Component01-1": {"conditions": [[{
                    "var": "visible", "value": "1", "negate": False,
                }]]},
                "Broken-1": {"conditions": [[{
                    "var": "phantom", "value": "1", "negate": False,
                }]]},
            }):
        result = mod_loader.load_control_state(
            context, active_mesh_keys={"Component01-1"})

    assert set(result["controls"]["toggles"]) == {"KeyVisible"}


def test_combined_semantic_state_analyzes_and_builds_meshes_once(tmp_path):
    parsed = mod_analysis.ParsedModAnalysis(
        groups=[{"draws": []}],
        toggles={"KeyVisible": {
            "name": "Visible", "key_display": "", "key": "",
            "source": None, "ini_path": str(tmp_path / "mod.ini"),
            "section": "KeyVisible", "vars": {"visible": ["0", "1"]},
        }},
        menu={}, defaults={"visible": "0"}, state_rules=[],
        present={"target_inis": [], "item": None},
        game=SimpleNamespace(game="unknown"),
    )
    mesh_semantics = {
        "Component01-1": {"conditions": [[{
            "var": "visible", "value": "1", "negate": False,
        }]]},
    }
    context = snapshot_context(
        str(tmp_path), [str(tmp_path / "mod.ini")], {}, {})
    calls = {"analysis": 0, "mesh": 0}

    def analyze(*_args, **_kwargs):
        calls["analysis"] += 1
        return parsed

    def build(*_args, **_kwargs):
        calls["mesh"] += 1
        return mesh_semantics

    with patch.object(mod_loader, "analyze_mod_inis", side_effect=analyze), \
            patch.object(load_default, "build_mesh_semantics", side_effect=build), \
            patch.object(load_default, "enrich_mod_analysis",
                         return_value=(None, {"index_status": "ready"})), \
            patch.object(load_default, "_assign_material_profiles",
                         return_value={}):
        result = mod_loader.load_semantic_state(
            context, active_mesh_keys={"Component01-1"})

    assert calls == {"analysis": 1, "mesh": 1}
    assert result["meshes"] == mesh_semantics
    assert result["controls"]["toggles"]["KeyVisible"]["wired"] is True
    assert result["controls"]["present"] == parsed.present
    assert result["state"] == {"rules": [], "defaults": {"visible": "0"}}


def test_diagnostics_cache_tracks_authoritative_revision():
    with tempfile.TemporaryDirectory() as root:
        path = os.path.join(root, "mod.ini")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("[Constants]\n$active = 0\n")
        try:
            edit_session.load_documents(root, [path])
            revision = edit_session.current_revision(root)
            report = {"summary": {"issues": 0}, "issues": []}
            edit_session.cache_diagnostics(root, report, edit_session.diagnostics_snapshot(root)[0])
            cached = edit_session.cached_diagnostics(root)
            assert (cached == report and cached is not report), ("diagnostics are cached as a detached report")

            edit_session.update_text(root, "mod.ini", "[Constants]\n$active = 1\n")
            assert (edit_session.current_revision(root) > revision
                  and edit_session.cached_diagnostics(root) is None), ("a staged document edit invalidates the diagnostics cache")
            edit_session.cache_diagnostics(root, report, edit_session.diagnostics_snapshot(root)[0])
            edit_session.invalidate_diagnostics(root)
            assert (edit_session.cached_diagnostics(root) is None), ("viewer metadata changes can invalidate diagnostics independently")
        finally:
            edit_session.discard(root)


def test_texture_rules_cache_tracks_revision_and_ini_paths():
    with tempfile.TemporaryDirectory() as root:
        path = os.path.join(root, "mod.ini")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("[Constants]\n$active = 0\n")
        try:
            edit_session.load_documents(root, [path])
            token = edit_session.snapshot_token(root)
            rules = ([TextureOverrideIndex()], ())
            edit_session.cache_texture_rules(root, token, [path], rules)
            cached = edit_session.cached_texture_rules(root, token, [path])
            assert cached == rules and cached[0][0] is not rules[0][0]
            assert edit_session.cached_texture_rules(root, token, []) is None

            edit_session.update_text(root, "mod.ini", "[Constants]\n$active = 1\n")
            assert edit_session.cached_texture_rules(root, token, [path]) is None
            assert edit_session.cached_texture_rules(root, edit_session.snapshot_token(root), [path]) is None
            # An analysis of the pre-edit documents must not refill the cache.
            edit_session.cache_texture_rules(root, token, [path], rules)
            assert edit_session.cached_texture_rules(root, edit_session.snapshot_token(root), [path]) is None
            edit_session.discard(root)
            edit_session.load_documents(root, [path])
            reopened = edit_session.snapshot_token(root)
            assert reopened != token
            edit_session.cache_texture_rules(root, token, [path], rules)
            assert edit_session.cached_texture_rules(root, reopened, [path]) is None
        finally:
            edit_session.discard(root)


def test_present_state_read_uses_staged_documents_without_geometry(
        tmp_path):
    root = os.path.normcase(os.path.abspath(str(tmp_path)))
    ini_path = os.path.join(root, "mod.ini")
    with open(ini_path, "w", encoding="utf-8") as fh:
        fh.write(
            "[KeyInput01]\n"
            "key = 1\n"
            "type = cycle\n"
            "$Input01 = 0,1\n"
            "[TextureOverrideComponent01]\n"
            "if $Input01 == 0\n"
            "drawindexed = 3, 0, 0\n"
            "endif\n")

    edit_session.load_documents(root, [ini_path])
    added = present_api.add_present(
        root, "ctrl p", "", {"mod.ini": {"Input01": "0"}})
    assert added.get("ok") is True

    api = ModViewerAPI()
    api._access.remember_mod_picker_selection(root)
    with patch.object(load_default, "build_mesh_result",
                      side_effect=AssertionError("geometry must not be built")):
        result = api.get_present_state(root)

    try:
        assert result.get("error") is None
        present = result["present"]
        assert present["item"]["key_raw"] == "ctrl p"
        assert present["item"]["count"] == 1
        assert present["item"]["names"] == ["Present 1"]
    finally:
        edit_session.discard(root)


@pytest.mark.parametrize("game, normal_role", [
    ("wuwa", "normal_data"), ("hsr", "normal_map"), ("zzz", "normal_map"),
    ("unknown", "normal_map"),
])
def test_games_publish_one_intact_normal_source(game, normal_role):
    from PIL import Image

    with tempfile.TemporaryDirectory() as root:
        Image.new("RGBA", (1, 1), (128, 128, 12, 34)).save(
            os.path.join(root, "normal.png"))
        with open(os.path.join(root, "p.buf"), "wb") as fh:
            fh.write(struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0))
        with open(os.path.join(root, "t.buf"), "wb") as fh:
            fh.write(struct.pack("<6f", 0, 0, 1, 0, 0, 1))
        with open(os.path.join(root, "i.buf"), "wb") as fh:
            fh.write(struct.pack("<3I", 0, 1, 2))
        group = [{
            "name": "Component01", "display_name": "Component01",
            "position_file": "p.buf", "texcoord_file": "t.buf",
            "position_stride": 12, "texcoord_stride": 8,
            "ib_file": "i.buf", "index_size": 4,
            "draws": [{"label": "Component01-1", "count": 3,
                        "start": 0, "base": 0, "conditions": [],
                        "normal_map_default_file": "normal.png"}],
        }]
        publication = server.begin_texture_publication(root)
        try:
            built = build_mesh_result(
                group, root, geometry=GeometryBlob(), game_profile=game,
                texture_source=publication.register)
            entry = built.meshes["Component01-1"]

            assert entry[f"{normal_role}_key"] == f"{normal_role}::normal.png"
            other_role = "normal_map" if normal_role == "normal_data" else "normal_data"
            assert f"{other_role}_key" not in entry
            assert "normal_map_enabled" not in entry
            assert "ao_map_key" not in entry
            assert set(built.textures) == {f"{normal_role}::normal.png"}
            uri = built.textures[entry[f"{normal_role}_key"]]
            assert uri.startswith("/texture/") and uri.endswith(".png")
            source = next(iter(publication._sources.values()))
            assert source.role == normal_role
            with Image.open(server._texture_source_data(source)) as image:
                assert image.mode == "RGBA"
                assert image.getpixel((0, 0)) == (128, 128, 12, 34)
        finally:
            server.release_texture_publication(publication)


@pytest.mark.parametrize("saved_normals", [
    {"normal_map": "normal.png"},
])
def test_wuwa_metadata_migrates_legacy_normal_map_to_normal_data(
        tmp_path, saved_normals):
    from PIL import Image

    Image.new("RGBA", (1, 1), (128, 128, 255, 255)).save(
        tmp_path / "normal.png")
    Image.new("RGB", (1, 1), (128, 128, 128)).save(
        tmp_path / "shared.png")
    data = {"textures": {"Component01::3,0,0": {
        "tex_key": "shared.png", "label": "Shared", "manual": True,
        **saved_normals,
    }}}
    payload = {"meshes": {"Component01-1": {
        "component": "Component01", "drawindexed": [3, 0, 0],
        "identity": {"key": "mesh-identity-01"},
        "texture_options": [],
    }}, "textures": {}}
    registered = []

    def register(source, role):
        registered.append(role)
        return f"/texture/test/{role}"

    restored = metadata.hydrate_textures(
        str(tmp_path), payload, data, texture_source=register,
        texture_profile="wuwa")
    migrated = restored["mesh-identity-01"]
    assert migrated["normal_data"] == "normal_data::normal.png"
    assert "normal_map" not in migrated
    assert registered == ["diffuse", "normal_data"]
    assert payload["textures"] == {
        "diffuse::shared.png": "/texture/test/diffuse",
        "normal_data::normal.png": "/texture/test/normal_data",
    }


def test_wuwa_normal_data_tombstone_removes_ini_pool_value_on_hydration(
        tmp_path):
    from PIL import Image

    Image.new("RGB", (1, 1), (128, 128, 128)).save(
        tmp_path / "shared.png")
    data = {"textures": {"Component01::3,0,0": {
        "tex_key": "shared.png", "label": "Shared", "manual": True,
        "normal_data": None, "normal_data_manual": True,
    }}}
    payload = {"meshes": {"Component01-1": {
        "component": "Component01", "drawindexed": [3, 0, 0],
        "identity": {"key": "mesh-identity-01"},
        "texture_options": [{
            "tex_key": "diffuse::shared.png", "file": "shared.png",
            "label": "Shared",
            "normal_data": "normal_data::Component01Normal.dds",
        }],
    }}, "textures": {}}

    restored = metadata.hydrate_textures(
        str(tmp_path), payload, data, texture_profile="wuwa")
    assert payload["meshes"]["Component01-1"]["texture_pool_id"] == "p0"
    assert "texture_options" not in payload["meshes"]["Component01-1"]
    option = payload["texture_pools"]["p0"][0]
    assert restored["mesh-identity-01"]["normal_data_manual"] is True
    assert "normal_data" not in option
    assert option["normal_data_manual"] is True


def test_component_material_kind_overrides_apply_to_every_draw_and_auto_removes(
        tmp_path):
    root = str(tmp_path)

    assert metadata.save_component_material_kind(
        root, "SourceA", "Component3", "body")["saved"]
    saved = metadata.load(root)
    assert saved["component_material_kinds"] == {
        "SourceA": {"Component3": "body"}}
    assert metadata.component_material_kinds(root, {
        "component_material_kinds": {
            "SourceA": {"Component3": "body", "stale": "not-a-kind"},
        },
    }) == {"SourceA": {"Component3": "body"}}

    payload = {"meshes": {
        "Jacket-0": {"source": "SourceA", "component": "Component3",
                     "drawindexed": [3, 0, 0]},
        "Jacket-1": {"source": "SourceA", "component": "Component3",
                     "drawindexed": [3, 1, 0]},
        "Jacket-2": {"source": "SourceA", "component": "Component3",
                     "drawindexed": [3, 2, 0]},
        "Other-0": {"source": "SourceB", "component": "Component3",
                    "drawindexed": [3, 3, 0]},
    }}
    hydrated = metadata.hydrate_component_material_kinds(
        payload["meshes"], saved)
    assert hydrated == {"SourceA": {"Component3": "body"}}
    for name in ("Jacket-0", "Jacket-1", "Jacket-2"):
        assert payload["meshes"][name]["material_kind_evidence"] == {
            "kind": "body", "reliable": True,
            "reason": "viewer component material-kind override",
        }
        assert payload["meshes"][name]["material_kind_override"] == "body"
    assert payload["meshes"]["Other-0"]["material_kind_override"] is None
    from core.materials.game_profile import GameDetection
    from app.mods.enrichment import _assign_material_profiles
    _assign_material_profiles(payload["meshes"], GameDetection(
        game="wuwa", runtime="rabbitfx", texture_api="rabbitfx",
        confidence="high", scores={}))
    assert all(payload["meshes"][name]["material_profile_id"] ==
               "wuwa:rabbitfx:body"
               for name in ("Jacket-0", "Jacket-1", "Jacket-2"))
    assert payload["meshes"]["Other-0"]["material_profile_id"] == (
        "wuwa:rabbitfx")

    assert metadata.save_component_material_kind(
        root, "SourceA", "Component3", "auto")["saved"]
    assert "component_material_kinds" not in metadata.load(root)

    reset = {
        name: {key: value for key, value in entry.items()
               if key not in ("material_kind_evidence",
                              "material_kind_override")}
        for name, entry in payload["meshes"].items()
    }
    metadata.hydrate_component_material_kinds(reset, metadata.load(root))
    assert all(entry["material_kind_override"] is None
               for entry in reset.values())
    assert all("material_kind_evidence" not in entry
               for entry in reset.values())
