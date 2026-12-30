"""Native stream identity alone does not prove the mod's slot order."""

from types import SimpleNamespace

import numpy as np
import pytest

from app.assets.zzz_palette import checked_palette


@pytest.mark.parametrize("case", ["permutation", "identity", "collision", "held_out", "gap", "distant", "ties"])
def test_native_slot_order(case):
    points = np.zeros((150, 3), dtype="f")
    points[:, 0] = np.arange(150)
    native = np.zeros(150, dtype="4f,4I")
    native["f0"][:, :2] = [.5, .5] if case == "ties" else [.8, .2]
    native["f1"][:, 0] = np.arange(150) // 50
    native["f1"][:, 1] = 3
    mod = native.copy()
    if case != "identity":
        mod["f1"][:, 0] = (native["f1"][:, 0] + 1) % 3
    if case == "collision":
        mod["f1"][:50, 0] = 2
    if case == "held_out":
        mod[4::5] = native[4::5]
    vertices = list(range(150))
    edited = points.copy()
    if case in ("gap", "distant"):
        vertices[:50] = [-1] * 50
        edited[:50, 1] += .1 if case == "gap" else 5
    decoded = SimpleNamespace(indices=mod["f1"].tobytes(), weights=mod["f0"].tobytes())
    mapping = {"0": 11, "1": 12, "2": 13, "3": 14}
    result = checked_palette(mapping, decoded, edited.tobytes(), vertices, points.tobytes(), native.tobytes())
    expected = {"0": 13, "1": 11, "2": 12, "3": 14} if case in ("permutation", "gap") else mapping
    assert result == expected
