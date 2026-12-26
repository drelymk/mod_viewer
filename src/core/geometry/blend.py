"""The blend facts of a published mesh entry: the one place a draw's translucency is decided.

Four sources describe how a draw is see-through, and the viewer renders them through one model
(``web/js/mesh/blend-state.js``) that reads these keys:

* an Asset component's authored blend: ``blend_mode`` (``translucent`` or ``masked``), ``opacity``,
  ``depth_write`` and, for a ``masked`` component, ``translucent_mask``;
* a mod's own CustomShader blend factor (``mod_opacity``): ``opacity`` with ``opacity_constant`` and its
  ``blend_rank`` among the mod's blended draws, which replaces the Asset's blend;
* an effects mask the mod binds to a draw (``opacity_mask``, set with the ``opacity_map`` texture role).
"""

from .winding import visible_side


def publish_blend(entry, draw, publication, geometry, rank):
    """Publish *draw*'s blend facts on *entry*; return the next free ``blend_rank``.

    A mod's constant blend replaces the Asset's: the constant is the whole alpha (the part's diffuse alpha takes
    no part) and the mod leaves depth state alone, so the Asset's depth-write and see-through mask no longer
    describe the draw. *rank* is the draw's place among the mod's blended draws in authored order: overlapping
    blends composite in the order the mod draws them, which a view-dependent depth sort cannot give. Its
    ``visible_side`` keeps only the faces the game draws, so a closed shell is one layer."""
    if draw.asset_opacity:
        apply_asset_opacity(entry, draw.asset_opacity)
    if draw.mod_opacity is None:
        return rank
    apply_mod_opacity(entry, draw.mod_opacity, rank, _published_side(publication, geometry))
    return rank + 1


def apply_asset_opacity(entry, value):
    """Publish a matched Asset component's blend, opacity and see-through mask on a mesh entry.

    The mask names a channel of the draw's own light map or diffuse, so a mod's replacement texture is its mask."""
    entry["blend_mode"] = value["blend_mode"]
    if value.get("opacity") is not None:
        entry["opacity"] = value["opacity"]
    if value.get("shading_ramp"):
        entry["shading_ramp"] = value["shading_ramp"]
    if value.get("alpha_cutoff") is not None:
        entry["alpha_cutoff"] = value["alpha_cutoff"]
    if value.get("depth_write"):
        entry["depth_write"] = True
    if value.get("translucent_mask"):
        entry["translucent_mask"] = dict(value["translucent_mask"])


def apply_mod_opacity(entry, opacity, rank, side=None):
    """Publish a mod's own CustomShader blend as a constant-alpha blend that replaces the Asset's."""
    entry["blend_mode"] = "translucent"
    entry["opacity"] = opacity
    entry["opacity_constant"] = True
    entry["blend_rank"] = rank
    if side:
        entry["visible_side"] = side
    entry.pop("alpha_cutoff", None)
    entry.pop("depth_write", None)
    entry.pop("translucent_mask", None)


def _published_side(publication, geometry):
    """``visible_side`` of a published draw, read back from the shared geometry blob."""
    if not all(key in publication for key in ("pos", "idx", "normal")):
        return None
    data = geometry.data
    return visible_side(*(bytes(data[ref["offset"]:ref["offset"] + ref["length"]])
                          for ref in (publication["pos"], publication["idx"], publication["normal"])))
