"""Conservative texture recipes for detected game profiles.

The per-game values come from the bundled game profiles in ``core.games``;
this module keeps only the role vocabulary, the profile shape and the
fallback used for unknown mods.
"""

from dataclasses import dataclass


TEXTURE_ROLES = (
    "diffuse", "normal_map", "normal_data", "light_map", "material_map",
    "emission_map", "opacity_map")


@dataclass(frozen=True)
class TextureProfile:
    """Viewer-safe interpretation of authored texture roles."""

    name: str
    normal_y_sign: int
    bind_normal_map: bool
    # The user-facing NormalMap assignment uses this role for the intact
    # authored source. Keep the decision with the detected profile so callers
    # do not grow game branches of their own.
    normal_transport_role: str = "normal_map"

    def __post_init__(self):
        if self.normal_transport_role not in ("normal_map", "normal_data"):
            raise ValueError(
                f"Unknown normal transport role: {self.normal_transport_role}")

    @property
    def game(self):
        """Alias useful to callers that treat a profile as game metadata."""
        return self.name

    def transport_role(self, role):
        """Return the role an authored texture of ``role`` is transported under."""
        return self.normal_transport_role if role == "normal_map" else role

# Unknown mods retain authored keys for inspection; the renderer only applies a
# semantic packed-map response when a separate material profile justifies it.
_UNKNOWN = TextureProfile("unknown", 1, False)


def texture_profile_for(game=None):
    """Return a profile for a game id, detection object or metadata dict."""
    from ..games.registry import game_profile
    profile = game_profile(game)
    return profile.texture if profile else _UNKNOWN
