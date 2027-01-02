"""Exact replacement draws retain source-owned atlas proof."""

import hashlib
from types import SimpleNamespace

import numpy as np
import pytest

from app.assets import material_evidence as evidence, opacity
from app.assets.game_extract import unity_dds, zzz_runtime
from app.assets.resolver import AssetComponentBinding
from core.geometry.transport import GeometryBlob


@pytest.mark.parametrize("kind", ["face", "eye"])
@pytest.mark.parametrize("changed", [False, True])
def test_exact_zzz_replacement_atlas(tmp_path, kind, changed):
    asset = tmp_path / "Asset01"
    folder = asset / "Object01"
    folder.mkdir(parents=True)
    metadata = folder / "hash.json"
    metadata.write_text("{}")
    digest = hashlib.sha256(metadata.read_bytes()).hexdigest()
    paint = folder / "paint.dds"
    paint.write_bytes(unity_dds.wrap(4, 4, 28, bytes([7]) * 64))
    image = dict(zip(("width", "height", "format", "sha256"), evidence._fingerprint(paint, None)))
    textures = {"_MainTex": image, "_LightTex": image}
    if kind == "eye":
        textures["_EyeColorMap"] = image
    facts = dict(name="sample", textures=textures, floats={"_UseFaceShadowPoint": 1, "_ZWritePreZ": 1})
    material = evidence.material_id(facts)
    pos = np.array([[0, 0, 0], [0, 1, 0], [1, 0, 0]], dtype="<f4")
    uv = pos[:, :2].copy()
    idx = np.array([[0, 1, 2]], dtype="<u4")
    source = dict(mesh=digest, renderer=digest, material=digest, section=0, slot=0)
    row = dict(object="Object01", geometry_hash="12345678", first_index=0, index_count=3,
               metadata_sha256=digest, vertex_sha256=digest, index_sha256=digest, material=material,
               sources=[source], triangles=evidence.geometry_proof(pos, uv, idx))
    opacity.write(asset, {}, game=zzz_runtime.EXTRACTION, evidence=dict(
        extractor=zzz_runtime.INDEX_VERSION, game_fingerprint=None, avatar=digest,
        materials={material: facts}, components=[row]))
    blob = GeometryBlob()
    entry = dict(identity={"key": "draw"}, pos=blob.add(pos.tobytes()), uv=blob.add(uv.tobytes()),
                 idx=blob.add(idx.tobytes()), tex_key="diffuse::paint.dds")
    binding = AssetComponentBinding("exact", "exact", "exact", "ZZMI", asset.name, str(tmp_path),
                                    "12345678", first_index=0, index_count=3, metadata="Asset01/Object01/hash.json")
    built = SimpleNamespace(meshes={"draw": entry}, material_bindings={"draw": binding}, geometry=blob,
                            material_files={entry["tex_key"]: str(paint)}, textures={})
    if changed:
        paint.write_bytes(unity_dds.wrap(4, 4, 28, bytes([8]) * 64))
    proofs = evidence.replacements(built, SimpleNamespace(source=None))
    if changed:
        assert not proofs
    else:
        assert proofs["draw"][2]["features"] == ["atlas_" + kind]
        assert entry["material_kind_evidence"]["kind"] == kind
