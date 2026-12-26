"""Component blend and opacity of a Unity Asset, read from the materials of the renderers that draw it.

Each game supplies ``facts(floats)``, which maps one material's float properties to
``(blend mode, opacity, depth write)`` or raises ValueError for blend factors it does not model, and ``compare(material)``, the part of a material
copies must agree on. A component is recorded only when every renderer's material for its section agrees;
anything else is reported as unread, never guessed.

A renderer with more materials than its mesh has sections draws the last section again with each extra
material. A pass whose blend mode is ``"shadow"`` (a multiplying shadow pass) is skipped; the component
takes the one remaining pass's facts, and several remaining passes are not modeled.
"""

from app.assets import opacity as opacity_sidecar
from . import unity_prop_textures
from .runtime import ExtractionCancelled, check_cancelled


def material_pass(reader, row, entries, position, sections, facts, compare):
    """The facts of every material drawing section *position* of one renderer: its own slot, plus every extra
    material when it is the last section."""
    if position >= len(entries):
        raise ValueError("A renderer lacks the component's material slot.")
    slots = [position, *(range(sections, len(entries)) if position == sections - 1 else ())]
    found = []
    for slot in slots:
        if not isinstance(entries[slot], dict):
            raise ValueError("A renderer lacks the component's material slot.")
        locator, material = reader.material(row, entries[slot], compare)
        floats = (material or {}).get("floats")
        if not isinstance(floats, dict):
            raise ValueError("The material could not be read.")
        found.append((facts(floats), locator, material, slot))
    drawn = [fact for fact in found if fact[0][0] != "shadow"]
    if len(drawn) != 1:
        raise ValueError("The component's material passes are not modeled.")
    return drawn[0]


def _component_facts(reader, chosen, rows_for, number, count, facts, compare):
    """The one ``(blend mode, opacity, depth write, material name or None)`` every renderer draws the component with.

    Also return the selected passes for optional native evidence. Keep the name only on agreement."""
    found, names, passes = set(), set(), []
    for native in chosen["native"][number]:
        sections = native["mesh"]["sections"]
        positions = [position for position, section in enumerate(sections) if section["count"] == count]
        renderers = list(rows_for(native))
        if not positions or not renderers:
            raise ValueError("No renderer proves the component's material.")
        for row in renderers:
            entries = (reader.renderer(row) or {}).get("materials")
            if not isinstance(entries, list):
                raise ValueError("A renderer's materials could not be read.")
            for position in positions:
                value, locator, material, slot = material_pass(
                    reader, row, entries, position, len(sections), facts, compare)
                passes.append((native["row"], row, position, slot, locator, material))
                found.add(value)
                names.add(material.get("name"))
    if not found:
        raise ValueError("No renderer proves the component's material.")
    if len(found) > 1:
        raise ValueError("The renderers' materials for the component disagree.")
    return (*next(iter(found)), next(iter(names)) if len(names) == 1 else None), passes


def component_opacity(client, index, chosen, captured, rows_for, facts, compare, cancel, collect=None):
    """``(objects, unread, error)``: the ``Materials.json`` entries by object folder, the components not recorded,
    and why none could be read (else None).

    ``rows_for(reader, native)`` yields the renderer rows that draw one native mesh candidate. A failed read
    never blocks extraction. An optional collector receives the same reader and selected passes."""
    reader = unity_prop_textures.Reader(client, index, cancel)
    try:
        return (*_components(reader, chosen, captured, lambda native: rows_for(reader, native),
                             facts, compare, cancel, collect), None)
    except ExtractionCancelled:
        raise
    except (ValueError, KeyError, TypeError, OSError) as error:
        return {}, [], str(error) if isinstance(error, ValueError) else "The component materials could not be read."


def _components(reader, chosen, captured, rows_for, facts, compare, cancel, collect):
    objects, unread, selected = {}, [], []
    for number in sorted(chosen["matched"]):
        check_cancelled(cancel)
        component = captured[number]
        try:
            (mode, opacity, depth_write, name), passes = _component_facts(
                reader, chosen, rows_for, number, component["index_count"], facts, compare)
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as error:
            unread.append(dict(object=component["object"], index_offset=component["first_index"],
                               reason=str(error) if isinstance(error, ValueError) else "The material could not be read."))
            continue
        objects.setdefault(component["object"], []).append(opacity_sidecar.entry(
            component["first_index"], component["index_count"], mode, opacity, name, depth_write=depth_write))
        if collect:
            selected.append((number, passes))
    # Optional texture fingerprints share the reader budget. Prove every blend before spending it on images.
    for number, passes in selected:
        check_cancelled(cancel)
        collect(reader, number, passes)
    return objects, unread
