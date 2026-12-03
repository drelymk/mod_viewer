"""ZZZ adapter for the existing staged Asset rig/animation extraction workflow."""

import hashlib
import json
from pathlib import Path
import re

import numpy as np

from app.assets import animation_keys
from app.assets.animations import compact_clip, read_clip
from app.assets.rig import validate_rig
from . import animator_sequences, zzz_animation, zzz_index, zzz_layers, zzz_morphs, zzz_props, zzz_siblings
from .native import humanoid_controls
from .pipeline import MAX_LIBRARY_BYTES, manifest_props, report_props, clip_id, document, preserve_library, reusable_clip_key, sub_skeleton_map, write_document
from .runtime import ExtractionCancelled, check_cancelled, clear_samples
from .zzz_native import (avatar_bones, capture, match_attachment_candidates, match_component_candidates,
                         mesh_placement_drift)


def _search_name(value):
    # Search tolerance is only candidate discovery. Geometry and inverse binds
    # establish identity before any skeleton or animation is adopted.
    return re.sub(r"[^a-z0-9]", "", value.lower()).replace("y", "i")


def _family(name):
    for suffix in ("_ModelAvatar", "_Avatar"):
        if name.startswith("Avatar_") and name.endswith(suffix):
            return name[:-len(suffix)]
    return ""


def _hint_prefixes(family):
    """Case-folded mesh name prefixes a family's name hint accepts (empty for a family without a character stem)."""
    character = re.sub(r"^Avatar_(?:(?:Female|Male)_)?(?:Size\d+|Type\d+)_", "", family)
    if character == family:
        return ()
    stem = character.split("_", 1)[0]
    # A body Avatar may also own meshes named for its child prop/variant family.
    # Name hints must not exclude those meshes before native ownership proof.
    return (stem + "_").casefold(), ("SeparateMesh_" + family + "_").casefold()


def _mesh_family_hint(family, name):
    """Discover both exported Unity mesh naming forms; this is never binding proof."""
    return family + "_Model_" in name or name.casefold().startswith(_hint_prefixes(family))


def renderer_mesh_names(rows):
    """Mesh names drawn by renderers on each family's Avatars, as ``{family: {name}}``.

    A character's meshes may carry another stem than its Avatar (an internal or earlier name),
    so the Avatar's own renderers are the evidence for names the Avatar-name hint cannot reach.
    Like the hint, this only discovers candidates; native proof still binds them.
    """
    families = {(row["cab"].casefold(), row["path_id"]): _family(row["name"])
                for row in rows if row["type"] == "Avatar" and _family(row["name"])}
    names = {}
    for row in rows:
        renderer = row.get("renderer") if row["type"] == "SkinnedMeshRenderer" else None
        if not isinstance(renderer, dict):
            continue
        pointer, path = renderer.get("avatar"), renderer.get("path")
        family = (families.get((pointer["cab"].casefold(), pointer.get("path_id")))
                  if isinstance(pointer, dict) and isinstance(pointer.get("cab"), str) else None)
        name = path.rsplit("/", 1)[-1] if isinstance(path, str) else ""
        if family and name:
            names.setdefault(family, set()).add(name)
    return names


def mesh_name_hint(rows):
    """A ``(family, mesh name)`` predicate: the family's name hint, or a mesh its renderers draw."""
    drawn = renderer_mesh_names(rows)
    return lambda family, name: _mesh_family_hint(family, name) or name in drawn.get(family, ())


def family_hints(families):
    """A mesh name predicate equal to any of ``families``' :func:`_mesh_family_hint`, in one pass per name."""
    markers = tuple(family + "_Model_" for family in families)
    prefixes = tuple(prefix for family in families for prefix in _hint_prefixes(family))
    return lambda name: name.casefold().startswith(prefixes) or any(marker in name for marker in markers)


def _root_transform(matrix):
    scales = np.linalg.norm(matrix[:3, :3], axis=0)
    if np.linalg.det(matrix[:3, :3]) < 0:
        scales[0] *= -1
    rotation = matrix[:3, :3] / scales
    if (not np.isfinite(matrix).all() or np.min(np.abs(scales)) < 1e-6
            or not np.allclose(rotation.T @ rotation, np.eye(3), rtol=0, atol=2e-4)):
        raise ValueError("The mesh-to-Avatar basis contains unsupported shear.")
    # Stable matrix -> quaternion conversion without a separate math dependency.
    candidates = [1 + rotation[0, 0] - rotation[1, 1] - rotation[2, 2],
                  1 - rotation[0, 0] + rotation[1, 1] - rotation[2, 2],
                  1 - rotation[0, 0] - rotation[1, 1] + rotation[2, 2], 1 + np.trace(rotation)]
    axis = int(np.argmax(candidates))
    q = np.zeros(4)
    q[axis] = np.sqrt(max(0, candidates[axis])) / 2
    d = 4 * q[axis]
    if axis == 3:
        q[:3] = [rotation[2, 1] - rotation[1, 2], rotation[0, 2] - rotation[2, 0], rotation[1, 0] - rotation[0, 1]]
        q[:3] /= d
    else:
        b, c = (axis + 1) % 3, (axis + 2) % 3
        q[b] = (rotation[axis, b] + rotation[b, axis]) / d
        q[c] = (rotation[axis, c] + rotation[c, axis]) / d
        q[3] = (rotation[c, b] - rotation[b, c]) / d
    q /= np.linalg.norm(q)
    return dict(name="mesh-space", parent=-1, translation=matrix[:3, 3].tolist(), rotation=q.tolist(), scale=scales.tolist())


def _rig(avatar, basis, palettes):
    bones = [_root_transform(basis)]
    bones += [{**bone, "parent": bone["parent"] + 1} for bone in avatar_bones(avatar)]
    raw = dict(format="mod-viewer-rig", version=2, coordinate_space="asset", bones=bones,
               components=palettes, skin_bindings=[])
    # Reuse the hierarchy-checked humanoid mapping after adapting Biped spelling.
    semantic_bones = [{**bone, "name": bone["name"].rsplit("/", 1)[-1].replace(" ", "")} for bone in bones]
    controls = humanoid_controls({"bones": semantic_bones})
    if controls:
        raw["humanoid_controls"] = controls
    return validate_rig(raw)


def exact_shape(shape):
    """ZZZ submesh vertex counts equal the captured component's referenced vertices."""
    return tuple(shape)


def index_shape(shape):
    """Overlapping submesh vertex ranges leave only the index count comparable."""
    return None, shape[1]


def _skinning_bones(candidate):
    """Rig ordinals of the proven palette bones and all of their ancestors."""
    bones, found = candidate["rig"]["bones"], set()
    for palette in candidate["matched"].values():
        for bone in palette["bone_map"].values():
            while bone >= 0 and bone not in found:
                found.add(bone)
                bone = bones[bone]["parent"]
    return found


def _unified_candidate(candidates):
    """The largest candidate when every other one is a proven equivalent sub-skeleton, else None."""
    largest = min(candidates, key=lambda item: (-len(item["rig"]["bones"]), item["source"]))
    for item in candidates:
        # The animation Avatar drives a model Avatar's mesh. Unskinned model helpers
        # (such as effect anchors) may keep their own rest, but every name, the
        # hierarchy and each skinning bone's reference world must still agree.
        worlds = _skinning_bones(item) if item["model"] and not largest["model"] else None
        mapping = sub_skeleton_map(largest["rig"], item["rig"], affine=True, worlds_for=worlds)
        if mapping is None:
            return None
        primary = largest["matched"]
        if set(item["matched"]) != set(primary) or any(
                {key: mapping[value] for key, value in palette["bone_map"].items()} != primary[number]["bone_map"]
                for number, palette in item["matched"].items()):
            return None
    # Equal native copies can differ by float serialization noise. The existing
    # hierarchy/world/palette proof establishes equivalence; exact JSON equality
    # would reject equivalent copies. Animation family ownership must still agree.
    return largest if len({item["family"] for item in candidates}) == 1 else None


def _newest_block_version(root, candidates, avatar_rows):
    """Keep the candidate whose copy lives in the most recently written block of one Avatar object.

    Returns None unless every copy is the same Avatar object (CAB and path id), each block time is
    readable, and exactly one candidate holds the newest block."""
    objects, newest = set(), []
    for item in candidates:
        times = []
        for identity in item["avatar_copies"]:
            row = avatar_rows[identity]
            objects.add((row["cab"], row["path_id"]))
            times.append(zzz_index.block_time(root, row))
            if times[-1] is None:
                return None
        newest.append(max(times))
    best = max(newest, default=None)
    if len(objects) != 1 or newest.count(best) != 1:
        return None
    return [item for item, time in zip(candidates, newest) if time == best]


def verify_candidates(client, captured, rows, query, cancel, *,
                      mesh_hint=None, label="ZZZ",
                      placement_tolerance=2e-4, shape_key=exact_shape, weight_drift=0.0, attachment_offset=0.0):
    if mesh_hint is None:
        by_name = mesh_name_hint(rows)

        def mesh_hint(_avatar_row, family, mesh_row):
            return by_name(family, mesh_row["name"])
    skinned = [part for part in captured if not part.get("weightless")]
    weightless_counts = [part["index_count"] for part in captured if part.get("weightless")]
    # Shapes only narrow candidates; every adopted part still needs proof.
    wanted = {shape_key((len(part["positions"]), part["index_count"])) for part in skinned}
    avatars = [row for row in rows if row["type"] == "Avatar" and _family(row["name"])]
    named = [row for row in avatars if _search_name(query) in _search_name(row["name"])] if query else []
    if not named:
        meshes = [row for row in rows if row["type"] == "Mesh" and any(shape_key(s) in wanted for s in row.get("shape") or [])]
        scores = {}
        for avatar in avatars:
            family = _family(avatar["name"])
            shapes = {shape_key(shape) for mesh in meshes if mesh_hint(avatar, family, mesh) for shape in mesh.get("shape") or []}
            scores[family] = sum(count for vertices, count in wanted & shapes)
        best = max(scores.values(), default=0)
        named = [avatar for avatar in avatars if best and scores[_family(avatar["name"])] == best]
    if not 1 <= len(named) <= 32:
        raise ValueError(f"Enter the character's game name to narrow the {label} Avatar search.")
    candidates = []
    seen_avatars = {}

    def shape_wanted(shape):
        # A weightless attachment may draw only part of its native section.
        return shape_key(shape) in wanted or any(shape[1] >= count for count in weightless_counts)

    for avatar_row in sorted(named, key=zzz_index.identity):
        check_cancelled(cancel)
        family = _family(avatar_row["name"])
        mesh_rows = [row for row in rows if row["type"] == "Mesh" and mesh_hint(avatar_row, family, row)
                     and not re.search(r"_LOD[1-9]", row["name"], re.I)
                     and (row.get("shape") is None or any(shape_wanted(shape) for shape in row["shape"]))]
        if not mesh_rows:
            continue
        if len(mesh_rows) > 128:
            raise ValueError("The character has too many native mesh variants to verify uniquely.")
        avatar = client.read(avatar_row)
        # Humanoid data is not part of skeleton/palette identity.
        avatar_content = json.dumps({key: value for key, value in avatar.items() if key != "human"},
                                    sort_keys=True, separators=(",", ":"))
        avatar_key = family, avatar_content
        if avatar_key in seen_avatars:
            seen_avatars[avatar_key].add(zzz_index.identity(avatar_row))
            continue
        seen_avatars[avatar_key] = {zzz_index.identity(avatar_row)}
        placements = []
        for mesh_row in sorted(mesh_rows, key=zzz_index.identity):
            check_cancelled(cancel)
            mesh = client.read(mesh_row)
            if not mesh.get("bone_hashes"):
                continue
            placed = mesh_placement_drift(mesh, avatar, placement_tolerance)
            if placed is None:
                continue
            bone_map, placement, posed = placed
            native_cache = {}
            for number, part in enumerate(captured):
                if part.get("weightless"):
                    found = match_attachment_candidates(part, mesh, attachment_offset)
                elif any(section["count"] == part["index_count"] for section in mesh["sections"]):
                    found = match_component_candidates(part, mesh, weight_drift, native_cache)
                else:
                    continue
                for palette, signs, vertices, *attachment in found:
                    conversion = np.diag([*signs, 1]) @ np.linalg.inv(placement)
                    group = next((item for item in placements if np.allclose(item["basis"], conversion, rtol=0, atol=placement_tolerance)), None)
                    if group is None:
                        group = dict(basis=conversion, matches={}, ambiguous=set(), sources=set(), native={}, posed=set())
                        placements.append(group)
                    group["posed"].update(avatar["bones"][bone]["path"].rsplit("/", 1)[-1] for bone in posed)
                    result = {key: value for key, value in part.items() if key not in
                              ("positions", "normals", "uv", "indices", "blends", "source_vertices", "source_vertex_count",
                               "blend_sha256", "weightless")}
                    result["bone_map"] = {key: bone_map[value] + 1 for key, value in palette.items()}
                    if attachment:
                        result["attachment"] = attachment[0]
                    if number in group["matches"] and group["matches"][number] != result:
                        group["ambiguous"].add(number)
                    group["matches"][number] = result
                    group["sources"].add(zzz_index.identity(mesh_row))
                    group["native"].setdefault(number, []).append(dict(row=mesh_row, mesh=mesh, signs=signs, vertices=vertices))
        for group in placements:
            matches = {number: value for number, value in group["matches"].items() if number not in group["ambiguous"]}
            # Weightless attachments follow a placement that a skinned palette has proven.
            if any("attachment" not in value for value in matches.values()):
                rig = _rig(avatar, group["basis"], [matches[i] for i in sorted(matches)])
                score = sum(captured[i]["index_count"] for i in matches)
                candidates.append(dict(rig=rig, avatar=avatar, family=family, score=score, matched=matches,
                                       model=avatar_row["name"].endswith("_ModelAvatar"),
                                       source=zzz_index.identity(avatar_row), meshes=sorted(group["sources"]),
                                       avatar_copies=seen_avatars[avatar_key], posed=sorted(group["posed"]),
                                       native={i: group["native"][i] for i in matches}))
    if not candidates:
        raise ValueError(f"No {label} mesh could be verified against the captured triangles, UVs, weights and Avatar inverse binds.")
    best = max(item["score"] for item in candidates)
    best_candidates = [item for item in candidates if item["score"] == best]
    largest = _unified_candidate(best_candidates)
    if largest is None:
        # An install can keep an outdated block beside the current one, so one Avatar object has
        # several native versions. Only the most recently written block's version is current.
        current = _newest_block_version(getattr(client, "root", None), best_candidates, {
            zzz_index.identity(row): row for row in avatars})
        largest = _unified_candidate(current) if current else None
        best_candidates = current or best_candidates
    if largest is None:
        raise ValueError(f"The matching {label} skeleton is ambiguous. Existing Asset files were preserved.")
    largest["avatar_sources"] = set().union(*(item["avatar_copies"] for item in best_candidates))
    return largest


def adopt_rig(asset, chosen, captured):
    """Adopt the proven rig against the saved Asset Rig.json without changing its identity."""
    rig = chosen["rig"]
    previous = None
    if (asset / "Rig.json").is_file():
        try:
            previous = validate_rig(document(asset / "Rig.json"))
        except (ValueError, KeyError, TypeError):
            pass
    # Equivalent native copies and bind calculations can introduce float noise.
    # Keep the saved reference only when every joint retains its index, induced
    # hierarchy and proven reference world, so compatible clips retain identity.
    if previous and len(previous["bones"]) == len(rig["bones"]):
        mapping = sub_skeleton_map(previous, rig, affine=True)
        if mapping == list(range(len(rig["bones"]))):
            rig = validate_rig({**rig, "bones": previous["bones"]})
    # Exact captured float Blend fingerprints allow unchanged mod weight streams
    # to reuse the proven palette. Preserve compatible explicitly authored profiles.
    profiles, ambiguous = {}, set()
    for number, palette in chosen["matched"].items():
        if "attachment" in palette:
            continue  # A weightless attachment has no Blend stream for mods to reuse.
        digest = captured[number]["blend_sha256"]
        mapping = profiles.setdefault(digest, {})
        for key, bone in palette["bone_map"].items():
            if key in mapping and mapping[key] != bone:
                # Identical Blend bytes (typically rigid single-joint streams) skin different
                # parts to different bones, so the stream cannot identify one palette: no
                # reusable profile. Each component keeps its own proven palette.
                ambiguous.add(digest)
            mapping.setdefault(key, bone)
    for digest in ambiguous:
        del profiles[digest]
    raw = {**rig, "skin_bindings": [dict(sha256=digest, encoding="gimi_f32_u32_4", bone_map=mapping)
                                  for digest, mapping in profiles.items()]}
    if previous and previous["bones"] == rig["bones"]:
        if previous.get("humanoid_controls"):
            raw["humanoid_controls"] = previous["humanoid_controls"]
        identities = {(p["sha256"], p["encoding"]) for p in raw["skin_bindings"]}
        raw["skin_bindings"] += [p for p in previous["skin_bindings"] if (p["sha256"], p["encoding"]) not in identities]
    rig = validate_rig(raw)
    return rig, previous


MAX_CONTROLLERS = 16


def _controller_label(family, name):
    """The suffix naming a character controller (``""`` for battle), or None for another character's.

    Controller names drop the family's internal underscores (``Name_Variant`` clips use
    ``NameVariant_Controller``), so names are compared without them, ending on a token
    boundary. Names only pick candidates; clips still bind through converted pointers.
    """
    compact, position = family.replace("_", ""), 0
    for matched, character in enumerate(name):
        if position == len(compact):
            break
        if character != "_":
            if character != compact[position]:
                return None
            position += 1
    else:
        matched = len(name)
    tokens = name[matched:].split("_")
    if position != len(compact) or tokens[0] or "Controller" not in tokens:
        return None
    return "_".join(token for token in tokens if token and token != "Controller")


def _controller_clips(client, index, keys, pointers, cancel):
    """{controller key: converted clip ids its states' motion leaves play} for the indexed, readable keys.

    A key is (CAB casefold, PathID); ``pointers`` maps a clip's (CAB casefold, PathID) to the
    converted ``(key, duration)`` values it contributes to. Index copies of one controller share
    one read; a controller that is not indexed or cannot be read is left out.
    """
    wanted, copies = set(keys), {}
    for row in index:
        if row["type"] == "AnimatorController" and (row["cab"].casefold(), row["path_id"]) in wanted:
            copies.setdefault((row["cab"].casefold(), row["path_id"]), []).append(row)
    result = {}
    for key in sorted(copies):
        rows = sorted(copies[key], key=zzz_index.identity)
        check_cancelled(cancel)
        try:
            controller = client.read(rows[0])
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError):
            continue
        played = set()
        states = controller.get("states") if isinstance(controller, dict) else None
        for state in states if isinstance(states, list) else []:
            motions = state.get("motions") if isinstance(state, dict) else None
            for motion in motions if isinstance(motions, list) else []:
                leaves = motion.get("leaves") if isinstance(motion, dict) else None
                for leaf in leaves if isinstance(leaves, list) else []:
                    if isinstance(leaf, dict) and isinstance(leaf.get("cab"), str) and type(leaf.get("path_id")) is int:
                        played.update(clip[0] for clip in pointers.get((leaf["cab"].casefold(), leaf["path_id"]), ()))
        result[key] = played
    return result


def _family_controllers(client, index, family, cancel):
    """The readable controllers of the character's family (battle, then suffixed ones), as ``dict(label, controller)``.

    Index copies of one controller (the same CAB and PathID in several blocks) are one object;
    different objects sharing a name are never guessed between.
    """
    named = {}
    for row in index:
        label = _controller_label(family, row["name"]) if row["type"] == "AnimatorController" else None
        if label is not None:
            named.setdefault((label, row["name"]), []).append(row)
    result = []
    for label, name in sorted(named)[:MAX_CONTROLLERS]:
        rows = sorted(named[(label, name)], key=zzz_index.identity)
        if len({(row["cab"].casefold(), row["path_id"]) for row in rows}) != 1:
            continue
        check_cancelled(cancel)
        try:
            controller = client.read(rows[0])
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(controller, dict):
            result.append(dict(label=label, name=name, controller=controller))
    return result


def _sequences(controllers, pair_states):
    """Authored sequences of the character's controllers (battle, then suffixed ones).

    ``pair_states[n]`` maps the plain states of controller ``n`` to the sets of converted clips of
    their body and skin clip pair; a controller whose layers were not paired has no sequences.
    """
    result, seen, total = [], set(), 0
    for number, entry in enumerate(controllers):
        if number not in pair_states:
            continue
        # A state whose clip pair has block copies converting differently stays unresolved.
        steps = {state: next(iter(values)) for state, values in pair_states[number].items() if len(values) == 1}
        label = entry["label"]
        for item in animator_sequences.derive(entry["controller"], steps, animator_sequences.FRAME_COUNT,
                                              f"{label} · " if label else ""):
            if item["id"] in seen or total + len(item["steps"]) > animator_sequences.MAX_SEQUENCE_TOTAL_STEPS:
                continue
            seen.add(item["id"])
            total += len(item["steps"])
            result.append(item)
            if len(result) == animator_sequences.MAX_SEQUENCES:
                return result
    return result


def _discard_clip(library, entries, existing, source):
    """Remove a clip an earlier extraction wrote (owned by ``source``) that this one now rejects."""
    for key in [key for key, metadata in existing.items() if metadata.get("source") == source]:
        entry, metadata = entries.pop(key), existing.pop(key)
        for name in (entry["file"], metadata["data_file"]):
            if not any(name in (other["file"], existing[other_key]["data_file"]) for other_key, other in entries.items()):
                (library / name).unlink(missing_ok=True)


def _convert_job(client, job, rig, avatar, morphs, companions=(), skinned=frozenset()):
    """Convert one body clip row with its skin-layer clip row and sibling outfit clips.

    ``companions`` are candidate sibling clip rows. Those that complement the body clip (see
    :func:`zzz_animation.companion_mask`) supply the bones it leaves unkeyed, unless two of
    them drive the same bones (ambiguous), which uses none. Returns ``(result, layered,
    companion rows)`` where ``result`` is :func:`zzz_animation.convert`'s tuple.
    """
    try:
        body = client.read(job["body"])
        skin = client.read(job["skin"]) if job["skin"] is not None else None
        if skin is not None and not zzz_animation.has_curves(skin):
            skin = None  # An empty skin clip leaves the body motion unchanged.
        found, hash_to_bone = [], zzz_animation.hash_bones(avatar)
        for row in companions:
            try:
                clip = client.read(row)
                paths = zzz_animation.companion_mask(body, skin, job["mask"], clip, hash_to_bone, skinned)
            except (ValueError, KeyError, TypeError):
                continue  # An unreadable sibling clip leaves the body clip as it is.
            if paths is not None:
                found.append((row, clip, paths))
        if sum(len(paths) for _row, _clip, paths in found) != len(frozenset().union(*(paths for _row, _clip, paths in found))):
            found = []

        def convert():
            return zzz_animation.convert(body, client.work, rig, avatar, morphs, layer=skin, mask=job["mask"],
                                         max_unresolved=job["unresolved"],
                                         companions=[(clip, paths) for _row, clip, paths in found])
        result = convert()
        if found:
            # Only one of several outfits standing in one place is drawn, so those siblings are not added.
            own = [{hash_to_bone[path] for path in paths} for _row, _clip, paths in found]
            body_bones = set(result[5]).difference(*own)
            apart = [item for item, bones in zip(found, own)
                     if zzz_siblings.stands_apart(rig, result[0], result[1], body_bones, bones)]
            if len(apart) != len(found):
                found = apart
                result = convert()
        return result, skin is not None, [row for row, _clip, _paths in found]
    finally:
        # Sample buffers belong to a single clip.
        clear_samples(client.work)


def _paired_jobs(controllers, index):
    """Conversion jobs for every controller's paired states, plus the plain states each job plays.

    A job is one body clip row and its skin clip row (a clip with copies in several blocks gives
    one job per combination, as unproven copies stay separate clips). Returns ``(jobs, pair_states,
    skipped)``; ``pair_states[n]`` (filled while converting) exists only for controllers whose
    layers were paired. A job repeating across controllers (same rows and mask) is converted once.
    """
    lookup = zzz_layers.clip_lookup(index)
    jobs, job_index, pair_states, skipped = [], {}, {}, []
    for number, entry in enumerate(controllers):
        label = entry["name"]
        try:
            layer = zzz_layers.skin_layer(entry["controller"])
            pairs, pair_skipped = zzz_layers.state_pairs(entry["controller"], lookup, layer)
        except ValueError as error:
            skipped.append(dict(name=label, reason=str(error)))
            continue
        skipped += [{**item, "name": f"{label} / {item['name']}"} for item in pair_skipped]
        pair_states[number] = {}
        mask = zzz_layers.mask_hashes(layer)
        for pair in pairs:
            for body in pair["body"]:
                for skin in pair["skin"] or (None,):
                    key = zzz_index.identity(body), skin and zzz_index.identity(skin), mask if skin else frozenset()
                    job = job_index.get(key)
                    if job is None:
                        job = job_index[key] = dict(body=body, skin=skin, mask=key[2], states=[],
                                                    unresolved=zzz_animation.MAX_PAIRED_UNRESOLVED_TRACKS)
                        jobs.append(job)
                    job["states"] += [(number, state) for state in pair["state_indices"]]
    return jobs, pair_states, skipped


def build(client, root, record, output, query, progress, cancel, index=None):
    captured, fingerprints = capture(root, record)
    if index is None:
        index = zzz_index.scan(client, client.root, progress, cancel)
    progress("search", 0, 0)
    chosen = verify_candidates(client, captured, index, query, cancel)
    avatar = chosen["avatar"]
    progress("rig", 1, 1)
    asset, output = Path(root) / record["path"], Path(output)
    library = output / "Animation"
    library.mkdir(parents=True)
    rig, previous = adopt_rig(asset, chosen, captured)
    validated_morphs = set()
    entries = preserve_library(asset, library, rig, previous, validated_morphs=validated_morphs)
    existing = {key: document(library / entry["file"]) for key, entry in entries.items()}
    facial = zzz_morphs.prepare(chosen, captured, index)
    # An install keeps outdated block copies of a clip beside the patched one the game plays.
    outdated = zzz_index.outdated_copies(getattr(client, "root", None), [row for row in index if row["type"] == "AnimationClip"])
    rows = [row for row in index if row["type"] != "AnimationClip" or zzz_index.identity(row) not in outdated]
    for source in sorted(outdated):
        _discard_clip(library, entries, existing, source)
    clips = [row for row in rows if row["type"] == "AnimationClip" and row["name"].startswith(chosen["family"] + "_Ani_")]
    if not clips or len(clips) > 4096:
        raise ValueError("No bounded character animation set was found for the verified ZZZ Avatar.")
    # The controllers play body clips (often the base outfit's) under the family's masked skin
    # layer, so clips come from paired states first; family clips no state pairs convert on their own.
    controllers = _family_controllers(client, index, chosen["family"], cancel)
    jobs, pair_states, skipped = _paired_jobs(controllers, rows)
    used = {zzz_index.identity(row) for job in jobs for row in (job["body"], job["skin"]) if row is not None}
    for row in clips:
        if zzz_index.identity(row) not in used:
            jobs.append(dict(body=row, skin=None, mask=frozenset(), unresolved=None, states=[]))
    if len(jobs) > 4096:
        raise ValueError("No bounded character animation set was found for the verified ZZZ Avatar.")
    # A clip keying no bone any captured mesh is skinned to (a companion's own bones) moves nothing of the model.
    skinned = {bone for palette in rig["components"] for bone in palette["bone_map"].values()}
    # Sibling outfits of the prefab (another family's renderers on skeletons this family's clips never key).
    companions = zzz_siblings.Companions(rows, zzz_siblings.avatar_families(rows, _family), chosen["family"],
                                         [rig["bones"][bone]["name"] for bone in sorted(skinned)])
    imported, provenance, seen, claimed = 0, [], {}, set()
    # (CAB casefold, PathID) -> the (clip key, duration) values of the converted clips a clip takes part in.
    pointers = {}
    for number, job in enumerate(jobs):
        progress("convert", number, len(jobs))
        check_cancelled(cancel)
        skin = job["skin"]
        name = (skin or job["body"])["name"]
        if skin:
            # The skin clip's own identity keeps a re-extraction replacing its earlier skin-only clip.
            source = zzz_index.identity(skin)
            if source in claimed:
                source = zzz_layers.pair_source(job)
            claimed.add(source)
        else:
            source = zzz_index.identity(job["body"])
        try:
            (binary, frames, duration, unsupported, morph, keyed, root_motion), layered, siblings = _convert_job(
                client, job, rig, avatar, facial["bindings"], companions.candidates(job["body"]["name"]), skinned)
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError) as error:
            reason = str(error) if isinstance(error, ValueError) else "Unsupported or incompatible native clip."
            skipped.append(dict(source=source, name=name, reason=reason))
            continue
        if skinned.isdisjoint(keyed):
            skipped.append(dict(source=source, name=name, reason="The clip moves no bone the model's meshes use."))
            _discard_clip(library, entries, existing, source)
            continue
        digest = hashlib.sha256(binary).hexdigest()
        duplicate = name, digest
        if duplicate in seen:
            value = seen[duplicate]
        else:
            key = reusable_clip_key(entries, existing, source, name, {digest})
            if key is None:
                key = clip_id(name, source, set(entries))
                if (library / (key + ".json")).exists() or (library / (key + ".bin")).exists():
                    raise ValueError("Extracted clips conflict with preserved user files.")
            # Bones no track writes hold their rest row; store them once instead of in every frame.
            compact = compact_clip(binary, frames, len(rig["bones"]), keyed)
            if compact is not None:
                binary = compact
            metadata = dict(format="mod-viewer-animation", version=2, coordinate_space="asset", layout="frame-major-tqs-f32le",
                            skeleton_id=rig["id"], frame_count=frames, bone_count=len(rig["bones"]), duration=duration,
                            data_file=key + ".bin", sha256=hashlib.sha256(binary).hexdigest(), source=source,
                            omitted_non_transform_channels=unsupported, keyed_bones=keyed,
                            **({"storage": "keyed"} if compact is not None else {}))
            if layered:
                metadata["layers"] = dict(body_source=zzz_index.identity(job["body"]), body_name=job["body"]["name"],
                                          skin_source=zzz_index.identity(skin), skin_name=skin["name"],
                                          mask_bones=len(job["mask"]))
            if siblings:
                metadata["companions"] = [dict(source=zzz_index.identity(row), name=row["name"]) for row in siblings]
            if morph:
                metadata["morphs"] = zzz_morphs.export_glb(facial, morph, frames, duration, library)
                metadata["blend_shape_clamp"] = morph["clamp"]
            if root_motion:
                metadata["root_motion"] = root_motion
            (library / (key + ".bin")).write_bytes(binary)
            write_document(library / (key + ".json"), metadata, 1024 * 1024)
            entry = dict(id=key, name=name[:128], file=key + ".json", duration=duration)
            read_clip(str(library), entry, rig, validated_morphs=validated_morphs)
            entries[key], existing[key] = entry, metadata
            value = seen[duplicate] = (key, duration)
            provenance.append(dict(id=key, source=source, omitted_non_transform_channels=unsupported,
                                   facial_glb=metadata.get("morphs", {}).get("file")))
            imported += 1
            if len(entries) > 1024 or sum(file.stat().st_size for file in library.rglob("*") if file.is_file()) > MAX_LIBRARY_BYTES:
                raise ValueError("The extracted animation library exceeds its size limit.")
        for row in (job["body"], skin):
            if row is None:
                continue
            pointers.setdefault((row["cab"].casefold(), row["path_id"]), set()).add(value)
        for position, state in job["states"]:
            pair_states[position].setdefault(state, set()).add(value)
    if not imported:
        raise ValueError("No compatible ZZZ animation clips could be converted. Existing Asset files were preserved.")
    sequences = _sequences(controllers, pair_states)
    # Weapons the capture never drew; a failure leaves the clips unaffected.
    props, skipped_props, prop_error = [], [], None
    try:
        # Each prop's clip windows come from the clips just written (validated again on read).
        written = ((key, *read_clip(str(library), entry, rig, validated_morphs=validated_morphs))
                   for key, entry in entries.items())
        props, skipped_props = zzz_props.extract(
            client, chosen, rig, index, library, cancel,
            lambda family, row, named=mesh_name_hint(index): named(family, row["name"]),
            captured, asset, clips=written, alternates=True,
            controller_clips=lambda keys: _controller_clips(client, index, keys, pointers, cancel))
    except ExtractionCancelled:
        raise
    except (ValueError, KeyError, TypeError, OSError) as error:
        prop_error = str(error) if isinstance(error, ValueError) else "The props could not be extracted."
    manifest = dict(format="mod-viewer-animations", version=1, skeleton_id=rig["id"],
                    clips=list(entries.values()), sequences=sequences,
                    runtime_bones=animation_keys.runtime_bones(rig, existing.values()))
    if props:
        manifest["props"] = manifest_props(props)
    write_document(library / "manifest.json", manifest, 1024 * 1024)
    write_document(output / "Rig.json", {key: value for key, value in rig.items() if key != "id"}, 2 * 1024 * 1024)
    report = dict(format="mod-viewer-rig-extraction", version=1, game="zzz", skeleton_id=rig["id"], skeleton=chosen["source"],
                  meshes=chosen["meshes"], proven_components=len(chosen["matched"]), unmatched_components=len(captured) - len(chosen["matched"]),
                  bones=len(rig["bones"]), clips=len(entries), imported=imported, secondary=0, sequences=len(sequences), skipped=len(skipped),
                  skipped_details=skipped, animations=provenance,
                  props=report_props(props),
                  skipped_props=skipped_props, **({"prop_error": prop_error} if prop_error else {}),
                  **({"posed_bones": chosen["posed"]} if chosen["posed"] else {}))
    write_document(output / "RigExtraction.json", report, 4 * 1024 * 1024)
    return report, fingerprints
