"""Shared Unity character rig proof: Avatar families, native mesh placement and rig adoption.

Genshin and ZZZ prove captured meshes against the same Unity Avatar data. Controller,
clip and build code stays in game modules (``zzz_pipeline`` for ZZZ).
"""

import json
import re

import numpy as np

from app.assets.rig import validate_rig
from . import unity_index
from .native import humanoid_controls
from .pipeline import document, sub_skeleton_map
from .runtime import check_cancelled
from .unity_native import (avatar_bones, match_attachment_candidates, match_component_candidates,
                           mesh_placement_drift)


def _search_name(value):
    # Search tolerance is only candidate discovery. Geometry and inverse binds
    # establish identity before any skeleton or animation is adopted.
    return re.sub(r"[^a-z0-9]", "", value.lower()).replace("y", "i")


def family(name):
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
    families = {(row["cab"].casefold(), row["path_id"]): family(row["name"])
                for row in rows if row["type"] == "Avatar" and family(row["name"])}
    names = {}
    for row in rows:
        renderer = row.get("renderer") if row["type"] == "SkinnedMeshRenderer" else None
        if not isinstance(renderer, dict):
            continue
        pointer, path = renderer.get("avatar"), renderer.get("path")
        owner = (families.get((pointer["cab"].casefold(), pointer.get("path_id")))
                 if isinstance(pointer, dict) and isinstance(pointer.get("cab"), str) else None)
        name = path.rsplit("/", 1)[-1] if isinstance(path, str) else ""
        if owner and name:
            names.setdefault(owner, set()).add(name)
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
            times.append(unity_index.block_time(root, row))
            if times[-1] is None:
                return None
        newest.append(max(times))
    best = max(newest, default=None)
    if len(objects) != 1 or newest.count(best) != 1:
        return None
    return [item for item, time in zip(candidates, newest) if time == best]


def verify_candidates(client, captured, rows, query, cancel, *,
                      mesh_hint=None, label,
                      placement_tolerance=2e-4, shape_key=exact_shape, weight_drift=0.0, attachment_offset=0.0):
    if mesh_hint is None:
        by_name = mesh_name_hint(rows)

        def mesh_hint(_avatar_row, family, mesh_row):
            return by_name(family, mesh_row["name"])
    skinned = [part for part in captured if not part.get("weightless")]
    weightless_counts = [part["index_count"] for part in captured if part.get("weightless")]
    # Shapes only narrow candidates; every adopted part still needs proof.
    wanted = {shape_key((len(part["positions"]), part["index_count"])) for part in skinned}
    avatars = [row for row in rows if row["type"] == "Avatar" and family(row["name"])]
    named = [row for row in avatars if _search_name(query) in _search_name(row["name"])] if query else []
    if not named:
        meshes = [row for row in rows if row["type"] == "Mesh" and any(shape_key(s) in wanted for s in row.get("shape") or [])]
        scores = {}
        for avatar in avatars:
            avatar_family = family(avatar["name"])
            shapes = {shape_key(shape) for mesh in meshes if mesh_hint(avatar, avatar_family, mesh) for shape in mesh.get("shape") or []}
            scores[avatar_family] = sum(count for vertices, count in wanted & shapes)
        best = max(scores.values(), default=0)
        named = [avatar for avatar in avatars if best and scores[family(avatar["name"])] == best]
    if not 1 <= len(named) <= 32:
        raise ValueError(f"Enter the character's game name to narrow the {label} Avatar search.")
    candidates = []
    seen_avatars = {}

    def shape_wanted(shape):
        # A weightless attachment may draw only part of its native section.
        return shape_key(shape) in wanted or any(shape[1] >= count for count in weightless_counts)

    for avatar_row in sorted(named, key=unity_index.identity):
        check_cancelled(cancel)
        avatar_family = family(avatar_row["name"])
        mesh_rows = [row for row in rows if row["type"] == "Mesh" and mesh_hint(avatar_row, avatar_family, row)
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
        avatar_key = avatar_family, avatar_content
        if avatar_key in seen_avatars:
            seen_avatars[avatar_key].add(unity_index.identity(avatar_row))
            continue
        seen_avatars[avatar_key] = {unity_index.identity(avatar_row)}
        placements = []
        for mesh_row in sorted(mesh_rows, key=unity_index.identity):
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
                    group["sources"].add(unity_index.identity(mesh_row))
                    group["native"].setdefault(number, []).append(dict(row=mesh_row, mesh=mesh, signs=signs, vertices=vertices))
        for group in placements:
            matches = {number: value for number, value in group["matches"].items() if number not in group["ambiguous"]}
            # Weightless attachments follow a placement that a skinned palette has proven.
            if any("attachment" not in value for value in matches.values()):
                rig = _rig(avatar, group["basis"], [matches[i] for i in sorted(matches)])
                score = sum(captured[i]["index_count"] for i in matches)
                candidates.append(dict(rig=rig, avatar=avatar, family=avatar_family, score=score, matched=matches,
                                       model=avatar_row["name"].endswith("_ModelAvatar"),
                                       source=unity_index.identity(avatar_row), meshes=sorted(group["sources"]),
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
            unity_index.identity(row): row for row in avatars})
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
