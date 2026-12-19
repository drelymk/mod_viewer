"""Component blend and opacity of a Genshin Asset, read from its game renderers' materials.

The character shader draws an alpha-blended part with the blend factors ``_SrcBlendMode`` SrcAlpha and
``_DstBlendMode`` OneMinusSrcAlpha, and every opaque or cutout part with One and Zero. A blended part's
``_MainAlpha`` scalar scales its alpha. Other blend factors are not modeled, so such a
component is reported instead of recorded. The renderer and extra-pass rules are shared
(:mod:`unity_opacity`); a Zero/SrcColor pass is the skipped shadow pass.
"""

from . import gi_runtime, materials, unity_index, unity_opacity

# UnityEngine.Rendering.BlendMode values.
ZERO, ONE, SRC_COLOR, SRC_ALPHA, ONE_MINUS_SRC_ALPHA = 0.0, 1.0, 3.0, 5.0, 10.0
SRC = gi_runtime.MATERIALS["blend_source"]
DST = gi_runtime.MATERIALS["blend_destination"]
OPACITY_SCALAR = gi_runtime.MATERIALS["opacity_scalar"]
# The reader copies a material's fields must agree on.
COMPARE = ("textures", "floats")


def material_facts(floats):
    """``(blend mode, opacity, depth write)`` of a material's float properties; raises ValueError for blend
    factors not modeled. A skipped shadow pass is ``("shadow", None, False)``. Depth writes are not read."""
    blend = floats.get(SRC), floats.get(DST)
    if blend == (ZERO, SRC_COLOR):
        return "shadow", None, False
    if blend == (ONE, ZERO):
        return "opaque", None, False
    if blend == (SRC_ALPHA, ONE_MINUS_SRC_ALPHA):
        return "translucent", materials.unit(floats.get(OPACITY_SCALAR)), False
    raise ValueError("The material's blend factors are not modeled.")


def component_opacity(client, index, chosen, captured, routed, cancel):
    """``(objects, unread, error)`` of :func:`unity_opacity.component_opacity`; *routed* maps a native mesh
    identity to the renderer rows that draw it."""
    return unity_opacity.component_opacity(
        client, index, chosen, captured, lambda _reader, native: routed.get(unity_index.identity(native["row"]), ()),
        material_facts, COMPARE, cancel)
