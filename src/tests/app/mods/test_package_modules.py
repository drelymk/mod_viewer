"""Package-mod modules: registry contract and the IoStore package index."""

import struct

import pytest

from app.mods import package_modules
from app.mods.package_modules import UnsupportedPackageMod
from core.games import modules as game_modules
from core.games.registry import game_profile, game_profiles
from core.mod_source import DirectoryModSource
from core.package_mods.package_id import package_id
from tests.support.package_mods import write_container

CONTENT = "HT/Content/"
FILES = [f"{CONTENT}Characters/Player/Hero/Hero.uasset", f"{CONTENT}Characters/Player/Hero/Hero.uexp",
         f"{CONTENT}Characters/Player/Hero/Materials/Skin.uasset", "HT/Plugins/Extra.bin"]


def _spec():
    return game_profile("nte").asset.package_mods


def test_every_listed_module_is_implemented_and_every_profile_resolves():
    assert package_modules.registered_modules() == dict(game_modules.PIPELINES["load_package_mod"])
    defaults = game_modules.DEFAULT_MODULES["load_package_mod"]
    for game in [profile.id for profile in game_profiles()] + ["unknown", None]:
        for slot in game_modules.LOAD_PACKAGE_MOD_SLOTS:
            module = package_modules.resolve(game, slot)
            selected = game_profile(game).modules["load_package_mod"][slot] if game_profile(game) else defaults[slot]
            assert module is package_modules._registry[slot][selected]


def test_unsupported_games_resolve_to_none_modules_that_refuse():
    index = package_modules.resolve("unknown", "package_index")
    assert index.detect(None, None) is False
    with pytest.raises(UnsupportedPackageMod):
        index.index(None, None)
    with pytest.raises(UnsupportedPackageMod):
        package_modules.resolve(None, "asset_link").link(None, None)
    with pytest.raises(UnsupportedPackageMod):
        package_modules.resolve("unknown", "model_build").build(None, None, cancel=None, progress=None)


@pytest.mark.parametrize(("stem", "valid"), [
    ("Characters/Player/Hero/Mesh", True),
    ("Characters/Player/Hero/Mesh", False),
    ("Other/Hero/Mesh", True),
])
def test_content_relative_index_requires_player_root_and_matching_id(tmp_path, stem, valid):
    module = package_modules.resolve("nte", "package_index")
    toc = write_container(tmp_path, "sample", [stem + ".uasset"], entry_count=1)
    with toc.open("r+b") as stream:
        stream.seek(144)
        stream.write(struct.pack("<Q", package_id("/Game/" + stem) if valid else 0))
    source = DirectoryModSource(str(tmp_path))
    expected = ("Client/Content/" + stem,) if valid and stem.startswith("Characters/") else ()
    assert module.detect(source, _spec()) == bool(expected)
    item = module.index(source, _spec()).containers[0]
    assert item.packages == item.resolved_packages == expected


def test_iostore_index_lifecycle(tmp_path):
    module = package_modules.resolve("nte", "package_index")
    mod = tmp_path / "mod"
    write_container(mod, "alpha_P", FILES)
    write_container(mod, "beta_P", [f"{CONTENT}Characters/Player/Other/Other.uasset"], pak="disabled")
    source = DirectoryModSource(str(mod))

    assert module.detect(source, _spec())
    found = module.index(source, _spec())
    assert [(item.name, item.enabled) for item in found.containers] == [
        ("alpha_P.utoc", True), ("beta_P.utoc", False)]
    assert found.containers[0].packages == (
        "Client/Content/Characters/Player/Hero/Hero",
        "Client/Content/Characters/Player/Hero/Materials/Skin")
    assert {warning["code"] for warning in found.warnings} == {"outside_content_root"}


def test_iostore_index_rejects_conflicts_and_unusable_folders(tmp_path):
    module = package_modules.resolve("nte", "package_index")
    mod = tmp_path / "mod"
    write_container(mod, "alpha_P", FILES)
    write_container(mod, "beta_P", FILES)
    with pytest.raises(ValueError, match="alpha_P.utoc and beta_P.utoc"):
        module.index(DirectoryModSource(str(mod)), _spec())

    disabled = tmp_path / "off"
    write_container(disabled, "gamma_P", FILES, pak="disabled")
    assert module.detect(DirectoryModSource(str(disabled)), _spec())
    source = DirectoryModSource(str(disabled))
    preview = module.index(source, _spec())
    assert not preview.containers[0].enabled
    write_container(disabled, "second_P", FILES)
    with pytest.raises(ValueError, match="replace the same package"):
        module.index(source, _spec())

    empty = tmp_path / "empty"
    empty.mkdir()
    assert not module.detect(DirectoryModSource(str(empty)), _spec())
    foreign = tmp_path / "foreign"
    write_container(foreign, "delta_P", ["Other/Content/Thing.uasset"])
    assert not module.detect(DirectoryModSource(str(foreign)), _spec())
    encrypted = tmp_path / "encrypted"
    write_container(encrypted, "echo_P", FILES, flags=8 | 2)
    assert not module.detect(DirectoryModSource(str(encrypted)), _spec())
    with pytest.raises(ValueError, match="No readable"):
        module.index(DirectoryModSource(str(encrypted)), _spec())


def test_detection_shares_container_facts_only_within_one_request(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.bridge.package_mod_preview import PackageModPreview
    from app.mods.package_modules import unreal_iostore as io
    from app.mods.package_modules.models import validate_containers
    from app.mods.package_modules import standalone
    from unittest.mock import Mock

    preview = PackageModPreview(SimpleNamespace(mod_folder=lambda path: path), None)
    walk, read = Mock(wraps=io.find_containers), Mock(wraps=io.read_toc)
    monkeypatch.setattr(io, "find_containers", walk)
    monkeypatch.setattr(io, "read_toc", read)
    assert preview.detect(str(tmp_path)) is None
    assert (walk.call_count, read.call_count) == (1, 0)
    write_container(tmp_path, "sample", ["Example/Content/Part.uasset"])
    source, profile = preview.detect(str(tmp_path))
    assert profile is None
    plan = standalone.plan_for(source)
    assert (walk.call_count, read.call_count) == (2, 1)
    write_container(tmp_path, "another", FILES)
    source, profile = preview.detect(str(tmp_path))
    result = io.IoStorePackageIndex().index(source, profile.asset.package_mods)
    assert (walk.call_count, read.call_count) == (3, 3)
    validate_containers(result.containers)
    plan.package_set.containers[0].toc.write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed"):
        validate_containers(result.containers)
    with pytest.raises(ValueError, match="changed"):
        io.IoStorePackageIndex().index(source, profile.asset.package_mods)
    with pytest.raises(ValueError, match="changed"):
        standalone.plan_for(source)
