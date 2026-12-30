"""Read only the indexed original linked to a package preview."""

import json
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path

from app.assets import index, opacity, paths, unreal_resources
from app.assets.loader.component_metadata import (
    _metadata_paths, load_component_metadata_asset, read_component_source, valid_unreal_package)
from app.assets.resolver import AssetComponentBinding
from app.assets.rig import resolve_game_rig
from app.assets.skinning import decode_captured_skinning

from . import archive_assets, materials, native, runtime, skin_reuse


@dataclass(frozen=True)
class PreviewTexture:
    package: str
    reference: tuple | None = None
    gradient_material: str | None = None
    role: str = "diffuse"


def preview_texture(state, material, base, blend):
    """Preserve export identity and defer pixel work until the geometry has been published."""
    if base:
        _, reference = state.texture_key(material, base)
        return PreviewTexture(base, reference)
    rule = state.spec.translucent_gradient if state.spec else None
    if rule and material and blend == "translucent":
        facts = state.reader.facts(material)
        inputs = archive_assets._gradient_inputs(facts, rule)
        if inputs:
            return PreviewTexture(inputs[0], gradient_material=material)
    return None


def asset_stamp(asset):
    """Track the linked Asset's component files without walking unrelated libraries."""
    if not asset:
        return ()
    root = paths.safe_asset_dir(asset.root, asset.path)
    if not root:
        return None
    try:
        rows = []
        pending = [Path(root)]
        while pending:
            directory = pending.pop()
            for file in directory.iterdir():
                if file.is_symlink() or file.is_junction():
                    continue
                if file.is_dir():
                    if directory == Path(root) and file.name != "Animation":
                        pending.append(file)
                elif file.suffix.lower() in {".json", ".vb", ".ib", ".fmt", ".dds"}:
                    stat = file.stat()
                    rows.append((str(file.relative_to(root)), stat.st_size, stat.st_mtime_ns, stat.st_ino))
                if len(rows) + len(pending) > 8192:
                    return None
        return tuple(sorted(rows))
    except OSError:
        return None


def _masked_materials(folder, game):
    """Only fully clipped sections provide evidence for hiding an imported material."""
    file = paths.safe_asset_path(str(folder), "extraction_report.json")
    if not file:
        return {}
    try:
        report = json.loads(native.read_limited(file, 4 * 1024 * 1024, "Extraction report"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(report, dict) or report.get("game") != game or report.get("version") != 1:
        return {}
    rows = report.get("skipped_sections")
    result = {}
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict) or row.get("reason") != archive_assets.FULLY_MASKED:
            continue
        mesh, material = row.get("mesh"), row.get("material")
        base = row.get("base_color", "")
        if valid_unreal_package(mesh) and valid_unreal_package(material) and (base == "" or valid_unreal_package(base)):
            result.setdefault(mesh, {})[material] = base.casefold()
    return result


def _bindings(part):
    if part.unreal and "shader" in part.unreal:
        return {key: value for key, value in part.unreal.items() if key != "shader"}
    return part.unreal


class Original:
    def __init__(self, asset, game, cancel):
        self.asset = asset
        self.stamp = asset_stamp(asset)
        self.parts = {}
        self.masked = {}
        self.textures = {}
        self.resources = unreal_resources.TextureIndex(())
        self.snapshot = None
        self.rig_meshes = set()
        self.skeleton = ""
        if not asset:
            return
        try:
            catalog = index.load_index(asset.asset_type, asset.root)
            record = index.find_asset_by_path(catalog or {}, asset.path)
            folder = paths.safe_asset_dir(asset.root, asset.path)
            if not record or not folder:
                return
            report = skin_reuse._report(Path(folder))
            if report.get("game") == game and isinstance(report.get("skeleton"), str):
                self.skeleton = report["skeleton"]
                companions = report.get("companion_meshes")
                meshes = [report.get("mesh")]
                if isinstance(companions, list):
                    meshes.extend(companions)
                self.rig_meshes = {p.casefold() for p in meshes if isinstance(p, str)}
            self.masked = _masked_materials(folder, game)
            sources = {}
            cache = {}
            for name in _metadata_paths(record):
                runtime.check_cancelled(cancel)
                file = paths.safe_asset_path(asset.root, name)
                source = read_component_source(file, cache) if file else None
                if source and source["game"] == game and isinstance(source["mesh"], str):
                    sources[name] = source["mesh"]
            if not sources:
                return
            parts = load_component_metadata_asset(asset.asset_type, asset.root, record).parts
            for part in parts:
                package = sources.get(part.metadata_path)
                if package:
                    self.parts.setdefault(package, []).append(part)
            self.resources = unreal_resources.TextureIndex(part for group in self.parts.values() for part in group)
            document = opacity.read_document(asset.root, asset.path)
            if document and document.get("game") == game:
                self.snapshot = document.get("unreal")
        except runtime.ExtractionCancelled:
            raise
        except (OSError, ValueError, KeyError, TypeError, index.AssetIndexError):
            return

    def skeleton_for(self, package):
        # Only a candidate for the full named-joint compatibility proof.
        return self.skeleton if package.casefold() in self.rig_meshes else ""

    @staticmethod
    def _of(mapping, package, default):
        # Unreal package paths are case-insensitive; a mod may spell the folder differently from the Asset.
        folded = package.casefold()
        return next((value for key, value in mapping.items() if key.casefold() == folded), default)

    def materials(self, package):
        # Older extractions recorded only the export name in the component label.
        result = {}
        for part in self._of(self.parts, package, ()):
            if part.unreal:
                result.setdefault(part.unreal["material"], []).append(part)
                continue
            match = re.fullmatch(r"Object_[0-9a-f]+ Component[0-9]+ ([A-Za-z0-9_-]{1,256})", part.label)
            if match:
                result.setdefault(match[1], []).append(part)
        for material in self._of(self.masked, package, {}):
            result.setdefault(material, [])
        return result if len(result) <= 4096 and sum(map(len, result)) < 100_000 else {}

    def fully_masked(self, package, name, candidates, replacements):
        base = self._of(self.masked, package, {}).get(name)
        return (base is not None and not candidates.get(name) and name.casefold() not in replacements
                and base not in replacements)

    def fallback(self, package, first, count, candidates, material):
        if material:
            matching = candidates.get(material, ())
            if matching:
                first_part = matching[0]
                if all(_bindings(p) == _bindings(first_part)
                       and all(p.textures.get(role) == first_part.textures.get(role)
                               for role in ("diffuse", "normal_map", "material_map", "emission_map"))
                       and (p.blend_mode, p.opacity, p.alpha_cutoff) ==
                       (first_part.blend_mode, first_part.opacity, first_part.alpha_cutoff) for p in matching):
                    if any(p.unreal != first_part.unreal for p in matching):
                        # Mixed Asset generations can disagree on hints but agree on every proven binding.
                        return replace(first_part, unreal=_bindings(first_part))
                    return first_part
            return None
        exact = [p for p in self._of(self.parts, package, ())
                 if not p.unreal and (p.first_index, p.index_count) == (first, count)]
        return exact[0] if len(exact) == 1 else None

    def _linked_texture(self, part, replacements, role, parameter):
        texture = part.textures.get(role)
        params = (part.unreal or {}).get("textures", {})
        source = params.get(materials.parameter_name(params, parameter))
        if source and source.casefold() in replacements:
            row = part.unreal.get("resources", {}).get(role)
            reference = None
            if row and row["package"].casefold() == source.casefold():
                reference = row["export_index"], row["export_name"]
            return PreviewTexture(replacements[source.casefold()], None if reference == (None, None) else reference, role=role)
        if texture:
            binding = PreviewTexture(texture.key, role=role)
            self.textures[binding] = texture.path
            return binding
        return None

    def resolve(self, binding, replacements):
        """Resolve an exact export across the whole linked character, independent of mesh order."""
        if binding.gradient_material or binding in self.textures:
            return binding
        replacement = replacements.get(binding.package.casefold())
        if replacement:
            return replace(binding, package=replacement)
        texture = self.resources.find(binding.role, binding.package, binding.reference)
        if texture:
            resolved = PreviewTexture(texture.key, role=binding.role)
            self.textures[resolved] = texture.path
            return resolved
        return binding

    @staticmethod
    def _override(part, replacements):
        unreal = part.unreal or {}
        material = unreal.get("material", "")
        if material.casefold() in replacements:
            return replacements[material.casefold()]
        parents = unreal.get("parents", unreal.get("shader", {}).get("chain", ()))
        if any(parent.casefold() in replacements for parent in parents):
            return material
        return None

    def surfaces(self, part, state, replacements):
        if not state.surface:
            return
        material = self._override(part, replacements)
        if material:
            try:
                for role, source in state.surface_keys(material).items():
                    yield PreviewTexture(*source, role=role)
            except runtime.ExtractionCancelled:
                raise
            except (OSError, ValueError):
                pass
            return
        for role in ("material_map", "emission_map"):
            if part.textures.get(role):
                yield self._linked_texture(part, replacements, role, state.surface.parameter)

    def normal(self, part, state, replacements):
        if not state.normal_parameter:
            return None
        if part.unreal:
            material = self._override(part, replacements)
            if material:
                try:
                    key = state.normal_key(material)
                    if not key and self._cleared(state.reader.facts(material), state.normal_parameter):
                        return None
                except runtime.ExtractionCancelled:
                    raise
                except (ValueError, OSError):
                    key = None
                if key:
                    return self.resolve(PreviewTexture(*key, role="normal_map"), replacements)
        return self._linked_texture(part, replacements, "normal_map", state.normal_parameter)

    @staticmethod
    def _cleared(facts, parameter):
        textures = facts.get("effective", {}).get("textures", {})
        name = materials.parameter_name(textures, parameter)
        return name is not None and textures.get(name) is None

    def appearance(self, part, state, replacements):
        """Prefer a mounted material override, then a replacement of its original diffuse, then the Asset."""
        blend, opacity, cutoff = part.blend_mode, part.opacity, part.alpha_cutoff
        if part.unreal:
            material = self._override(part, replacements)
            if material:
                try:
                    facts = state.reader.facts(material)
                    override = state.diffuse(material, facts)
                    blend, opacity = materials.blend_mode(state.section_blend(facts)), facts["opacity"]
                    cutoff = facts["clip"] if blend == "masked" else None
                    if not override:
                        gradient = preview_texture(state, material, None, blend)
                        if gradient and gradient.package.casefold() in replacements:
                            return gradient, blend, opacity, cutoff
                        if self._cleared(facts, state.base_color):
                            return None, blend, opacity, cutoff
                except runtime.ExtractionCancelled:
                    raise
                except (ValueError, OSError):
                    override = None
                if override:
                    base = self.resolve(preview_texture(state, material, override, blend), replacements)
                    return base, blend, opacity, cutoff
        parameter = (part.unreal or {}).get("diffuse_parameter", state.base_color)
        return self._linked_texture(part, replacements, "diffuse", parameter), blend, opacity, cutoff

    def skin(self, data, missing, cancel):
        cache, dumps = {}, {}
        for key, package, part in missing:
            runtime.check_cancelled(cancel)
            if not part.skinning:
                continue
            asset = self.asset
            binding = AssetComponentBinding(
                status="exact", range_status="exact", asset_type=asset.asset_type, root=asset.root,
                asset=asset.path, metadata=part.metadata_path, geometry_hash=part.geometry_hash,
                component_ordinal=part.component_ordinal, first_index=part.first_index,
                index_count=part.index_count, metadata_entry=part.metadata_entry)
            try:
                source, decoded = decode_captured_skinning(asset.root, part.skinning, dumps)
                rig = resolve_game_rig(binding, source, decoded.bone_ids, {os.path.normcase(asset.root)},
                                       cache, captured_palette=True)
            except (ValueError, OSError):
                continue
            if not rig or rig["unmapped_bone_ids"]:
                continue
            identifier = rig["id"]
            target = data["rigs"].setdefault(identifier, dict(
                id=identifier, bones=rig["bones"], version=rig["version"], skeleton=self.skeleton_for(package),
                humanoid_controls=rig["humanoid_controls"], components=[]))
            target["components"].append(dict(bone_map=rig["bone_map"]))
            data["parts"][key] = dict(source=source, decoded=decoded, rig_id=identifier, bone_map=rig["bone_map"])
