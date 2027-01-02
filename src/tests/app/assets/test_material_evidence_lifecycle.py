"""Independent normal proof survives only compatible binding changes."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.assets.material_evidence import Resolver, invalidate_changed, refresh
from app.assets.game_extract import unity_dds


def proof_for(scale=0.5):
    return dict(id="verified", origin="replacement", features=["face_sdf", "normal_strength"],
                normal_strength=scale, native_bindings={"normal_map": "Normal", "face_sdf": "Face"},
                textures={"Normal": "normal_map::original", "Face": "light_map::face"},
                bindings={"tex_key": "diffuse::original", "normal_map_key": "normal_map::original",
                          "light_map_key": "light_map::original"},
                surface={"kind": "example"}, iris={"layers": []})


def test_refresh_filters_without_mutating_canonical_proof():
    proof = proof_for()
    original = deepcopy(proof)
    binding = {"asset": "source"}
    kind = dict(kind="face", reliable=True, reason="verified")
    proofs = {"draw": ("identity", binding, proof, kind), "other": ("identity", binding, proof, kind)}
    entry = dict(identity={"key": "identity"}, asset_binding=binding, **proof["bindings"])
    other = deepcopy(entry)
    for field, value, full, strength in [
        ("tex_key", "diffuse::original", True, 0.5),
        ("tex_key", "diffuse::changed", False, 0.5),
        ("tex_key", "diffuse::original", True, 0.5),
        ("light_map_key", "light_map::changed", False, 0.5),
        ("light_map_key", "light_map::original", True, 0.5),
        ("normal_map_key", "normal_map::changed", False, None),
        ("normal_map_key", "normal_map::original", True, 0.5),
    ]:
        entry[field] = value
        refresh({"draw": entry, "other": other}, proofs)
        current = entry["material_features"]
        assert (current or {}).get("normal_strength") == strength
        assert (current or {}).get("features", []) == (
            ["face_sdf", "normal_strength"] if full else ["normal_strength"] if strength is not None else [])
        assert ("material_kind_evidence" in entry) == full
        if current and not full:
            assert current["textures"] == {"Normal": "normal_map::original"}
            assert "surface" not in current and "iris" not in current
        assert other["material_features"] == original
        assert proof == original

    for field, value in (("identity", {"key": "different"}), ("asset_binding", {"asset": "different"})):
        changed = {**entry, field: value, "material_kind_override": "hair"}
        refresh({"draw": changed}, proofs)
        assert changed["material_features"] is None
        assert changed["material_kind_override"] == "hair"
    assert proof == original


def test_fill_aliases_are_verified_independently_without_mutating_source(tmp_path):
    resolver = Resolver()
    original_path = tmp_path / "original.dds"
    original_path.write_bytes(unity_dds.wrap(4, 4, 28, bytes([1]) * 64))
    alias_path = tmp_path / "alias.dds"
    alias_path.write_bytes(original_path.read_bytes())
    changed_path = tmp_path / "changed.dds"
    changed_path.write_bytes(unity_dds.wrap(4, 4, 28, bytes([2]) * 64))
    assert resolver._image(str(original_path), None)
    proof = proof_for()
    proof["renderTextures"] = {"normal_map": "normal_map::original", "face_sdf": "light_map::face"}
    canonical = deepcopy(proof)
    part = SimpleNamespace(textures={"diffuse": SimpleNamespace(key="diffuse::original", path=str(original_path)),
                                     "normal": SimpleNamespace(key="normal_map::original", path=str(original_path))})
    entry = {**proof["bindings"], "material_features": proof, "tex_key": "diffuse::changed",
             "normal_map_key": "normal_map::alias"}
    registry = SimpleNamespace(source=None, sources={"diffuse::changed": True, "normal_map::alias": True},
                               material_files={"diffuse::changed": str(changed_path),
                                               "normal_map::alias": str(alias_path)})
    resolver.rebind_fill(entry, part, registry)
    filtered = entry["material_features"]
    assert filtered["features"] == ["normal_strength"]
    assert filtered["textures"] == {"Normal": "normal_map::alias"}
    assert filtered["renderTextures"] == {"normal_map": "normal_map::alias"}
    assert filtered["normal_strength"] == 0.5
    assert proof == canonical


@pytest.mark.parametrize("scale,keep", [(0, True), (0.5, True), (1, True), (2, True),
                                        (-1, False), (3, False), (None, False),
                                        (float("nan"), False), (float("inf"), False),
                                        ("0.5", False), (True, False)])
@pytest.mark.parametrize("fault", [None, "role", "mapping", "texture", "feature", "normal"])
def test_partial_normal_proof_requires_all_inputs(scale, keep, fault):
    proof = proof_for(scale)
    if fault == "role":
        proof["bindings"]["normal_map_key"] = "diffuse::original"
    elif fault == "mapping":
        del proof["native_bindings"]["normal_map"]
    elif fault == "texture":
        proof["textures"]["Normal"] = "normal_map::different"
    elif fault == "feature":
        proof["features"].remove("normal_strength")
    entry = {**proof["bindings"], "tex_key": "diffuse::changed", "material_features": proof,
             "material_kind_override": "hair", "material_kind_evidence": {"kind": "hair"}}
    if fault == "normal":
        entry["normal_map_key"] = None
    invalidate_changed(entry)
    assert bool(entry.get("material_features")) == (keep and fault is None)
    assert entry["material_kind_evidence"] == {"kind": "hair"}
