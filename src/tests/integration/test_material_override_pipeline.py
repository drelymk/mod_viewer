"""Viewer-only and saved choices use the same production semantic resolver."""

from dataclasses import replace
import json
import struct

import pytest

from app.mods import loader, metadata
from app.assets import index
from app.assets.game_extract import unity_dds
from app.assets.loader import load_asset
from app.assets.loader.models import build_asset_fill_payload
from core.geometry.transport import GeometryBlob
from tests.support.model_data import basic_model_ini, triangle_geometry
from tests.support_snapshot import snapshot_context


def test_transient_kind_matches_saved_kind_without_writing(tmp_path, monkeypatch):
    ini = tmp_path / "mod.ini"
    ini.write_text(basic_model_ini().replace(
        "drawindexed = 3, 0, 0",
        "run = CommandList\\RabbitFX\\SetTextures\ndrawindexed = 3, 0, 0"), encoding="utf-8")
    for name, data in triangle_geometry().items():
        (tmp_path / name).write_bytes(data)
    context = snapshot_context(str(tmp_path), [str(ini)])
    # The generic RabbitFX marker establishes the API. Supply the game axis
    # normally established by an exactly matched Asset.
    analyze = loader.analyze_mod_inis

    def analyze_with_game(*args, **kwargs):
        parsed = analyze(*args, **kwargs)
        parsed.game = replace(parsed.game, game="wuwa")
        return parsed

    monkeypatch.setattr(loader, "analyze_mod_inis", analyze_with_game)
    loaded = loader.load_mod(context=context, geometry=GeometryBlob())
    assert not loaded.get("error")
    assert loaded["metadata"]["game"]["texture_api"] == "rabbitfx"
    draw = next(iter(loaded["meshes"].values()))
    choice = dict(source=draw.get("source") or "", component=draw["component"], kind="body")
    active = set(loaded["meshes"])
    preview = loader.load_mesh_semantics(context, active, [choice])
    assert not (tmp_path / ".mod_viewer.json").exists()
    assert next(iter(preview["meshes"].values()))["material_profile_id"] == "wuwa:rabbitfx:body"
    assert metadata.save_component_material_kind(str(tmp_path), choice["source"], choice["component"], "body")["saved"]
    context.metadata = metadata.load(str(tmp_path))
    saved = loader.load_mesh_semantics(context, active)
    assert saved["material_profiles"] == preview["material_profiles"]
    assert loader.load_semantic_state(context, active_mesh_keys=active, transient_kinds=[choice])[
        "material_profiles"] == saved["material_profiles"]
    auto = loader.load_mesh_semantics(context, active, [dict(choice, kind="auto")])
    assert next(iter(auto["meshes"].values()))["material_profile_id"] == "wuwa:rabbitfx"
    with pytest.raises(ValueError, match="material kind"):
        loader.load_mesh_semantics(context, active, [dict(choice, kind="invalid")])


def test_mod_asset_and_fill_prepare_the_same_geometry_and_profile(tmp_path):
    ini = tmp_path / "mod.ini"
    ini.write_text(basic_model_ini().replace(
        "drawindexed = 3, 0, 0",
        "run = CommandList\\GIMI\\SetTextures\ndrawindexed = 3, 0, 0"), encoding="utf-8")
    buffers = triangle_geometry()
    for name, data in buffers.items():
        (tmp_path / name).write_bytes(data)
    mod_blob, asset_blob, fill_blob = GeometryBlob(), GeometryBlob(), GeometryBlob()
    mod = loader.load_mod(context=snapshot_context(str(tmp_path), [str(ini)]), geometry=mod_blob)
    assert not mod.get("error")
    assert mod["metadata"]["game"]["id"] == "genshin"
    assert mod["metadata"]["game"]["texture_api"] == "gimi"
    # Write a neutral native Asset and load it through the indexed adapter.
    root = tmp_path / "assets"
    folder = root / "Sample"
    folder.mkdir(parents=True)
    positions = struct.unpack("<9f", buffers["p.buf"])
    uvs = struct.unpack("<6f", buffers["t.buf"])
    rows = ["stride: 32", "vertex count: 3",
            "element[0]: POSITION0, format: R32G32B32_FLOAT",
            "element[1]: NORMAL0, format: R32G32B32_FLOAT",
            "element[2]: TEXCOORD0, format: R32G32_FLOAT"]
    for i in range(3):
        rows.extend([f"vb0[{i}]+000 POSITION: " + ", ".join(map(str, positions[i*3:i*3+3])),
                     f"vb0[{i}]+012 NORMAL: 0, 0, 1",
                     f"vb0[{i}]+024 TEXCOORD0: " + ", ".join(map(str, uvs[i*2:i*2+2]))])
    (folder / "SampleComponentA-vb0=11111111.txt").write_text("\n".join(rows) + "\n", encoding="utf-8")
    (folder / "SampleComponentA-ib=aaaaaaaa.txt").write_text(
        "first index: 0\nindex count: 3\ntopology: trianglelist\n0 1 2\n", encoding="utf-8")
    (folder / "hash.json").write_text(json.dumps([dict(
        component_name="Component", ib="aaaaaaaa", vb0="11111111",
        object_indexes=[0], object_index_counts=[3])]), encoding="utf-8")
    record, = index.build_index("GIMI", str(root))["assets"]
    loaded = load_asset("GIMI", str(root), record, geometry=asset_blob)
    asset = loaded.payload
    fill = build_asset_fill_payload("GIMI", str(root), record, loaded.parts, geometry=fill_blob)
    draw = next(iter(mod["meshes"].values()))
    for payload, blob in ((asset, asset_blob), (fill, fill_blob)):
        entry, = payload["meshes"].values()
        for field in ("material_profile_id", "material_kind", "material_kind_reliable",
                      "tex_key", "normal_map_key", "normal_data_key", "light_map_key",
                      "material_map_key", "emission_map_key", "material_features",
                      "blend_mode", "opacity", "translucent_mask"):
            assert entry.get(field) == draw.get(field), field
        assert bool(entry.get("depth_write")) == bool(draw.get("depth_write"))
        for field in ("pos", "idx", "uv"):
            def read(ref, data):
                return data[ref["offset"]:ref["offset"] + ref["length"]]
            assert read(entry[field], blob.to_bytes()) == read(draw[field], mod_blob.to_bytes())
    assert asset["metadata"]["material_profiles"] == mod["metadata"]["material_profiles"]


def test_semantic_refresh_reparses_texture_bindings_and_restores_kind(tmp_path):
    ini = tmp_path / "mod.ini"
    source = basic_model_ini().replace(
        "drawindexed = 3, 0, 0",
        "run = CommandList\\GIMI\\SetTextures\n"
        "Resource\\GIMI\\Diffuse = ResourcePaintA\ndrawindexed = 3, 0, 0")
    source += ("[ResourcePaintA]\nfilename = paint-a.dds\n"
               "[ResourcePaintB]\nfilename = paint-b.dds\n")
    ini.write_text(source, encoding="utf-8")
    for name, data in triangle_geometry().items():
        (tmp_path / name).write_bytes(data)
    for name, value in (("paint-a.dds", 1), ("paint-b.dds", 2)):
        (tmp_path / name).write_bytes(unity_dds.wrap(4, 4, 28, bytes([value]) * 64))

    context = snapshot_context(str(tmp_path), [str(ini)])
    loaded = loader.load_mod(context=context, geometry=GeometryBlob())
    assert not loaded.get("error")
    label, original = next(iter(loaded["meshes"].items()))
    assert original["tex_key"].endswith("paint-a.dds")
    choice = dict(source=original.get("source") or "", component=original["component"], kind="body")
    ini.write_text(source.replace("= ResourcePaintA", "= ResourcePaintB"), encoding="utf-8")
    refreshed = snapshot_context(str(tmp_path), [str(ini)])
    state = loader.load_semantic_state(refreshed, active_mesh_keys={label}, transient_kinds=[choice])
    assert state["meshes"][label]["tex_key"].endswith("paint-b.dds")
    assert state["meshes"][label]["material_kind_override"] == "body"
    auto = loader.load_mesh_semantics(refreshed, {label}, [dict(choice, kind="auto")])
    assert not auto["meshes"][label].get("material_kind_override")
    ini.write_text(source, encoding="utf-8")
    restored = loader.load_mesh_semantics(snapshot_context(str(tmp_path), [str(ini)]), {label})
    assert restored["meshes"][label]["tex_key"] == original["tex_key"]
    assert not (tmp_path / ".mod_viewer.json").exists()
