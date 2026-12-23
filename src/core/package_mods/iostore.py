"""Bounded reader for the file list of an unencrypted Unreal IoStore ``.utoc``.

Only the table of contents is read: header, a skip over the chunk tables and the
directory index that names every package file. The directory index is located by
walking the fixed layout, never by searching bytes.
"""

import dataclasses
import struct

MAX_TOC_BYTES = 16 * 1024 * 1024
MAX_ENTRIES = 1_000_000
MAX_STRING_BYTES = 1024
MIN_VERSION = 2  # First version with a directory index.
MAX_VERSION = 12
MOUNT_POINT = "../../../"

_MAGIC = b"-==--==--==--==-"
_HEADER_SIZE = 144
_BLOCK_ENTRY_SIZE = 12
_FLAG_ENCRYPTED = 2
_FLAG_SIGNED = 4
_FLAG_INDEXED = 8
_FLAG_PATCH = 32
_NO_ENTRY = 0xFFFFFFFF
_FORBIDDEN = frozenset("\\:\0/")


@dataclasses.dataclass(frozen=True)
class TocIndex:
    """What a container's table of contents declares: its version and package files (mounted at ``MOUNT_POINT``)."""

    version: int
    files: tuple = dataclasses.field(repr=False)
    # Package id of each file's chunk (None when the chunk table has no such entry), aligned with ``files``.
    package_ids: tuple = dataclasses.field(default=(), repr=False)


class _Reader:
    def __init__(self, data):
        self.data = data
        self.position = 0

    def take(self, size):
        end = self.position + size
        if size < 0 or end > len(self.data):
            raise ValueError("The container index is truncated.")
        chunk = self.data[self.position:end]
        self.position = end
        return chunk

    def u32(self):
        return struct.unpack("<I", self.take(4))[0]

    def count(self, record_size):
        value = struct.unpack("<i", self.take(4))[0]
        if not 0 <= value <= MAX_ENTRIES * 2 or value * record_size > len(self.data) - self.position:
            raise ValueError("The container index is invalid.")
        return value

    def string(self):
        length = struct.unpack("<i", self.take(4))[0]
        if length == 0:
            return ""
        wide = length < 0
        units = -length if wide else length
        size = units * (2 if wide else 1)
        if units > MAX_STRING_BYTES or size > MAX_STRING_BYTES * 2:
            raise ValueError("The container index has an oversized name.")
        raw = self.take(size)
        try:
            text = raw.decode("utf-16-le" if wide else "utf-8")
        except UnicodeDecodeError as error:
            raise ValueError("The container index has an undecodable name.") from error
        if not text.endswith("\0"):
            raise ValueError("The container index has an unterminated name.")
        return text[:-1]


def _segment(name):
    if name in ("", ".", "..") or any(character in _FORBIDDEN for character in name):
        raise ValueError("The container index has an unsafe path.")
    return name


def read_toc(path):
    """Parse a ``.utoc`` into a ``TocIndex``; ``ValueError`` for anything unsupported or unsafe."""
    try:
        with open(path, "rb") as stream:
            data = stream.read(MAX_TOC_BYTES + 1)
    except OSError as error:
        raise ValueError("The container index could not be read.") from error
    if len(data) > MAX_TOC_BYTES:
        raise ValueError("The container index is too large.")
    if len(data) < _HEADER_SIZE or data[:16] != _MAGIC:
        raise ValueError("Not an IoStore container index.")
    version = data[16]
    if version == 1:
        raise ValueError("IoStore version 1 has no directory index.")
    if not MIN_VERSION <= version <= MAX_VERSION:
        raise ValueError(f"Unsupported IoStore container version {version} (supported {MIN_VERSION}-{MAX_VERSION}).")
    (header_size, entry_count, block_count, block_entry_size, method_count, method_length,
     _block_size, index_size, _partitions) = struct.unpack_from("<9I", data, 20)
    # Earlier headers reserve these fields and have no corresponding tables.
    seeds = struct.unpack_from("<I", data, 84)[0] if version >= 4 else 0
    no_hash = struct.unpack_from("<I", data, 96)[0] if version >= 5 else 0
    flags = data[80]
    if flags & _FLAG_ENCRYPTED or data[81] or (version >= 10 and struct.unpack_from("<I", data, 104)[0]):
        raise ValueError("Encrypted containers are not supported.")
    if not flags & _FLAG_INDEXED or index_size == 0:
        raise ValueError("The container has no directory index.")
    if header_size != _HEADER_SIZE or block_entry_size != _BLOCK_ENTRY_SIZE:
        raise ValueError("Unsupported IoStore container layout.")
    if (entry_count > MAX_ENTRIES or block_count > MAX_ENTRIES * 64 or method_count > 64
            or method_length > 64 or seeds > MAX_ENTRIES or no_hash > MAX_ENTRIES):
        raise ValueError("The container index is too large.")

    position = _HEADER_SIZE + entry_count * 12 + entry_count * 10 + seeds * 4 + no_hash * 4
    position += block_count * _BLOCK_ENTRY_SIZE + method_count * method_length
    if flags & _FLAG_SIGNED:
        if position + 4 > len(data):
            raise ValueError("The container index is truncated.")
        hash_size, = struct.unpack_from("<i", data, position)
        if not 0 <= hash_size <= 64:
            raise ValueError("The container index is invalid.")
        position += 4 + hash_size * 2 + 20 * block_count
    if version >= 11 and flags & _FLAG_PATCH:
        position += entry_count  # One patch flag byte per chunk.
    if position + index_size > len(data):
        raise ValueError("The container index is truncated.")

    reader = _Reader(data[position:position + index_size])
    mount_point = reader.string()
    if not mount_point.startswith(MOUNT_POINT) or not mount_point.endswith("/"):
        raise ValueError("Unsupported container mount point.")
    # A compact index omits the shared directory prefix from every file.
    mount_prefix = mount_point[len(MOUNT_POINT):]
    if mount_prefix:
        for segment in mount_prefix[:-1].split("/"):
            _segment(segment)
    directories = [struct.unpack("<4I", reader.take(16)) for _ in range(reader.count(16))]
    entries = [struct.unpack("<3I", reader.take(12)) for _ in range(reader.count(12))]
    strings = [reader.string() for _ in range(reader.count(4))]
    if len(directories) + len(entries) > MAX_ENTRIES:
        raise ValueError("The container index is too large.")

    def name(handle):
        if handle >= len(strings):
            raise ValueError("The container index is invalid.")
        return _segment(strings[handle])

    def package_id(chunk):
        if chunk >= entry_count:
            return None
        return struct.unpack_from("<Q", data, _HEADER_SIZE + chunk * 12)[0]

    files, seen_paths = [], set()
    visited_directories, visited_files = set(), set()
    pending = [(0, mount_prefix)] if directories else []
    while pending:
        index, parent = pending.pop()
        if index >= len(directories) or index in visited_directories:
            raise ValueError("The container index is invalid.")
        visited_directories.add(index)
        name_handle, child, sibling, first_file = directories[index]
        prefix = parent
        if name_handle != _NO_ENTRY:
            prefix = parent + name(name_handle) + "/"
        if sibling != _NO_ENTRY:
            pending.append((sibling, parent))
        if child != _NO_ENTRY:
            pending.append((child, prefix))
        file_index = first_file
        while file_index != _NO_ENTRY:
            if file_index >= len(entries) or file_index in visited_files:
                raise ValueError("The container index is invalid.")
            visited_files.add(file_index)
            file_name_handle, next_file, chunk = entries[file_index]
            full = prefix + name(file_name_handle)
            folded = full.casefold()
            if folded in seen_paths:
                raise ValueError("The container lists the same file twice.")
            seen_paths.add(folded)
            files.append((full, package_id(chunk)))
            file_index = next_file
    files.sort()
    return TocIndex(version, tuple(path for path, _id in files), tuple(identity for _path, identity in files))
