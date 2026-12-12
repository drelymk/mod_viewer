"""Which side of a draw's triangles shows its surface, proved from its own authored normals.

The game culls back faces, so a closed thin shell (a garment's outer and inner surface in one draw)
shows only its outer one. The viewer draws both sides, which a see-through part exposes as a second
layer. The faces to keep are those whose winding agrees with the draw's authored vertex normals; a
game's winding convention is never assumed, the data decides.
"""

import array
import sys

_SAMPLE = 4096
_DECISIVE = 0.9


def _floats(raw):
    values = array.array("f")
    values.frombytes(raw)
    if sys.byteorder == "big":
        values.byteswap()
    return values


def _integers(raw):
    values = array.array("I")
    values.frombytes(raw)
    if sys.byteorder == "big":
        values.byteswap()
    return values


def visible_side(positions, indices, normals):
    """``"front"`` or ``"back"``: the Three.js side whose faces agree with the normals, else None.

    A triangle whose counter-clockwise cross product points with its vertex normals is front-facing.
    Only an (almost) unanimous draw is decided: mixed or normal-less geometry stays double-sided.
    """
    if not (positions and indices and normals) or len(normals) != len(positions):
        return None
    points, order, vectors = _floats(positions), _integers(indices), _floats(normals)
    triangles = len(order) // 3
    if triangles == 0 or max(order) * 3 + 2 >= len(points):
        return None
    step = max(1, triangles // _SAMPLE)
    agree = disagree = 0
    for triangle in range(0, triangles, step):
        a, b, c = (order[triangle * 3 + corner] * 3 for corner in range(3))
        ux, uy, uz = (points[b + k] - points[a + k] for k in range(3))
        vx, vy, vz = (points[c + k] - points[a + k] for k in range(3))
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        dot = sum(nx * vectors[i] + ny * vectors[i + 1] + nz * vectors[i + 2] for i in (a, b, c))
        if dot > 0:
            agree += 1
        elif dot < 0:
            disagree += 1
    total = agree + disagree
    if total == 0:
        return None
    if agree >= _DECISIVE * total:
        return "front"
    if disagree >= _DECISIVE * total:
        return "back"
    return None
