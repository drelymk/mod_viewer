"""Legacy (path-keyed Hermite) clip validation and sampling."""

import numpy as np
import pytest

from app.assets.game_extract import legacy_clip

BIG = 3.4028235e38


def key(time, value, incoming=None, outgoing=None):
    value = list(value)
    return dict(time=time, value=value, incoming=incoming or [0.0] * len(value), outgoing=outgoing or [0.0] * len(value))


def curve(kind, path, keys):
    return dict(kind=kind, path=path, attribute="", class_id=0, keys=keys)


def clip(*curves):
    return dict(name="Clip", legacy=True, sample_rate=60.0, wrap_mode=1, curves=list(curves))


def test_hermite_keys_clamp_hold_and_step():
    # A smooth rise (zero tangents) is half way at the midpoint and holds outside the keys.
    smooth = curve("position", "A", [key(1.0, [0, 0, 0]), key(3.0, [2, 4, 6])])
    assert legacy_clip.sample(smooth, [0.0, 1.0, 2.0, 3.0, 9.0]).tolist() == [[0, 0, 0], [0, 0, 0], [1, 2, 3], [2, 4, 6], [2, 4, 6]]
    # Matching slopes make the segment linear; an infinite tangent holds the key before it.
    linear = curve("scale", "A", [key(0.0, [0, 0, 0], outgoing=[2, 2, 2]), key(1.0, [2, 2, 2], incoming=[2, 2, 2])])
    assert legacy_clip.sample(linear, [0.25]).tolist() == [[0.5, 0.5, 0.5]]
    stepped = curve("float", "A", [key(0.0, [0.0], outgoing=[BIG]), key(1.0, [1.0]), key(2.0, [5.0])])
    assert legacy_clip.sample(stepped, [0.0, 0.5, 0.999, 1.0, 1.5, 2.0, 3.0]).ravel().tolist()[:3] == [0, 0, 0]
    assert legacy_clip.sample(stepped, [2.0, 3.0]).ravel().tolist() == [5.0, 5.0]
    assert legacy_clip.sample(curve("float", "A", [key(1.0, [7.0])]), [0.0, 5.0]).ravel().tolist() == [7.0, 7.0]


def test_prepare_times_the_clip_by_its_last_key_and_rejects_bad_documents():
    document = legacy_clip.prepare(clip(curve("float", "A", [key(0.0, [0.0]), key(2.5, [1.0])]),
                                        curve("position", "B", [key(1.0, [0, 0, 0])])))
    assert (document["start"], document["stop"]) == (0.0, 2.5)
    bad_time = curve("float", "A", [key(1.0, [0.0]), key(1.0, [1.0])])
    bad_width = curve("position", "A", [key(0.0, [0.0])])
    for broken in (clip(), clip(curve("float", "A", [key(0.0, [0.0])])), clip(bad_time), clip(bad_width),
                   clip(curve("mystery", "A", [key(0.0, [0.0])])), clip(curve("float", "A", [])),
                   clip(curve("float", "A", [key(0.0, [float("nan")]), key(1.0, [0.0])])), dict(legacy=True, curves=None)):
        with pytest.raises(ValueError):
            legacy_clip.prepare(broken)


def test_apply_writes_bone_transforms_and_rejects_unsupported_animation():
    rest = np.array([0, 0, 0, 0, 0, 0, 1, 1, 1, 1], dtype=float)
    by_path, times = {"Root": 0, "Root/Arm": 1}, np.array([0.0, 1.0])

    def run(*curves):
        output = np.repeat(np.repeat(rest[None, None], 2, axis=1), 2, axis=0)
        reason = legacy_clip.apply(clip(*curves), by_path, times, output)
        return output, reason

    moving = curve("position", "Root/Arm", [key(0.0, [0, 0, 0]), key(1.0, [1, 2, 3])])
    turning = curve("rotation", "Root", [key(0.0, [0, 0, 0, 2]), key(1.0, [0, 0, 0, 2])])
    output, reason = run(moving, turning, curve("float", "Root", [key(0.0, [0.0]), key(1.0, [1.0])]))
    assert reason is None
    assert output[:, 1, :3].tolist() == [[0, 0, 0], [1, 2, 3]]
    assert output[:, 0, 3:7].tolist() == [[0, 0, 0, 1]] * 2  # normalized
    assert output[:, 0, :3].tolist() == [[0, 0, 0]] * 2 and output[0, 1, 7:].tolist() == [1, 1, 1]
    # A node outside the skeleton may stay still (a mesh node) but not move.
    still = curve("position", "Model", [key(0.0, [4, 4, 4]), key(1.0, [4, 4, 4])])
    assert run(still)[1] is None
    # An end node below a skeleton bone drives nothing the skeleton draws, even while it moves.
    tip = curve("position", "Root/Arm/Tip", [key(0.0, [0, 0, 0]), key(1.0, [1, 0, 0])])
    assert run(tip)[1] is None and legacy_clip.below("Root/Arm/Tip", by_path) and not legacy_clip.below("Model", by_path)
    for unsupported in (curve("position", "Model", [key(0.0, [0, 0, 0]), key(1.0, [1, 0, 0])]),
                        curve("euler", "Root", [key(0.0, [0, 0, 0])]),
                        curve("rotation", "Root", [key(0.0, [0, 0, 0, 0])])):
        assert run(unsupported)[1] is not None
    assert run(moving, moving)[1] is not None


def test_activation_curves_collapse_a_nodes_scale_while_it_is_off_and_a_prefab_clip_may_name_other_nodes():
    rest = np.array([0, 0, 0, 0, 0, 0, 1, 1, 1, 1], dtype=float)
    by_path, times = {"Root": 0, "Root/Cup": 1}, np.array([0.0, 0.05, 0.15, 1.0])

    def run(*curves, lenient=False):
        output = np.repeat(np.repeat(rest[None, None], 2, axis=1), len(times), axis=0)
        reason = legacy_clip.apply(clip(*curves), by_path, times, output, lenient=lenient)
        return output, reason

    def active(path, *values):
        return dict(kind="float", path=path, attribute="m_IsActive", class_id=1, keys=[key(0.0, [values[0]]), key(0.2, [values[1]])])
    # The curve crosses one half at 0.1 s: off at 0 and 0.05, on from 0.15; a material curve decides nothing.
    output, reason = run(active("Root/Cup", 0.0, 1.0), curve("float", "Root/Cup", [key(0.0, [3.0])]))
    assert reason is None and output[:, 1, 7:].tolist() == [[0, 0, 0], [0, 0, 0], [1, 1, 1], [1, 1, 1]]
    assert output[:, 0, 7:].tolist() == [[1, 1, 1]] * 4
    # An activation curve on a node outside the skeleton is nobody's here; the scale it multiplies is the clip's own.
    grown = curve("scale", "Root/Cup", [key(0.0, [2, 2, 2])])
    output, reason = run(active("Root/Cup", 1.0, 1.0), active("Elsewhere", 0.0, 0.0), grown)
    assert reason is None and output[:, 1, 7:].tolist() == [[2, 2, 2]] * 4
    # A prefab's clip animates its other nodes too: ignored when lenient, a rejection otherwise.
    moving = curve("position", "Elsewhere", [key(0.0, [0, 0, 0]), key(1.0, [1, 0, 0])])
    assert run(moving)[1] is not None and run(moving, lenient=True)[1] is None
    assert legacy_clip.switched(clip(active("Root/Cup", 0, 1), active("Other", 0, 1), moving)) == {"Root/Cup", "Other"}
