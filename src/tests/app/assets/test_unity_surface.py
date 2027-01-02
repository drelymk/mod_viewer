"""Unity surface inputs must survive extraction, registration and invalidation."""

import hashlib
import threading
from types import SimpleNamespace

import pytest

from app.assets import material_evidence, unity_preview
from app.assets.game_extract import unity_dds, unity_materials, unity_surface

def register_fixture_preview(*args, atlas):
    # These fixtures use the original Unity surface format bindings.
    primary = {"tex_key": "_MainTex", "light_map_key": "_LightMapTex", "normal_map_key": "_BumpMap"}
    if atlas:
        primary.update(unity_surface.ATLAS_PACKED_FIELDS)
    models = ("region_caps",) if atlas else ("metal", "shadow", "stockings")
    return unity_preview.register(*args, models=models, primary_names=primary)

def _image(number):
    data = bytes([number]) * 64
    return dict(width=4, height=4, format=4, data=data, sha256=hashlib.sha256(data).hexdigest())


def _capture(folder, name, image):
    path = folder / (name + ".dds")
    path.write_bytes(unity_dds.wrap(4, 4, 28, image["data"]))
    return str(path)


def test_renderer_agreement_retains_only_shared_vectors_and_stages_proven_inputs(tmp_path):
    stage = unity_surface.Staging(tmp_path, threading.Event())
    image = _image(7)
    reader = SimpleNamespace(texture=lambda owner, pointer: image)
    material = dict(name="Layer", textures=[dict(name="_EyeColorMap", texture=1)],
                    colors={"_MatCapColorTint": [1, 0, 0, 1]}, floats={},
                    transforms={"_EyeColorMap": [0.5, 1, 0, 0]})
    left = unity_materials._describe(reader, None, material, stage)
    right = unity_materials._describe(reader, None, dict(material, colors={}), stage)
    shared = unity_materials._common(left, right)
    assert shared["colors"] == {}
    assert shared["transforms"] == material["transforms"]
    row = dict(object="part", first_index=0)
    stage.plan({}, row, shared)
    stage.publish()
    digest = row["surface_maps"]["_EyeColorMap"]
    data = (tmp_path / "AssetFiles" / unity_surface.filename(digest)).read_bytes()
    assert unity_dds.top_mip(data) == image["data"]
    assert hashlib.sha256(data).hexdigest() == digest


@pytest.mark.parametrize("duplicates", [0, 1, 2])
def test_metal_reuses_only_one_capture_and_validates_staged_bytes(tmp_path, duplicates):
    asset = tmp_path / "AssetFiles"
    asset.mkdir()
    images = {name: _image(i) for i, name in enumerate(("_MainTex", "_LightMapTex", "_MTMap"))}
    facts = dict(textures=images, floats=dict(_MetalMaterial=1, _MTMapBrightness=2, _MTMapTileScale=1.2))
    files = {k: _capture(asset, k, v) for k, v in images.items() if k != "_MTMap"}
    candidates = [_capture(asset, str(i), images["_MTMap"]) for i in range(duplicates)]
    files.update({path: path for path in candidates})
    stage = unity_surface.Staging(tmp_path, threading.Event())
    stage.remember(images["_MTMap"], images["_MTMap"]["data"])
    row = dict(object="part", first_index=0, material="id")
    stage.plan(dict(surface_candidates=candidates), row, facts)
    stage.publish()
    assert stage.report[0]["status"] == ["staged", "captured", "ambiguous-staged"][duplicates]

    def preview():
        entry = dict(tex_key="_MainTex", light_map_key="_LightMapTex")
        register_fixture_preview(entry, row, facts, str(tmp_path), asset.name, files, {}, None,
                               material_evidence.Resolver()._image, atlas=False)
        return entry.get("material_features")

    proof = preview()
    assert proof["surface"]["packed"]["scale"] == 1.2
    assert proof["textures"]["packed_metal"].startswith("light_map::")
    if duplicates == 1:
        assert "surface_maps" not in row
    else:
        staged, = asset.glob("UnitySurface-*.dds")
        staged.write_bytes(staged.read_bytes() + b"changed")
        assert preview() is None
    facts["floats"]["_MetalMaterial"] = 0
    assert preview() is None


def test_region_maps_deduplicate_and_require_matching_packed_sources(tmp_path):
    asset = tmp_path / "AssetFiles"
    asset.mkdir()
    files = {}
    images = {}
    for i, name in enumerate(("_MainTex", "_OtherDataTex", "_OtherDataTex2")):
        images[name] = _image(i)
        files[name] = _capture(asset, name, images[name])
    floats = dict(_MatCap=1, _UseMatCapMask=1, _MatCapFX=0)
    stage = unity_surface.Staging(tmp_path, threading.Event())
    for suffix in ("", "2"):
        images["_MatCapTex" + suffix] = _image(5)
        for field, value in dict(TexID=100, Refract=0, USpeed=0, VSpeed=0, BlendMode=1,
                                 ColorBurst=1, AlphaBurst=1).items():
            floats["_MatCap" + field + suffix] = value
    stage.remember(_image(5), _image(5)["data"])
    facts = dict(textures=images, floats=floats,
                 colors={"_MatCapColorTint": [1] * 4, "_MatCapColorTint2": [0.8] * 4})
    row = dict(object="part", first_index=0, material="id")
    stage.plan({}, row, facts)
    stage.publish()
    assert len(list(asset.glob("UnitySurface-*.dds"))) == 1

    def preview():
        entry = dict(tex_key="_MainTex", light_map_key="_OtherDataTex", material_map_key="_OtherDataTex2")
        register_fixture_preview(entry, row, facts, str(tmp_path), asset.name, files, {}, None,
                               material_evidence.Resolver()._image, atlas=True)
        return entry

    entry = preview()
    assert entry["material_features"]["surface"]["packed"]["slots"] == ["packed_cap0", "packed_cap1"]
    assert entry["material_features"]["bindings"]["material_map_key"] == "_OtherDataTex2"
    original_files = files.copy()
    del files["_OtherDataTex2"]
    assert "material_features" not in preview()
    files["_OtherDataTex2"] = files["_OtherDataTex"]
    assert "material_features" not in preview()
    files.update(original_files)
    missing = dict(tex_key="_MainTex", light_map_key="_OtherDataTex")
    register_fixture_preview(missing, row, facts, str(tmp_path), asset.name, files, {}, None,
                             material_evidence.Resolver()._image, atlas=True)
    assert "material_features" not in missing
    entry["material_map_key"] = "changed"
    material_evidence.invalidate_changed(entry)
    assert "material_features" not in entry
    floats["_MatCapBlendMode2"] = 9
    assert preview()["material_features"]["surface"]["packed"]["slots"] == ["packed_cap0"]
    floats["_MatCapBlendMode2"] = 1
    del facts["colors"]["_MatCapColorTint"]
    assert preview()["material_features"]["surface"]["packed"]["slots"] == ["packed_cap1"]
    files["_OtherDataTex"] = files["_OtherDataTex2"]
    assert "material_features" not in preview()


def test_genshin_shadow_ramp_and_stockings_require_enabled_native_maps(tmp_path):
    asset = tmp_path / "AssetFiles"
    asset.mkdir()
    images = {name: _image(i) for i, name in enumerate((
        "_MainTex", "_LightMapTex", "_PackedShadowRampTex", "_StockingsDetailTex"), 1)}
    files = {name: _capture(asset, name, image) for name, image in images.items()}
    facts = dict(
        textures=images,
        floats={
            "_UseShadowRamp": 1, "_LightArea": 0.55, "_ShadowRampWidth": 1,
            "_UseCharacterStockings": 1, "_StockingsDetailTilingNear": 2,
            "_StockingsDetailScale": 1.25,
        },
        colors={},
    )
    row = dict(object="part", first_index=0, material="id")
    stage = unity_surface.Staging(tmp_path, threading.Event())
    for name in ("_PackedShadowRampTex", "_StockingsDetailTex"):
        stage.remember(images[name], images[name]["data"])
    stage.plan({}, row, facts)
    stage.publish()

    entry = dict(tex_key="main", light_map_key="light")
    register_fixture_preview(
        entry, row, facts, str(tmp_path), asset.name, files, {}, None,
        material_evidence.Resolver()._image, atlas=False,
    )
    assert "material_features" not in entry
    # The primary bindings must match the native fingerprints too; this keeps
    # the test on the same proof path as a real Asset draw.
    entry.update(tex_key="_MainTex", light_map_key="_LightMapTex")
    register_fixture_preview(
        entry, row, facts, str(tmp_path), asset.name, files, {}, None,
        material_evidence.Resolver()._image, atlas=False,
    )
    surface = entry["material_features"]["surface"]["packed"]
    for slot in surface["slots"]:
        assert entry["material_features"]["textures"][slot].startswith("diffuse::")
    assert surface["kind"] == "composite"
    assert surface["slots"] == ["packed_shadow", "packed_stockings"]
    assert set(entry["material_features"]["textures"]) >= {
        "_PackedShadowRampTex", "_StockingsDetailTex"
    }
