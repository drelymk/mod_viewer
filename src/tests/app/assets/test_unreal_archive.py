"""Profile-driven Unreal archive extraction: a synthetic profile, game folder and helper double."""

import json
import shutil
import threading
from pathlib import Path

import pytest

from app.assets.game_extract import archive_assets, archive_index, archive_runtime, backends, nte, pipeline, runtime, unreal_archive
from core.games.registry import PROFILE_DIRECTORY, extraction_profile, use_profile_directory


KEY = "0x" + "ab" * 32


def test_translucent_gradient_uses_inherited_parameters_and_local_overrides(tmp_path, monkeypatch):
    from core.games.archive_extraction import parse_archive

    parent = "Client/Content/Materials/Effect"
    mapping = dict(texture="Pattern", top_color="Upper", bottom_color="Lower",
                   top_opacity="Start", bottom_opacity="End", opacity_scale="Scale")
    spec = parse_archive(dict(ARCHIVE, inherit_material_parameters=True, translucent_gradient=mapping), "sample")
    rule = spec.translucent_gradient

    def params(**values):
        return [dict(ParameterInfo=dict(Name=k), ParameterValue=v) for k, v in values.items()]

    child = dict(Parent=dict(ObjectPath="/Game/Materials/Effect.0"), ScalarParameterValues=params(START=0.8),
                 BasePropertyOverrides=dict(BlendMode="BLEND_Translucent"))
    defaults = dict(ScalarParameterValues=params(Start=1, End=0.2, Scale=0.5, opacity=0.7),
                    VectorParameterValues=params(Upper=dict(R=1, G=0, B=0, A=1), Lower=dict(R=0, G=0, B=1, A=1)),
                    TextureParameterValues=params(Pattern=dict(ObjectPath="/Game/Pattern.2", ObjectName="Texture2D'Pattern'")))
    rows = {"Child": child, parent: defaults}
    monkeypatch.setattr(archive_assets.AssetState, "rows", lambda self, path, folder: [
        dict(Type="MaterialInstanceConstant", Properties=rows[path])])
    state = archive_assets.AssetState(None, "Example", threading.Event(), "sample", "Color", "Opacity", tmp_path, spec=spec)
    facts = state.reader.facts("Child")
    assert facts["native"]["textures"] == {} and facts["native"]["floats"] == {"START": 0.8}
    assert "Start" not in facts["effective"]["floats"]
    assert facts["opacity"] == 0.7 and facts["params"]["Pattern"] == "Client/Content/Pattern"

    def texture(package, reference):
        assert (package, reference) == ("Client/Content/Pattern", (2, "Pattern"))
        return dict(width=1, height=2, format="PF_R8G8B8A8", srgb=True, data=bytes([255] * 8))

    monkeypatch.setattr(state, "texture", texture)
    bake = archive_assets._gradient_texture
    assert bake(state, dict(facts, blend="BLEND_Opaque"), rule) is None
    assert bake(state, facts, rule)["data"] == bytes([255, 0, 0, 102, 0, 0, 255, 26])
    del facts["effective"]["floats"]["End"]
    assert bake(state, facts, rule) is None


@pytest.mark.parametrize("field,value", [("default", False), ("solid_threshold", 1.1), ("default", None)])
def test_scalar_mask_requires_unit_profile_values(field, value):
    from core.games.archive_extraction import parse_archive

    rule = dict(parameter="Coverage", default=0, solid_threshold=0.8, parents=["Client/Content/Family"])
    rule[field] = value
    with pytest.raises(ValueError, match=field):
        parse_archive(dict(ARCHIVE, inherit_material_parameters=True, scalar_mask=rule), "sample")


@pytest.mark.parametrize("default,expected", [(1, [0, 3]), (0, [3])])
def test_scalar_mask_precedes_diffuse_culling_and_preserves_native_evidence(tmp_path, monkeypatch, default, expected):
    from core.games.archive_extraction import parse_archive

    parent = "Client/Content/Family"
    rule = dict(parameter="Coverage", default=default, solid_threshold=0.8, parents=[parent])
    spec = parse_archive(dict(ARCHIVE, inherit_material_parameters=True, scalar_mask=rule), "sample")
    state = archive_assets.AssetState(None, "Sample", threading.Event(), "sample", "BaseMap", None, tmp_path, spec=spec)
    overrides = [[], [("coverage", 0.8)], [("Coverage", 0.7)], [("Coverage", 1), ("coverage", 0)], []]

    def rows(package, folder):
        if package in (parent, "Client/Content/Other"):
            return [dict(Type="Material", Properties=dict(BlendMode="BLEND_Masked"))]
        if package == "Client/Content/Variant":
            return [dict(Type="MaterialInstanceConstant", Properties=dict(Parent=dict(ObjectPath="/Game/Family.0")))]
        index = int(package[-1])
        props = dict(Parent=dict(ObjectPath="/Game/Variant.0" if index != 4 else "/Game/Other.0"),
                     BasePropertyOverrides=dict(BlendMode="BLEND_Masked", OpacityMaskClipValue=0.3),
                     TextureParameterValues=[dict(ParameterInfo=dict(Name="BaseMap"), ParameterValue=dict(ObjectPath="/Game/Map.0"))],
                     ScalarParameterValues=[dict(ParameterInfo=dict(Name=k), ParameterValue=v) for k, v in overrides[index]])
        return [dict(Type="MaterialInstanceConstant", Properties=props)]

    state.reader = archive_assets.MaterialReader(rows, tmp_path, None, inherit=True)
    monkeypatch.setattr(state, "texture", lambda *args: dict(format="PF_DXT5", data=bytes(16)))
    sections = [dict(BaseIndex=i * 3, MaterialIndex=i) for i in range(len(overrides))]
    slots = [dict(Material=dict(ObjectPath=f"/Game/Instance{i}.0")) for i in range(len(overrides))]
    metadata = [dict(Type="SkeletalMesh", LODModels=[dict(Sections=sections)], SkeletalMaterials=slots)]
    mesh = dict(sections=[(s["BaseIndex"], 3) for s in sections])
    kept = archive_assets._sections(state, "Mesh", mesh, metadata)
    assert [(row[0], row[4]) for row in kept] == [(first, "opaque") for first in expected]
    assert len(state.skipped) == len(overrides) - len(expected)
    assert state.reader.facts(kept[0][2])["native"]["blend"] == "BLEND_Masked"


def test_existing_archive_mask_requires_unique_matching_instance_evidence(tmp_path):
    from app.assets import material_evidence, opacity

    rule = dict(parameter="Coverage", default=1, solid_threshold=0.8, parents=["Client/Content/Family"],
                legacy_textures=["Pattern", "Detail"], legacy_scalars=["Shift", "Width"])
    archive = dict(ARCHIVE, inherit_material_parameters=True, scalar_mask=rule)
    profile = dict(PROFILE, asset=dict(PROFILE["asset"], unreal_archive=archive))
    games = tmp_path / "games"
    games.mkdir()
    (games / "synthetic.json").write_text(json.dumps(profile), encoding="utf-8")
    texture = dict(package="Client/Content/Map")
    native = dict(blend="BLEND_Masked", textures=dict(pattern=texture, Detail=texture), floats=dict(Shift=0.2, Width=1))
    instances = [native, dict(native, floats=dict(native["floats"], Coverage=0.5)),
                 dict(native, textures=dict(pattern=texture)), dict(native, floats=dict(native["floats"], shift=1)),
                 native, native, native]
    objects = {"Part": []}
    evidence = dict(materials={}, components=[])
    for i, instance in enumerate(instances):
        digest = material_evidence.material_id(instance) if i != 4 else "0" * 64
        evidence["materials"][digest] = instance
        evidence["components"].append(dict(object="Part", first_index=i * 3, index_count=3, material=digest))
        objects["Part"].append(opacity.entry(i * 3, 3, "translucent") if i == 5 else
                               opacity.entry(i * 3, 3, "masked", alpha_cutoff=0.33))
    evidence["components"].append(evidence["components"][-1])
    with use_profile_directory(games):
        opacity.write(tmp_path, objects, game="synthetic_archive", evidence=evidence)
        file = tmp_path / opacity.FILENAME
        before = file.read_bytes()
        parts = opacity.read(str(tmp_path), "")
        assert parts["Part", 0, 3] == opacity.Component(blend_mode="opaque")
        assert all(parts["Part", i * 3, 3].alpha_cutoff == 0.33 for i in (1, 2, 3, 4, 6))
        assert parts["Part", 15, 3].blend_mode == "translucent"
        assert file.read_bytes() == before
        opacity.write(tmp_path, objects, game="synthetic_archive", evidence=dict(evidence, coverage_resolved=True))
        assert opacity.read(str(tmp_path), "")["Part", 0, 3].alpha_cutoff == 0.33


@pytest.mark.parametrize("encoding,fmt,compression", [("masks", "PF_DXT5", "TC_Masks"), ("bc7", "PF_BC7", "TC_BC7")])
def test_surface_binding_requires_matching_remap_and_linear_format(tmp_path, monkeypatch, encoding, fmt, compression):
    from core.games.archive_extraction import parse_surface

    parent = "Client/Content/Family"
    rule = dict(parameter="Surface", parents=[parent], encoding=encoding, defaults={"Scale": 1})
    if encoding == "masks":
        rule["emissive_parent"] = parent
    state = archive_assets.AssetState(None, "Sample", threading.Event(), "sample", "Base", None, tmp_path)
    with pytest.raises(ValueError, match="normal_parameter"):
        parse_surface(dict(unreal_archive=ARCHIVE, surface_map=rule), "sample")
    state.surface = parse_surface(dict(unreal_archive=dict(ARCHIVE, normal_parameter="Normal"), surface_map=rule), "sample")
    state.normal_parameter = "Normal"
    native = dict(parent=parent, floats={})
    facts = dict(native=native, params=dict(Base="A", Normal="B", Surface="C"), references=dict(Surface=(2, "Map")))
    monkeypatch.setattr(state.reader, "facts", lambda path: facts)
    source = ("C", (2, "Map"))
    bindings = state.surface_keys("Instance")
    assert bindings == (dict(material_map=source, emission_map=source) if encoding == "masks" else dict(material_map=source))
    native["floats"]["scale"] = 0.5
    assert not state.surface_keys("Instance")
    native["floats"]["Scale"] = 1
    assert not state.surface_keys("Instance")
    native.update(parent="Client/Content/Other", floats={})
    assert state.surface_keys("Instance") == dict(material_map=source)
    state.texture_metadata["C"] = [("Map", dict(CompressionSettings=compression))]
    info = dict(width=4, height=4, data=bytes(range(16)), format=fmt, srgb=False)
    assert state.surface_dds(info, *source).endswith(info["data"])
    for invalid in (dict(srgb=True), dict(format="PF_BC5")):
        with pytest.raises(ValueError, match="linear packed"):
            state.surface_dds(dict(info, **invalid), *source)


@pytest.mark.parametrize("compiled", [None, False, True])
def test_surface_binding_can_require_compiled_texture_evidence(tmp_path, monkeypatch, compiled):
    from core.games.archive_extraction import parse_surface

    parent = "Client/Content/Family"
    rule = dict(parameter="Surface", encoding="bc7", parents=[parent], require_compiled=True)
    state = archive_assets.AssetState(None, "Sample", threading.Event(), "sample", "Base", None, tmp_path)
    state.surface = parse_surface(dict(unreal_archive=dict(ARCHIVE, normal_parameter="Normal"), surface_map=rule), "sample")
    state.normal_parameter = "Normal"
    facts = dict(native=dict(parent=parent, floats={}), params=dict(Base="A", Normal="B", Surface="C"),
                 references=dict(Surface=(2, "Map")), surface_compiled=compiled)
    monkeypatch.setattr(state.reader, "facts", lambda path: facts)
    assert bool(state.surface_keys("Instance")) is (compiled is True)
    with pytest.raises(ValueError, match="compiled binding requirement"):
        parse_surface(dict(unreal_archive=dict(ARCHIVE, normal_parameter="Normal"),
                           surface_map=dict(rule, require_compiled=1)), "sample")


def test_inherited_effect_requires_unique_color_with_varying_alpha(tmp_path, monkeypatch):
    from core.games.archive_extraction import parse_archive

    spec = parse_archive(dict(ARCHIVE, inherit_material_parameters=True, effect_alpha=True,
                              diffuse_aliases=["Albedo"]), "sample")
    parent = "Client/Content/Parent"
    child = "Client/Content/Child"
    calls = []

    def binding(name, index):
        return dict(ParameterInfo=dict(Name=name),
                    ParameterValue=dict(ObjectPath=f"/Game/Maps.{index}", ObjectName=f"Texture2D'T{index}'"))

    def rows(self, path, folder):
        calls.append(path)
        if path == "Client/Content/Maps":
            return [dict(Type="Texture2D", Name=f"T{i}", Properties=dict(LODGroup="TEXTUREGROUP_Effects"))
                    for i in range(4)]
        props = dict(Parent=dict(ObjectPath="/Game/Parent.0"), BasePropertyOverrides=dict(BlendMode="BLEND_Translucent"))
        if path == parent:
            props["TextureParameterValues"] = [binding("A", 0), binding("B", 1), binding("C", 2)]
        else:
            props["TextureParameterValues"] = [binding("A", 3)]
        return [dict(Type="MaterialInstanceConstant", Properties=props)]

    def texture(package, reference):
        index = reference[0]
        alpha = {0: 128, 1: 0, 2: 255, 3: 255}[index]
        return dict(width=2, height=1, format="PF_R8G8B8A8", srgb=index != 3,
                    data=bytes([255, 64, 0, 0, 255, 64, 0, alpha]))

    monkeypatch.setattr(archive_assets.AssetState, "rows", rows)
    client = object.__new__(archive_runtime.Client)
    state = archive_assets.AssetState(client, "Sample", threading.Event(), "sample", "BaseMap", None, tmp_path, spec=spec)
    monkeypatch.setattr(state, "texture", texture)
    facts = state.reader.facts(child)
    assert facts["references"]["A"] == (3, "T3")
    assert state.texture_key(child, state.diffuse(child, facts)) == ("Client/Content/Maps", (2, "T2"))
    assert state.diffuse(parent, state.reader.facts(parent)) is None
    assert "Multiple" in state.texture_warnings[0]["reason"] and calls.count(parent) == 1
    assert state._alternative(dict(facts, blend="BLEND_Opaque")) is None
    assert state._alternative(dict(facts, params={"Albedo": "Client/Content/Maps"},
                                   references={"Albedo": (1, "T1")})) == "Albedo"


def test_linked_texture_replacement_follows_selected_diffuse():
    from types import SimpleNamespace

    from app.assets.game_extract.package_original import Original, PreviewTexture
    from app.assets.loader.component_metadata import unreal_references

    alias = "Client/Content/Color"
    raw = dict(material="Client/Content/Instance", diffuse_parameter="Albedo",
               textures=dict(Albedo=alias, Detail="Client/Content/Detail"))
    part = SimpleNamespace(unreal=unreal_references(dict(unreal=raw)), textures={}, blend_mode="opaque",
                           opacity=1, alpha_cutoff=None)
    original = Original(None, "sample", threading.Event())
    state = SimpleNamespace(base_color="Base")
    replacements = {path.casefold(): path for path in raw["textures"].values()}
    assert original.appearance(part, state, replacements)[0] == PreviewTexture(alias)
    del raw["diffuse_parameter"]
    part.unreal = unreal_references(dict(unreal=raw))
    assert original.appearance(part, state, replacements)[0] is None


def test_material_inheritance_respects_nulls_cycles_and_opt_in(tmp_path):
    from app.assets.game_extract.materials import MaterialReader

    calls = []

    def rows(package, folder):
        calls.append(package)
        name = package.rsplit("/", 1)[-1]
        parent = "Child" if name == "Parent" else "Parent"
        props = dict(Parent=dict(ObjectPath=f"/Game/{parent}.0"),
                     BasePropertyOverrides=dict(BlendMode="BLEND_Translucent"))
        if name != "Sibling":
            ref = dict(ObjectPath="/Game/Color.0") if name == "Parent" else None
            key = "Base" if name == "Parent" else "BASE"
            props["TextureParameterValues"] = [dict(ParameterInfo=dict(Name=key), ParameterValue=ref)]
            if name == "Ambiguous":
                props["TextureParameterValues"].append(dict(ParameterInfo=dict(Name="base"),
                                                             ParameterValue=dict(ObjectPath="/Game/Other.0")))
        return [dict(Type="MaterialInstanceConstant", Properties=props)]

    child, sibling = "Client/Content/Child", "Client/Content/Sibling"
    assert not MaterialReader(rows, tmp_path, None).facts(sibling)["params"]
    assert calls == [sibling]
    calls.clear()
    reader = MaterialReader(rows, tmp_path, None, inherit=True)
    assert not reader.facts(child)["params"]
    assert reader.facts(sibling)["params"] == {"Base": "Client/Content/Color"}
    assert calls == [child, "Client/Content/Parent", sibling]
    assert not reader.facts("Client/Content/Ambiguous")["params"]


def test_material_selects_distinct_texture_exports_in_one_package(tmp_path, monkeypatch):
    client = object.__new__(archive_runtime.Client)
    state = archive_assets.AssetState(client, "Example", threading.Event(), "sample", "Color", None, tmp_path)
    calls = []

    def rows(material, folder):
        index = {"First": 0, "Second": 3, "Wrong": 1}[material]
        ref = dict(ObjectPath=f"/Game/Shared.{index}", ObjectName=f"Texture2D'{material}'")
        param = dict(ParameterInfo=dict(Name="Color"), ParameterValue=ref)
        return [dict(Type="MaterialInstanceConstant", Properties=dict(TextureParameterValues=[param]))]

    def call(operation, **args):
        assert args["path"] == "Client/Content/Shared"
        if "exportIndex" not in args:
            return dict(textureError="ambiguous")
        pair = args["exportIndex"], args["exportName"]
        calls.append(pair)
        if pair not in ((0, "First"), (3, "Second")):
            return dict(textureError="missing")
        folder = Path(args["outDir"])
        folder.mkdir(parents=True)
        file = folder / "shared.mip"
        file.write_bytes(bytes([pair[0]]))
        return dict(rootFiles=[str(file)], texture=dict(width=1, height=1, format="PF_G8", srgb=False))

    monkeypatch.setattr(client, "call", call)
    state.reader = archive_assets.MaterialReader(rows, tmp_path, None)

    def read(material):
        package = state.reader.facts(material)["params"]["Color"]
        return state.texture(*state.texture_key(material, package))["data"]

    with pytest.raises(ValueError, match="Multiple Texture2D"):
        state.texture("Client/Content/Shared")
    assert read("Second") == bytes([3])
    with pytest.raises(ValueError, match="not found"):
        read("Wrong")
    assert read("First") == bytes([0])
    assert read("Second") == bytes([3])
    assert state.reader.facts("Second")["native"]["textures"]["Color"] == dict(
        package="Client/Content/Shared", export_index=3, export_name="Second")
    assert calls == [(3, "Second"), (1, "Wrong"), (0, "First")]


HEROES = "Client/Content/Synthetic/Heroes"
ARCHIVE = {
    "engine": "GAME_UE5_4",
    "read_container_soft_references": False,
    "content_root": "Synthetic/Content",
    "archive_folders": ["Synthetic/Content/Paks", "Synthetic/Saved/Paks"],
    "recursive_archives": True,
    "non_recursive_archive_folders": ["Synthetic/Content/Paks"],
    "selective_mount_base_folders": ["Synthetic/Content/Paks"],
    "character_roots": [HEROES],
    "character_meshes": "{character}/Outfit/Meshes",
    "exclude_meshes": "_Alt\\d+_",
    "rig_mesh": "_Body\\d+$",
    "animation_root": "Client/Content/Synthetic/Anim/{character}",
    "base_color_parameter": "BaseMap",
    "companion_rest": "skinned",
}
PROFILE = {"schema": 1, "id": "synthetic", "label": "Synthetic Game", "formats": [], "order": 90,
           "asset": {"type": "SYNTHETIC", "layout": "component_metadata", "extraction": "synthetic_archive",
                     "folder_fields": ["game_folder", "key_manifest"], "unreal_archive": ARCHIVE}}


@pytest.fixture
def adapter(tmp_path):
    games = tmp_path / "profiles"
    games.mkdir()
    for file in PROFILE_DIRECTORY.glob("*.json"):
        shutil.copy(file, games)
    (games / "synthetic.json").write_text(json.dumps(PROFILE), encoding="utf-8")
    with use_profile_directory(games):
        yield unreal_archive.Adapter("synthetic_archive")


def _mesh(character, name):
    return f"{HEROES}/{character}/Outfit/Meshes/SK_{character}_{name}"


def test_character_index_reuses_install_and_preserves_previous_snapshot_on_failure(adapter, tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "INDEX_VERSION", "direct-4-cb909733773d")
    install = tmp_path / "Launcher" / "Install"
    game_archives = install / ARCHIVE["archive_folders"][0]
    game_archives.mkdir(parents=True)
    (game_archives / "base.pak").write_bytes(b"pak")
    payload = game_archives / "base.ucas"
    payload.write_bytes(b"original")
    manifest = tmp_path / "keys.json"
    manifest.write_text(json.dumps(dict(mainKey=KEY, dynamicKeys=[])), encoding="utf-8")
    cache = tmp_path / "index"
    monkeypatch.setattr(archive_index.paths, "asset_index_dir", lambda: cache)
    character = {"id": "Hero01", "meshes": [_mesh("Hero01", "Body01")]}
    archive = ARCHIVE["archive_folders"][0] + "/base.pak"
    animation = ARCHIVE["archive_folders"][1] + "/animation.pak"
    calls = []
    drift = False

    class Client:
        process = object()

        def __init__(self, work):
            self.work = work

        def configure_archives(self, observed=None, *, trace=False):
            self.selective = observed is not None
            calls.append(("mount", observed, trace))

        def call(self, operation, *, reset):
            assert operation == "archiveUsage" and reset is True
            return {"archives": [animation] if getattr(self, "discovered", False) else [archive]}

        def search(self, query, kind, under):
            assert under == "Client/Content/Synthetic/Anim/Hero01"
            calls.append(("search", kind))
            self.discovered = True
            return [] if self.selective and drift else [under + "/" + kind]

        def close(self):
            calls.append("close")

    def scan(client, cancel):
        calls.append("scan")
        if payload.read_bytes() == b"incomplete":
            raise ValueError("Cannot read changed game files")
        return [character]

    def build(client, character_id, meshes, output, cancel, **options):
        assert character_id == character["id"] and meshes == character["meshes"]
        calls.append(("build", output.name))
        output.mkdir()
        (output / "mesh.bin").write_bytes(b"different" if drift and client.selective else b"mesh")
        return {"components": 1}

    monkeypatch.setattr(adapter, "open_source_client", lambda source, work, cancel: Client(work))
    monkeypatch.setattr(adapter, "list_characters", scan)
    monkeypatch.setattr(adapter, "build_indexed_meshes", build)
    source = {"path": install.parent, "key": None, "key_manifest": manifest}
    cancel = threading.Event()
    assert adapter.indexed_characters(source, tmp_path, cancel) == [character]
    assert calls == ["scan", "close"]
    assert adapter.extract_source_asset(source, character["id"], tmp_path, tmp_path / "add", cancel) == {"components": 1}
    source["path"] = install  # The same resolved install, regardless of which folder was picked.
    assert adapter.indexed_characters(source, tmp_path, cancel) == [character]
    index_file, = cache.glob("game-synthetic-*.json")
    current = json.loads(index_file.read_bytes())
    legacy = dict(current)
    legacy.pop("inputs")
    with monkeypatch.context() as old:
        old.setattr(runtime, "INDEX_VERSION", "direct-26-cb909733773d")
        legacy["fingerprint"] = archive_index._snapshot(adapter, source)[1]
    index_file.write_text(json.dumps(legacy), encoding="utf-8")
    assert adapter.indexed_characters(source, tmp_path, cancel) == [character]
    assert json.loads(index_file.read_bytes()) == current
    previous = index_file.read_bytes()
    mods = game_archives / "Mods"
    mods.mkdir()
    replacement = mods / "replacement.utoc"
    for content in (b"mod", b"updated mod", None):
        if content is None:
            replacement.unlink()
        else:
            replacement.write_bytes(content)
        assert adapter.indexed_characters(source, tmp_path, cancel) == [character]
        assert calls.count("scan") == 1
        assert index_file.read_bytes() == previous
    assert adapter.extract_source_asset(source, character["id"], tmp_path, tmp_path / "update", cancel) == {"components": 1}
    assert calls == ["scan", "close", ("mount", None, True), ("build", "add"), "close",
                     ("mount", [archive], False), ("build", "update"), "close"]
    drift = True
    with pytest.raises(ValueError, match="did not reproduce"):
        adapter.extract_source_asset(source, character["id"], tmp_path, tmp_path / "mismatch", cancel)
    assert calls[-3:] == [("mount", [archive], False), ("build", "mismatch"), "close"]
    payload.write_bytes(b"incomplete")
    with pytest.raises(ValueError, match="changed game files"):
        adapter.indexed_characters(source, tmp_path, cancel)
    assert index_file.read_bytes() == previous
    payload.write_bytes(b"updated")
    assert adapter.indexed_characters(source, tmp_path, cancel) == [character]
    assert index_file.read_bytes() != previous
    assert json.loads(index_file.read_bytes())["changed_inputs"] == ["archives"]
    manifest.write_text(json.dumps(dict(mainKey="0x" + "cd" * 32, dynamicKeys=[])), encoding="utf-8")
    assert adapter.indexed_characters(source, tmp_path, cancel) == [character]
    assert calls.count(("mount", None, True)) == 1 and calls.count("scan") == 4
    assert KEY.encode() not in index_file.read_bytes()
    assert json.loads(index_file.read_bytes())["changed_inputs"] == ["keys"]

    assert json.loads(index_file.read_bytes())["plans"][character["id"]] is None
    adapter.extract_source_asset(source, character["id"], tmp_path, tmp_path / "updated", cancel)
    assert calls[-3:] == [("mount", None, True), ("build", "updated"), "close"]
    plan = json.loads(index_file.read_bytes())["plans"][character["id"]]
    assert plan["archives"] == [archive]
    assert "rig_archives" not in plan and "rig_digest" not in plan
    assert not any(call[0] == "search" for call in calls)

    def rig_session():
        client = Client(tmp_path / "native")
        client.rig_source = source
        return archive_index.rig_packages(adapter, client, character["id"], cancel)

    drift = False
    packages, fingerprint = rig_session()
    assert set(packages) == {"AnimSequence", "AnimMontage"}
    plan = json.loads(index_file.read_bytes())["plans"][character["id"]]
    assert plan["rig_archives"] == sorted([archive, animation])
    assert calls[-3] == ("mount", plan["rig_archives"], False)
    assert calls.count("scan") == 4 and list(cache.iterdir()) == [index_file]
    drift = True
    with pytest.raises(ValueError, match="did not reproduce"):
        rig_session()
    assert calls.count("scan") == 4
    drift = False
    payload.write_bytes(b"new revision")
    client = Client(tmp_path)
    client.rig_source = source
    with pytest.raises(ValueError, match="source changed"):
        archive_index.verify_source(adapter, client, fingerprint)
    rig_session()
    assert calls.count("scan") == 5 and calls[-3] == ("mount", None, False)
    # A helper-only version change keeps the discovery index.
    monkeypatch.setattr(runtime, "VERSION", runtime.VERSION + "-next")
    assert adapter.indexed_characters(source, tmp_path, cancel) == [character]
    assert calls.count("scan") == 5
    monkeypatch.setattr(runtime, "INDEX_VERSION", runtime.INDEX_VERSION + "-next")
    assert adapter.indexed_characters(source, tmp_path, cancel) == [character]
    assert calls.count("scan") == 6
    assert json.loads(index_file.read_bytes())["changed_inputs"] == ["version"]
    # A catalog from before texture export selection must retrace even with unchanged archives.
    stale = json.loads(index_file.read_bytes())
    with monkeypatch.context() as old:
        old.setattr(archive_index, "SELECTIVE_FORMAT", 4)
        _, stale["fingerprint"], _, stale["inputs"] = archive_index._snapshot(adapter, source)
    stale["plans"][character["id"]] = dict(archives=[archive], digest="0" * 64)
    index_file.write_text(json.dumps(stale), encoding="utf-8")
    adapter.extract_source_asset(source, character["id"], tmp_path, tmp_path / "refresh", cancel)
    assert calls.count("scan") == 7
    assert json.loads(index_file.read_bytes())["changed_inputs"] == ["format"]
    calls.clear()
    assert adapter.rebuild_characters(source, tmp_path, cancel) == [character]
    assert calls == ["scan", "close"]
    assert adapter.cached_characters(source) == [character]


def test_archive_trace_rereads_after_acquiring_process_lock(adapter, tmp_path, monkeypatch):
    from contextlib import contextmanager

    cache = tmp_path / "catalog.json"
    rows = [dict(id=name, meshes=[_mesh(name, "Body01")]) for name in ("Hero01", "Hero02")]
    index = dict(fingerprint="original", characters=rows, plans=dict.fromkeys(row["id"] for row in rows))
    archive_index._publish(cache, index)
    monkeypatch.setattr(archive_index, "_snapshot", lambda *_: (cache, "original", None, {}))
    first = dict(archives=["first.pak"], digest="a" * 64)
    second = dict(archives=["second.pak"], digest="b" * 64)

    @contextmanager
    def transaction():
        # The preceding writer commits immediately before releasing the mutex.
        archive_index._publish(cache, {**index, "plans": {"Hero01": first, "Hero02": None}})
        yield

    monkeypatch.setattr(archive_index.config, "transaction", transaction)
    archive_index.store_plan(adapter, None, index, "Hero02", second, threading.Event())
    assert json.loads(cache.read_bytes())["plans"] == {"Hero01": first, "Hero02": second}


def test_archive_trace_publication_merges_other_characters_and_rejects_stale_writers(adapter, tmp_path, monkeypatch):
    cache = tmp_path / "catalog.json"
    rows = [dict(id=name, meshes=[_mesh(name, "Body01")]) for name in ("Hero01", "Hero02")]
    index = dict(fingerprint="original", characters=rows, plans=dict.fromkeys(row["id"] for row in rows))
    archive_index._publish(cache, index)
    monkeypatch.setattr(archive_index, "_snapshot", lambda adapter, source: (cache, source, None, {}))
    cancel = threading.Event()

    def store(name, archives, source="original"):
        archive_index.store_plan(adapter, source, index, name, dict(archives=archives, digest="a" * 64), cancel)

    store("Hero01", ["first.pak"])
    previous = cache.read_bytes()
    with pytest.raises(ValueError, match="changed"):
        store("Hero01", ["conflict.pak"])
    with pytest.raises(ValueError, match="changed"):
        store("Hero02", ["second.pak"], source="updated")
    with pytest.raises(ValueError, match="incomplete archive trace"):
        store("Hero02", [])
    assert cache.read_bytes() == previous
    store("Hero02", ["second.pak"])
    plans = json.loads(cache.read_bytes())["plans"]
    assert plans["Hero01"]["archives"] == ["first.pak"]
    assert plans["Hero02"]["archives"] == ["second.pak"]


def test_unresolved_animation_import_reports_missing_skeleton(tmp_path):
    metadata = tmp_path / "sequence.json"
    metadata.write_text(json.dumps([dict(Type="AnimSequence", Properties=dict(Skeleton=None))]), encoding="utf-8")
    with pytest.raises(ValueError, match="Skeleton reference"):
        pipeline.sequence(metadata, skeleton="Client/Content/Synthetic/Skeleton")


def test_selective_layout_uses_only_profile_base_and_traced_containers(adapter, tmp_path, monkeypatch):
    base = adapter.spec.selective_mount_base_folders[0]
    patch = adapter.spec.archive_folders[1]
    for name in (base + "/base.pak", patch + "/Used/mesh.utoc", patch + "/Unused/other.pak"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    requests = []
    monkeypatch.setattr(runtime.Client, "call", lambda self, operation, **arguments:
                        requests.append((operation, arguments)) or {"results": []})
    client = archive_runtime.Client(tmp_path / "helper.exe", tmp_path, adapter.spec, adapter.label,
                                    KEY, None, tmp_path, threading.Event())
    with pytest.raises(ValueError, match="does not match"):
        client.configure_archives(["../external.pak"])
    client.configure_archives([patch + "/Used/mesh.utoc"])
    client.search("", "SkeletalMesh", HEROES)
    assert requests[0][1]["traceArchives"] is False
    assert requests[0][1]["archiveSubset"] == [base + "/base.pak", patch + "/Used/mesh.utoc"]


class FakeClient:
    """Answers folder listings and mesh searches like the helper; no game files are read."""

    def __init__(self, folders, meshes):
        self._folders, self._meshes = folders, meshes

    def folders(self, folder):
        return list(self._folders.get(folder, []))

    def search(self, query, kind, under, *, recursive=True):
        assert kind == "SkeletalMesh" and recursive is False
        return [path for path in self._meshes.get(under, []) if query in path]


def test_profile_drives_character_listing_asset_build_and_rig_layout(adapter, tmp_path, monkeypatch):
    body, face, alternate = _mesh("Hero01", "Body01"), _mesh("Hero01", "Face01"), _mesh("Hero01", "Alt01_Body01")
    folder = f"{HEROES}/Hero01/Outfit/Meshes"
    meshes = {folder: [face, body, alternate], f"{HEROES}/Hero02/Outfit/Meshes": [_mesh("Hero02", "Body01")]}
    client = FakeClient({HEROES: ["Hero01", "Hero02", "Empty01"]}, meshes)
    cancel = threading.Event()

    assert adapter.label == "Synthetic Game" and adapter.game_source is True
    # Characters are the root's folders whose profile mesh folder holds meshes; excluded variants are never offered.
    assert adapter.list_characters(client, cancel) == [
        {"id": "Hero01", "meshes": [body, face]}, {"id": "Hero02", "meshes": [_mesh("Hero02", "Body01")]}]

    built = {}
    monkeypatch.setattr(archive_assets, "build_asset",
                        lambda client, character, meshes, payload, cancel, **options: built.update(
                            character=character, meshes=meshes, **options) or {"components": 1})
    adapter.build_asset(client, "Hero01", tmp_path / "asset", cancel)
    assert built == dict(character="Hero01", meshes=[body, face], game="synthetic_archive", spec=adapter.spec,
                         report_format=unreal_archive.REPORT_FORMAT, base_color="BaseMap", opacity_scalar=None)
    with pytest.raises(ValueError, match="Choose a character"):
        adapter.build_asset(client, "../Hero01", tmp_path / "escape", cancel)

    calls = {}
    monkeypatch.setattr(archive_assets, "recorded_character", lambda root, record, game: "Hero01" if game == "synthetic_archive" else None)
    monkeypatch.setattr(pipeline, "build", lambda client, root, record, output, query, progress, cancel, index, *, layout, originals:
                        calls.update(query=query, layout=layout) or ({}, {}))
    adapter.build(client, "root", {}, tmp_path / "output", "typed query", None, cancel)
    layout = calls["layout"]
    # The rig mesh is the profile's pick among the character's meshes, never the user's query.
    assert calls["query"] is None and layout.rig_package == body
    assert (layout.game, layout.search_root, layout.character_root(body)) == ("synthetic_archive", HEROES, folder)
    assert layout.animation_root(body + "_Skeleton") == "Client/Content/Synthetic/Anim/Hero01"
    assert not layout.allow_extra_chains
    assert layout.companions(client, folder) == [body, face] and layout.companion_rest == "skinned"
    assert not (layout.extract_props or layout.shared_layers or layout.structural_fallback or layout.physics_bones or layout.spawn_props)

    meshes[folder].append(_mesh("Hero01", "Extra_Body02"))
    with pytest.raises(ValueError, match="rig mesh"):
        adapter.build(client, "root", {}, tmp_path / "output", "", None, cancel)
    meshes[folder].extend(_mesh("Hero01", f"Part{i}") for i in range(64))
    with pytest.raises(ValueError, match="too many skeletal meshes"):
        adapter.build(client, "root", {}, tmp_path / "output", "", None, cancel)
    monkeypatch.setattr(archive_assets, "recorded_character", lambda root, record, game: None)
    with pytest.raises(ValueError, match="Synthetic Game"):
        adapter.build(client, "root", {}, tmp_path / "output", "", None, cancel)


def test_archive_session_finds_the_install_and_sends_layout_then_key_over_stdin(adapter, tmp_path, monkeypatch):
    # Bundled profiles: an unreal_archive profile is served by the profile-driven adapter, code adapters by their module.
    assert isinstance(backends.backend_for("SVP"), unreal_archive.Adapter)
    assert backends.backend_for("SVP").EXTRACTION == "silver_palace" and backends.backend_for("NTE") is nte
    assert extraction_profile("synthetic_archive").asset_type == "SYNTHETIC"

    spec = adapter.spec
    launcher = tmp_path / "Launcher"
    install = launcher / "Game Install"
    (install / "Synthetic" / "Content" / "Paks").mkdir(parents=True)
    (install / "Synthetic" / "Content" / "Paks" / "base.pak").write_bytes(b"pak")
    (install / "Synthetic" / "Saved" / "Paks" / "Downloaded").mkdir(parents=True)
    (install / "Synthetic" / "Saved" / "Paks" / "Downloaded" / "patch.utoc").write_bytes(b"toc")
    mods = install / "Synthetic" / "Content" / "Paks" / "Mods"
    mods.mkdir()
    (mods / "replacement.utoc").touch()
    (launcher / "Tools").mkdir()
    # The install folder itself, or the folder holding it, is accepted.
    assert archive_runtime.find_root(launcher, spec, "Synthetic Game") == install
    assert adapter.validate_folder(install) == install
    with pytest.raises(ValueError, match="Synthetic Game installation folder"):
        archive_runtime.find_root(launcher / "Tools", spec, "Synthetic Game")
    for index in range(65):
        (launcher / f"Other{index}").mkdir()
    second = launcher / "Second Install" / "Synthetic" / "Content" / "Paks"
    second.mkdir(parents=True)
    (second / "other.ucas").write_bytes(b"payload without a container index")
    assert archive_runtime.find_root(launcher, spec, "Synthetic Game") == install
    (second / "other.pak").write_bytes(b"pak")
    with pytest.raises(ValueError, match="installation folder"):
        archive_runtime.find_root(launcher, spec, "Synthetic Game")  # two installs: never guessed

    requests = []

    def call(self, operation, *, timeout=600, **arguments):
        requests.append((operation, arguments))
        return {"results": []}

    monkeypatch.setattr(runtime.Client, "call", call)
    work = tmp_path / "work"
    client = archive_runtime.Client(tmp_path / "helper.exe", install, spec, "Synthetic Game", KEY, None, work, threading.Event())
    assert set(client.archives) == {"Synthetic/Content/Paks/base.pak", "Synthetic/Saved/Paks/Downloaded/patch.utoc"}
    with pytest.raises(ValueError, match="archive trace"):
        client.configure_archives(["Synthetic/Content/Paks/Mods/replacement.utoc"])
    command = client.command()
    assert command[1:4] == ["--game", "archive", "--root"] and KEY not in " ".join(command)
    client.search("", "SkeletalMesh", HEROES)
    assert [operation for operation, _ in requests] == ["layout", "key", "search"]
    assert requests[0][1] == dict(engine="GAME_UE5_4", contentRoot="Synthetic/Content",
                                  folders=["Synthetic/Content/Paks", "Synthetic/Saved/Paks"], recursive=[False, True], mappings=None,
                                  readContainerSoftReferences=False)
    assert requests[1][1] == dict(key=KEY)
    with pytest.raises(ValueError, match="AES key"):
        archive_runtime.Client(tmp_path / "helper.exe", install, spec, "Synthetic Game", "0x12", None, work, threading.Event())

    manifest = tmp_path / "selected-archive.json"
    dynamic_key = {"guid": "13572468-1357-2468-1357-246813572468", "key": "0x" + "ef" * 32}
    manifest_main = "0x" + "cd" * 32
    manifest.write_text(json.dumps({"mainKey": manifest_main, "dynamicKeys": [dynamic_key]}), encoding="utf-8")
    monkeypatch.setattr(runtime, "ensure_runtime", lambda cancel: tmp_path / "helper.exe")
    requests.clear()
    source = {"path": install, "key": None, "key_manifest": str(manifest)}
    client = adapter.open_source_client(source, work, threading.Event())
    client.search("", "SkeletalMesh", HEROES)
    assert requests[1] == ("key", dict(key=manifest_main, dynamicKeys=[dict(dynamic_key, guid=dynamic_key["guid"].replace("-", ""))]))
    assert dynamic_key["key"] not in " ".join(client.command()) and str(manifest) not in client.command()

    manifest.write_text(json.dumps({"mainKey": manifest_main, "dynamicKeys": [dynamic_key, dynamic_key]}), encoding="utf-8")
    with pytest.raises(ValueError, match="unique container keys") as failure:
        adapter.open_source_client(source, work, threading.Event())
    assert dynamic_key["key"] not in str(failure.value)


def test_bridge_game_source_needs_a_mappings_file_only_when_the_profile_lists_one(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from app.bridge.rig_extraction import RigExtraction
    from app.settings import game_folders, paths
    from core.games.registry import asset_spec

    monkeypatch.setattr(paths, "config_path", lambda: str(tmp_path / "config.json"))
    archive_kind = next(kind for kind in game_folders.GAME_KINDS if asset_spec(kind).unreal_archive is not None)
    install = tmp_path / "ArchiveGame"
    paks = install.joinpath(*asset_spec(archive_kind).unreal_archive.archive_folders[0].split("/"))
    paks.mkdir(parents=True)
    (paks / "base.pak").write_bytes(b"pak")
    nte_paks = tmp_path / "NteGame" / "HT" / "Content" / "Paks"
    nte_paks.mkdir(parents=True)
    (nte_paks / "base.pak").write_bytes(b"pak")
    service = RigExtraction(lambda _: None)

    def grant(kind, folder):
        return service.pick_game(SimpleNamespace(create_file_dialog=lambda *_args, **_options: [str(folder)]), kind, persist=False)

    with pytest.raises(ValueError, match="mappings"):
        service.resolve_source("NTE", grant("NTE", tmp_path / "NteGame")["token"], None, KEY)

    manifest = tmp_path / "selected-archive.json"
    manifest.write_text(json.dumps({"mainKey": KEY, "dynamicKeys": []}), encoding="utf-8")
    game_token = grant(archive_kind, install)["token"]
    with pytest.raises(ValueError, match="native picker"):
        service.resolve_source(archive_kind, game_token, None, None, str(manifest))
    window = SimpleNamespace(create_file_dialog=lambda *_args, **_options: [str(manifest)])
    selected = service.pick_key_manifest(window, archive_kind)
    with pytest.raises(ValueError, match="native picker"):
        service.key_manifest_path("NTE", selected["token"])
    manifest_source = {"path": str(install.resolve()), "mappings": None, "key": None, "key_manifest": str(manifest)}
    assert service.resolve_source(archive_kind, game_token, None, None, selected["token"]) == manifest_source
    game_folders.save_game_source(archive_kind, manifest_source["path"], None, None, key_manifest=manifest_source["key_manifest"])
    assert service.saved_source_values(archive_kind) == manifest_source
    saved = service.saved_source(archive_kind)
    assert saved["keyManifest"]["path"] == str(manifest) and saved["key"] is None and KEY not in repr(saved)
    # An optional mappings file is used once one is saved.
    usmap = tmp_path / "game.usmap"
    usmap.write_bytes(b"\xc4\x30data")
    game_folders.save_game_source(archive_kind, manifest_source["path"], None, str(usmap),
                                  key_manifest=manifest_source["key_manifest"])
    assert service.saved_source_values(archive_kind) == dict(manifest_source, mappings=str(usmap.resolve()))
