import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

from app.assets import index as asset_index, shared_animations
from app.assets.game_extract import game_index, gi_index, gi_runtime, pipeline, runtime, wuwa_layout, zzz_index, zzz_runtime
from app.assets.game_extract import shared_library
from app.assets.game_extract.runtime import SearchTruncated
from app.bridge.rig_extraction import RigExtraction
from app.settings import game_folders, paths
from .test_game_extraction import MESH, fixture, psa


@pytest.mark.parametrize("index,reader,subdir", [(gi_index, gi_runtime, "00"), (zzz_index, zzz_runtime, "")])
def test_unity_inventory_reuse_and_mid_scan_change(tmp_path, monkeypatch, index, reader, subdir):
    folder = tmp_path / "game"
    blocks = folder / reader.BLOCK_DIRS[0] / subdir
    blocks.mkdir(parents=True)
    first = blocks / "one.blk"
    first.write_bytes(b"first")
    monkeypatch.setattr(paths, "asset_index_dir", lambda: str(tmp_path / "index"))
    inventories = []
    discover = reader.archives

    def tracked(root):
        files = discover(root)
        inventories.append(files)
        return files

    def scan(files):
        assert files == [first]
        if change:
            (blocks / "two.blk").write_bytes(b"second")
        return []

    monkeypatch.setattr(reader, "archives", tracked)
    change = False
    args = SimpleNamespace(scan_many=scan), folder, lambda *_: None, threading.Event()
    index.build(*args)
    assert inventories == [[first], [first]]
    saved = index.index_path(folder).read_bytes()
    inventories.clear()
    assert index.status(folder)["state"] == "ready"
    assert inventories == [[first]]
    with monkeypatch.context() as cache:
        cache.setattr(index._store, "unpack", lambda *_: pytest.fail("repeated decode"))
        assert index.status(folder)["state"] == "ready"
    change = True
    with pytest.raises(ValueError, match="changed during indexing"):
        index.build(*args)
    assert index.index_path(folder).read_bytes() == saved
    assert index.status(folder)["state"] == "stale"


def game_folder(tmp_path):
    paks = tmp_path / "game/Client/Content/Paks"
    paks.mkdir(parents=True)
    (paks / "data.pak").write_bytes(b"fixture archive")
    return tmp_path / "game", paks


class IndexClient:
    """Role root is too broad, so the index must recurse through its folders."""

    def __init__(self, work):
        self.work = work
        self.searches = []

    def close(self):
        pass

    def search(self, query, kind, under, *, recursive=True):
        assert kind == "SkeletalMesh"
        self.searches.append(under)
        if under == wuwa_layout.ROLE_ROOT and recursive:
            raise SearchTruncated("too broad")
        return {wuwa_layout.ROLE_ROOT + "/BodyType01": [MESH, MESH + "Other"]}.get(under, [])

    def folders(self, folder):
        return ["BodyType01"] if folder == wuwa_layout.ROLE_ROOT else []

    def batch(self, kind, packages, destination, format=None):
        destination.mkdir(parents=True, exist_ok=True)
        result = {}
        for package in packages:
            file = destination / (package.rsplit("/", 1)[-1] + ".json")
            sections = [dict(NumVertices=3, NumTriangles=1)] if package == MESH else []
            file.write_text(json.dumps([dict(Type="SkeletalMesh", LODModels=[dict(Sections=sections)])]))
            result[package] = dict(state="completed", rootFiles=[str(file)], failures=[])
        return result


def test_index_lifecycle_storage_staleness_and_invalid_files(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "asset_index_dir", lambda: str(tmp_path / "asset-index"))
    game, paks = game_folder(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    assert game_index.status(game) == dict(state="missing", meshes=0)
    client, progress = IndexClient(work), []
    monkeypatch.setattr(game_index, "BATCH_SIZE", 1)
    previous = []
    export = client.batch

    def batch(kind, packages, destination):
        assert not any(path.exists() for path in previous)
        previous.append(destination)
        return export(kind, packages, destination)

    client.batch = batch
    index, count = game_index.build(client, game, lambda *row: progress.append(row), threading.Event())
    assert len(previous) == 2 and not previous[-1].exists()
    assert count == 1 and index.shapes(MESH) == {(3, 3)} and MESH + "Other" not in index.meshes
    assert progress[-1] == ("index", 2, 2)
    file = game_index.index_path(game)
    assert file.parent == tmp_path / "asset-index" and file.name.startswith("game-wwmi-")
    assert game_index.status(game) == dict(state="ready", meshes=1)
    assert game_index.ensure(None, game, lambda *_: None, threading.Event()).search("model", wuwa_layout.ROLE_ROOT) == [MESH]
    (paks / "data.pak").write_bytes(b"updated fixture archive")
    assert game_index.status(game)["state"] == "stale"
    file.write_text("{not json")
    assert game_index.status(game)["state"] == "stale"
    file.write_text(json.dumps(dict(format=1, fingerprint="x", meshes={"Outside/Path": []})))
    assert game_index.status(game)["state"] == "stale"
    game_index.remove(game)
    game_index.remove(game)
    assert game_index.status(game)["state"] == "missing"


def test_index_replaces_native_mesh_lookup_without_changing_the_result(tmp_path):
    root, _, record, client, _ = fixture(tmp_path)
    searched = []
    original = client.search
    client.search = lambda query, kind, under: searched.append(kind) or original(query, kind, under)
    index = game_index.GameIndex({MESH: [[3, 3]], MESH + "Decoy": [[9, 9]]})
    result, _ = pipeline.build(client, str(root), record, tmp_path / "output", "Unrelated Name", lambda *_: None, threading.Event(), index, layout=wuwa_layout.LAYOUT)
    assert result["bones"] == 2 and result["unmatched_components"] == 0
    assert "SkeletalMesh" not in searched


@pytest.mark.parametrize("failure", ["search", "export", "metadata"])
def test_incomplete_index_never_becomes_ready_and_preserves_native_discovery(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(paths, "asset_index_dir", lambda: str(tmp_path / "asset-index"))
    root, _, record, client, _ = fixture(tmp_path)
    game, _ = game_folder(tmp_path)
    search = client.search
    index_client = IndexClient(client.work)
    indexed_search = index_client.search

    def direct_search(query, kind, under, *, recursive=True):
        if under == wuwa_layout.ROLE_ROOT and not recursive:
            return [MESH + "Direct"]
        return indexed_search(query, kind, under, recursive=recursive)

    index_client.search = direct_search
    assert MESH + "Direct" in runtime.list_packages(index_client, "SkeletalMesh", wuwa_layout.ROLE_ROOT, threading.Event())

    def incomplete_search(query, kind, under, *, recursive=True):
        if under == wuwa_layout.ROLE_ROOT + "/BodyType01":
            raise SearchTruncated("Incomplete direct game search.")
        return direct_search(query, kind, under, recursive=recursive)

    if failure == "search":
        index_client.search = incomplete_search
    else:
        batch = index_client.batch

        def incomplete_batch(kind, packages, destination):
            files = batch(kind, packages, destination)
            if failure == "export":
                files[MESH] = dict(state="failed", rootFiles=[], failures=["Export failed."])
            else:
                Path(files[MESH]["rootFiles"][0]).write_text("{invalid metadata")
            return files

        index_client.batch = incomplete_batch
    with pytest.raises(ValueError, match="[Ii]ncomplete"):
        game_index.ensure(index_client, game, lambda *_: None, threading.Event())
    assert game_index.status(game)["state"] == "missing"
    # Extraction's existing no-index path still proves meshes omitted by the failed scan.
    client.search = search
    result, _ = pipeline.build(client, str(root), record, tmp_path / "output", "", lambda *_: None, threading.Event(), layout=wuwa_layout.LAYOUT)
    assert result["bones"] == 2 and result["unmatched_components"] == 0


def test_picked_game_updates_settings_and_index_job_uses_it(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "config_path", lambda: str(tmp_path / "config.json"))
    monkeypatch.setattr(paths, "asset_index_dir", lambda: str(tmp_path / "asset-index"))
    game, _ = game_folder(tmp_path)
    service = RigExtraction(lambda _: None)
    assert "error" in service.start_index("WWMI")
    assert service.index_status("WWMI") == dict(state="none", meshes=0)
    service.pick_game(SimpleNamespace(create_file_dialog=lambda *_: [str(game)]), "WWMI")
    assert game_folders.load_game_folders()["WWMI"] == str(game.resolve())
    assert service.index_status("WWMI")["state"] == "missing"
    monkeypatch.setattr("app.assets.game_extract.runtime.ensure_runtime", lambda cancel: "tool.exe")
    monkeypatch.setattr("app.assets.game_extract.runtime.Client", lambda executable, folder, work, cancel: IndexClient(work))
    grants = dict(service._games)
    job = service.start_index("WWMI")["job_id"]
    deadline = time.monotonic() + 5
    while service.status(job)["status"] == "running" or service._active:
        assert time.monotonic() < deadline
        time.sleep(.01)
    assert service.status(job)["status"] == "complete" and service.status(job)["result"] == {"meshes": 1}
    assert service.index_status("WWMI") == dict(state="ready", meshes=1)
    assert service._games == grants


def test_runtime_folder_listing_rejects_path_like_names(tmp_path):
    client = runtime.Client.__new__(runtime.Client)
    client.call = lambda *_arguments, **_options: dict(folders=["BodyType01", "../escape"])
    try:
        client.folders("Client/Content")
    except ValueError:
        return
    raise AssertionError("path-like folder names must be rejected")


SHARED_SET = wuwa_layout.ROLE_ROOT + "/BodyType01/BaseAnim"
SHARED_CLIP = SHARED_SET + "/Walk01"
SHARED_SKELETON = wuwa_layout.ROLE_ROOT + "/BodyType01/Character02/Skin01/Model/Skeleton02"
SHARED_BONES = [dict(name="Root", parent=-1, translation=[0, 0, 0], rotation=[0, 0, 0, 1]),
                dict(name="Secondary01", parent=0, translation=[1, 2, 3], rotation=[0, 0, 0, 1])]


class SharedClient:
    """One body-type set on its own source skeleton."""

    def __init__(self, work):
        self.work, self.revision, self.batches = work, 1, []
        self.exports = []

    def folders(self, folder):
        return {wuwa_layout.ROLE_ROOT: ["BodyType01"],
                wuwa_layout.ROLE_ROOT + "/BodyType01": ["BaseAnim", "Character02"]}.get(folder, [])

    def search(self, query, kind, under, *, recursive=True):
        if kind == "SkeletalMesh":
            return []
        assert kind == "AnimSequence"
        return [SHARED_CLIP] if under == SHARED_SET else []

    def export(self, kind, package, destination, format=None):
        assert (kind, package) == ("json", SHARED_SKELETON)
        destination.mkdir(parents=True, exist_ok=True)
        file = destination / "Skeleton02.json"
        file.write_text(json.dumps([dict(Type="Skeleton", Properties=dict(BoneTree=[
            dict(TranslationRetargetingMode="EBoneTranslationRetargetingMode::Animation")]),
            ReferenceSkeleton=dict(
                FinalRefBoneInfo=[dict(Name=bone["name"], ParentIndex=bone["parent"]) for bone in SHARED_BONES],
                FinalRefBonePose=[dict(Translation=dict(zip("XYZ", bone["translation"])),
                                       Rotation=dict(zip("XYZW", bone["rotation"])),
                                       Scale3D=dict(X=1, Y=1, Z=1)) for bone in SHARED_BONES]))]))
        return [file]

    def batch(self, kind, packages, destination, format=None):
        assert packages == [SHARED_CLIP]
        assert not any(path.exists() for path in self.exports)
        self.exports.append(destination)
        self.batches.append(kind)
        destination.mkdir(parents=True, exist_ok=True)
        if kind == "anim":
            file = destination / "Walk01.psa"
            file.write_bytes(psa(SHARED_BONES, [(0, 0, frame, 0, 0, 0, 1) for frame in range(2) for _bone in SHARED_BONES]))
        else:
            file = destination / "Walk01.json"
            file.write_text(json.dumps([dict(Type="AnimSequence", Name="Walk01", Properties=dict(
                Skeleton=dict(ObjectPath=SHARED_SKELETON + ".Skeleton02"), NumFrames=2, SequenceLength=1,
                RawDataGuid=self.revision, TrackToSkeletonMapTable=[dict(BoneTreeIndex=0), dict(BoneTreeIndex=1)]))]))
        return {SHARED_CLIP: dict(state="completed", rootFiles=[str(file)], failures=[])}


def test_index_stage_extracts_shared_body_type_libraries_once_per_game_version(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "asset_index_dir", lambda: str(tmp_path / "asset-index"))
    root, _, _, _, _ = fixture(tmp_path)
    game, _ = game_folder(tmp_path)
    work = tmp_path / "index-work"
    work.mkdir()
    client, progress = SharedClient(work), []
    game_index.build(client, game, lambda *row: progress.append(row), threading.Event(), roots=[str(root)])
    assert ("shared", 1, 1) in progress
    assert not any(path.exists() for path in client.exports)
    shared = root / shared_animations.DIRECTORY
    [directory] = list(shared.iterdir())
    library = shared_animations.read_library(str(directory))
    assert library["label"] == "BaseAnim" and [clip["name"] for clip in library["clips"]] == ["Walk01"]
    assert directory.name.startswith("BodyType01-BaseAnim-")
    # The root's shared directory is not an Asset and is not counted as a skipped one.
    stats = asset_index.build_index("WWMI", str(root))["stats"]
    assert stats["assetCount"] == 1 and stats["skippedCount"] == 0

    # An unchanged game version reuses the installed library without converting again.
    client.batches.clear()
    game_index.build(client, game, lambda *_: None, threading.Event(), roots=[str(root)])
    assert client.batches == ["json"]
    # Changed game metadata replaces the library in place, leaving no staging or retired copies.
    previous = json.loads((directory / "manifest.json").read_text())["fingerprint"]
    client.revision = 2
    game_index.build(client, game, lambda *_: None, threading.Event(), roots=[str(root)])
    assert "anim" in client.batches and [item.name for item in shared.iterdir()] == [directory.name]
    assert json.loads((directory / "manifest.json").read_text())["fingerprint"] != previous


@pytest.mark.parametrize("backend,field", [("gi", "GiBlocks"), ("zzz", "ZzzBlocks")])
def test_unity_block_directories_match_native_contract(backend, field):
    import re
    from core.games.extraction import _UNITY_BLOCKS, parse_extraction_paths
    from core.games.registry import extraction_profile

    native = Path(__file__).resolve().parents[4] / "native/zzz-extract/Program.cs"
    paths = native.read_text(encoding="utf-8").split(f"string[] {field} =", 1)[1].split(";", 1)[0]
    expected = tuple(re.findall(r'"([^"]+)/"', paths))
    from app.assets.game_extract import gi_runtime, zzz_runtime
    runtime = gi_runtime if backend == "gi" else zzz_runtime
    assert expected == _UNITY_BLOCKS[backend] == extraction_profile(backend).asset.extraction_paths["block_dirs"]
    assert runtime.BLOCK_DIRS == expected
    raw = dict(extraction=backend, extraction_paths=dict(block_dirs=["Sample/Base", "Sample/Update"]))
    if backend == "gi":
        raw["extraction_paths"]["unsupported_data"] = "Sample"
    with pytest.raises(ValueError, match="native block"):
        parse_extraction_paths(raw, "sample")


@pytest.fixture
def library_install(tmp_path):
    shared = tmp_path / shared_animations.DIRECTORY
    target, new = shared / "library", tmp_path / "converted"
    target.mkdir(parents=True)
    new.mkdir()
    (target / "clip").write_bytes(b"old")
    (new / "clip").write_bytes(b"new")
    return target, new


@pytest.mark.parametrize("restore_fails", [False, True])
def test_library_promotion_failure_preserves_original(library_install, tmp_path, monkeypatch, restore_fails):
    target, new = library_install
    rename = Path.rename

    def fail_promotion(path, destination):
        if destination == target and (restore_fails or path.name.startswith(".staging-")):
            raise OSError("injected rename failure")
        return rename(path, destination)

    monkeypatch.setattr(Path, "rename", fail_promotion)
    with pytest.raises(ValueError if restore_fails else OSError) as error:
        shared_library._install(target.parent, target.name, new)
    assert not list(target.parent.glob(".staging-*"))
    if restore_fails:
        assert not target.exists()
        recovery, = target.parent.glob(".recovery-*")
        assert str(recovery) in str(error.value)
        monkeypatch.setattr(shared_library, "_sets", lambda *_: [])
        shared_library.build(SimpleNamespace(work=tmp_path), [tmp_path], lambda *_: None, None)
        assert (recovery / "clip").read_bytes() == b"old"
    else:
        assert (target / "clip").read_bytes() == b"old"


def test_library_cleanup_failure_leaves_new_library_installed(library_install, monkeypatch):
    target, new = library_install
    rmtree = shared_library.shutil.rmtree

    def locked_recovery(path, **kwargs):
        if path.name.startswith(".recovery-"):
            assert kwargs["ignore_errors"]
            return
        rmtree(path, **kwargs)

    monkeypatch.setattr(shared_library.shutil, "rmtree", locked_recovery)
    shared_library._install(target.parent, target.name, new)
    assert (target / "clip").read_bytes() == b"new"
    recovery, = target.parent.glob(".recovery-*")
    assert (recovery / "clip").read_bytes() == b"old"


@pytest.mark.parametrize("action", ["cancel", "change"])
def test_final_library_step_invalidates_game_index(tmp_path, monkeypatch, action):
    game, _ = game_folder(tmp_path)
    index = tmp_path / "index.json"
    index.write_bytes(b"previous")
    cancel = threading.Event()
    version = [1]
    monkeypatch.setattr(game_index, "index_path", lambda _: index)
    monkeypatch.setattr(game_index, "fingerprint", lambda _: version[0])
    monkeypatch.setattr(game_index, "list_packages", lambda *_: [])

    def finish(*_):
        if action == "cancel":
            cancel.set()
        else:
            version[0] += 1

    monkeypatch.setattr(game_index.shared_library, "build", finish)
    with pytest.raises(ValueError, match="cancelled|changed"):
        game_index.build(None, game, lambda *_: None, cancel)
    assert index.read_bytes() == b"previous"
    cancel.clear()
    monkeypatch.setattr(game_index.shared_library, "build", lambda *_: None)
    game_index.build(None, game, lambda *_: None, cancel)
    assert json.loads(index.read_bytes())["fingerprint"] == version[0]


_BAD_UNITY_ROWS = [
    {"file_ordinal": 4096}, {"offset": -1}, {"path_id": True},
    {"shape": [[1, -1]]}, {"cab": "x" * 257},
]


def _unity_row():
    return dict(type="Mesh", name="Mesh", block="block", offset=0, file_ordinal=0,
                path_id=1, cab="file", shape=[[1, 3]])


@pytest.mark.parametrize("change", _BAD_UNITY_ROWS)
def test_shared_unity_row_bounds(change):
    from app.assets.game_extract import unity_index

    assert unity_index.valid_row(_unity_row(), ("Mesh",))
    assert not unity_index.valid_row({**_unity_row(), **change}, ("Mesh",))


@pytest.mark.parametrize("index", [gi_index, zzz_index])
def test_unity_adapters_reject_invalid_rows(index):
    assert index.valid_rows([_unity_row()])
    assert not index.valid_rows([{**_unity_row(), "path_id": True}])
