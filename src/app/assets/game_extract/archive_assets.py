"""Character Assets built straight from Unreal game archives (shared by the archive-reading games).

Each skeletal mesh of a character becomes one WWMI-layout object folder: one component per
drawn section, with the section's base color texture. Object folder names and ``vb0_hash``
are synthetic (the SHA-256 of the mesh package path); they identify a package for this viewer
only and are not 3DMigoto hashes. Game-specific values (which meshes, which material parameters)
come from the caller: the game's adapter or its profile.
"""

import hashlib
import json
from pathlib import Path
import struct

from app.assets import opacity as opacity_sidecar, paths
from app.assets.index.index import MAX_CHARACTERS
from app.assets.loader.component_metadata import _metadata_paths
from .unreal_materials import MaterialExport
from .materials import MASKED_BLEND, MaterialReader, blend_mode, mesh_sections, section_material
from .native import read_mesh
from .pipeline import document
from .runtime import ExtractionCancelled, check_cancelled
from .wuwa_props import _dds


MAX_PALETTE = 256
FULLY_MASKED = "The alpha mask clips every texel of the BaseColor texture."
SYNTHETIC_HASH_NOTE = "Object hashes are synthetic (SHA-256 of the game package path), not 3DMigoto hashes."
STRIDE = 68
MAX_UV_CHANNELS = 4
# (semantic, index, format, byte offset) of the stride-68 vertex layout the WWMI component reader expects.
# Every vertex reserves four texture coordinate channels; a component declares only the channels its
# mesh has (rig extraction proves each declared channel against the game mesh).
ELEMENTS = [("POSITION", 0, "R32G32B32_FLOAT", 0), ("TANGENT", 0, "R8G8B8A8_SNORM", 12),
            ("NORMAL", 0, "R8G8B8A8_SNORM", 16), ("BLENDWEIGHTS", 0, "R8G8B8A8_UNORM", 20),
            ("BLENDINDICES", 0, "R8G8B8A8_UINT", 24), ("BLENDWEIGHTS", 1, "R8G8B8A8_UNORM", 28),
            ("BLENDINDICES", 1, "R8G8B8A8_UINT", 32)] + [("TEXCOORD", i, "R32G32_FLOAT", 36 + 8 * i) for i in range(MAX_UV_CHANNELS)]


def check_character(character):
    if not isinstance(character, str) or not character or "/" in character or "\\" in character or character in (".", ".."):
        raise ValueError("Choose a character from the game list.")


class AmbiguousCharacter(ValueError):
    pass


def character_meshes(client, character, roots, find_meshes):
    """The meshes of the character folder *character*, from the one root that holds meshes for it.

    A folder name with meshes under more than one root names two characters; it is refused, not guessed."""
    found = [meshes for root in roots if (meshes := find_meshes(client, root, character))]
    if len(found) > 1:
        raise AmbiguousCharacter("This character folder exists in more than one game folder.")
    return found[0] if found else []


def list_characters(client, cancel, character_roots, find_meshes):
    """The character folders under the roots that hold meshes: ``[{"id", "meshes"}]``.

    Game paths compare case-insensitively, so folder names do too; an ambiguous name is left out."""
    roots = {}
    for root in character_roots:
        for name in client.folders(root):
            roots.setdefault(name.casefold(), (name, []))[1].append(root)
    characters = []
    for name, held in roots.values():
        check_cancelled(cancel)
        try:
            meshes = character_meshes(client, name, held, find_meshes)
        except AmbiguousCharacter:
            continue
        if meshes:
            characters.append({"id": name, "meshes": meshes})
    return sorted(characters, key=lambda item: item["id"])[:MAX_CHARACTERS]


def format_text(uv_channels=MAX_UV_CHANNELS):
    """The component ``.fmt`` text declaring *uv_channels* texture coordinate channels (at least one)."""
    texcoords = max(1, min(MAX_UV_CHANNELS, uv_channels))
    elements = ELEMENTS[:len(ELEMENTS) - MAX_UV_CHANNELS + texcoords]
    lines = [f"stride: {STRIDE}", "topology: trianglelist", "format: DXGI_FORMAT_R32_UINT"]
    for number, (name, index, form, offset) in enumerate(elements):
        lines += [f"element[{number}]:", f"  SemanticName: {name}", f"  SemanticIndex: {index}", f"  Format: {form}",
                  "  InputSlot: 0", f"  AlignedByteOffset: {offset}", "  InputSlotClass: per-vertex", "  InstanceDataStepRate: 0"]
    return "\n".join(lines) + "\n"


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


def skip_reason(blend, clip, texture):
    """Why a section is not drawn, or None. ``texture`` is the decoded BaseColor ``{"format", "data"}`` or None.

    Translucent families are drawn (alpha blended by the viewer). A masked part whose BC3 alpha never
    reaches its clip value is clipped away in game, so it is not drawn."""
    if blend == MASKED_BLEND and texture is not None and texture.get("format") == "PF_DXT5":
        threshold = round(clip * 255)
        if not bc3_reaches(texture["data"], threshold):
            return FULLY_MASKED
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


class AssetState:
    """Caches and report collections for one Asset build."""

    def __init__(self, client, character, cancel, game, base_color, opacity_scalar, work=None):
        self.client, self.character, self.cancel = client, character, cancel
        self.game, self.base_color = game, base_color
        self.work = work if work is not None else client.work / f"{game}-asset"
        self.textures = {}
        self.reader = MaterialReader(self.rows, self.work, opacity_scalar)
        self.skipped, self.texture_warnings, self.meshes = [], [], []
        # Object folder -> the blend mode and opacity of each written component (the Materials.json sidecar).
        self.opacity = {}
        self.materials = MaterialExport()

    def rows(self, package, folder):
        check_cancelled(self.cancel)
        rows = document(self.client.export("json", package, folder)[0])
        if not isinstance(rows, list):
            raise ValueError("The game metadata is incomplete.")
        return rows

    def texture_key(self, material, package):
        from .archive_runtime import Client

        if package and isinstance(self.client, Client):
            reference = self.reader.facts(material)["references"].get(self.base_color)
            if reference and reference != (None, None):
                return package, reference
        return package, None

    def texture(self, package, reference=None):
        """Cache each material-selected export separately, including failures."""
        key = package, reference
        if key not in self.textures:
            check_cancelled(self.cancel)
            try:
                folder = self.work / "tex" / hashlib.sha256(repr(key).encode("utf-8")).hexdigest()[:12]
                selector = {} if reference is None else dict(reference=reference)
                file, info = self.client.texture(package, folder, **selector)
                self.textures[key] = dict(info, data=Path(file).read_bytes())
            except ExtractionCancelled:
                raise
            except ValueError as error:
                self.textures[key] = str(error)
        entry = self.textures[key]
        if isinstance(entry, str):
            raise ValueError(entry)
        return entry


def _sections(state, package, mesh, metadata, *, partial=False):
    """The mesh's drawn sections as (first, count, material package, base color package, blend mode, opacity), recording skips."""
    sections, slots = mesh_sections(metadata)
    kept = []
    for first, count in mesh["sections"]:
        material = section_material(sections, slots, first)
        if not material and partial:
            kept.append((first, count, "", None, "opaque", 1.0))
            continue
        if not material:
            # An empty slot has no blend mode or texture to prove, so the section is not drawn.
            state.skipped.append(dict(mesh=package, material=None, reason="The mesh section's material slot is empty."))
            continue
        try:
            facts = state.reader.facts(material)
        except ExtractionCancelled:
            raise
        except (OSError, ValueError):
            if not partial:
                raise
            kept.append((first, count, material, None, "opaque", 1.0))
            continue
        base = facts["params"].get(state.base_color)
        reason, texture = None, None
        try:
            if facts["blend"] == MASKED_BLEND and base:
                texture = state.texture(*state.texture_key(material, base))
            reason = skip_reason(facts["blend"], facts["clip"], texture)
        except ExtractionCancelled:
            raise
        except ValueError as error:
            state.texture_warnings.append(dict(texture=base, reason=str(error)))
        if reason:
            state.skipped.append(dict(mesh=package, material=material, reason=reason, base_color=base))
            continue
        kept.append((first, count, material, base, blend_mode(facts["blend"]), facts["opacity"]))
    return kept


def _write_object(state, package, payload):
    """Write one mesh's object folder into *payload*; returns its report entry, or None when nothing is drawn."""
    check_cancelled(state.cancel)
    vb0 = hashlib.sha256(package.encode("utf-8")).hexdigest()[:8]
    folder = state.work / vb0
    mesh = read_mesh(state.client.export("mesh", package, folder / "mesh")[0], normals=True)
    kept = _sections(state, package, mesh, state.rows(package, folder / "meta"))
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
        parts.append(dict(ordinal=ordinal, first=first, count=count, native=native, material=material, base=state.texture_key(material, base), mode=mode, opacity=opacity,
                          vb=_vertex_buffer(mesh, native, slots),
                          ib=struct.pack(f"<{count}I", *(local[index] for index in indices))))
    # One file per texture per object, named by the ordinals of the components that reference it.
    users = {}
    for part in parts:
        if part["base"][0]:
            users.setdefault(part["base"], []).append(part["ordinal"])
    textures = {}
    for texture_package, ordinals in users.items():
        try:
            info = state.texture(*texture_package)
            dds = _dds(info, info["srgb"])
        except ExtractionCancelled:
            raise
        except ValueError as error:
            state.texture_warnings.append(dict(texture=texture_package[0], reason=str(error)))
            continue
        digest = hashlib.sha256(info["data"]).hexdigest()[:8]
        name = "Components-" + "-".join(map(str, ordinals)) + f" t={digest}.dds"
        textures[texture_package] = (digest, name, dds)
    out = payload / vb0
    out.mkdir(parents=True)
    components, index_total, vertex_total = [], 0, 0
    for part in parts:
        number = part["ordinal"]
        (out / f"Component {number}.fmt").write_text(format_text(len(mesh["uv"])), encoding="utf-8")
        (out / f"Component {number}.vb").write_bytes(part["vb"])
        (out / f"Component {number}.ib").write_bytes(part["ib"])
        rows = []
        if part["base"] in textures:
            digest, name, dds = textures[part["base"]]
            (out / name).write_bytes(dds)
            rows.append(["TextureSlot00", ".dds", digest, name, "Diffuse"])
        facts = state.reader.facts(part["material"])
        component = dict(component_name=f"Object_{vb0} Component{number + 1:03d} {part['material'].rsplit('/', 1)[-1]}",
                         classification="A", index_offset=index_total, index_count=part["count"],
                         vertex_count=len(part["native"]), ib_hash=vb0, texture_hashes=[rows],
                         unreal={"material": part["material"],
                                 "textures": dict(sorted(facts["params"].items()))})
        state.opacity.setdefault(vb0, []).append(opacity_sidecar.entry(
            index_total, part["count"], part["mode"], part["opacity"], part["material"].rsplit("/", 1)[-1],
            alpha_cutoff=facts["clip"] if part["mode"] == "masked" else None))
        state.materials.add(dict(object=vb0, geometry_hash=vb0, first_index=index_total, index_count=part["count"],
                                 vertex_sha256=hashlib.sha256(part["vb"]).hexdigest(),
                                 index_sha256=hashlib.sha256(part["ib"]).hexdigest()),
                            package, part["first"], facts)
        components.append(component)
        index_total += part["count"]
        vertex_total += len(part["native"])
    metadata = dict(format="mod-viewer", components=components, vb0_hash=vb0, vertex_count=vertex_total,
                    index_count=index_total,
                    source=dict(game=state.game, character=state.character, mesh=package))
    (out / "Metadata.json").write_text(json.dumps(metadata, indent=1), encoding="utf-8")
    return dict(mesh=package, object=vb0, components=len(components), vertex_count=vertex_total, index_count=index_total)


def build_asset(client, character, meshes, payload_dir, cancel, *, game, report_format, base_color, opacity_scalar=None, work=None):
    """Write one object folder per skeletal mesh package in *meshes* into *payload_dir* (the Asset root).

    *game* is the extraction id recorded in metadata and the report, *base_color* the material texture
    parameter bound as the Diffuse and *opacity_scalar* the material scalar holding opacity (None: none).
    Returns the report dict, which is also written as ``extraction_report.json`` in that folder."""
    if not meshes:
        raise ValueError("The selected character has no skeletal meshes.")
    state = AssetState(client, character, cancel, game, base_color, opacity_scalar, work)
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
    report = dict(format=report_format, version=1, game=game, character=character,
                  hashes=SYNTHETIC_HASH_NOTE, meshes=state.meshes, components=components,
                  skipped_sections=state.skipped,
                  texture_warnings=sorted({(w["texture"], w["reason"]): w for w in state.texture_warnings}.values(),
                                          key=lambda warning: (warning["texture"] or "", warning["reason"])))
    report.update(state.materials.write(payload, state.opacity, game))
    (payload / "extraction_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def recorded_character(root, record, game):
    """The character id build_asset recorded in this Asset's metadata, or None."""
    for relative in _metadata_paths(record):
        file = paths.safe_asset_path(root, relative)
        if not file:
            continue
        try:
            source = json.loads(Path(file).read_text(encoding="utf-8-sig")).get("source")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(source, dict) and source.get("game") == game and isinstance(source.get("character"), str):
            return source["character"]
    return None
