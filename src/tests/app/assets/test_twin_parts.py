"""Registering a mod's part onto the game prop that is the same model, and driving the part with it."""

import numpy as np
import pytest

from app.assets.game_extract import twin_parts
from app.assets.game_extract.wuwa_blueprint_props import poses


def model(count=400, seed=3):
    """An asymmetric point cloud: a box with two bumps of different size."""
    rng = np.random.default_rng(seed)
    points = rng.uniform([-.06, -.1, -.04], [.06, .1, .04], (count, 3))
    points[:40] += [.1, 0, 0]
    points[40:60] += [0, .15, .05]
    return points


def rotation(angle, axis):
    axis = np.asarray(axis, float) / np.linalg.norm(axis)
    k = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]], [-axis[1], axis[0], 0]])
    return np.eye(3) + np.sin(angle) * k + (1 - np.cos(angle)) * k @ k


def placed(points, matrix):
    return points @ matrix[:3, :3].T + matrix[:3, 3]


def test_a_part_registers_onto_the_same_model_in_any_order_and_pose_and_nothing_else():
    source = model()
    truth = np.eye(4)
    truth[:3, :3], truth[:3, 3] = rotation(2.1, [1, 2, 3]), [.4, 1.2, -.3]
    target = placed(source, truth)[np.random.default_rng(1).permutation(len(source))]
    found = twin_parts.register(source, target)
    assert found is not None
    np.testing.assert_allclose(found, truth, atol=1e-6)
    # Another size, another shape, a small error and unusable input are not the same model.
    assert twin_parts.register(source * 1.1, target) is None
    assert twin_parts.register(model(seed=9), target) is None
    rough = target + np.random.default_rng(2).normal(0, .004, target.shape)
    assert twin_parts.register(source, rough) is None
    for bad in (source[:2], np.full_like(source, np.nan), source[:, :2], np.zeros_like(source)):
        assert twin_parts.register(bad, target) is None


def test_bones_pair_by_skin_weight_only_when_each_has_a_clear_partner():
    source = model(count=60)
    matrix = np.eye(4)
    matrix[:3, 3] = [1, 2, 3]
    target = placed(source, matrix)
    # Source bones 7 and 9 hold the lower and upper halves; the target splits them across its bones 0 and 1.
    upper = source[:, 1] > 0
    slots = np.zeros((60, 4))
    slots[:, 0] = 1
    bones = np.zeros((60, 4), int)
    bones[:] = np.where(upper, 9, 7)[:, None]
    joints, weights = np.zeros((60, 4), int), np.zeros((60, 4))
    joints[:, 0], weights[:, 0] = np.where(upper, 1, 0), 1
    assert twin_parts.pair_bones(source, matrix, target, joints, weights, bones, slots) == {7: 0, 9: 1}
    # A source bone spread evenly over two target bones has no clear partner.
    joints[:, 1], weights[:, 0], weights[:, 1] = 1 - joints[:, 0], .5, .5
    assert twin_parts.pair_bones(source, matrix, target, joints, weights, bones, slots) is None
    assert twin_parts.pair_bones(source, matrix, target, joints, weights * 0, bones, slots) is None


def test_a_registration_that_barely_moves_the_part_is_the_characters_own_space():
    near = np.eye(4)
    near[:3, 3] = [.01, 0, .02]
    near[:3, :3] = rotation(np.radians(2), [0, 1, 0])
    far = near.copy()
    far[:3, 3] = [0, 1.6, 0]
    turned = np.eye(4)
    turned[:3, :3] = rotation(np.radians(20), [0, 1, 0])
    assert twin_parts.same_space(near) and not twin_parts.same_space(far) and not twin_parts.same_space(turned)


def test_driving_a_bone_poses_it_to_the_given_transform_and_its_children_follow():
    parents = [-1, 0, 1, 1]
    frames = 5
    table = np.zeros((frames, 4, 10))
    table[..., 3:7] = [0, 0, 0, 1]
    table[..., 7:10] = 1
    table[:, 1, :3] = [0, 1, 0]
    table[:, 2, :3] = [0, 1, 0]
    table[:, 3, :3] = [1, 0, 0]
    rest = poses(table, [dict(parent=parent) for parent in parents])[0]
    # Bone 1 swings and slides: a rotation about z growing with the frame, plus a lift.
    deltas = np.repeat(np.eye(4)[None], frames, 0)
    for frame in range(frames):
        deltas[frame, :3, :3] = rotation(.3 * frame, [0, 0, 1])
        deltas[frame, :3, 3] = [0, .1 * frame, 0]
    driven = twin_parts.drive(table, parents, rest, {1: deltas})
    before, after = poses(table, [dict(parent=p) for p in parents]), poses(driven, [dict(parent=p) for p in parents])
    np.testing.assert_allclose(after[:, 1], deltas @ rest[1], atol=1e-9)
    # A child keeps its own local pose, so it moves rigidly with its parent; other bones are untouched.
    np.testing.assert_allclose(driven[:, 2], table[:, 2])
    np.testing.assert_allclose(np.linalg.inv(after[:, 1]) @ after[:, 2], np.linalg.inv(before[:, 1]) @ before[:, 2], atol=1e-9)
    np.testing.assert_allclose(driven[:, 0], table[:, 0])
    # Quaternions stay continuous through the swing.
    assert (np.einsum("fi,fi->f", driven[1:, 1, 3:7], driven[:-1, 1, 3:7]) > 0).all()
    # A shear or a collapse cannot be a bone pose.
    sheared = deltas.copy()
    sheared[:, 0, 1] = .5
    with pytest.raises(ValueError):
        twin_parts.drive(table, parents, rest, {1: sheared})
    with pytest.raises(ValueError):
        twin_parts.drive(table, parents, rest, {1: deltas * [[0], [0], [0], [1]]})
