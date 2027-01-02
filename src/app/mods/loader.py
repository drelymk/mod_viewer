"""Orchestrate the application-facing mod loading pipeline.

The public payload keeps meshes, textures, controls, state, geometry and
metadata in separate named fields. This module coordinates the focused
analysis, control, enrichment and mesh-building stages without owning their
implementation details.
"""

import traceback
from collections.abc import Callable
from dataclasses import dataclass, field

from core.geometry.build_cache import MeshGeometryCache
from core.geometry.buffers import BufferStore
from core.ini.health import analyze_mod, failed_diagnostics
from core.mod_discovery import discover_ini_paths
from core.mod_source import ModSourceError, mod_source_for_path, read_scope

from app.mods.analysis import ParsedModAnalysis  # noqa: F401
from app.mods.analysis import analyze_mod_inis, build_mod_ini_snapshot
from core.ini.snapshot import ModIniSnapshot
from core.realpath_cache import with_realpath_scope
from app.mods import load_modules
from app.mods.controls import (
    _control_semantic_projection,
    _gating_vars,
    _gating_vars_from_mesh_semantics,
    load_control_state,  # noqa: F401
    load_present_state,  # noqa: F401
    unwired_pending_sections,  # noqa: F401
)
from app.assets import material_evidence


# Re-export discovery under the helper name used by existing imports.
find_inis = discover_ini_paths


@dataclass
class MaterialSession:
    proofs: dict = field(default_factory=dict)
    options: dict = field(default_factory=dict)
    published: set = field(default_factory=set)


@dataclass
class ModLoadContext:
    """Inputs shared by one open/reload of a mod."""

    mod_dir: str
    ini: ModIniSnapshot
    metadata: dict = field(default_factory=dict)
    asset_folders: list = field(default_factory=list)
    asset_folder_loader: Callable[[], list] | None = None
    skinning_manifest: dict = field(default_factory=dict)
    buffer_overrides: dict = field(default_factory=dict)
    # Edit-session identity and revision of this snapshot, and the texture
    # rules its analysis produced, so Asset Fill need not analyse again.
    snapshot_token: tuple | None = None
    texture_rules: tuple | None = None
    component_overrides: tuple | None = None
    coverage_epoch: int | None = None
    draw_diagnostics: list | None = None
    materials: MaterialSession = field(default_factory=MaterialSession)

    def __post_init__(self):
        if not isinstance(self.ini, ModIniSnapshot):
            raise TypeError("ModLoadContext requires a ModIniSnapshot")

    @property
    def source(self):
        return self.ini.source

    @property
    def ini_paths(self):
        return [record.path for record in self.ini.records]

    @property
    def docs(self):
        return {record.path: record.document for record in self.ini.records}


def _resolve_context(folder_path, ini_paths=None, documents=None, context=None,
                     overrides=None):
    if context is not None:
        if overrides:
            raise ValueError(
                "overrides cannot be used with an authoritative context")
        return context
    if folder_path is None:
        raise ValueError("folder_path is required")
    if ini_paths is None:
        # Direct callers retain the convenience form. The application passes
        # an explicit context so the normal open path never rediscovers INIs.
        source = mod_source_for_path(folder_path)
        ini_paths = find_inis(folder_path, source=source)
    else:
        source = (getattr(ini_paths[0], "source", None)
                  if ini_paths else None) or mod_source_for_path(folder_path)
    if getattr(source, "virtual", False):
        ini_paths = [source.document_path(source.logical_path(path))
                     for path in ini_paths]
        documents = {source.document_path(source.logical_path(path)): document
                     for path, document in (documents or {}).items()}
        overrides = {source.document_path(source.logical_path(path)): text
                     for path, text in (overrides or {}).items()}
    snapshot = build_mod_ini_snapshot(
        ini_paths, folder_path, documents, overrides, source)
    return ModLoadContext(folder_path, snapshot)


def _failure_health(context, draw_diagnostics=None):
    """Best-effort diagnostics reserved for a failed model load."""
    try:
        return analyze_mod(
            context.mod_dir, ini_paths=context.ini_paths,
            documents=context.docs, source=context.source,
            draw_diagnostics=draw_diagnostics)
    except Exception:
        traceback.print_exc()
        return failed_diagnostics()


def _structured_payload(meshes=None, textures=None, toggles=None, menu=None,
                        present=None, state_rules=None, state_defaults=None,
                        health=None, error=None, game=None,
                        material_profiles=None, asset_resolution=None,
                        source=None, animations=None):
    """Create the stable application-to-frontend payload shape."""
    if material_profiles is None and game is not None:
        material_profiles = load_modules.resolve(game, "material_profiles").assign({}, game)
    profile_table = dict(material_profiles or {})
    payload = {
        "meshes": meshes or {},
        "textures": textures or {},
        "texture_pools": {},
        "controls": {
            "toggles": toggles or {},
            "menu": menu or {},
            "present": present or {"target_inis": [], "item": None},
        },
        "state": {
            "rules": state_rules or [],
            "defaults": state_defaults or {},
        },
        "geometry": None,
        "metadata": {
            "mesh_names": {},
            "mesh_color_adjustments": {},
            "material_profiles": profile_table,
        },
        "health": health,
        "asset_resolution": asset_resolution,
    }
    if game is not None:
        payload["metadata"]["game"] = game.to_metadata()
    if animations:
        payload["animations"] = animations
    if source is not None:
        payload["metadata"].update({
            "source_kind": source.kind,
            "source_read_only": bool(source.read_only),
        })
    if error:
        payload["error"] = error
    return payload


def _mesh_semantic_projection(parsed, context, active_mesh_keys=None, transient_kinds=None):
    """Build the mesh projection shared by narrow and combined reads."""
    detected = parsed.game
    _bindings, asset_resolution = load_modules.resolve(
        detected, "asset_enrichment").enrich(parsed, context)
    mesh_payload = load_modules.resolve(detected, "mesh_build").semantics(
        parsed, context, active_mesh_keys=active_mesh_keys)
    material_evidence.refresh(mesh_payload, context.materials.proofs)
    # Keep semantic refresh on the same authoritative material-resolution
    # chain as a full model load. Viewer-only choices affect evidence here but
    # never edit the source INI.
    from .metadata import hydrate_component_material_kinds, project_saved_material_kinds
    project_saved_material_kinds(mesh_payload, context.metadata, context.materials, detected.game)
    hydrate_component_material_kinds(mesh_payload, context.metadata, transient_kinds)
    material_profiles = load_modules.resolve(
        parsed.game, "material_profiles").assign(mesh_payload, parsed.game)
    return mesh_payload, material_profiles, asset_resolution


def texture_rules(parsed):
    """Texture-override indexes and role bindings of one analysis."""
    return (list(parsed.texture_override_indexes),
            tuple(parsed.component_texture_bindings))


def load_mesh_semantics(context, active_mesh_keys=None, transient_kinds=None):
    """Read draw and material semantics without building geometry."""
    parsed = analyze_mod_inis(context.ini)
    mesh_payload, material_profiles, asset_resolution = \
        _mesh_semantic_projection(parsed, context, active_mesh_keys, transient_kinds)
    return {
        "meshes": mesh_payload,
        "material_profiles": material_profiles,
        "asset_resolution": asset_resolution,
    }


def load_semantic_state(context, pending_new_sections=None,
                        active_mesh_keys=None, *, menu_image_source=None, transient_kinds=None):
    """Read mesh and control projections from one authoritative analysis."""
    parsed = analyze_mod_inis(context.ini)
    mesh_payload, material_profiles, asset_resolution = \
        _mesh_semantic_projection(parsed, context, active_mesh_keys, transient_kinds)
    gating_vars = _gating_vars_from_mesh_semantics(
        mesh_payload, active_mesh_keys)
    return {
        "meshes": mesh_payload,
        "material_profiles": material_profiles,
        "asset_resolution": asset_resolution,
        **_control_semantic_projection(
            parsed, context, pending_new_sections, gating_vars=gating_vars,
            menu_image_source=menu_image_source),
    }


@with_realpath_scope
def load_mod(folder_path=None, overrides=None, pending_new_sections=None, *,
             ini_paths=None, documents=None, geometry=None, context=None,
             texture_source=None, menu_image_source=None, hydrate_saved_textures=False):
    """Parse a mod folder and return the structured application payload.

    Without ``geometry``, publish the owned blob through the local server. A
    caller supplying a blob owns publication, including any later enrichment.
    Errors are returned as ``{"error": ...}`` rather than raised, since this
    function is called across the JS bridge where an exception is opaque.
    """
    try:
        context = _resolve_context(
            folder_path, ini_paths=ini_paths, documents=documents,
            context=context, overrides=overrides)
    except (ModSourceError, ValueError) as error:
        return _structured_payload(error=str(error))
    with read_scope(context.source):
        return _load_snapshot(context, pending_new_sections, geometry, texture_source,
                              menu_image_source, hydrate_saved_textures)


def _load_snapshot(context, pending_new_sections, geometry, texture_source, menu_image_source,
                   hydrate_saved_textures=False):
    context.skinning_manifest = {}
    removed = context.metadata.get("removed_inis")
    has_removed_inis = isinstance(removed, list) and any(
        isinstance(name, str) and name.lower().endswith(".ini") for name in removed)
    if not context.ini_paths:
        if has_removed_inis:
            return _structured_payload(source=context.source)
        health = _failure_health(context)
        return _structured_payload(
            health=health,
            error="No active .ini files found in this folder.",
            source=context.source)

    try:
        parsed = analyze_mod_inis(context.ini)
        context.texture_rules = texture_rules(parsed)
        context.component_overrides = parsed.component_overrides
        context.draw_diagnostics = parsed.draw_diagnostics
        if not parsed.groups:
            if has_removed_inis:
                return _structured_payload(
                    present=parsed.present,
                    state_rules=parsed.state_rules, state_defaults=parsed.defaults,
                    game=parsed.game, source=context.source)
            health = _failure_health(context, parsed.draw_diagnostics)
            return _structured_payload(
                health=health,
                error=(f"No mesh geometry found across "
                       f"{len(context.ini_paths)} ini file(s)."),
                game=parsed.game, source=context.source)

        # The INI-detected game selects the stages that run before an Asset
        # type can override it; both build passes share one builder.
        detected = parsed.game
        mesh_build = load_modules.resolve(detected, "mesh_build")
        cache = MeshGeometryCache(BufferStore(
            source=context.source, overrides=context.buffer_overrides))
        built = mesh_build.build(
            parsed, context, cache=cache, geometry=geometry,
            geometry_only=True)
        asset_resolution = None
        if built.meshes:
            # Asset bindings can change draw grouping, but not the packed
            # vertices. Finalize material semantics using the same geometry.
            _bindings, asset_resolution = load_modules.resolve(
                detected, "asset_enrichment").enrich(parsed, context)
            built = mesh_build.build(
                parsed, context, cache=cache, geometry=built.geometry,
                texture_source=texture_source)
        mesh_payload = built.meshes
        if not mesh_payload:
            context.skinning_manifest = {}
            health = _failure_health(context, parsed.draw_diagnostics)
            return _structured_payload(
                health=health,
                error="No mesh data could be extracted (buffer files missing?).",
                game=parsed.game, source=context.source)

        context.skinning_manifest = getattr(
            built, "skinning_manifest", None) or {}

        from .metadata import hydrate_component_material_kinds, hydrate_textures
        context.materials = MaterialSession(material_evidence.replacements(built, context, texture_source))
        prepared = {"meshes": mesh_payload, "textures": built.textures}
        if hydrate_saved_textures:
            hydrate_textures(context.mod_dir, prepared, context.metadata, texture_source=texture_source,
                             texture_profile=parsed.game.game, source=context.source, materials=context.materials)
        # Viewer-only material choices are hydrated into the same evidence
        # field used by the classifier. This never edits the source INI.
        hydrate_component_material_kinds(mesh_payload, context.metadata)
        material_profiles = load_modules.resolve(
            parsed.game, "material_profiles").assign(mesh_payload, parsed.game)
        controls = load_modules.resolve(parsed.game, "controls").build(
            parsed, context,
            gating_vars=_gating_vars(mesh_payload)
            | set(getattr(parsed, "animation_control_vars", ()) or ()),
            pending_new_sections=pending_new_sections,
            menu_image_source=menu_image_source)
        payload = _structured_payload(
            meshes=mesh_payload, textures=built.textures,
            toggles=controls["toggles"], menu=controls["menu"],
            present=parsed.present,
            state_rules=parsed.state_rules, state_defaults=parsed.defaults,
            game=parsed.game, material_profiles=material_profiles,
            asset_resolution=asset_resolution, source=context.source,
            animations=getattr(built, "animations", None))
        payload["texture_pools"] = prepared.get("texture_pools", {})
        if geometry is None:
            from app.runtime.server import publish_payload_geometry
            publish_payload_geometry(
                payload, built.geometry, replace=False, auxiliary=True)
        return payload
    except ModSourceError as error:
        context.skinning_manifest = {}
        return _structured_payload(
            health=_failure_health(context),
            error=str(error), source=context.source)
    except Exception:
        context.skinning_manifest = {}
        traceback.print_exc()
        health = _failure_health(context)
        return _structured_payload(
            health=health,
            error="Unexpected backend error. See the application log for details.",
            source=context.source)
