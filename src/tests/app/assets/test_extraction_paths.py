import pytest

from app.assets.game_extract import (
    game_index, gi_runtime, nte_layout, nte_physics, nte_props, nte_runtime, runtime, wuwa_props, zzz_runtime,
)


@pytest.mark.parametrize("resolve, candidates, suffix", [
    (runtime.find_paks, ("Client/Content/Paks", "Content/Paks", "."), "base.utoc"),
    (nte_runtime.find_content, ("Client/WindowsNoEditor/HT/Content", "WindowsNoEditor/HT/Content", "HT/Content", "."),
     "Paks/base.pak"),
])
def test_install_priority_and_fallback(tmp_path, resolve, candidates, suffix):
    for path in reversed(candidates):
        candidate = tmp_path / path
        archive = candidate / suffix
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.touch()
        assert resolve(tmp_path) == candidate.resolve()


@pytest.mark.parametrize("resolve, linked, message", [
    (runtime.find_paks, "Content/Paks", "game folder containing"),
    (nte_runtime.find_content, "PatchPaks", "remain inside"),
    (zzz_runtime.validate_folder, zzz_runtime.BLOCK_DIRS[0], "linked directories"),
    (gi_runtime.validate_folder, gi_runtime.BLOCK_DIRS[0], "linked directories"),
])
def test_archive_directories_cannot_escape_picker_root(tmp_path, resolve, linked, message):
    root = tmp_path / "selected"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "base.pak").touch()
    (outside / "base.blk").touch()
    link = root / linked
    link.parent.mkdir(parents=True)
    if resolve is nte_runtime.find_content:
        (root / "Paks").mkdir()
        (root / "Paks/base.pak").touch()
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        winapi = pytest.importorskip("_winapi")
        try:
            winapi.CreateJunction(str(outside), str(link))
        except OSError:
            pytest.skip("Links are unavailable.")
    with pytest.raises(ValueError, match=message):
        resolve(root)


@pytest.mark.parametrize("module, data, blocks", [
    (gi_runtime, "GenshinImpact_Data", "AssetBundles/blocks"),
    (zzz_runtime, "ZenlessZoneZero_Data", "Blocks"),
])
def test_block_paths_match_native_reader(module, data, blocks):
    assert module.BLOCK_DIRS == tuple(f"{data}/{tier}/{blocks}" for tier in ("StreamingAssets", "Persistent"))


def test_unreal_search_roots_preserve_namespace_and_folder_boundaries():
    assert wuwa_props.CHARACTER_ROOT == "Client/Content/Aki/Character/"
    assert game_index.SCAN_ROOTS == (wuwa_props.CHARACTER_ROOT + "Role", wuwa_props.CHARACTER_ROOT + "Prop/RoleProp")
    assert nte_layout.LAYOUT.search_root == "Client/Content/Characters/Player"
    assert nte_layout.LAYOUT.extra_search_roots == ("Client/Content/Maps_4N/Characters/Player",)
    assert nte_physics.PHYSICS_ROOT == "Client/Content/Characters/AnimInterface/Physics"
    assert nte_props.WEAPON_FOLDER == "Client/Content/Blueprints/Weapon/Player/"
    assert nte_props.CHARACTER_BLUEPRINTS == "Client/Content/Blueprints/Character/Player/"
