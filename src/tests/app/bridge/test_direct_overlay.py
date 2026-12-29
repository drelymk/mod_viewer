"""Exercise both model builders through the same profile slot and authorized package route."""

import json
import struct
import threading
from zipfile import ZipFile

import pytest

from app.assets.game_extract import nte, preview_mesh
from app.bridge.asset_preview import AssetPreview
from app.bridge.package_mod_preview import PackageModPreview
from app.mods.package_modules import direct_overlay, extraction_source
from app.runtime import server
from app.settings import game_folders
from tests.app.assets.test_nte_assets import CHARACTER, MESH, FakeClient, _mesh, _rows
from tests.support.package_mods import package_profile, write_container
from .test_package_mod_preview import _Access


def test_standalone_preview_reconstructs_bc5_normal_z():
    from app.assets.game_extract.package_preview import _preview_profile

    standalone = _preview_profile("unknown", "unreal", standalone=True).to_metadata()
    assert standalone["id"] == "unreal:bc5-normal"
    assert standalone["normal_source"] == "normal_map"
    assert standalone["normal_xy"] == ["r", "g"]
    assert _preview_profile("nte", "nte", standalone=False).to_metadata()["id"] != standalone["id"]


@pytest.mark.parametrize("color, normal", [("Basecolor", "Baked NormalMap"), ("BASECOLOR", "BaseNormal"),
                                           ("BaseColor", "NormalMap")])
def test_standalone_material_uses_authored_paths_and_export_identity(tmp_path, monkeypatch, color, normal):
    from unittest.mock import Mock

    from app.mods.package_modules.standalone import Client, StandaloneAssets

    client = Mock(spec=Client, work=tmp_path)
    state = StandaloneAssets(client, "Shape", threading.Event())
    params = {color: "Textures/One/Surface", normal: "Textures/Two/Surface",
              "Layer_BaseColor": "Other/Surface", "DetailNormal": "Other/Detail"}
    facts = dict(params=params, references={color: (2, "Tint"), normal: (3, "Relief")})
    monkeypatch.setattr(state.reader, "facts", lambda _: facts)
    base = state.diffuse("Material", facts)
    assert state.texture_key("Material", base) == ("Textures/One/Surface", (2, "Tint"))
    assert state.normal_key("Material") == ("Textures/Two/Surface", (3, "Relief"))
    params[color.lower()] = "Other/Color"
    params[normal.lower()] = "Other/Normal"
    assert state.diffuse("Material", facts) is None
    assert state.normal_key("Material") is None


def test_dense_direct_preview_within_buffer_budget():
    vertices, indices = 250_002, 1_500_003
    descriptor = dict(version=1, package=MESH, name="Mesh", level=0, vertices=vertices, channels=1,
                      indices=indices, sections=1, bones=["Root"], influences=1, morphs=[])
    data = bytes(vertices * 32 + indices * 4) + struct.pack("<iii10fHIf", 0, indices, -1, *([0.] * 10), 0, 0, 1.)
    mesh = preview_mesh.decode(MESH, descriptor, data)
    assert len(mesh["positions"]) == vertices and mesh["sections"] == [(0, indices)]


@pytest.fixture
def package(tmp_path, monkeypatch):
    folder = tmp_path / "package"
    write_container(folder, "bundle", ["HT/Content/Characters/Player/synthetic_char/synthetic_skin.uasset",
                                       "HT/Content/Characters/Player/synthetic_char/tex_shared.uasset",
                                       "HT/Content/Characters/Player/shared/material.uasset"])
    monkeypatch.setattr(extraction_source.asset_folders, "load_registry", lambda: [])
    monkeypatch.setattr(game_folders, "load_game_source", lambda *_: pytest.fail("Unexpected game access"))
    monkeypatch.setattr(extraction_source, "_listed_characters", lambda *_: set())
    mappings = tmp_path / "sample.usmap"
    mappings.write_bytes(b"\xc4\x30data")
    monkeypatch.setattr(game_folders, "load_mappings", lambda kind: str(mappings) if kind == "NTE" else None)
    monkeypatch.setattr(nte.package_view, "signature", lambda *_: {})
    monkeypatch.setattr(direct_overlay, "CACHE", direct_overlay.SceneCache())
    gate = threading.Event()
    opened = []
    rows, _, texture = _rows()
    rows[MESH][0]["Properties"] = {"Skeleton": {"ObjectPath": CHARACTER + "/Skeleton.Skeleton"}}

    class Client(FakeClient):
        def preview_mesh(self, package, *, limits, materials=()):
            if package == CHARACTER + "/Unreadable":
                raise ValueError("Invalid preview")
            assert package == MESH
            mesh = _mesh()
            mesh["bones"] = [dict(name=f"Bone{i}", parent=i - 1, translation=[0., 0., 0.],
                                  rotation=[0., 0., 0., 1.], scale=[1., 1., 1.]) for i in range(4)]
            return mesh

        def export(self, kind, *args, **kwargs):
            assert kind == "json"
            return super().export(kind, *args, **kwargs)

        def texture(self, *args):
            assert gate.wait(5)
            return super().texture(*args)

        def close(self):
            self.files = {file.suffix for file in self.work.rglob("*") if file.is_file()}

    def mount(source, containers, work, cancel):
        assert source == {"path": str(folder), "mappings": str(mappings.resolve())}
        client = Client(work, rows, {texture: (bytes(8), dict(format="PF_DXT1", width=4, height=4, srgb=True))},
                        {CHARACTER: [MESH]})
        opened.append(client)
        return client

    def forbidden(*args, **kwargs):
        pytest.fail("Conversion must not run during direct preview")

    monkeypatch.setattr(nte.package_view, "open_client", mount)
    monkeypatch.setattr(nte, "build_asset", forbidden)
    monkeypatch.setattr(nte.asset_index, "build_index", forbidden)
    monkeypatch.setattr(nte.pipeline, "verify_candidates", forbidden)
    monkeypatch.setattr(nte.pipeline, "capture", forbidden)
    monkeypatch.setattr(nte.package_view, "build", forbidden)
    access = _Access()
    preview = PackageModPreview(access, AssetPreview(access))
    try:
        with package_profile(tmp_path / "profiles", "direct_overlay"):
            yield preview, str(folder), opened, gate
    finally:
        gate.set()
        preview.clear_loaded_model()


def test_unreadable_mesh_warns_in_partial_preview(package, monkeypatch):
    from app.assets.game_extract import package_preview

    preview, folder, _, gate = package
    gate.set()
    select = package_preview._characters

    def with_unreadable(*args):
        chosen, choices, packages = select(*args)
        return chosen, choices, [*packages, CHARACTER + "/Unreadable"]

    monkeypatch.setattr(package_preview, "_characters", with_unreadable)
    payload = preview.load_if_package(folder)
    assert payload["meshes"]
    warnings = payload["metadata"]["package_mod"]["warnings"]
    assert any(w["code"] == "mesh_error" and "Unreadable" in w["message"] for w in warnings)


def test_a_replaced_asset_mesh_the_reader_cannot_list_is_reported_unreadable():
    from types import SimpleNamespace

    from app.assets.game_extract import package_preview
    from app.mods.package_modules.models import PackageContainer, PackageSet

    replaced = CHARACTER + "/Replaced_body"
    container = PackageContainer("mod_P.utoc", None, None, True, (replaced.upper(),))
    plan = SimpleNamespace(game="nte", asset_type="NTE", package_set=PackageSet((container,), ()))
    original = SimpleNamespace(parts={replaced: [object()]})
    failed = []
    with pytest.raises(ValueError, match="Could not read mesh"):
        package_preview._geometry(SimpleNamespace(cancel=threading.Event()), plan, [], original, [], failed=failed)
    assert failed == [replaced]


@pytest.mark.parametrize("has_empty_library", [False, True])
def test_direct_geometry_texture_rig_then_cached_reopen(package, has_empty_library, monkeypatch, tmp_path):
    if has_empty_library:
        monkeypatch.setattr(extraction_source, "_asset_folders", lambda _: [(str(tmp_path), {})])
    preview, folder, opened, gate = package
    payload = preview.load_if_package(folder, progressive=True)
    info = payload["metadata"]["package_mod"]
    status = info["direct"]
    assert len(payload["meshes"]) == 3 and not payload["textures"] and not status["done"]
    assert [row["id"] for row in info["characters"]] == ["synthetic_char"]
    assert info["characters"][0]["replaced_mesh"]
    assert preview.status(status["session"], status["revision"]) == {"unchanged": True}
    gate.set()
    assert preview._direct.job.finished.wait(5)
    final = preview.status(status["session"], status["revision"])
    assert any(w["code"] == "animation_error" for w in final["warnings"]) == has_empty_library
    assert final["done"] and len(final["textures"]) == 1 and len(final["bindings"]) == 3
    section = next(iter(payload["meshes"]))
    assert final["automatic"][section] == {"diffuse": final["bindings"][section]}
    assert preview.save_texture(status["session"], section, "diffuse", None)["saved"]
    assert set(final["skinned"]) == set(payload["meshes"])
    skin = preview._asset_preview.get_skinning_preview(final["rig_session"])
    assert len(skin["game_rigs"]) == 1
    metadata = preview._asset_preview.get_skinning_preview(final["rig_session"], metadata_only=True)
    assert "data" not in metadata and metadata["game_rigs"] == skin["game_rigs"]
    assert opened[0].files == {".json", ".tex"} and not opened[0].work.exists()
    previous = preview._direct.publication
    cached = preview.load_if_package(folder)
    assert len(opened) == 1
    assert cached["metadata"]["package_mod"]["direct"]["selections"] == {section: {"diffuse": None}}
    assert cached["geometry"]["url"] != payload["geometry"]["url"]
    assert cached["textures"] != final["textures"] and len(cached["textures"]) == 1
    assert cached["metadata"]["asset"]["rig_session"] != final["rig_session"]
    assert not server._lookup_texture(previous.token, "0")
    assert not preview.clear_loaded_model(status["session"])
    assert "error" in preview.status(status["session"], 0)

    (tmp_path / "sample.usmap").write_bytes(b"\xc4\x30next")
    assert preview.load_if_package(folder)["meshes"]
    assert len(opened) == 2
    monkeypatch.setattr(game_folders, "load_mappings", lambda _: None)
    assert ".usmap" in preview.load_if_package(folder)["error"]
    assert len(opened) == 2


def _link_asset(tmp_path, monkeypatch, **source):
    from tests.app.assets.test_nte_assets import _build
    from app.assets.textures import asset_texture_key

    _, asset, _, _, _ = _build(tmp_path, monkeypatch)
    metadata = next(asset.glob("*/Metadata.json"))
    original = next(asset.rglob("*.dds"))
    if source:
        document = json.loads(metadata.read_text(encoding="utf-8"))
        document["source"].update(source)
        metadata.write_text(json.dumps(document), encoding="utf-8")
    record = {"path": asset.name, "geometry": [{"hash": metadata.parent.name,
                                               "metadata": metadata.relative_to(tmp_path).as_posix()}]}
    catalog = {"assets": [record]}
    monkeypatch.setattr(extraction_source, "_asset_folders", lambda _: [(str(tmp_path), catalog)])
    monkeypatch.setattr(extraction_source.asset_index, "load_index", lambda *_: catalog)
    return asset.name, metadata, asset_texture_key(tmp_path, original)


def test_linked_package_keeps_original_dds_as_a_mod_local_alternative(package, tmp_path, monkeypatch):
    preview, folder, _, gate = package
    asset, metadata, key = _link_asset(tmp_path, monkeypatch)
    before = metadata.read_bytes()
    gate.set()
    payload = preview.load_if_package(folder)
    info = payload["metadata"]["package_mod"]
    assert info["characters"][0]["linked_asset"] == asset
    direct = info["direct"]
    section = next(iter(payload["meshes"]))
    default = direct["bindings"][section]
    assert set(direct["candidates"]) == set(payload["textures"]) == {key, default}
    assert direct["automatic"][section] == {"diffuse": default}
    assert preview.save_texture(direct["session"], section, "diffuse", key)["saved"]
    reopened = preview.load_if_package(folder)["metadata"]["package_mod"]["direct"]
    assert reopened["selections"] == {section: {"diffuse": key}}
    assert metadata.read_bytes() == before


def test_cancel_before_texture_completion_never_admits_cache_or_updates_replacement(package):
    preview, folder, opened, gate = package
    first = preview.load_if_package(folder, progressive=True)["metadata"]["package_mod"]["direct"]
    old = preview._direct.job
    second = preview.load_character(folder, "synthetic_char", progressive=True)
    gate.set()
    assert old.finished.wait(5) and old.cancel.is_set()
    assert preview._direct.job.finished.wait(5)
    assert "error" in preview.status(first["session"], 0)
    current = second["metadata"]["package_mod"]["direct"]
    assert preview.status(current["session"], 0)["done"]
    assert len(opened) == 2 and not any(item.work.exists() for item in opened)
    assert len(direct_overlay.CACHE._entries) == 1


def test_texture_failure_keeps_static_geometry_and_rig_without_caching_failure(package, monkeypatch):
    preview, folder, opened, gate = package
    gate.set()

    def unreadable(*args):
        raise ValueError("Unknown texture format.")

    monkeypatch.setattr(FakeClient, "texture", unreadable)
    payload = preview.load_if_package(folder)
    status = payload["metadata"]["package_mod"]["direct"]
    assert status["done"] and len(status["skinned"]) == 3 and status["rig_session"]
    assert not payload["textures"] and not any(m["texture_pending"] for m in payload["meshes"].values())
    assert any(w["code"] == "texture_error" for w in status["warnings"])
    assert not direct_overlay.CACHE._entries and not opened[0].work.exists()


def test_cache_respects_display_pin_byte_and_entry_limits():
    owner = threading.Event()
    cache = direct_overlay.SceneCache(budget=1024)
    cache.pin(0, owner)
    for key in range(6):
        cache.put(key, bytes(64), owner)
    assert cache.get(0) is not None and cache.get(1) is None
    assert len(cache._entries) == 4
    cache.put(6, bytes(800), owner)
    assert set(cache._entries) == {0, 6}
    cache.put(7, bytes(1024), owner)
    assert cache.get(7) is None
    owner.set()
    cache.put(8, bytes(950), threading.Event())
    assert set(cache._entries) == {8}

@pytest.mark.parametrize("kind, engine, archived", [
    ("pak", "ue5", False), ("iostore", "GAME_UE4_26", False), ("iostore", "ue4", False),
    ("pak.disabled", "ue5", False), ("pak.disabled", "ue5", True),
    ("pak", "ue5", True), ("iostore", "ue4", True),
])
def test_standalone_preview_uses_only_discovered_mesh_choices(tmp_path, monkeypatch, kind, engine, archived):
    from app.mods.package_modules import standalone

    folder = tmp_path / "bundle"
    folder.mkdir()
    if kind.startswith("pak"):
        (folder / f"sample.{kind}").write_bytes(b"fixture")
    else:
        write_container(folder, "sample", ["Shape.uasset"], mount="../../../Project/Content/Items/", version=2)
    selected = folder
    if archived:
        selected = tmp_path / "bundle.zip"
        with ZipFile(selected, "w") as bundle:
            for path in folder.iterdir():
                bundle.write(path, "mod/" + path.name)
            bundle.writestr("notes.txt", "ignored")
    choices = ["Client/Content/Items/Shape", "Client/Content/Items/Second"]
    opened = []
    probes = []

    class Client:
        def __init__(self, root, files, work, cancel):
            if kind == "pak.disabled":
                assert root != folder.resolve()
                assert next(root.rglob("*.pak")).read_bytes() == b"fixture"
                assert (folder / "sample.pak.disabled").is_file()
            elif archived:
                assert root != folder.resolve()
                assert sorted(path.name for path in root.rglob("*") if path.is_file()) == sorted(
                    path.name for path in folder.iterdir())
            else:
                assert root == folder.resolve()
            assert len(files) == 1 and files[0].endswith(".pak" if kind.startswith("pak") else ".utoc")
            self.work = work

        def search(self, query, kind, under):
            assert kind == "Texture2D"
            return []

        def discover(self, candidate):
            probes.append(candidate)
            if candidate != engine:
                raise ValueError("Unsupported layout")
            return ["Client/Content/Items/Broken", *choices]

        def preview_mesh(self, package, *, limits):
            opened.append(package)
            if package.endswith("/Broken"):
                raise ValueError("Invalid mesh")
            return dict(_mesh(), static=True)

        def export(self, *args):
            raise ValueError("No external materials")

        def close(self):
            pass

    monkeypatch.setattr(standalone, "Client", Client)
    access = _Access()
    preview = PackageModPreview(access, AssetPreview(access))
    try:
        result = preview.load_if_package(str(selected))
        assert "error" not in result, result.get("error")
        assert probes[-1] == engine and len(set(probes)) == len(probes) > 1
        assert result["geometry"] and len(result["meshes"]) == 3
        info = result["metadata"]["package_mod"]
        assert info["profile"] == "unknown" and info["character"] == choices[0]
        assert [c["id"] for c in info["characters"]] == ["Client/Content/Items/Broken", *choices]
        assert "error" in preview.load_character(str(selected), "../outside")
        result = preview.load_character(str(selected), choices[1])
        assert result["metadata"]["package_mod"]["character"] == choices[1]
        assert opened == ["Client/Content/Items/Broken", *choices]
        (folder / "regular.ini").touch()
        assert preview.load_if_package(str(folder)) is None
    finally:
        preview.clear_loaded_model()


@pytest.mark.parametrize("pak", ["stub", "disabled"])
def test_archive_profile_direct_overlay_uses_its_own_asset_source(tmp_path, monkeypatch, pak):
    from app.assets.game_extract import archive_runtime, backends
    from core.games.registry import game_profile

    profile = game_profile("silver_palace")
    adapter = backends.require_backend(profile.asset_type)
    spec = adapter.spec
    folder = tmp_path / "bundle"
    name = "Example"
    root = spec.character_roots[0] + "/" + spec.folder(spec.character_meshes, name)
    mesh = root + "/Shape"
    internal = mesh.replace("Client/Content/", profile.asset.package_mods.content_root)
    toc = write_container(folder, "sample", [internal + ".uasset"], version=7, pak=pak)
    monkeypatch.setattr(game_folders, "load_game_source", lambda _: pytest.fail("game access"))
    monkeypatch.setattr(extraction_source, "_listed_characters", lambda *_: set())
    monkeypatch.setattr(game_folders, "load_mappings", lambda _: None)
    monkeypatch.setattr(extraction_source.asset_folders, "load_registry", lambda: [])
    monkeypatch.setattr(archive_runtime.PackageView, "signature", lambda *_: {})
    rows, materials, texture = _rows()
    asset, _, asset_key = _link_asset(tmp_path, monkeypatch, game=profile.asset.extraction, character=name, mesh=mesh)
    reads = []
    rule = spec.translucent_gradient
    for index, material in enumerate(materials):
        props = rows[material][0]["Properties"]
        param = props["TextureParameterValues"][0]
        param["ParameterInfo"]["Name"] = (spec.base_color_parameter if index < 2 else rule.texture).upper()
        export = index % 2
        param["ParameterValue"] = dict(ObjectPath=f"{texture}.{export}", ObjectName=f"Texture2D'Map{export}'")
    props["VectorParameterValues"] = [
        dict(ParameterInfo=dict(Name=name), ParameterValue=dict(R=r, G=0, B=b, A=1))
        for name, r, b in [(rule.top_color, 1, 0), (rule.bottom_color, 0, 1)]]
    props["ScalarParameterValues"].extend(
        dict(ParameterInfo=dict(Name=name), ParameterValue=value)
        for name, value in [(rule.top_opacity, 1), (rule.bottom_opacity, 0), (rule.opacity_scale, 1)])
    normal = root + "/Surface"
    rows[normal] = [dict(Type="Texture2D", Name="Surface", Properties=dict(CompressionSettings="TC_Normalmap"))]
    for material in materials[:2]:
        rows[material][0]["Properties"]["TextureParameterValues"].append(
            dict(ParameterInfo=dict(Name=spec.normal_parameter),
                 ParameterValue=dict(ObjectPath=normal + ".0", ObjectName="Texture2D'Surface'")))
    rows[mesh] = rows.pop(MESH)
    rows[mesh][0]["Properties"] = {"Skeleton": {"ObjectPath": root + "/Rig.Rig"}}

    class Client(FakeClient, archive_runtime.PackageClient):
        def __init__(self, root_path, files, work, cancel):
            assert root_path == folder
            self.files = files
            super().__init__(work, rows, {}, {root: [mesh], "Client/Content": [texture, normal]})

        def texture(self, package, destination, *, reference):
            reads.append((package, reference))
            data = bytes([255 - reference[0]] * 8)
            self.textures[package] = data, dict(format="PF_R8G8B8A8", width=1, height=2, srgb=True)
            if package == normal:
                self.textures[package] = bytes(16), dict(format="PF_BC5", width=4, height=4, srgb=False)
            return super().texture(package, destination)

        def call(self, operation, **options):
            assert operation == "standalone"
            assert options == dict(files=(str(toc),), engine=spec.engine, mappings=None,
                                   readContainerSoftReferences=spec.read_container_soft_references)

        def preview_mesh(self, package, *, limits, materials=()):
            assert package == mesh
            assert limits == profile.asset.package_mods.preview_limits
            return dict(_mesh(), bones=[dict(name=f"Bone{i}", parent=i - 1, translation=[0., 0., 0.],
                                              rotation=[0., 0., 0., 1.], scale=[1., 1., 1.]) for i in range(4)])

        def close(self):
            pass

    monkeypatch.setattr(archive_runtime, "PackageClient", Client)
    access = _Access()
    preview = PackageModPreview(access, AssetPreview(access))
    try:
        result = preview.load_if_package(str(folder))
        assert "error" not in result, result.get("error")
        info = result["metadata"]["package_mod"]
        assert info["containers"] == [{"name": toc.name, "enabled": pak == "stub"}]
        assert info["characters"][0]["replaced_mesh"]
        assert info["profile"] == profile.id and info["character"] == name
        assert preview._direct.job.finished.wait(5)
        scene = preview._direct.job.snapshot()
        assert scene.rig["parts"] and scene.rig["asset_type"] == profile.asset_type
        assert reads == [(texture, (0, "Map0")), (normal, (0, "Surface")), (texture, (1, "Map1"))]
        assert len({path for path, _, _, _ in scene.textures}) == 4
        pixels = {keys[0].rsplit("::", 1)[1]: data[-8:] for _, data, keys, role in scene.textures if role == "diffuse"}
        normals = [row.get("normal_map_key") for row in result["meshes"].values()]
        assert normals[0].startswith("normal_map::") and normals[0] == normals[1] and normals[2] is None
        direct = info["direct"]
        assert info["characters"][0]["linked_asset"] == asset
        assert asset_key in direct["candidates"]
        assert set(direct["candidates"]) == set(direct["textures"])
        sections = list(result["meshes"])
        assert direct["automatic"][sections[0]] == {"diffuse": direct["bindings"][sections[0]], "normal_map": normals[0]}
        assert preview.save_texture(direct["session"], sections[0], "normal_map", None)["saved"]
        alternate = direct["bindings"][sections[1]]
        assert preview.save_texture(direct["session"], sections[0], "diffuse", alternate)["saved"]
        assert "error" in preview.save_texture(direct["session"], sections[0], "normal_map", alternate)
        assert pixels == {"0": bytes([255] * 8), "1": bytes([254] * 8),
                          "2": bytes([255, 0, 0, 255, 0, 0, 255, 0])}
    finally:
        preview.clear_loaded_model()


def test_package_texture_candidates_are_local_to_the_section_and_session(tmp_path, monkeypatch):
    from app.mods.package_modules import standalone
    from app.settings import config

    folder = tmp_path / "bundle"
    folder.mkdir()
    (folder / "sample.pak").write_bytes(b"fixture")
    monkeypatch.setattr(config.paths, "config_path", lambda: tmp_path / "config.json")
    root = "Client/Content/Items/"
    color = "diffuse::" + root + "Surface_BC.dds"
    normal = "normal_map::" + root + "Surface_N_02.dds"

    class Client:
        def __init__(self, root, files, work, cancel):
            self.work = work

        def discover(self, engine):
            return [root + "Shape"]

        def preview_mesh(self, package, *, limits):
            return dict(_mesh(), static=True)

        def export(self, *args):
            raise ValueError("Missing materials")

        def search(self, query, kind, under):
            assert (query, kind, under) == ("", "Texture2D", "Client/Content")
            return [root + name for name in ("Surface_BC", "Surface_N_02", "Broken")]

        def texture(self, package, folder):
            if package.endswith("/Broken"):
                raise ValueError("Ambiguous export")
            file = self.work / "mip"
            file.write_bytes(bytes(16))
            linear = package.endswith("_02")
            return file, dict(width=4, height=4, format="PF_BC5" if linear else "PF_BC7", srgb=not linear)

        def close(self):
            pass

    monkeypatch.setattr(standalone, "Client", Client)
    access = _Access()
    preview = PackageModPreview(access, AssetPreview(access))
    try:
        def load():
            payload = preview.load_if_package(str(folder))
            return next(iter(payload["meshes"])), payload["metadata"]["package_mod"]["direct"]

        section, status = load()
        session = status["session"]
        assert status["candidates"] == {color: "color", normal: "normal"}
        assert not status["bindings"] and not status["normal_bindings"]
        assert any(w["code"] == "texture_error" for w in status["warnings"])
        assert "error" in preview.save_texture(session, section, "diffuse", normal)
        assert "error" in preview.save_texture(session, section, "diffuse", "diffuse::outside.dds")
        assert "error" in preview.save_texture(session, "unknown", "diffuse", color)
        assert not (tmp_path / "config.json").exists()
        from app.mods import metadata
        sidecar = folder / metadata.METADATA_NAME
        assert not sidecar.exists()
        metadata.save_mesh_names(str(folder), {"mesh": "Label"})
        with monkeypatch.context() as patch:
            patch.setattr(preview._direct, "authorize", lambda path: str(tmp_path))
            assert "error" in preview.save_texture(session, section, "diffuse", color)
        assert preview.save_texture(session, section, "diffuse", color)["saved"]
        assert preview.save_texture(session, section, "normal_map", normal)["saved"]
        assert not (tmp_path / "config.json").exists()
        data = metadata.load(folder)
        assert data["mesh_names"] == {"mesh": "Label"}
        assert list(data["package_textures"].values()) == [{"diffuse": color, "normal_map": normal}]
        preview.clear_loaded_model()
        folder = folder.rename(tmp_path / "moved")
        _, reopened = load()
        assert reopened["selections"] == {section: {"diffuse": color, "normal_map": normal}}
        assert "error" in preview.save_texture(session, section, "diffuse", None)
        assert preview.save_texture(reopened["session"], section, "diffuse", None)["saved"]
        assert load()[1]["selections"] == {section: {"normal_map": normal}}
        archive = tmp_path / "sample.zip"
        with ZipFile(archive, "w") as bundle:
            bundle.writestr("sample.pak", b"fixture")
        folder = archive
        _, staged = load()
        assert not staged["persistent_choices"]
        assert preview.save_texture(staged["session"], section, "diffuse", color) == {
            "saved": True, "persistent": False}
        assert not load()[1]["selections"]
        assert not (tmp_path / metadata.METADATA_NAME).exists()
        assert not (tmp_path / "config.json").exists()
    finally:
        preview.clear_loaded_model()


@pytest.mark.parametrize("stem, compression, expected", [
    ("Surface_Albedo", "TC_Default", "color"),
    ("Surface_BaseColor_02", "TC_Default", "color"),
    ("Surface_D", "TC_Masks", "mask"),
    ("Surface_ORM", "TC_Default", "mask"),
    ("Surface_ID", "TC_Default", "mask"),
    ("SurfaceNormalMap", "TC_Default", "normal"),
    ("Surface_N01", "TC_Default", "normal"),
    ("Surface_Albedo_4K", "TC_Default", "color"),
    ("Surface_NRM", "TC_Default", "normal"),
    ("Surface_D", "TC_Normalmap", "normal"),
    ("Surface", "TC_Default", "srgb"),
])
def test_package_role_hints(stem, compression, expected):
    from app.assets.game_extract.package_candidates import hint

    assert hint(stem, dict(format="PF_BC7", srgb=True, compression=compression)) == expected


def test_package_selection_can_suppress_or_restore_automatic_defaults(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.bridge.package_choices import PackageChoices
    from app.settings import config

    monkeypatch.setattr(config.paths, "config_path", lambda: tmp_path / "config.json")
    default = "diffuse::A.dds"
    normal = "normal_map::N.dds"
    scene = SimpleNamespace(character=SimpleNamespace(id="item"), geometry=b"geometry",
                            meshes={"section": {"package_material": "Slot"}},
                            automatic={"section": {"diffuse": default, "normal_map": normal}})
    items = {default: "color", "diffuse::B.dds": "color", normal: "normal"}
    bound = "normal_map::bound.dds"

    def reopen():
        choices = PackageChoices(tmp_path, scene, items, {"normal_map": {"section": bound}})
        choices.restore()
        return choices

    choices = reopen()
    assert choices.automatic == {"section": {"diffuse": default, "normal_map": bound}}
    assert not choices.saved
    choices.save("section", "diffuse", None)
    assert reopen().saved == {"section": {"diffuse": None}}
    choices.save("section", "diffuse", "diffuse::B.dds")
    assert reopen().saved == {"section": {"diffuse": "diffuse::B.dds"}}
    choices.save("section", "diffuse", default)
    assert not reopen().saved
