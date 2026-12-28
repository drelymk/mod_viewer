"""``package_index``: Unreal IoStore containers (``.utoc`` + ``.ucas``) of a mod folder."""

from functools import lru_cache
import json
import tempfile

from core.games.registry import package_mod_profiles
from core.package_mods.iostore import TocIndex
from core.mod_source import DirectoryModSource
from core.package_mods import find_containers, read_toc

from . import register
from .models import PackageContainer, PackageSet, identity
from .package_resolver import candidate, resolve


class UnreadableToc(ValueError):
    """An invalid index can be skipped. A changed container invalidates the request."""


class DiscoverySnapshot:
    """Private to one authorized request. Spill past the first TOC to bound memory."""

    def __init__(self, source):
        self.found = find_containers(source)
        self.stamps = {item.toc: identity(item.toc, item.cas) for item in self.found.containers}
        self.stamps.update({path: identity(path) for path in self.found.standalone})
        self.cache = {}
        self.spool = None
        self.cancel = None
        self.headers = {}
        self.needs_headers = False
        # A verified match for one profile also rules out speculative probes for the others.
        self.roots = tuple(dict.fromkeys(root for profile in package_mod_profiles()
                                         for root in profile.asset.package_mods.relative_roots))
        self.candidate = lru_cache(maxsize=4096)(candidate)

    def read(self, item):
        path = item.toc
        if self.stamps[path] != identity(path, item.cas):
            raise ValueError("Package containers changed during discovery.")
        if path not in self.cache:
            try:
                toc = read_toc(path)
            except ValueError as error:
                self.cache[path] = str(error)
                raise UnreadableToc(str(error)) from error
            if not self.cache:
                self.cache[path] = toc
            else:
                if self.spool is None:
                    self.spool = tempfile.TemporaryFile(mode="w+", encoding="utf-8")
                self.spool.seek(0, 2)
                self.cache[path] = self.spool.tell()
                self.spool.write(json.dumps([toc.version, toc.files, toc.package_ids]) + "\n")
            return toc
        value = self.cache[path]
        if isinstance(value, str):
            raise UnreadableToc(value)
        if isinstance(value, int):
            self.spool.seek(value)
            version, files, ids = json.loads(self.spool.readline())
            return TocIndex(version, tuple(files), tuple(ids))
        return value


def snapshot(source):
    return getattr(source, "package_snapshot", None) or DiscoverySnapshot(source)


@register("package_index", "unreal_iostore")
class IoStorePackageIndex:
    def detect(self, source, spec):
        """Whether a validated mount or package identity identifies the profile."""
        if not isinstance(source, DirectoryModSource):
            return False
        request = snapshot(source)
        found = request.found
        for container in found.containers:
            try:
                toc = request.read(container)
            except UnreadableToc:
                continue
            if resolve(request, container, toc, spec)[0]:
                return True
        return False

    def index(self, source, spec):
        request = snapshot(source)
        found = request.found
        if not found.containers:
            raise ValueError("No package containers were found in this folder.")
        containers, owners, warnings = [], {}, list(found.warnings)
        for container in found.containers:
            try:
                toc = request.read(container)
            except UnreadableToc as error:
                warnings.append({"code": "container_unreadable", "name": container.name, "reason": str(error)})
                continue
            packages, identities, outside, resolved = resolve(request, container, toc, spec)
            if outside:
                warnings.append({"code": "outside_content_root", "name": container.name})
            for package in packages:
                other = owners.get(package.casefold())
                if other is not None:
                    raise ValueError(
                        f"Package containers {other.name} and {container.name} replace the same package.")
                owners[package.casefold()] = container.toc
            containers.append(PackageContainer(
                container.name, container.toc, container.cas, container.enabled, packages, identities,
                snapshot=request.stamps[container.toc], resolved_packages=resolved))
        if not containers:
            raise ValueError("No readable package containers were found in this folder.")
        return PackageSet(tuple(containers), tuple(warnings))
