"""Known source geometry conventions for the viewer coordinate space."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class GeometryConvention:
    """Geometry transforms required before publishing a source mesh."""

    reverse_winding: bool = False


def geometry_convention_for(game):
    """Return the proven geometry convention for a detected game profile."""
    from ..games.registry import game_profile
    game_id = getattr(game, "game", game)
    profile = game_profile(game_id) if isinstance(game_id, str) else None
    return profile.geometry if profile else GeometryConvention()


__all__ = ["GeometryConvention", "geometry_convention_for"]
