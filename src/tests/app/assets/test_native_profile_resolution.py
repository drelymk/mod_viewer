"""Renamed native parameters flow through the production evidence resolver."""

import json
from types import SimpleNamespace

import numpy as np

from app.assets import material_evidence as evidence
from app.assets.game_extract import unity_dds
from core.games.registry import PROFILE_DIRECTORY, parse_profile
from core.geometry.transport import GeometryBlob
from core.games import registry
from core.materials.resolution import render_features


def test_renamed_native_inputs_are_resolved_from_validated_profile(tmp_path, monkeypatch):
    data = json.loads((PROFILE_DIRECTORY / "genshin.json").read_text(encoding="utf-8"))
    fields = data["materials"][0]["fields"]
    bindings = fields["native_bindings"]
    for role, name in {"diffuse": "_PaintInput", "normal_map": "_NormalInput",
                       "light_map": "_PackedInput", "face_sdf": "_ShadowInput"}.items():
        bindings[role] = name
    fields["native_parameters"]["face_sdf"] = "_FaceEnabled"
    fields["native_parameters"]["normal_strength"] = "_NormalAmount"
    data["id"] = "sample"
    data["asset"]["type"] = "SAMPLE"
    parsed = parse_profile(data, source="synthetic.json")
    monkeypatch.setattr(registry, "game_profiles", lambda: (parsed,))

    files, native = {}, {}
    for role in ("diffuse", "normal_map", "light_map", "face_sdf"):
        path = tmp_path / (role + ".dds")
        path.write_bytes(unity_dds.wrap(4, 4, 28, bytes([len(files) + 1]) * 64))
        key = ("light_map" if role == "face_sdf" else role) + "::" + role
        files[key] = str(path)
        native[bindings[role]] = dict(zip(("width", "height", "format", "sha256"),
                                          evidence._fingerprint(str(path), None)))
    pos = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], dtype="<f4")
    uv = pos[:, :2].copy()
    idx = np.array([0, 1, 2], dtype="<u4")
    blob = GeometryBlob()
    entry = dict(pos=blob.add(pos.tobytes()), uv=blob.add(uv.tobytes()), idx=blob.add(idx.tobytes()),
                 tex_key="diffuse::diffuse", normal_map_key="normal_map::normal_map",
                 light_map_key="light_map::light_map")
    row = dict(material="proof", index_count=3, triangles=evidence.geometry_proof(pos, uv, idx))
    facts = dict(textures=native, floats={"_FaceEnabled": 1, "_NormalAmount": 0})
    resolver = evidence.Resolver()
    assert resolver.resolve(entry, (row, facts), blob, files, asset_type="SAMPLE")
    proof = entry["material_features"]
    assert proof["normal_strength"] == 0
    assert "face_sdf" in proof["features"]
    assert proof["textures"]["_ShadowInput"] == "light_map::face_sdf"
    profile = evidence.native_profile("SAMPLE")
    projected = render_features(proof, profile)
    assert projected["renderTextures"]["face_sdf"] == "light_map::face_sdf"
    assert projected["renderTextures"]["normal_map"] == entry["normal_map_key"]
    assert render_features(projected, profile) == projected
    assert not {"native_bindings", "native_parameters", "surface_models"} & profile.to_metadata().keys()
    registered = {}
    evidence._register_face_maps(proof, str(tmp_path), {"light_map::face_sdf": files["light_map::face_sdf"]},
                                 registered, lambda path, role: "registered")
    assert registered

    # Initial replacement may already differ on a primary unrelated to the
    # verified normal. The draw and normal still have independent proof.
    changed = {**entry, "tex_key": "diffuse::changed"}
    changed.pop("material_features")
    changed.pop("material_kind_evidence", None)
    alternate = tmp_path / "alternate.dds"
    alternate.write_bytes(unity_dds.wrap(4, 4, 28, bytes([42]) * 64))
    changed_files = {**files, "diffuse::changed": str(alternate)}
    assert resolver.resolve(changed, (row, facts), blob, changed_files, asset_type="SAMPLE")
    assert changed["material_features"]["features"] == ["normal_strength"]
    assert changed["material_features"]["normal_strength"] == 0
    assert "material_kind_evidence" not in changed
    facts["floats"]["_FaceEnabled"] = 0
    other = dict(entry)
    other.pop("material_features")
    resolver.resolve(other, (row, facts), blob, files, asset_type="SAMPLE")
    assert "face_sdf" not in other["material_features"]["features"]

    # Exercise the full Asset registration caller, including Unity surface
    # registration after the native resolver has matched renamed primaries.
    metal = tmp_path / "metal.dds"
    metal.write_bytes(unity_dds.wrap(4, 4, 28, bytes([9]) * 64))
    native["_MTMap"] = dict(zip(("width", "height", "format", "sha256"),
                               evidence._fingerprint(str(metal), None)))
    files["metal"] = str(metal)
    facts["floats"].update(_MetalMaterial=1, _MTMapBrightness=2, _MTMapTileScale=1)
    part = SimpleNamespace(asset_path="AssetFiles", metadata_path="metadata", geometry_hash="hash",
                           first_index=0, index_count=3, asset_type="SAMPLE",
                           texture_candidates=[SimpleNamespace(key=k, path=v) for k, v in files.items()],
                           textures={})
    monkeypatch.setattr(resolver, "lookup", lambda *args, **kwargs: (row, facts))
    entry.pop("material_features", None)
    registered = {}
    resolver.asset(str(tmp_path), part, entry, blob, registered, lambda path, role: "registered")
    assert entry["material_features"]["surface"]["packed"]["kind"] == "metal"
    assert entry["material_features"]["textures"]["_PaintInput"] == entry["tex_key"]
    assert registered


def test_single_declared_iris_layer_is_detected():
    from dataclasses import replace
    from core.materials.profiles import material_profile_for

    base = material_profile_for("genshin", "gimi")
    parameters = tuple((role, name) for role, name in base.native_parameters
                       if not role.startswith(("layer_2_", "layer_3_")))
    bindings = tuple((role, name) for role, name in base.native_bindings
                     if role not in ("iris_layer_2", "iris_layer_3"))
    profile = replace(base, native_parameters=parameters, native_bindings=bindings)
    profile.validate_native_composition()
    bindings = dict(profile.native_bindings)
    switches = dict(parameters)
    maps = {bindings[role]: "texture" for role in ("diffuse", "eye_mask", "eye_matcap", "iris_layer_1")}
    floats = {switches[key]: value for key, value in {
        "layer_1_enabled": 1, "layer_1_blend": 0, "layer_1_intensity": 1, "layer_1_scale": 0,
        "base_matcap_blend": 0, "base_size": 1, "base_intensity": 1}.items()}
    _, features, iris = evidence.classify(floats, maps, maps, bindings=bindings, parameters=switches)
    assert "layered_iris" in features and len(iris["layers"]) == 1
