"""``model_build``: mod containers -> a viewable Asset folder.

The adapter's ``package_view`` capability opens a helper session with the mod
containers mounted alone, builds the character Asset the
same way a normal extraction does, and (when an extracted Asset is linked) plays
that original's clips and physics. Everything is written to an app-owned cache.
"""

import hashlib
import json
import os
from pathlib import Path

from app.assets import index as asset_index
from app.assets.game_extract import archive_runtime, backends
from app.mods.package_view_cache import CACHE, cache_key
from app.settings import game_folders
from core.games.registry import asset_spec

from . import UnsupportedPackageMod, register
from .models import BuiltView

_DIGEST_CHUNK = 1024 * 1024
ASSETS = "assets"  # the built Asset root inside a cache entry
BUILD_FILE = "build.json"


def _file_digest(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while chunk := stream.read(_DIGEST_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _file_digest_or_none(path):
    try:
        return _file_digest(path)
    except OSError:
        return None


def _stat(path):
    info = path.stat()
    return [path.name, info.st_size, info.st_mtime_ns]


def _overlay_source(plan):
    containers = [container.toc for container in plan.package_set.containers]
    if not containers:
        raise ValueError("No package containers to show.")
    source = {"path": os.path.commonpath([path.parent for path in containers])}
    resolved = [path for item in plan.package_set.containers for path in item.resolved_packages]
    if resolved:
        source["resolved_packages"] = resolved
    spec = asset_spec(plan.asset_type)
    if spec and "mappings" in spec.folder_fields:
        mappings = game_folders.load_mappings(plan.asset_type)
        if mappings or spec.requires("mappings"):
            source["mappings"] = archive_runtime.validate_mappings(mappings)
    return source, containers


def _inputs(plan, character, source, view, cancel):
    containers = [
        {"stat": _stat(container.toc), "sha256": _file_digest(container.toc), "cas": _stat(container.cas)}
        for container in plan.package_set.containers]
    asset = character.asset
    original = None
    if asset is not None:
        # The original's rig and clip list decide which clips play; both are small files.
        folder = Path(asset.root) / asset.path
        original = {"root": asset.root, "path": asset.path,
                    "rig": _file_digest_or_none(folder / "Rig.json"),
                    "clips": _file_digest_or_none(folder / "Animation" / "manifest.json")}
    # Extracting or removing an Asset rewrites its Asset Folder's index, which changes which originals exist.
    roots = []
    for root in plan.original_roots(character):
        try:
            roots.append([root, *_stat(Path(asset_index.index_path(plan.asset_type, root)))[1:]])
        except OSError:
            roots.append([root])
    return {"game": plan.game, "character": character.id, "containers": containers, "original": original,
            "roots": roots, "reader": view.signature(source, cancel), "resolved": source.get("resolved_packages"),
            "mappings": _file_digest(source["mappings"]) if source.get("mappings") else None}


@register("model_build", "extraction_overlay")
class ExtractionOverlayBuild:
    def build(self, plan, character, *, cancel, progress):
        backend = backends.require_backend(plan.asset_type)
        view = getattr(backend, "package_view", None)
        if view is None:
            raise UnsupportedPackageMod("Package mods are not supported for this game.")
        source, containers = _overlay_source(plan)
        key = cache_key(_inputs(plan, character, source, view, cancel))
        entry = CACHE.get(key)
        if entry is None:
            entry = self._build(plan, character, source, view, containers, key, cancel, progress)
        CACHE.pin(key)
        return self._present(plan.asset_type, entry, character)

    @staticmethod
    def _present(asset_type, entry, character):
        root = str(entry / ASSETS)
        try:
            build = json.loads((entry / BUILD_FILE).read_text(encoding="utf-8"))
            warnings, original_root = build["warnings"], build["original_root"]
        except (OSError, ValueError, KeyError, TypeError):
            warnings, original_root = [], None
        index = asset_index.build_index(asset_type, root)
        record = asset_index.find_asset_by_path(index, character.id)
        if record is None:
            raise ValueError("The built character could not be indexed.")
        return BuiltView(asset_type, root, record, original_root, tuple(warnings))

    @staticmethod
    def _build(plan, character, source, view, containers, key, cancel, progress):
        stage = CACHE.stage()
        try:
            work = stage / "work"
            work.mkdir()
            from .models import validate_containers
            validate_containers(plan.package_set.containers)
            client = view.open_client(source, containers, work, cancel)
            try:
                warnings, original_root = view.build(
                    client, character.id, stage / ASSETS, plan.original_roots(character), cancel, progress)
            finally:
                client.close()
            (stage / BUILD_FILE).write_text(
                json.dumps({"warnings": list(warnings), "original_root": original_root}), encoding="utf-8")
            CACHE.discard(work)
            return CACHE.commit(key, stage)
        except BaseException:
            CACHE.discard(stage)
            raise
