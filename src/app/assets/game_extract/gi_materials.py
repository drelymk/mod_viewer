"""GIMI material evidence for proven native sections. No material names select features."""

import hashlib
import json
from pathlib import Path

from app.assets import material_evidence as evidence
from . import gi_index, gi_opacity, gi_runtime, unity_index, unity_opacity, unity_prop_textures
from .runtime import ExtractionCancelled, check_cancelled


def _describe(reader, locator, material):
    textures = {}
    for item in material["textures"]:
        name = item["name"]
        if name in textures:
            raise ValueError("Duplicate native texture property.")
        image = reader.texture(locator, item["texture"])
        # Unresolved properties are explicit. Never substitute another layer.
        textures[name] = None if image is None else dict(
            width=image["width"], height=image["height"], format=image["format"],
            sha256=hashlib.sha256(image["data"]).hexdigest())
    return dict(name=material["name"], floats=material["floats"], textures=textures)


def _resolve(reader, natives, routed, count, cache):
    result, sources = None, []
    for native in natives:
        mesh = unity_index.identity(native["row"])
        sections = native["mesh"]["sections"]
        matches = [i for i, section in enumerate(sections) if section["count"] == count]
        if not matches or not routed.get(mesh):
            raise ValueError("Missing section or renderer.")
        for row in routed[mesh]:
            entries = (reader.renderer(row) or {}).get("materials")
            if not isinstance(entries, list):
                raise ValueError("Missing material slots.")
            for position in matches:
                _, locator, material, slot = unity_opacity.material_pass(
                    reader, row, entries, position, len(sections), gi_opacity.material_facts,
                    ("name", "textures", "floats"))
                identity = unity_index.identity(locator)
                if identity not in cache:
                    cache[identity] = material, _describe(reader, locator, material)
                previous, current = cache[identity]
                if previous != material:
                    raise ValueError("Conflicting descriptions for one native material.")
                if result is not None and result != current:
                    raise ValueError("Renderer or section disagreement.")
                result = current
                sources.append(dict(mesh=mesh, renderer=unity_index.identity(row), section=position,
                                    slot=slot, material=identity))
    if not result:
        raise ValueError("No native material.")
    return result, sources


def extract(client, index, chosen, captured, routed, output, cancel):
    """Stage even an empty result so a successful re-extraction retires old evidence."""
    reader = unity_prop_textures.Reader(client, index, cancel)
    materials, cache, rows, unread = {}, {}, [], []
    for number in sorted(chosen["matched"]):
        check_cancelled(cancel)
        component = captured[number]
        try:
            facts, sources = _resolve(reader, chosen["native"][number], routed, component["index_count"], cache)
            evidence.validate_facts(facts)
            key = evidence.material_id(facts)
            geometry = evidence.geometry_proof(component["positions"], component["uv"], component["indices"])
            row = {k: component[k] for k in ("object", "geometry_hash", "first_index", "index_count",
                                              "metadata_sha256", "vertex_sha256", "index_sha256")}
            row.update(material=key, sources=sources, triangles=geometry)
            materials[key] = facts
            rows.append(row)
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError, AttributeError, OSError, IndexError, OverflowError):
            unread.append(dict(object=component.get("object"), first_index=component.get("first_index")))
    version = gi_index.fingerprint(client.root) if rows and getattr(client, "root", None) else None
    document = dict(format=evidence.FORMAT, version=evidence.VERSION, game=gi_runtime.EXTRACTION,
                    extractor=gi_runtime.INDEX_VERSION, game_fingerprint=version,
                    avatar=chosen["source"], materials=materials, components=rows)
    data = json.dumps(document, separators=(",", ":"), allow_nan=False).encode()
    if len(data) > evidence.MAX_BYTES:
        # Retire stale evidence without blocking the independent rig and opacity outputs.
        unread.extend(dict(object=row["object"], first_index=row["first_index"]) for row in rows)
        rows.clear()
        materials.clear()
        data = json.dumps(document, separators=(",", ":"), allow_nan=False).encode()
    check_cancelled(cancel)
    (Path(output) / evidence.FILENAME).write_bytes(data)
    return dict(material_components=len(rows), unread_materials=unread)
