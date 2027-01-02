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

from core.games.archive_extraction import unique_parameters
from core.games.registry import extraction_profile
from app.assets.portrait import extraction_settings, map_filename
from app.assets import archive_effects, opacity as opacity_sidecar, paths, surface_effects
from app.assets.loader.component_metadata import _metadata_paths
from app.assets.texture_rows import next_extra_label
from .unreal_materials import MaterialExport
from .materials import MASKED_BLEND, OPAQUE_BLEND, MaterialReader, blend_mode, mesh_sections, parameter_name, section_material
from .native import read_mesh
from .pipeline import document
from .runtime import ExtractionCancelled, check_cancelled
from .unreal_textures import MAX_TEXTURE_BYTES, texture_dds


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


MAX_CHARACTERS = 2000
MAX_CHARACTER_MESHES = 64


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


def _reference(facts, name):
    reference = facts["references"].get(name)
    return None if reference == (None, None) else reference


def _portrait(state, facts, out, paint):
    from app.assets.portrait import COLOR, CONTROLS, LAYERS, blush_values, face_color, face_color_uv, layer_for

    profile = state.portrait
    parent = (facts.get("native") or {}).get("parent")
    layer = layer_for(profile, parent)
    expected = {"ring": "BLEND_Additive", "lash": "BLEND_Modulate", "cornea": "BLEND_Translucent"}
    if not layer or (layer in expected and facts["blend"] != expected[layer]):
        return None
    maps = {}
    result = dict(parent=parent, paint=paint, maps=maps)
    if layer == "face" and (blush := blush_values(profile.get("static_blush"), facts.get("effective"))):
        result["blush"] = blush
    if layer == "face" and (color := face_color(profile.get("faceMulColor"), facts.get("effective"))):
        result["face_color"] = color
        if (uv := face_color_uv(profile.get("faceMulMask"), facts.get("effective"))) is not None:
            result["face_color_uv"] = uv
    values = unique_parameters(facts.get("effective", facts["native"])["floats"].items())
    for key in CONTROLS:
        if key in profile and (value := values.get(profile[key].casefold())) is not None:
            result[key] = value
    for slot in LAYERS[layer]:
        if slot not in profile:
            continue
        if slot == "glow" and getattr(state, "effects", None):
            proof = facts.get("archive") or {}
            if proof.get("compiled", {}).get("glow") is not True:
                continue
            gain = proof["controls"].get("glow_gain")
            if layer == "cornea" and gain is not None:
                result["glowGain"] = gain
            ref = proof["textures"].get(slot)
            if not ref:
                continue
            package = ref["package"]
            reference = _identity(ref)
        else:
            name = parameter_name(facts["params"], profile[slot])
            if not name:
                continue
            package = facts["params"][name]
            reference = _reference(facts, name)
        try:
            info = state.texture(package, reference)
            if info["srgb"] != (slot in COLOR):
                raise ValueError("Unexpected portrait texture color space.")
            dds = texture_dds(info, info["srgb"])
        except ExtractionCancelled:
            raise
        except (OSError, ValueError):
            state.texture_warnings.append(dict(texture=package, reason="Unavailable portrait texture."))
            continue
        filename = map_filename(dds)
        if not (out / filename).exists():
            (out / filename).write_bytes(dds)
        maps[slot] = filename
    return result


def _identity(ref):
    identity = ref["export_index"], ref["export_name"]
    return None if identity == (None, None) else identity


def _atlas_dds(info):
    """Encode linear half-float curve samples in [0,4] for the standard linear DDS path."""
    import numpy as np

    if (info["format"] != "PF_FloatRGBA" or info["width"] != 128 or info["height"] != 128
            or len(info["data"]) != 128 * 128 * 8):
        raise ValueError("Unsupported curve atlas.")
    samples = np.frombuffer(info["data"], dtype="<f2").reshape(128, 128, 4).astype(np.float32)
    if not np.isfinite(samples).all():
        raise ValueError("Non-finite curve samples.")
    pixels = np.rint(samples.clip(0, 4) * (255 / 4)).astype(np.uint8)
    pixels[:, :, 3] = 255
    return texture_dds(dict(info, format="PF_R8G8B8A8", data=pixels.tobytes()), False)


def _auxiliary_dds(slot, info):
    if slot in ("region", "strand", "specular_mask", "coat", "anisotropy", "crystal") and info["srgb"]:
        raise ValueError("Expected a linear mask.")
    if slot == "reflection" and not info["srgb"]:
        raise ValueError("Expected an sRGB reflection.")
    if slot in ("glitter", "glitter_map") and info["format"] == "PF_G8":
        size = info["width"] * info["height"]
        if len(info["data"]) != size or size > MAX_TEXTURE_BYTES // 4:
            raise ValueError("Unsupported glitter mask.")
        rgba = bytearray(size * 4)
        for channel in range(3):
            rgba[channel::4] = info["data"]
        rgba[3::4] = bytes([255]) * size
        info = dict(info, format="PF_R8G8B8A8", data=bytes(rgba))
    return texture_dds(info, info["srgb"])


def _stage_glitter(state, facts, out):
    """Export authored glitter inputs independently of preview shader evidence."""
    if not state.effects:
        return facts
    names = state.effects["textures"]
    data = facts.get("archive")
    if not data:
        controls = {}
        for group in ("floats", "switches", "vectors"):
            values = facts.get("effective", {}).get(group, {})
            for role, parameter in state.effects[group].items():
                if name := parameter_name(values, parameter):
                    controls[role] = values[name]
        data = dict(compiled={}, controls=controls, textures={})
    data = dict(data, textures=dict(data.get("textures", {})), maps=dict(data.get("maps", {})))
    changed = False
    for slot in ("glitter", "glitter_map"):
        name = parameter_name(facts.get("params", {}), names.get(slot)) if names.get(slot) else None
        ref = data["textures"].get(slot)
        if name:
            index, export = facts.get("references", {}).get(name, (None, None))
            ref = dict(package=facts["params"][name], export_index=index, export_name=export)
        if not ref or not ref.get("package") or slot in data["maps"]:
            continue
        try:
            info = state.texture(ref["package"], _identity(ref))
            dds = _auxiliary_dds(slot, info)
            filename = surface_effects.map_filename(dds)
            exists = (out / filename).exists()
            if not exists and len(dds) > state.surface_budget:
                raise ValueError("Surface texture budget exceeded.")
            if not exists:
                (out / filename).write_bytes(dds)
                state.surface_budget -= len(dds)
            data["textures"][slot] = ref
            data["maps"][slot] = filename
            changed = True
        except ExtractionCancelled:
            raise
        except (ValueError, OSError):
            state.texture_warnings.append(dict(texture=ref["package"], reason="Unavailable glitter texture."))
    return dict(facts, archive=data) if changed else facts


def _stage_surface(state, facts, out, paint):
    facts = _stage_glitter(state, facts, out)
    data = facts.get("archive")
    if data and paint and data.get("maps"):
        data = dict(data, paint=paint)
        facts = dict(facts, archive=data)
    if not data or not paint:
        return facts
    config = archive_effects.preview(state.effects, (facts.get("native") or {}).get("parent"), data)
    if not config:
        return facts
    maps = dict(data.get("maps", {}))
    for slot in config["slots"]:
        if slot in maps:
            continue
        ref = data["textures"].get(slot)
        if not ref:
            continue
        package = ref["package"]
        try:
            info = state.texture(package, _identity(ref))
            if slot == "anisotropy" and info["width"] == info["height"] == 1:
                data = dict(data, constant_anisotropy=True)
                continue
            if slot == "atlas":
                if config["kind"] == "strand":
                    curves = state.atlas_curves(package, ref["export_name"] or package.rsplit("/", 1)[-1])
                    name = archive_effects.strand_curve(
                        curves, config["row"], state.effects["strand_ramp"]["curve_pattern"])
                    data = dict(data, strand_curve=name)
                else:
                    data = dict(data, curve_rows=archive_effects.curve_rows(config))
                dds = _atlas_dds(info)
            else:
                dds = _auxiliary_dds(slot, info)
            name = surface_effects.map_filename(dds)
            if not (out / name).exists():
                if len(dds) > state.surface_budget:
                    state.texture_warnings.append(dict(texture=package, reason="Surface texture budget exceeded."))
                    continue
                (out / name).write_bytes(dds)
                state.surface_budget -= len(dds)
            maps[slot] = name
        except ExtractionCancelled:
            raise
        except (ValueError, OSError):
            state.texture_warnings.append(dict(texture=package, reason="Unavailable surface map."))
    if not maps:
        return facts
    return dict(facts, archive=dict(data, maps=maps, paint=paint))


class AssetState:
    """Caches and report collections for one Asset build."""

    def __init__(self, client, character, cancel, game, base_color, opacity_scalar, work=None, *, spec=None, normal_parameter=None):
        self.client, self.character, self.cancel = client, character, cancel
        self.game, self.base_color = game, base_color
        self.work = work if work is not None else client.work / f"{game}-asset"
        self.textures = {}
        self.spec = spec
        self.normal_parameter = spec.normal_parameter if spec else normal_parameter
        self.portrait = extraction_settings(game)
        profile = extraction_profile(game).asset if self.normal_parameter else None
        self.surface = profile.surface_map if profile else None
        self.slot_labels = profile.texture_slot_labels or {} if profile else {}
        self.solid_mask_master = profile.solid_mask_master if profile else None
        self.selected = {}
        self.texture_metadata = {}
        self.atlases = {}
        parameters = {"diffuse": base_color, "normal_map": self.normal_parameter} if self.normal_parameter else None
        if parameters and self.surface and self.surface.require_compiled:
            parameters["material_map"] = self.surface.parameter
        self.surface_budget = MAX_TEXTURE_BYTES
        self.effects = profile.archive_effects if profile else None
        if self.effects:
            parameters.update(self.effects["textures"])
        blush = self.portrait.get("static_blush")
        blush_parameters = None
        if blush:
            names = blush["parameters"]
            blush_parameters = dict(vectors={"color": names["color"]},
                                    floats={key: value for key, value in names.items() if key != "color"})
        self.reader = MaterialReader(self.rows, self.work, opacity_scalar, shader_parameters=parameters,
                                     archive_profile=self.effects, surface_parameters=blush_parameters,
                                     inherit_textures=bool(parameters and not spec),
                                     inherit=bool(spec and spec.inherit_material_parameters))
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
        from .archive_runtime import BaseArchiveClient

        if package and isinstance(self.client, BaseArchiveClient):
            facts = self.reader.facts(material)
            name = parameter_name(facts["params"], self.selected.get(material, self.base_color))
            return package, _reference(facts, name)
        return package, None

    def normal_key(self, material):
        if not self.normal_parameter or not material:
            return None
        facts = self.reader.facts(material)
        if not facts.get("native"):
            return None
        name = parameter_name(facts["params"], self.normal_parameter)
        if not name:
            return None
        return facts["params"][name], _reference(facts, name)

    def shadow_key(self, material):
        if not material:
            return None
        facts = self.reader.facts(material)
        names = [name for name, label in self.slot_labels.items() if label == "ShadowMask"]
        matches = [name for source in names if (name := parameter_name(facts["params"], source))]
        if len(matches) != 1:
            return None
        name = matches[0]
        return facts["params"][name], _reference(facts, name)

    def section_blend(self, facts):
        blend = facts["blend"]
        if self.solid_mask_master and self.reader.solid_mask(facts, self.solid_mask_master):
            return OPAQUE_BLEND
        rule = self.spec.scalar_mask if self.spec else None
        native = facts.get("native")
        if blend == MASKED_BLEND and rule and native:
            family = any(parent in rule.parents for parent in facts["ancestors"])
            if not family and not facts["complete_chain"]:
                family = rule.matches_instance(native)
            if family and rule.solid(facts["effective"]["floats"]):
                return OPAQUE_BLEND
        return blend

    def surface_keys(self, material):
        rule = self.surface
        if not material or not rule:
            return {}
        facts = self.reader.facts(material)
        native = facts.get("native")
        if not native:
            return {}
        if rule.require_compiled and facts.get("surface_compiled") is not True:
            return {}
        params = facts["params"]
        name = parameter_name(params, rule.parameter)
        if not name or not all(parameter_name(params, key) for key in (self.base_color, self.normal_parameter)):
            return {}
        # The packed channels are direct weights only with the compiled identity remaps.
        values = unique_parameters(facts.get("effective", native)["floats"].items())
        for key, default in rule.defaults:
            if values.get(key.casefold(), default) != default:
                return {}
        source = params[name], _reference(facts, name)
        result = {"material_map": source}
        if native["parent"] == rule.emissive_parent:
            result["emission_map"] = source
        return result

    def surface_dds(self, info, package, reference):
        masks = self.surface.encoding == "masks"
        formats = ("PF_DXT1", "PF_DXT5") if masks else ("PF_BC7",)
        compression = str(self.texture_properties(package, reference).get("CompressionSettings")).split("::")[-1]
        if info["srgb"] or info["format"] not in formats or compression != ("TC_Masks" if masks else "TC_BC7"):
            raise ValueError("Expected a linear packed surface texture with matching compression.")
        return texture_dds(info, False)

    def normal_dds(self, info, package, reference):
        if info["format"] != "PF_BC5" or info["srgb"]:
            raise ValueError("Expected a linear BC5 normal map.")
        props = self.texture_properties(package, reference)
        if str(props.get("CompressionSettings")).split("::")[-1] != "TC_Normalmap":
            raise ValueError("The texture has no normal map compression evidence.")
        return texture_dds(info, False)

    def atlas_curves(self, package, name):
        key = package, name
        if key not in self.atlases:
            folder = self.work / "atlas" / hashlib.sha256(package.encode()).hexdigest()[:16]
            matches = [r for r in self.rows(package, folder) if isinstance(r, dict)
                       and r.get("Type") == "CurveLinearColorAtlas" and name and r.get("Name") == name]
            props = matches[0].get("Properties") if len(matches) == 1 else None
            self.atlases[key] = props.get("GradientCurves") if isinstance(props, dict) else None
        return self.atlases[key]

    def texture_properties(self, package, reference):
        if package not in self.texture_metadata:
            folder = self.work / "texture-info" / hashlib.sha256(package.encode()).hexdigest()[:16]
            self.texture_metadata[package] = [(row.get("Name"), row.get("Properties") or {})
                                              for row in self.rows(package, folder)
                                              if isinstance(row, dict) and row.get("Type") == "Texture2D"]
        name = reference[1] if reference else None
        rows = [props for export, props in self.texture_metadata[package] if not name or export == name]
        if len(rows) != 1 or not isinstance(rows[0], dict):
            raise ValueError("The texture export is ambiguous or missing.")
        return rows[0]

    def diffuse(self, material, facts):
        if not self.spec or not facts.get("native"):
            return facts["params"].get(parameter_name(facts["params"], self.base_color))
        if material not in self.selected:
            primary = parameter_name(facts["params"], self.base_color)
            if primary in facts["params"]:
                self.selected[material] = primary
                return facts["params"][primary]
            try:
                self.selected[material] = self._alternative(facts)
            except ExtractionCancelled:
                raise
            except (OSError, ValueError) as error:
                self.texture_warnings.append(dict(texture=material, reason=str(error)))
                self.selected[material] = None
        return facts["params"].get(self.selected[material])

    def _alternative(self, facts):
        params = facts["params"]
        aliases = {key.casefold() for key in self.spec.diffuse_aliases}
        names = [key for key in params if key.casefold() in aliases]
        effect = not names
        if effect:
            if (not self.spec.effect_alpha or facts["blend"] != "BLEND_Translucent"
                    or _gradient_inputs(facts, self.spec.translucent_gradient)):
                return None
            names = list(params)
        if len(names) > 8:
            raise ValueError("Too many alternative material textures to resolve safely.")
        candidates = {}
        for name in names:
            key = params[name], _reference(facts, name)
            props = self.texture_properties(*key)
            if props.get("CompressionSettings", "TC_Default") not in ("TC_Default", "TC_BC7"):
                continue
            group = str(props.get("LODGroup", ""))
            if effect and group != "TEXTUREGROUP_Effects":
                continue
            if any(token in group.lower() for token in ("normalmap", "specular", "shadowmap", "lightmap", "skybox", "_ui")):
                continue
            info = self.texture(*key)
            if info["srgb"] and (not effect or _varying_alpha(info)):
                candidates[key] = name
        if len(candidates) > 1:
            raise ValueError("Multiple material textures could supply the diffuse color.")
        return next(iter(candidates.values()), None)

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


def _sections(state, package, mesh, metadata, *, partial=False, linked=()):
    """The mesh's drawn sections as (first, count, material package, base color package, blend mode, opacity), recording skips."""
    sections, slots = mesh_sections(metadata)
    kept = []
    for first, count in mesh["sections"]:
        material = section_material(sections, slots, first)
        if material in linked:
            kept.append((first, count, material, None, "opaque", 1.0))
            continue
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
        base = state.diffuse(material, facts)
        blend = state.section_blend(facts)
        reason, texture = None, None
        try:
            if blend == MASKED_BLEND and base:
                texture = state.texture(*state.texture_key(material, base))
            reason = skip_reason(blend, facts["clip"], texture)
        except ExtractionCancelled:
            raise
        except ValueError as error:
            state.texture_warnings.append(dict(texture=base, reason=str(error)))
        if reason:
            state.skipped.append(dict(mesh=package, material=material, reason=reason, base_color=base))
            continue
        kept.append((first, count, material, base, blend_mode(blend), facts["opacity"]))
    return kept


def _varying_alpha(texture):
    import io

    from PIL import Image

    if texture["format"] not in ("PF_DXT5", "PF_BC7", "PF_B8G8R8A8", "PF_R8G8B8A8"):
        return False
    if not (0 < texture["width"] <= 4096 and 0 < texture["height"] <= 4096):
        raise ValueError("Unsupported effect texture dimensions.")
    with Image.open(io.BytesIO(texture_dds(texture, False))) as image:
        low, high = image.convert("RGBA").getchannel("A").getextrema()
        return low < high


def _gradient_inputs(facts, rule):
    native = facts.get("effective", facts.get("native"))
    if not rule or not native or facts["blend"] != "BLEND_Translucent":
        return None
    source = native["textures"].get(parameter_name(native["textures"], rule.texture))
    if not source:
        return None
    floats, vectors = native["floats"], native["vectors"]
    scalars = [floats.get(parameter_name(floats, key)) for key in (rule.top_opacity, rule.bottom_opacity, rule.opacity_scale)]
    if any(value is None or not 0 <= value <= 1 for value in scalars):
        return None
    top, bottom, scale = scalars
    upper, lower = (parameter_name(vectors, key) for key in (rule.top_color, rule.bottom_color))
    if upper not in vectors or lower not in vectors:
        return None
    return source["package"], vectors[upper], vectors[lower], top * scale, bottom * scale


def _gradient_texture(state, facts, rule):
    """Approximate a translucent effect with its color texture and a static top-to-bottom UV ramp."""
    inputs = _gradient_inputs(facts, rule)
    if not inputs:
        return None
    reference = _reference(facts, parameter_name(facts["references"], rule.texture))
    texture = state.texture(inputs[0], reference)
    return _bake_gradient(texture, *inputs[1:])


def _bake_gradient(texture, top, bottom, top_alpha, bottom_alpha):
    import io

    import numpy as np
    from PIL import Image

    width, height = texture["width"], texture["height"]
    if not (0 < width <= 2048 and 0 < height <= 2048):
        raise ValueError("Unsupported gradient texture dimensions.")
    try:
        # Decode the stored bytes as UNORM. Apply the sRGB transfer separately from the linear tint.
        with Image.open(io.BytesIO(texture_dds(texture, False))) as image:
            pixels = np.array(image.convert("RGBA"))
    except (OSError, NotImplementedError) as error:
        raise ValueError("Unsupported gradient texture format.") from error
    tint = np.linspace([top[c] for c in "RGB"], [bottom[c] for c in "RGB"], height, dtype=np.float32)
    rgb = pixels[:, :, :3].astype(np.float32) / 255
    if texture["srgb"]:
        rgb = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    rgb = np.clip(rgb * tint[:, None, :], 0, 1)
    pixels[:, :, :3] = np.rint(255 * np.where(rgb <= 0.0031308, rgb * 12.92, 1.055 * rgb ** (1 / 2.4) - 0.055))
    pixels[:, :, 3] = np.rint(pixels[:, :, 3] * np.linspace(top_alpha, bottom_alpha, height)[:, None])
    return dict(width=width, height=height, format="PF_R8G8B8A8", srgb=True, data=pixels.tobytes())


def _write_object(state, package, payload):
    """Write one mesh's object folder into *payload*; returns its report entry, or None when nothing is drawn."""
    translucent_gradient = state.spec.translucent_gradient if state.spec else None
    check_cancelled(state.cancel)
    vb0 = hashlib.sha256(package.encode("utf-8")).hexdigest()[:8]
    folder = state.work / vb0
    mesh = read_mesh(state.client.export("mesh", package, folder / "mesh")[0], normals=True)
    metadata = state.rows(package, folder / "meta")
    kept = _sections(state, package, mesh, metadata)
    sections, _ = mesh_sections(metadata)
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
                          surface=state.surface_keys(material) if mesh["uv"] else {},
                          normal=state.normal_key(material) if mesh["uv"] else None,
                          shadow=state.shadow_key(material) if mesh["uv"] else None, vb=_vertex_buffer(mesh, native, slots),
                          ib=struct.pack(f"<{count}I", *(local[index] for index in indices))))
    # One file per texture per object, named by the ordinals of the components that reference it.
    users = {}
    for part in parts:
        if part["base"][0]:
            users.setdefault(("base", part["base"]), []).append(part["ordinal"])
        if part["normal"]:
            users.setdefault(("normal", part["normal"]), []).append(part["ordinal"])
        if part["shadow"]:
            users.setdefault(("shadow", part["shadow"]), []).append(part["ordinal"])
        if part["surface"]:
            users.setdefault(("surface", part["surface"]["material_map"]), []).append(part["ordinal"])
    out = payload / vb0
    out.mkdir(parents=True)
    textures = {}
    alpha_maps = set()
    for (role, texture_package), ordinals in users.items():
        try:
            info = state.texture(*texture_package)
            if role == "surface":
                dds = state.surface_dds(info, *texture_package)
                if info["format"] == "PF_DXT5":
                    alpha_maps.add(texture_package)
            else:
                dds = (state.normal_dds(info, *texture_package) if role == "normal" else
                       texture_dds(info, False if role == "shadow" else info["srgb"]))
        except ExtractionCancelled:
            raise
        except OSError:
            state.texture_warnings.append(dict(texture=texture_package[0], reason="Could not read the texture export."))
            continue
        except ValueError as error:
            state.texture_warnings.append(dict(texture=texture_package[0], reason=str(error)))
            continue
        digest = hashlib.sha256(info["data"]).hexdigest()[:8]
        name = "Components-" + "-".join(map(str, ordinals)) + f" t={digest}.dds"
        (out / name).write_bytes(dds)
        textures[role, texture_package] = (digest, name, hashlib.sha256(dds).hexdigest())
    components, index_total, vertex_total = [], 0, 0
    for part in parts:
        number = part["ordinal"]
        (out / f"Component {number}.fmt").write_text(format_text(len(mesh["uv"])), encoding="utf-8")
        (out / f"Component {number}.vb").write_bytes(part["vb"])
        (out / f"Component {number}.ib").write_bytes(part["ib"])
        rows = []
        facts = state.reader.facts(part["material"])
        if translucent_gradient and not part["base"][0] and part["mode"] == "translucent":
            try:
                baked = _gradient_texture(state, facts, translucent_gradient)
                if baked:
                    digest = hashlib.sha256(baked["data"]).hexdigest()[:8]
                    name = f"Components-{number} t={digest}.dds"
                    (out / name).write_bytes(texture_dds(baked, True))
                    rows.append(["TextureSlot00", ".dds", digest, name, "Diffuse"])
            except ExtractionCancelled:
                raise
            except ValueError as error:
                name = parameter_name(facts["params"], translucent_gradient.texture)
                state.texture_warnings.append(dict(texture=facts["params"].get(name), reason=str(error)))
        resources = {}

        def record(role, key, slot, label, transport):
            path, reference = key
            index, export = reference or (None, None)
            binding = dict(package=path, export_index=index, export_name=export)
            if transport:
                resources[transport] = binding
            if (role, key) in textures:
                digest, name, sha = textures[role, key]
                binding.update(file=name, sha256=sha)
                rows.append([slot, ".dds", digest, name, label])

        if part["base"][0]:
            record("base", part["base"], "TextureSlot00", "Diffuse", "diffuse")
        if part["normal"]:
            record("normal", part["normal"], "TextureExtra01", "NormalMap", "normal_map")
        if part["shadow"]:
            record("shadow", part["shadow"], next_extra_label(rows), "ShadowMask", None)
        surface = part["surface"].get("material_map")
        if surface:
            record("surface", surface, "TextureExtra02", "MaterialMap", "material_map")
            if "emission_map" in part["surface"] and surface in alpha_maps:
                record("surface", surface, "TextureExtra03", "EmissionMap", "emission_map")
        component = dict(component_name=f"Object_{vb0} Component{number + 1:03d} {part['material'].rsplit('/', 1)[-1]}",
                         classification="A", index_offset=index_total, index_count=part["count"],
                         vertex_count=len(part["native"]), ib_hash=vb0, texture_hashes=[rows],
                         unreal_section=dict(first_index=part["first"], slot=sections[part["first"]]["MaterialIndex"],
                                             resources=resources),
                         unreal={"material": part["material"],
                                 "textures": dict(sorted(facts["params"].items()))})
        if state.portrait and mesh["uv"] and ("base", part["base"]) in textures:
            portrait = _portrait(state, facts, out, textures["base", part["base"]][1])
            if portrait:
                component["portrait"] = portrait
        if state.effects:
            paint = resources.get("diffuse", {}).get("sha256") if mesh["uv"] else None
            facts = _stage_surface(state, facts, out, paint)
        selected = state.selected.get(part["material"])
        if facts.get("ancestors"):
            component["unreal"]["parents"] = facts["ancestors"]
        if facts.get("shader"):
            component["unreal"]["shader"] = facts["shader"]
        if selected and selected != state.base_color:
            component["unreal"]["diffuse_parameter"] = selected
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


def build_asset(client, character, meshes, payload_dir, cancel, *, game, report_format, base_color, opacity_scalar=None,
                work=None, spec=None, normal_parameter=None):
    """Write one object folder per skeletal mesh package in *meshes* into *payload_dir* (the Asset root).

    *game* is the extraction id recorded in metadata and the report, *base_color* the material texture
    parameter bound as the Diffuse and *opacity_scalar* the material scalar holding opacity (None: none).
    Returns the report dict, which is also written as ``extraction_report.json`` in that folder."""
    if not meshes:
        raise ValueError("The selected character has no skeletal meshes.")
    state = AssetState(client, character, cancel, game, base_color, opacity_scalar, work, spec=spec, normal_parameter=normal_parameter)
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
    report.update(state.materials.write(payload, state.opacity, game, unreal=state.reader.snapshot()))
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
