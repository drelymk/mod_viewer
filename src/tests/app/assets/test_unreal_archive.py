"""Profile-driven Unreal archive extraction: a synthetic profile, game folder and helper double."""

import json
import shutil
import threading

import pytest

from app.assets.game_extract import archive_assets, archive_runtime, backends, nte, pipeline, runtime, unreal_archive
from core.games.registry import PROFILE_DIRECTORY, extraction_profile, use_profile_directory


KEY = "0x" + "ab" * 32
HEROES = "Client/Content/Synthetic/Heroes"
ARCHIVE = {
    "engine": "GAME_UE5_4",
    "content_root": "Synthetic/Content",
    "archive_folders": ["Synthetic/Content/Paks", "Synthetic/Saved/Paks"],
    "recursive_archives": True,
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
                     "folder_fields": ["game_folder", "aes_key"], "unreal_archive": ARCHIVE}}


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
    assert calls["query"] == body
    assert (layout.game, layout.search_root, layout.character_root(body)) == ("synthetic_archive", HEROES, folder)
    assert layout.animation_root(body + "_Skeleton") == "Client/Content/Synthetic/Anim/Hero01"
    assert layout.companions(folder) == ("", folder) and layout.companion_rest == "skinned"
    assert not (layout.extract_props or layout.shared_layers or layout.structural_fallback or layout.physics_bones or layout.spawn_props)

    meshes[folder].append(_mesh("Hero01", "Extra_Body02"))
    with pytest.raises(ValueError, match="rig mesh"):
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
    (launcher / "Tools").mkdir()
    # The install folder itself, or the folder holding it, is accepted.
    assert archive_runtime.find_root(launcher, spec, "Synthetic Game") == install
    assert adapter.validate_folder(install) == install
    with pytest.raises(ValueError, match="Synthetic Game installation folder"):
        archive_runtime.find_root(launcher / "Tools", spec, "Synthetic Game")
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
    command = client.command()
    assert command[1:4] == ["--game", "archive", "--root"] and KEY not in " ".join(command)
    client.search("", "SkeletalMesh", HEROES)
    assert [operation for operation, _ in requests] == ["layout", "key", "search"]
    assert requests[0][1] == dict(engine="GAME_UE5_4", contentRoot="Synthetic/Content",
                                  folders=["Synthetic/Content/Paks", "Synthetic/Saved/Paks"], recursive=True, mappings=None)
    assert requests[1][1] == dict(key=KEY)
    with pytest.raises(ValueError, match="AES key"):
        archive_runtime.Client(tmp_path / "helper.exe", install, spec, "Synthetic Game", "0x12", None, work, threading.Event())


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

    source = service.resolve_source(archive_kind, grant(archive_kind, install)["token"], None, KEY)
    assert source == {"path": str(install.resolve()), "mappings": None, "key": KEY}
    game_folders.save_game_source(archive_kind, source["path"], KEY, None)
    assert service.saved_source_values(archive_kind) == source
    with pytest.raises(ValueError, match="mappings"):
        service.resolve_source("NTE", grant("NTE", tmp_path / "NteGame")["token"], None, KEY)
