"""Profile values independent of game selection."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class GeometryConvention:
    """Geometry transforms required before publishing a source mesh."""

    reverse_winding: bool = False
    packed_half_uvs: bool = False
    # (stride, byte offset, struct format) for verified per-game layouts.
    uv_layouts: tuple[tuple[int, int, str], ...] = ()
