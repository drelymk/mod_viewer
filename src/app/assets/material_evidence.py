"""Per-range native material evidence. Only content matches can activate features."""

import base64
from collections import Counter
import hashlib
import json
import math
import os
import re
import struct

from app.assets.verified_files import file_sha256
from core.games.registry import asset_capability, asset_spec, game_for_asset_type, game_profile
from core.materials.profiles import material_profile_for
from core.materials.resolution import bindings_match, invalidate_kind

from . import opacity, paths
from .textures import asset_texture_key
from .game_extract import gi_runtime, unity_dds

FILENAME = opacity.FILENAME
_DIGEST = re.compile("[0-9a-f]{64}")
_PRIMARY_FIELDS = (("tex_key", "diffuse"), ("normal_map_key", "normal_map"), ("light_map_key", "light_map"))


def native_profile(asset_type):
    """Native names belong to the source Asset, independent of the Mod's rendering API."""
    game = game_profile(game_for_asset_type(asset_type))
    if not game or not game.asset or not game.asset.texture_api:
        return None
    return material_profile_for(game.id, game.asset.texture_api)


def primary_fields(profile):
    bindings = dict(profile.native_bindings) if profile else {}
    return [(field, bindings[role]) for field, role in _PRIMARY_FIELDS if role in bindings]


def primary_names_for(asset_type, profile):
    """Resolve primary names from the source Asset's format."""
    portrait = dict(asset_spec(asset_type).portrait) if asset_type else {}
    if "atlas" in portrait:
        from .game_extract.unity_surface import ATLAS_PACKED_FIELDS

        return {"tex_key": portrait["atlas"], **ATLAS_PACKED_FIELDS}
    return dict(primary_fields(profile))


def material_id(facts):
    return hashlib.sha256(json.dumps(facts, sort_keys=True, allow_nan=False).encode()).hexdigest()


def geometry_proof(positions, uv, indices):
    """Sorted triangle multiset, independent of remapping and winding. Preserve UV seams."""
    import numpy as np

    if uv is None or not len(indices) or indices.size > opacity.MAX_BYTES // 16 * 3:
        raise ValueError("Missing material coordinates.")
    vertices = np.column_stack((positions, uv))
    if not np.isfinite(vertices).all():
        raise ValueError("Invalid material coordinates.")
    # Match the precision of the captured text dump, normalize signed zero.
    packed = (np.round(vertices.astype(np.float64), 5) + 0.0).astype("<f4").view("S20").reshape(-1)
    triangles = np.sort(packed[indices.reshape(-1, 3)], axis=1).view("V60").reshape(-1)
    digests = sorted(hashlib.sha256(t).digest()[:16] for t in triangles)
    return base64.b64encode(b"".join(digests)).decode("ascii")


def _triangles(value):
    raw = base64.b64decode(value, validate=True)
    return Counter(raw[i:i + 16] for i in range(0, len(raw), 16))


def _positive(value):
    return type(value) is int and value > 0


def validate_facts(facts):
    if not isinstance(facts["name"], str) or not isinstance(facts["textures"], dict):
        raise ValueError("Invalid native material.")
    if not all(isinstance(k, str) and type(v) in (int, float) and math.isfinite(v)
               for k, v in facts["floats"].items()):
        raise ValueError("Invalid native float.")
    for field in ("colors", "transforms"):
        for vector in facts.get(field, {}).values():
            if not isinstance(vector, list) or len(vector) != 4 or not all(
                    type(v) in (int, float) and math.isfinite(v) for v in vector):
                raise ValueError("Invalid material vector.")
    for image in facts["textures"].values():
        if image is not None and not (_DIGEST.fullmatch(image["sha256"]) and _positive(image["width"])
                                      and _positive(image["height"]) and type(image["format"]) is int):
            raise ValueError("Invalid native texture.")


def _valid_sources(sources):
    return isinstance(sources, list) and sources and all(
        all(_DIGEST.fullmatch(source[k]) for k in ("mesh", "renderer", "material"))
        and all(type(source[k]) is int and source[k] >= 0 for k in ("section", "slot"))
        for source in sources)


def read(root, asset, runtime=gi_runtime):
    """An absent, incompatible, malformed or ambiguous optional sidecar supplies no proof."""
    try:
        value = opacity.read_document(root, asset)
        if (not value or value["game"] != runtime.EXTRACTION or value["extractor"] != runtime.INDEX_VERSION
                or (value["game_fingerprint"] is not None and not _DIGEST.fullmatch(value["game_fingerprint"]))
                or not _DIGEST.fullmatch(value["avatar"])):
            return {}
        for key, facts in value["materials"].items():
            validate_facts(facts)
            if key != material_id(facts):
                return {}
        result = {}
        for row in value["components"]:
            key = (row["object"], row["geometry_hash"], row["first_index"], row["index_count"])
            if (key in result or type(key[2]) is not int or key[2] < 0 or not _positive(key[3]) or key[3] % 3
                    or not _valid_sources(row["sources"])
                    or not all(_DIGEST.fullmatch(row[k])
                               for k in ("metadata_sha256", "vertex_sha256", "index_sha256"))
                    or len(base64.b64decode(row["triangles"], validate=True)) != key[3] // 3 * 16):
                return {}
            facts = value["materials"][row["material"]]
            if "bc7_matches" in row:
                if runtime is not gi_runtime or not isinstance(row["bc7_matches"], dict):
                    return {}
                for name, digest in row["bc7_matches"].items():
                    if facts["textures"][name]["format"] != 25 or not _DIGEST.fullmatch(digest):
                        return {}
            result[key] = row, facts
        return result
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        return {}


# Native switches alone are insufficient when the associated inputs are missing.
def _iris_layers(floats, parameters):
    switches = [(i, parameters[f"layer_{i}_enabled"]) for i in range(1, 4)
                if f"layer_{i}_enabled" in parameters]
    if any(floats.get(key, 0) not in (0, 1) for _, key in switches):
        return []
    return [i for i, key in switches if floats.get(key, 0)]


def _iris_parameters(floats, parameters, indices, *, embedded=False):
    """Only project the supported blend operations and bounded authored controls."""
    def get(key, default=None):
        return floats.get(parameters.get(key), default) if key in parameters else None

    def bounded(key, low, high):
        value = get(key)
        if type(value) not in (float, int) or not low <= value <= high:
            raise ValueError(key)
        return value

    try:
        if embedded:
            if (get("eye_matcap_blend") != 1 or get("eye_mask_enabled", 1) != 1
                    or get("eye_matcap_binary", 0) != 0):
                return None
        elif get("base_matcap_blend") != 0:
            return None
        layers = []
        for index in indices:
            prefix = f"layer_{index}_"
            mode = get(prefix + "blend")
            if mode not in (0, 2) or any(get(prefix + flag, 0) != 0 for flag in ("ramp", "clock")):
                return None
            layers.append(dict(slot=f"iris_layer_{index}", additive=mode == 2,
                               intensity=bounded(prefix + "intensity", 0, 2),
                               scale=bounded(prefix + "scale", -0.1, 0.1)))
            if embedded:
                layers[-1]["depth"] = bounded(prefix + "depth", 0, 1)
            elif get(prefix + "depth", 0) != 0:
                return None
        if embedded:
            radius = bounded("eye_radius", 0.01, math.sqrt(0.5))
            return dict(embedded=True, radius=radius, feather=bounded("eye_feather", 0.001, radius),
                        intensity=bounded("eye_intensity", 0, 2), layers=layers)
        return dict(size=bounded("base_size", 0.5, 2),
                    intensity=bounded("base_intensity", 0, 2), layers=layers)
    except ValueError:
        return None


def classify(floats, maps, native, *, bindings, parameters):
    features = []
    kinds = []
    iris = None

    def enabled(role):
        return role in parameters and floats.get(parameters[role]) == 1

    def present(role, table=maps):
        return role in bindings and bool(table.get(bindings[role]))

    if enabled("face_sdf") and present("face_sdf"):
        features.append("face_sdf")
        kinds.append("face")
    layers = _iris_layers(floats, parameters)
    embedded = not present("eye_matcap")
    if (layers and present("diffuse") and present("eye_mask")
            and (not embedded or bindings.get("eye_matcap") not in native)
            and all(present(f"iris_layer_{i}") for i in layers)
            and (iris := _iris_parameters(floats, parameters, layers, embedded=embedded))):
        features.append("layered_iris")
        kinds.append("eye")
    if enabled("hair_map") and present("light_map"):
        features.append("hair_map")
        kinds.append("hair")
    if enabled("shell") and present("shell_height") and present("shell_mask"):
        features.append("shell")
        kinds.append("special")
    if (enabled("crystal_light") and enabled("crystal_matcap")
            and enabled("crystal_refraction") and present("crystal_matcap", native)):
        features.append("crystal")
        kinds.append("special")
    if len(kinds) > 1:
        return None, [], None
    if enabled("stockings") and present("stockings_detail"):
        features.append("stockings")
    if enabled("shining"):
        features.append("shining_v2")
    if enabled("normal_b_id") and present("normal_map"):
        features.append("normal_b_id")
    if enabled("light_map_ao") and present("light_map"):
        features.append("light_map_ao")
    return kinds[0] if kinds else None, features, iris


def _fingerprint(path, source, *, staged_rgb24=False):
    # Compare DDS bytes only, never decode a model texture during load.
    limit = 64 * 1024 * 1024
    try:
        if source is not None and source.is_resource_reference(path):
            if source.size(path) > limit:
                return None
            raw = source.read_bytes(path)
        else:
            if os.path.getsize(path) > limit:
                return None
            with open(path, "rb") as stream:
                raw = stream.read(limit + 1)
        mip = unity_dds.top_mip(raw)
        if mip and len(raw) <= limit:
            height, width = struct.unpack_from("<II", raw, 12)
            code = raw[84:88]
            if code == b"DX10":
                fmt = struct.unpack_from("<I", raw, 128)[0]
            else:
                fmt = {b"DXT1": 71, b"DXT5": 77, b"ATI1": 80, b"ATI2": 83}.get(code)
            if staged_rgb24:
                if fmt not in (28, 29) or len(mip) != width * height * 4 or mip[3::4].count(255) != width * height:
                    return None
                rgb = bytearray(width * height * 3)
                for channel in range(3):
                    rgb[channel::3] = mip[channel::4]
                return width, height, 3, hashlib.sha256(rgb).hexdigest()
            for native, (linear, srgb, _) in unity_dds.FORMATS.items():
                if native != 3 and fmt in (linear, srgb):
                    return width, height, native, hashlib.sha256(mip).hexdigest()
    except (OSError, ValueError):
        pass
    return None


def matches_capture(row, name, native, actual):
    """Compare only exact top-mip bytes, including a draw's verified BC7 alternative."""
    if not native or not actual:
        return False
    if native == actual:
        return True
    matches = row.get("bc7_matches")
    return (native[2] == 25 and native[:3] == actual[:3] and isinstance(matches, dict)
            and matches.get(name) == actual[3])


class Resolver:
    """One load's private caches. Browser metadata never provides a filename."""

    def __init__(self):
        self.tables = {}
        self.metadata = {}
        self.images = {}
        self.profiles = {}

    def source_profile(self, asset_type):
        if asset_type not in self.profiles:
            self.profiles[asset_type] = native_profile(asset_type)
        return self.profiles[asset_type]

    def lookup(self, root, asset, metadata, geometry_hash, first, count, *, asset_type=None):
        if not root or not asset or not metadata:
            return None
        runtime = gi_runtime
        spec = asset_spec(asset_type) if asset_type else None
        if spec and "atlas" in dict(spec.portrait):
            from .game_extract import zzz_runtime
            if spec.extraction != zzz_runtime.EXTRACTION:
                return None
            runtime = zzz_runtime
        place = root, asset, runtime
        if place not in self.tables:
            self.tables[place] = read(*place)
        key = opacity.object_key(asset, metadata), geometry_hash, first, count
        match = self.tables[place].get(key)
        if not match:
            return None
        file_key = root, metadata
        if file_key not in self.metadata:
            path = paths.safe_asset_path(root, metadata)
            digest = None
            if path:
                try:
                    digest = file_sha256(path).hexdigest()
                except OSError:
                    pass
            self.metadata[file_key] = digest
        return match if self.metadata[file_key] == match[0]["metadata_sha256"] else None

    def _image(self, path, source):
        if path and path not in self.images:
            self.images[path] = _fingerprint(path, source)
        return self.images.get(path)

    def resolve(self, entry, match, blob, files, *, source=None, auxiliary=None, asset_type=None):
        replacement = auxiliary is not None
        if not match or not entry.get("uv") or entry.get("animation_geometry"):
            return
        row, facts = match
        if entry["idx"]["length"] > row["index_count"] * 4:
            return

        import numpy as np

        def array(field, dtype, width):
            ref = entry[field]
            return np.frombuffer(blob.data, dtype, ref["length"] // 4, ref["offset"]).reshape(-1, width)

        try:
            current = geometry_proof(array("pos", "<f4", 3), array("uv", "<f4", 2), array("idx", "<u4", 3))
        except (IndexError, ValueError):
            return
        if current != row["triangles"] and (not replacement or not _triangles(current) <= _triangles(row["triangles"])):
            return
        self._features(entry, row, facts, files, source, auxiliary, asset_type)
        return True

    def _features(self, entry, row, facts, files, source, auxiliary, asset_type):
        replacement = auxiliary is not None
        # Reject changed primaries before reading any optional candidates.
        expected = {name: (image["width"], image["height"], image["format"], image["sha256"])
                    for name, image in facts["textures"].items() if image}
        spec = asset_spec(asset_type) if asset_type else None
        portrait = dict(spec.portrait) if spec else {}
        if "atlas" in portrait:
            self._atlas(entry, portrait, files, source, row, facts, expected, replacement)
            return
        profile = self.source_profile(asset_type)
        if not profile or not profile.native_bindings:
            return
        native_bindings = dict(profile.native_bindings)
        parameters = dict(profile.native_parameters)
        bindings, maps = {}, {}
        changed = False
        for field, name in primary_fields(profile):
            active = entry.get(field)
            if active:
                required = expected.pop(name, None)
                if not matches_capture(row, name, required, self._image(files.get(active), source)):
                    changed = True
                    continue
                bindings[field] = active
                maps[name] = active
            elif field == "tex_key" or (replacement and name in expected):
                changed = True
        scale = facts["floats"].get(parameters.get("normal_strength"))
        normal = bindings.get("normal_map_key")
        strength = normal and normal.startswith("normal_map::") and _valid_strength(scale)
        if changed and not strength:
            return
        if expected and not changed:
            by_digest = {}
            for key, path in (auxiliary if replacement else files).items():
                digest = self._image(path, source)
                if digest:
                    by_digest.setdefault(digest, []).append(key)
            for name, digest in expected.items():
                keys = by_digest.get(digest, [])
                if not keys and row.get("bc7_matches"):
                    keys = [key for actual, group in by_digest.items()
                            if matches_capture(row, name, digest, actual) for key in group]
                if len(keys) == 1:
                    maps[name] = keys[0]
        kind, features, iris = (None, [], None) if changed else classify(
            facts["floats"], maps, facts["textures"], bindings=native_bindings, parameters=parameters)
        if strength:
            features.append("normal_strength")
        if not features:
            return
        entry["material_features"] = dict(id=row["material"], features=features, textures=maps,
                                          native_bindings=native_bindings,
                                          unavailable=sorted(k for k, v in facts["textures"].items() if v and k not in maps),
                                          bindings=bindings, origin="replacement" if replacement else "asset")
        if "normal_strength" in features:
            entry["material_features"]["normal_strength"] = scale
        if changed:
            entry["material_features"] = _normal_proof(entry["material_features"], entry)
        if iris:
            entry["material_features"]["iris"] = iris
        if kind:
            entry["material_kind_evidence"] = dict(kind=kind, reliable=True, reason="verified native material features")

    def _atlas(self, entry, profile, files, source, row, facts, expected, replacement):
        # The same atlas paints skin, brows and eyes. Only the verified
        # renderer section and its property set distinguish the layers.
        paint = entry.get("tex_key")
        atlas = profile["atlas"]
        floats = facts["floats"]
        if (not paint or not expected.get(atlas) or self._image(files.get(paint), source) != expected[atlas]
                or entry.get("normal_map_key") or entry.get("light_map_key")
                or floats.get(profile["faceSwitch"]) != 1 or profile["lightTexture"] not in facts["textures"]):
            return
        if profile["eyePalette"] in expected and facts["textures"].get(profile["eyePalette"]):
            kind = "eye"
        elif profile["eyePalette"] not in facts["textures"] and floats.get(profile["depthPass"]) == 1:
            kind = "face"
        else:
            return
        entry["material_features"] = dict(id=row["material"], features=["atlas_" + kind],
                                          textures={atlas: paint}, bindings={"tex_key": paint},
                                          unavailable=sorted(set(expected) - {atlas}),
                                          origin="replacement" if replacement else "asset")
        entry["material_kind_evidence"] = dict(kind=kind, reliable=True, reason="Verified atlas layer.")

    def rebind_fill(self, entry, part, registry):
        """Keep proven Asset inputs when a mod publishes identical DDS data under a new key."""
        proof = entry.get("material_features")
        if not proof:
            return
        # The entry may share its proof with a cached source or another draw.
        proof = {**proof, "bindings": dict(proof["bindings"]), "textures": dict(proof["textures"])}
        if "renderTextures" in proof:
            proof["renderTextures"] = proof["renderTextures"].copy()
        entry["material_features"] = proof
        originals = {t.key: t.path for t in part.textures.values()}
        for field in ("tex_key", "normal_map_key", "light_map_key", "material_map_key"):
            if field not in proof["bindings"]:
                continue
            old = proof["bindings"].get(field)
            new = entry.get(field)
            if new == old:
                continue
            path = registry.material_files.get(new)
            original = originals.get(old)
            if (not isinstance(old, str) or not isinstance(new, str)
                    or not original or not path or new not in registry.sources
                    or not new.startswith(old.split("::", 1)[0] + "::")):
                continue
            digest = self._image(path, registry.source)
            if not digest or digest != self.images.get(original):
                continue
            proof["bindings"][field] = new
            for table in (proof["textures"], proof.get("renderTextures", {})):
                for name, key in table.items():
                    if key == old:
                        table[name] = new
        invalidate_changed(entry)

    def asset(self, root, part, entry, blob, textures, texture_source):
        match = self.lookup(root, part.asset_path, part.metadata_path, part.geometry_hash,
                            part.first_index, part.index_count, asset_type=part.asset_type)
        if match:
            files = {t.key: t.path for t in (*part.texture_candidates, *part.textures.values())}
            if not self.resolve(entry, match, blob, files, asset_type=part.asset_type):
                return
            from . import unity_preview
            profile = self.source_profile(part.asset_type)
            primary_names = primary_names_for(part.asset_type, profile)
            unity_preview.register(entry, *match, root, part.asset_path, files, textures, texture_source,
                                   self._image, models=profile.surface_models if profile else (), primary_names=primary_names)
            proof = entry.get("material_features")
            if proof:
                features = proof["features"]
                bindings = proof.get("native_bindings", {})
                _register_face_maps(proof, root, files, textures, texture_source)
                if "hair_map" in features and bindings.get("light_map") in proof["textures"]:
                    _register_linear_map(proof, root, files, textures, texture_source, bindings["light_map"])
                if "normal_b_id" in features and bindings.get("normal_map") in proof["textures"]:
                    _register_linear_map(proof, root, files, textures, texture_source, bindings["normal_map"], "normal_map")
            if evidence := entry.get("material_kind_evidence"):
                entry.update(material_kind=evidence["kind"], material_kind_reliable=True,
                             material_kind_reason=evidence["reason"])


def invalidate_changed(entry):
    """Drop evidence after saved bindings or Asset Fill rules replace its inputs."""
    proof = entry.get("material_features")
    if proof and not bindings_match(proof, entry):
        if normal_proof := _normal_proof(proof, entry):
            entry["material_features"] = normal_proof
        else:
            entry.pop("material_features", None)
        invalidate_kind(entry)


def _valid_strength(scale):
    return type(scale) in (int, float) and math.isfinite(scale) and 0 <= scale <= 2


def _normal_proof(proof, entry):
    normal = proof.get("bindings", {}).get("normal_map_key")
    native = proof.get("native_bindings", {}).get("normal_map")
    scale = proof.get("normal_strength")
    if (proof.get("id") and "normal_strength" in proof.get("features", ())
            and isinstance(normal, str) and normal.startswith("normal_map::")
            and entry.get("normal_map_key") == normal and native
            and proof.get("textures", {}).get(native) == normal
            and _valid_strength(scale)):
        # Never retain dependent textures, descriptors or surface evidence.
        return dict(id=proof["id"], features=["normal_strength"], normal_strength=scale,
                    **({"renderTextures": {"normal_map": normal}} if "renderTextures" in proof else {}),
                    native_bindings=dict(proof["native_bindings"]), textures={native: normal},
                    bindings={"normal_map_key": normal}, origin=proof.get("origin"))
    return None


def _register_linear_map(proof, root, files, textures, texture_source, prop, role="light_map"):
    """Keep selectable sRGB candidates independent from their linear data bindings."""
    path = files[proof["textures"][prop]]
    key = asset_texture_key(root, path, role)
    uri = textures.get(key) or (texture_source(path, role) if texture_source else key)
    if uri:
        textures[key] = uri
        proof["textures"][prop] = key
    else:
        proof["textures"].pop(prop)
        proof["unavailable"].append(prop)


def _register_face_maps(proof, root, files, textures, texture_source):
    bindings = proof.get("native_bindings", {})
    if "face_sdf" in proof["features"]:
        _register_linear_map(proof, root, files, textures, texture_source, bindings["face_sdf"])
    if proof.get("iris"):
        _register_linear_map(proof, root, files, textures, texture_source, bindings["eye_mask"])


def _face_candidates(built, binding):
    # The auxiliary maps must already belong to the registered Asset object.
    # The resolver still requires each native fingerprint and the active mod paint.
    metadata = paths.safe_asset_path(binding.root, binding.metadata)
    if not metadata:
        return {}
    folder = os.path.normcase(os.path.dirname(metadata))
    return {key: path for key, path in built.material_files.items()
            if key in built.textures and key.startswith("diffuse::asset/")
            and os.path.normcase(os.path.dirname(path)) == folder
            and key == asset_texture_key(binding.root, path)}


def enabled(asset_type):
    return asset_capability(asset_type, "native_material_evidence")


def replacements(built, context, texture_source=None):
    """Only a fully bound original draw with a compatible replacement inherits evidence."""
    resolver = Resolver()
    proofs = {}
    for label, binding in (getattr(built, "material_bindings", None) or {}).items():
        if (not enabled(getattr(binding, "asset_type", None)) or
                (binding.status, binding.component_status, binding.range_status) != ("exact",) * 3):
            continue
        entry = built.meshes[label]
        match = resolver.lookup(binding.root, binding.asset, binding.metadata, binding.geometry_hash,
                                binding.first_index, binding.index_count, asset_type=binding.asset_type)
        if not match:
            continue
        profile = resolver.source_profile(binding.asset_type)
        if not profile:
            continue
        files = {entry[field]: built.material_files.get(entry[field])
                 for field in primary_names_for(binding.asset_type, profile)
                 if entry.get(field)}
        floats = match[1]["floats"]
        parameters = dict(profile.native_parameters)
        auxiliary = (_face_candidates(built, binding)
                     if floats.get(parameters.get("face_sdf")) == 1 or _iris_layers(floats, parameters) else {})
        resolver.resolve(entry, match, built.geometry, files, source=context.source, auxiliary=auxiliary,
                         asset_type=binding.asset_type)
        proof = entry.get("material_features")
        if proof:
            if auxiliary:
                _register_face_maps(proof, binding.root, auxiliary, built.textures, texture_source)
            proofs[label] = (entry["identity"]["key"], binding.to_dict(), proof,
                             entry.get("material_kind_evidence"))
    return proofs


def refresh(meshes, proofs):
    """Semantic reads reuse only the currently loaded geometry's exact identity and inputs."""
    for label, entry in meshes.items():
        if label not in proofs:
            continue
        identity, binding, features, kind = proofs[label]
        entry["material_features"] = None
        if entry.get("identity", {}).get("key") != identity or entry.get("asset_binding") != binding:
            invalidate_kind(entry)
            continue
        entry["material_features"] = features
        if kind:
            entry["material_kind_evidence"] = kind
        else:
            entry.pop("material_kind_evidence", None)
        invalidate_changed(entry)
        entry.setdefault("material_features", None)
