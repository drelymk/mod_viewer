"""Game-and-texture-API material interpretations for packed map shaders.

Texture profiles decide how an image is transported and optionally derive a
stock normal map.  Material interpretations are a separate concern: they
describe which channels in an intact packed texture have a meaning for the
viewer shader.  Keeping the two tables separate prevents a transport recipe
from silently becoming a rendering assumption.

The per-game rules come from the bundled game profiles in ``core.games``.
"""

from .kind import MATERIAL_KINDS
from .profile_types import ChannelRef as ChannelRef, MaterialInterpretation as MaterialInterpretation


def _profile_for(game, texture_api, material_kind="unknown"):
    """Merge the bundled game profile's material rules for one texture API.

    Matching kind-``unknown`` rules merge in file order into a base profile.
    Only a reliable exact ``material_kind`` layers its own matching rules over
    that base.  A game without a base rule for the API has no interpretation.
    """
    from ..games.registry import game_profile
    profile = game_profile(game)
    if profile is None:
        return None
    base = [rule for rule in profile.materials
            if rule.material_kind == "unknown" and rule.matches(texture_api)]
    if not base:
        return None
    fields, profile_id = {}, f"{profile.id}:{texture_api}"
    for rule in base:
        fields.update(rule.fields)
        profile_id = rule.id or profile_id
    kind = "unknown"
    if material_kind != "unknown":
        special = [rule for rule in profile.materials
                   if rule.material_kind == material_kind and rule.matches(texture_api)]
        if special:
            kind, special_id = material_kind, f"{profile_id}:{material_kind}"
            for rule in special:
                fields.update(rule.fields)
                special_id = rule.id or special_id
            profile_id = special_id
    return MaterialInterpretation(
        id=profile_id, game=profile.id, texture_api=texture_api,
        material_kind=kind, **fields)


def material_profile_for(game=None, texture_api=None, material_kind="unknown"):
    """Resolve a conservative material interpretation from full detection.

    Accepts a ``GameDetection`` object or metadata dictionary as ``game`` for
    callers that already carry the complete detection, while retaining the
    explicit game/API/kind form for tests and small core integrations.
    """
    if hasattr(game, "game"):
        detection = game
        game, texture_api = detection.game, detection.texture_api
    elif isinstance(game, dict):
        game, texture_api = (game.get("game") or game.get("id"),
                             game.get("texture_api", texture_api))
    game = str(game or "unknown").lower()
    texture_api = str(texture_api or "unknown").lower()
    material_kind = str(material_kind or "unknown").lower()
    if material_kind not in MATERIAL_KINDS:
        material_kind = "unknown"
    profile = _profile_for(game, texture_api, material_kind)
    if profile is not None:
        return profile
    return MaterialInterpretation(
        id="none", game=game, texture_api=texture_api)
