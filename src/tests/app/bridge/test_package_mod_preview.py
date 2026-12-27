"""Package mod routing: only a container-only mod folder takes the package path."""

from zipfile import ZipFile

import pytest

from app.bridge import package_mod_preview
from app.bridge.package_mod_preview import PackageModPreview
from app.mods import package_modules
from app.mods.package_modules import extraction_source
from app.mods.package_modules.models import BuiltView
from tests.support.package_mods import write_container

FILES = ["HT/Content/Characters/Player/Hero/Hero.uasset", "HT/Content/Characters/Player/Hero/Hero.uexp"]


class _Access:
    def mod_folder(self, path):
        if "forbidden" in str(path):
            raise PermissionError("not authorized")
        return str(path)


class _Preview:
    def __init__(self):
        self.built = []

    def clear_preview(self):
        pass

    def clear_fill(self):
        pass

    def load_built_asset(self, asset_type, root, record, *, original_root=None):
        self.built.append((asset_type, str(root), original_root))
        return {"metadata": {}}


@pytest.mark.parametrize("options, expected", [
    ({"version": 13}, "version 13"),
    ({"flags": 10}, "Encrypted"),
    ({"cas": False}, "missing matching .ucas"),
    ({"truncate": 5}, "truncated"),
    ({}, "no .uasset"),
])
def test_unreadable_package_returns_specific_error(tmp_path, options, expected):
    write_container(tmp_path, "sample", ["Game/Content/Data.bin"], **options)
    subject = PackageModPreview(_Access(), _Preview())
    error = subject.load_if_package(str(tmp_path))["error"]
    assert "sample.utoc" in error and expected.lower() in error.lower()


def test_missing_index_reports_companion_until_ini_takes_precedence(tmp_path):
    (tmp_path / "sample.ucas").touch()
    (tmp_path / "sample.pak").touch()
    subject = PackageModPreview(_Access(), _Preview())
    assert "Missing matching .utoc" in subject.load_if_package(str(tmp_path))["error"]
    (tmp_path / "mod.ini").touch()
    assert subject.load_if_package(str(tmp_path)) is None


def test_only_container_only_folders_take_the_package_path(tmp_path, monkeypatch):
    # Neither the registered Asset folders nor a saved game catalog may affect this fixture.
    monkeypatch.setattr(extraction_source.asset_folders, "load_registry", lambda: [])
    monkeypatch.setattr(extraction_source.game_folders, "load_game_source", lambda _: {"path": ""})
    extraction_source._sources.clear()
    preview = _Preview()
    announced = []
    subject = PackageModPreview(_Access(), preview, announce=lambda: announced.append(True))

    ordinary = tmp_path / "ordinary"
    ordinary.mkdir()
    (ordinary / "mod.ini").write_text("[Constants]\n")
    write_container(ordinary, "extra_P", FILES)
    plain = tmp_path / "plain"
    plain.mkdir()
    package = tmp_path / "package"
    write_container(package, "mod_P", FILES)
    archive = tmp_path / "mod.zip"
    archive.write_bytes(b"PK")

    # An INI mod, an empty folder, an invalid archive and a missing path never reach a build.
    for folder in (ordinary, plain, archive, tmp_path / "absent"):
        assert subject.load_if_package(str(folder)) is None
    assert announced == [] and preview.built == []
    # A path outside the authorized roots is refused before any container is read.
    with pytest.raises(PermissionError):
        subject.load_if_package(str(tmp_path / "forbidden"))
    assert subject.load_character(str(plain), "Hero") == {"error": "This folder is not a package mod."}

    # A package folder announces itself and reports a missing Asset link as a visible warning.
    class _Build:
        @staticmethod
        def build(plan, character, *, cancel, progress):
            progress()
            return BuiltView("NTE", str(tmp_path / "built"), {"path": character.id}, None, ())

    resolve = package_modules.resolve
    monkeypatch.setattr(package_mod_preview.package_modules, "resolve",
                        lambda game, slot: _Build if slot == "model_build" else resolve(game, slot))
    payload = subject.load_if_package(str(package))
    assert announced == [True]
    assert payload["metadata"]["package_mod"]["character"] == "Hero"
    assert [item["id"] for item in payload["metadata"]["package_mod"]["characters"]] == ["Hero"]
    assert payload["metadata"]["package_mod"]["warnings"][0]["code"] == "no_asset"
    assert preview.built == [("NTE", str(tmp_path / "built"), None)]

    with ZipFile(archive, "w") as bundle:
        for path in package.iterdir():
            bundle.write(path, "wrapper/mod/" + path.name)
        bundle.writestr("notes.txt", "ignored")
    original = archive.read_bytes()
    assert subject.load_if_package(archive) == payload
    assert archive.read_bytes() == original
    with ZipFile(archive, "a") as bundle:
        bundle.writestr("regular.INI", "[Constants]")
    assert subject.load_if_package(archive) is None


def test_archive_container_names_cannot_address_windows_streams(tmp_path):
    archive = tmp_path / "bundle.zip"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("nested/file:stream.pak", b"fixture")
    with pytest.raises(ValueError, match="Unsafe"):
        PackageModPreview(_Access(), _Preview()).load_if_package(archive)
