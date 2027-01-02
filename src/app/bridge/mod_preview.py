"""Mod preview orchestration behind the JavaScript bridge facade."""

import os
import hashlib
import traceback
import threading

import webview

from core.geometry.buffers import BufferStore
from core.geometry.mesh_builder import GeometryBlob
from core.geometry.skinning import (
    SkinningPreviewError, decode_skinning,
    skinning_source_descriptor, read_blend_remap_tables,
)
from core.realpath_cache import with_realpath_scope
from core.resource_paths import safe_resource_path
from core.textures import encode_texture_file
from core.mod_discovery import discover_ini_paths
from core.mod_source import ModSourceError, mod_source_for_path
from core.ini.health import analyze_mod, failed_diagnostics
from app.mods.analysis import analyze_mod_inis, build_mod_ini_snapshot
from app.assets.animations import AnimationSessions
from app.mods.texture_save.service import save_texture_color
from core.textures.profiles import texture_profile_for
from core.games.registry import asset_types

from app.assets import folders as asset_folders
from app.assets.rig import resolve_game_rig, rest_joint_frame, unmapped_joint_fallback
from app.mods import loader as mod_loader
from app.bridge import mesh_edit
from app.mods import metadata
from app.mods.importer import ModImportError, plan_import
from app.runtime import server
from app.session import edit as edit_session


class ModPreview:
    def __init__(self, access):
        self._access = access
        self._animations = AnimationSessions()
        self._active_mesh_keys = {}
        self._skinning_manifests = {}
        self._materials = {}
        self._current_model_folder = None
        self._last_weight_blob_bytes = 0
        self._model_generation = 0
        self._pending_skinning_geometry_urls = set()
        self._model_state_lock = threading.RLock()

    @staticmethod
    def _active_texture_source(folder_path, validate=False):
        publication = server.active_texture_publication(folder_path)
        if publication is None:
            return None
        if not validate:
            return publication.register

        def register(path, role=None):
            return publication.register(path, role, validate=True)

        return register

    @staticmethod
    def _active_menu_image_source(folder_path):
        publication = server.active_texture_publication(folder_path)
        return publication.register_menu_image if publication else None

    def authoritative_context(self, folder_path, disabled_ini=False, *,
                              defer_assets=False, is_current=None):
        """Capture selected INIs unless a pending Fill was cancelled before selection."""
        folder_path = self._access.mod_folder(folder_path)
        with edit_session.serialized():
            if is_current is not None and not is_current():
                return None
            session_source = edit_session.source_for(folder_path)
            source = session_source or mod_source_for_path(folder_path)
            ini_paths = edit_session.document_paths(folder_path)
            discovered_docs = {}
            if not ini_paths and session_source is None:
                discovery_kwargs = {"disabled": disabled_ini,
                                    "documents": discovered_docs}
                if getattr(source, "virtual", False):
                    discovery_kwargs["source"] = source
                ini_paths = discover_ini_paths(folder_path, **discovery_kwargs)
            edit_session.load_documents(
                folder_path, ini_paths, source=source, documents=discovered_docs)
            pending_new_sections = edit_session.new_sections_for(folder_path)
            documents = edit_session.documents_for(folder_path)
            token = edit_session.snapshot_token(folder_path)
            coverage_epoch = edit_session.component_coverage_epoch(folder_path)
            overrides = edit_session.ib_overrides_for(folder_path)
            staged_names = edit_session.staged_present_names(folder_path)
        saved_metadata = (metadata.load(folder_path, source=source)
                          if getattr(source, "virtual", False)
                          else metadata.load(folder_path))
        if (getattr(source, "virtual", False)
                and staged_names is not None):
            if staged_names:
                saved_metadata["present_names"] = staged_names
            else:
                saved_metadata.pop("present_names", None)
        snapshot = build_mod_ini_snapshot(
            ini_paths, folder_path, documents,
            source=source, require_documents=True)
        context = mod_loader.ModLoadContext(
            folder_path, metadata=saved_metadata, ini=snapshot,
            snapshot_token=token, buffer_overrides=overrides, coverage_epoch=coverage_epoch)
        context.materials = self._materials.get(folder_path, context.materials)
        if defer_assets:
            context.asset_folder_loader = self._load_asset_folders
        else:
            context.asset_folders = self._load_asset_folders()
        return folder_path, pending_new_sections, context

    @staticmethod
    def _load_asset_folders():
        try:
            return asset_folders.load_registry()
        except asset_folders.AssetFolderError:
            # Optional asset configuration must not make an otherwise valid
            # mod unloadable; the asset UI reports the config error directly.
            return []

    @staticmethod
    def _semantic_read_error():
        traceback.print_exc()
        return {"error": "Unexpected backend error. See the application log for details."}

    def clear_loaded_model(self):
        """Release private state for the model currently shown in the scene."""
        edit_session.clear_component_coverage()
        with self._model_state_lock:
            self._model_generation += 1
            pending = self._pending_skinning_geometry_urls
            self._pending_skinning_geometry_urls = set()
            self._current_model_folder = None
            self._active_mesh_keys.clear()
            self._skinning_manifests.clear()
            self._materials.clear()
            self._last_weight_blob_bytes = 0
        for url in pending:
            server.release_geometry(url)
        self._animations.clear()

    @staticmethod
    def _stale_skinning_preview():
        return {
            "status": "stale",
            "format_version": 1,
            "saved_bones": [],
            "meshes": {},
        }

    def _skinning_request_is_current(self, generation):
        with self._model_state_lock:
            return generation == self._model_generation

    def _publish_skinning_geometry(self, blob, generation):
        """Publish one Weight blob only while its model session is current."""
        url = server.publish_geometry(blob, replace=False)
        with self._model_state_lock:
            current = generation == self._model_generation
            if current:
                self._pending_skinning_geometry_urls.add(url)
                self._last_weight_blob_bytes = len(blob)
        if not current:
            server.release_geometry(url)
            return None
        return url

    def import_mod(self, folder_path, disabled_ini=False):
        """Consolidate an authorized folder into one atomic in-memory session."""
        try:
            folder_path, _pending, context = self.authoritative_context(
                folder_path, disabled_ini=disabled_ini, defer_assets=True)
            if edit_session.import_summary_for(folder_path) is not None:
                return self.load_mod(folder_path, disabled_ini)
            plan = plan_import(context)
            with edit_session.transaction(folder_path, plan.documents) as edit:
                for path, candidate in plan.documents.items():
                    edit.replace_document(path, candidate)
                edit.stage_import(plan.buffers, plan.summary)
                result = self.load_mod(folder_path, disabled_ini)
                if result.get("error"):
                    raise ModImportError(result["error"])
            return result
        except (ValueError, ModSourceError, OSError) as error:
            return {"error": str(error)}

    @edit_session.serialized()
    def remove_ini(self, folder_path, ini_name):
        """Exclude one loaded INI from this mod's viewer state."""
        try:
            folder_path = self._access.mod_folder(folder_path)
            key, _document = edit_session.document(folder_path, ini_name)
            if edit_session.source_for(folder_path).read_only:
                return {"error": "Viewer metadata cannot be saved for compressed mods."}
            result = metadata.save_removed_ini(folder_path, key)
            if result.get("saved"):
                edit_session.invalidate_diagnostics(folder_path)
            return result
        except (KeyError, ValueError, ModSourceError, OSError) as error:
            return {"error": str(error)}

    @with_realpath_scope
    def load_mod(self, folder_path, disabled_ini=False):
        self.clear_loaded_model()
        try:
            folder_path, pending_new_sections, context = \
                self.authoritative_context(
                    folder_path, disabled_ini=disabled_ini, defer_assets=True)
        except ModSourceError as error:
            return {"error": str(error)}
        geometry = GeometryBlob()
        context_source = getattr(context, "source", None)
        if getattr(context_source, "virtual", False):
            publication = server.begin_texture_publication(
                folder_path, source=context_source)
        else:
            publication = server.begin_texture_publication(folder_path)
        loaded = False
        try:
            result = mod_loader.load_mod(
                context=context,
                pending_new_sections=pending_new_sections, geometry=geometry,
                texture_source=publication.register,
                menu_image_source=publication.register_menu_image, hydrate_saved_textures=True)
            if (disabled_ini and isinstance(result, dict)
                    and not context.ini_paths
                    and result.get("error") ==
                    "No active .ini files found in this folder."):
                result["error"] = "No disabled .ini files found in this folder."
            if not isinstance(result, dict) or result.get("error"):
                return result

            if context.texture_rules is not None:
                edit_session.cache_texture_rules(
                    folder_path, context.snapshot_token, context.ini_paths,
                    context.texture_rules)
            if context.component_overrides is not None:
                edit_session.cache_component_overrides(
                    folder_path, context.snapshot_token, context.ini_paths,
                    context.component_overrides, epoch=context.coverage_epoch,
                    draw_diagnostics=context.draw_diagnostics)
            saved_metadata = context.metadata
            import_summary = edit_session.import_summary_for(folder_path)
            if import_summary is not None:
                result.setdefault("metadata", {})["import"] = import_summary
            result.setdefault("metadata", {})["mesh_names"] = \
                metadata.hydrate_mesh_names(result, saved_metadata)
            result["metadata"]["mesh_color_adjustments"] = \
                metadata.hydrate_mesh_color_adjustments(result, saved_metadata)
            rig_metadata = metadata.rig_pose_presets(data=saved_metadata)
            humanoid_rig = metadata.humanoid_control_rig(data=saved_metadata)
            if humanoid_rig is not None:
                rig_metadata["humanoid_control_rig"] = humanoid_rig
            result["metadata"]["rig"] = rig_metadata
            game_metadata = result.get("metadata", {}).get("game", {})
            publication.set_game_profile(game_metadata.get("id"))
            controls = result.setdefault("controls", {})
            metadata.hydrate_present(folder_path, controls.get("present"),
                                     saved_metadata)
            server.publish_payload_geometry(result, geometry)
            with self._model_state_lock:
                publication.commit()
                self._active_mesh_keys[folder_path] = set(result.get("meshes", {}))
                self._materials[folder_path] = getattr(context, "materials", mod_loader.MaterialSession())
                self._skinning_manifests[folder_path] = dict(
                    getattr(context, "skinning_manifest", {}) or {})
                self._current_model_folder = folder_path
            loaded = True
            return result
        except ModSourceError as error:
            return {"error": str(error)}
        finally:
            if not loaded:
                publication.discard()
                self._active_mesh_keys.pop(folder_path, None)
                self._skinning_manifests.pop(folder_path, None)
                self._materials.pop(folder_path, None)

    def get_present_state(self, folder_path):
        """Return staged PRESENT state without loading geometry or textures."""
        try:
            folder_path, _pending, context = \
                self.authoritative_context(folder_path)
            present = mod_loader.load_present_state(context)
            metadata.hydrate_present(folder_path, present, context.metadata)
            return {"present": present}
        except Exception:
            return self._semantic_read_error()

    def apply_component_mesh_changes(self, folder_path, request):
        """Validate and stage one viewer component's mesh changes."""
        try:
            folder_path, _pending, context = \
                self.authoritative_context(folder_path)
            return mesh_edit.apply_component_mesh_changes(
                context, request)
        except Exception:
            return self._semantic_read_error()

    def get_control_state(self, folder_path):
        """Return staged control semantics without rebuilding the model."""
        try:
            folder_path, pending, context = \
                self.authoritative_context(folder_path)
            result = mod_loader.load_control_state(
                context, pending,
                active_mesh_keys=self._active_mesh_keys.get(folder_path),
                menu_image_source=self._active_menu_image_source(folder_path))
            metadata.hydrate_present(
                folder_path, result["controls"]["present"], context.metadata)
            return result
        except Exception:
            return self._semantic_read_error()

    def get_mesh_semantics(self, folder_path, transient_kinds=None):
        """Return staged draw visibility semantics without rebuilding meshes."""
        try:
            folder_path, _pending, context = \
                self.authoritative_context(folder_path)
            return mod_loader.load_mesh_semantics(
                context, self._active_mesh_keys.get(folder_path), transient_kinds)
        except Exception:
            return self._semantic_read_error()

    def get_semantic_state(self, folder_path, transient_kinds=None):
        """Return mesh and control semantics from one analysis pass."""
        try:
            folder_path, pending, context = \
                self.authoritative_context(folder_path)
            result = mod_loader.load_semantic_state(
                context, pending,
                active_mesh_keys=self._active_mesh_keys.get(folder_path),
                menu_image_source=self._active_menu_image_source(folder_path),
                transient_kinds=transient_kinds)
            metadata.hydrate_present(
                folder_path, result["controls"]["present"], context.metadata)
            return result
        except Exception:
            return self._semantic_read_error()

    def save_texture_color(
            self, folder_path, tex_key, targets, texture_usage,
            progress_callback=None):
        """Save all captured Color changes that target one physical DDS."""
        try:
            folder_path, _pending, context = \
                self.authoritative_context(folder_path)
            save_kwargs = {} if progress_callback is None else {
                "progress_callback": progress_callback,
            }
            result = save_texture_color(
                context, self._active_mesh_keys.get(folder_path),
                tex_key, targets, texture_usage, **save_kwargs)
            return result
        except Exception:
            return self._semantic_read_error()

    @staticmethod
    def _skinning_source_descriptor(draw_or_source):
        source = getattr(draw_or_source, "skinning_source", draw_or_source)
        return skinning_source_descriptor(source)

    @staticmethod
    def _skin_entry(decoded, draw_or_source, offset):
        source = getattr(draw_or_source, "skinning_source", draw_or_source)
        indices_length = len(decoded.indices)
        blob = decoded.indices + decoded.weights
        return ({
            "status": "ok",
            "vertex_count": decoded.vertex_count,
            "influence_count": decoded.influence_count,
            "bone_ids": list(decoded.bone_ids),
            "encoding": source.encoding,
            "source": ModPreview._skinning_source_descriptor(source),
            "data": {
                "indices": {
                    "offset": offset,
                    "length": indices_length,
                    "type": "u32",
                },
                "weights": {
                    "offset": offset + indices_length,
                    "length": len(decoded.weights),
                    "type": "f32",
                },
            },
            "diagnostics": dict(decoded.diagnostics),
            "weight_stats": {
                str(bone_id): dict(stats)
                for bone_id, stats in getattr(decoded, "bone_stats", {}).items()
            },
        }, blob)

    def get_model_skinning_preview(self, folder_path):
        """Decode all active skin streams for the currently loaded model."""
        with self._model_state_lock:
            request_generation = self._model_generation
        try:
            folder_path, _pending, context = \
                self.authoritative_context(folder_path)
            saved_bones = metadata.weight_selected_bones(
                data=context.metadata)
            active_mesh_keys = self._active_mesh_keys.get(folder_path)
            manifest = self._skinning_manifests.get(folder_path)
            if manifest is None:
                return {
                    "status": "error",
                    "format_version": 1,
                    "code": "model_not_loaded",
                    "saved_bones": saved_bones,
                    "meshes": {},
                    "error": "Load the model before requesting skin weights.",
                }
            saved_bones = self._migrate_merged_weight_selection(saved_bones, manifest)
            requested = set(active_mesh_keys) if active_mesh_keys is not None else set(manifest)
            selected_items = {key: manifest[key] for key in requested if key in manifest}
            missing = sorted(requested - manifest.keys())
            meshes = {}
            game_rigs = {}
            rig_cache = {}
            joint_frames = {}
            enabled_roots = {os.path.normcase(item["path"]) for item in
                             [item for asset_type in asset_types()
                              for item in asset_folders.enabled_entries_for_type(
                                  context.asset_folders, asset_type)]}
            pieces = []
            offset = 0
            buffers = BufferStore(
                source=getattr(context, "source", None),
                overrides=edit_session.ib_overrides_for(folder_path))
            for mesh_key in sorted(selected_items):
                if not self._skinning_request_is_current(request_generation):
                    return self._stale_skinning_preview()
                selected = selected_items[mesh_key]
                try:
                    decoded = self._decode_skinning_manifest_entry(
                        selected, context.mod_dir, buffers,
                        source=getattr(context, "source", None))
                    entry, blob = self._skin_entry(decoded, selected.skinning_source, offset)
                    skin_file = selected.skinning_source.file
                    digest_key = ("blend", skin_file)
                    if selected.asset_binding is not None and digest_key not in rig_cache:
                        skin_path = (context.source.resolve_resource(skin_file)
                                     if context.source is not None else
                                     safe_resource_path(context.mod_dir, skin_file))
                        rig_cache[digest_key] = hashlib.sha256(buffers.raw(skin_path)).hexdigest()
                    game_rig = resolve_game_rig(
                        selected.asset_binding, selected.skinning_source,
                        decoded.bone_ids, enabled_roots, rig_cache,
                        blend_sha256=rig_cache.get(digest_key), decoded=decoded,
                        merged_layout=selected.merged_layout, positions=selected.positions,
                        morph_signature=selected.morph_signature, morph_topology=selected.morph_topology)
                    if game_rig:
                        rig_id = game_rig["id"]
                        if rig_id not in game_rigs:
                            game_rigs[rig_id] = {
                                "id": rig_id, "version": game_rig["version"], "bones": game_rig["bones"],
                                "humanoid_controls": game_rig["humanoid_controls"],
                                **self._animations.catalog(
                                    selected.asset_binding.root, selected.asset_binding.asset, game_rig,
                                    lambda: self._model_generation == request_generation,
                                    selected.asset_binding.asset_type),
                            }
                        entry["game_rig_id"] = rig_id
                        entry["game_bone_map"] = game_rig["bone_map"]
                        if game_rig["unmapped_bone_ids"]:
                            # Used IDs the proven palette lacks follow a nearby joint, else the mesh's
                            # dominant mapped joint (unproven, so reported apart), instead of holding
                            # the bind pose.
                            entry["game_unmapped_bone_ids"] = game_rig["unmapped_bone_ids"]
                            if rig_id not in joint_frames:
                                joint_frames[rig_id] = rest_joint_frame(game_rig["bones"])
                            fallback = unmapped_joint_fallback(
                                game_rig["bone_map"], game_rig["unmapped_bone_ids"], entry["weight_stats"],
                                frame=joint_frames[rig_id], positions=selected.positions,
                                indices=decoded.indices, weights=decoded.weights,
                                influence_count=decoded.influence_count)
                            if fallback:
                                entry["game_bone_map"] = {**game_rig["bone_map"], **fallback}
                                entry["game_fallback_bone_ids"] = game_rig["unmapped_bone_ids"]
                        if game_rig["morph_binding"]:
                            entry["game_morph_binding"] = game_rig["morph_binding"]
                except SkinningPreviewError as error:
                    meshes[mesh_key] = {
                        "status": "error",
                        "code": error.code,
                        "error": error.message,
                    }
                    continue
                except Exception:
                    traceback.print_exc()
                    meshes[mesh_key] = {
                        "status": "error",
                        "code": "skinning_preview_failed",
                        "error": "Could not decode skin weights for this mesh.",
                    }
                    continue
                meshes[mesh_key] = entry
                pieces.append(blob)
                offset += len(blob)

            if not pieces:
                return {
                    "status": "error",
                    "format_version": 1,
                    "saved_bones": saved_bones,
                    "meshes": meshes,
                    "missing_meshes": missing,
                    "error": "No active mesh has usable skin weights.",
                }
            blob = b"".join(pieces)
            url = self._publish_skinning_geometry(blob, request_generation)
            if url is None:
                return self._stale_skinning_preview()
            return {
                "missing_meshes": missing,
                "status": "ok" if not missing and all(
                    entry.get("status") == "ok" for entry in meshes.values())
                    else "partial",
                "format_version": 1,
                "saved_bones": saved_bones,
                "data": {"url": url, "length": len(blob)},
                "meshes": meshes,
                "game_rigs": game_rigs,
            }
        except Exception:
            return self._semantic_read_error()

    def get_memory_diagnostics(self):
        """Return lightweight process-local resource retention metrics."""
        with self._model_state_lock:
            pending_weight_count = len(self._pending_skinning_geometry_urls)
            last_weight_bytes = self._last_weight_blob_bytes
        return {
            "geometry": server.geometry_stats(),
            "weight": {
                "pending_skinning_publication_count": pending_weight_count,
                "last_weight_blob_bytes": last_weight_bytes,
            },
            "dds": {
                "cached_folder_count": 0,
                "classification_entry_count": 0,
            },
        }

    def get_animation(self, token, clip_id):
        return self._animations.load(token, clip_id)

    def get_animation_props(self, token, clips=None, loaded=None):
        return self._animations.load_props(token, clips, loaded)

    @staticmethod
    def _migrate_merged_weight_selection(saved_bones, manifest):
        """Translate legacy offset IDs only for loaded, verified shared sources."""
        migrations, active_keys = {}, set()
        for entry in manifest.values():
            descriptor = skinning_source_descriptor(entry.skinning_source)
            if not descriptor:
                continue
            active_keys.add(descriptor["key"])
            legacy = descriptor.get("legacy_source_key")
            if legacy:
                migrations.setdefault(legacy, {})[descriptor["key"]] = descriptor
        result = []
        for record in saved_bones:
            old_key = record["source_key"]
            if old_key not in migrations or old_key in active_keys:
                result.append(record)
            for key, descriptor in migrations.get(old_key, {}).items():
                ids = [bone - descriptor["legacy_bone_id_offset"] for bone in record["bone_ids"]
                       if bone >= descriptor["legacy_bone_id_offset"]]
                if ids:
                    result.append({**record, "source_key": key, "bone_ids": ids})
        return metadata.weight_selected_bones(data={"weight": {"selected_bones": result}})

    @staticmethod
    def _decode_skinning_manifest_entry(entry, mod_dir, buffers, source=None):
        skin_source = entry.skinning_source
        resolve = source.resolve_resource if source is not None \
            else lambda value: safe_resource_path(mod_dir, value)
        exists = source.is_file if source is not None else os.path.exists
        source_path = resolve(skin_source.file)
        if not source_path or not exists(source_path):
            raise SkinningPreviewError(
                "skinning_not_available",
                "The skin-weight buffer could not be found.")
        remap_path = None
        if skin_source.vertex_vg_file:
            remap_path = resolve(skin_source.vertex_vg_file)
            if not remap_path or not exists(remap_path):
                raise SkinningPreviewError(
                    "skinning_remap_unavailable",
                    "The WWMI VertexVG remap buffer could not be found.")
        decoded = decode_skinning(
            skin_source, buffers.raw(source_path), entry.used_vertices,
            buffers.raw(remap_path) if remap_path else None,
            **read_blend_remap_tables(skin_source, resolve, exists, buffers))
        if decoded.vertex_count != entry.vertex_count:
            raise SkinningPreviewError(
                "skinning_preview_failed",
                "The retained skinning mapping is inconsistent.")
        if decoded.diagnostics["truncated_vertices"]:
            raise SkinningPreviewError(
                "skinning_buffer_truncated",
                "The skin-weight buffer is truncated.")
        if decoded.diagnostics["vertex_vg_truncated_vertices"]:
            raise SkinningPreviewError(
                "skinning_remap_truncated",
                "The WWMI VertexVG remap buffer is truncated.")
        return decoded

    def get_diagnostics(self, folder_path):
        """Return the read-only health scan for the current edit revision."""
        folder_path = self._access.mod_folder(folder_path)
        cached = edit_session.cached_diagnostics(folder_path)
        if cached is not None:
            return cached
        snapshot = edit_session.diagnostics_snapshot(folder_path)
        if snapshot is None or not snapshot[1]:
            source = snapshot[2] if snapshot else mod_source_for_path(folder_path)
            discovered_docs = {}
            ini_paths = discover_ini_paths(
                folder_path, source=source, documents=discovered_docs)
            snapshot = edit_session.diagnostics_snapshot(
                folder_path, discovered=(ini_paths, source, discovered_docs))
        while snapshot is not None:
            token, ini_paths, source, documents = snapshot
            draw_diagnostics = edit_session.cached_draw_diagnostics(folder_path, token, ini_paths)
            if draw_diagnostics is None:
                try:
                    draw_diagnostics = analyze_mod_inis(
                        ini_paths, folder_path, documents=documents,
                        source=source).draw_diagnostics
                except Exception:
                    # Geometry findings are optional; the text checks still run.
                    traceback.print_exc()
                    draw_diagnostics = None
            try:
                report = analyze_mod(
                    folder_path, ini_paths=ini_paths, overrides={},
                    documents=documents, source=source, draw_diagnostics=draw_diagnostics)
            except Exception:
                report = failed_diagnostics()
            accepted = edit_session.cache_diagnostics(folder_path, report, token)
            if accepted is not None:
                return accepted
            snapshot = edit_session.diagnostics_snapshot(folder_path)
        return failed_diagnostics()

    def save_mesh_names(self, folder_path, names):
        return metadata.save_mesh_names(self._access.mod_folder(folder_path), names)

    def save_mesh_textures(self, folder_path, textures):
        folder_path = self._access.mod_folder(folder_path)
        result = metadata.save_textures(folder_path, textures)
        edit_session.invalidate_diagnostics(folder_path)
        return result

    def save_mesh_color_adjustment(self, folder_path, mesh_key, adjustment):
        folder_path = self._access.mod_folder(folder_path)
        return metadata.save_mesh_color_adjustment(
            folder_path, mesh_key, adjustment)

    def save_weight_selection(self, folder_path, bones):
        folder_path = self._access.mod_folder(folder_path)
        return metadata.save_weight_selected_bones(folder_path, bones)

    def save_rig_pose_preset(self, folder_path, preset):
        folder_path = self._access.mod_folder(folder_path)
        return metadata.save_rig_pose_preset(folder_path, preset)

    def rename_rig_pose_preset(self, folder_path, preset_id, name):
        folder_path = self._access.mod_folder(folder_path)
        return metadata.rename_rig_pose_preset(folder_path, preset_id, name)

    def delete_rig_pose_preset(self, folder_path, preset_id):
        folder_path = self._access.mod_folder(folder_path)
        return metadata.delete_rig_pose_preset(folder_path, preset_id)

    def save_humanoid_control_rig(self, folder_path, control_rig):
        folder_path = self._access.mod_folder(folder_path)
        return metadata.save_humanoid_control_rig(folder_path, control_rig)

    def clear_humanoid_control_rig(self, folder_path):
        folder_path = self._access.mod_folder(folder_path)
        return metadata.clear_humanoid_control_rig(folder_path)

    def save_component_material_kind(self, folder_path, source, component,
                                     material_kind):
        folder_path = self._access.mod_folder(folder_path)
        result = metadata.save_component_material_kind(
            folder_path, source, component, material_kind)
        edit_session.invalidate_diagnostics(folder_path)
        return result

    def pick_texture_file(self, window, folder_path, texture_role=None):
        """Pick a mod texture using the facade-owned native window."""
        folder_path = self._access.mod_folder(folder_path)
        if texture_role not in (None, "normal_map", "light_map", "material_map"):
            return {"error": "Unknown texture role."}
        result = window.create_file_dialog(
            webview.FileDialog.OPEN, directory=folder_path,
            file_types=("Textures (*.dds;*.png;*.jpg;*.jpeg)",))
        if not result:
            return None
        with self._model_state_lock:
            publication = server.active_texture_publication(folder_path)
            session = self._materials.get(folder_path)
            generation = self._model_generation
            model_folder = self._current_model_folder
        texture_source = (lambda path, role=None: publication.register(path, role, validate=True)
                          ) if publication else None
        profile = texture_profile_for(
            publication.game_profile if publication else None)
        transport_role = profile.transport_role(texture_role)
        encoded = encode_texture_file(
            folder_path, result[0], transport_role,
            texture_source=texture_source)
        if publication and encoded and encoded.get("uri") and encoded.get("tex_key"):
            with self._model_state_lock:
                if (self._current_model_folder != model_folder or generation != self._model_generation
                        or self._materials.get(folder_path) is not session
                        or server.active_texture_publication(folder_path) is not publication):
                    return None
                if session is not None:
                    session.published.add(encoded["tex_key"])
        return encoded
