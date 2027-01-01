"""Direct loading of component-metadata Assets (metadata objects with ordinal texture names)."""

import json
import math
import os
import struct
from types import MappingProxyType

from core.games.registry import asset_spec, game_for_asset_type
from core.geometry.conventions import geometry_convention_for
from core.geometry.transport import canonicalize_uvs
from core.geometry.migoto_format import MigotoFormatError, parse_fmt
from core.geometry.vertex_attributes import VertexAttributeSource, decode_normals
from core.textures.profiles import texture_profile_for

from app.assets import opacity as asset_opacity
from app.assets import paths as asset_paths
from app.assets import portrait, surface_effects
from app.assets import textures as asset_textures
from app.assets import unreal_resources
from app.assets.shader_evidence import read as read_shader, valid_unreal_package
from app.assets.skinning import capture_skinning
from ..package_format import FORMAT
from ..metadata import authored_range, authored_role
from ..texture_rows import canonical_rows, row_role
from .triangles import compact
from .models import (AssetAdapterResult, AssetLoadError, AssetMeshPart,
                     AssetTexture, make_texture, part_filter_matches)


_IMAGE_EXTENSIONS = (".dds", ".png", ".jpg", ".jpeg")
_MAX_BINARY_BYTES = 512 * 1024 * 1024
_MAX_VERTEX_COUNT = 5_000_000
_MAX_INDEX_COUNT = 15_000_000


def _integer(value, default=None):
    if isinstance(value, bool):
        return default
    try:
        value = int(value)
    except (TypeError, ValueError):
        return default
    return value if value >= 0 else default


def _format(value):
    return str(value or "").strip().upper().removeprefix("DXGI_FORMAT_")


def unreal_references(component):
    """Read optional extraction provenance. Only accept canonical virtual package identities."""
    raw = component.get("unreal") if isinstance(component, dict) else None
    if not isinstance(raw, dict):
        return None

    material = raw.get("material")
    textures = raw.get("textures")
    if not valid_unreal_package(material) or not isinstance(textures, dict):
        return None
    result = {"material": material, "textures": {k: v for k, v in textures.items() if valid_unreal_package(v)}}
    if resources := unreal_resources.resources(component):
        result["resources"] = resources
    parents = raw.get("parents")
    if isinstance(parents, list) and len(parents) <= 16 and all(map(valid_unreal_package, parents)):
        result["parents"] = parents
    if shader := read_shader(raw.get("shader"), material):
        result["shader"] = shader
    selected = raw.get("diffuse_parameter")
    if isinstance(selected, str) and selected in result["textures"]:
        result["diffuse_parameter"] = selected
    return result


def _metadata_paths(record):
    paths = []
    for geometry in record.get("geometry", ()):
        if not isinstance(geometry, dict):
            continue
        candidates = geometry.get("metadataPaths")
        if not isinstance(candidates, list):
            candidates = []
        for path in [*candidates, geometry.get("metadata")]:
            if path and not asset_paths.is_disabled_path(path, file=True) and path not in paths:
                paths.append(path)
    return paths


def _metadata_geometry(record, metadata_relative):
    for geometry in record.get("geometry", ()):
        if (isinstance(geometry, dict)
                and geometry.get("metadata") == metadata_relative):
            return geometry
    return {}


def _read_binary(path, label):
    if not path:
        raise AssetLoadError(f"{label} geometry resource is missing.")
    try:
        if os.path.getsize(path) > _MAX_BINARY_BYTES:
            raise AssetLoadError(f"{label} geometry resource is too large.")
        with open(path, "rb") as stream:
            return stream.read()
    except OSError as error:
        raise AssetLoadError(f"Could not read {label} geometry resource: {error}") from error


def _sibling_file(root, directory, name):
    """Resolve a known Component N.* sibling without leaving the Asset root."""
    direct = os.path.join(directory, name)
    relative = os.path.relpath(direct, root)
    safe = asset_paths.safe_asset_path(root, relative)
    if safe:
        return safe
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.name.casefold() != name.casefold():
                    continue
                if not entry.is_file(follow_symlinks=False):
                    return None
                relative = os.path.relpath(entry.path, root)
                return asset_paths.safe_asset_path(root, relative)
    except OSError:
        return None
    return None


def _component_files(root, metadata_directory, ordinal):
    stem = f"Component {ordinal}"
    return {
        "fmt": _sibling_file(root, metadata_directory, stem + ".fmt"),
        "vb": _sibling_file(root, metadata_directory, stem + ".vb"),
        "ib": _sibling_file(root, metadata_directory, stem + ".ib"),
    }


def _decode_positions(data, count, stride, element):
    fmt = _format(element.format)
    if fmt == "R32G32B32_FLOAT":
        width, unpack = 12, "<fff"
    elif fmt == "R32G32B32A32_FLOAT":
        width, unpack = 16, "<ffff"
    else:
        raise AssetLoadError(f"Unsupported POSITION format: {element.format}.")
    if element.offset + width > stride:
        raise AssetLoadError("POSITION lies outside the declared vertex stride.")
    result = bytearray(count * 12)
    for index in range(count):
        source = index * stride + element.offset
        if source + width > len(data):
            raise AssetLoadError("Component-metadata position stream is truncated.")
        values = struct.unpack_from(unpack, data, source)[:3]
        if not all(math.isfinite(value) for value in values):
            raise AssetLoadError("Component-metadata position stream contains non-finite values.")
        struct.pack_into("<fff", result, index * 12, *values)
    return bytes(result)


def _decode_normals(data, count, stride, element, path):
    fmt = _format(element.format)
    if fmt == "R32G32B32_FLOAT":
        return _decode_positions(data, count, stride, element)
    if fmt not in {"R8G8B8_SNORM", "R8G8B8A8_SNORM"}:
        raise AssetLoadError(f"Unsupported NORMAL format: {element.format}.")
    if element.offset + 3 > stride:
        raise AssetLoadError("NORMAL lies outside the declared vertex stride.")
    source = VertexAttributeSource(path, stride, element.offset, "snorm8x3")
    decoded = decode_normals(source, data, range(count))
    # A small number of exported vertices can contain zero SNORM normals.
    # Keep the component renderable and let the viewer reconstruct geometric
    # normals for the invalid stream rather than dropping the whole component.
    return bytes(decoded) if decoded is not None else None


def _decode_uvs(data, count, stride, element, *, vertices=None):
    fmt = _format(element.format)
    if fmt == "R16G16_FLOAT":
        width, unpack = 4, "<ee"
    elif fmt == "R32G32_FLOAT":
        width, unpack = 8, "<ff"
    else:
        raise AssetLoadError(f"Unsupported TEXCOORD0 format: {element.format}.")
    if element.offset + width > stride:
        raise AssetLoadError("TEXCOORD0 lies outside the declared vertex stride.")
    vertices = range(count) if vertices is None else vertices
    result = bytearray(len(vertices) * 8)
    for index, vertex in enumerate(vertices):
        source = vertex * stride + element.offset
        if source + width > len(data):
            raise AssetLoadError("Component-metadata texture-coordinate stream is truncated.")
        values = struct.unpack_from(unpack, data, source)
        if not all(math.isfinite(value) for value in values):
            raise AssetLoadError("Component-metadata texture-coordinate stream is invalid.")
        struct.pack_into("<ff", result, index * 8, *values)
    return canonicalize_uvs(result)


def _decode_indices(data, index_format):
    fmt = _format(index_format)
    if fmt == "R16_UINT":
        size, unpack = 2, "H"
    elif fmt == "R32_UINT":
        size, unpack = 4, "I"
    else:
        raise AssetLoadError(f"Unsupported component-metadata index format: {index_format}.")
    if len(data) < size or len(data) % size:
        raise AssetLoadError("Component-metadata index stream is truncated.")
    count = len(data) // size
    if count > _MAX_INDEX_COUNT:
        raise AssetLoadError("Component-metadata index count exceeds the safety limit.")
    return list(struct.unpack_from(f"<{count}{unpack}", data, 0))


def _remap(positions, normals, uvs, indices, vertex_count):
    return compact(positions, normals, uvs, indices, vertex_count,
                   "Component-metadata Asset contains no complete valid triangles.")


def _component_texture_candidates(files, root, ordinal, texture_source):
    result = []
    seen = set()
    for path in files:
        if not path.casefold().endswith(_IMAGE_EXTENSIONS):
            continue
        if not asset_textures.component_texture_matches(
                path, {ordinal: ordinal}, component_metadata=True):
            continue
        # Candidate-only associations deliberately carry no semantic role.
        key = asset_textures.asset_texture_key(root, path, "diffuse")
        if key in seen:
            continue
        uri = texture_source(path, "diffuse") if texture_source else key
        if uri:
            seen.add(key)
            result.append(AssetTexture(
                None, path, key, os.path.splitext(os.path.basename(path))[0],
                "candidate", uri))
    return tuple(result)


def _warning(component, ordinal, reason, message):
    return {"component": component, "component_ordinal": ordinal,
            "reason": reason, "message": message}


def _explicit_textures(root, metadata_relative, component, ordinal, files, texture_source, asset_dir=None, *, authored_only=False, texture=None):
    """Use proven metadata roles and exact files; numeric slots remain candidates."""
    by_role = {}
    directory = os.path.dirname(os.path.join(root, metadata_relative))
    rows = component.get("texture_hashes")
    for row in rows if isinstance(rows, list) else ():
        for item in canonical_rows(row):
            if not isinstance(item[3], str):
                continue
            path = asset_paths.safe_asset_path(root, os.path.join(os.path.dirname(metadata_relative), item[3]))
            role = row_role(item)
            authored = authored_role(component, 0, role)
            if authored_only and not authored:
                continue
            path = asset_textures.metadata_texture_file(
                path, authored=authored, ordinal=ordinal, asset_dir=asset_dir,
                directory=directory)
            if not path or not (authored or path in files):
                continue
            role = texture.transport_role(role)
            if role:
                by_role.setdefault(role, set()).add(path)
    textures = {}
    for role, paths in by_role.items():
        if len(paths) == 1:
            texture = make_texture(root, next(iter(paths)), role, texture_source=texture_source)
            if texture:
                textures[role] = texture
    return textures


def load_component_metadata_asset(asset_type, root, record, *, texture_source=None, part_filter=None):
    parts = []
    warnings = []
    game = game_for_asset_type(asset_type)
    convention = geometry_convention_for(game)
    texture = texture_profile_for(game)
    metadata_paths = _metadata_paths(record)
    if not metadata_paths:
        raise AssetLoadError("Component-metadata Asset has no indexed Metadata.json.")
    skins = {}
    face_sections = {}
    surface_sections = {}
    spec = asset_spec(asset_type)
    face_profile = dict(spec.portrait) if spec and spec.portrait else {}
    try:
        document = asset_opacity.read_document(root, record.get("path"))
        authored = asset_opacity.read_blends(root, record.get("path"), document)
        if face_profile:
            skins = portrait.skin_sections(document, game, face_profile)
            face_sections = portrait.face_sections(document, game, face_profile)
        if spec and (spec.surface_effects or spec.archive_effects):
            surface_sections = surface_effects.sections(document, game)
    except ValueError as error:
        authored = None
        warnings.append(_warning(None, None, "opacity_invalid", str(error)))

    for metadata_relative in metadata_paths:
        try:
            metadata_file = asset_paths.safe_asset_path(root, metadata_relative)
            if not metadata_file:
                raise AssetLoadError(
                    "Asset Metadata.json is missing from this Asset.")
            with open(metadata_file, encoding="utf-8") as stream:
                raw = json.load(stream)
            if not isinstance(raw, dict):
                raise AssetLoadError("Asset Metadata.json must contain an object.")
            components = raw.get("components")
            if components is None:
                components = [{}]
            if not isinstance(components, list):
                raise AssetLoadError(
                    "Asset Metadata.json components must be a list.")
        except (AssetLoadError, OSError, UnicodeError,
                json.JSONDecodeError) as error:
            warnings.append(_warning(
                None, None, "metadata_invalid",
                f"{metadata_relative} skipped: {error}"))
            continue

        metadata_directory = os.path.dirname(metadata_file)
        component_files = [os.path.join(metadata_directory, filename)
                           for filename in asset_textures.texture_directory_files(
                               metadata_directory, recursive=False)]
        geometry = _metadata_geometry(record, metadata_relative)
        geometry_hash = geometry.get("hash") or raw.get("vb0_hash")
        for ordinal, component in enumerate(components):
            if not isinstance(component, dict):
                warnings.append(_warning(
                    None, ordinal, "component_metadata_invalid",
                    f"Component {ordinal} metadata is not an object."))
                continue
            name = component.get("component_name") or component.get(
                "componentName") or component.get("name")
            name = str(name) if name else None
            first_index = _integer(component.get("index_offset"), 0)
            declared_index_count = _integer(component.get("index_count"))
            if not part_filter_matches(
                    part_filter, geometry_hash, first_index,
                    declared_index_count, ordinal):
                continue
            files = _component_files(root, metadata_directory, ordinal)
            missing = next((key for key, path in files.items() if not path), None)
            if missing:
                warnings.append(_warning(
                    name, ordinal, f"{missing}_missing",
                    f"{name or f'Component {ordinal}'} skipped: "
                    f"Component {ordinal}.{missing} is missing."))
                continue
            try:
                layout = parse_fmt(files["fmt"])
                vertex_data = _read_binary(files["vb"], "Component-metadata vertex")
                index_data = _read_binary(files["ib"], "Component-metadata index")
                stride = layout.stride
                vertex_count = _integer(component.get("vertex_count"))
                if vertex_count is None and len(components) == 1:
                    vertex_count = _integer(raw.get("vertex_count"))
                vertex_count = vertex_count or len(vertex_data) // stride
                if not vertex_count or vertex_count > _MAX_VERTEX_COUNT:
                    raise AssetLoadError("Component-metadata vertex count exceeds the safety limit.")
                if len(vertex_data) < vertex_count * stride:
                    raise AssetLoadError("Component-metadata vertex stream is truncated.")
                positions_element = layout.semantic("POSITION", 0)
                if positions_element is None:
                    raise AssetLoadError("Component-metadata vertex .fmt has no POSITION0 element.")
                positions = _decode_positions(
                    vertex_data, vertex_count, stride, positions_element)
                normal_element = layout.semantic("NORMAL", 0)
                normals = (_decode_normals(
                    vertex_data, vertex_count, stride, normal_element, files["vb"])
                    if normal_element else None)
                uv_element = layout.semantic("TEXCOORD", 0)
                uvs = (_decode_uvs(
                    vertex_data, vertex_count, stride, uv_element)
                    if uv_element else None)
                indices = _decode_indices(index_data, layout.index_format)
                expected_count = _integer(component.get("index_count"))
                if expected_count is not None and len(indices) != expected_count:
                    raise AssetLoadError(
                        f"Component-metadata index count is {len(indices)}, expected {expected_count}.")
                if convention.reverse_winding:
                    for position in range(0, len(indices) - 2, 3):
                        indices[position + 1], indices[position + 2] = \
                            indices[position + 2], indices[position + 1]
                pos, normal, uv, packed_indices, used_vertices = _remap(
                    positions, normals, uvs, indices, vertex_count)
            except (AssetLoadError, MigotoFormatError, OSError, struct.error) as error:
                warnings.append(_warning(
                    name, ordinal, "component_invalid",
                    f"{name or f'Component {ordinal}'} skipped: {error}"))
                continue

            index_count = _integer(component.get("index_count"), len(indices))
            section = asset_opacity.object_key(record.get("path"), metadata_relative), first_index, index_count
            authored_row = (authored or {}).get(section, asset_opacity.Component())
            unreal = unreal_references(component)
            skin = portrait.skin_matches(skins.get(section), unreal, geometry_hash, vertex_data, index_data)
            portrait_data = component.get("portrait")
            face_section = face_sections.get(section)
            if isinstance(portrait_data, dict) and (face_profile.get("static_blush") or face_profile.get("faceMulColor")):
                saved = portrait_data
                portrait_data = {k: v for k, v in saved.items() if k not in ("blush", "face_color", "face_color_uv")}
                if (face_section and saved.get("parent") == face_section[1].get("parent")
                        and portrait.face_matches(face_section, unreal, geometry_hash, vertex_data, index_data)):
                    # Older Assets already retain the instance's authored parameters.
                    blush = portrait.blush_values(face_profile.get("static_blush"), face_section[1], saved.get("blush"))
                    color = portrait.face_color(face_profile.get("faceMulColor"), face_section[1], saved.get("face_color"))
                    if blush:
                        portrait_data["blush"] = blush
                    if color:
                        uv_channel = portrait.face_color_uv(face_profile.get("faceMulMask"), face_section[1],
                                                            saved.get("face_color_uv"))
                        if uv_channel is not None:
                            portrait_data.update(face_color=color, face_color_uv=uv_channel)
            ranges = component.get("texture_hashes")
            surface = (surface_effects.resolve(surface_sections.get(section), geometry_hash, vertex_data, index_data,
                                               ranges[0] if isinstance(ranges, list) and ranges else [], spec, unreal)
                       if section in surface_sections else None)
            extra_uvs = {}

            def ensure_uv(channel):
                if not channel or channel in extra_uvs:
                    return True
                element = layout.semantic("TEXCOORD", channel)
                if not element:
                    return False
                try:
                    extra_uvs[channel] = _decode_uvs(vertex_data, vertex_count, stride, element, vertices=used_vertices)
                except (AssetLoadError, MigotoFormatError, struct.error):
                    return False
                return True

            for kind, settings in list((surface or {}).get("previews", {}).items()):
                if not ensure_uv(settings["uv"]):
                    surface["previews"].pop(kind)
                    for slot in settings["slots"]:
                        surface["maps"].pop(slot, None)
            if (isinstance(portrait_data, dict) and face_profile.get("faceMulColor")
                    and not ensure_uv(portrait_data.get("face_color_uv"))):
                portrait_data.pop("face_color", None)
                portrait_data.pop("face_color_uv", None)
            label = name or f"Part {ordinal + 1}"
            source_path = record.get("path")
            key = f"{source_path}::{label}::{geometry_hash or 'unknown'}::{ordinal}"
            candidates = _component_texture_candidates(
                component_files, root, ordinal, texture_source)
            textures = {}
            if raw.get("format") == FORMAT or authored_range(component, 0):
                textures = _explicit_textures(
                    root, metadata_relative, component, ordinal, component_files, texture_source,
                    asset_paths.safe_asset_dir(root, record.get("path", "")), authored_only=raw.get("format") != FORMAT,
                    texture=texture)
            parts.append(AssetMeshPart(
                key=key, label=label, asset_type=asset_type, asset_path=source_path,
                geometry_hash=geometry_hash, component_name=name,
                classification=(str(component.get("classification"))
                                if component.get("classification") else name),
                component_ordinal=ordinal, first_index=first_index,
                index_count=index_count, positions=pos, indices=packed_indices,
                uvs=uv, normals=normal, textures=textures, texture_candidates=candidates,
                metadata_path=metadata_relative, metadata_entry=ordinal,
                skinning=capture_skinning(root, files["vb"], layout, used_vertices),
                portrait=portrait_data, surface_effects=surface, extra_uvs=extra_uvs, body_skin=skin, unreal=unreal,
                **authored_row.part_fields()))
    if not parts:
        raise AssetLoadError("Component-metadata Asset contains no renderable components.")
    if any(part.unreal for part in parts):
        unreal_resources.TextureIndex(parts).fill(parts)
    return AssetAdapterResult(tuple(parts), tuple(warnings))


__all__ = ["load_component_metadata_asset"]


def read_component_source(file, cache):
    """Share recorded package evidence only within one bounded discovery pass."""
    if file in cache:
        return cache[file]
    try:
        info = os.stat(file)
        source = None
        if info.st_size <= 8 * 1024 * 1024:
            with open(file, "r", encoding="utf-8-sig") as stream:
                data = json.load(stream)
            raw = data.get("source") if isinstance(data, dict) else None
            if isinstance(raw, dict):
                source = {name: raw.get(name) if isinstance(raw.get(name), str) else None
                          for name in ("game", "character", "mesh")}
                components = data.get("components")
                dependencies = set()
                for component in components if isinstance(components, list) else ():
                    refs = unreal_references(component)
                    if refs:
                        dependencies.add(refs["material"].casefold())
                        dependencies.update(path.casefold() for path in refs["textures"].values())
                        dependencies.update(path.casefold() for path in refs.get("parents", ()))
                        dependencies.update(path.casefold() for path in refs.get("shader", {}).get("chain", ()))
                source["dependencies"] = frozenset(dependencies)
                source = MappingProxyType(source)
    except (OSError, ValueError, UnicodeError):
        source = None
    if len(cache) < 4096:
        cache[file] = source
    return source
