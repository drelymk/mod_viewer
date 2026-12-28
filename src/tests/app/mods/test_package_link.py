"""Linking the characters a package mod replaces to extracted Assets by recorded source."""

import json

import pytest

from app.mods import package_modules
from app.mods.package_modules import extraction_source
from app.mods.package_modules.models import PackageContainer, PackageSet
from core.package_mods.package_id import package_id
from core.package_mods.iostore import TocIndex
from core.games.registry import game_profile
from app.mods.package_modules.package_resolver import resolve
from app.mods.package_modules.unreal_iostore import DiscoverySnapshot
from core.mod_source import DirectoryModSource

ROOT = "Client/Content/Characters/Player"


def _write_asset(root, name, character, meshes):
    geometry = []
    for number, mesh in enumerate(meshes):
        folder = root / name / f"object{number}"
        folder.mkdir(parents=True)
        (folder / "Metadata.json").write_text(json.dumps(
            {"source": {"game": "nte", "character": character, "mesh": mesh}}), encoding="utf-8")
        geometry.append({"hash": f"{number:08x}", "metadata": f"{name}/object{number}/Metadata.json"})
    return {"path": name, "geometry": geometry}


@pytest.fixture
def registry(tmp_path, monkeypatch):
    folders = {}
    monkeypatch.setattr(extraction_source.game_folders, "load_game_folders", lambda: {"NTE": str(tmp_path)})
    monkeypatch.setattr(extraction_source.game_folders, "load_game_source", lambda *_: pytest.fail("Unexpected game access"))

    def register(root, records, enabled=True, characters=None):
        folders[str(root)] = {"type": "NTE", "path": str(root), "enabled": enabled}
        monkeypatch.setitem(indexes, str(root), {"assets": records})
        monkeypatch.setattr(extraction_source.backends.require_backend("NTE"), "preview_characters",
                            lambda source: characters or [])

    indexes = {}
    monkeypatch.setattr(extraction_source.asset_folders, "load_registry", lambda: list(folders.values()))
    monkeypatch.setattr(extraction_source.asset_index, "load_index", lambda _type, root: indexes[root])
    extraction_source._sources.clear()
    return register


def _package_set(*packages, enabled=True):
    container = PackageContainer("mod_P.utoc", None, None, enabled, tuple(packages))
    return PackageSet((container,), ())


def _link(package_set):
    return package_modules.resolve("nte", "asset_link").link(package_set, "nte")


def test_characters_link_by_recorded_source_and_stay_visible_when_unproven(tmp_path, registry):
    root = tmp_path / "assets"
    hero_mesh = f"{ROOT}/Hero/Mesh/Hero_skin"
    registry(root, [
        _write_asset(root, "Hero", "Hero", [hero_mesh]),
        _write_asset(root, "Cloth", "Cloth", [f"{ROOT}/Cloth/Mesh/Cloth_skin"]),
    ])
    plan = _link(_package_set(
        f"{ROOT}/Hero/Mesh/hero_SKIN",           # replaces Hero's mesh (path case differs)
        f"{ROOT}/Cloth/Materials/Skin",          # texture-only change of an extracted character
        f"{ROOT}/Stranger/Mesh/Stranger_skin",   # no extracted Asset
        "Client/Content/Common_ter/Thing"))      # outside the player roots selects nothing

    assert [(item.id, item.replaced_mesh, item.asset and item.asset.path) for item in plan.characters] == [
        ("Hero", True, "Hero"), ("Cloth", False, "Cloth"), ("Stranger", False, None)]
    assert plan.characters[0].asset.root == str(root) and plan.characters[0].asset.asset_type == "NTE"
    assert plan.characters[2].warnings == ({"code": "no_asset", "character": "Stranger"},)


def test_a_package_labeled_outside_the_player_root_is_relabeled_only_by_its_id(tmp_path, registry):
    root = tmp_path / "assets"
    registry(root, [_write_asset(root, "Hero", "Hero", [f"{ROOT}/Hero/Mesh/Hero_skin"])])
    proven, unrelated = "Client/Content/Characters/Hero/Mesh/Hero_skin", "Client/Content/Characters/Other/Mesh/Other_skin"
    # Packed without every folder of the root: labeled straight below the content root.
    shallow = "Client/Content/Hero/Mesh/Hero_hat"
    suffix = "Client/Content/Player/Hero/Mesh/Accessory"
    paths = (proven, unrelated, shallow, suffix)
    toc = TocIndex(8, tuple(path.replace("Client/", "HT/") + ".uasset" for path in paths),
        (package_id("/Game/Characters/Player/Hero/Mesh/Hero_skin"), package_id("/Game/Elsewhere/Mesh/Other_skin"),
         package_id("/Game/Characters/Player/Hero/Mesh/Hero_hat"),
         package_id("/Game/Characters/Player/Hero/Mesh/Accessory")))

    packages, ids, outside, resolved = resolve(DiscoverySnapshot(DirectoryModSource(str(tmp_path))), None, toc,
                                                game_profile("nte").asset.package_mods)
    assert outside == 1  # The unrelated label has a contradictory id and no verified replacement.
    container = PackageContainer("mod_P.utoc", None, None, True, packages, ids, resolved)
    plan = _link(PackageSet((container,), ()))

    assert [(item.id, item.replaced_mesh, item.asset and item.asset.path) for item in plan.characters] == [("Hero", True, "Hero")]
    assert plan.package_set.containers[0].packages == (
        f"{ROOT}/Hero/Mesh/Hero_skin", f"{ROOT}/Hero/Mesh/Hero_hat", f"{ROOT}/Hero/Mesh/Accessory")
    assert plan.package_set.containers[0].resolved_packages == packages


def test_two_matching_assets_are_ambiguous_and_disabled_folders_are_ignored(tmp_path, registry):
    first, second, off = tmp_path / "a", tmp_path / "b", tmp_path / "off"
    mesh = f"{ROOT}/Hero/Mesh/Hero_skin"
    # A character list that does not name Hero never hides a character that Assets do name.
    registry(first, [_write_asset(first, "Hero", "Hero", [mesh])], characters=[{"id": "other"}])
    registry(second, [_write_asset(second, "Hero2", "Hero", [mesh])])
    registry(off, [_write_asset(off, "Hero3", "Hero", [mesh])], enabled=False)

    plan = _link(_package_set(mesh))

    assert [item.id for item in plan.characters] == ["Hero"] and plan.characters[0].asset is None
    assert plan.characters[0].warnings == ({"code": "ambiguous_link", "character": "Hero"},)


def test_manager_status_does_not_filter_characters(tmp_path, registry):
    registry(tmp_path / "assets", [])
    disabled = _package_set(f"{ROOT}/Hero/Mesh/Hero_skin", enabled=False).containers
    preview = _link(PackageSet(disabled, ()))
    assert [item.id for item in preview.characters] == ["Hero"]
    active = _package_set(f"{ROOT}/Other/Mesh/Body").containers
    mixed = _link(PackageSet(active + disabled, ()))
    assert [item.id for item in mixed.characters] == ["Hero", "Other"]


def test_non_character_folders_are_dropped_only_when_the_game_list_is_known(tmp_path, registry):
    root = tmp_path / "assets"
    packages = (f"{ROOT}/Hero/Mesh/Hero_skin", f"{ROOT}/Variant/Hero_Down")
    registry(root, [], characters=[{"id": "hero", "meshes": [packages[0]]}])
    assert [item.id for item in _link(_package_set(*packages)).characters] == ["Hero"]

    # Without the game's character list nothing can be told apart, so every candidate stays.
    registry(root, [])
    assert [item.id for item in _link(_package_set(*packages)).characters] == ["Hero", "Variant"]


def test_shared_package_replacements_link_by_full_asset_dependency(tmp_path, registry):
    root = tmp_path / "assets"
    record = _write_asset(root, "Hero", "Hero", [f"{ROOT}/Hero/Mesh"])
    material = "Client/Content/Shared/Material"
    texture = "Client/Content/Shared/Diffuse"
    file = root / record["geometry"][0]["metadata"]
    metadata = json.loads(file.read_text(encoding="utf-8"))
    metadata["components"] = [{"unreal": {"material": material, "textures": {"BaseColor": texture}}}]
    file.write_text(json.dumps(metadata), encoding="utf-8")
    registry(root, [record])
    assert not _link(_package_set("Client/Content/Other/Diffuse")).characters
    assert _link(_package_set(texture, enabled=False)).characters == _link(_package_set(texture)).characters
    for package in (material, texture.upper()):
        character, = _link(_package_set(package)).characters
        assert character.asset.path == "Hero" and not character.replaced_mesh
