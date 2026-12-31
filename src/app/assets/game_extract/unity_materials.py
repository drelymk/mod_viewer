"""Unity material evidence for proven native sections. No material names select features."""

import hashlib

from app.assets import material_evidence as evidence, opacity
from . import unity_index, unity_opacity, unity_surface
from .runtime import ExtractionCancelled, check_cancelled


def _describe(reader, locator, material, staging):
    textures = {}
    for item in material["textures"]:
        name = item["name"]
        if name in textures:
            raise ValueError("Duplicate native texture property.")
        image = reader.texture(locator, item["texture"])
        if image is None:
            staging.texture_failures.append(dict(material=unity_index.identity(locator), slot=name,
                                                 **reader.texture_failure(locator, item["texture"])))
        # Unresolved properties are explicit. Never substitute another layer.
        textures[name] = None if image is None else dict(
            width=image["width"], height=image["height"], format=image["format"],
            sha256=hashlib.sha256(image["data"]).hexdigest())
        if image and (name in unity_surface.SLOTS or (staging.compare_bc7 and image["format"] == 25)):
            staging.remember(textures[name], image["data"])
    return dict(name=material["name"], floats=material["floats"], textures=textures,
                colors=material.get("colors", {}), transforms=material.get("transforms", {}))


def _common(left, right):
    """Intersect independently verified facts. A variant name cannot label the whole component."""
    def agreed(field):
        return {k: v for k, v in left[field].items() if k in right[field] and right[field][k] == v}

    return dict(name=left["name"] if left["name"] == right["name"] else "",
                floats=agreed("floats"), textures=agreed("textures"),
                colors=agreed("colors"), transforms=agreed("transforms"))


def _resolve(reader, passes, cache, staging, *, intersect=False):
    result, sources = None, []
    for mesh, row, position, slot, locator, material in passes:
        entry = reader.renderer(row)["materials"][slot]
        copies = [(locator, material)] if "textures" in entry else [
            (copy, reader.read(copy)) for copy in reader.locate(row, entry["pointer"])]
        for location, description in copies:
            identity = unity_index.identity(location)
            if identity not in cache:
                current = _describe(reader, location, description, staging)
                evidence.validate_facts(current)
                cache[identity] = description, current
            previous, current = cache[identity]
            if previous != description:
                raise ValueError("Conflicting descriptions for one native material.")
            if result is None:
                result = current
            elif result != current:
                if not intersect:
                    raise ValueError("Renderer or section disagreement.")
                result = _common(result, current)
            sources.append(dict(mesh=unity_index.identity(mesh), renderer=unity_index.identity(row), section=position,
                                slot=slot, material=identity))
    if not result:
        raise ValueError("No native material.")
    return result, sources


def extract(client, index, chosen, captured, output, cancel, *, rows_for, facts_for, compare, runtime, fingerprint,
            intersect=False):
    """Stage even an empty result so a successful re-extraction retires old evidence."""
    materials, cache, rows, proven = {}, {}, [], set()

    staging = unity_surface.Staging(output, cancel, compare_bc7=runtime.EXTRACTION == "gi")

    def collect(reader, number, passes):
        component = captured[number]
        try:
            facts, sources = _resolve(reader, passes, cache, staging, intersect=intersect)
            key = evidence.material_id(facts)
            geometry = evidence.geometry_proof(component["positions"], component["uv"], component["indices"])
            row = {k: component[k] for k in ("object", "geometry_hash", "first_index", "index_count",
                                              "metadata_sha256", "vertex_sha256", "index_sha256")}
            row.update(material=key, sources=sources, triangles=geometry)
            staging.plan(component, row, facts)
            materials[key] = facts
            rows.append(row)
            proven.add(number)
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, AttributeError, OSError, IndexError, OverflowError):
            return

    objects, unread, error = unity_opacity.component_opacity(
        client, index, chosen, captured, rows_for, facts_for, compare, cancel, collect)
    version = fingerprint(client.root) if rows and getattr(client, "root", None) else None
    native = dict(extractor=runtime.INDEX_VERSION, game_fingerprint=version,
                  avatar=chosen["source"], materials=materials, components=rows)
    check_cancelled(cancel)
    try:
        opacity.write(output, objects, game=runtime.EXTRACTION, evidence=native)
    except OverflowError:
        # Retire oversized proofs without losing usable blend settings.
        rows.clear()
        materials.clear()
        proven.clear()
        opacity.write(output, objects, game=runtime.EXTRACTION, evidence=native)
    if rows:
        staging.publish()
    missing = [dict(object=captured[i].get("object"), first_index=captured[i].get("first_index"))
               for i in sorted(chosen["matched"]) if i not in proven]
    return dict(material_components=len(rows), unread_materials=missing,
                opacity_components=sum(map(len, objects.values())), unread_opacity=unread,
                **({"surface_maps": staging.report} if rows and staging.report else {}),
                **({"texture_failures": staging.texture_failures} if staging.texture_failures else {}),
                **({"opacity_error": error} if error else {}))
