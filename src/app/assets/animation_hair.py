"""Conservative secondary-motion candidates for archive meshes."""

import json
import re

import numpy as np

from . import paths, rig as rig_assets

_HASH = re.compile(r"[0-9a-f]{8}")
_METADATA_LIMIT = 4 * 1024 * 1024
_ROTATION_TOLERANCE = np.cos(np.deg2rad(0.1) / 2)


def asset_motion_candidates(directory, playback_rig, hair_parent, game):
    """Recover verified palette evidence once for hair and dynamic chains."""
    file = paths.safe_asset_path(directory, "Rig.json") if directory else None
    if not file:
        return [], []
    try:
        # Use the same bounded validation as the rig admission path.
        captured = rig_assets.read_rig(file)
        if captured["id"] != playback_rig.get("id"):
            return [], []
        return candidates(directory, captured, hair_parent, game), dynamic_candidates(captured)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return [], []


def dynamic_candidates(rig):
    """Use the archive's dynamic-joint naming convention together with skin evidence.

    Require a chain attached to a non-dynamic joint. Protect humanoid controls
    and their ancestors even if they happen to have a dynamic name.
    """
    bones = rig["bones"]
    skinned = set()
    for part in [*rig.get("components", []), *rig.get("skin_bindings", [])]:
        mapping = part.get("bone_map", ())
        skinned.update(mapping.values() if isinstance(mapping, dict) else mapping)
    dynamic = {i for i, bone in enumerate(bones) if bone["name"].lower().startswith("dyn_")}
    protected = set(rig.get("humanoid_controls", {}).values())
    for i in reversed(range(len(bones))):
        parent = bones[i]["parent"]
        if i in protected and parent >= 0:
            protected.add(parent)
    selected = set()
    for i in dynamic & skinned - protected:
        branch = []
        while i in dynamic and i not in protected:
            branch.append(i)
            i = bones[i]["parent"]
        if i >= 0 and i not in dynamic:
            selected.update(branch)
    return sorted(selected)


def candidates(directory, rig, hair_parent, game):
    """Find hair-only branches rooted at a bone used by another mesh.

    Material ancestry and exact component ranges identify hair. A bone used by
    any other component, or an ancestor of one, is never simulated here.
    """
    if not directory or not hair_parent:
        return []
    hair, other, metadata = set(), set(), {}
    bones = rig["bones"]
    for part in rig.get("components", []):
        # Explicit metadata entries can distinguish alternate captured draw passes.
        # The hash-local metadata alone cannot prove their material identity.
        if part.get("metadata_file") is not None or part.get("metadata_entry") is not None:
            return []
        mapping = part.get("bone_map", ())
        mapped = set(mapping.values() if isinstance(mapping, dict) else mapping)
        key = part.get("geometry_hash")
        if not isinstance(key, str) or not _HASH.fullmatch(key):
            return []
        if key not in metadata:
            file = paths.safe_asset_path(directory, f"{key}/Metadata.json")
            try:
                with open(file, "rb") as stream:
                    data = stream.read(_METADATA_LIMIT + 1)
                doc = json.loads(data) if len(data) <= _METADATA_LIMIT else {}
                metadata[key] = (doc.get("components", []) if isinstance(doc, dict)
                                 and isinstance(doc.get("source"), dict) and doc["source"].get("game") == game else [])
            except (OSError, ValueError, TypeError, RecursionError):
                metadata[key] = []
        rows = metadata[key]
        ordinal = part.get("component_ordinal")
        row = rows[ordinal] if isinstance(rows, list) and type(ordinal) is int and 0 <= ordinal < len(rows) else None
        native = row.get("unreal") if isinstance(row, dict) else None
        parents = native.get("parents") if isinstance(native, dict) else None
        proven = (isinstance(row, dict) and row.get("index_offset") == part.get("first_index")
                  and row.get("index_count") == part.get("index_count")
                  and isinstance(parents, list) and hair_parent in parents)
        (hair if proven else other).update(mapped)
    # Alternate skin palettes can deform these bones too.
    for part in rig.get("skin_bindings", []):
        mapping = part.get("bone_map", ())
        other.update(mapping.values() if isinstance(mapping, dict) else mapping)
    if not hair or not other:
        return []
    protected = set(other)
    for index in reversed(range(len(bones))):
        parent = bones[index]["parent"]
        if index in protected and parent >= 0:
            protected.add(parent)
    selected = set()
    for index in hair - protected:
        branch = []
        while index >= 0 and index not in protected:
            branch.append(index)
            index = bones[index]["parent"]
        if index >= 0:
            selected.update(branch)
    # Unskinned terminal joints provide the direction for the last skinned link.
    parents = {bone["parent"] for bone in bones}
    selected.update(index for index, bone in enumerate(bones)
                    if bone["parent"] in selected and index not in parents and index not in protected)
    return sorted(selected)


def _stationary(data, frames, bones, width, candidates):
    """Return candidates with constant local tracks, excluding ancestors of moving candidates."""
    rows = np.frombuffer(data, "<f4", count=frames * bones * width).reshape(frames, bones, width)
    first = rows[0, candidates].astype(np.float64)
    moving = np.zeros(len(candidates), dtype=bool)
    for start in range(0, frames, 128):
        block = rows[start:start + 128, candidates].astype(np.float64)
        q, q0 = block[:, :, 3:7], first[:, 3:7]
        squared = np.sum(q * q, axis=2)
        norm = np.sqrt(squared) * np.linalg.norm(q0, axis=1)
        dot = np.abs(np.sum(q * q0, axis=2))
        linear = [0, 1, 2, *range(7, width)]
        changed = (~np.isfinite(block).all(axis=2) | (np.abs(squared - 1) > 0.001)
                   | (norm < 1e-8) | (dot < norm * _ROTATION_TOLERANCE)
                   | (np.abs(block[:, :, linear] - first[:, linear]) > 1e-4 + 1e-5 * np.abs(first[:, linear])).any(axis=2))
        moving |= changed.any(axis=0)
    blocked = {index for index, changed in zip(candidates, moving) if changed}
    return [index for index, changed in zip(candidates, moving) if not changed], blocked


def stationary_branches(data, frames, rig, width, candidates):
    """Keep stationary joints whose rotation cannot alter an authored moving descendant."""
    if not candidates:
        return []
    descendants = set(candidates)
    for i, bone in enumerate(rig["bones"]):
        if bone["parent"] in descendants:
            descendants.add(i)
    still, blocked = _stationary(data, frames, len(rig["bones"]), width, sorted(descendants))
    for index in reversed(range(len(rig["bones"]))):
        parent = rig["bones"][index]["parent"]
        if index in blocked and parent >= 0:
            blocked.add(parent)
    return sorted(set(candidates).intersection(still) - blocked)
