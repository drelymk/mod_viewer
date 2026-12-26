"""Read Unreal overlay sections directly into the viewport's binary geometry transport."""

from dataclasses import replace
import struct

from core.games.registry import asset_spec
from core.geometry.conventions import geometry_convention_for
from core.geometry.identity import DrawOccurrence, MeshIdentity
from core.geometry.migoto_dump import pack_indices
from core.geometry.transport import GeometryBlob, canonicalize_uvs
from core.geometry.vertex_attributes import VertexAttributeSource, decode_normals
from core.materials.profiles import material_profile_for
from . import archive_assets, native, pipeline
from .package_original import Original
from .runtime import ExtractionCancelled, check_cancelled
from .wuwa_props import _dds


def _characters(client, plan, selected, cancel, assets):
    replaced = {p.casefold() for container in plan.package_set.containers
                if container.enabled for p in container.packages}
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
    reverse = standalone or geometry_convention_for(plan.game).reverse_winding
    profile = material_profile_for(plan.game, plan.asset_type.lower())
    blob, entries, meshes, textures = GeometryBlob(), {}, [], {}

    def add_section(key, package, label, ordinal, first, count, refs, appearance, depth_write=False):
        base, blend, opacity = appearance
        identity = MeshIdentity(package, label, None, count, first, 0, DrawOccurrence(key, ordinal))
        entries[key] = dict(
            refs, component=label, display_name=label, source=package, sources=[], conditions=[],
            drawindexed=[count, first, 0], identity=identity.to_dict(), material_profile_id=profile.id,
            material_kind="unknown", material_kind_reliable=False, tex_key=None, texture_variants=[],
            blend_mode=blend, opacity=opacity, depth_write=depth_write, skinning_available=False,
            texture_pending=bool(base),
        )
        if base:
            textures.setdefault(base, []).append(key)

    replacements = {p.casefold(): p for item in plan.package_set.containers if item.enabled for p in item.packages}
    if failed is not None:
        # The search lists only packages the reader can load. A replaced mesh the linked Asset records but the
        # search omits is unreadable (an unversioned mod package without mappings), not absent.
        listed = {p.casefold() for p in packages}
        failed.extend(p for p in original.parts if p.casefold() in replacements and p.casefold() not in listed)
    for number, package in enumerate(packages):
        check_cancelled(state.cancel)
        candidates = original.materials(package)
        try:
            mesh = state.client.preview_mesh(package, **({"materials": list(candidates)} if candidates else {}))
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
        try:
            metadata = state.rows(package, folder / "meta")
            kept = archive_assets._sections(state, package, mesh, metadata, partial=True)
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
            if not base:
                slot = sections.get(first, {}).get("MaterialIndex")
                imports = mesh.get("material_imports", ())
                name = imports[slot] if type(slot) is int and 0 <= slot < len(imports) else None
                if name is None and type(slot) is int and 0 <= slot < len(slots):
                    # A mod may leave a slot's material empty; the Asset's component of that material name is the
                    # same game material the slot is named after.
                    label = (slots[slot] or {}).get("MaterialSlotName")
                    named = [key for key in candidates if key == label or key.rsplit("/", 1)[-1] == label]
                    name = named[0] if isinstance(label, str) and len(named) == 1 else None
                if not material and name and original.fully_masked(package, name, candidates, replacements):
                    continue
                part = original.fallback(package, first, count, candidates, material or name)
                if part:
                    base, blend, opacity = original.appearance(part, state, replacements)
            key = f"{package}::{mesh['name']}::level{mesh.get('level', 0)}::{ordinal}"
            label = f"{mesh['name']} Component{ordinal + 1:03d} {material.rsplit('/', 1)[-1]}"
            refs, vertices = _pack_section(blob, mesh, package, first, count, reverse)
            add_section(key, package, label, ordinal, first, count, refs, (base, blend, opacity))
            parts.append((key, vertices, first))
        if parts and not mesh.get("static"):
            meshes.append((package, mesh, _skeleton(metadata) or original.skeleton_for(package), parts))
    for package, components in original.parts.items():
        if package.casefold() in replacements:
            continue
        for part in components:
            check_cancelled(state.cancel)
            key = "original::" + part.key
            refs = dict(pos=blob.add(part.positions), idx=blob.add(part.indices),
                        normal=blob.add(part.normals) if part.normals else None,
                        uv=blob.add(part.uvs) if part.uvs else None)
            add_section(key, package, part.label, part.component_ordinal, part.first_index, part.index_count,
                        refs, original.appearance(part, state, replacements), part.depth_write)
            missing.append((key, package, part))
    if not entries:
        if failed:
            raise ValueError(f"Could not read mesh {failed[0]}.")
        raise ValueError("The selected character has no drawable sections.")
    return blob.to_bytes(), entries, {profile.id: profile.to_metadata()}, meshes, textures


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
    spec = asset_spec(getattr(plan, "asset_type", None))
    hint = (" Mod packages saved with unversioned properties need a mappings (.usmap) file; choose one in the "
            "game settings." if spec and "mappings" in spec.folder_fields
            and not getattr(state.client, "mappings", None) else "")
    for package in failed:
        job.warning("mesh_error", f"Could not read mesh {package}. The preview is incomplete.{hint}")
    for package in sorted(textures, key=lambda p: p not in state.textures):
        check_cancelled(job.cancel)
        try:
            if package in original.textures:
                data = native.read_limited(original.textures[package], 160 * 1024 * 1024, "Asset texture")
            else:
                info = state.texture(package)
                data = _dds(info, info["srgb"])
        except ExtractionCancelled:
            raise
        except (ValueError, OSError):
            job.warning("texture_error", f"Could not load base color texture {package}.")
            continue
        job.texture(package, data, textures[package])
    state.textures.clear()
    job.textures_complete()
    from . import package_rig
    job.rig(package_rig.build(state.client, meshes, plan.original_roots(chosen), job.cancel, on_manual=job.rig,
                              extraction=state.game, original=original, missing=missing))
