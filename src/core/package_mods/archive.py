"""Materialize only Unreal container members for the native filesystem reader."""

import ntpath
from pathlib import Path, PureWindowsPath
import tempfile
import weakref

from core.mod_source import DirectoryModSource

from .discovery import MAX_CONTAINERS, MAX_DEPTH


def stage_containers(archive):
    members = archive.list_files()
    if any(name.lower().endswith(".ini") for name in members):
        return None
    files = [name for name in members if name.count("/") <= MAX_DEPTH
             and name.lower().endswith((".pak", ".pak.disabled", ".utoc", ".ucas"))]
    if not files:
        return None
    if len(files) > 4 * MAX_CONTAINERS:
        raise ValueError("This archive holds too many package files.")

    temporary = tempfile.TemporaryDirectory(prefix="unreal-mod-")
    source = DirectoryModSource(temporary.name)
    weakref.finalize(source, temporary.cleanup)
    # Preserve sibling relationships without interpreting member directories as OS paths.
    parents = {}
    for member in files:
        parent, _, name = member.rpartition("/")
        reserved = ntpath.isreserved(name) if hasattr(ntpath, "isreserved") else PureWindowsPath(name).is_reserved()
        if (reserved or any(
                char in '<>:"/\\|?*' or ord(char) < 32 for char in name)):
            raise ValueError("Unsafe Unreal container filename in archive.")
        directory = Path(source.root) / str(parents.setdefault(parent, len(parents)))
        try:
            directory.mkdir(exist_ok=True)
            with (directory / name).open("xb") as stream:
                stream.write(archive.read_bytes(member))
        except OSError as error:
            raise ValueError("Could not stage Unreal package files for preview.") from error
    return source
