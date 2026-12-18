"""Package-mod modules: registry contract and the IoStore package index."""

import pytest

from app.mods import package_modules
from app.mods.package_modules import UnsupportedPackageMod
from core.games import modules as game_modules
from core.games.registry import game_profile, game_profiles
from core.mod_source import DirectoryModSource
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
        index.index(None, None, False)
    with pytest.raises(UnsupportedPackageMod):
        package_modules.resolve(None, "asset_link").link(None, None)
    with pytest.raises(UnsupportedPackageMod):
        package_modules.resolve("unknown", "model_build").build(None, None, cancel=None, progress=None)


def test_iostore_index_lifecycle(tmp_path):
    module = package_modules.resolve("nte", "package_index")
    mod = tmp_path / "mod"
    write_container(mod, "alpha_P", FILES)
    write_container(mod, "beta_P", FILES[:1] + [f"{CONTENT}Characters/Player/Other/Other.uasset"], pak="disabled")
    source = DirectoryModSource(str(mod))

    assert module.detect(source, _spec())
    found = module.index(source, _spec(), False)
    assert [(item.name, item.enabled) for item in found.containers] == [("alpha_P.utoc", True)]
    assert found.containers[0].packages == (
        "Client/Content/Characters/Player/Hero/Hero",
        "Client/Content/Characters/Player/Hero/Materials/Skin")
    assert found.packages == {package.casefold(): "alpha_P.utoc" for package in found.containers[0].packages}
    assert {warning["code"] for warning in found.warnings} == {"outside_content_root"}

    with_disabled = module.index(source, _spec(), True)
    assert [item.name for item in with_disabled.containers] == ["alpha_P.utoc", "beta_P.utoc"]
    # The disabled container does not claim packages, so the same package is no conflict.
    assert len(with_disabled.packages) == 2


def test_iostore_index_rejects_conflicts_and_unusable_folders(tmp_path):
    module = package_modules.resolve("nte", "package_index")
    mod = tmp_path / "mod"
    write_container(mod, "alpha_P", FILES)
    write_container(mod, "beta_P", FILES)
    with pytest.raises(ValueError, match="alpha_P.utoc and beta_P.utoc"):
        module.index(DirectoryModSource(str(mod)), _spec(), False)

    disabled = tmp_path / "off"
    write_container(disabled, "gamma_P", FILES, pak="disabled")
    assert module.detect(DirectoryModSource(str(disabled)), _spec())
    with pytest.raises(ValueError, match="switched off"):
        module.index(DirectoryModSource(str(disabled)), _spec(), False)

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
        module.index(DirectoryModSource(str(encrypted)), _spec(), False)
