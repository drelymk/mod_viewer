import hashlib
import json
import threading

import pytest
from PIL import Image

from app.assets.game_extract import component_textures, unity_dds, unreal_slot_labels, wuwa_layout
from app.assets.texture_rows import canonical_rows, row_role


def test_bc7_slot_accepts_sparse_reencoding_error(tmp_path, monkeypatch):
    pixels = bytes(64 * 64 * 4)
    (tmp_path / "slot.dds").write_bytes(unity_dds.wrap(64, 64, 28, pixels))
    row = ["TextureSlot05", ".dds", "abcd1234", "slot.dds", "NormalMap"]
    meta = tmp_path / "Metadata.json"
    meta.write_text(json.dumps(dict(components=[dict(texture_hashes=[[row]])])))
    fingerprints = {str(meta): hashlib.sha256(meta.read_bytes()).hexdigest()}

    class Reader:
        cache = {}
        reads = 0

        def read(self, tier, package):
            return dict(format="PF_BC7", data=bytes([40]) + pixels[1:])

    monkeypatch.setattr(unreal_slot_labels, "_game_image", lambda t: Image.frombytes("RGBA", (64, 64), t["data"]))
    labels, warnings = unreal_slot_labels.collect(
        None, tmp_path, [dict(object="", component_ordinal=0)], fingerprints,
        {0: {"MaskTex": "mask"}}, threading.Event(), reader=Reader())
    assert not warnings
    assert labels[0][0]["parameters"] == [dict(name="MaskTex", match="near")]
    output = tmp_path / "output"
    component_textures.stage(tmp_path, [dict(object="", component_ordinal=0)], fingerprints, {}, output,
                             slot_labels=labels, label_names=wuwa_layout.LAYOUT.texture_slot_labels)
    result = json.loads((output / "AssetFiles" / "Metadata.json").read_bytes())
    assert result["components"][0]["texture_hashes"][0] == [row[:4] + ["ShadowMask"]]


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



@pytest.mark.parametrize("extension, mode", [
    ("jpg", "RGB"), ("jpeg", "L"), ("png", "RGB"), ("png", "RGBA"),
])
def test_encoded_capture_recognition_and_channel_ambiguity(tmp_path, extension, mode):
    pixels = bytes((i * 31 + i // 7) % 256 for i in range(16 * 16 * 4))
    image = Image.frombytes("RGBA", (16, 16), pixels)
    file = f"map.{extension}"
    image.convert(mode).save(tmp_path / file, quality=83)
    rows = [[slot, "." + extension, "12345678", file] for slot in ("TextureSlot02", "TextureSlot02Variant001")]
    meta = tmp_path / "Metadata.json"
    meta.write_text(json.dumps(dict(components=[dict(texture_hashes=[rows])])))
    fingerprints = {str(meta): hashlib.sha256(meta.read_bytes()).hexdigest()}
    captured = [dict(object="", component_ordinal=0)]
    other = image.copy()
    other.putalpha(255)

    def collect(params):
        reader = unreal_slot_labels.unreal_textures.TextureReader(None, threading.Event())
        for package, data in (("a", pixels), ("b", other.tobytes()), ("c", bytes(len(pixels)))):
            reader.cache["HD", package] = dict(width=16, height=16, format="PF_R8G8B8A8", data=data)
        labels, warnings = unreal_slot_labels.collect(None, tmp_path, captured, fingerprints, {0: params},
                                                      threading.Event(), reader=reader)
        assert not warnings
        return labels

    labels = collect({"HairUVMap": "a", "Other": "c"})
    hd = unity_dds.wrap(16, 16, 28, pixels)
    output = tmp_path / "output"
    written = component_textures.stage(tmp_path, captured, fingerprints,
                                       {0: {"surface": {"HairUVMap": ("map.dds", hd)}}}, output, slot_labels=labels)
    assert written == ["Metadata.json"]
    result = json.loads((output / "AssetFiles" / "Metadata.json").read_bytes())
    assert result["components"][0]["texture_hashes"][0] == [row + ["HairUVMap"] for row in rows]
    competing = collect({"HairUVMap": "a", "Other": "b"})
    assert [len(item["parameters"]) for item in competing[0]] == ([1, 1] if mode == "RGBA" else [2, 2])


@pytest.mark.parametrize("previous", [False, True])
def test_uhd_capture_prevents_generated_normal_and_surface_duplicates(tmp_path, previous):
    from app.assets.surface_effects import map_filename

    hd = unity_dds.wrap(4, 4, 28, bytes(64))
    normal, surface = bytes([80]) * 64, bytes([160]) * 64
    rows = []
    for i, (name, pixels) in enumerate((("Normal", normal), ("Surface", surface))):
        file = name + ".dds"
        (tmp_path / file).write_bytes(unity_dds.wrap(4, 4, 28, pixels))
        rows.append([f"TextureSlot0{i}", ".dds", f"{i+1:08x}", file])
    if previous:
        for i, (name, label) in enumerate((("generated.dds", "NormalMap"), (map_filename(hd), "MatCap"))):
            (tmp_path / name).write_bytes(hd)
            rows.append([f"TextureExtra0{i}", ".dds", "", name, label])
    meta = tmp_path / "Metadata.json"
    meta.write_text(json.dumps(dict(components=[dict(texture_hashes=[rows])])))
    fingerprints = {str(meta): hashlib.sha256(meta.read_bytes()).hexdigest()}
    captured = [dict(object="", component_ordinal=0)]
    reader = unreal_slot_labels.unreal_textures.TextureReader(None, threading.Event())
    for package, pixels in (("n", normal), ("s", surface)):
        for tier, data in (("HD", bytes(64)), ("UHD", pixels)):
            reader.cache[tier, package] = dict(width=4, height=4, format="PF_R8G8B8A8", data=data)
    labels, warnings = unreal_slot_labels.collect(
        None, tmp_path, captured, fingerprints, {0: {"Normal": "n", "Surface": "s"}},
        threading.Event(), reader=reader, compare_uhd=True)
    assert not warnings
    output = tmp_path / "output"
    roles = {0: {"normal_map": ("generated.dds", hd), "surface": {"Surface": ("surface.dds", hd)}}}
    written = component_textures.stage(tmp_path, captured, fingerprints, roles, output, slot_labels=labels,
                                       role_parameters={"normal_map": "Normal"}, label_names={"Normal": "NormalMap", "Surface": "MatCap"})
    assert written == ["Metadata.json"]
    result = json.loads((output / "AssetFiles" / "Metadata.json").read_bytes())
    assert result["components"][0]["texture_hashes"][0] == [rows[0] + ["NormalMap"], rows[1] + ["MatCap"]]


@pytest.mark.parametrize("tier", ["HD", "UHD", "unavailable"])
def test_slot_matching_reuses_stored_package_at_read_limit(tmp_path, tier):
    pixels = bytes(range(64))
    (tmp_path / "map.dds").write_bytes(unity_dds.wrap(4, 4, 28, pixels))
    rows = [["TextureSlot01", ".dds", "abcd", "map.dds"]]
    meta = tmp_path / "Metadata.json"
    meta.write_text(json.dumps(dict(components=[dict(texture_hashes=[rows])])))
    reader = unreal_slot_labels.unreal_textures.TextureReader(None, threading.Event())
    reader.reads = unreal_slot_labels.unreal_textures.MAX_TEXTURE_READS
    image = dict(width=4, height=4, format="PF_R8G8B8A8", data=pixels)
    reader.cache["HD", "a"] = image
    params = {"Reflection": "a"}
    if tier != "HD":
        params["Other"] = "b"
        reader.cache["HD", "b"] = dict(image, data=bytes(64))
    if tier == "UHD":
        reader.cache["UHD", "b"] = image
    labels, warnings = unreal_slot_labels.collect(
        None, tmp_path, [dict(object="", component_ordinal=0)], {str(meta): hashlib.sha256(meta.read_bytes()).hexdigest()},
        {0: params}, threading.Event(), reader=reader, compare_uhd=True)
    assert not reader.cache
    if tier != "unavailable":
        assert not warnings
        assert labels[0][0]["parameters"] == [dict(name=name, match="exact") for name in sorted(params)]
    else:
        assert warnings and not labels[0]
