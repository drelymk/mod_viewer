"""Profile-driven material export and Asset registration."""

import hashlib
from types import SimpleNamespace

from app.assets import portrait
from app.assets.game_extract.archive_assets import _portrait
from app.assets.loader.models import make_texture
from app.assets.material_evidence import material_id


def test_skin_requires_unique_section_native_mask_and_original_geometry():
    profile = dict(skin="Parent", skinMask="Mask")
    native = dict(parent="Parent", package="Material", textures={"Mask": dict(package="Map")})
    digest = material_id(native)
    row = dict(object="Object", first_index=0, index_count=3, material=digest, geometry_hash="mesh",
               vertex_sha256=hashlib.sha256(b"v").hexdigest(), index_sha256=hashlib.sha256(b"i").hexdigest())
    document = dict(game="game", materials={digest: native}, components=[row])
    key = "Object", 0, 3
    section = portrait.skin_sections(document, "game", profile)[key]
    unreal = dict(material="Material", textures={"Mask": "Map"})
    assert portrait.skin_matches(section, unreal, "mesh", b"v", b"i")
    assert not portrait.skin_matches(section, unreal, "mesh", b"changed", b"i")
    assert not portrait.skin_matches(section, dict(unreal, textures={}), "mesh", b"v", b"i")
    assert not portrait.skin_sections(document, "other", profile)
    assert not portrait.skin_sections(document, "game", dict(profile, skin="Other"))[key]
    document["components"].append(row)
    assert not portrait.skin_sections(document, "game", profile)[key]


def test_portrait_maps_require_exact_paint_and_role(tmp_path):
    profile = dict(face="Folder/Parent", shadow="Distance", highlight="Strength", expression="Mask")
    calls = []

    def read(package, reference):
        calls.append((package, reference))
        return dict(format="PF_BC7", srgb=package == "Wrong", width=4, height=4, data=bytes(16))

    state = SimpleNamespace(portrait=profile, texture=read, texture_warnings=[])
    facts = dict(native=dict(parent="Folder/Parent"), effective=dict(floats={"strength": 0.6}),
                 params={"DISTANCE": "Field", "Mask": "Wrong"}, references={"DISTANCE": (2, "Map")})
    data = _portrait(state, facts, tmp_path, "paint.dds")
    assert calls == [("Field", (2, "Map")), ("Wrong", None)]
    assert set(data["maps"]) == {"shadow"} and len(state.texture_warnings) == 1
    root = str(tmp_path)
    paint = tmp_path / "paint.dds"
    paint.touch()
    part = SimpleNamespace(portrait=data, uvs=b"uv", metadata_path="Metadata.json",
                           textures={"diffuse": make_texture(root, str(paint), "diffuse")})
    entry = dict(tex_key=part.textures["diffuse"].key, normal_map_key=None, light_map_key=None)
    spec = SimpleNamespace(portrait=tuple(profile.items()))
    textures = {}
    portrait.register(spec, part, entry, root, textures, None, make_texture)
    proof = entry.pop("material_features")
    assert proof["portrait"]["highlight"] == 0.6
    key = proof["textures"]["face_sdf"]
    assert key.startswith("light_map::") and key in textures
    data["paint"] = "other.dds"
    portrait.register(spec, part, entry, root, textures, None, make_texture)
    assert "material_features" not in entry
    data["paint"] = "paint.dds"
    data["maps"] = {"expression": data["maps"]["shadow"]}
    textures.clear()
    portrait.register(spec, part, entry, root, textures, None, make_texture)
    assert not textures and "material_features" not in entry


def test_staged_portrait_requires_switch_and_matching_diffuse(tmp_path):
    import hashlib
    import json

    from app.assets.game_extract import component_textures as ct, unity_dds

    profile = dict(iris="Parent", shadow="Mask", eyeSwitch="UseShadow", glint="Highlight",
                   glintSwitch="UseHighlight", glintPower="Intensity")
    native = dict(parent="Parent", switches={"UseShadow": True, "UseHighlight": False}, floats={"Intensity": 0.4})
    facts = dict(native=native, params={"Color": "paint", "Mask": "field", "Highlight": "spot"})
    paint = unity_dds.wrap(4, 4, 99, bytes(16))
    field = unity_dds.wrap(4, 4, 87, bytes([1, 2, 3, 4]) * 16)
    sources = {"paint": paint, "field": field}
    item = ct.portrait_inputs(profile, facts, "Color", lambda key: (key, sources[key]))
    folder = tmp_path / "Object"
    folder.mkdir()
    metadata = folder / "Metadata.json"
    row = ["TextureSlot00", ".dds", "abcdef01", "paint.dds", "Diffuse"]
    metadata.write_text(json.dumps(dict(components=[dict(texture_hashes=[[row]])])))
    output = tmp_path / "stage"

    def stage():
        return ct.stage(tmp_path, [dict(object="Object", component_ordinal=0)],
                        {metadata: hashlib.sha256(metadata.read_bytes()).hexdigest()}, {0: {"portrait": item}}, output)

    (folder / "paint.dds").write_bytes(paint[:-1] + b"x")
    assert not stage()
    (folder / "paint.dds").write_bytes(paint)
    assert len(stage()) == 2
    staged = output / ct.ASSET_FILES / "Object"
    descriptor = json.loads((staged / "Metadata.json").read_bytes())["components"][0]["portrait"]
    assert set(descriptor["maps"]) == {"shadow"}
    assert unity_dds.top_mip((staged / descriptor["maps"]["shadow"]).read_bytes()) == bytes([3, 2, 1, 4]) * 16
    native["switches"]["UseShadow"] = False
    item = ct.portrait_inputs(profile, facts, "Color", lambda key: (key, sources[key]))
    metadata.write_bytes((staged / "Metadata.json").read_bytes())
    assert stage() == ["Object/Metadata.json"]
    assert "portrait" not in json.loads((staged / "Metadata.json").read_bytes())["components"][0]


def test_atlas_material_requires_renderer_properties_and_matching_paint(tmp_path):
    from app.assets.game_extract import unity_dds
    from app.assets.material_evidence import Resolver

    resolver = Resolver()
    path = tmp_path / "atlas.dds"
    path.write_bytes(unity_dds.wrap(4, 4, 98, bytes(16)))
    profile = dict(atlas="Color", eyePalette="Palette", faceSwitch="Point", depthPass="Pre", lightTexture="Light")
    facts = dict(floats={"Point": 1, "Pre": 1}, textures={"Light": None})
    expected = {"Color": resolver._image(path, None)}

    def resolve():
        entry = dict(tex_key="paint")
        resolver._atlas(entry, profile, {"paint": path}, None, dict(material="id"), facts, expected, False)
        return entry.get("material_kind_evidence", {}).get("kind")

    assert resolve() == "face"
    facts["textures"]["Palette"] = None
    assert resolve() is None
    facts["textures"]["Palette"] = {"width": 16}
    expected["Palette"] = (16, 16, 4, "a" * 64)
    assert resolve() == "eye"
    expected["Color"] = (4, 4, 25, "b" * 64)
    assert resolve() is None
