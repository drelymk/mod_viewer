"""Default Load Mod modules: the shared stages every shipped game uses."""

from core.geometry.mesh_builder import build_mesh_result, build_mesh_semantics
from core.ini.toggles import extract_toggle_keys

from app.mods.controls import build_menu_panel, build_toggle_panel
from app.mods.enrichment import _assign_material_profiles, enrich_mod_analysis

from . import register


@register("toggle_discovery", "static_patterns")
class StaticToggleDiscovery:
    """Find toggle cycles from the static [Key...] section patterns."""

    def discover(self, sections, *, var_prefix=None, source=None,
                 canonical_vars=None, mod_globals=None):
        return extract_toggle_keys(
            sections, var_prefix=var_prefix, source=source,
            canonical_vars=canonical_vars)


@register("mesh_build", "buffer_draws")
class BufferDrawsMeshBuild:
    """Decode each draw's buffers through the shared mesh builder."""

    def build(self, parsed, context, *, cache, geometry=None,
              geometry_only=False, texture_source=None):
        return build_mesh_result(
            parsed.groups, context.mod_dir, geometry=geometry,
            geometry_only=geometry_only, texture_source=texture_source,
            game_profile=parsed.game.game, source=context.source,
            animations=parsed.animations, geometry_cache=cache)

    def semantics(self, parsed, context, *, active_mesh_keys=None):
        return build_mesh_semantics(
            parsed.groups, context.mod_dir, game_profile=parsed.game.game,
            active_mesh_keys=active_mesh_keys, source=context.source)


@register("asset_enrichment", "asset_folders")
class AssetFoldersEnrichment:
    """Resolve draws against the registered Asset Folders."""

    def enrich(self, parsed, context):
        return enrich_mod_analysis(parsed, context)


@register("material_profiles", "material_kind_rules")
class MaterialKindRuleProfiles:
    """Classify each mesh's material kind and apply the profile's rules."""

    def assign(self, meshes, game):
        return _assign_material_profiles(meshes, game)


@register("controls", "ini_controls")
class IniControls:
    """Build toggle and menu panels from the INI's key and menu sections."""

    def build(self, parsed, context, *, gating_vars,
              pending_new_sections=None, menu_image_source=None):
        return {
            "toggles": build_toggle_panel(
                parsed.toggles, parsed.defaults, gating_vars,
                context.mod_dir, pending_new_sections,
                state_rules=parsed.state_rules, groups=parsed.groups),
            "menu": build_menu_panel(
                parsed.menu, parsed.defaults, context.mod_dir,
                source=context.source, image_source=menu_image_source),
        }
