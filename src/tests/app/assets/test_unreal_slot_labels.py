import hashlib
import json
import threading

import pytest

from app.assets.game_extract import component_textures, unity_dds, unreal_slot_labels
from app.assets.texture_rows import canonical_rows, row_role


@pytest.mark.parametrize("folder_name", ["", "ObjectA"])
def test_slot_labels_match_only_the_components_material_and_survive_staging(tmp_path, monkeypatch, folder_name):
    asset = tmp_path / "Asset"
    folder = asset / folder_name
    folder.mkdir(parents=True)
    pixels = bytes(range(64))
    (folder / "slot.dds").write_bytes(unity_dds.wrap(4, 4, 28, pixels))
    rows = [["TextureSlot00", ".dds", "abcd1234", "slot.dds", "Diffuse"],
            ["TextureSlot00Variant001", ".dds", "abcd1234", "slot.dds"]]
    meta = folder / "Metadata.json"
    meta.write_text(json.dumps(dict(components=[dict(texture_hashes=[rows]), dict(texture_hashes=[rows]), {}])))
    fingerprints = {str(meta): hashlib.sha256(meta.read_bytes()).hexdigest()}
    captured = [dict(object=folder_name, component_ordinal=i) for i in range(3)]

    class Reader:
        def __init__(self, *_):
            self.cache, self.reads = {}, 0

        def read(self, tier, package):
            assert package != "unused"
            self.reads += 1
            data = pixels if package == "exact" else bytes(value + 1 for value in pixels)
            return dict(width=4, height=4, format="PF_R8G8B8A8", data=data)

    monkeypatch.setattr(unreal_slot_labels.unreal_textures, "TextureReader", Reader)
    inputs = {2: {"Unused": "unused"}, 0: {"MainTex": "exact", "Other": "near"}, 1: {"MaskTex": "near"}}
    labels, warnings = unreal_slot_labels.collect(None, asset, captured, fingerprints, inputs, threading.Event())
    assert not warnings
    assert [item["parameters"] for item in labels[0]] == [[dict(name="MainTex", match="exact")]] * 2
    assert [item["parameters"] for item in labels[1]] == [[dict(name="MaskTex", match="near")]] * 2
    output = tmp_path / "output"
    component_textures.stage(asset, captured, fingerprints, {}, output, slot_labels=labels,
                             label_names={"MainTex": "Diffuse", "Normal_Roughness_Metallic": "NormalMap", "TypeMask": "LightMap"})
    staged = json.loads((output / "AssetFiles" / folder_name / "Metadata.json").read_text())["components"]
    assert [row[4:] for row in staged[0]["texture_hashes"][0]] == [["Diffuse"], ["Diffuse"]]
    assert staged[1]["texture_hashes"][0][0][4] == "MaskTex"
    assert canonical_rows(staged[1]["texture_hashes"][0])[0][4] == "MaskTex"
    assert "game_texture_labels" not in staged[1]
    monkeypatch.setattr(unreal_slot_labels, "MAX_TEXTURES", 1)
    limited, warnings = unreal_slot_labels.collect(None, asset, captured, fingerprints, inputs, threading.Event())
    assert warnings == ["Texture slot matching reached its read budget."]
    assert limited[0] == []
    assert limited[1] == []

def test_slot_labels_map_names_and_leave_ambiguous_matches_unchanged(tmp_path):
    asset = tmp_path / "Asset"
    asset.mkdir()
    rows = [["TextureSlot00", ".dds", "a", "a.dds"],
            ["TextureSlot01", ".dds", "b", "b.dds"],
            ["TextureSlot02", ".dds", "c", "c.dds", "LightMap"],
            ["TextureSlot03", ".dds", "d", "d.dds"]]
    meta = asset / "Metadata.json"
    meta.write_text(json.dumps(dict(components=[dict(texture_hashes=[rows])])))
    fingerprints = {str(meta): hashlib.sha256(meta.read_bytes()).hexdigest()}
    labels = [dict(slot=row[0], file=row[3], hash=row[2], parameters=[dict(name=name, match="exact")])
              for row, name in zip(rows, ["MainTex", "Normal_Roughness_Metallic", "TypeMask", "A"])]
    labels[-1]["parameters"].append(dict(name="B", match="exact"))
    output = tmp_path / "output"
    component_textures.stage(asset, [dict(object="", component_ordinal=0)], fingerprints, {}, output,
                             slot_labels={0: labels},
                             label_names={"MainTex": "Diffuse", "Normal_Roughness_Metallic": "NormalMap", "TypeMask": "LightMap"})
    result = json.loads((output / "AssetFiles/Metadata.json").read_text())["components"][0]["texture_hashes"][0]
    assert [row[4:] for row in result] == [["Diffuse"], ["NormalMap"], ["LightMap"], []]
    assert row_role(result[1]) == "normal_map"
    assert row_role(canonical_rows(result)[2]) == "light_map"



def test_slot_matching_reuses_stored_package_at_read_limit(tmp_path):
    pixels = bytes(range(64))
    (tmp_path / "map.dds").write_bytes(unity_dds.wrap(4, 4, 28, pixels))
    rows = [["TextureSlot01", ".dds", "abcd", "map.dds"]]
    meta = tmp_path / "Metadata.json"
    meta.write_text(json.dumps(dict(components=[dict(texture_hashes=[rows])])))
    reader = unreal_slot_labels.unreal_textures.TextureReader(None, threading.Event())
    reader.reads = unreal_slot_labels.unreal_textures.MAX_TEXTURE_READS
    reader.cache["HD", "package"] = dict(width=4, height=4, format="PF_R8G8B8A8", data=pixels)
    labels, warnings = unreal_slot_labels.collect(
        None, tmp_path, [dict(object="", component_ordinal=0)], {str(meta): hashlib.sha256(meta.read_bytes()).hexdigest()},
        {0: {"Reflection": "package"}}, threading.Event(), reader=reader)
    assert not warnings and not reader.cache
    assert labels[0][0]["parameters"] == [dict(name="Reflection", match="exact")]
