"""Read Unreal overlay sections directly into the viewport's binary geometry transport."""

from dataclasses import replace
import hashlib
import struct

from core.games.asset_profiles import PreviewLimits
from core.games.registry import asset_spec
from core.geometry.conventions import geometry_convention_for
from core.geometry.identity import DrawOccurrence, MeshIdentity
from core.geometry.migoto_dump import pack_indices
from core.geometry.transport import GeometryBlob, canonicalize_uvs
from core.geometry.vertex_attributes import VertexAttributeSource, decode_normals
from core.materials.profiles import material_profile_for
from app.assets import shader_evidence
from . import archive_assets, native, pipeline
from .package_original import Original, PreviewTexture, preview_texture
from .runtime import ExtractionCancelled, check_cancelled
from .unreal_textures import texture_dds


def _preview_profile(game, texture_api, *, standalone):
    profile = material_profile_for(game, texture_api)
    if standalone:
        # Standalone normal bindings are published only after linear BC5 and
        # normal-compression verification. Reconstruct Z from the two channels.
        return replace(profile, id="unreal:bc5-normal", texture_api="unreal", normal_xy=("r", "g"))
    return profile


def _characters(client, plan, selected, cancel, assets):
    replaced = {p.casefold() for container in plan.package_set.containers
                for p in container.packages}
    found = {}
    choices = []
    for item in plan.characters:
        check_cancelled(cancel)
        try:
            packages = assets.character_meshes(client, item.id)
        except archive_assets.AmbiguousCharacter:
            if not plan.auto_select and item.id == selected.id:
                raise
            continue
        if packages or item.asset:
            found[item.id] = packages
            choices.append(replace(item, replaced_mesh=any(p.casefold() in replaced for p in packages)))
    if not choices or (not plan.auto_select and selected.id not in found):
        raise ValueError("No unambiguous player mesh was found for this selection.")
    choices.sort(key=lambda item: (not item.replaced_mesh, item.id.casefold()))
    chosen = choices[0] if plan.auto_select else next(item for item in choices if item.id == selected.id)
    return chosen, tuple(choices), found[chosen.id]


def _pack_section(blob, mesh, package, first, count, reverse):
    indices = mesh["indices"][first:first + count]
    if count <= 0 or count % 3 or len(indices) != count:
        raise ValueError("Invalid mesh section range.")
    if reverse:
        indices[1::3], indices[2::3] = indices[2::3], indices[1::3]
    vertices = tuple(dict.fromkeys(indices))
    remap = {vertex: local for local, vertex in enumerate(vertices)}
    positions = mesh["positions"]
    uv = mesh["uv"][0] if mesh["uv"] else None
    normals = mesh.get("normals")
    # Match the existing SNORM precision without constructing an interleaved Asset buffer.
    packed = (bytes(archive_assets._snorm(x) & 255 for v in vertices for x in normals[v])
              if normals else b"\x00\x00\x7f" * len(vertices))
    normal = decode_normals(VertexAttributeSource(package, 3, 0, "snorm8x3"), packed, range(len(vertices)))
    texcoords = b"".join(struct.pack("<2f", *uv[v]) for v in vertices) if uv else bytes(8 * len(vertices))
    refs = {
        "pos": blob.add(b"".join(struct.pack("<3f", *positions[v]) for v in vertices)),
        "normal": blob.add(normal) if normal else None,
        "uv": blob.add(canonicalize_uvs(texcoords)),
        "idx": blob.add(pack_indices([remap[v] for v in indices])),
    }
    return refs, vertices


def _skeleton(rows):
    meshes = [row for row in rows if row.get("Type") == "SkeletalMesh"]
    if len(meshes) != 1:
        return ""
    reference = meshes[0].get("Properties", {}).get("Skeleton")
    return pipeline.package_name(reference.get("ObjectPath")) if isinstance(reference, dict) else ""


def _geometry(state, plan, packages, original, missing, *, standalone=False, failed=None):
    spec = asset_spec(plan.asset_type)
    limits = spec.package_mods.preview_limits if spec and spec.package_mods else PreviewLimits()
    reverse = standalone or geometry_convention_for(plan.game).reverse_winding
    profile = _preview_profile(plan.game, plan.asset_type.lower(), standalone=standalone)
    blob, entries, meshes, textures = GeometryBlob(), {}, [], {}

    def add_section(key, package, label, ordinal, first, count, refs, appearance, depth_write=False):
        base, blend, opacity, cutoff = appearance
        identity = MeshIdentity(package, label, None, count, first, 0, DrawOccurrence(key, ordinal))
        entries[key] = dict(
            refs, component=label, display_name=label, source=package, sources=[], conditions=[],
            drawindexed=[count, first, 0], identity=identity.to_dict(), material_profile_id=profile.id,
            material_kind="unknown", material_kind_reliable=False, tex_key=None, texture_variants=[],
            blend_mode=blend, opacity=opacity, depth_write=depth_write, skinning_available=False,
            texture_pending=bool(base),
        )
        if cutoff is not None:
            entries[key]["alpha_cutoff"] = cutoff
        if base:
            textures.setdefault(base, []).append(key)

    replacements = {p.casefold(): p for item in plan.package_set.containers for p in item.packages}
    if getattr(original, "snapshot", None):
        state.reader.link(original.snapshot, replacements)

    def add_shader(key, material, part):
        if not material:
            return
        if material.casefold() in replacements:
            shader = state.reader.cached_shader(material)
        else:
            shader = shader_evidence.linked(part.unreal, replacements) if part else None
        if shader:
            entries[key]["shader_mask"] = shader["mask"]
            entries[key]["shader_defaults"] = shader["defaults"]
            if "compiled" in shader:
                entries[key]["shader_compiled"] = shader["compiled"]

    listed = set()
    for number, package in enumerate(packages):
        check_cancelled(state.cancel)
        listed.add(package.casefold())
        candidates = original.materials(package)
        try:
            options = {"materials": list(candidates)} if candidates else {}
            mesh = state.client.preview_mesh(package, limits=limits, **options)
        except ExtractionCancelled:
            raise
        except (ValueError, OSError):
            if standalone:
                raise
            if failed is not None:
                failed.append(package)
            continue
        folder = state.work / str(number)
        metadata = []
        linked = {path for path, parts in candidates.items() if parts and state.reader.linked(path)}
        try:
            metadata = state.rows(package, folder / "meta")
            kept = archive_assets._sections(state, package, mesh, metadata, partial=True, linked=linked)
            sections, slots = archive_assets.mesh_sections(metadata)
        except ExtractionCancelled:
            raise
        except (ValueError, OSError):
            sections, slots = {}, []
            kept = [(first, count, "", None, "opaque", 1.0) for first, count in mesh["sections"]]
        ordinals = {first: i for i, (first, _) in enumerate(mesh["sections"])}
        parts = []
        for first, count, material, base, blend, opacity in kept:
            check_cancelled(state.cancel)
            ordinal = ordinals[first]
            cutoff = state.reader.facts(material)["clip"] if blend == "masked" else None
            base = preview_texture(state, material, base, blend)
            part = name = slot_name = None
            imported = None
            if not base:
                slot = sections.get(first, {}).get("MaterialIndex")
                imports = mesh.get("material_imports", ())
                name = imports[slot] if type(slot) is int and 0 <= slot < len(imports) else None
                imported = name
                if name is None and type(slot) is int and 0 <= slot < len(slots):
                    # A mod may leave a slot's material empty; the Asset's component of that material name is the
                    # same game material the slot is named after.
                    label = (slots[slot] or {}).get("MaterialSlotName")
                    slot_name = label if isinstance(label, str) else None
                    named = [key for key in candidates if key == label or key.rsplit("/", 1)[-1] == label]
                    name = named[0] if isinstance(label, str) and len(named) == 1 else None
                if not material and name and original.fully_masked(package, name, candidates, replacements):
                    continue
                part = original.fallback(package, first, count, candidates, material or name)
                if part:
                    base, blend, opacity, cutoff = original.appearance(part, state, replacements)
            key = f"{package}::{mesh['name']}::level{mesh.get('level', 0)}::{ordinal}"
            label = f"{mesh['name']} Component{ordinal + 1:03d} {material.rsplit('/', 1)[-1]}"
            refs, vertices = _pack_section(blob, mesh, package, first, count, reverse)
            add_section(key, package, label, ordinal, first, count, refs, (base, blend, opacity, cutoff))
            if mesh["uv"]:
                entries[key]["package_material"] = material or name or slot_name or package
                add_shader(key, material or imported, part)
            if mesh["uv"] and state.normal_parameter:
                try:
                    mounted = material if material not in linked else None
                    source = state.normal_key(mounted)
                    for role, surface in state.surface_keys(mounted).items():
                        textures.setdefault(PreviewTexture(*surface, role=role), []).append(key)
                    if part and not mounted:
                        for binding in original.surfaces(part, state, replacements):
                            textures.setdefault(binding, []).append(key)
                except ExtractionCancelled:
                    raise
                except (OSError, ValueError):
                    source = None
                normal = PreviewTexture(*source, role="normal_map") if source else None
                if not normal and part:
                    normal = original.normal(part, state, replacements)
                if normal:
                    textures.setdefault(normal, []).append(key)
            parts.append((key, vertices, first))
        if parts and not mesh.get("static"):
            meshes.append((package, mesh, _skeleton(metadata) or original.skeleton_for(package), parts))
    for package, components in original.parts.items():
        if package.casefold() in replacements:
            # The reader can omit an unreadable replacement from its search entirely.
            if failed is not None and package.casefold() not in listed:
                failed.append(package)
            continue
        for part in components:
            check_cancelled(state.cancel)
            key = "original::" + part.key
            refs = dict(pos=blob.add(part.positions), idx=blob.add(part.indices),
                        normal=blob.add(part.normals) if part.normals else None,
                        uv=blob.add(part.uvs) if part.uvs else None)
            add_section(key, package, part.label, part.component_ordinal, part.first_index, part.index_count,
                        refs, original.appearance(part, state, replacements), part.depth_write)
            if part.uvs and (normal := original.normal(part, state, replacements)):
                textures.setdefault(normal, []).append(key)
            if part.uvs:
                entries[key]["package_material"] = (part.unreal or {}).get("material") or part.label or package
                add_shader(key, (part.unreal or {}).get("material"), part)
                for binding in original.surfaces(part, state, replacements):
                    textures.setdefault(binding, []).append(key)
            missing.append((key, package, part))
    if not entries:
        if failed:
            raise ValueError(f"Could not read mesh {failed[0]}.")
        raise ValueError("The selected character has no drawable sections.")
    resolved = {}
    for binding, keys in textures.items():
        resolved.setdefault(original.resolve(binding, replacements), []).extend(keys)
    return blob.to_bytes(), entries, {profile.id: profile.to_metadata()}, meshes, resolved


def preview(client, plan, character, job, assets):
    """Run all provider calls on the owning worker. Only packed results cross to the UI."""
    chosen, choices, packages = _characters(client, plan, character, job.cancel, assets)
    state = assets.preview_state(client, chosen.id, job.cancel)
    publish(state, plan, chosen, choices, packages, job)


def publish(state, plan, chosen, choices, packages, job, *, standalone=False):
    original = Original(chosen.asset, state.game, job.cancel)
    missing = []
    failed = []
    geometry, entries, profiles, meshes, textures = _geometry(
        state, plan, packages, original, missing, standalone=standalone, failed=failed)
    job.geometry(chosen, choices, geometry, entries, profiles)
    spec = asset_spec(plan.asset_type)
    hint = (" Mod packages saved with unversioned properties need a mappings (.usmap) file; choose one in the "
            "game settings." if spec and "mappings" in spec.folder_fields
            and not getattr(state.client, "mappings", None) else "")
    for package in failed:
        job.warning("mesh_error", f"Could not read mesh {package}. The preview is incomplete.{hint}")
    for package in dict.fromkeys(warning["texture"] for warning in state.texture_warnings):
        job.warning("texture_error", f"Could not resolve the base color for {package}.")
    published = set()
    for binding in sorted(textures, key=lambda item: (item.package, item.reference) not in state.textures):
        check_cancelled(job.cancel)
        package, reference, role = binding.package, binding.reference, binding.role
        logical = package
        try:
            if reference or binding.gradient_material:
                # Distinct exports and material-specific bakes need distinct in-memory DDS URLs.
                logical += "." + hashlib.sha256(repr(binding).encode()).hexdigest()
            if binding.gradient_material:
                facts = state.reader.facts(binding.gradient_material)
                info = archive_assets._gradient_texture(state, facts, state.spec.translucent_gradient)
                data = texture_dds(info, True)
            elif binding in original.textures:
                data = native.read_limited(original.textures[binding], 160 * 1024 * 1024, "Asset texture")
            else:
                info = state.texture(package, reference)
                if role in ("material_map", "emission_map"):
                    if role == "emission_map" and info["format"] != "PF_DXT5":
                        continue
                    data = state.surface_dds(info, package, reference)
                else:
                    data = state.normal_dds(info, package, reference) if role == "normal_map" else texture_dds(info, info["srgb"])
        except ExtractionCancelled:
            raise
        except (ValueError, OSError):
            role = role.replace("_", " ") if role != "diffuse" else "base color texture"
            job.warning("texture_error", f"Could not load {role} {package}.")
            continue
        job.texture(logical, data, textures[binding], role)
        if not binding.gradient_material:
            published.add(package.casefold())
    state.textures.clear()
    if any("package_material" in entry for entry in entries.values()):
        from .package_candidates import discover
        suggestions = {}
        items, automatic = discover(state, job, geometry, entries, published, original, suggestions)
        job.candidates(items, automatic, suggestions)
    job.textures_complete()
    from . import package_rig
    job.rig(package_rig.build(state.client, meshes, plan.original_roots(chosen), job.cancel, on_manual=job.rig,
                              extraction=state.game, original=original, missing=missing))
