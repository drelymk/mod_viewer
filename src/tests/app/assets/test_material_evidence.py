"""Native features follow exact draw identity and compatible content, never a component label."""

from dataclasses import replace
import hashlib
import json
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from app.assets import material_evidence as evidence
from app.assets.game_extract import gi_materials, unity_dds, unity_index, unity_surface
from app.assets.loader.models import AssetLoadResult, AssetMeshPart, build_asset_fill_payload, make_texture
from app.assets.resolver import AssetComponentBinding
from core.geometry.transport import GeometryBlob
from core.materials.profiles import material_profile_for


def classify(floats, maps, native, **overrides):
    profile = evidence.native_profile("GIMI")
    return evidence.classify(floats, maps, native, **({
        "bindings": dict(profile.native_bindings), "parameters": dict(profile.native_parameters),
    } | overrides))[:2]



@pytest.mark.parametrize("switch,texture,expected", [(1, "light_map::field", ("face", ["face_sdf"])),
                                                    (0, "light_map::field", (None, [])),
                                                    (1, None, (None, []))])
def test_source_adapter_uses_profile_bindings_for_shared_feature(switch, texture, expected):
    profile = replace(material_profile_for("genshin", "gimi"), id="sample:format", game="sample",
                      native_bindings=(("face_sdf", "FaceField"),))
    maps = {"FaceField": texture} if texture else {}
    kind, features = classify({"FaceEnabled": switch}, maps, maps,
                              bindings=dict(profile.native_bindings),
                              parameters={"face_sdf": "FaceEnabled"})
    assert (kind, features) == expected


@pytest.mark.parametrize(("switches", "slots", "kind", "features"), [
    ({"_UseFaceSDF": 1}, ["_FaceSdfMap"], "face", ["face_sdf"]),
    ({"_UseFaceSDF": 1}, [], None, []),
    ({"_UseHairMap": 1}, ["_LightMapTex"], "hair", ["hair_map"]),
    ({"_UseHairAlphaLimitation": 1}, ["_LightMapTex"], None, []),
    ({"_UseNormalBAsID": 1, "_UseLightMapColorAO": 1}, ["_BumpMap"], None, ["normal_b_id"]),
    ({"_UseNormalBAsID": 1, "_UseLightMapColorAO": 1}, ["_LightMapTex"], None, ["light_map_ao"]),
    ({"_UseNormalBAsID": 1, "_UseLightMapColorAO": 1, "_UseHairMap": 1},
     ["_BumpMap", "_LightMapTex"], "hair", ["hair_map", "normal_b_id", "light_map_ao"]),
    ({"_EnableShell": 1}, ["_ShellHeight", "_ShellMask"], "special", ["shell"]),
    ({"_ParallaxLayer1": 1}, ["_ParallaxLayer1Tex", "_EyeMaskWithMatcap", "_BaseMatcapTex"], None, []),
    ({"_ParallaxLayer1": 1, "_ParallaxLayer2": 1},
     ["_ParallaxLayer1Tex", "_EyeMaskWithMatcap", "_BaseMatcapTex"], None, []),
    ({"_EnableFakeDiamondInternalLight": 1, "_EnableMatCap": 1, "_EnableRefraction": 1},
     ["_MatCap"], "special", ["crystal"]),
    ({"_UseHairMap": 1, "_UseFaceSDF": 1}, ["_FaceSdfMap", "_LightMapTex"], None, []),
])
def test_structural_features(switches, slots, kind, features):
    maps = dict.fromkeys(slots, "texture")
    assert classify(switches, maps, maps) == (kind, features)


@pytest.mark.parametrize("field", [None, "_BaseMatcapBlendMode", "_BaseMatcapSize",
                                    "_BaseMatcapIntensity", "_ParallaxLayer1BlendMode",
                                    "_ParallaxLayer1Intensity", "_ParallaxLayer1ParallaxScale"])
def test_standard_iris_requires_valid_runtime_controls(field):
    floats = dict(_ParallaxLayer1=1, _BaseMatcapBlendMode=0, _BaseMatcapSize=1,
                  _BaseMatcapIntensity=0.5, _ParallaxLayer1BlendMode=0,
                  _ParallaxLayer1Intensity=1, _ParallaxLayer1ParallaxScale=0.05)
    if field:
        del floats[field]
    maps = dict.fromkeys(("_MainTex", "_EyeMaskWithMatcap", "_BaseMatcapTex", "_ParallaxLayer1Tex"), "key")
    assert classify(floats, maps, maps) == (("eye", ["layered_iris"]) if field is None else (None, []))
    if field:
        floats[field] = 9
        assert classify(floats, maps, maps) == (None, [])

@pytest.mark.parametrize("missing", [None, "_MainTex", "_EyeMaskWithMatcap", "_ParallaxLayer2Tex",
                                     "_BaseMatcapTex", "depth", "mode"])
def test_embedded_eye_reflection(missing):
    floats = dict(_UseEyeMask=1, _EyeMatcapBlendMode=1, _EyeMatcapIntensity=0.3,
                  _EyeDiscRadius=0.36, _EyeDiscFeather=0.065)
    maps = dict.fromkeys(["_MainTex", "_EyeMaskWithMatcap", "_ParallaxLayer1Tex", "_ParallaxLayer2Tex"], "key")
    for index, depth in enumerate([1, 0.4], 1):
        prefix = f"_ParallaxLayer{index}"
        floats.update({prefix: 1, prefix + "DepthOffsetStrength": depth, prefix + "Intensity": 1,
                       prefix + "BlendMode": 0, prefix + "ParallaxScale": 0.05 / index})
    native = maps.copy()
    if missing == "_BaseMatcapTex":
        native[missing] = None
    elif missing == "depth":
        floats["_ParallaxLayer1DepthOffsetStrength"] = 1.1
    elif missing == "mode":
        floats["_EyeMatcapBlendMode"] = 2
    elif missing:
        del maps[missing]
    profile = evidence.native_profile("GIMI")
    kind, features, iris = evidence.classify(floats, maps, native, bindings=dict(profile.native_bindings),
                                             parameters=dict(profile.native_parameters))
    assert (kind, features) == ((None, []) if missing else ("eye", ["layered_iris"]))
    if not missing:
        assert iris["embedded"] and [layer["depth"] for layer in iris["layers"]] == [1, 0.4]


@pytest.mark.parametrize("overrides, accepted", [
    ({}, True), ({"_UseEyeMask": 0}, False), ({"_EyeDiscRadius": 0.72}, False),
    ({"_EyeDiscFeather": 0.6}, False), ({"_EyeMatcapUseBinary": 1}, False),
])
def test_single_layer_embedded_mask_without_switch(overrides, accepted):
    floats = dict(_EyeMatcapBlendMode=1, _EyeMatcapIntensity=2, _EyeDiscRadius=0.551, _EyeDiscFeather=0.3,
                  _ParallaxLayer1=1, _ParallaxLayer1BlendMode=0, _ParallaxLayer1Intensity=1,
                  _ParallaxLayer1DepthOffsetStrength=0, _ParallaxLayer1ParallaxScale=0.06)
    maps = dict.fromkeys(["_MainTex", "_EyeMaskWithMatcap", "_ParallaxLayer1Tex"], "key")
    assert classify(floats | overrides, maps, maps) == (("eye", ["layered_iris"]) if accepted else (None, []))


def _bc7_block(level):
    # Mode 6, constant endpoints and zero indices.
    return (64 + sum(level << (7 + 7 * i) for i in range(8))).to_bytes(16, "little")


@pytest.mark.parametrize("others, accepted", [
    ([], True), (["near"], False), (["native"], False), (["different"], True),
])
def test_reencoded_capture_requires_unique_match_and_unchanged_bytes(tmp_path, others, accepted):
    original = _bc7_block(30) * 4096
    native = dict(width=256, height=256, format=25, sha256=hashlib.sha256(original).hexdigest())
    data = {"native": original, "near": _bc7_block(41) + original[16:], "different": _bc7_block(91) * 4096}
    paths = []
    for i, kind in enumerate(["near", *others]):
        path = tmp_path / f"slot{i}.dds"
        path.write_bytes(unity_dds.encode(256, 256, 25, data[kind], srgb=False))
        paths.append(path)
    staging = unity_surface.Staging(tmp_path, threading.Event(), compare_bc7=True)
    staging.remember(native, original)
    facts = dict(textures={"_MainTex": native}, floats={"_UseCharacterShining_V2": 1})
    row = dict(material="test")
    staging.plan(dict(primary_candidates=paths[:1], surface_candidates=paths[1:]), row, facts)

    def resolve():
        entry = dict(tex_key="paint")
        evidence.Resolver()._features(entry, row, facts, {"paint": paths[0]}, None, None, "GIMI")
        return "material_features" in entry

    assert resolve() is accepted
    if accepted:
        paths[0].write_bytes(unity_dds.encode(256, 256, 25, _bc7_block(40) + original[16:], srgb=False))
        assert not resolve()
        paths[0].write_bytes(unity_dds.encode(256, 256, 25, original, srgb=True))
        assert resolve()


def test_native_features_survive_matching_asset_fill_and_replacement_only(tmp_path):
    asset = tmp_path / "Asset01"
    directory = asset / "Object01"
    directory.mkdir(parents=True)
    metadata = directory / "hash.json"
    metadata.write_text("{}")
    digest = hashlib.sha256(metadata.read_bytes()).hexdigest()
    pos = np.array([[0, 0, 0], [0, 1, 0], [1, 1, 0], [1, 0, 0]], dtype="<f4")
    uv = pos[:, :2].copy()
    indices = np.array([[0, 1, 2], [2, 3, 0]], dtype="<u4")
    component = dict(object="Object01", geometry_hash="12345678", first_index=12, index_count=6,
                     metadata_sha256=digest, vertex_sha256=digest, index_sha256=digest,
                     positions=pos, uv=uv, indices=indices)

    def row(n):
        return dict(block="block01", offset=0, file_ordinal=0, cab="cab01", path_id=n)

    pixels = {i: bytes([i]) * 64 for i in (3, 4)}
    slots = [dict(name=name, texture=row(i)) for i, name in [(3, "_MainTex"), (4, "_LightMapTex")]]
    native = dict(pointer=row(5), name="Neutral01", textures=slots,
                  floats={"_UseHairMap": 1, "_SrcBlendMode": 1, "_DstBlendMode": 0})

    def read(locator):
        n = locator["path_id"]
        if n == 2:
            return dict(materials=[native])
        if n == 6:
            other = dict(native, pointer=row(7), floats=dict(native["floats"], _UseHairMap=0))
            return dict(materials=[other])
        return dict(data=pixels[n], width=4, height=4, format=4)

    mesh = dict(row=row(1), mesh=dict(sections=[dict(count=6)]))
    chosen = dict(source=digest, matched={0: {}}, native={0: [mesh]})
    routes = {unity_index.identity(row(1)): [row(2)]}
    conflicting = {unity_index.identity(row(1)): [row(2), row(6)]}
    rejected = gi_materials.extract(SimpleNamespace(read=read), [], chosen, [component], conflicting,
                                    asset, threading.Event())
    assert rejected["material_components"] == 0
    assert rejected["unread_materials"] == [{"object": "Object01", "first_index": 12}]
    # Different native switches invalidate proof but agree on blend.
    assert rejected["opacity_components"] == 1
    assert json.loads((asset / evidence.FILENAME).read_bytes())["objects"]["Object01"][0]["blend_mode"] == "opaque"
    reads = []

    def tracked_read(locator):
        reads.append(locator["path_id"])
        return read(locator)

    report = gi_materials.extract(SimpleNamespace(read=tracked_read), [], chosen, [component], routes, asset, threading.Event())
    assert reads.count(2) == 1
    assert report == dict(material_components=1, unread_materials=[], opacity_components=1, unread_opacity=[])
    files = {}
    for i, role in [(3, "diffuse"), (4, "light_map")]:
        file = directory / f"image{i}.dds"
        file.write_bytes(unity_dds.wrap(4, 4, 28, pixels[i]))
        files[role] = make_texture(str(tmp_path), str(file), role)
    part = AssetMeshPart("part", "Part", "GIMI", asset.name, "12345678", "Part", "A", 0, 12, 6,
                         pos.tobytes(), indices.tobytes(), uv.tobytes(), textures=files,
                         texture_candidates=(make_texture(str(tmp_path), files["light_map"].path, None),),
                         metadata_path="Asset01/Object01/hash.json")
    args = "GIMI", str(tmp_path), {"path": asset.name}, [part]
    blob = GeometryBlob()
    entry = AssetLoadResult.from_parts(*args, geometry=blob).payload["meshes"]["part"]
    resolver = evidence.Resolver()
    fill = build_asset_fill_payload(*args, geometry=GeometryBlob(), resolver=resolver)["meshes"]["asset-fill::part"]
    assert entry["material_kind"] == fill["material_kind"] == "hair"
    assert entry["material_features"]["textures"]["_LightMapTex"] == files["light_map"].key
    # Some captures only expose the verified data map as a selectable color candidate.
    candidate_part = replace(part, textures={"diffuse": files["diffuse"]})
    auxiliary_args = (*args[:3], [candidate_part])
    published = AssetLoadResult.from_parts(*auxiliary_args, geometry=GeometryBlob(),
                                           texture_source=lambda path, role: f"registered-{role}").payload
    auto = published["meshes"]["part"]
    assert auto["light_map_key"] is None
    assert auto["material_features"]["textures"]["_LightMapTex"] == files["light_map"].key
    assert published["textures"][files["light_map"].key] == "registered-light_map"
    assert part.texture_candidates[0].key in published["textures"]
    assert build_asset_fill_payload(*auxiliary_args, geometry=GeometryBlob())[
        "meshes"]["asset-fill::part"]["material_features"] == auto["material_features"]
    fill["tex_key"] = "diffuse::other.dds"
    copy = tmp_path / "other.dds"
    copy.write_bytes((directory / "image3.dds").read_bytes())
    registry = SimpleNamespace(source=None, sources={fill["tex_key"]: "registered"},
                               material_files={fill["tex_key"]: str(copy)})
    resolver.rebind_fill(fill, part, registry)
    assert fill["material_features"]["textures"]["_MainTex"] == fill["tex_key"]
    fill["tex_key"] = "diffuse::changed.dds"
    registry.sources[fill["tex_key"]] = "registered"
    registry.material_files[fill["tex_key"]] = files["light_map"].path
    resolver.rebind_fill(fill, part, registry)
    assert not fill["material_kind_reliable"] and "material_features" not in fill

    binding = AssetComponentBinding("exact", "exact", "exact", "GIMI", asset.name, str(tmp_path),
                                    "12345678", first_index=12, index_count=6, metadata=part.metadata_path)
    inputs = {t.key: t.path for t in files.values()}

    def resolve(match, triangles):
        data = dict(identity={"key": "draw01"}, pos=entry["pos"], uv=entry["uv"], idx=blob.add(triangles),
                    tex_key=entry["tex_key"], light_map_key=entry["light_map_key"])
        built = SimpleNamespace(meshes={"part": data}, material_bindings={"part": match},
                                geometry=blob, material_files=inputs)
        return evidence.replacements(built, SimpleNamespace(source=None))

    subset = indices[1, ::-1].tobytes()
    proofs = resolve(binding, subset)
    refreshed = dict(identity={"key": "draw01"}, asset_binding=binding.to_dict(), tex_key=entry["tex_key"],
                     light_map_key=entry["light_map_key"])
    evidence.refresh({"part": refreshed}, proofs)
    assert refreshed["material_features"]["origin"] == "replacement"
    refreshed["tex_key"] = "diffuse::changed.dds"
    evidence.refresh({"part": refreshed}, proofs)
    assert refreshed["material_features"] is None
    original_uv = entry["uv"]
    entry["uv"] = blob.add((uv + 0.1).tobytes())
    assert not resolve(binding, subset)
    entry["uv"] = original_uv
    assert not resolve(replace(binding, range_status="partial"), subset)
    assert not resolve(replace(binding, first_index=0), subset)
    assert not resolve(binding, subset * 2)
    assert not resolve(binding, np.array([1, 2, 3], dtype="<u4").tobytes())
    image = directory / "image3.dds"
    image.write_bytes(unity_dds.wrap(4, 4, 28, pixels[4]))
    assert not resolve(binding, subset)
    image.write_bytes(unity_dds.wrap(4, 4, 28, pixels[3]))
    metadata.write_text('{"changed":true}')
    assert not resolve(binding, subset)
    metadata.write_text("{}")
    sidecar = asset / evidence.FILENAME
    doc = json.loads(sidecar.read_bytes())
    # Normal strength alone is useful, even without a kind. Only scale a proven primary map.
    pixels[9] = bytes([9]) * 64
    slots.append(dict(name="_BumpMap", texture=row(9)))
    normal = directory / "image9.dds"
    normal.write_bytes(unity_dds.wrap(4, 4, 28, pixels[9]))
    native["floats"] = {"_BumpScale": 0.5, "_SrcBlendMode": 1, "_DstBlendMode": 0}
    gi_materials.extract(SimpleNamespace(read=read), [], chosen, [component], routes, asset, threading.Event())
    with_normal = replace(part, textures={**files, "normal_map": make_texture(str(tmp_path), str(normal), "normal_map")})
    scaled = AssetLoadResult.from_parts(*args[:3], [with_normal], geometry=GeometryBlob()).payload["meshes"]["part"]
    assert scaled["material_features"]["normal_strength"] == 0.5
    assert scaled["material_features"]["features"] == ["normal_strength"]
    assert not AssetLoadResult.from_parts(*args, geometry=GeometryBlob()).payload["meshes"]["part"].get("material_features")
    slots.pop()
    native["floats"] = {"_UseFaceSDF": 1, "_SrcBlendMode": 1, "_DstBlendMode": 0}
    pixels[8] = bytes([8]) * 64
    slots.append(dict(name="_FaceSdfMap", texture=row(8)))
    auxiliary = directory / "image8.dds"
    auxiliary.write_bytes(unity_dds.wrap(4, 4, 28, pixels[8]))
    candidate = make_texture(str(tmp_path), str(auxiliary), None)
    face = replace(part, texture_candidates=(candidate,))
    gi_materials.extract(SimpleNamespace(read=read), [], chosen, [component], routes, asset, threading.Event())
    face_args = (*args[:3], [face])
    direct = AssetLoadResult.from_parts(*face_args, geometry=GeometryBlob()).payload
    restored = build_asset_fill_payload(*face_args, geometry=GeometryBlob())
    proof = direct["meshes"]["part"]["material_features"]
    assert proof == restored["meshes"]["asset-fill::part"]["material_features"]
    assert proof["features"] == ["face_sdf"]
    key = proof["textures"]["_FaceSdfMap"]
    assert key == make_texture(str(tmp_path), str(auxiliary), "light_map").key
    assert {candidate.key, key} <= direct["textures"].keys() & restored["textures"].keys()

    def replacement_proof(candidates, registered):
        data = dict(identity={"key": "draw01"}, pos=entry["pos"], uv=entry["uv"], idx=entry["idx"],
                    tex_key=entry["tex_key"], light_map_key=entry["light_map_key"])
        built = SimpleNamespace(meshes={"part": data}, material_bindings={"part": binding}, geometry=blob,
                                textures={t.key: t.uri for t in registered},
                                material_files={**inputs, **{t.key: t.path for t in candidates}})
        current = evidence.replacements(built, SimpleNamespace(source=None))
        data["asset_binding"] = binding.to_dict()
        evidence.refresh({"part": data}, current)
        from core.materials.resolution import MaterialResolver
        MaterialResolver().resolve(data, "genshin", "gimi")
        return data.get("material_features")

    assert replacement_proof([candidate], []) is None
    assert replacement_proof([candidate], [candidate]) == dict(proof, origin="replacement")
    outside = asset / auxiliary.name
    outside.write_bytes(auxiliary.read_bytes())
    unrelated = make_texture(str(tmp_path), str(outside), None)
    assert replacement_proof([unrelated], [unrelated]) is None
    slots.pop()
    native["floats"] = {"_SrcBlendMode": 1, "_DstBlendMode": 0, "_BaseMatcapBlendMode": 0,
                        "_BaseMatcapSize": 1.2, "_BaseMatcapIntensity": 0.4,
                        "_ParallaxLayer2": 1, "_ParallaxLayer2ParallaxScale": -0.04,
                        "_ParallaxLayer2Intensity": 1.1, "_ParallaxLayer2BlendMode": 2}
    candidates = []
    for i, name in enumerate(("_EyeMaskWithMatcap", "_BaseMatcapTex", "_ParallaxLayer2Tex"), 9):
        pixels[i] = bytes([i]) * 64
        slots.append(dict(name=name, texture=row(i)))
        path = directory / f"image{i}.dds"
        path.write_bytes(unity_dds.wrap(4, 4, 28, pixels[i]))
        candidates.append(make_texture(str(tmp_path), str(path), None))
    gi_materials.extract(SimpleNamespace(read=read), [], chosen, [component], routes, asset, threading.Event())
    eyes = replace(part, texture_candidates=tuple(candidates))
    eye_args = (*args[:3], [eyes])
    direct = AssetLoadResult.from_parts(*eye_args, geometry=GeometryBlob()).payload
    proof = direct["meshes"]["part"]["material_features"]
    assert proof["iris"] == dict(size=1.2, intensity=0.4, layers=[
        dict(slot="iris_layer_2", scale=-0.04, intensity=1.1, additive=True)])
    assert proof["textures"]["_EyeMaskWithMatcap"].startswith("light_map::")
    assert proof["textures"]["_BaseMatcapTex"] == candidates[1].key
    assert proof["textures"]["_ParallaxLayer2Tex"] == candidates[2].key
    restored = build_asset_fill_payload(*eye_args, geometry=GeometryBlob())
    assert restored["meshes"]["asset-fill::part"]["material_features"] == proof

    assert replacement_proof(candidates, candidates) == dict(proof, origin="replacement")
    assert replacement_proof(candidates, candidates[:-1]) is None
    native["floats"]["_ParallaxLayer2ParallaxScale"] = 10
    gi_materials.extract(SimpleNamespace(read=read), [], chosen, [component], routes, asset, threading.Event())
    assert replacement_proof(candidates, candidates) is None
    doc["components"] *= 2
    sidecar.write_text(json.dumps(doc))
    assert not resolve(binding, subset)
    sidecar.write_bytes(b"invalid")
    assert not resolve(binding, subset)
