"""Indexed Asset preview and session-only fill orchestration."""

import os
import traceback
import uuid
from threading import RLock

import webview

from core.geometry.mesh_builder import GeometryBlob
from core.realpath_cache import with_realpath_scope

from app.assets import folders as asset_folders, material_evidence
from app.assets import index as asset_index
from app.assets import loader as asset_loader
from app.assets import paths as asset_paths
from app.assets import texture_assignments
from app.assets import sections as asset_sections
from app.assets.animations import AnimationSessions
from app.assets.skinning import attachment_skinning, decode_captured_skinning
from app.assets.rig import game_attachment, resolve_game_rig
from app.assets.resolver import AssetComponentBinding
from app.assets.composition import plan_missing_asset_parts
from app.assets.enrichment import fill_replacement_draws
from app.assets.loader.models import build_asset_fill_payload
from app.mods.analysis import analyze_mod_inis
from app.mods.loader import texture_rules
from app.runtime import server
from app.session import edit as edit_session
from app.settings import config
from core.geometry.texture_bindings import (
    TextureRegistry, apply_draw_texture_bindings)
from core.textures import split_texture_key
from core.games.registry import game_for_asset_type
from core.textures.profiles import texture_profile_for


_LOAD_ERRORS = (PermissionError, asset_folders.AssetFolderError,
                asset_index.AssetIndexError, asset_loader.AssetLoadError)


class AssetPreview:
    def __init__(self, access):
        self._access = access
        self._asset_fill_sessions = {}
        self._fill_requests = {}
        self._fill_epoch = 0
        self._preview_lock = RLock()
        self._preview_generation = 0
        self._texture_session = None
        self._weight_session = None
        self._weight_geometry_urls = set()
        self._animations = AnimationSessions()

    def clear_preview(self):
        with self._preview_lock:
            self._preview_generation += 1
            self._texture_session = None
            self._weight_session = None
            urls = self._weight_geometry_urls
            self._weight_geometry_urls = set()
            generation = self._preview_generation
        for url in urls:
            server.release_geometry(url)
        self._animations.clear()
        return generation

    def clear_fill(self, folder_path=None):
        """Release session-only Asset-fill resources before a model change."""
        with self._preview_lock:
            self._fill_epoch += 1
            if folder_path is None:
                self._fill_requests.clear()
                removed = list(self._asset_fill_sessions.values())
                self._asset_fill_sessions.clear()
            else:
                key = os.path.normcase(os.path.abspath(folder_path))
                self._fill_requests.pop(key, None)
                removed = [self._asset_fill_sessions.pop(key, None)]
        for state in removed:
            if state is not None:
                self._release_fill(state)

    @staticmethod
    def _release_fill(state):
        server.release_texture_publication(state.get("publication"))
        server.release_geometry(state.get("geometry_url"))
        weights = state.get("weights")
        if weights:
            for url in weights["urls"]:
                server.release_geometry(url)
            weights["animations"].clear()

    def _asset_selection(self, folder_path):
        requested = self._access.asset_folder(folder_path)
        entries = asset_folders.load_registry()
        roots = [entry for entry in entries
                 if asset_folders.is_within(requested, entry["path"])]
        if not roots:
            raise PermissionError(
                "This folder is not inside a registered Asset Folder.")
        entry = max(roots, key=lambda item: len(item["path"]))
        relative = asset_paths.relative_asset_path(entry["path"], requested)
        if not relative or relative == ".":
            raise asset_loader.AssetLoadError(
                "Select an indexed Asset folder, not the Asset Folder root.")
        asset_dir = asset_paths.safe_asset_dir(entry["path"], relative)
        if not asset_dir:
            raise asset_loader.AssetLoadError(
                "The selected Asset folder is missing or escapes its registered root.")
        index = asset_index.load_index(entry["type"], entry["path"])
        if index is None:
            raise asset_loader.AssetLoadError(
                "Asset index is missing. Rebuild the registered Asset Folder first.")
        record = asset_index.find_asset_by_path(index, relative)
        if record is None:
            raise asset_loader.AssetLoadError(
                "The selected folder is a category or is not present in the Asset index.")
        return requested, entry, index, record

    @with_realpath_scope
    def load_asset(self, folder_path):
        """Load one exact indexed Asset without creating or editing an INI."""
        generation = self.clear_preview()
        self.clear_fill()
        try:
            selected, entry, _index, record = self._asset_selection(folder_path)
            return self._load_selected(selected, entry["type"], entry["path"], record, generation)
        except _LOAD_ERRORS as error:
            return {"error": str(error)}
        except Exception:
            traceback.print_exc()
            return {"error": "Could not load Asset. See the application log for details."}

    def load_built_asset(self, asset_type, root, record, *, original_root=None):
        """Display an Asset the app built in a private folder, read-only.

        ``original_root`` is the registered Asset Folder whose extracted original supplies the clips of a
        built rig. There is no texture session: nothing in a built Asset is ever saved."""
        generation = self.clear_preview()
        self.clear_fill()
        try:
            selected = os.path.join(root, record["path"])
            payload = self._load_selected(selected, asset_type, root, record, generation,
                                          original_root=original_root, editable=False)
            payload["metadata"].update(source_kind="game_package", source_read_only=True)
            return payload
        except _LOAD_ERRORS as error:
            return {"error": str(error)}
        except Exception:
            traceback.print_exc()
            return {"error": "Could not load the package mod. See the application log for details."}

    def _load_selected(self, selected, asset_type, root, record, generation, *, original_root=None, editable=True):
        geometry = GeometryBlob()
        publication = server.begin_texture_publication(selected)
        try:
            revision = None
            if editable:
                try:
                    revision = texture_assignments.capture(root, record)
                except (ValueError, UnicodeError, OSError):
                    revision = None
            loaded = asset_loader.load_asset(
                asset_type, root, record, geometry=geometry,
                texture_source=publication.register)
            payload = loaded.payload
            with self._preview_lock:
                if generation != self._preview_generation:
                    raise asset_loader.AssetLoadError("The Asset preview is no longer active.")
                server.publish_payload_geometry(payload, geometry)
                publication.commit()
                parts = getattr(loaded, "parts", ())
                weight_token = uuid.uuid4().hex
                self._weight_session = dict(token=weight_token, folder=selected, root=root,
                    asset=record["path"], parts=tuple(parts), generation=generation, mesh_prefix="",
                    urls=self._weight_geometry_urls, animations=self._animations, original_root=original_root)
                if parts:
                    payload["metadata"]["asset"]["rig_session"] = weight_token
                if parts and revision is not None:
                    token = uuid.uuid4().hex
                    self._texture_session = dict(
                        folder=selected, token=token, revision=revision,
                        parts={p.key: p for p in parts},
                        sections=asset_sections.capture(root, record, parts),
                        textures={t.key: t.path for p in parts for t in (
                            *p.texture_candidates, *p.textures.values())})
                    payload["metadata"]["asset"]["texture_session"] = token
                    payload["metadata"]["asset"]["sections"] = {
                        source: {"parts": [p.key for p in parts if
                                 asset_paths.relative_asset_path(section["directory"],
                                     os.path.join(root, p.metadata_path)) is not None]}
                        for source, section in self._texture_session["sections"].items()}
            return payload
        except Exception:
            publication.discard()
            raise

    def install_direct_rig(self, generation, rig_data):
        """Bind session-neutral native skin rows to this preview only, including late catalogs."""
        with self._preview_lock:
            if generation != self._preview_generation:
                raise ValueError("The package preview is no longer active.")
            if not rig_data["parts"]:
                return None, []
            session = self._weight_session
            if not session or "direct" not in session:
                session = dict(token=uuid.uuid4().hex, generation=generation, urls=self._weight_geometry_urls)
                self._weight_session = session
            session["direct"] = rig_data
            return session["token"], list(rig_data["parts"])

    def _direct_skinning(self, session, is_current, metadata_only):
        from app.bridge.mod_preview import ModPreview

        direct = session["direct"]
        meshes, rigs, pieces, offset = {}, {}, [], 0
        for key, part in direct["parts"].items():
            if not is_current():
                raise ValueError("The package preview is no longer active.")
            entry = {}
            if not metadata_only:
                entry, data = ModPreview._skin_entry(part["decoded"], part["source"], offset)
                pieces.append(data)
                offset += len(data)
            entry.update(game_rig_id=part["rig_id"], game_bone_map=part["bone_map"])
            if "morph" in part:
                entry["game_morph_binding"] = part["morph"]
            meshes[key] = entry
        for identifier, rig in direct["rigs"].items():
            catalog = self._animations.direct_catalog(
                rig, is_current, direct["libraries"].get(identifier),
                direct["physics"].get(identifier, {}), direct["morphs"].get(identifier), direct["asset_type"])
            rigs[identifier] = dict(id=identifier, version=rig["version"], bones=rig["bones"],
                                    humanoid_controls=rig["humanoid_controls"], animation_source="asset", **catalog)
        if metadata_only:
            if not is_current():
                raise ValueError("The package preview is no longer active.")
            return {"status": "ok", "meshes": meshes, "game_rigs": rigs}
        return self._publish_skinning(session, is_current, meshes, rigs, pieces)

    def _publish_skinning(self, session, is_current, meshes, rigs, pieces):
        if not pieces:
            return {"status": "ok", "meshes": {}, "saved_bones": [], "game_rigs": {}}
        blob = b"".join(pieces)
        with self._preview_lock:
            if not is_current():
                raise ValueError("The preview is no longer active.")
            url = server.publish_geometry(blob, replace=False)
            session["urls"].add(url)
        return {"status": "ok", "format_version": 1, "meshes": meshes, "game_rigs": rigs,
                "saved_bones": [], "data": {"url": url, "length": len(blob)}}

    def get_skinning_preview(self, token, *, metadata_only=False):
        from app.bridge.mod_preview import ModPreview

        try:
            with self._preview_lock:
                session = self._weight_session
                fill = None
                if not session or token != session["token"]:
                    fill = next((state for state in self._asset_fill_sessions.values()
                                 if state["weights"]["token"] == token), None)
                    if fill is None:
                        raise ValueError("The Asset preview is no longer active.")
                    session = fill["weights"]
            def is_current():
                if fill is not None:
                    return self._asset_fill_sessions.get(session["folder_key"]) is fill
                return self._weight_session is session and self._preview_generation == session["generation"]
            if "direct" in session:
                return self._direct_skinning(session, is_current, metadata_only)
            meshes, rigs, cache, dumps, pieces, offset = {}, {}, {}, {}, [], 0
            for part in session["parts"]:
                manifest = part.skinning or part.attachment
                if not manifest:
                    continue
                if not is_current():
                    raise ValueError("The Asset preview is no longer active.")
                binding = AssetComponentBinding(status="exact", range_status="exact", asset_type=part.asset_type,
                    root=session["root"], asset=session["asset"], metadata=part.metadata_path,
                    geometry_hash=part.geometry_hash, component_ordinal=part.component_ordinal,
                    first_index=part.first_index, index_count=part.index_count,
                    metadata_entry=part.metadata_entry)
                roots = {os.path.normcase(session["root"])}
                if part.skinning:
                    source, decoded = decode_captured_skinning(session["root"], part.skinning, dumps)
                else:
                    # Weights exist only for a weightless part its own proven attachment admits.
                    attachment = game_attachment(binding, roots, cache)
                    if attachment is None:
                        continue
                    source, decoded = attachment_skinning(part.attachment, attachment)
                rig = resolve_game_rig(binding, source, decoded.bone_ids, roots, cache, captured_palette=True)
                if not part.skinning and not rig:
                    continue
                entry, data = ModPreview._skin_entry(decoded, source, offset)
                if rig:
                    if rig["id"] not in rigs:
                        rigs[rig["id"]] = {"id": rig["id"], "version": rig["version"], "bones": rig["bones"],
                            "humanoid_controls": rig["humanoid_controls"],
                            "animation_source": "asset",
                            **session["animations"].catalog(
                                session["root"], session["asset"], rig, is_current, part.asset_type,
                                original_root=session.get("original_root"))}
                    entry.update(game_rig_id=rig["id"], game_bone_map=rig["bone_map"])
                    if rig["unmapped_bone_ids"]:
                        entry["game_unmapped_bone_ids"] = rig["unmapped_bone_ids"]
                    if rig["morph_binding"]:
                        entry["game_morph_binding"] = {**rig["morph_binding"], "vertices": list(manifest.vertices)}
                meshes[session["mesh_prefix"] + part.key] = entry
                pieces.append(data)
                offset += len(data)
            return self._publish_skinning(session, is_current, meshes, rigs, pieces)
        except (OSError, ValueError, TypeError, KeyError) as error:
            return {"status": "error", "error": str(error), "meshes": {}}

    def _animation_owner(self, token):
        with self._preview_lock:
            owners = [state["weights"]["animations"] for state in self._asset_fill_sessions.values()]
        return next((owner for owner in owners if token in owner), self._animations)

    def get_animation(self, token, clip_id):
        return self._animation_owner(token).load(token, clip_id)

    def get_animation_props(self, token, clips=None, loaded=None):
        return self._animation_owner(token).load_props(token, clips, loaded)

    def pick_asset_texture_file(self, window, folder_path, texture_role=None):
        """Register a chosen Asset texture using the facade-owned window."""
        try:
            selected, entry, _index, _record = self._asset_selection(folder_path)
            if texture_role not in (
                    None, "normal_map", "light_map", "material_map", "emission_map"):
                return {"error": "Unknown texture role."}
            with self._preview_lock:
                session = self._texture_session
                if not session or session["folder"] != selected:
                    return {"error": "The Asset preview is no longer active."}
            result = window.create_file_dialog(
                webview.FileDialog.OPEN, directory=selected,
                file_types=("Textures (*.dds;*.png;*.jpg;*.jpeg)",))
            if not result:
                return None
            chosen = asset_folders.normalize_path(result[0])
            relative = asset_paths.relative_asset_path(selected, chosen)
            safe = asset_paths.safe_asset_path(selected, relative)
            if not safe:
                return {"error": "Choose a texture inside the open Asset folder."}
            publication = server.active_texture_publication(selected)
            if publication is None:
                return {"error": "The Asset preview is no longer active."}
            role = texture_role or "diffuse"
            role = texture_profile_for(game_for_asset_type(entry["type"])).transport_role(role)
            from app.assets.loader.models import make_texture
            texture = make_texture(
                entry["path"], safe, role,
                texture_source=lambda path, role: publication.register(path, role, validate=True), source="session")
            if not texture:
                return {"error": "The selected texture could not be published."}
            with self._preview_lock:
                if self._texture_session is not session:
                    return {"error": "The Asset preview is no longer active."}
                session["textures"][texture.key] = safe
            return {"tex_key": texture.key, "uri": texture.uri,
                    "file": relative, "role": role}
        except (PermissionError, asset_folders.AssetFolderError,
                asset_index.AssetIndexError, asset_loader.AssetLoadError) as error:
            return {"error": str(error)}

    @config.transaction()
    def export_asset_textures(self, folder_path, token, textures, removed_sections=None):
        """Save roles and disable sections authorized by the active Asset preview."""
        try:
            selected, entry, _index, record = self._asset_selection(folder_path)
            with self._preview_lock:
                session = self._texture_session
                if not session or session["folder"] != selected or session["token"] != token:
                    raise ValueError("The Asset preview is no longer active. Reopen the Asset before exporting.")
                removed_sections = [] if removed_sections is None else removed_sections
                if (not isinstance(removed_sections, list)
                        or any(not isinstance(source, str) or source not in session["sections"]
                               for source in removed_sections)):
                    raise ValueError("Invalid Asset section removal.")
                if (not isinstance(textures, dict) or (not textures and not removed_sections)
                        or not set(textures) <= set(session["parts"])):
                    raise ValueError("Asset parts changed. Reopen the Asset before exporting.")
                if texture_assignments.capture(entry["path"], record) != session["revision"]:
                    raise ValueError("Asset metadata changed. Reopen the Asset before exporting.")
                directories = [session["sections"][source]["directory"] for source in removed_sections]
                removed_parts = {key for key, part in session["parts"].items()
                                 if any(asset_paths.relative_asset_path(directory,
                                     os.path.join(entry["path"], part.metadata_path)) is not None
                                        for directory in directories)}
                assignments = {}
                for part, roles in textures.items():
                    if part in removed_parts:
                        continue
                    if not isinstance(roles, dict) or not roles or not set(roles) <= set(texture_assignments.ROLES):
                        raise ValueError("Invalid Asset texture roles.")
                    resolved = {}
                    for role, key in roles.items():
                        if key is None:
                            resolved[role] = None
                            continue
                        if not isinstance(key, str) or split_texture_key(key)[0] != role:
                            raise ValueError("Invalid Asset texture identity.")
                        path = session["textures"].get(key)
                        relative = asset_paths.relative_asset_path(selected, path)
                        if not relative or not asset_paths.safe_asset_path(selected, relative):
                            raise ValueError("Choose an available texture inside the open Asset folder.")
                        if any(asset_paths.relative_asset_path(directory, path) is not None
                               for directory in directories):
                            raise ValueError("A selected texture belongs to a removed Asset section.")
                        resolved[role] = relative
                    assignments[part] = resolved
                if assignments:
                    session["revision"] = texture_assignments.save(
                        entry["path"], record, session["parts"], assignments, session["revision"])
                removed, failed = [], []
                # Parents first: a legacy root section may own nested sections.
                for source in sorted(set(removed_sections), key=lambda value: (len(value), value)):
                    if source in removed:
                        continue
                    section = session["sections"][source]
                    try:
                        rebuilt = asset_sections.remove(
                            entry["type"], entry["path"], record, section, session["revision"])
                        covered = [name for name, value in session["sections"].items()
                                   if asset_paths.relative_asset_path(section["directory"], value["directory"]) is not None]
                        removed.extend(covered)
                        for name in covered:
                            del session["sections"][name]
                        session["parts"] = {key: part for key, part in session["parts"].items()
                                            if part.metadata_path not in covered}
                        record = asset_index.find_asset_by_path(rebuilt, record["path"])
                        session["revision"] = texture_assignments.capture(entry["path"], record) if record else {}
                    except (ValueError, OSError) as error:
                        failed.append({"section": source, "error": str(error)})
                result = {"saved": len(assignments)}
                if removed_sections:
                    result.update(removed=removed, failed=failed)
                return result
        except (PermissionError, ValueError, OSError) as error:
            return {"error": str(error)}

    @with_realpath_scope
    def load_missing_asset_parts(self, folder_path, authoritative_context):
        """Reserve before snapshot discovery. A clear or newer request wins."""
        request = object()
        with self._preview_lock:
            # Until authorization resolves the folder, the request has no key.
            self._fill_epoch += 1
            epoch = self._fill_epoch
        key = None

        def is_current():
            with self._preview_lock:
                return self._fill_requests.get(key) is request

        try:
            folder_path = self._access.mod_folder(folder_path)
            key = os.path.normcase(os.path.abspath(folder_path))
            with self._preview_lock:
                if epoch != self._fill_epoch:
                    return {"status": "stale"}
                self._fill_requests[key] = request
            captured = authoritative_context(folder_path, is_current=is_current)
            if captured is None:
                return {"status": "stale"}
            _, _, context = captured
            with edit_session.serialized(), self._preview_lock:
                if not self._current_fill(key, request, context):
                    return {"status": "stale"}
                existing = self._asset_fill_sessions.get(key)
                if existing is not None:
                    if (existing["token"] == context.snapshot_token
                            and existing["paths"] == context.ini_paths):
                        return {**existing["summary"], "status": "loaded",
                                "already_loaded": True, "fill_id": existing["fill_id"]}
                    del self._asset_fill_sessions[key]
            if existing is not None:
                self._release_fill(existing)
            overrides = edit_session.cached_component_overrides(
                context.mod_dir, context.snapshot_token, context.ini_paths)
            if overrides is None:
                parsed = analyze_mod_inis(context.ini)
                overrides = parsed.component_overrides
                edit_session.cache_component_overrides(
                    context.mod_dir, context.snapshot_token, context.ini_paths, overrides,
                    epoch=context.coverage_epoch, draw_diagnostics=parsed.draw_diagnostics)
                edit_session.cache_texture_rules(
                    context.mod_dir, context.snapshot_token, context.ini_paths,
                    texture_rules(parsed))
            plan = plan_missing_asset_parts(context, component_overrides=overrides)
            summary = plan.to_dict()
            if plan.status != "ready":
                return summary
            return self._build_fill(key, request, context, plan, summary)
        except _LOAD_ERRORS as error:
            return {"status": "error", "error": str(error)}
        except Exception:
            traceback.print_exc()
            return {"status": "error",
                    "error": "Could not load missing Asset parts. See the application log for details."}
        finally:
            with self._preview_lock:
                if self._fill_requests.get(key) is request:
                    del self._fill_requests[key]

    def _current_fill(self, key, request, context):
        """Called with the session lock followed by the preview lock."""
        return (self._fill_requests.get(key) is request
                and context.snapshot_token is not None
                and context.snapshot_token == edit_session.snapshot_token(context.mod_dir)
                and context.ini_paths == edit_session.document_paths(context.mod_dir))

    def _build_fill(self, key, request, context, plan, summary):
        geometry = GeometryBlob()
        publication = server.begin_texture_publication(context.mod_dir, source=context.source)
        geometry_url = None
        installed = False
        try:
            loaded = asset_loader.load_asset_parts(
                plan.asset_type, plan.root, plan.asset, texture_source=publication.register,
                part_filter=set(plan.missing_parts))
            resolver = material_evidence.Resolver()
            payload = build_asset_fill_payload(
                plan.asset_type, plan.root, plan.asset, loaded.parts, geometry=geometry,
                warnings=loaded.warnings, texture_source=publication.register, resolver=resolver)
            self._bind_fill_texture_rules(payload, loaded.parts, plan, context, publication, resolver)
            summary["payload"] = payload
            fill_id = uuid.uuid4().hex
            weight_token = uuid.uuid4().hex
            payload["metadata"]["asset"]["rig_session"] = weight_token
            weights = dict(token=weight_token, folder_key=key, root=plan.root,
                           asset=plan.asset["path"], parts=tuple(loaded.parts),
                           mesh_prefix="asset-fill::", urls=set(), animations=AnimationSessions())
            # Finish packing before taking either lock. Only publish the winning result.
            blob = geometry.to_bytes()
            with edit_session.serialized(), self._preview_lock:
                if not self._current_fill(key, request, context):
                    return {"status": "stale"}
                server.publish_payload_geometry(payload, blob, replace=False)
                geometry_url = (payload.get("geometry") or {}).get("url")
                if not publication.commit(replace=False):
                    return {"status": "stale"}
                self._asset_fill_sessions[key] = dict(
                    token=context.snapshot_token, paths=context.ini_paths,
                    fill_id=fill_id, publication=publication, geometry_url=geometry_url,
                    summary=summary, weights=weights)
                installed = True
            return {**summary, "status": "loaded", "fill_id": fill_id}
        finally:
            if not installed:
                publication.discard()
                if geometry_url:
                    server.release_geometry(geometry_url)

    @staticmethod
    def _bind_fill_texture_rules(payload, parts, plan, context, publication, resolver):
        """Apply the mod's texture rules for original components to restored parts."""
        # Reuse the rules the mod load analysed at this revision.
        rules = edit_session.cached_texture_rules(
            context.mod_dir, context.snapshot_token, context.ini_paths)
        if rules is None:
            rules = texture_rules(analyze_mod_inis(context.ini))
            edit_session.cache_texture_rules(
                context.mod_dir, context.snapshot_token, context.ini_paths, rules)
        texture_indexes, bindings = rules
        draws = fill_replacement_draws(
            parts, plan.root, texture_indexes, bindings)
        if not draws:
            return
        profile = texture_profile_for(game_for_asset_type(plan.asset_type))
        registry = TextureRegistry(
            context.mod_dir, profile, texture_source=publication.register,
            source=context.source)
        by_key = {part.key: part for part in parts}
        for key, draw in draws.items():
            entry = payload["meshes"].get(f"asset-fill::{key}")
            if entry is not None:
                apply_draw_texture_bindings(entry, draw, registry=registry)
                resolver.rebind_fill(entry, by_key[key], registry)
        payload["textures"].update(registry.sources)

    def remove_missing_asset_parts(self, folder_path, fill_id=None):
        """Remove the current session-only original Asset fill."""
        try:
            folder_path = self._access.mod_folder(folder_path)
            key = os.path.normcase(os.path.abspath(folder_path))
            with self._preview_lock:
                state = self._asset_fill_sessions.get(key)
                if fill_id is None:
                    self._fill_epoch += 1
                    self._fill_requests.pop(key, None)
                if state is None:
                    return {"status": "removed", "removed": False}
                if fill_id is not None and state["fill_id"] != fill_id:
                    return {"status": "removed", "removed": False, "stale": True}
                del self._asset_fill_sessions[key]
            self._release_fill(state)
            return {"status": "removed", "removed": True}
        except (PermissionError, asset_folders.AssetFolderError) as error:
            return {"status": "error", "error": str(error)}
