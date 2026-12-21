"""Shared Asset and material enrichment pipeline regressions."""

from types import SimpleNamespace
from unittest.mock import patch

from app.mods.enrichment import enrich_mod_analysis
from app.mods import loader
from app.mods.load_modules import default as load_default
from core.materials.game_profile import GameDetection
from tests.support_snapshot import snapshot_context


def test_enrichment_collects_inventory_before_shared_assignment(tmp_path):
    events = []
    parsed = SimpleNamespace(
        groups=[{"name": "Component01", "draws": []}],
        game=SimpleNamespace(game="wuwa"),
        resource_files=["Components-2 t=aaaaaaaa.dds"],
        texture_override_indexes=[],
    )
    context = SimpleNamespace(
        mod_dir=str(tmp_path),
        asset_folders=[],
    )
    bindings = [[SimpleNamespace()]]

    def apply_assets(*args, **kwargs):
        events.append("assignment")
        assert kwargs["inventory"] == inventory
        assert kwargs["texture_indexes"] is parsed.texture_override_indexes

    inventory = {"choice.dds": {"file": "choice.dds", "source": "mod"}}

    def collect(*args, **kwargs):
        events.append("inventory")
        return inventory

    summary = SimpleNamespace(to_dict=lambda: {
        "index_status": "unavailable",
        "exact_draws": 0,
    })
    with patch("app.mods.enrichment.asset_resolver.resolve_groups",
               return_value=bindings), \
            patch("app.mods.enrichment.asset_resolver.summarize_groups",
                  return_value=summary), \
            patch("app.mods.enrichment.asset_enrichment.apply",
                  side_effect=apply_assets), \
            patch("app.mods.enrichment.asset_textures.collect_texture_inventory",
                  side_effect=collect):
        result = enrich_mod_analysis(parsed, context)

    assert result == (bindings, {
        "index_status": "unavailable",
        "exact_draws": 0,
    })
    assert events == ["inventory", "assignment"]


def test_full_and_semantic_loads_share_enrichment_stage(tmp_path):
    parsed = loader.ParsedModAnalysis(
        groups=[{"name": "Component01", "draws": []}],
        toggles={}, menu={}, defaults={}, state_rules=[], present={},
        game=GameDetection(
            game="unknown", runtime="unknown", texture_api="unknown",
            confidence="low", scores={}),
    )
    context = snapshot_context(
        str(tmp_path), [str(tmp_path / "mod.ini")], {}, {})
    enriched = ([], {"index_status": "unavailable"})

    with patch.object(loader, "analyze_mod_inis", return_value=parsed), \
            patch.object(load_default, "enrich_mod_analysis",
                         return_value=enriched) as enrich, \
            patch.object(load_default, "build_mesh_semantics",
                         return_value={"Component01-1": {}}), \
            patch.object(load_default, "build_mesh_result",
                         return_value=SimpleNamespace(
                             meshes={"Component01-1": {}}, textures={}, geometry=b"")), \
            patch.object(load_default, "_assign_material_profiles", return_value={}):
        semantic_result = loader.load_mesh_semantics(context)
        assert semantic_result["meshes"] == {
            "Component01-1": {"material_kind_override": None}}
        assert enrich.call_count == 1

        full_result = loader.load_mod(context=context)

    assert not full_result.get("error")
    assert enrich.call_count == 2


def test_exactly_matched_asset_game_overrides_unknown_or_misdetected_game(tmp_path):
    """The game of the exactly matched Asset type overrides an unknown or misdetected game."""
    def enrich(game, asset_type):
        parsed = SimpleNamespace(
            groups=[], game=GameDetection(
                game=game, runtime="unknown", texture_api="unknown",
                confidence="low", scores={}),
            resource_files=[], texture_override_indexes=[])

        def resolve(groups, detection, folders, availability):
            availability["asset_type"] = asset_type
            return []

        summary = SimpleNamespace(to_dict=lambda: {})
        with patch("app.mods.enrichment.asset_resolver.resolve_groups", side_effect=resolve), \
                patch("app.mods.enrichment.asset_resolver.summarize_groups", return_value=summary), \
                patch("app.mods.enrichment.asset_enrichment.apply"), \
                patch("app.mods.enrichment.asset_textures.collect_texture_inventory"):
            enrich_mod_analysis(parsed, SimpleNamespace(mod_dir=str(tmp_path), asset_folders=[]))
        return parsed.game

    for asset_type, game, api in (
            ("ZZMI", "zzz", "zzmi"), ("GIMI", "genshin", "gimi"), ("WWMI", "wuwa", "unknown")):
        detected = enrich("unknown", asset_type)
        assert (detected.game, detected.texture_api) == (game, api)
    assert enrich("unknown", None).game == "unknown"
    assert enrich("genshin", "ZZMI").game == "zzz"
    assert enrich("genshin", None).game == "genshin"


def _opacity_asset(root):
    """An Asset with one object whose components are masked, translucent (one depth-writing) and opaque."""
    from app.assets import opacity
    asset = root / "AssetA"
    (asset / "ObjectA").mkdir(parents=True)
    opacity.write(asset, {"ObjectA": [
        opacity.entry(0, 6, "translucent", 0.5),
        opacity.entry(6, 6, "masked", 0.75, light_map_mask=True, mask_offset=0.0, mask_width=1.0),
        opacity.entry(12, 6, "masked", diffuse_alpha_mask=True, mask_offset=0.25, mask_width=2.0),
        opacity.entry(18, 6, "translucent", depth_write=True)]})
    return asset


def _binding(root, first_index, index_count, **fields):
    from app.assets.resolver import AssetComponentBinding
    values = dict(status="exact", component_status="exact", range_status="exact", root=str(root), asset="AssetA",
                  metadata="AssetA/ObjectA/Metadata.json", first_index=first_index, index_count=index_count)
    return AssetComponentBinding(**{**values, **fields})


def test_mod_draws_take_the_opacity_of_the_asset_component_they_exactly_match(tmp_path):
    import struct

    from core.geometry.draw_call import DrawCall
    from core.geometry.mesh_builder import GeometryBlob, build_mesh_result
    from app.mods.enrichment import apply_asset_opacity

    _opacity_asset(tmp_path)
    (tmp_path / "p.buf").write_bytes(struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0))
    (tmp_path / "t.buf").write_bytes(struct.pack("<6f", 0, 0, 1, 0, 0, 1))
    (tmp_path / "i.buf").write_bytes(struct.pack("<3I", 0, 1, 2))
    labels = ("glass", "mask", "alpha", "layer", "unlisted", "partial", "other_asset", "unbound")
    draws = [DrawCall(label=label, count=3, start=0, base=0, ib_file="i.buf", index_size=4,
                      position_file="p.buf", position_stride=12, texcoord_file="t.buf", texcoord_stride=8)
             for label in labels]
    group = {"name": "Component0", "display_name": "Component0", "position_file": "p.buf", "position_stride": 12,
             "texcoord_file": "t.buf", "texcoord_stride": 8, "ib_file": "i.buf", "index_size": 4, "draws": draws}
    bindings = [[
        _binding(tmp_path, 0, 6), _binding(tmp_path, 6, 6), _binding(tmp_path, 12, 6), _binding(tmp_path, 18, 6),
        # A range the sidecar does not list, one only partly proven, another Asset, and no binding at all.
        _binding(tmp_path, 30, 6), _binding(tmp_path, 0, 6, range_status="unknown"),
        _binding(tmp_path, 0, 6, asset="AssetB", metadata="AssetB/ObjectA/Metadata.json"), None]]

    apply_asset_opacity([group], bindings)
    assert [draw.asset_opacity is not None for draw in draws] == [True] * 4 + [False] * 4

    meshes = build_mesh_result([group], str(tmp_path), geometry=GeometryBlob()).meshes
    assert (meshes["glass"]["blend_mode"], meshes["glass"]["opacity"]) == ("translucent", 0.5)
    assert "translucent_mask" not in meshes["glass"] and "depth_write" not in meshes["glass"]
    # A translucent component the game also writes depth for keeps that, so layered parts sort by depth.
    assert (meshes["layer"]["blend_mode"], meshes["layer"]["depth_write"]) == ("translucent", True)
    assert (meshes["mask"]["blend_mode"], meshes["mask"]["opacity"]) == ("masked", 0.75)
    # The mask is a channel of the draw's own light map, so a mod's replacement light map is its mask.
    assert meshes["mask"]["translucent_mask"] == {"source": "light_map", "offset": 0.0, "width": 1.0}
    assert meshes["alpha"]["translucent_mask"] == {"source": "diffuse_alpha", "offset": 0.25, "width": 2.0}
    assert "opacity" not in meshes["alpha"]
    # The draws with no exact match are identical, so they share one entry that carries no authored blend.
    unmatched = [entry for label, entry in meshes.items() if label not in labels[:4]]
    assert unmatched and not any(key in entry for entry in unmatched for key in ("blend_mode", "opacity", "translucent_mask", "depth_write"))
