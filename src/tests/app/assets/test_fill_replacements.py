"""Mod texture-hash overrides reach restored original Asset parts."""

import json
from dataclasses import replace
from types import SimpleNamespace

from app.assets.enrichment import fill_replacement_draws
from core.ini.analysis import analyze_ini
from core.ini.texture_roles import (
    ComponentTextureBinding, TextureOverrideIndex, TextureReplacement)

_CONDITION = [[{"var": "mod::variant", "value": "1", "negate": False}]]


def _part(key, geometry_hash, first_index, textures=None, classification="A"):
    return SimpleNamespace(
        key=key, asset_type="ZZMI", asset_path="Asset01",
        geometry_hash=geometry_hash, component_name="Component01",
        classification=classification, component_ordinal=None, first_index=first_index,
        index_count=3, metadata_path="Asset01/hash.json",
        textures=textures or {})


def _index(original_hash, file, conditions=None):
    replacement = TextureReplacement.from_dnf(
        original_hash, "ResourceReplacement", conditions or [],
        "TextureOverrideReplacement")
    return TextureOverrideIndex(replacements_by_hash={
        original_hash: (replace(replacement, file=file),)})


def _write_asset(root, rows):
    folder = root / "Asset01"
    folder.mkdir()
    (folder / "hash.json").write_text(json.dumps({
        "format": "mod-viewer",
        "components": [{
            "component_name": "Component01", "ib": "aaaaaaaa",
            "object_indexes": [0, 3], "object_index_counts": [3, 3],
            "object_classifications": ["A", "B"],
            "texture_hashes": rows,
        }],
    }), encoding="utf-8")


def test_hash_replacement_rules_follow_exact_component_evidence(tmp_path):
    _write_asset(tmp_path, [
        [["Diffuse", ".dds", "d1d1d1d1", "diffuse.dds"],
         ["LightMap", ".dds", "e2e2e2e2", "light.dds"]],
        [["Diffuse", ".dds", "d1d1d1d1", "diffuse.dds"],
         ["LightMap", ".dds", "e2e2e2e2", "light.dds"]],
    ])
    asset_texture = SimpleNamespace(
        path=str(tmp_path / "Asset01" / "diffuse.dds"),
        key="diffuse::asset/root/Asset01/diffuse.dds")
    parts = [
        _part("first", "aaaaaaaa", 0, {"diffuse": asset_texture}),
        _part("second", "aaaaaaaa", 3, classification="B"),
        _part("unrelated", "bbbbbbbb", 0),
    ]
    diffuse = _index("d1d1d1d1", "Variant/Diffuse.dds", _CONDITION)
    shared_light = _index("e2e2e2e2", "Variant/Light.dds")

    draws = fill_replacement_draws(
        parts, str(tmp_path), [diffuse, shared_light])

    assert set(draws) == {"first", "second"}
    rule = draws["first"].texture_rules("diffuse")[0]
    assert rule["file"] == "Variant/Diffuse.dds"
    assert rule["conditions"] == _CONDITION
    assert draws["first"].asset_texture_defaults["diffuse"] == {
        "path": asset_texture.path, "key": "asset/root/Asset01/diffuse.dds"}
    # A light map both parts carry cannot be attributed to either one.
    assert not draws["first"].texture_rules("light_map")
    assert not draws["second"].texture_rules("light_map")
    assert fill_replacement_draws(parts, str(tmp_path), []) == {}


def test_geometry_free_role_bindings_become_authored_rules(tmp_path):
    asset_texture = SimpleNamespace(
        path=str(tmp_path / "diffuse.dds"),
        key="diffuse::asset/root/diffuse.dds")
    parts = [_part("first", "aaaaaaaa", 0, {"diffuse": asset_texture}),
             _part("second", "aaaaaaaa", 3, classification="B"),
             _part("unrelated", "bbbbbbbb", 0)]
    whole = ComponentTextureBinding(
        "aaaaaaaa", None, (("diffuse", "Mod/Face.dds"),))
    rival = ComponentTextureBinding(
        "aaaaaaaa", 3, (("diffuse", "Mod/Other.dds"),))

    draws = fill_replacement_draws(parts, str(tmp_path), [], [whole])
    assert set(draws) == {"first", "second"}
    assert draws["first"].texture_rules("diffuse") == [
        {"conditions": [], "file": "Mod/Face.dds"}]
    assert draws["first"].texture_default("diffuse") == "Mod/Face.dds"
    # The unconditional mod texture replaces the Asset's default outright.
    assert draws["first"].asset_texture_defaults == {}

    # Differing files for one part leave that part on the Asset texture.
    draws = fill_replacement_draws(parts, str(tmp_path), [], [whole, rival])
    assert set(draws) == {"first"}


def test_analysis_reports_only_unconditional_geometry_free_bindings():
    sections = {
        "KeyMode": ["key = m", "type = cycle", "$mode = 0,1"],
        "TextureOverrideFace": [
            "hash = aaaaaaaa",
            "Resource\\ZZMI\\Diffuse = ref ResourceFace",
            "Resource\\RabbitFX\\GlowMap = ref ResourceGlow",
            "run = CommandList\\ZZMI\\SetTextures"],
        "TextureOverrideConditional": [
            "hash = bbbbbbbb", "if $mode == 1",
            "Resource\\ZZMI\\Diffuse = ref ResourceFace", "endif",
            "run = CommandList\\ZZMI\\SetTextures"],
        "TextureOverrideOwnGeometry": [
            "hash = cccccccc", "ib = ResourceIB", "drawindexed = 3, 0, 0",
            "Resource\\ZZMI\\Diffuse = ref ResourceFace",
            "run = CommandList\\ZZMI\\SetTextures"],
        "ResourceFace": ["filename = Face.dds"],
        "ResourceGlow": ["filename = Glow.dds"],
        "ResourceIB": ["type = Buffer", "format = DXGI_FORMAT_R32_UINT",
                       "filename = Face.ib"],
    }

    result = analyze_ini(sections).component_texture_bindings

    assert result == (ComponentTextureBinding(
        "aaaaaaaa", None,
        (("diffuse", "Face.dds"), ("emission_map", "Glow.dds"))),)
