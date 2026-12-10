"""Neverness To Everness character Assets built from the game archives.

Each skeletal mesh of a character becomes one WWMI-layout object folder: one component per
drawn section, with the section's base color texture. Object folder names and ``vb0_hash``
are synthetic (the SHA-256 of the mesh package path); they identify a package for this viewer
only and are not 3DMigoto hashes.
"""

import hashlib
import json
from pathlib import Path
import struct

from app.assets.index.index import MAX_CHARACTER_MESHES, MAX_CHARACTERS
from . import nte_runtime
from .native import read_mesh
from .pipeline import NTE_LAYOUT, document, package_name
from .runtime import ExtractionCancelled, check_cancelled
from .wuwa_props import _dds


PLAYER_ROOT = NTE_LAYOUT.search_root
# Character folders live under either root (many outfits ship in the second); a folder name is the character id.
PLAYER_ROOTS = (PLAYER_ROOT, *NTE_LAYOUT.extra_search_roots)
MAX_PALETTE = 256
MAX_MATERIAL_DEPTH = 4
DEFAULT_CLIP = 0.3333
OPAQUE_BLEND = "BLEND_Opaque"
MASKED_BLEND = "BLEND_Masked"
SYNTHETIC_HASH_NOTE = "Object hashes are synthetic (SHA-256 of the game package path), not 3DMigoto hashes."
STRIDE = 68
# (semantic, index, format, byte offset) of the stride-68 vertex layout the WWMI component reader expects.
ELEMENTS = [("POSITION", 0, "R32G32B32_FLOAT", 0), ("TANGENT", 0, "R8G8B8A8_SNORM", 12),
            ("NORMAL", 0, "R8G8B8A8_SNORM", 16), ("BLENDWEIGHTS", 0, "R8G8B8A8_UNORM", 20),
            ("BLENDINDICES", 0, "R8G8B8A8_UINT", 24), ("BLENDWEIGHTS", 1, "R8G8B8A8_UNORM", 28),
            ("BLENDINDICES", 1, "R8G8B8A8_UINT", 32)] + [("TEXCOORD", i, "R32G32_FLOAT", 36 + 8 * i) for i in range(4)]


def _format_text():
    lines = [f"stride: {STRIDE}", "topology: trianglelist", "format: DXGI_FORMAT_R32_UINT"]
    for number, (name, index, form, offset) in enumerate(ELEMENTS):
        lines += [f"element[{number}]:", f"  SemanticName: {name}", f"  SemanticIndex: {index}", f"  Format: {form}",
                  "  InputSlot: 0", f"  AlignedByteOffset: {offset}", "  InputSlotClass: per-vertex", "  InstanceDataStepRate: 0"]
    return "\n".join(lines) + "\n"


FORMAT_TEXT = _format_text()


def _skin_meshes(client, under):
    """The folder's top-level ``skin`` meshes; a folder without one (some outfits name the body mesh after the
    folder alone) offers every top-level skeletal mesh instead, so beside-skin props never join a skinned body."""
    meshes = client.search("skin", "SkeletalMesh", under, recursive=False) or client.search("", "SkeletalMesh", under, recursive=False)
    return sorted(set(meshes))[:MAX_CHARACTER_MESHES]


class AmbiguousCharacter(ValueError):
    pass


def _character_meshes(client, character, roots=PLAYER_ROOTS):
    """The meshes of the character folder *character*, from the one player root that holds meshes for it.

    A folder name with meshes under more than one root names two characters; it is refused, not guessed."""
    found = [meshes for root in roots if (meshes := _skin_meshes(client, f"{root}/{character}"))]
    if len(found) > 1:
        raise AmbiguousCharacter("This character folder exists in more than one game folder.")
    return found[0] if found else []


def list_characters(client, cancel):
    """The character folders under the player roots that hold skin meshes: ``[{"id", "meshes"}]``.

    Game paths compare case-insensitively, so folder names do too; an ambiguous name is left out."""
    roots = {}
    for root in PLAYER_ROOTS:
        for name in client.folders(root):
            roots.setdefault(name.casefold(), (name, []))[1].append(root)
    characters = []
    for name, held in roots.values():
        check_cancelled(cancel)
        try:
            meshes = _character_meshes(client, name, held)
        except AmbiguousCharacter:
            continue
        if meshes:
            characters.append({"id": name, "meshes": meshes})
    return sorted(characters, key=lambda item: item["id"])[:MAX_CHARACTERS]


def bc3_reaches(data, threshold):
    """Whether any BC3 (DXT5) alpha texel decodes to at least *threshold*."""
    if len(data) % 16:
        raise ValueError("The texture data is incomplete.")
    for offset in range(0, len(data), 16):
        block = data[offset:offset + 8]
        # An 8-value palette stays at or below its larger endpoint.
        if block[0] > block[1] and max(block[0], block[1]) < threshold:
            continue
        if any(value >= threshold for value in alpha_block(block)):
            return True
    return False


def alpha_block(block):
    """The 16 decoded alpha values of one 8-byte BC3 alpha block (endpoints, then 48 bits of 3-bit indices)."""
    a0, a1 = block[0], block[1]
    if a0 > a1:
        palette = [a0, a1] + [((8 - k) * a0 + (k - 1) * a1 + 3) // 7 for k in range(2, 8)]
    else:
        palette = [a0, a1] + [((6 - k) * a0 + (k - 1) * a1 + 2) // 5 for k in range(2, 6)] + [0, 255]
    bits = int.from_bytes(block[2:8], "little")
    return [palette[(bits >> (3 * texel)) & 7] for texel in range(16)]


def blend_mode(blend):
    """The viewer blend mode of an engine blend name: ``opaque``, ``masked`` or ``translucent`` (every other family)."""
    return {OPAQUE_BLEND: "opaque", MASKED_BLEND: "masked"}.get(blend, "translucent")


def skip_reason(blend, clip, texture):
    """Why a section is not drawn, or None. ``texture`` is the decoded BaseColor ``{"format", "data"}`` or None.

    Translucent families are drawn (alpha blended by the viewer). A masked part whose BC3 alpha never
    reaches its clip value is clipped away in game, so it is not drawn."""
    if blend == MASKED_BLEND and texture is not None and texture.get("format") == "PF_DXT5":
        threshold = round(clip * 255)
        if not bc3_reaches(texture["data"], threshold):
            return "The alpha mask clips every texel of the BaseColor texture."
    return None


def _snorm(value):
    return max(-127, min(127, round(value * 127)))


def _vertex_buffer(mesh, native, slots):
    normals = mesh.get("normals") or [(0.0, 0.0, 1.0)] * len(mesh["positions"])
    buffer = bytearray()
    for vertex in native:
        x, y, z = mesh["positions"][vertex]
        nx, ny, nz = normals[vertex]
        influences = sorted(mesh["weights"][vertex], key=lambda item: -item[1])[:8]
        influences += [(0, 0)] * (8 - len(influences))
        ids = [slots[bone] if weight else 0 for bone, weight in influences]
        weights = [weight for _, weight in influences]
        buffer += struct.pack("<3f", x, y, z) + struct.pack("<4b", 127, 0, 0, 127)
        buffer += struct.pack("<4b", _snorm(nx), _snorm(ny), _snorm(nz), 0)
        buffer += bytes(weights[:4]) + bytes(ids[:4]) + bytes(weights[4:]) + bytes(ids[4:])
        for channel in range(4):
            buffer += struct.pack("<2f", *(mesh["uv"][channel][vertex] if channel < len(mesh["uv"]) else (0.0, 0.0)))
    return bytes(buffer)


def _properties(row):
    value = row.get("Properties") if isinstance(row, dict) else None
    return value if isinstance(value, dict) else {}


def _instance(rows):
    return next((row for row in rows if isinstance(row, dict) and row.get("Type") == "MaterialInstanceConstant"), None)


def _overrides(row):
    value = _properties(row).get("BasePropertyOverrides")
    return value if isinstance(value, dict) else {}


def _blend_name(value):
    return value.rsplit("::", 1)[-1] if isinstance(value, str) and value else None


def _unit(value):
    """*value* as a float when it is a number in [0, 1], else None."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1:
        return float(value)
    return None


def _clip(value):
    unit = _unit(value)
    return DEFAULT_CLIP if unit is None else unit


class _State:
    """Caches and report collections for one Asset build."""

    def __init__(self, client, character, cancel):
        self.client, self.character, self.cancel = client, character, cancel
        self.work = client.work / "nte-asset"
        self.materials, self.textures = {}, {}
        self.skipped, self.texture_warnings, self.meshes = [], [], []

    def rows(self, package, folder):
        check_cancelled(self.cancel)
        rows = document(self.client.export("json", package, folder)[0])
        if not isinstance(rows, list):
            raise ValueError("The game metadata is incomplete.")
        return rows

    def material(self, package):
        """Blend mode, alpha clip value and texture parameters of one material package (cached)."""
        if package in self.materials:
            return self.materials[package]
        folder = self.work / "materials" / hashlib.sha256(package.encode("utf-8")).hexdigest()[:12]
        rows = self.rows(package, folder)
        params, opacity = {}, None
        for row in rows:
            for entry in _properties(row).get("ScalarParameterValues") or []:
                if isinstance(entry, dict) and (entry.get("ParameterInfo") or {}).get("Name") == "Opacity":
                    opacity = _unit(entry.get("ParameterValue"))
            for entry in _properties(row).get("TextureParameterValues") or []:
                if not isinstance(entry, dict):
                    continue
                name = (entry.get("ParameterInfo") or {}).get("Name")
                value = package_name((entry.get("ParameterValue") or {}).get("ObjectPath"))
                if isinstance(name, str) and value:
                    params[name] = value
        clip = _clip(_overrides(_instance(rows)).get("OpacityMaskClipValue"))
        blend, current = None, rows
        for _ in range(MAX_MATERIAL_DEPTH):
            instance = _instance(current)
            blend = _blend_name(_overrides(instance).get("BlendMode"))
            if blend is None:
                material = next((row for row in current if isinstance(row, dict) and row.get("Type") == "Material"), None)
                blend = _blend_name(_properties(material).get("BlendMode"))
            if blend is not None:
                break
            parent = package_name((_properties(instance).get("Parent") or {}).get("ObjectPath"))
            if not parent:
                break
            current = self.rows(parent, folder)
        facts = dict(blend=blend or OPAQUE_BLEND, clip=clip, params=params, opacity=opacity)
        self.materials[package] = facts
        return facts

    def texture(self, package):
        """The decoded top mip of one texture (cached); raises ValueError with a portable reason."""
        if package not in self.textures:
            check_cancelled(self.cancel)
            try:
                file, info = self.client.texture(package, self.work / "tex" / hashlib.sha256(package.encode("utf-8")).hexdigest()[:12])
                self.textures[package] = dict(info, data=Path(file).read_bytes())
            except ExtractionCancelled:
                raise
            except ValueError as error:
                self.textures[package] = str(error)
        entry = self.textures[package]
        if isinstance(entry, str):
            raise ValueError(entry)
        return entry


def _sections(state, package, mesh, folder):
    """The mesh's drawn sections as (first, count, material package, BaseColor package, blend mode, opacity), recording skips."""
    rows = state.rows(package, folder / "meta")
    skeletal = [row for row in rows if isinstance(row, dict) and row.get("Type") == "SkeletalMesh"]
    lods = skeletal[0].get("LODModels") if len(skeletal) == 1 else None
    sections = lods[0].get("Sections") if isinstance(lods, list) and lods and isinstance(lods[0], dict) else None
    materials = skeletal[0].get("SkeletalMaterials") if len(skeletal) == 1 else None
    if not isinstance(sections, list) or not isinstance(materials, list):
        raise ValueError("The game mesh metadata is incomplete.")
    by_base = {section.get("BaseIndex"): section for section in sections if isinstance(section, dict)}
    kept = []
    for first, count in mesh["sections"]:
        section = by_base.get(first)
        slot = section.get("MaterialIndex") if section else None
        if type(slot) is not int or not 0 <= slot < len(materials):
            raise ValueError("The game mesh sections do not match its material slots.")
        material = package_name(((materials[slot] or {}).get("Material") or {}).get("ObjectPath"))
        if not material:
            # An empty slot has no blend mode or texture to prove, so the section is not drawn.
            state.skipped.append(dict(mesh=package, material=None, reason="The mesh section's material slot is empty."))
            continue
        facts = state.material(material)
        base = facts["params"].get("BaseColor")
        reason, texture = None, None
        try:
            if facts["blend"] == MASKED_BLEND and base:
                texture = state.texture(base)
            reason = skip_reason(facts["blend"], facts["clip"], texture)
        except ValueError as error:
            state.texture_warnings.append(dict(texture=base, reason=str(error)))
        if reason:
            state.skipped.append(dict(mesh=package, material=material, reason=reason))
            continue
        kept.append((first, count, material, base, blend_mode(facts["blend"]), facts["opacity"]))
    return kept


def _write_object(state, package, payload):
    """Write one mesh's object folder into *payload*; returns its report entry, or None when nothing is drawn."""
    check_cancelled(state.cancel)
    vb0 = hashlib.sha256(package.encode("utf-8")).hexdigest()[:8]
    folder = state.work / vb0
    mesh = read_mesh(state.client.export("mesh", package, folder / "mesh")[0], normals=True)
    kept = _sections(state, package, mesh, folder)
    if not kept:
        return None
    parts = []
    for ordinal, (first, count, material, base, mode, opacity) in enumerate(kept):
        indices = mesh["indices"][first:first + count]
        native = list(dict.fromkeys(indices))
        local = {vertex: number for number, vertex in enumerate(native)}
        palette = sorted({bone for vertex in native for bone, _ in mesh["weights"][vertex]})
        if len(palette) > MAX_PALETTE:
            raise ValueError("A game mesh part uses more bones than one component can hold.")
        slots = {bone: number for number, bone in enumerate(palette)}
        parts.append(dict(ordinal=ordinal, count=count, native=native, material=material, base=base, mode=mode, opacity=opacity,
                          vb=_vertex_buffer(mesh, native, slots),
                          ib=struct.pack(f"<{count}I", *(local[index] for index in indices))))
    # One file per texture per object, named by the ordinals of the components that reference it.
    users = {}
    for part in parts:
        if part["base"]:
            users.setdefault(part["base"], []).append(part["ordinal"])
    textures = {}
    for texture_package, ordinals in users.items():
        try:
            info = state.texture(texture_package)
            dds = _dds(info, info["srgb"])
        except ExtractionCancelled:
            raise
        except ValueError as error:
            state.texture_warnings.append(dict(texture=texture_package, reason=str(error)))
            continue
        digest = hashlib.sha256(info["data"]).hexdigest()[:8]
        name = "Components-" + "-".join(map(str, ordinals)) + f" t={digest}.dds"
        textures[texture_package] = (digest, name, dds)
    out = payload / vb0
    out.mkdir(parents=True)
    components, index_total, vertex_total = [], 0, 0
    for part in parts:
        number = part["ordinal"]
        (out / f"Component {number}.fmt").write_text(FORMAT_TEXT, encoding="utf-8")
        (out / f"Component {number}.vb").write_bytes(part["vb"])
        (out / f"Component {number}.ib").write_bytes(part["ib"])
        rows = []
        if part["base"] in textures:
            digest, name, dds = textures[part["base"]]
            (out / name).write_bytes(dds)
            rows.append(["TextureSlot00", ".dds", digest, name, "Diffuse"])
        component = dict(component_name=f"Object_{vb0} Component{number + 1:03d} {part['material'].rsplit('/', 1)[-1]}",
                         classification="A", index_offset=index_total, index_count=part["count"],
                         vertex_count=len(part["native"]), ib_hash=vb0, texture_hashes=[rows], blend_mode=part["mode"])
        if part["opacity"] is not None:
            component["opacity"] = part["opacity"]
        components.append(component)
        index_total += part["count"]
        vertex_total += len(part["native"])
    metadata = dict(format="mod-viewer", components=components, vb0_hash=vb0, vertex_count=vertex_total,
                    index_count=index_total,
                    source=dict(game=nte_runtime.EXTRACTION, character=state.character, mesh=package))
    (out / "Metadata.json").write_text(json.dumps(metadata, indent=1), encoding="utf-8")
    return dict(mesh=package, object=vb0, components=len(components), vertex_count=vertex_total, index_count=index_total)


def build_asset(client, character, payload_dir, cancel):
    """Write one object folder per skeletal mesh of *character* into *payload_dir* (the Asset root).

    Returns the report dict, which is also written as ``extraction_report.json`` in that folder."""
    if not isinstance(character, str) or not character or "/" in character or "\\" in character or character in (".", ".."):
        raise ValueError("Choose a character from the game list.")
    meshes = _character_meshes(client, character)
    if not meshes:
        raise ValueError("The selected character has no skeletal meshes.")
    state = _State(client, character, cancel)
    payload = Path(payload_dir)
    payload.mkdir(parents=True, exist_ok=True)
    for package in meshes:
        check_cancelled(cancel)
        entry = _write_object(state, package, payload)
        if entry is not None:
            state.meshes.append(entry)
    components = sum(entry["components"] for entry in state.meshes)
    if not components:
        if state.skipped and all(item["material"] is None for item in state.skipped):
            raise ValueError("This character has no materials. Try another variant.")
        raise ValueError("No drawn game sections were found for this character.")
    report = dict(format="mod-viewer-nte-asset", version=1, game=nte_runtime.EXTRACTION, character=character,
                  hashes=SYNTHETIC_HASH_NOTE, meshes=state.meshes, components=components,
                  skipped_sections=state.skipped,
                  texture_warnings=[dict(item) for item in {(w["texture"], w["reason"]): w for w in state.texture_warnings}.values()])
    (payload / "extraction_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report
