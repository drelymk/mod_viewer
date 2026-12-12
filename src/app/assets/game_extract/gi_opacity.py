"""Component blend and opacity of a Genshin Asset, read from its game renderers' materials.

The character shader draws an alpha-blended part with the blend factors ``_SrcBlendMode`` SrcAlpha and
``_DstBlendMode`` OneMinusSrcAlpha, and every opaque or cutout part with One and Zero. A blended part's
``_MainAlpha`` scalar scales its alpha. Other blend factors are not modeled, so such a
component is reported instead of recorded.

A renderer with more materials than its mesh has sections draws the last section again with each extra
material. A Zero/SrcColor pass (a multiplying shadow pass) is skipped; the component takes the one remaining
pass's facts, and several remaining passes are not modeled.
"""

from app.assets import opacity as opacity_sidecar
from . import materials, unity_index
from .runtime import ExtractionCancelled, check_cancelled

# UnityEngine.Rendering.BlendMode values.
ZERO, ONE, SRC_COLOR, SRC_ALPHA, ONE_MINUS_SRC_ALPHA = 0.0, 1.0, 3.0, 5.0, 10.0
OPACITY_SCALAR = "_MainAlpha"
# The reader copies a material's fields must agree on.
COMPARE = ("textures", "floats")


def material_facts(floats):
    """``(blend mode, opacity)`` of a material's float properties; raises ValueError for blend factors not modeled.

    A skipped shadow pass is ``("shadow", None)``."""
    blend = floats.get("_SrcBlendMode"), floats.get("_DstBlendMode")
    if blend == (ZERO, SRC_COLOR):
        return "shadow", None
    if blend == (ONE, ZERO):
        return "opaque", None
    if blend == (SRC_ALPHA, ONE_MINUS_SRC_ALPHA):
        return "translucent", materials.unit(floats.get(OPACITY_SCALAR))
    raise ValueError("The material's blend factors are not modeled.")


def _passes(reader, row, entries, position, sections):
    """The facts of every material drawing section *position* of one renderer: its own slot, plus every extra
    material when it is the last section."""
    if position >= len(entries):
        raise ValueError("A renderer lacks the component's material slot.")
    slots = [position, *(range(sections, len(entries)) if position == sections - 1 else ())]
    facts = []
    for slot in slots:
        if not isinstance(entries[slot], dict):
            raise ValueError("A renderer lacks the component's material slot.")
        _locator, material = reader.material(row, entries[slot], COMPARE)
        floats = (material or {}).get("floats")
        if not isinstance(floats, dict):
            raise ValueError("The material could not be read.")
        facts.append((*material_facts(floats), material.get("name")))
    drawn = [fact for fact in facts if fact[0] != "shadow"]
    if len(drawn) != 1:
        raise ValueError("The component's material passes are not modeled.")
    return drawn[0]


def _component_facts(reader, chosen, routed, number, count):
    """The one ``(blend mode, opacity, material name)`` every renderer draws the captured component with."""
    found = set()
    for native in chosen["native"][number]:
        sections = native["mesh"]["sections"]
        positions = [position for position, section in enumerate(sections) if section["count"] == count]
        for row in routed.get(unity_index.identity(native["row"]), ()):
            entries = (reader.renderer(row) or {}).get("materials")
            if not isinstance(entries, list):
                raise ValueError("A renderer's materials could not be read.")
            found.update(_passes(reader, row, entries, position, len(sections)) for position in positions)
    if not found:
        raise ValueError("No renderer proves the component's material.")
    if len(found) > 1:
        raise ValueError("The renderers' materials for the component disagree.")
    return next(iter(found))


def component_opacity(reader, chosen, captured, routed, cancel):
    """``(objects, unread)``: the ``Opacity.json`` entries by object folder and the components not recorded.

    *routed* maps a native mesh identity to the renderer rows that draw it. A component is recorded only when
    every renderer's material for the component's section agrees; a failed read never blocks extraction."""
    objects, unread = {}, []
    for number in sorted(chosen["matched"]):
        check_cancelled(cancel)
        component = captured[number]
        try:
            mode, opacity, name = _component_facts(reader, chosen, routed, number, component["index_count"])
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as error:
            unread.append(dict(object=component["object"], index_offset=component["first_index"],
                               reason=str(error) if isinstance(error, ValueError) else "The material could not be read."))
            continue
        objects.setdefault(component["object"], []).append(opacity_sidecar.entry(
            component["first_index"], component["index_count"], mode, opacity, name))
    return objects, unread
