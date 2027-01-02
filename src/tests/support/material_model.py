"""Generate a small model with content-verified native material evidence."""

import numpy as np

from app.assets import material_evidence
from app.assets.game_extract import unity_dds
from app.mods import loader
from core.geometry.transport import GeometryBlob
from core.materials.profiles import material_profile_for
from tests.support.model_data import basic_model_ini, triangle_geometry
from tests.support_snapshot import snapshot_context


def prepare_verified_model(folder, monkeypatch, saved=None):
    """Run normal preparation with a generated, fingerprinted native source."""
    ini = folder / "model.ini"
    ini.write_text(basic_model_ini().replace(
        "drawindexed = 3, 0, 0",
        "run = CommandList\\GIMI\\SetTextures\n"
        "Resource\\GIMI\\Diffuse = ResourcePaint\n"
        "Resource\\GIMI\\NormalMap = ResourceNormal\n"
        "Resource\\GIMI\\LightMap = ResourceLight\ndrawindexed = 3, 0, 0") +
        "[ResourcePaint]\nfilename = paint.dds\n"
        "[ResourceNormal]\nfilename = normal.dds\n"
        "[ResourceLight]\nfilename = light.dds\n", encoding="utf-8")
    for name, data in triangle_geometry().items():
        (folder / name).write_bytes(data)
    for index, name in enumerate(("paint", "normal", "light", "face", "other"), 1):
        (folder / (name + ".dds")).write_bytes(unity_dds.wrap(4, 4, 28, bytes([index]) * 64))
    context = snapshot_context(str(folder), [str(ini)])
    context.metadata = saved or {}

    def verified(built, _context, texture_source=None):
        profile = material_profile_for("genshin", "gimi")
        names = dict(profile.native_bindings)
        resolver = material_evidence.Resolver()
        proofs = {}
        for label, entry in built.meshes.items():
            if not entry.get("tex_key") or not entry.get("normal_map_key"):
                continue
            files = {entry[field]: built.material_files[entry[field]] for field in
                     ("tex_key", "normal_map_key", "light_map_key") if entry.get(field)}
            files["light_map::face"] = str(folder / "face.dds")
            textures = {}
            for field, role in (("tex_key", "diffuse"), ("normal_map_key", "normal_map"),
                                ("light_map_key", "light_map")):
                if key := entry.get(field):
                    textures[names[role]] = dict(zip(("width", "height", "format", "sha256"),
                        material_evidence._fingerprint(files[key], None)))
            textures[names["face_sdf"]] = dict(zip(("width", "height", "format", "sha256"),
                material_evidence._fingerprint(files["light_map::face"], None)))
            def array(field, dtype, width):
                ref = entry[field]
                return np.frombuffer(built.geometry.data, dtype, ref["length"] // 4,
                                     ref["offset"]).reshape(-1, width)
            triangles = material_evidence.geometry_proof(array("pos", "<f4", 3),
                array("uv", "<f4", 2), array("idx", "<u4", 3))
            row = dict(material="synthetic", index_count=3, triangles=triangles)
            facts = dict(textures=textures, floats={"_UseFaceSDF": 1, "_BumpScale": 0.5})
            resolver.resolve(entry, (row, facts), built.geometry, files,
                             auxiliary={"light_map::face": files["light_map::face"]}, asset_type="GIMI")
            proof = entry.get("material_features")
            assert proof and entry.get("material_kind_evidence", {}).get("kind") == "face"
            material_evidence._register_face_maps(proof, str(folder), files, built.textures, texture_source)
            proofs[label] = (entry["identity"]["key"], entry.get("asset_binding"), proof,
                             entry["material_kind_evidence"])
        assert proofs
        return proofs

    monkeypatch.setattr(material_evidence, "replacements", verified)
    geometry = GeometryBlob()
    payload = loader.load_mod(context=context, geometry=geometry, texture_source=lambda *_: "/registered",
                              hydrate_saved_textures=True)
    assert not payload.get("error"), payload
    return context, payload, geometry
