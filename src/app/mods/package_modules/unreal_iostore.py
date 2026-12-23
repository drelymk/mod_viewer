"""``package_index``: Unreal IoStore containers (``.utoc`` + ``.ucas``) of a mod folder."""

from core.mod_source import DirectoryModSource
from core.package_mods import find_containers, read_toc

from app.assets.game_extract.runtime import VIRTUAL_PREFIX

from . import register
from .models import PackageContainer, PackageSet

_PACKAGE_EXTENSION = ".uasset"


def _packages(toc, content_root):
    """``(virtual package paths, their package ids, files outside the content root)`` of one container."""
    prefix = content_root.casefold()
    packages, identities, outside = [], [], 0
    ids = toc.package_ids or (None,) * len(toc.files)
    for path, identity in zip(toc.files, ids):
        if not path.casefold().startswith(prefix):
            outside += 1
        elif path.lower().endswith(_PACKAGE_EXTENSION):
            packages.append(VIRTUAL_PREFIX + path[len(content_root):-len(_PACKAGE_EXTENSION)])
            identities.append(identity)
    return tuple(packages), tuple(identities), outside


@register("package_index", "unreal_iostore")
class IoStorePackageIndex:
    def detect(self, source, spec):
        """Whether the folder holds a readable container with packages under the game's content root."""
        if not isinstance(source, DirectoryModSource):
            return False
        found = find_containers(source, include_disabled=True)
        for container in found.containers:
            try:
                toc = read_toc(container.toc)
            except ValueError:
                continue
            if _packages(toc, spec.content_root)[0]:
                return True
        return False

    def index(self, source, spec, include_disabled):
        found = find_containers(source, include_disabled=include_disabled)
        if not found.containers:
            raise ValueError(
                "All package containers in this folder are switched off." if found.disabled
                else "No package containers were found in this folder.")
        containers, owners, warnings = [], {}, list(found.warnings)
        for container in found.containers:
            try:
                toc = read_toc(container.toc)
            except ValueError as error:
                warnings.append({"code": "container_unreadable", "name": container.name, "reason": str(error)})
                continue
            packages, identities, outside = _packages(toc, spec.content_root)
            if outside:
                warnings.append({"code": "outside_content_root", "name": container.name})
            if container.enabled:
                for package in packages:
                    other = owners.setdefault(package.casefold(), container.name)
                    if other != container.name:
                        raise ValueError(
                            f"Package containers {other} and {container.name} replace the same package.")
            containers.append(PackageContainer(
                container.name, container.toc, container.cas, container.enabled, packages, identities))
        if not containers:
            raise ValueError("No readable package containers were found in this folder.")
        return PackageSet(tuple(containers), tuple(warnings))
