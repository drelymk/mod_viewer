"""Synthetic IoStore table-of-contents files for package-mod tests (neutral names)."""

from contextlib import contextmanager
import json
import shutil
import struct

from core.games.registry import PROFILE_DIRECTORY, use_profile_directory


@contextmanager
def package_profile(directory, builder):
    """Exercise the shipped package profile with just the requested model builder changed."""
    shutil.copytree(PROFILE_DIRECTORY, directory, dirs_exist_ok=True)
    profile = json.loads((PROFILE_DIRECTORY / "nte.json").read_text(encoding="utf-8"))
    profile["modules"]["load_package_mod"]["model_build"] = builder
    (directory / "nte.json").write_text(json.dumps(profile), encoding="utf-8")
    with use_profile_directory(directory):
        yield

_MAGIC = b"-==--==--==--==-"
NO_ENTRY = 0xFFFFFFFF


def _fstring(text):
    raw = text.encode("utf-8") + b"\0"
    return struct.pack("<i", len(raw)) + raw


def directory_index(files, mount="../../../", wide_names=False):
    """Serialize ``files`` (package paths) as an Unreal directory index."""
    tree = {}
    for path in files:
        node = tree
        *folders, name = path.split("/")
        for folder in folders:
            node = node.setdefault(folder, {})
        node.setdefault(None, []).append(name)
    strings, directories, entries = [], [], []

    def intern(text):
        strings.append(text)
        return len(strings) - 1

    def build(node, name):
        index = len(directories)
        directories.append([intern(name) if name else NO_ENTRY, NO_ENTRY, NO_ENTRY, NO_ENTRY])
        previous = None
        for child_name in [key for key in node if key is not None]:
            child = build(node[child_name], child_name)
            if previous is None:
                directories[index][1] = child
            else:
                directories[previous][2] = child
            previous = child
        first = last = None
        for file_name in node.get(None, []):
            entries.append([intern(file_name), NO_ENTRY, len(entries)])
            current = len(entries) - 1
            if first is None:
                first = current
            else:
                entries[last][1] = current
            last = current
        if first is not None:
            directories[index][3] = first
        return index

    build(tree, "")
    blob = _fstring(mount)
    blob += struct.pack("<i", len(directories)) + b"".join(struct.pack("<4I", *entry) for entry in directories)
    blob += struct.pack("<i", len(entries)) + b"".join(struct.pack("<3I", *entry) for entry in entries)
    blob += struct.pack("<i", len(strings)) + b"".join(_fstring(text) for text in strings)
    return blob


def toc_bytes(files, *, version=8, flags=8, encryption=0, mount="../../../", index=None,
              entry_count=0, block_count=0, seeds=0, truncate=0):
    """A ``.utoc`` listing ``files``; chunk tables are zero-filled placeholders."""
    index = directory_index(files, mount) if index is None else index
    header = bytearray(144)
    header[:16] = _MAGIC
    header[16] = version
    struct.pack_into("<9I", header, 20, 144, entry_count, block_count, 12, 0, 0, 65536, len(index), 1)
    header[80], header[81] = flags, encryption
    struct.pack_into("<I", header, 84, seeds)
    body = bytes(entry_count * 22 + seeds * 4 + block_count * 12)
    data = bytes(header) + body + index
    return data[:len(data) - truncate] if truncate else data


def write_container(folder, stem, files, *, pak="stub", cas=True, **options):
    """Write ``<stem>.utoc`` (+ ``.ucas``, + ``.pak`` or ``.pak.disabled``) and return the toc path."""
    folder.mkdir(parents=True, exist_ok=True)
    toc = folder / f"{stem}.utoc"
    toc.write_bytes(toc_bytes(files, **options))
    if cas:
        (folder / f"{stem}.ucas").write_bytes(b"\0" * 16)
    if pak == "stub":
        (folder / f"{stem}.pak").write_bytes(b"\0" * 64)
    elif pak == "disabled":
        (folder / f"{stem}.pak.disabled").write_bytes(b"\0" * 64)
    elif pak == "large":
        (folder / f"{stem}.pak").write_bytes(b"\0" * 8192)
    return toc
