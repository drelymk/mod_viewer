"""Find the IoStore containers of a package mod folder."""

import dataclasses
import os
from pathlib import Path

from core.mod_source import DirectoryModSource

MAX_DEPTH = 4
MAX_CONTAINERS = 64
# A game pak beside a container is normally a tiny stub; more than this is legacy pak content.
STUB_PAK_BYTES = 4096
NOT_SUPPORTED_IN_ARCHIVES = "Package mods inside archives are not supported yet."


@dataclasses.dataclass(frozen=True)
class Container:
    """One ``.utoc`` + ``.ucas`` pair; ``enabled`` is false for ``<stem>.pak.disabled``."""

    name: str
    toc: Path
    cas: Path
    enabled: bool


@dataclasses.dataclass(frozen=True)
class Discovery:
    """Containers of a folder, with portable warnings (``code`` and container ``name``)."""

    containers: tuple
    warnings: tuple
    has_ini: bool = False
    disabled: int = 0  # containers left out because their pak is switched off
    standalone: tuple = ()  # pak files without an IoStore companion


def _link(path):
    return os.path.islink(path) or getattr(os.path, "isjunction", lambda _path: False)(path)


def _walk(root):
    """Yield ``(directory, file names)`` to ``MAX_DEPTH`` levels, sorted, never through links."""
    pending = [(Path(root), 0)]
    while pending:
        directory, depth = pending.pop(0)
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        files = []
        for name in names:
            path = directory / name
            if _link(path):
                continue
            if path.is_dir():
                if depth < MAX_DEPTH:
                    pending.append((path, depth + 1))
            elif path.is_file():
                files.append(name)
        yield directory, files


def find_containers(source, include_disabled=False):
    """List the containers of a directory source; ``ValueError`` for an archive source.

    A folder holding any ``.ini`` is a normal mod: ``has_ini`` is set and nothing is listed.
    """
    if not isinstance(source, DirectoryModSource):
        raise ValueError(NOT_SUPPORTED_IN_ARCHIVES)
    standalone = []
    containers, warnings, seen, disabled = [], [], set(), 0
    for directory, files in _walk(source.root):
        if any(name.lower().endswith(".ini") for name in files):
            return Discovery((), (), has_ini=True)
        lowered = {name.lower(): name for name in files}
        for name in files:
            if name.lower().endswith(".ucas") and name[:-5].lower() + ".utoc" not in lowered:
                warnings.append({"code": "missing_utoc", "name": name})
            if name.lower().endswith(".pak") and name[:-4].lower() + ".utoc" not in lowered:
                if name[:-4].lower() + ".ucas" in lowered and (directory / name).stat().st_size <= STUB_PAK_BYTES:
                    continue
                standalone.append(directory / name)
                if len(standalone) > MAX_CONTAINERS:
                    raise ValueError("This folder holds too many package containers.")
            if not name.lower().endswith(".utoc"):
                continue
            stem = name[:-5]
            cas = lowered.get(stem.lower() + ".ucas")
            if cas is None:
                warnings.append({"code": "missing_ucas", "name": name})
                continue
            pak = lowered.get(stem.lower() + ".pak")
            disabled_pak = lowered.get(stem.lower() + ".pak.disabled")
            enabled = pak is not None or disabled_pak is None
            if not enabled and not include_disabled:
                disabled += 1
                continue
            stub = pak or disabled_pak
            if stub and (directory / stub).stat().st_size > STUB_PAK_BYTES:
                warnings.append({"code": "pak_content_ignored", "name": name})
            key = (directory / name).resolve()
            if key in seen:
                continue
            seen.add(key)
            containers.append(Container(name, directory / name, directory / cas, enabled))
            if len(containers) > MAX_CONTAINERS:
                raise ValueError("This folder holds too many package containers.")
    return Discovery(tuple(containers), tuple(warnings), disabled=disabled, standalone=tuple(standalone))
