"""A game prop that is the very model of a captured part replaces it by driving the part's own bones."""

import hashlib
import json

import numpy as np
import pytest

from app.assets.animations import read_clip
from app.assets.game_extract import gi_pipeline, unity_index
from app.assets.game_extract.pipeline import rest_worlds
from app.assets.game_extract.wuwa_blueprint_props import poses

FRAMES = 6
SHAPE = [[300, 900]]


def rotation(angle, axis):
    axis = np.asarray(axis, float) / np.linalg.norm(axis)
    k = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]], [-axis[1], axis[0], 0]])
    return np.eye(3) + np.sin(angle) * k + (1 - np.cos(angle)) * k @ k


def cloud():
    """An asymmetric 300-point model: a box with two bumps."""
    points = np.random.default_rng(3).uniform([-.06, -.1, -.04], [.06, .1, .04], (300, 3))
    points[:40] += [.1, 0, 0]
    points[40:60] += [0, .15, .05]
    return points


def scene(tmp_path, *, offset, placed, window=None, twin=True, sway=.2):
    """Rig, capture, prop files and one converted clip; ``offset`` places the prop's rest relative to the part."""
    bones = [dict(name=name, parent=parent, translation=translation, rotation=[0, 0, 0, 1], scale=[1, 1, 1])
             for name, parent, translation in (("root", -1, [0, 0, 0]), ("body", 0, [0, 1, 0]),
                                               ("partA", 1, [.1, 0, 0]), ("partB", 1, [-.1, 0, 0]))]
    rig = dict(id="a" * 64, bones=bones)
    rest = np.asarray(rest_worlds(bones, affine=True))
    points = cloud()
    upper = points[:, 1] > 0
    blends = np.zeros((300, 8))
    blends[:, 0] = 1
    blends[:, 4] = np.where(upper, 0, 1)
    part = dict(positions=points, blends=blends.tolist(), geometry_hash="aaaaaaaa", component_ordinal=0)
    match = dict(bone_map={"0": 2, "1": 3}, geometry_hash="aaaaaaaa", component_ordinal=0)
    other = dict(bone_map={"0": 1}, geometry_hash="bbbbbbbb", component_ordinal=0)
    chosen = dict(matched={0: match, 1: other},
                  native={0: [dict(row=dict(shape=SHAPE))], 1: [dict(row=dict(shape=[[9, 9]] if twin else SHAPE))]})
    # The prop is the same model in another pose and vertex order, skinned to its own two bones.
    truth = np.eye(4)
    truth[:3, :3], truth[:3, 3] = rotation(1.3, [1, 2, 3]), offset
    order = np.random.default_rng(4).permutation(300)
    moved = (points @ truth[:3, :3].T + truth[:3, 3])[order]
    joints = np.zeros((300, 4), "<u2")
    joints[:, 0] = np.where(upper, 0, 1)[order]
    weights = np.zeros((300, 4), "<f4")
    weights[:, 0] = 1
    library = tmp_path / "Animation"
    (library / "Props").mkdir(parents=True)
    records = np.zeros((300, 8), "<f4")
    records[:, :3] = moved
    geometry = records.tobytes() + joints.tobytes() + weights.tobytes() + np.zeros(900, "<u4").tobytes()
    (library / "Props/geometry.bin").write_bytes(geometry)
    # Each prop bone swings about z by a different angle and slides; deltas act on the prop's rest vertices.
    deltas = np.repeat(np.eye(4)[None, None], FRAMES, 0).repeat(2, 1)
    for frame in range(FRAMES):
        for bone in range(2):
            deltas[frame, bone, :3, :3] = rotation(.25 * frame * (bone + 1), [0, 0, 1])
            deltas[frame, bone, :3, 3] = [.05 * frame, .02 * frame * bone, 0]
    # A prefab may switch the prop on for part of the clip only: the track keeps just those frames, and the
    # prop starts and ends in the pose where it is switched on and off.
    first, last = window or (0, FRAMES - 1)
    if window:
        deltas[[first, last]] = np.eye(4)
    step = 1.0 / (FRAMES - 1)
    (library / "Props/track.bin").write_bytes(deltas[first:last + 1, :, :3, :].astype("<f4").tobytes())
    prop = dict(id="prop-01", name="Prop01", file="Props/geometry.bin", vertex_count=300, index_count=900, bone_count=2,
                tracks={"clip01": dict(file="Props/track.bin", frame_count=last - first + 1, duration=(last - first) * step,
                                       start=first * step, end=last * step)},
                textures={}, source="prop-source", placed=["clip01"] if placed else [])
    # One converted clip: everything at rest, the body bone swaying.
    table = np.zeros((FRAMES, len(bones), 10))
    table[..., 3:7], table[..., 7:10] = [0, 0, 0, 1], 1
    for number, bone in enumerate(bones):
        table[:, number, :3] = bone["translation"]
    table[:, 1, 0] = np.linspace(0, sway, FRAMES)
    binary = table.astype("<f4").tobytes()
    metadata = dict(format="mod-viewer-animation", version=2, coordinate_space="asset", layout="frame-major-tqs-f32le",
                    skeleton_id=rig["id"], frame_count=FRAMES, bone_count=len(bones), duration=1.0, data_file="clip01.bin",
                    sha256=hashlib.sha256(binary).hexdigest(), keyed_bones=[1])
    (library / "clip01.bin").write_bytes(binary)
    (library / "clip01.json").write_text(json.dumps(metadata))
    entries, existing = {"clip01": dict(id="clip01", name="Clip", file="clip01.json", duration=1.0)}, {"clip01": metadata}
    mesh = dict(type="Mesh", name="Prop01", block="b", cab="CAB", offset=0, file_ordinal=0, path_id=1, shape=SHAPE)
    prop["source"] = unity_index.identity(mesh)
    return dict(rig=rig, rest=rest, points=points, upper=upper, order=order, truth=truth, deltas=deltas, chosen=chosen,
                part=part, prop=prop, library=library, entries=entries, existing=existing, mesh=mesh)


def run(world):
    props = [world["prop"]]
    result = gi_pipeline.drive_twins(world["chosen"], [world["part"], dict(positions=np.zeros((1, 3)), blends=[])], world["rig"],
                                     [world["mesh"]], props, world["library"], world["entries"], world["existing"], set())
    return result, props


def posed_part(world):
    """The part's vertices as the viewer skins them: each bone's animated world times the inverse rest world."""
    _raw, data = read_clip(str(world["library"]), world["entries"]["clip01"], world["rig"])
    table = np.frombuffer(data, "<f4", count=FRAMES * 4 * 10).reshape(FRAMES, 4, 10).astype(float)
    delta = poses(table, [dict(parent=bone["parent"]) for bone in world["rig"]["bones"]]) @ np.linalg.inv(world["rest"])
    homogeneous = np.c_[world["points"], np.ones(300)]
    bone = np.where(world["upper"], 2, 3)
    return np.stack([np.einsum("vij,vj->vi", delta[frame][bone], homogeneous)[:, :3] for frame in range(FRAMES)])


def posed_prop(world):
    homogeneous = np.c_[world["points"] @ world["truth"][:3, :3].T + world["truth"][:3, 3], np.ones(300)]
    bone = np.where(world["upper"], 0, 1)
    return np.stack([np.einsum("vij,vj->vi", world["deltas"][frame][bone], homogeneous)[:, :3] for frame in range(FRAMES)])


def test_a_placed_prop_that_is_the_part_itself_drives_the_part_and_leaves_nothing_behind(tmp_path):
    world = scene(tmp_path, offset=[.4, 1.3, -.2], placed=True)
    before = world["existing"]["clip01"]["sha256"]
    (driven, skipped), props = run(world)
    assert props == [] and skipped == []
    assert [(item["prop"], item["clips"], item["bones"]) for item in driven] == [("Prop01", ["clip01"], ["partA", "partB"])]
    # The prop's files are gone, the clip changed and still validates, and its keyed bones now include the part's.
    assert not any((world["library"] / "Props").iterdir())
    assert world["existing"]["clip01"]["sha256"] != before
    assert world["existing"]["clip01"]["keyed_bones"] == [1, 2, 3]
    # Every vertex of the mod's part lands where its twin vertex of the prop is posed.
    np.testing.assert_allclose(posed_part(world), posed_prop(world), atol=2e-4)
    # The body bone's own motion is untouched.
    _raw, data = read_clip(str(world["library"]), world["entries"]["clip01"], world["rig"])
    table = np.frombuffer(data, "<f4", count=FRAMES * 40).reshape(FRAMES, 4, 10)
    np.testing.assert_allclose(table[:, 1, 0], np.linspace(0, .2, FRAMES), atol=1e-6)


def test_a_prop_the_game_does_not_place_is_dropped_and_the_part_stays_as_captured(tmp_path):
    world = scene(tmp_path, offset=[0, 1.6, 0], placed=False)
    before = (world["library"] / "clip01.bin").read_bytes()
    (driven, skipped), props = run(world)
    assert driven == [] and props == []
    assert [item["reason"] for item in skipped] == ["The mod already contains this model, and the game data does not place it."]
    assert (world["library"] / "clip01.bin").read_bytes() == before
    assert not any((world["library"] / "Props").iterdir())


def test_a_prop_authored_in_the_characters_own_space_needs_no_prefab(tmp_path):
    world = scene(tmp_path, offset=[.01, 0, .02], placed=False)
    world["truth"][:3, :3] = np.eye(3)
    # The same registration, with the prop's vertices rebuilt for an identity rotation.
    points = world["points"]
    records = np.zeros((300, 8), "<f4")
    records[:, :3] = (points + world["truth"][:3, 3])[world["order"]]
    data = bytearray((world["library"] / "Props/geometry.bin").read_bytes())
    data[:300 * 32] = records.tobytes()
    (world["library"] / "Props/geometry.bin").write_bytes(bytes(data))
    (driven, skipped), props = run(world)
    assert [item["clips"] for item in driven] == [["clip01"]] and skipped == [] and props == []
    np.testing.assert_allclose(posed_part(world), posed_prop(world), atol=2e-4)


@pytest.mark.parametrize("twin, shape", [(True, [[7, 7]]), (False, SHAPE)])
def test_props_that_are_not_clearly_one_captured_part_are_left_alone(tmp_path, twin, shape):
    world = scene(tmp_path, offset=[.4, 1.3, -.2], placed=True, twin=twin)
    world["mesh"]["shape"] = shape
    world["prop"]["source"] = unity_index.identity(world["mesh"])
    (driven, skipped), props = run(world)
    # A different shape matches no part, and a shape two parts share is ambiguous: nothing changes.
    assert driven == [] and skipped == [] and props == [world["prop"]]
    assert (world["library"] / "Props/geometry.bin").is_file()


def test_a_part_that_shares_a_bone_with_another_component_is_dropped_but_not_driven(tmp_path):
    world = scene(tmp_path, offset=[.4, 1.3, -.2], placed=True)
    world["chosen"]["matched"][1]["bone_map"] = {"0": 1, "1": 3}
    before = (world["library"] / "clip01.bin").read_bytes()
    (driven, skipped), props = run(world)
    assert driven == [] and props == []
    assert [item["reason"] for item in skipped] == ["The mod already contains this model, but its bones cannot be matched to the prop's."]
    assert (world["library"] / "clip01.bin").read_bytes() == before


def test_a_prop_that_appears_for_part_of_the_clip_drives_the_part_only_there(tmp_path):
    # The body barely sways, so the part's own pose meets the prop's where the window begins and ends.
    world = scene(tmp_path, offset=[.01, 0, .02], placed=False, window=(1, 4), sway=.02)
    world["truth"][:3, :3] = np.eye(3)
    records = np.zeros((300, 8), "<f4")
    records[:, :3] = (world["points"] + world["truth"][:3, 3])[world["order"]]
    data = bytearray((world["library"] / "Props/geometry.bin").read_bytes())
    data[:300 * 32] = records.tobytes()
    (world["library"] / "Props/geometry.bin").write_bytes(bytes(data))
    original = (world["library"] / "clip01.bin").read_bytes()
    (driven, skipped), props = run(world)
    assert [item["clips"] for item in driven] == [["clip01"]] and skipped == [] and props == []
    # Inside the window the part follows the prop; outside it keeps the clip's own pose, byte for byte.
    np.testing.assert_allclose(posed_part(world)[1:5], posed_prop(world)[1:5], atol=2e-4)
    after = (world["library"] / "clip01.bin").read_bytes()
    size = 4 * 10 * 4
    assert after[:size] == original[:size] and after[5 * size:6 * size] == original[5 * size:6 * size]
    assert after[size:5 * size] != original[size:5 * size]


def test_a_prop_that_does_not_meet_the_part_where_it_appears_is_not_driven(tmp_path):
    # Placed far from the part, so at the window's edges the two are nowhere near each other.
    world = scene(tmp_path, offset=[.4, 1.3, -.2], placed=True, window=(1, 4))
    before = (world["library"] / "clip01.bin").read_bytes()
    (driven, skipped), props = run(world)
    assert driven == [] and props == []
    assert [item["reason"] for item in skipped] == ["The mod already contains this model, but the prop's pose cannot be applied to it."]
    assert (world["library"] / "clip01.bin").read_bytes() == before
