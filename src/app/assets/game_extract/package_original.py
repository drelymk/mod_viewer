"""Read only the indexed original linked to a package preview."""

import json
import os
import re
from pathlib import Path

from app.assets import index, paths
from app.assets.loader.component_metadata import _metadata_paths, load_component_metadata_asset, valid_unreal_package
from app.assets.resolver import AssetComponentBinding
from app.assets.rig import resolve_game_rig
from app.assets.skinning import decode_captured_skinning
from app.mods.package_modules.extraction_source import _source_of

from . import archive_assets, materials, native, runtime, skin_reuse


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


class Original:
    def __init__(self, asset, game, cancel):
        self.asset = asset
        self.stamp = asset_stamp(asset)
        self.parts = {}
        self.masked = {}
        self.textures = {}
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
            for name in _metadata_paths(record):
                runtime.check_cancelled(cancel)
                file = paths.safe_asset_path(asset.root, name)
                source = _source_of(file) if file else None
                if source and source["game"] == game and isinstance(source["mesh"], str):
                    sources[name] = source["mesh"]
            if not sources:
                return
            parts = load_component_metadata_asset(asset.asset_type, asset.root, record).parts
            for part in parts:
                package = sources.get(part.metadata_path)
                if package:
                    self.parts.setdefault(package, []).append(part)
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
                if all(p.unreal == first_part.unreal and p.textures.get("diffuse") == first_part.textures.get("diffuse")
                       and (p.blend_mode, p.opacity, p.alpha_cutoff) ==
                       (first_part.blend_mode, first_part.opacity, first_part.alpha_cutoff) for p in matching):
                    return first_part
            return None
        exact = [p for p in self._of(self.parts, package, ())
                 if not p.unreal and (p.first_index, p.index_count) == (first, count)]
        return exact[0] if len(exact) == 1 else None

    def appearance(self, part, state, replacements):
        """Prefer a mounted material override, then a replacement of its original diffuse, then the Asset."""
        blend, opacity, cutoff = part.blend_mode, part.opacity, part.alpha_cutoff
        if part.unreal:
            material = replacements.get(part.unreal["material"].casefold())
            if material:
                try:
                    facts = state.reader.facts(material)
                    override = facts["params"].get(state.base_color)
                    blend, opacity = materials.blend_mode(facts["blend"]), facts["opacity"]
                    cutoff = facts["clip"] if blend == "masked" else None
                except runtime.ExtractionCancelled:
                    raise
                except (ValueError, OSError):
                    override = None
                if override and override.casefold() in replacements:
                    return replacements[override.casefold()], blend, opacity, cutoff
            source = part.unreal["textures"].get(state.base_color)
            if source and source.casefold() in replacements:
                return replacements[source.casefold()], blend, opacity, cutoff
        texture = part.textures.get("diffuse")
        if texture:
            self.textures[texture.key] = texture.path
            return texture.key, blend, opacity, cutoff
        return None, blend, opacity, cutoff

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
