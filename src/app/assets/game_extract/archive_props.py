"""Separate, component-space prop clips in profile-driven Unreal archives."""

from collections import defaultdict
import hashlib
from types import SimpleNamespace

import numpy as np

from app.assets.animations import MAX_PROP_BONES
from . import archive_assets, nte_props, pipeline, wuwa_blueprint_props as tracks, wuwa_props as geometry
from .runtime import ExtractionCancelled, check_cancelled

MAX_PROP_SEQUENCES = 128


def _mesh_for_skeleton(client, skeleton, cancel):
    """Names narrow the search. Only the mesh's own Skeleton reference proves a match."""
    name = skeleton.rsplit("/", 1)[-1]
    stem = name.removesuffix("_Skeleton")
    if not stem or not stem[0].isalnum():
        return None
    try:
        candidates = client.search(stem, "SkeletalMesh", "Client/Content")
    except ExtractionCancelled:
        raise
    except ValueError:
        return None
    if len(candidates) > 32:
        return None
    matches = []
    for package in sorted(candidates):
        check_cancelled(cancel)
        try:
            exports = pipeline.document(client.export("json", package, client.work / "prop-mesh-metadata")[0])
            if tracks.skeleton_of(exports).casefold() == skeleton.casefold():
                matches.append(package)
        except ExtractionCancelled:
            raise
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            return None
    return matches[0] if len(matches) == 1 else None


def _in_folder(package, folder):
    return f"/{folder.casefold()}/" in f"/{package.casefold()}"


def discover(client, packages, folders, cancel):
    """Read prop metadata and resolve unique meshes. Used by both tracing and extraction."""
    if isinstance(folders, str):
        folders = (folders,)
    selected = sorted(p for p in packages if any(_in_folder(p, folder) for folder in folders))
    if len(selected) > MAX_PROP_SEQUENCES:
        raise ValueError("The character has too many prop sequences to inspect safely.")
    items = tracks.sequence_items(client, selected, cancel)
    meshes, found, skipped = {}, {}, []
    for package in selected:
        check_cancelled(cancel)
        item = items.get(package)
        skeleton = pipeline.package_name((item["Properties"].get("Skeleton") or {}).get("ObjectPath")) if item else ""
        if not skeleton:
            skipped.append(dict(source=package, reason="The prop sequence has no readable Skeleton."))
            continue
        if skeleton not in meshes:
            meshes[skeleton] = _mesh_for_skeleton(client, skeleton, cancel)
        if meshes[skeleton] is None:
            skipped.append(dict(source=package, reason="The prop Skeleton does not identify a unique mesh."))
            continue
        found[package] = (meshes[skeleton], skeleton, item)
    return found, skipped


def _name_match(prop, body):
    """Rank exact/prefix names and the shared action suffix of related weapon names."""
    if prop == body or prop.startswith(body + "_"):
        return (2, len(body))
    prop_stem, sep, prop_action = prop.partition("_C_")
    body_stem, body_sep, body_action = body.partition("_C_")
    if (sep and body_sep and "_" in prop_action and prop_action == body_action
            and min(len(prop_stem), len(body_stem)) > 3
            and (prop_stem.startswith(body_stem) or body_stem.startswith(prop_stem))):
        return (1, min(len(prop_stem), len(body_stem)))
    return (0, 0)


def pair(found, clips):
    """Pair a prop to one converted body clip using the longest name and exact timing.

    A body may have several different props. A prop with ambiguous body or timing is refused.
    ``clips`` maps clip ids to (source package, frame count, duration).
    """
    pairs, skipped = {}, []
    for package, (mesh, skeleton, item) in sorted(found.items()):
        name = package.rsplit("/", 1)[-1]
        matches = [(clip, _name_match(name, source.rsplit("/", 1)[-1]), frames, duration)
                   for clip, (source, frames, duration) in clips.items()
                   if _name_match(name, source.rsplit("/", 1)[-1]) != (0, 0)]
        if matches:
            best = max(row[1] for row in matches)
            matches = [row for row in matches if row[1] == best]
        meta = item["Properties"]
        matches = [row for row in matches if row[2] == meta["NumFrames"]
                   and abs(row[3] - meta["SequenceLength"]) <= 1e-4]
        if len(matches) != 1:
            skipped.append(dict(source=package, reason="The prop does not match one body clip with the same timing."))
            continue
        pairs[package] = (mesh, skeleton, item, matches[0][0])
    return pairs, skipped


def _textures(state, writer, *, strict=False):
    from .unreal_textures import texture_dds

    used = set()
    total = 0
    for entry, material in writer.materials:
        try:
            facts = state.reader.facts(material) if material else None
            base = state.diffuse(material, facts) if facts else None
            keys = {"diffuse": state.texture_key(material, base) if base else None,
                    "normal_map": state.normal_key(material) if material else None}
            textures = {}
            for role, key in keys.items():
                if not key or not key[0]:
                    continue
                try:
                    info = state.texture(*key)
                    data = state.normal_dds(info, *key) if role == "normal_map" else texture_dds(info, info["srgb"])
                    digest = hashlib.sha256(data).hexdigest()
                    file = f"Props/{digest[:32]}.dds"
                    if digest not in used:
                        if total + len(data) > 64 * 1024 * 1024:
                            raise ValueError("The prop texture budget is exhausted.")
                        (writer.library / file).write_bytes(data)
                        used.add(digest)
                        total += len(data)
                    textures[role] = dict(file=file, sha256=digest)
                except ExtractionCancelled:
                    raise
                except (OSError, ValueError, KeyError, TypeError) as error:
                    if strict:
                        raise
                    entry["texture_error"] = str(error) if isinstance(error, ValueError) else "The prop texture could not be read."
            if textures:
                entry["textures"] = textures
        except ExtractionCancelled:
            raise
        except (OSError, ValueError, KeyError, TypeError) as error:
            if strict:
                raise
            entry["texture_error"] = str(error) if isinstance(error, ValueError) else "The prop texture could not be read."


def trace_dependencies(client, found, spec, game, cancel):
    """Read the same mesh, animation and material dependencies on the full trace mount.

    Mesh metadata alone need not load material textures or animation bulk data. The selective
    mount must include those archives as well as the package identities discovered above.
    """
    directory = client.work / "prop-trace"
    (directory / "Props").mkdir(parents=True, exist_ok=True)
    materials = []
    def retire(files):
        for file in files:
            file.unlink(missing_ok=True)

    for mesh in sorted({row[0] for row in found.values()}):
        check_cancelled(cancel)
        retire(client.export("mesh", mesh, directory / "mesh", "ueformat"))
        files = client.export("json", mesh, directory / "metadata")
        exports = pipeline.document(files[0])
        retire(files)
        materials.extend(({}, material) for material in geometry._materials(exports).values())
    skeletons = set()
    for package, (_, skeleton, _) in sorted(found.items()):
        check_cancelled(cancel)
        retire(client.export("anim", package, directory / "anim", "psa"))
        if skeleton not in skeletons:
            retire(client.export("json", skeleton, directory / "skeleton"))
            skeletons.add(skeleton)
    if materials:
        state = archive_assets.AssetState(client, "", cancel, game, spec.base_color_parameter, spec.opacity_scalar,
                                          directory / "textures", spec=spec)
        _textures(state, SimpleNamespace(materials=materials, library=directory), strict=True)


def extract(*, client, skeleton, rig, prop_clips, library, cancel, prop_packages, spec, game, **_):
    """Bake paired tracks in component space or relative to a configured socket."""
    found, skipped = discover(client, prop_packages, spec.prop_folders, cancel)
    pairs, rejected = pair(found, prop_clips)
    skipped += rejected
    writer = geometry.Writer(library)
    grouped = defaultdict(list)
    for package, (mesh, owner, item, clip) in pairs.items():
        if owner.casefold() != skeleton.casefold():
            sockets = [(folder, socket) for folder, socket in spec.prop_animation_sockets if _in_folder(package, folder)]
            socket = max(sockets, key=lambda row: len(row[0]))[1] if sockets else None
            grouped[(mesh, socket or "", clip)].append((package, item))
        else:
            skipped.append(dict(source=package, reason="The prop uses the body Skeleton."))
    meshes = defaultdict(list)
    for (mesh, socket, clip), sequences in sorted(grouped.items()):
        if len(sequences) != 1:
            skipped.extend(dict(source=package, reason="Several prop sequences match the same mesh and body clip.")
                           for package, _ in sequences)
        else:
            package, item = sequences[0]
            meshes[(mesh, socket)].append((package, item, clip))
    socket_table = None
    for (mesh_package, socket), sequences in sorted(meshes.items()):
        check_cancelled(cancel)
        try:
            anchor, bone = np.eye(4), None
            if socket:
                if socket_table is None:
                    socket_table = nte_props.socket_table(client, skeleton, {}, cancel)
                bone, local = nte_props.resolve_socket(socket, socket_table, [b["name"] for b in rig["bones"]])
                anchor = np.asarray(pipeline.rest_worlds(rig["bones"], affine=True))[bone] @ local
            mesh, _exports, parts = geometry.mesh_parts(client, mesh_package, anchor)
            bones = mesh["bones"]
            if not 0 < len(bones) <= MAX_PROP_BONES:
                raise ValueError("The prop skeleton exceeds the viewer limit.")
            prepared, references, clip_by_package = {}, {}, {}
            for package, item, clip in sequences:
                check_cancelled(cancel)
                try:
                    prepared[package] = (*tracks.prepare(client, package, item, bones, references), None)
                    clip_by_package[package] = clip
                except ExtractionCancelled:
                    raise
                except (ValueError, KeyError, TypeError, OSError) as error:
                    skipped.append(dict(source=package, reason=str(error) if isinstance(error, ValueError) else "The prop animation could not be read."))
            entries, failures, extra = tracks.write_tracks(writer, prepared, bones, anchor, component=not socket)
            skipped.extend(dict(source=p, reason=reason) for p, reason in failures.items())
            # The viewer requires an explicit visibility window for every animated track.
            by_clip = {clip_by_package[p]: dict(entry, start=0.0, end=entry["duration"]) for p, entry in entries.items()}
            if by_clip:
                writer.add(mesh_package, parts, socket=bone, bone_count=len(bones), tracks=by_clip, **extra)
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
            skipped.append(dict(source=mesh_package, reason=str(error) if isinstance(error, ValueError) else "The prop mesh could not be read."))
    if writer.materials:
        state = archive_assets.AssetState(client, "", cancel, game, spec.base_color_parameter, spec.opacity_scalar,
                                          client.work / "prop-textures", spec=spec)
        _textures(state, writer)
    return writer.entries, skipped + writer.skipped
