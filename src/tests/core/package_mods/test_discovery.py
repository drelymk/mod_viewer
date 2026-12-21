import os

import pytest

from core.mod_source import DirectoryModSource
from core.package_mods import find_containers
from tests.support.package_mods import write_container

FILES = ["Game/Content/Characters/Hero/Hero.uasset"]


def _find(folder, **options):
    return find_containers(DirectoryModSource(str(folder)), **options)


def test_container_discovery_lifecycle(tmp_path):
    mod = tmp_path / "mod"
    write_container(mod, "alpha_P", FILES)
    write_container(mod / "sub", "beta_P", FILES, pak="disabled")
    write_container(mod, "legacy_P", FILES, pak="large")
    write_container(mod, "orphan_P", FILES, cas=False)

    found = _find(mod)
    assert [(c.name, c.enabled) for c in found.containers] == [("alpha_P.utoc", True), ("legacy_P.utoc", True)]
    assert found.disabled == 1 and not found.has_ini
    assert {(w["code"], w["name"]) for w in found.warnings} == {
        ("pak_content_ignored", "legacy_P.utoc"), ("missing_ucas", "orphan_P.utoc")}

    with_disabled = _find(mod, include_disabled=True)
    assert [(c.name, c.enabled) for c in with_disabled.containers] == [
        ("alpha_P.utoc", True), ("legacy_P.utoc", True), ("beta_P.utoc", False)]
    assert all(c.cas.name.endswith(".ucas") and c.cas.is_file() for c in with_disabled.containers)

    (mod / "mod.ini").write_text("[Constants]\n", encoding="utf-8")
    ini = _find(mod, include_disabled=True)
    assert ini.has_ini and ini.containers == ()


def test_discovery_depth_limit_and_symlinks(tmp_path):
    mod = tmp_path / "mod"
    deep = mod.joinpath(*"abcde")
    write_container(deep, "deep_P", FILES)
    write_container(mod.joinpath(*"abcd"), "near_P", FILES)
    outside = tmp_path / "outside"
    write_container(outside, "linked_P", FILES)
    try:
        os.symlink(outside, mod / "link", target_is_directory=True)
    except (OSError, NotImplementedError):
        pass
    assert [c.name for c in _find(mod).containers] == ["near_P.utoc"]


def test_archive_sources_are_not_supported(tmp_path):
    class Archive:
        pass

    with pytest.raises(ValueError, match="archives"):
        find_containers(Archive())
