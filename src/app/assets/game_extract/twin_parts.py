"""A game prop that is the very model a mod already shows, and driving the mod's own part with it.

A mod may include a model the game also plays as a separate object (a held camera); drawing both
doubles it. When the mod's part registers onto the prop as one rigid body (same size, sub-millimetre
residual) and the prop's skin pairs each of the part's bones with one prop bone, the part can take the
prop's motion instead: each of its bones gets the prop bone's pose, composed with the registration.
"""

import numpy as np

from app.assets.game_extract.wuwa_blueprint_props import poses

MAX_VERTICES = 20000
ITERATIONS = 40
# Registration must leave an RMS residual of at most this fraction of the model's diagonal, and no vertex
# further than the second fraction, both ways round (one model matched 0.0004 and 0.004; others are far off).
MAX_RMS = 2e-3
MAX_RESIDUAL = 1.5e-2
# Sizes (RMS radius about the centre) of a model and its twin agree within this fraction.
MAX_SIZE_DIFFERENCE = 0.02
# A bone pairs with the prop bone holding at least this share of its weight.
MIN_PURITY = 0.7
# Where a prop's window begins or ends the part and the prop swap places: they must meet within this distance.
MAX_SEAM = 0.1
# A prop sits in the character's own space when the registration moves the part at most this far/angle.
SAME_SPACE_DISTANCE = 0.05
SAME_SPACE_ANGLE = np.radians(5.0)
BLOCK = 512


def _nearest(points, targets):
    """(index, distance) of the nearest ``targets`` row of each of ``points``."""
    squares = (targets ** 2).sum(1)
    index, distance = np.empty(len(points), int), np.empty(len(points))
    for start in range(0, len(points), BLOCK):
        block = points[start:start + BLOCK]
        d = (block ** 2).sum(1)[:, None] + squares[None] - 2 * block @ targets.T
        found = d.argmin(1)
        index[start:start + BLOCK], distance[start:start + BLOCK] = found, np.sqrt(np.maximum(d[np.arange(len(block)), found], 0))
    return index, distance


def _rigid(source, target):
    """The rotation and translation that best map ``source`` rows onto ``target`` rows."""
    mean_s, mean_t = source.mean(0), target.mean(0)
    u, _s, vt = np.linalg.svd((target - mean_t).T @ (source - mean_s))
    rotation = u @ np.diag([1, 1, np.sign(np.linalg.det(u @ vt))]) @ vt
    return rotation, mean_t - rotation @ mean_s


def _axes(points):
    centred = points - points.mean(0)
    values, vectors = np.linalg.eigh(centred.T @ centred)
    vectors = vectors[:, ::-1].copy()
    if np.linalg.det(vectors) < 0:
        vectors[:, 2] *= -1
    return vectors


def register(source, target):
    """The 4x4 rigid transform mapping ``source`` (n x 3) onto ``target``, or None unless the two are one
    model: the same size, and within :data:`MAX_RMS` (RMS) and :data:`MAX_RESIDUAL` (worst vertex) of the
    target's diagonal in both directions."""
    source, target = np.asarray(source, float), np.asarray(target, float)
    if (source.ndim != 2 or source.shape[1] != 3 or target.ndim != 2 or target.shape[1] != 3
            or not 3 <= len(source) <= MAX_VERTICES or not 3 <= len(target) <= MAX_VERTICES
            or not np.isfinite(source).all() or not np.isfinite(target).all()):
        return None
    diagonal = np.linalg.norm(target.max(0) - target.min(0))
    radii = [np.sqrt(((points - points.mean(0)) ** 2).sum(1).mean()) for points in (source, target)]
    if diagonal < 1e-9 or radii[1] < 1e-9 or abs(radii[0] / radii[1] - 1) > MAX_SIZE_DIFFERENCE:
        return None
    best = None
    flips = (np.diag([1, 1, 1]), np.diag([-1, -1, 1]), np.diag([-1, 1, -1]), np.diag([1, -1, -1]))
    for flip in flips:
        rotation = _axes(target) @ flip @ _axes(source).T
        translation = target.mean(0) - rotation @ source.mean(0)
        for _ in range(ITERATIONS):
            moved = source @ rotation.T + translation
            index, distance = _nearest(moved, target)
            keep = distance <= np.percentile(distance, 90)
            rotation, translation = _rigid(source[keep], target[index[keep]])
        moved = source @ rotation.T + translation
        forward = _nearest(moved, target)[1]
        backward = _nearest(target, moved)[1]
        score = np.sqrt((forward ** 2).mean()) + np.sqrt((backward ** 2).mean())
        if best is None or score < best[0]:
            best = score, rotation, translation, forward.max(), backward.max()
    score, rotation, translation, forward, backward = best
    if score > 2 * MAX_RMS * diagonal or max(forward, backward) > MAX_RESIDUAL * diagonal:
        return None
    matrix = np.eye(4)
    matrix[:3, :3], matrix[:3, 3] = rotation, translation
    return matrix


def pair_bones(source, matrix, target, joints, weights, bones, source_weights):
    """{source bone: target bone} pairing each bone of a registered model with the one target bone that
    holds at least :data:`MIN_PURITY` of its skin weight, or None when any bone has no clear partner.

    ``joints``/``weights`` are the (n x 4) skin of the ``target`` rows; ``bones``/``source_weights`` the
    (m x 4) bone ids and weights of the ``source`` rows."""
    moved = np.asarray(source, float) @ matrix[:3, :3].T + matrix[:3, 3]
    nearest = _nearest(moved, np.asarray(target, float))[0]
    mass = {}
    for vertex in range(len(moved)):
        for slot in range(4):
            weight = float(source_weights[vertex][slot])
            if weight <= 0:
                continue
            row = mass.setdefault(int(bones[vertex][slot]), {})
            for other in range(4):
                if weights[nearest[vertex]][other] > 0:
                    joint = int(joints[nearest[vertex]][other])
                    row[joint] = row.get(joint, 0.0) + weight * float(weights[nearest[vertex]][other])
    pairs = {}
    for bone, row in mass.items():
        total = sum(row.values())
        if not row or total <= 0:
            return None
        joint, best = max(row.items(), key=lambda item: item[1])
        if best / total < MIN_PURITY:
            return None
        pairs[bone] = joint
    return pairs or None


def same_space(matrix):
    """Whether a registration moves a model so little that the prop is authored in the mod's own space."""
    angle = np.arccos(np.clip((np.trace(matrix[:3, :3]) - 1) / 2, -1, 1))
    return bool(np.linalg.norm(matrix[:3, 3]) <= SAME_SPACE_DISTANCE and angle <= SAME_SPACE_ANGLE)


def _quaternions(rotations):
    """xyzw quaternions of (n x 3 x 3) proper rotations, continuous from one frame to the next."""
    count = len(rotations)
    out = np.empty((count, 4))
    for number, r in enumerate(rotations):
        trace = r[0, 0] + r[1, 1] + r[2, 2]
        if trace > 0:
            s = np.sqrt(trace + 1) * 2
            q = [(r[2, 1] - r[1, 2]) / s, (r[0, 2] - r[2, 0]) / s, (r[1, 0] - r[0, 1]) / s, s / 4]
        elif r[0, 0] > r[1, 1] and r[0, 0] > r[2, 2]:
            s = np.sqrt(1 + r[0, 0] - r[1, 1] - r[2, 2]) * 2
            q = [s / 4, (r[0, 1] + r[1, 0]) / s, (r[0, 2] + r[2, 0]) / s, (r[2, 1] - r[1, 2]) / s]
        elif r[1, 1] > r[2, 2]:
            s = np.sqrt(1 + r[1, 1] - r[0, 0] - r[2, 2]) * 2
            q = [(r[0, 1] + r[1, 0]) / s, s / 4, (r[1, 2] + r[2, 1]) / s, (r[0, 2] - r[2, 0]) / s]
        else:
            s = np.sqrt(1 + r[2, 2] - r[0, 0] - r[1, 1]) * 2
            q = [(r[0, 2] + r[2, 0]) / s, (r[1, 2] + r[2, 1]) / s, s / 4, (r[1, 0] - r[0, 1]) / s]
        q = np.array(q) / np.linalg.norm(q)
        if number and q @ out[number - 1] < 0:
            q = -q
        out[number] = q
    return out


def centroid(table, parents, rest, positions, bones, weights):
    """Frame-major mean position (frames x 3) of the skinned ``positions`` (m x 3) of a part under ``table``
    (frames x bones x 10 TQS); ``bones``/``weights`` are the (m x 4) bone ids and weights of its skin."""
    delta = poses(table, [dict(parent=parent) for parent in parents]) @ np.linalg.inv(rest)
    homogeneous = np.c_[np.asarray(positions, float), np.ones(len(positions))]
    total = np.zeros((len(table), len(positions), 3))
    for slot in range(4):
        for bone in {int(bone) for bone in bones[:, slot][weights[:, slot] > 0]}:
            chosen = (bones[:, slot] == bone) & (weights[:, slot] > 0)
            total[:, chosen] += weights[chosen, slot][None, :, None] * (delta[:, bone] @ homogeneous[chosen].T).transpose(0, 2, 1)[..., :3]
    return total.mean(1)


def drive(table, parents, rest, deltas):
    """``table`` (frames x bones x 10 TQS) with the bones of ``deltas`` posed to the asset-space transforms
    that move their rest vertices: ``deltas`` maps a bone to its (frames x 4 x 4) transform. A bone's new
    local pose is relative to its parent's pose in the same table, so children keep following it.

    Raises ValueError for a pose that is not a rotation, translation and positive scale."""
    table = np.array(table, dtype=float)
    chain = [dict(parent=parent) for parent in parents]
    depth = {}

    def level(bone):
        if bone not in depth:
            depth[bone] = 0 if parents[bone] < 0 else level(parents[bone]) + 1
        return depth[bone]

    for bone in sorted(deltas, key=level):
        target = deltas[bone] @ rest[bone]
        parent = poses(table, chain)[:, parents[bone]] if parents[bone] >= 0 else np.broadcast_to(np.eye(4), target.shape)
        local = np.linalg.inv(parent) @ target
        scale = np.linalg.norm(local[:, :3, :3], axis=1)
        if not np.isfinite(local).all() or (scale < 1e-9).any():
            raise ValueError("The prop pose cannot be applied to the part.")
        rotation = local[:, :3, :3] / scale[:, None, :]
        if (np.linalg.det(rotation) <= 0).any() or not np.allclose(rotation @ rotation.transpose(0, 2, 1), np.eye(3), atol=1e-3):
            raise ValueError("The prop pose cannot be applied to the part.")
        table[:, bone, 0:3], table[:, bone, 3:7], table[:, bone, 7:10] = local[:, :3, 3], _quaternions(rotation), scale
    return table
