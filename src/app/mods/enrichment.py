"""Apply application-level Asset and material semantics to parsed mods."""

from dataclasses import replace

from core.games.registry import game_for_asset_type, game_profile
from core.materials.kind import detect_material_kind
from core.materials.profiles import material_profile_for

from app.assets import enrichment as asset_enrichment
from app.assets import opacity as asset_opacity
from app.assets import resolver as asset_resolver
from app.assets import textures as asset_textures


def enrich_mod_analysis(parsed, context):
    """Resolve Asset/material texture semantics shared by both load paths."""
    folder_loader = getattr(context, "asset_folder_loader", None)
    if folder_loader is not None:
        context.asset_folders = folder_loader()
        context.asset_folder_loader = None
    availability = {}
    bindings = asset_resolver.resolve_groups(
        parsed.groups, parsed.game, context.asset_folders,
        availability=availability)
    # The Asset type the mod resolves against names its game, overriding the INI-based detection.
    # Asset textures are native game textures, so a game with no binding API evidence gets its own.
    asset_game = game_for_asset_type(availability.get("asset_type"))
    if asset_game and parsed.game.game != asset_game:
        texture_api = parsed.game.texture_api
        if texture_api in ("unknown", "raw"):
            texture_api = game_profile(asset_game).asset.texture_api or texture_api
        parsed.game = replace(parsed.game, game=asset_game, texture_api=texture_api)
    complete_index = (
        availability.get("configured_roots", 0) > 0
        and availability.get("ready_roots", 0)
        == availability.get("configured_roots", 0))
    _apply_texture_enrichment(parsed, context, bindings, complete_index)
    apply_asset_opacity(parsed.groups, bindings)
    asset_resolution = asset_resolver.summarize_groups(
        parsed.groups, bindings, availability).to_dict()
    return bindings, asset_resolution


def apply_asset_opacity(groups, bindings):
    """Give each draw the authored blend of the Asset component it exactly matches (None otherwise)."""
    cache = {}
    for group, group_bindings in zip(groups, bindings):
        for draw, binding in zip(group.get("draws", ()), group_bindings):
            value = (asset_opacity.for_draw(binding, cache)
                     if isinstance(binding, asset_resolver.AssetComponentBinding) else None)
            # A refresh clears a stale match; a draw that never had one (a control-state dict too) is left untouched.
            if value is not None or getattr(draw, "asset_opacity", None) is not None:
                draw.asset_opacity = value


def _register_material_profile(table, profile):
    """Register one immutable profile, rejecting same-ID contradictions."""
    metadata = profile.to_metadata()
    existing = table.get(profile.id)
    if existing is not None and existing != metadata:
        raise RuntimeError(f"Material profile ID collision: {profile.id}")
    table[profile.id] = metadata


def _apply_texture_enrichment(parsed, context, bindings, complete_index):
    """Run all semantic texture enrichment in the shared load order."""
    source = getattr(context, "source", None)
    inventory = asset_textures.collect_texture_inventory(
        context.mod_dir, bindings, source=source,
        resource_files=parsed.resource_files)
    asset_enrichment.apply(
        parsed.groups, bindings, include_not_found=complete_index,
        mod_dir=context.mod_dir,
        source=source, inventory=inventory, game=parsed.game,
        texture_indexes=parsed.texture_override_indexes)


def _assign_material_profiles(meshes, game):
    """Attach per-mesh kind/profile identity and return a shared profile table."""
    profiles = {}
    for entry in (meshes or {}).values():
        if not isinstance(entry, dict):
            continue
        detection = detect_material_kind(entry)
        selected_kind = detection.kind if detection.reliable else "unknown"
        profile = material_profile_for(game, material_kind=selected_kind)
        entry["material_kind"] = detection.kind
        entry["material_kind_reliable"] = detection.reliable
        entry["material_kind_reason"] = detection.reason
        entry["material_profile_id"] = profile.id
        _register_material_profile(profiles, profile)
    return profiles
