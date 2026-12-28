"""Identity resolution for generated package indexes with intentionally misleading labels."""

import struct
from threading import Event
from unittest.mock import Mock

import pytest

from app.assets.game_extract.runtime import ExtractionCancelled
from app.bridge.package_mod_preview import PackageModPreview
from app.mods.package_modules import package_resolver
from app.mods.package_modules.unreal_iostore import DiscoverySnapshot, IoStorePackageIndex
from core.games.registry import game_profile
from core.mod_source import DirectoryModSource
from core.package_mods.package_id import package_id
from tests.support.package_mods import write_container

TARGET = "Characters/Player/Hero/Mesh"
PREFIX = "Client/Content/"


def _container(folder, name, label, target=TARGET):
    toc = write_container(folder, name, [label + ".uasset"], entry_count=1)
    with toc.open("r+b") as stream:
        stream.seek(144)
        stream.write(struct.pack("<Q", package_id("/Game/" + target)))
    return toc


def _source(folder):
    source = DirectoryModSource(str(folder))
    source.package_snapshot = DiscoverySnapshot(source)
    source.package_snapshot.cancel = Event()
    return source


@pytest.mark.parametrize(("label", "game", "target"), [
    ("HT/Content/" + TARGET, "nte", TARGET),
    ("Extra/Project/Content/" + TARGET, "nte", TARGET),
    ("Wrap/Player/Hero/Mesh", "nte", TARGET),
    ("Hero/Mesh", "nte", TARGET),
    ("Custom/Folder/Hero/Mesh", "silver_palace", "ArtRes/CharRes/Hero/Hero/Mesh"),
])
def test_verified_layouts_do_not_probe_headers(tmp_path, monkeypatch, label, game, target):
    _container(tmp_path, "first", label, target)
    monkeypatch.setattr(package_resolver, "_probe", lambda *_: pytest.fail("Unnecessary header read"))
    source = _source(tmp_path)
    profile = PackageModPreview._profile(source)
    assert profile.id == game
    item, = IoStorePackageIndex().index(source, profile.asset.package_mods).containers
    assert item.packages == (PREFIX + target,)
    assert item.resolved_packages == (() if label.startswith("HT/Content/") else item.packages)


def test_header_fallback_shared_by_detection_and_index(tmp_path, monkeypatch):
    _container(tmp_path, "first", "Hidden/A")
    source = _source(tmp_path)
    request = source.package_snapshot
    request.cancel = None
    spec = game_profile("nte").asset.package_mods
    index = IoStorePackageIndex()
    probe = Mock(return_value={str(package_id("/Game/" + TARGET)): PREFIX + TARGET})
    monkeypatch.setattr(package_resolver, "_probe", probe)
    assert not index.detect(source, spec) and request.needs_headers
    probe.assert_not_called()
    request.cancel = Event()
    assert index.detect(source, spec)
    item, = index.index(source, spec).containers
    assert item.packages == item.resolved_packages == (PREFIX + TARGET,)
    probe.assert_called_once_with(request.found.containers[0], spec, [package_id("/Game/" + TARGET)], request.cancel)


def test_contradictory_header_cannot_authorize_label(tmp_path, monkeypatch):
    _container(tmp_path, "first", "HT/Content/Characters/Player/Other/Mesh")
    monkeypatch.setattr(package_resolver, "_probe", lambda *_: {
        str(package_id("/Game/" + TARGET)): PREFIX + "Characters/Player/Other/Mesh"})
    assert PackageModPreview._profile(_source(tmp_path)) is None


def test_duplicate_after_header_recovery_is_rejected(tmp_path, monkeypatch):
    _container(tmp_path, "first", "HT/Content/" + TARGET)
    _container(tmp_path, "second", "Hidden/A")
    monkeypatch.setattr(package_resolver, "_probe", lambda *_: {str(package_id("/Game/" + TARGET)): PREFIX + TARGET})
    with pytest.raises(ValueError, match="replace the same package"):
        IoStorePackageIndex().index(_source(tmp_path), game_profile("nte").asset.package_mods)


def test_header_probe_cancellation_propagates(tmp_path, monkeypatch):
    _container(tmp_path, "first", "Hidden/A")
    monkeypatch.setattr(package_resolver, "_probe", Mock(side_effect=ExtractionCancelled()))
    with pytest.raises(ExtractionCancelled):
        PackageModPreview._profile(_source(tmp_path))


def test_container_changed_during_header_probe_is_rejected(tmp_path, monkeypatch):
    toc = _container(tmp_path, "first", "Hidden/A")

    def change(*_args):
        toc.with_suffix(".ucas").write_bytes(b"changed")
        return {}

    monkeypatch.setattr(package_resolver, "_probe", change)
    with pytest.raises(ValueError, match="changed"):
        PackageModPreview._profile(_source(tmp_path))
