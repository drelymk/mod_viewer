"""Profile-driven Unreal archive extraction: a synthetic profile, game folder and helper double."""

import json
import shutil
import threading
from pathlib import Path

import pytest

from app.assets.game_extract import archive_assets, archive_index, archive_runtime, backends, nte, pipeline, runtime, unreal_archive
from core.games.registry import PROFILE_DIRECTORY, extraction_profile, use_profile_directory


KEY = "0x" + "ab" * 32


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
            if not self.selective:
                assert not self.export_dir.exists()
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
        if not client.selective:
            client.export_dir = options["work"]
            (client.export_dir / "metadata.json").write_bytes(b"{}")
        output.mkdir()
        (output / "mesh.bin").write_bytes(b"different" if drift and client.selective else b"mesh")
        return {"components": 1}

    monkeypatch.setattr(adapter, "open_source_client", lambda source, work, cancel: Client(work))
    monkeypatch.setattr(adapter, "list_characters", scan)
    monkeypatch.setattr(adapter, "build_indexed_meshes", build)
    source = {"path": install.parent, "key": None, "key_manifest": manifest}
    cancel = threading.Event()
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
    assert calls == [("mount", None, True), "scan", "close", ("mount", [archive], False), "close",
                     ("mount", [archive], False), "close"]
    drift = True
    with pytest.raises(ValueError, match="did not reproduce"):
        adapter.extract_source_asset(source, character["id"], tmp_path, tmp_path / "mismatch", cancel)
    assert calls[-2:] == [("mount", [archive], False), "close"]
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
    assert calls.count(("mount", None, True)) == calls.count("scan") == 4
    assert KEY.encode() not in index_file.read_bytes()
    assert json.loads(index_file.read_bytes())["changed_inputs"] == ["keys"]

    plan = json.loads(index_file.read_bytes())["plans"][character["id"]]
    assert plan["archives"] == [archive]
    assert plan["rig_archives"] == sorted([archive, animation])

    def rig_session():
        client = Client(tmp_path / "native")
        client.rig_source = source
        return archive_index.rig_packages(adapter, client, character["id"], cancel)

    drift = False
    packages, fingerprint = rig_session()
    assert set(packages) == {"AnimSequence", "AnimMontage"}
    assert calls[-1] == ("mount", plan["rig_archives"], False)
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
    assert calls.count("scan") == 5 and calls[-1] == ("mount", plan["rig_archives"], False)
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
    stale["plans"][character["id"]]["digest"] = "0" * 64
    index_file.write_text(json.dumps(stale), encoding="utf-8")
    adapter.extract_source_asset(source, character["id"], tmp_path, tmp_path / "refresh", cancel)
    assert calls.count("scan") == 7
    assert json.loads(index_file.read_bytes())["changed_inputs"] == ["format"]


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
    assert built == dict(character="Hero01", meshes=[body, face], game="synthetic_archive",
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
