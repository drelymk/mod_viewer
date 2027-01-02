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


def material_identity(game, texture_api):
    """Normalize a detection, metadata record or explicit game/API pair."""
    if hasattr(game, "game"):
        detection = game
        game, texture_api = detection.game, detection.texture_api
    elif isinstance(game, dict):
        game, texture_api = (game.get("game") or game.get("id"),
                             game.get("texture_api", texture_api))
    game = str(game or "unknown").lower()
    texture_api = str(texture_api or "unknown").lower()
    return game, texture_api


def compose_material(game, rules, texture_api, material_kind):
    """Use the same ordered composition for registry validation and model loads."""
    matching = [rule for rule in rules if rule.matches(texture_api)]
    base = [rule for rule in matching if rule.material_kind == "unknown"]
    if not base:
        return None
    fields, profile_id = {}, f"{game}:{texture_api}"
    for rule in base:
        fields.update(rule.fields)
        profile_id = rule.id or profile_id
    special = [rule for rule in matching if rule.material_kind == material_kind != "unknown"]
    if special:
        profile_id = f"{profile_id}:{material_kind}"
        for rule in special:
            fields.update(rule.fields)
            profile_id = rule.id or profile_id
    return MaterialInterpretation(id=profile_id, game=game, texture_api=texture_api,
                                  material_kind=material_kind if special else "unknown", **fields)


def material_profile_for(game=None, texture_api=None, material_kind="unknown"):
    """Resolve a conservative material interpretation from full detection.

    Accepts a ``GameDetection`` object or metadata dictionary as ``game`` for
    callers that already carry the complete detection, while retaining the
    explicit game/API/kind form for tests and small core integrations.
    """
    from ..games.registry import game_profile

    game, texture_api = material_identity(game, texture_api)
    material_kind = str(material_kind or "unknown").lower()
    if material_kind not in MATERIAL_KINDS:
        material_kind = "unknown"
    definition = game_profile(game)
    if definition:
        profile = compose_material(definition.id, definition.materials, texture_api, material_kind)
        if profile is not None:
            return profile
    return MaterialInterpretation(
        id="none", game=game, texture_api=texture_api)


def standalone_bc5_profile():
    """Interpret verified standalone BC5 normal bindings without guessing other channels."""
    return MaterialInterpretation(id="unreal:bc5-normal", game="unknown", texture_api="unreal",
                                  normal_xy=("r", "g"))
