"""Conservative texture recipes for detected game profiles.

The per-game values come from the bundled game profiles in ``core.games``;
this module keeps only the role vocabulary, the profile shape and the
fallback used for unknown mods.
"""

from .profile_types import TextureProfile as TextureProfile, TEXTURE_ROLES as TEXTURE_ROLES


# Unknown mods retain authored keys for inspection; the renderer only applies a
# semantic packed-map response when a separate material profile justifies it.
_UNKNOWN = TextureProfile("unknown", 1, False)


def texture_profile_for(game=None):
    """Return a profile for a game id, detection object or metadata dict."""
    from ..games.registry import game_profile
    profile = game_profile(game)
    return profile.texture if profile else _UNKNOWN
