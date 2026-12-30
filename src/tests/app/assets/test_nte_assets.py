import hashlib
import json
import struct
import threading

import pytest

from app.assets.game_extract import archive_assets, materials, nte_assets

PLAYER = nte_assets.PLAYER_ROOT
CHARACTER = f"{PLAYER}/synthetic_char"
MESH = f"{CHARACTER}/synthetic_skin"
OPAQUE = "EBlendMode::BLEND_Opaque"
MASKED = "EBlendMode::BLEND_Masked"
TRANSLUCENT = "EBlendMode::BLEND_Translucent"


def _name(package):
    return hashlib.sha256(package.encode("utf-8")).hexdigest()[:12]


def _block(a0, a1, index, texels=16):
    """One BC3 alpha block whose texels all use one 3-bit *index*."""
    bits = sum(index << (3 * texel) for texel in range(texels))
    return bytes([a0, a1]) + bits.to_bytes(6, "little") + bytes(8)


@pytest.mark.parametrize("a0, a1, index, expected", [
    (200, 0, 0, 200),
    (200, 0, 1, 0),
    (200, 0, 2, (6 * 200 + 3) // 7),
    (200, 0, 7, (200 + 3) // 7),
    (100, 200, 1, 200),
    (100, 200, 4, (2 * 100 + 3 * 200 + 2) // 5),
    (100, 200, 5, (100 + 4 * 200 + 2) // 5),
    (100, 200, 6, 0),
    (0, 0, 7, 255),
    (0, 0, 6, 0),
])
def test_bc3_alpha_block_decodes_both_palette_modes(a0, a1, index, expected):
    assert archive_assets.alpha_block(_block(a0, a1, index)) == [expected] * 16


def test_bc3_reaches_checks_every_block_against_the_threshold():
    data = _block(0, 0, 0) + _block(200, 0, 0)

    assert archive_assets.bc3_reaches(data, 85) is True
    assert archive_assets.bc3_reaches(data, 201) is False
    assert archive_assets.bc3_reaches(_block(0, 0, 0), 1) is False
    with pytest.raises(ValueError):
        archive_assets.bc3_reaches(data[:-1], 1)


def _clear_texture():
    return {"format": "PF_DXT5", "data": _block(0, 0, 0)}


@pytest.mark.parametrize("blend, clip, texture, reason", [
    ("BLEND_Opaque", 0.3333, None, None),
    ("BLEND_Masked", 0.3333, None, None),
    ("BLEND_Masked", 0.3333, {"format": "PF_BC7", "data": bytes(16)}, None),
    ("BLEND_Masked", 0.3333, {"format": "PF_DXT5", "data": _block(255, 0, 0)}, None),
    ("BLEND_Masked", 0.3333, _clear_texture(), "clips every texel"),
    ("BLEND_Translucent", 0.3333, None, None),
    ("BLEND_TranslucentGreyTransmittance", 0.3333, _clear_texture(), None),
    ("BLEND_Additive", 0.3333, None, None),
])
def test_section_exclusion_uses_only_the_masked_alpha_evidence(blend, clip, texture, reason):
    result = archive_assets.skip_reason(blend, clip, texture)

    if reason is None:
        assert result is None
    else:
        assert reason in result


@pytest.mark.parametrize("blend, mode", [
    ("BLEND_Opaque", "opaque"), ("BLEND_Masked", "masked"), ("BLEND_Translucent", "translucent"),
    ("BLEND_TranslucentGreyTransmittance", "translucent"), ("BLEND_Additive", "translucent"),
])
def test_blend_mode_names_the_viewer_blend(blend, mode):
    assert materials.blend_mode(blend) == mode


class FakeClient:
    """Serves synthetic export rows, textures and searches; no game files are read."""

    def __init__(self, work, rows, textures, searches, folders=None):
        self.work = work
        self.rows, self.textures, self.searches, self._folders = rows, textures, searches, dict(folders or {})

    def folders(self, folder):
        return list(self._folders.get(folder, []))

    def search(self, query, kind, under, *, recursive=True):
        # Like the helper: paths compare case-insensitively and every query term must occur in the package path.
        packages = [path for key, paths in self.searches.items() if key.casefold() == under.casefold() for path in paths]
        return [path for path in packages if all(term.casefold() in path.casefold() for term in query.split())]

    def export(self, kind, package, destination, format=None):
        destination.mkdir(parents=True, exist_ok=True)
        if kind == "mesh":
            file = destination / f"{_name(package)}.ueformat"
            file.write_bytes(b"mesh")
        else:
            file = destination / f"{_name(package)}.json"
            file.write_text(json.dumps(self.rows[package]), encoding="utf-8")
        return [file]

    def texture(self, package, destination, tier="base"):
        data, info = self.textures[package]
        destination.mkdir(parents=True, exist_ok=True)
        file = destination / f"{_name(package)}.tex"
        file.write_bytes(data)
        return file, dict(info)

    def close(self):
        pass


def _object(package):
    return package + "." + package.rsplit("/", 1)[-1]


def _material(blend, texture=None, opacity=None):
    overrides = {"BlendMode": blend}
    parameters = []
    if texture:
        parameters.append({"ParameterInfo": {"Name": "BaseColor"}, "ParameterValue": {"ObjectPath": _object(texture)}})
    scalars = [] if opacity is None else [{"ParameterInfo": {"Name": "Opacity"}, "ParameterValue": opacity}]
    return [{"Type": "MaterialInstanceConstant", "Properties": {
        "BasePropertyOverrides": overrides, "TextureParameterValues": parameters, "ScalarParameterValues": scalars}}]


def _mesh():
    positions = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (1.0, 1.0, 0.0), (2.0, 0.0, 0.0), (2.0, 1.0, 0.0)]
    weights = [[(0, 255)], [(0, 128), (1, 127)], [(1, 255)], [(2, 255)], [(2, 200), (0, 55)], [(3, 255)]]
    return {
        "name": "synthetic_skin", "package": MESH, "bones": [],
        "positions": positions,
        "indices": [0, 1, 2, 1, 3, 2, 3, 4, 5, 0, 5, 4],
        "uv": [[(float(i), 0.0) for i in range(6)]],
        "sections": [(0, 6), (6, 3), (9, 3)],
        "weights": weights,
        "morphs": {},
        "normals": [(0.0, 0.0, 1.0)] * 6,
    }


def _rows():
    materials = [f"{CHARACTER}/mat_a", f"{CHARACTER}/mat_b", f"{CHARACTER}/mat_c"]
    shared = f"{CHARACTER}/tex_shared"
    skeletal = {"Type": "SkeletalMesh",
                "SkeletalMaterials": [{"Material": {"ObjectPath": _object(path)}} for path in materials],
                "LODModels": [{"Sections": [
                    {"BaseIndex": 0, "MaterialIndex": 0, "NumTriangles": 2},
                    {"BaseIndex": 6, "MaterialIndex": 1, "NumTriangles": 1},
                    {"BaseIndex": 9, "MaterialIndex": 2, "NumTriangles": 1}]}]}
    return {
        MESH: [skeletal],
        materials[0]: _material(OPAQUE, shared),
        materials[1]: _material(OPAQUE, shared),
        materials[2]: _material(TRANSLUCENT, shared, opacity=0.5),
    }, materials, shared


def _build(tmp_path, monkeypatch):
    rows, materials, shared = _rows()
    mesh = _mesh()
    files = {_name(MESH) + ".ueformat": mesh}
    monkeypatch.setattr(archive_assets, "read_mesh", lambda file, normals=False: files[file.name])
    texture = bytes(range(8))
    client = FakeClient(tmp_path / "work", rows,
                        {shared: (texture, dict(format="PF_DXT1", width=4, height=4, srgb=False))},
                        {f"{PLAYER}/synthetic_char": [MESH]})
    payload = tmp_path / "asset"
    report = nte_assets.build_asset(client, "synthetic_char", payload, threading.Event())
    return report, payload, materials, shared, texture


def test_static_hair_coverage_before_culling_and_on_existing_exports(tmp_path, monkeypatch):
    from app.assets import opacity
    from core.games.registry import extraction_profile

    master = extraction_profile("nte").asset.solid_mask_master
    variant = f"{CHARACTER}/Variant"
    other = f"{CHARACTER}/{master.rsplit('/', 1)[-1]}"
    rows, slots, shared = _rows()
    for package in (master, other):
        rows[package] = [dict(Type="Material", Properties=dict(BlendMode=MASKED))]
    rows[variant] = _material(MASKED)
    rows[variant][0]["Properties"]["Parent"] = dict(ObjectPath=_object(master))
    for i, slot in enumerate(slots):
        rows[slot] = _material(MASKED, shared)
        props = rows[slot][0]["Properties"]
        props["Parent"] = dict(ObjectPath=_object(variant if i < 2 else other))
        if i == 0:
            props["ScalarParameterValues"] = [dict(ParameterInfo=dict(Name="HairOpacity"), ParameterValue=1)]
    client = FakeClient(tmp_path / "work", rows,
                        {shared: (bytes(16), dict(format="PF_DXT5", width=4, height=4, srgb=True))},
                        {CHARACTER: [MESH]})
    monkeypatch.setattr(archive_assets, "read_mesh", lambda file, normals=False: _mesh())
    payload = tmp_path / "asset"
    report = nte_assets.build_asset(client, "synthetic_char", payload, threading.Event())
    assert [row["material"] for row in report["skipped_sections"]] == [slots[2]]
    value = json.loads((payload / "Materials.json").read_text(encoding="utf-8"))
    assert all(row["blend"] == "BLEND_Masked" for row in value["materials"].values())
    parts = next(iter(value["objects"].values()))
    assert [row["blend_mode"] for row in parts] == ["opaque", "opaque"]
    assert all("alpha_cutoff" not in row for row in parts)

    # Earlier exports already carry coverage_resolved even with the incorrect cutoff.
    for row in parts:
        row.update(blend_mode="masked", alpha_cutoff=0.3333)
    assert value["coverage_resolved"] is True
    repaired = opacity.read_blends(str(payload), "", value)
    assert list(repaired.values()) == [opacity.Component(blend_mode="opaque")] * 2
    assert all(row["alpha_cutoff"] == 0.3333 for row in parts)
    value["components"].append(value["components"][0])
    first, second = opacity.read_blends(str(payload), "", value).values()
    assert first.alpha_cutoff == 0.3333 and second.blend_mode == "opaque"
    del value["unreal"]["packages"][master]
    assert all(row.alpha_cutoff == 0.3333 for row in opacity.read_blends(str(payload), "", value).values())


def test_build_asset_writes_proven_components_with_shared_texture(tmp_path, monkeypatch):
    report, payload, materials, shared, texture = _build(tmp_path, monkeypatch)
    vb0 = hashlib.sha256(MESH.encode("utf-8")).hexdigest()[:8]
    folder = payload / vb0
    digest = hashlib.sha256(texture).hexdigest()[:8]

    assert report["components"] == 3 and report["skipped_sections"] == []
    assert json.loads((payload / "extraction_report.json").read_text(encoding="utf-8"))["components"] == 3

    metadata = json.loads((folder / "Metadata.json").read_text(encoding="utf-8"))
    assert metadata["vb0_hash"] == vb0 and metadata["source"] == {
        "game": "nte", "character": "synthetic_char", "mesh": MESH}
    first, second, third = metadata["components"]
    assert [component["unreal"] for component in metadata["components"]] == [
        {"material": material, "textures": {"BaseColor": shared}} for material in materials]
    # Translucent sections are drawn; their blend mode and the material's own opacity go to Materials.json.
    assert all("blend_mode" not in item and "opacity" not in item for item in (first, second, third))
    sidecar = json.loads((payload / "Materials.json").read_text(encoding="utf-8"))
    assert not (payload / "Opacity.json").exists()
    assert sidecar["format"] == "mod-viewer-materials" and sidecar["version"] == 2 and sidecar["game"] == "nte"
    assert report["material_components"] == 3 and not report["unread_materials"]
    assert [row["first_index"] for row in sidecar["components"]] == [0, 6, 9]
    native = [sidecar["materials"][row["material"]] for row in sidecar["components"]]
    assert [item["package"] for item in native] == materials
    assert native[2]["floats"] == {"Opacity": 0.5}
    assert native[2]["textures"]["BaseColor"]["package"] == shared
    assert sidecar["objects"] == {vb0: [
        {"index_offset": 0, "index_count": 6, "blend_mode": "opaque", "material": "mat_a"},
        {"index_offset": 6, "index_count": 3, "blend_mode": "opaque", "material": "mat_b"},
        {"index_offset": 9, "index_count": 3, "blend_mode": "translucent", "opacity": 0.5, "material": "mat_c"}]}
    assert (first["index_offset"], first["index_count"], first["vertex_count"]) == (0, 6, 4)
    assert (second["index_offset"], second["index_count"], second["vertex_count"]) == (6, 3, 3)
    assert first["component_name"].startswith(f"Object_{vb0} Component001 ")
    texture_name = f"Components-0-1-2 t={digest}.dds"
    assert first["texture_hashes"] == second["texture_hashes"] == third["texture_hashes"] == [[["TextureSlot00", ".dds", digest, texture_name, "Diffuse"]]]
    assert (folder / texture_name).is_file()
    assert sorted(path.name for path in folder.glob("*.dds")) == [texture_name]

    fmt = (folder / "Component 0.fmt").read_text(encoding="utf-8")
    # The stride keeps four texture coordinate slots, but only the mesh's one channel is declared:
    # rig extraction proves every declared channel against the game mesh.
    assert fmt.startswith("stride: 68\n") and fmt.count("element[") == 8
    assert "SemanticName: TEXCOORD\n  SemanticIndex: 0" in fmt and "SemanticIndex: 1\n  Format: R32G32_FLOAT" not in fmt
    first_vb = (folder / "Component 0.vb").read_bytes()
    assert len(first_vb) == 4 * 68
    assert struct.unpack("<6I", (folder / "Component 0.ib").read_bytes()[:24]) == (0, 1, 2, 1, 3, 2)
    vertex = first_vb[68:136]
    assert struct.unpack("<3f", vertex[:12]) == (1.0, 0.0, 0.0)
    assert vertex[12:16] == bytes([127, 0, 0, 127])
    assert vertex[16:20] == bytes([0, 0, 127, 0])
    assert vertex[20:28] == bytes([128, 127, 0, 0, 0, 1, 0, 0])
    assert struct.unpack("<2f", vertex[36:44]) == (1.0, 0.0)

    second_vb = (folder / "Component 1.vb").read_bytes()
    assert (folder / "Component 1.ib").read_bytes() == struct.pack("<3I", 0, 1, 2)
    assert second_vb[68 + 20:68 + 28] == bytes([200, 55, 0, 0, 1, 0, 0, 0])


@pytest.mark.parametrize("compression,fmt,srgb,accepted", [
    ("TextureCompressionSettings::TC_Normalmap", "PF_BC5", False, True),
    ("TC_Masks", "PF_BC5", False, False),
    ("TC_Normalmap", "PF_BC5", True, False),
    ("TC_Normalmap", "PF_BC7", False, False),
])
def test_character_normal_requires_linear_bc5_and_compression_evidence(tmp_path, monkeypatch, compression, fmt, srgb, accepted):
    rows, slots, shared = _rows()
    normal = CHARACTER + "/Detail"
    rows[normal] = [dict(Type="Texture2D", Name="Detail", Properties=dict(CompressionSettings=compression))]
    for material in slots[:2]:
        rows[material][0]["Properties"]["TextureParameterValues"].append(
            dict(ParameterInfo=dict(Name=nte_assets.NORMAL_PARAMETER), ParameterValue=dict(ObjectPath=_object(normal))))
    monkeypatch.setattr(archive_assets, "read_mesh", lambda *args, **kwargs: _mesh())
    textures = {shared: (bytes(8), dict(format="PF_DXT1", width=4, height=4, srgb=True)),
                normal: (bytes(range(16)), dict(format=fmt, width=4, height=4, srgb=srgb))}
    client = FakeClient(tmp_path / "work", rows, textures, {f"{PLAYER}/synthetic_char": [MESH]})
    payload = tmp_path / "asset"
    report = nte_assets.build_asset(client, "synthetic_char", payload, threading.Event())
    meta, = payload.glob("*/Metadata.json")
    parts = json.loads(meta.read_bytes())["components"]
    bindings = [part["texture_hashes"][0] for part in parts]
    assert all(row[0][-1] == "Diffuse" for row in bindings)
    assert len(bindings[2]) == 1 and bindings[0] == bindings[1]
    if accepted:
        _, _, _, name, role = bindings[0][1]
        assert role == "NormalMap" and name.startswith("Components-0-1 ")
        assert (meta.parent / name).read_bytes()[148:] == bytes(range(16))
        assert not report["texture_warnings"]
    else:
        assert len(bindings[0]) == 1 and report["texture_warnings"][0]["texture"] == normal


def test_asset_shader_hints_round_trip_without_changing_native_bindings(tmp_path, monkeypatch):
    from app.assets.loader.component_metadata import unreal_references
    from app.assets.shader_evidence import linked

    rows, slots, shared = _rows()
    master = CHARACTER + "/Master"
    mask = (1 << 40) | (1 << 10)
    info = dict(Name=nte_assets.NORMAL_PARAMETER, Association="GlobalParameter", Index=-1)
    data = {"PropertyConnectedMask": mask, "RuntimeEntries[3]": {"ParameterInfoSet": [info]},
            "TextureValues": [{"AssetPathName": "/Game/Common/Default.Default"}]}
    rows[master] = [dict(Type="Material", CachedExpressionData=data)]
    for slot in slots:
        rows[slot][0]["Properties"]["Parent"] = {"ObjectPath": _object(master)}
    rows[slots[1]][0]["Properties"]["TextureParameterValues"].append(dict(ParameterInfo=info, ParameterValue=None))
    rows[slots[2]][0]["CachedExpressionData"] = {"PropertyConnectedMask": 32}
    monkeypatch.setattr(archive_assets, "read_mesh", lambda *args, **kwargs: _mesh())
    textures = {shared: (bytes(8), dict(format="PF_DXT1", width=4, height=4, srgb=True))}
    client = FakeClient(tmp_path / "work", rows, textures, {CHARACTER: [MESH]})
    payload = tmp_path / "asset"
    nte_assets.build_asset(client, "synthetic_char", payload, threading.Event())
    components = json.loads(next(payload.glob("*/Metadata.json")).read_bytes())["components"]
    first, cleared, local = map(unreal_references, components)
    assert first["textures"] == {"BaseColor": shared}
    assert linked(first, {}) == dict(chain=[slots[0], master], mask=mask, defaults={"normal_map": "Client/Content/Common/Default"})
    assert linked(first, {master.casefold(): master}) is None
    assert linked(first, {slots[0].casefold(): slots[0]}) is None
    assert cleared["shader"]["defaults"] == {}
    assert local["shader"]["mask"] == 32


def test_build_asset_skips_sections_with_empty_material_slots(tmp_path, monkeypatch):
    rows, _materials, shared = _rows()
    rows[MESH][0]["SkeletalMaterials"][1] = {"Material": None}
    mesh = _mesh()
    monkeypatch.setattr(archive_assets, "read_mesh", lambda file, normals=False: mesh)
    client = FakeClient(tmp_path / "work", rows,
                        {shared: (bytes(range(8)), dict(format="PF_DXT1", width=4, height=4, srgb=False))},
                        {f"{PLAYER}/synthetic_char": [MESH]})
    report = nte_assets.build_asset(client, "synthetic_char", tmp_path / "asset", threading.Event())

    assert report["components"] == 2
    assert [(item["material"], "empty" in item["reason"]) for item in report["skipped_sections"]] == [(None, True)]

    for slot in rows[MESH][0]["SkeletalMaterials"]:
        slot["Material"] = None
    with pytest.raises(ValueError, match="has no materials"):
        nte_assets.build_asset(client, "synthetic_char", tmp_path / "empty", threading.Event())


def test_material_parameters_belong_to_one_export(tmp_path):
    package, texture = f"{CHARACTER}/Child", f"{CHARACTER}/Diffuse"
    other = _material(OPAQUE, f"{CHARACTER}/Other", 1)[0]
    other["Type"] = "OtherExport"
    rows = _material(TRANSLUCENT, texture, 0.4) + [other]
    reader = materials.MaterialReader(lambda package, folder: rows, tmp_path, "Opacity")
    facts = reader.facts(package)
    assert facts["opacity"] == 0.4
    assert facts["params"]["BaseColor"] == facts["native"]["textures"]["BaseColor"]["package"] == texture
    other["Type"] = "MaterialInstanceConstant"
    with pytest.raises(ValueError, match="unique material"):
        materials.MaterialReader(lambda package, folder: rows, tmp_path, "Opacity").facts(package)


@pytest.mark.parametrize("override, expected", [
    ({}, 0.6),
    ({"OpacityMaskClipValue": 0.0}, 0.0),
    ({"OpacityMaskClipValue": 0.2, "bOverride_OpacityMaskClipValue": False}, 0.6),
])
def test_masked_cutoff_follows_enabled_overrides(tmp_path, override, expected):
    child, parent = f"{CHARACTER}/Child", f"{CHARACTER}/Parent"
    rows = {child: _material(MASKED), parent: [dict(Type="Material", Properties=dict(OpacityMaskClipValue=0.6))]}
    props = rows[child][0]["Properties"]
    props["Parent"] = dict(ObjectPath=_object(parent))
    props["BasePropertyOverrides"].update(override)
    facts = materials.MaterialReader(lambda package, folder: rows[package], tmp_path, None).facts(child)
    assert facts["clip"] == facts["native"]["clip"] == expected


def test_build_asset_writes_one_texture_per_object_and_names_by_components(tmp_path, monkeypatch):
    rows, materials, shared = _rows()
    rows[materials[2]] = _material(MASKED, shared)
    rows[materials[2]][0]["Properties"]["BasePropertyOverrides"]["OpacityMaskClipValue"] = 0.6
    mesh = _mesh()
    monkeypatch.setattr(archive_assets, "read_mesh", lambda file, normals=False: mesh)
    client = FakeClient(tmp_path / "work", rows, {shared: (bytes(8), dict(format="PF_DXT1", width=4, height=4, srgb=False))},
                        {f"{PLAYER}/synthetic_char": [MESH]})

    report = nte_assets.build_asset(client, "synthetic_char", tmp_path / "asset", threading.Event())

    assert report["components"] == 3
    folder = tmp_path / "asset" / hashlib.sha256(MESH.encode("utf-8")).hexdigest()[:8]
    from app.assets import opacity
    assert opacity.read(str(tmp_path), "asset")[folder.name, 9, 3].alpha_cutoff == 0.6
    names = sorted(path.name for path in folder.glob("*.dds"))
    assert len(names) == 1 and names[0].startswith("Components-0-1-2 t=")


def test_oversized_native_materials_keep_the_drawn_sections_and_blends(tmp_path, monkeypatch):
    monkeypatch.setattr(archive_assets.opacity_sidecar, "MAX_BYTES", 1024)
    report, payload, *_ = _build(tmp_path, monkeypatch)
    document = json.loads((payload / "Materials.json").read_text())
    assert document["materials"] == {} and document["components"] == []
    assert report["material_components"] == 0 and len(report["unread_materials"]) == 3
    entries, = document["objects"].values()
    assert len(entries) == 3 and entries[-1]["opacity"] == 0.5


@pytest.mark.parametrize("opacity", [1.5, -0.1, True, "0.5"])
def test_build_asset_records_no_opacity_outside_the_unit_range(tmp_path, monkeypatch, opacity):
    rows, materials, shared = _rows()
    rows[materials[2]] = _material(TRANSLUCENT, shared, opacity=opacity)
    mesh = _mesh()
    monkeypatch.setattr(archive_assets, "read_mesh", lambda file, normals=False: mesh)
    client = FakeClient(tmp_path / "work", rows, {shared: (bytes(8), dict(format="PF_DXT1", width=4, height=4, srgb=False))},
                        {f"{PLAYER}/synthetic_char": [MESH]})

    nte_assets.build_asset(client, "synthetic_char", tmp_path / "asset", threading.Event())

    vb0 = hashlib.sha256(MESH.encode("utf-8")).hexdigest()[:8]
    document = json.loads((tmp_path / "asset" / "Materials.json").read_text(encoding="utf-8"))
    third = document["objects"][vb0][2]
    if type(opacity) in (float, int):
        key = document["components"][2]["material"]
        assert document["materials"][key]["floats"]["Opacity"] == opacity
    else:
        assert len(document["components"]) == 2
    assert third["blend_mode"] == "translucent" and "opacity" not in third


def test_asset_and_parent_only_mod_share_extracted_resources(tmp_path, monkeypatch):
    from app.assets.game_extract import package_preview
    from app.assets.game_extract.package_original import Original
    from app.mods.package_modules import extraction_source
    from app.mods.package_modules.models import PackageContainer, PackageSet

    rows, slots, shared = _rows()
    parent, other = CHARACTER + "/parent", CHARACTER + "/other"
    rows[slots[0]] = _material(OPAQUE)
    rows[slots[0]][0]["Properties"]["Parent"] = {"ObjectPath": _object(parent)}
    rows[parent] = _material(OPAQUE, shared)
    rows[slots[1]] = _material(OPAQUE, other)
    monkeypatch.setattr(archive_assets, "read_mesh", lambda *args, **kwargs: _mesh())
    textures = {path: (bytes([i]) * 8, dict(format="PF_DXT1", width=4, height=4, srgb=False))
                for i, path in enumerate((shared, other))}
    client = FakeClient(tmp_path / "work", rows, textures, {CHARACTER: [MESH]})
    payload = tmp_path / "asset"
    cancel = threading.Event()
    nte_assets.build_asset(client, "synthetic_char", payload, cancel)
    metadata = next(payload.glob("*/Metadata.json"))
    section = json.loads(metadata.read_text(encoding="utf-8"))["components"][0]["unreal_section"]
    assert section["slot"] == section["first_index"] == 0
    assert section["resources"]["diffuse"]["package"] == shared
    relative = metadata.relative_to(tmp_path).as_posix()
    record = {"path": payload.name, "geometry": [{"hash": metadata.parent.name, "metadata": relative}]}
    catalog = {"assets": [record]}
    monkeypatch.setattr(extraction_source, "_asset_folders", lambda _: [(str(tmp_path), catalog)])
    monkeypatch.setattr(extraction_source.asset_index, "load_index", lambda *_: catalog)
    indexed = PackageSet((PackageContainer("bundle", None, None, True, (parent,)),), ())
    plan = extraction_source.ExtractionSourceLink().link(indexed, "nte")
    original = Original(plan.characters[0].asset, "nte", cancel)
    first, second, third = original.parts[MESH]
    assert first.textures["diffuse"] == third.textures["diffuse"] != second.textures["diffuse"]
    assert original.snapshot["packages"][slots[0]]["Properties"]["TextureParameterValues"] == []
    replacement = _material(OPAQUE, other)
    mod = FakeClient(tmp_path / "preview", {parent: replacement}, {}, {})

    def preview():
        state = nte_assets.preview_state(mod, "synthetic_char", cancel)
        return package_preview._geometry(state, plan, [], original, [])[4]

    bindings = preview()
    assert {original.textures[key]: len(keys) for key, keys in bindings.items()} == {
        second.textures["diffuse"].path: 2, third.textures["diffuse"].path: 1}
    replacement[0]["Properties"]["TextureParameterValues"][0]["ParameterValue"] = None
    assert sum(map(len, preview().values())) == 2


def test_build_asset_rejects_unsafe_character_ids(tmp_path):
    with pytest.raises(ValueError):
        nte_assets.build_asset(FakeClient(tmp_path, {}, {}, {}), "../escape", tmp_path / "asset", threading.Event())


def test_list_characters_across_player_roots(tmp_path):
    other = nte_assets.PLAYER_ROOTS[1]
    client = FakeClient(tmp_path, {}, {}, {
        f"{PLAYER}/b_char": [f"{PLAYER}/b_char/b_skin", f"{PLAYER}/b_char/b_prop"],
        f"{PLAYER}/a_char": [f"{PLAYER}/a_char/z_skin", f"{PLAYER}/a_char/a_skin"],
        f"{PLAYER}/c_outfit": [f"{PLAYER}/c_outfit/player_c_outfit"],
        f"{PLAYER}/empty": [],
        # An outfit whose folder in the first root holds only animations; its meshes are in the second root.
        f"{other}/d_outfit": [f"{other}/d_outfit/d_outfit_skin"],
        f"{PLAYER}/twice": [f"{PLAYER}/twice/twice_skin"],
        f"{other}/Twice": [f"{other}/Twice/twice_skin"],
    }, folders={PLAYER: ["b_char", "empty", "c_outfit", "a_char", "d_outfit", "twice"], other: ["d_outfit", "Twice"]})

    # skin meshes win over props; a folder without one offers its every mesh; a name in both roots is ambiguous.
    assert nte_assets.list_characters(client, threading.Event()) == [
        {"id": "a_char", "meshes": [f"{PLAYER}/a_char/a_skin", f"{PLAYER}/a_char/z_skin"]},
        {"id": "b_char", "meshes": [f"{PLAYER}/b_char/b_skin"]},
        {"id": "c_outfit", "meshes": [f"{PLAYER}/c_outfit/player_c_outfit"]},
        {"id": "d_outfit", "meshes": [f"{other}/d_outfit/d_outfit_skin"]},
    ]
    with pytest.raises(ValueError, match="more than one game folder"):
        nte_assets.build_asset(client, "twice", tmp_path / "asset", threading.Event())


@pytest.mark.parametrize("disabled", [False, True])
def test_extracted_packages_drive_offline_replacements(tmp_path, monkeypatch, disabled):
    from app.assets.game_extract import package_preview
    from app.assets.game_extract.package_original import Original, PreviewTexture
    from app.mods.package_modules import extraction_source
    from app.mods.package_modules.models import PackageContainer, PackageSet

    _, payload, material_paths, shared, _ = _build(tmp_path, monkeypatch)
    metadata = next(payload.glob("*/Metadata.json"))
    relative = metadata.relative_to(tmp_path).as_posix()
    record = {"path": payload.name, "geometry": [{"hash": metadata.parent.name, "metadata": relative}]}
    catalog = {"assets": [record]}
    monkeypatch.setattr(extraction_source, "_asset_folders", lambda _: [(str(tmp_path), catalog)])
    monkeypatch.setattr(extraction_source.asset_index, "load_index", lambda *_: catalog)
    other = "Client/Content/Another/tex_shared"
    override = "Client/Content/Alternate/tex"
    rows, _, _ = _rows()
    rows[material_paths[0]] = _material(TRANSLUCENT, override, opacity=0.4)
    cancel = threading.Event()

    imports = [material_paths[1], material_paths[0], None]

    class Client(FakeClient):
        def preview_mesh(self, package, *, limits, materials):
            assert package == MESH and set(material_paths) <= set(materials)
            return dict(_mesh(), material_imports=[name if name in materials else None for name in imports])

    def load(packages):
        container = PackageContainer("bundle", None, None, not disabled, packages)
        indexed = PackageSet((container,), ())
        plan = extraction_source.ExtractionSourceLink().link(indexed, "nte")
        linked = plan.characters[0].asset
        assert linked
        original = Original(linked, "nte", cancel)
        state = nte_assets.preview_state(Client(tmp_path / "preview", rows, {}, {}), "synthetic_char", cancel)
        _, entries, _, _, textures = package_preview._geometry(
            state, plan, [MESH] if MESH in packages else [], original, [])
        return entries, textures, original

    # The unchanged mesh can receive a texture-only mod. Same filename in another folder has no effect.
    _, textures, original = load((other, CHARACTER + "/Unrelated"))
    assert set(textures) == set(original.textures) and len(textures) == 1
    _, textures, _ = load((shared.upper(), other))
    assert list(textures) == [PreviewTexture(shared.upper())] and len(textures[PreviewTexture(shared.upper())]) == 3
    replacement = PreviewTexture(override)
    diffuse = PreviewTexture(shared)
    entries, textures, _ = load((material_paths[0], override, shared))
    assert len(textures[replacement]) == 1 and len(textures[diffuse]) == 2
    assert entries[textures[replacement][0]]["opacity"] == 0.4
    rows[material_paths[0]] = _material(MASKED, override)
    entries, textures, _ = load((material_paths[0], override, shared))
    assert entries[textures[replacement][0]]["alpha_cutoff"] == materials.DEFAULT_CLIP

    # The mod changes slot order and omits the original materials. A missing import stays unbound.
    rows[MESH][0]["SkeletalMaterials"] = [{"Material": None}] * 3
    entries, textures, _ = load((MESH, shared))
    assert len(entries) == 3 and len(textures[diffuse]) == 2

    # An empty slot named after an original material takes that material (package paths ignore case).
    slots = rows[MESH][0]["SkeletalMaterials"]
    rows[MESH][0]["SkeletalMaterials"] = [*slots[:2], {"Material": None, "MaterialSlotName": "mat_c"}]
    entries, textures, original = load((MESH, shared))
    assert len(textures[diffuse]) == 3
    assert original.materials(MESH.upper()) == original.materials(MESH) != {}
    rows[MESH][0]["SkeletalMaterials"] = slots
    # A verified import of a fully clipped material must not become an opaque untextured layer.
    report_file = payload / "extraction_report.json"
    report = json.loads(report_file.read_text(encoding="utf-8"))
    masked = CHARACTER + "/mask"
    imports[2] = masked
    skipped = dict(mesh=MESH, material=masked, reason=archive_assets.FULLY_MASKED)
    report["skipped_sections"] = [skipped]
    report_file.write_text(json.dumps(report), encoding="utf-8")
    entries, textures, _ = load((MESH, shared))
    assert len(entries) == 2 and set(entries) == set(textures[diffuse])
    assert len(load((MESH, masked))[0]) == 3
    skipped["base_color"] = override
    report_file.write_text(json.dumps(report), encoding="utf-8")
    assert len(load((MESH, override))[0]) == 3
