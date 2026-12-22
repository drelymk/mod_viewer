"""Build session-neutral skin streams and optional animation inputs from mounted Unreal data."""

import hashlib
import os
import struct

import numpy as np

from app.assets import paths
from app.assets.rig import normalize_skeleton, skeleton_id
from core.games.registry import extraction_profile
from core.geometry.skinning import SkinningSource, _decoded_skinning

from . import native, nte_layout, nte_runtime, runtime, skin_reuse


_ERRORS = (ValueError, TypeError, KeyError, IndexError, OSError, RecursionError, OverflowError)
_MAX_MORPH_BYTES = 128 * 1024 * 1024


def _skeleton(package, skeleton, mesh):
    bones = normalize_skeleton(mesh["bones"], 2)
    # Only a common Skeleton plus identical ordered reference transforms can share joint indices.
    # Keep the established mirror handling for uniform rigs. Affine rigs need the v2 frame rules.
    version = 2 if any(max(b["scale"]) != min(b["scale"]) for b in bones) else 1
    identity = dict(skeleton=skeleton, mesh=None if skeleton else package, bones=bones, version=version)
    return dict(id=skeleton_id(identity), bones=bones, version=version, skeleton=skeleton,
                humanoid_controls=native.humanoid_controls(identity), components=[])


def _part(package, mesh, rig, vertices, first, cancel):
    count = len(vertices)
    if not 0 < count <= native.MAX_VERTICES:
        raise ValueError("Invalid rendered vertex count.")
    indices = np.zeros((count, native.MAX_INFLUENCES), dtype="<u4")
    weights = np.zeros(indices.shape, dtype="<f4")
    sums = []
    totals = {}
    for row, vertex in enumerate(vertices):
        if row % 4096 == 0:
            runtime.check_cancelled(cancel)
        if type(vertex) is not int or not 0 <= vertex < len(mesh["positions"]):
            raise ValueError("Invalid native vertex.")
        influences = mesh["weights"][vertex]
        if not 1 <= len(influences) <= native.MAX_INFLUENCES:
            raise ValueError("Unsupported influence count.")
        seen = set()
        total = 0
        for column, (bone, weight) in enumerate(sorted(influences, key=lambda item: -item[1])):
            if (type(bone) is not int or not 0 <= bone < len(rig["bones"])
                    or type(weight) is not int or not 1 <= weight <= 255):
                raise ValueError("Invalid native skin influence.")
            indices[row, column] = bone
            weights[row, column] = weight / 255
            stats = totals.setdefault(bone, [0, 0])
            stats[0] += bone not in seen
            stats[1] += weight
            seen.add(bone)
            total += weight
        sums.append(total / 255)
    palette = sorted(totals)
    slots = np.zeros(len(rig["bones"]), dtype="<u4")
    slots[palette] = np.arange(len(palette))
    indices = slots[indices]
    indices[weights == 0] = 0
    resource = f"{package}/{mesh.get('name', '')}/level{mesh.get('level', 0)}/section-{first}"
    source = SkinningSource(resource, 64, native.MAX_INFLUENCES, "native_u32_f32_8")
    stats = {slot: dict(affected_vertex_count=totals[bone][0], total_weight=totals[bone][1] / 255)
             for slot, bone in enumerate(palette)}
    decoded = _decoded_skinning(source, count, indices.tobytes(), weights.tobytes(), range(len(palette)), stats,
                                invalid=0, zero_weight=0, truncated=0, out_of_range=0, vertex_vg_truncated=0,
                                min_weight_sum=min(sums), max_weight_sum=max(sums))
    return dict(source=source, decoded=decoded, rig_id=rig["id"],
                bone_map={str(slot): bone for slot, bone in enumerate(palette)})


def _targets(package, mesh, included, cancel, budget):
    """Store each native delta once. The exact rendered vertex lists fan it out to all sections."""
    if not mesh.get("morphs"):
        return None
    data, targets = bytearray(), []
    for name, rows in mesh["morphs"].items():
        runtime.check_cancelled(cancel)
        offset = len(data)
        for x, y, z, _nx, _ny, _nz, vertex in rows:
            if vertex in included:
                if len(data) + 28 > budget:
                    raise ValueError("Native morph data exceeds its size limit.")
                # NTE morphs keep the base normal, as in nte_layout.LAYOUT.
                data.extend(struct.pack("<I6f", vertex, x, y, z, 0, 0, 0))
        if len(data) > offset:
            targets.append(dict(name=name, offset=offset, count=(len(data) - offset) // 28))
    if not targets:
        return None
    # Fingerprint the actual native streams in their package namespace, never generated Asset files.
    def digest(stream, dtype):
        prefix = f"{package}\0{mesh.get('name', '')}\0{mesh.get('level', 0)}\0"
        result = hashlib.sha256(prefix.encode())
        result.update(np.asarray(stream, dtype=dtype).tobytes())
        return result.hexdigest()

    identity = dict(vertex_sha256=digest(mesh["positions"], "<f4"), index_sha256=digest(mesh["indices"], "<u4"))
    return identity, targets, data


def _stamp(root, relative):
    folder = paths.safe_asset_dir(root, relative)
    if not folder:
        raise ValueError("Original is unavailable.")
    stamps = []
    for name in ("Rig.json", "RigExtraction.json", "Animation/manifest.json"):
        file = paths.safe_asset_path(folder, name)
        if not file:
            raise ValueError("Missing original metadata.")
        info = os.stat(file)
        stamps.append((info.st_size, info.st_mtime_ns, info.st_ino))
    return tuple(stamps)


def libraries_current(data):
    """Recheck external metadata on a cache hit. Clip contents are checked again on lazy read."""
    try:
        # Adding a rig to an existing indexed Asset need not change the folder index.
        indexed = {}
        for identifier, roots in data.get("missing_libraries", {}).items():
            rig = data["rigs"][identifier]
            skeleton = rig["skeleton"]
            for root in roots:
                if root not in indexed:
                    indexed[root] = skin_reuse.indexed_assets(root, data["extraction"])
                try:
                    skin_reuse.find_original(root, indexed[root], skeleton, rig, skeleton, by_name=True)
                except ValueError:
                    continue
                return False
        return all(_stamp(root, relative) == stamps for root, relative, stamps in data["dependencies"])
    except _ERRORS:
        return False


def _enrich(client, data, roots, cancel, physics):
    candidates = []
    for root in roots:
        runtime.check_cancelled(cancel)
        candidates.append((root, skin_reuse.indexed_assets(root, data["extraction"])))
    for identifier, rig in data["rigs"].items():
        runtime.check_cancelled(cancel)
        skeleton = rig["skeleton"]
        if not skeleton:
            data["warnings"].append(dict(code="rig_error", message="No declared Skeleton for physics or playback."))
            continue
        try:
            found = nte_layout.LAYOUT.physics_bones(client, skeleton, rig, cancel) if physics else None
            if found:
                _, bones, settings = found
                data["physics"][identifier] = dict(physics_bones=bones, physics_settings=settings)
        except runtime.ExtractionCancelled:
            raise
        except _ERRORS:
            data["warnings"].append(dict(code="physics_error", message="The physics layers could not be loaded."))
        for root, assets in candidates:
            runtime.check_cancelled(cancel)
            if not assets:
                continue
            try:
                link, library = skin_reuse.find_original(root, assets, skeleton, rig, skeleton, by_name=True)
                relative = link["asset"]
                data["dependencies"].append((root, relative, _stamp(root, relative)))
                data["libraries"][identifier] = library
                break
            except _ERRORS:
                continue
        else:
            if candidates:
                data.setdefault("missing_libraries", {})[identifier] = tuple(roots)
                data["warnings"].append(dict(code="animation_error", message="No compatible original animation library."))


def build(client, meshes, roots, cancel, *, on_manual=None, extraction=nte_runtime.EXTRACTION, physics=True,
          original=None, missing=()):
    """Pack manual controls first. No helper, mutable session or staged filenames escape this build."""
    data = dict(extraction=extraction, asset_type=extraction_profile(extraction).asset_type if extraction else "UNREAL",
                rigs={}, parts={}, warnings=[], physics={}, libraries={}, dependencies=[], morphs={})
    data["asset_stamp"] = original.stamp if original else ()
    sources = []
    for package, mesh, skeleton, parts in meshes:
        runtime.check_cancelled(cancel)
        try:
            candidate = _skeleton(package, skeleton, mesh)
        except _ERRORS:
            data["warnings"].append(dict(code="rig_error", message="Invalid native reference skeleton."))
            continue
        rig = data["rigs"].get(candidate["id"], candidate)
        valid = []
        for key, vertices, first in parts:
            try:
                part = _part(package, mesh, rig, vertices, first, cancel)
            except runtime.ExtractionCancelled:
                raise
            except _ERRORS:
                data["warnings"].append(dict(code="rig_error", message="A section has invalid skinning."))
                continue
            rig["components"].append(dict(bone_map=part["bone_map"]))
            data["parts"][key] = part
            valid.append((key, vertices))
        if valid:
            data["rigs"][rig["id"]] = rig
            sources.append((package, mesh, rig["id"], valid))
    runtime.check_cancelled(cancel)
    if missing:
        original.skin(data, missing, cancel)
    if on_manual and data["parts"]:
        on_manual(data)
        data = dict(data, parts=dict(data["parts"]), warnings=list(data["warnings"]),
                    physics={}, libraries={}, dependencies=[], morphs={})
    if extraction:
        _enrich(client, data, roots, cancel, physics)
    budget = _MAX_MORPH_BYTES
    for package, mesh, identifier, valid in sources:
        if identifier not in data["libraries"]:
            continue
        included = {vertex for _, vertices in valid for vertex in vertices}
        try:
            result = _targets(package, mesh, included, cancel, budget)
        except runtime.ExtractionCancelled:
            raise
        except _ERRORS:
            data["warnings"].append(dict(code="morph_error", message="Native morph targets could not be loaded."))
            continue
        if result:
            identity, targets, blob = result
            bundle = data["morphs"].setdefault(identifier, dict(components=[], data=bytearray()))
            for target in targets:
                target["offset"] += len(bundle["data"])
            bundle["data"].extend(blob)
            budget -= len(blob)
            bundle["components"].append(dict(identity, targets=targets, vertex_count=len(mesh["positions"])))
            for key, vertices in valid:
                data["parts"][key] = dict(data["parts"][key], morph=dict(identity, vertices=vertices))
    for bundle in data["morphs"].values():
        bundle["data"] = bytes(bundle["data"])
    runtime.check_cancelled(cancel)
    return data
