"""Equivalent Asset, Fill and Mod evidence resolves to the same rendering fields."""

from copy import deepcopy
from threading import Event
from types import SimpleNamespace

import pytest

from app.assets.loader.models import AssetLoadResult, AssetMeshPart, AssetTexture, build_asset_fill_payload
from app.assets.game_extract import package_preview
from app.assets.game_extract.package_original import PreviewTexture
from app.mods.enrichment import _assign_material_profiles
from core.geometry.transport import GeometryBlob


@pytest.mark.parametrize("game,asset_type,api", [
    ("genshin", "GIMI", "gimi"), ("wuwa", "WWMI", "wwmi"), ("zzz", "ZZMI", "zzmi"),
    ("nte", "NTE", "nte"), ("silver_palace", "SVP", "svp"),
])
def test_asset_fill_and_mod_share_material_resolution(tmp_path, game, asset_type, api):
    texture = AssetTexture("diffuse", "paint.dds", "diffuse::paint.dds", "paint")
    part = AssetMeshPart("part", "part", asset_type, "asset", "12345678", "part", None,
                         0, 0, 3, bytes(36), bytes(12), uvs=bytes(24),
                         textures={"diffuse": texture}, body_skin=True, blend_mode="opaque")

    class Evidence:
        def asset(self, *args):
            pass

    # Both paths use the same verified skin classification. The Mod projection
    # supplies that evidence directly, as it does after native hydration.
    preview = AssetLoadResult.from_parts(asset_type, str(tmp_path), {}, [part], geometry=GeometryBlob()).payload
    fill = build_asset_fill_payload(asset_type, str(tmp_path), {}, [part], geometry=GeometryBlob(), resolver=Evidence())
    mod = {"draw": {"material_kind_evidence": {"kind": "body", "reliable": True,
                                                "reason": "Verified native skin section."}}}
    profiles = _assign_material_profiles(mod, {"id": game, "texture_api": api})
    fields = ("material_profile_id", "material_kind", "material_kind_reliable", "material_kind_reason")
    for payload in (preview, fill):
        entry = next(iter(payload["meshes"].values()))
        assert [entry[field] for field in fields] == [mod["draw"][field] for field in fields]
        assert payload["metadata"]["material_profiles"] == profiles
        assert entry["tex_key"] == texture.key


@pytest.mark.parametrize("game,asset_type", [("nte", "NTE"), ("silver_palace", "SVP")])
@pytest.mark.parametrize("blend,cutoff,depth", [("opaque", None, False), ("masked", 0.4, False),
                                                ("translucent", None, True)])
def test_equivalent_geometry_and_materials_survive_package_and_refresh(tmp_path, game, asset_type, blend, cutoff, depth):
    paint = AssetTexture("diffuse", "paint.dds", "diffuse::paint.dds", "paint")
    normal = AssetTexture("normal_map", "normal.dds", "normal_map::normal.dds", "normal")
    part = AssetMeshPart("part", "part", asset_type, "asset", "12345678", "part", None,
                         0, 0, 3, bytes(36), bytes(12), uvs=bytes(24), normals=bytes(36),
                         textures={"diffuse": paint, "normal_map": normal}, extra_uvs={1: bytes(range(24))},
                         blend_mode=blend, opacity=0.6, depth_write=depth, alpha_cutoff=cutoff)
    asset_blob, fill_blob, mod_blob = GeometryBlob(), GeometryBlob(), GeometryBlob()
    asset = AssetLoadResult.from_parts(asset_type, str(tmp_path), {}, [part], geometry=asset_blob).payload
    fill = build_asset_fill_payload(asset_type, str(tmp_path), {}, [part], geometry=fill_blob)
    original = SimpleNamespace(parts={"sample": [part]},
                               appearance=lambda *_: (PreviewTexture("paint"), blend, 0.6, cutoff),
                               normal=lambda *_: PreviewTexture("normal", role="normal_map"),
                               surfaces=lambda *_: (), resolve=lambda binding, _: binding)
    plan = SimpleNamespace(game=game, asset_type=asset_type, package_set=SimpleNamespace(containers=()))
    package_blob, package, package_profiles, _, package_textures = package_preview._geometry(
        SimpleNamespace(cancel=Event()), plan, [], original, [])
    mod_entry = {name: mod_blob.add(getattr(part, field)) for name, field in
                 (("pos", "positions"), ("idx", "indices"), ("uv", "uvs"), ("normal", "normals"))}
    mod_entry.update(extra_uvs={"1": mod_blob.add(part.extra_uvs[1])}, blend_mode=blend,
                     opacity=0.6, depth_write=depth, tex_key=paint.key, normal_map_key=normal.key)
    if cutoff is not None:
        mod_entry["alpha_cutoff"] = cutoff
    mod = {"draw": mod_entry}
    mod_profiles = _assign_material_profiles(mod, {"id": game, "texture_api": asset_type.lower()})
    refreshed = deepcopy(mod)
    refresh_profiles = _assign_material_profiles(refreshed, {"id": game, "texture_api": asset_type.lower()})
    assert refreshed == mod and refresh_profiles == mod_profiles

    def geometry(entry, blob):
        def read(ref):
            return blob[ref["offset"]:ref["offset"] + ref["length"]] if ref else None
        return ([read(entry.get(field)) for field in ("pos", "idx", "uv", "normal")],
                {key: read(ref) for key, ref in entry.get("extra_uvs", {}).items()})

    expected_geometry = geometry(mod_entry, mod_blob.to_bytes())
    for entry, blob in ((next(iter(asset["meshes"].values())), asset_blob.to_bytes()),
                        (next(iter(fill["meshes"].values())), fill_blob.to_bytes()),
                        (next(iter(package.values())), package_blob)):
        assert geometry(entry, blob) == expected_geometry
        for field in ("material_profile_id", "material_kind", "material_kind_reliable",
                      "blend_mode", "opacity", "depth_write"):
            assert entry[field] == mod_entry[field]
        assert entry.get("alpha_cutoff") == cutoff
        if entry is not next(iter(package.values())):
            assert (entry["tex_key"], entry["normal_map_key"]) == (paint.key, normal.key)
    # Package textures are published after geometry, so compare their scheduled roles.
    assert {binding.role for binding in package_textures} == {"diffuse", "normal_map"}
    for profiles in (asset["metadata"]["material_profiles"], fill["metadata"]["material_profiles"], package_profiles):
        assert profiles[mod_entry["material_profile_id"]] == mod_profiles[mod_entry["material_profile_id"]]
