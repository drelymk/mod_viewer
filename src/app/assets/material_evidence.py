"""Per-range native material evidence. Only content matches can activate features."""

import base64
from collections import Counter
import hashlib
import json
import math
import os
import re
import struct

from core.games.registry import asset_capability, asset_spec

from . import opacity, paths
from .textures import asset_texture_key
from .game_extract import gi_runtime, unity_dds

FILENAME = opacity.FILENAME
_DIGEST = re.compile("[0-9a-f]{64}")
_ROLES = (("tex_key", "_MainTex"), ("normal_map_key", "_BumpMap"), ("light_map_key", "_LightMapTex"))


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
            result[key] = row, value["materials"][row["material"]]
        return result
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        return {}


# Native switches alone are insufficient when the associated inputs are missing.
def _iris_layers(floats):
    switches = {f"_ParallaxLayer{i}": floats.get(f"_ParallaxLayer{i}", 0) for i in range(1, 4)}
    if any(value not in (0, 1) for value in switches.values()):
        return []
    return [slot for slot, enabled in switches.items() if enabled]


def _iris_parameters(floats):
    """Only project the supported blend operations and bounded authored controls."""
    def bounded(key, low, high):
        value = floats.get(key)
        if type(value) not in (float, int) or not low <= value <= high:
            raise ValueError(key)
        return value

    try:
        if floats.get("_BaseMatcapBlendMode") != 0:
            return None
        layers = []
        for prefix in _iris_layers(floats):
            mode = floats.get(prefix + "BlendMode")
            if mode not in (0, 2) or any(floats.get(prefix + flag, 0) != 0
                                         for flag in ("UseRamp", "UseClockTick", "DepthOffsetStrength")):
                return None
            layers.append(dict(slot=prefix + "Tex", additive=mode == 2,
                               intensity=bounded(prefix + "Intensity", 0, 2),
                               scale=bounded(prefix + "ParallaxScale", -0.1, 0.1)))
        return dict(size=bounded("_BaseMatcapSize", 0.5, 2),
                    intensity=bounded("_BaseMatcapIntensity", 0, 2), layers=layers)
    except ValueError:
        return None


def classify(floats, maps, native):
    features = []
    kinds = []
    if floats.get("_UseFaceSDF") == 1 and "_FaceSdfMap" in maps:
        features.append("face_sdf")
        kinds.append("face")
    layers = _iris_layers(floats)
    if (layers and "_EyeMaskWithMatcap" in maps and "_BaseMatcapTex" in maps
            and all(prefix + "Tex" in maps for prefix in layers)):
        features.append("layered_iris")
        kinds.append("eye")
    if floats.get("_UseHairMap") == 1 and "_LightMapTex" in maps:
        features.append("hair_map")
        kinds.append("hair")
    if floats.get("_EnableShell") == 1 and {"_ShellHeight", "_ShellMask"} <= maps.keys():
        features.append("shell")
        kinds.append("special")
    if (floats.get("_EnableFakeDiamondInternalLight") == 1 and floats.get("_EnableMatCap") == 1
            and floats.get("_EnableRefraction") == 1 and native.get("_MatCap")):
        features.append("crystal")
        kinds.append("special")
    if len(kinds) > 1:
        return None, []
    if floats.get("_UseCharacterStockings") == 1 and "_StockingsDetailTex" in maps:
        features.append("stockings")
    if floats.get("_UseCharacterShining_V2") == 1:
        features.append("shining_v2")
    if floats.get("_UseNormalBAsID") == 1 and "_BumpMap" in maps:
        features.append("normal_b_id")
    if floats.get("_UseLightMapColorAO") == 1 and "_LightMapTex" in maps:
        features.append("light_map_ao")
    return kinds[0] if kinds else None, features


def _fingerprint(path, source):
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
            for native, (linear, srgb, _) in unity_dds.FORMATS.items():
                if fmt in (linear, srgb):
                    return width, height, native, hashlib.sha256(mip).hexdigest()
    except (OSError, ValueError):
        pass
    return None


class Resolver:
    """One load's private caches. Browser metadata never provides a filename."""

    def __init__(self):
        self.tables = {}
        self.metadata = {}
        self.images = {}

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
                    with open(path, "rb") as stream:
                        digest = hashlib.file_digest(stream, "sha256").hexdigest()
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
        # Reject changed primaries before reading any optional candidates.
        expected = {name: (image["width"], image["height"], image["format"], image["sha256"])
                    for name, image in facts["textures"].items() if image}
        spec = asset_spec(asset_type) if asset_type else None
        portrait = dict(spec.portrait) if spec else {}
        if "atlas" in portrait:
            self._atlas(entry, portrait, files, source, row, facts, expected, replacement)
            return
        bindings, maps = {}, {}
        for field, name in _ROLES:
            active = entry.get(field)
            if active:
                required = expected.pop(name, None)
                if not required or self._image(files.get(active), source) != required:
                    return
                bindings[field] = active
                maps[name] = active
            elif name == "_MainTex" or (replacement and name in expected):
                return
        if expected:
            by_digest = {}
            for key, path in (auxiliary if replacement else files).items():
                digest = self._image(path, source)
                if digest:
                    by_digest.setdefault(digest, []).append(key)
            for name, digest in expected.items():
                keys = by_digest.get(digest, [])
                if len(keys) == 1:
                    maps[name] = keys[0]
        kind, features = classify(facts["floats"], maps, facts["textures"])
        scale = facts["floats"].get("_BumpScale")
        if "normal_map_key" in bindings and type(scale) in (int, float) and 0 <= scale <= 2:
            features.append("normal_strength")
        if not features:
            return
        entry["material_features"] = dict(id=row["material"], features=features, textures=maps,
                                          unavailable=sorted(k for k, v in facts["textures"].items() if v and k not in maps),
                                          bindings=bindings, origin="replacement" if replacement else "asset")
        if "normal_strength" in features:
            entry["material_features"]["normal_strength"] = scale
        if "layered_iris" in features:
            parameters = _iris_parameters(facts["floats"])
            if parameters:
                entry["material_features"]["iris"] = parameters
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
        originals = {t.key: t.path for t in part.textures.values()}
        for field, name in _ROLES:
            old = proof["bindings"].get(field)
            new = entry.get(field)
            if new == old:
                continue
            path = registry.material_files.get(new)
            original = originals.get(old)
            if not original or not path or new not in registry.sources:
                break
            digest = self._image(path, registry.source)
            if not digest or digest != self.images.get(original):
                break
            proof["bindings"][field] = new
            proof["textures"][name] = new
        invalidate_changed(entry)

    def asset(self, root, part, entry, blob, textures, texture_source):
        match = self.lookup(root, part.asset_path, part.metadata_path, part.geometry_hash,
                            part.first_index, part.index_count, asset_type=part.asset_type)
        if match:
            files = {t.key: t.path for t in (*part.texture_candidates, *part.textures.values())}
            self.resolve(entry, match, blob, files, asset_type=part.asset_type)
            proof = entry.get("material_features")
            if proof:
                features = proof["features"]
                _register_face_maps(proof, root, files, textures, texture_source)
                if "hair_map" in features:
                    _register_linear_map(proof, root, files, textures, texture_source, "_LightMapTex")
                if "normal_b_id" in features:
                    _register_linear_map(proof, root, files, textures, texture_source, "_BumpMap", "normal_map")
            if evidence := entry.get("material_kind_evidence"):
                entry.update(material_kind=evidence["kind"], material_kind_reliable=True,
                             material_kind_reason=evidence["reason"])


def invalidate_changed(entry):
    """Drop evidence after saved bindings or Asset Fill rules replace its inputs."""
    proof = entry.get("material_features")
    if proof and any(entry.get(field) != proof["bindings"].get(field) for field, _ in _ROLES):
        entry.pop("material_features")
        if not entry.get("material_kind_override"):
            entry.pop("material_kind_evidence", None)
            entry.update(material_kind="unknown", material_kind_reliable=False,
                         material_kind_reason="Material inputs changed.")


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
    if "face_sdf" in proof["features"]:
        _register_linear_map(proof, root, files, textures, texture_source, "_FaceSdfMap")
    if proof.get("iris"):
        _register_linear_map(proof, root, files, textures, texture_source, "_EyeMaskWithMatcap")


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
        files = {entry[field]: built.material_files.get(entry[field]) for field, _ in _ROLES
                 if entry.get(field)}
        floats = match[1]["floats"]
        auxiliary = _face_candidates(built, binding) if floats.get("_UseFaceSDF") == 1 or _iris_layers(floats) else {}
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
            continue
        entry["material_features"] = features
        if kind:
            entry["material_kind_evidence"] = kind
        invalidate_changed(entry)
        entry.setdefault("material_features", None)
