"""Read NTE overlay sections directly into the viewport's binary geometry transport."""

from dataclasses import replace
import struct

from core.geometry.conventions import geometry_convention_for
from core.geometry.identity import DrawOccurrence, MeshIdentity
from core.geometry.migoto_dump import pack_indices
from core.geometry.transport import GeometryBlob, canonicalize_uvs
from core.geometry.vertex_attributes import VertexAttributeSource, decode_normals
from core.materials.profiles import material_profile_for
from . import nte_assets, pipeline
from .runtime import ExtractionCancelled, check_cancelled
from .wuwa_props import _dds


def _characters(client, plan, selected, cancel):
    replaced = {p.casefold() for container in plan.package_set.containers
                if container.enabled for p in container.packages}
    found = {}
    choices = []
    for item in plan.characters:
        check_cancelled(cancel)
        try:
            packages = nte_assets._character_meshes(client, item.id)
        except nte_assets.AmbiguousCharacter:
            if not plan.auto_select and item.id == selected.id:
                raise
            continue
        if packages:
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
    packed = (bytes(nte_assets._snorm(x) & 255 for v in vertices for x in normals[v])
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


def _geometry(state, plan, packages):
    reverse = geometry_convention_for(plan.game).reverse_winding
    profile = material_profile_for(plan.game, plan.asset_type.lower())
    blob, entries, meshes, textures = GeometryBlob(), {}, [], {}
    for number, package in enumerate(packages):
        check_cancelled(state.cancel)
        mesh = state.client.preview_mesh(package)
        folder = state.work / str(number)
        metadata = state.rows(package, folder / "meta")
        kept = nte_assets._sections(state, package, mesh, folder, metadata=metadata)
        ordinals = {first: i for i, (first, _) in enumerate(mesh["sections"])}
        parts = []
        for first, count, material, base, blend, opacity in kept:
            check_cancelled(state.cancel)
            ordinal = ordinals[first]
            key = f"{package}::{mesh['name']}::level{mesh.get('level', 0)}::{ordinal}"
            label = f"{mesh['name']} Component{ordinal + 1:03d} {material.rsplit('/', 1)[-1]}"
            refs, vertices = _pack_section(blob, mesh, package, first, count, reverse)
            identity = MeshIdentity(package, label, None, count, first, 0, DrawOccurrence(key, ordinal))
            entries[key] = dict(
                refs, component=label, display_name=label, source=package, sources=[], conditions=[],
                drawindexed=[count, first, 0], identity=identity.to_dict(), material_profile_id=profile.id,
                material_kind="unknown", material_kind_reliable=False, tex_key=None, texture_variants=[],
                blend_mode=blend, opacity=opacity, depth_write=False, skinning_available=False,
                texture_pending=bool(base),
            )
            parts.append((key, vertices, first))
            if base:
                textures.setdefault(base, []).append(key)
        if parts:
            meshes.append((package, mesh, _skeleton(metadata), parts))
    if not entries:
        raise ValueError("The selected character has no drawable sections.")
    return blob.to_bytes(), entries, {profile.id: profile.to_metadata()}, meshes, textures


def preview(client, plan, character, job):
    """Run all provider calls on the owning worker. Only packed results cross to the UI."""
    chosen, choices, packages = _characters(client, plan, character, job.cancel)
    state = nte_assets._State(client, chosen.id, job.cancel)
    geometry, entries, profiles, meshes, textures = _geometry(state, plan, packages)
    job.geometry(chosen, choices, geometry, entries, profiles)
    for package in sorted(textures, key=lambda p: p not in state.textures):
        check_cancelled(job.cancel)
        try:
            info = state.texture(package)
            data = _dds(info, info["srgb"])
        except ExtractionCancelled:
            raise
        except (ValueError, OSError):
            job.warning("texture_error", "A BaseColor texture could not be loaded.")
            continue
        job.texture(package, data, textures[package])
    state.textures.clear()
    job.textures_complete()
    from . import nte_direct_rig
    roots = list(plan.roots)
    if chosen.asset:
        roots = [chosen.asset.root, *(root for root in roots if root != chosen.asset.root)]
    job.rig(nte_direct_rig.build(client, meshes, roots, job.cancel, on_manual=job.rig))
