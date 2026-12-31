"""Format-neutral direct Asset loading models."""

from dataclasses import dataclass, field
import os

from core.games.registry import asset_spec, game_for_asset_type
from core.materials.profiles import material_profile_for
from core.geometry.identity import (
    DrawOccurrence, MeshIdentity, make_geometry_match, normalize_identity_source,
)
from app.assets import material_evidence, portrait, surface_effects
from app.assets.textures import asset_root_id, asset_texture_key


@dataclass(frozen=True, slots=True)
class AssetTexture:
    role: str | None
    path: str
    key: str
    label: str
    source: str = "explicit"
    uri: str | None = None

    def as_candidate(self):
        return {"tex_key": self.key, "file": self.key.split("/", 1)[-1],
                "label": self.label}


@dataclass(slots=True)
class AssetMeshPart:
    key: str
    label: str
    asset_type: str
    asset_path: str
    geometry_hash: str | None
    component_name: str | None
    classification: str | None
    component_ordinal: int | None
    first_index: int | None
    index_count: int | None
    positions: bytes
    indices: bytes
    uvs: bytes | None = None
    normals: bytes | None = None
    textures: dict[str, AssetTexture] = field(default_factory=dict)
    texture_candidates: tuple[AssetTexture, ...] = ()
    metadata_path: str | None = None
    metadata_entry: int | None = None
    texture_range: int = 0
    skinning: object | None = None
    attachment: object | None = None
    # Authored viewer blend (``opaque``/``masked``/``translucent``) and material opacity in [0, 1].
    blend_mode: str | None = None
    opacity: float | None = None
    # A translucent part the game blends while still writing depth.
    depth_write: bool = False
    # The game's see-through mask of a masked part: a texture ({"uri", "offset", "width"}; not a texture role)
    # or the diffuse alpha ({"source": "diffuse_alpha", "offset", "width"}).
    translucent_mask: dict | None = None
    portrait: dict | None = None
    surface_effects: dict | None = None
    extra_uvs: dict | None = None
    vertex_colors: bytes | None = None
    body_skin: bool = False
    unreal: dict | None = None
    alpha_cutoff: float | None = None
    shading_ramp: dict | None = None

    @property
    def asset_source(self):
        return {
            "type": self.asset_type,
            "asset": self.asset_path,
            "geometry_hash": self.geometry_hash,
            "component_name": self.component_name,
            "classification": self.classification,
            "component_ordinal": self.component_ordinal,
            "first_index": self.first_index,
            "index_count": self.index_count,
        }


class AssetLoadError(ValueError):
    def __init__(self, message):
        self.message = str(message)
        super().__init__(self.message)

    def __str__(self):
        return self.message


@dataclass(frozen=True, slots=True)
class AssetAdapterResult:
    parts: tuple["AssetMeshPart", ...]
    warnings: tuple[dict, ...] = ()


@dataclass(slots=True)
class AssetLoadResult:
    payload: dict
    parts: tuple[AssetMeshPart, ...]

    @classmethod
    def from_parts(cls, asset_type, root, record, parts, *, geometry,
                   warnings=(), texture_source=None):
        payload = _build_asset_payload(
            asset_type, root, record, parts, geometry=geometry,
            texture_source=texture_source, warnings=warnings, asset_fill=False)
        return cls(payload, tuple(parts))


def _build_asset_payload(asset_type, root, record, parts, *, geometry,
                         warnings=(), asset_fill=False, texture_source=None, resolver=None):
    game = game_for_asset_type(asset_type)
    if game is None:
        raise KeyError(asset_type)
    root_id = os.path.normcase(os.path.abspath(root))
    identity_root = f"asset/{asset_root_id(root)}/{asset_type}"
    source = record.get("path", "") if isinstance(record, dict) else ""
    # Legacy previews without a declared API retain their persisted metadata.
    spec = asset_spec(asset_type)
    texture_api = spec.texture_api or spec.type.lower()
    profile = material_profile_for(game, texture_api)
    profiles = {profile.id: profile.to_metadata()}
    resolver = (resolver or material_evidence.Resolver()) if material_evidence.enabled(asset_type) else None
    meshes = {}
    textures = {}
    pools = {}
    pool_ids = {}
    pool_keys = {}
    component_hashes = {}
    for part in parts:
        base = part.component_name or part.label
        component_hashes.setdefault(base, set()).add(part.geometry_hash)
    component_labels = {}
    for base, hashes in component_hashes.items():
        if len(hashes) <= 1:
            continue
        for geometry_hash in hashes:
            component_labels[(base, geometry_hash)] = (
                f"{base} [{geometry_hash or 'unknown'}]")
    for part in parts:
        mesh_key = (f"asset-fill::{part.key}" if asset_fill else part.key)
        for candidate in part.texture_candidates:
            # Candidate textures are published and selectable, but their
            # presence must not infer a semantic material role.
            textures[candidate.key] = candidate.uri or candidate.key
        base_component = part.component_name or part.label
        component = component_labels.get(
            (base_component, part.geometry_hash), base_component)
        entry = {
            "skinning_available": part.skinning is not None and not asset_fill,
            "animation_skinning_available": (part.skinning is not None or part.attachment is not None) and asset_fill,
            # Weightless parts join Weight/Rig only if an extracted rig proves them.
            "rig_attachment_available": part.attachment is not None,
            "pos": geometry.add(part.positions),
            "idx": geometry.add(part.indices),
            "uv": geometry.add(part.uvs) if part.uvs else None,
            "normal": geometry.add(part.normals) if part.normals else None,
            "component": component,
            "display_name": part.label,
            "source": "ORIGINAL ASSET" if asset_fill else part.metadata_path or source,
            "conditions": [],
            "sources": [{"asset": part.asset_source}],
            "drawindexed": [part.index_count or 0, part.first_index or 0, 0],
            "identity": MeshIdentity(
                source=(f"{identity_root}/"
                        f"{normalize_identity_source(part.asset_path)}"),
                component=base_component,
                geometry=make_geometry_match(
                    part.geometry_hash, part.first_index, part.index_count),
                count=part.index_count, start=part.first_index or 0, base=0,
                occurrence=DrawOccurrence(
                    normalize_identity_source(part.key), part.component_ordinal),
            ).to_dict(),
            "tex_key": None,
            "normal_map_key": None,
            "normal_data_key": None,
            "light_map_key": None,
            "material_map_key": None,
            "emission_map_key": None,
            "texture_variants": [],
            "normal_map_variants": [],
            "normal_data_variants": [],
            "light_map_variants": [],
            "material_map_variants": [],
            "emission_map_variants": [],
            "material_kind": "unknown",
            "material_kind_reliable": False,
            "material_kind_reason": "Asset preview has no mod material override.",
            "material_profile_id": profile.id,
            "blend_mode": part.blend_mode,
            "opacity": part.opacity,
            "depth_write": part.depth_write,
            "translucent_mask": part.translucent_mask,
            "asset_source": part.asset_source,
            "asset_fill": asset_fill,
            "fill_reason": ("missing_mod_coverage" if asset_fill
                            else None),
        }
        if part.shading_ramp:
            entry["shading_ramp"] = part.shading_ramp
        if part.alpha_cutoff is not None:
            entry["alpha_cutoff"] = part.alpha_cutoff
        for role, texture in part.textures.items():
            textures[texture.key] = texture.uri or texture.key
            field = {
                "diffuse": "tex_key", "normal_map": "normal_map_key",
                "normal_data": "normal_data_key", "light_map": "light_map_key",
                "material_map": "material_map_key",
                "emission_map": "emission_map_key",
            }.get(role)
            if field:
                entry[field] = texture.key
        pool = list(part.texture_candidates)
        pool.extend(texture for texture in part.textures.values() if texture.role == "diffuse")
        if pool:
            component = entry["component"]
            pool_key = (None if asset_fill else part.metadata_path, component)
            pool_id = pool_ids.get(pool_key)
            if pool_id is None:
                pool_id = f"asset-pool-{len(pool_ids)}"
                pool_ids[pool_key] = pool_id
                pools[pool_id] = []
                pool_keys[pool_id] = set()
            seen = pool_keys[pool_id]
            for item in pool:
                key = item.key
                if key in seen:
                    continue
                pools[pool_id].append(item.as_candidate())
                seen.add(key)
            entry["texture_pool_id"] = pool_id
        if part.body_skin and part.uvs and entry["tex_key"] and part.blend_mode in ("opaque", "masked"):
            entry.update(material_kind="body", material_kind_reliable=True,
                         material_kind_reason="Verified native skin section.")
        elif spec.portrait and isinstance(part.portrait, dict):
            portrait.register(spec, part, entry, root, textures, texture_source, make_texture)
        if part.surface_effects:
            surface_effects.register(part, entry, root, textures, texture_source, make_texture)
            published = (entry.get("material_features") or {}).get("surface", {})
            if part.vertex_colors and "vertex_gradient" in published:
                entry["vertex_colors"] = geometry.add(part.vertex_colors)
            if part.extra_uvs:
                needed = {config.get("uv") for config in published.values() if isinstance(config, dict)}
                if needed.intersection(part.extra_uvs):
                    entry["extra_uvs"] = {str(i): geometry.add(data) for i, data in part.extra_uvs.items() if i in needed}
        if resolver:
            resolver.asset(root, part, entry, geometry, textures, texture_source)
            if entry["material_kind_reliable"]:
                selected = material_profile_for(game, texture_api, material_kind=entry["material_kind"])
                profiles.setdefault(selected.id, selected.to_metadata())
                entry["material_profile_id"] = selected.id
        meshes[mesh_key] = entry

    asset_metadata = {
        "source_kind": "asset-fill" if asset_fill else "asset",
        "game": {"id": game, "runtime": "asset",
                 "texture_api": texture_api,
                 "confidence": "authoritative"},
        "asset": {"type": asset_type, "path": source,
                  "root": root_id, "warnings": list(warnings)},
        "material_profiles": profiles,
    }
    if asset_fill:
        return {
            "meshes": meshes,
            "textures": textures,
            "texture_pools": pools,
            "geometry": None,
            "metadata": asset_metadata,
        }
    return {
        "meshes": meshes,
        "textures": textures,
        "texture_pools": pools,
        "controls": {"toggles": {}, "menu": {},
                     "present": {"target_inis": [], "item": None}},
        "state": {"rules": [], "defaults": {}},
        "geometry": None,
        "metadata": {**asset_metadata, "mesh_names": {}},
        "health": None,
        "asset_resolution": None,
    }


def build_asset_fill_payload(asset_type, root, record, parts, *, geometry,
                             warnings=(), texture_source=None, resolver=None):
    """Build only the mesh data needed to append missing Asset parts."""
    return _build_asset_payload(
        asset_type, root, record, parts, geometry=geometry,
        texture_source=texture_source, warnings=warnings, asset_fill=True, resolver=resolver)


def part_filter_matches(part_filter, geometry_hash, first, count, ordinal=None):
    """Match requested Asset coverage without guessing absent range fields."""
    if part_filter is None:
        return True
    for item in part_filter:
        if getattr(item, "geometry_hash", None) != geometry_hash:
            continue
        expected_first = getattr(item, "first_index", None)
        expected_count = getattr(item, "index_count", None)
        expected_ordinal = getattr(item, "component_ordinal", None)
        if expected_first is not None and expected_first != first:
            continue
        if (expected_count is not None and count is not None
                and expected_count != count):
            continue
        if (expected_ordinal is not None and ordinal is not None
                and expected_ordinal != ordinal):
            continue
        return True
    return False


def make_texture(root, path, role, *, texture_source=None, source="explicit"):
    key = asset_texture_key(root, path, role or "diffuse")
    uri = texture_source(path, role) if texture_source else key
    if not uri:
        return None
    return AssetTexture(role, path, key,
                        os.path.splitext(os.path.basename(path))[0],
                        source, uri)


__all__ = [
    "AssetAdapterResult", "AssetLoadError", "AssetLoadResult",
    "AssetMeshPart", "AssetTexture", "build_asset_fill_payload",
    "make_texture",
]
