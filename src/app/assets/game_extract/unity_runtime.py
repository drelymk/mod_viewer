"""Shared Unity native extraction runtime: bundled reader manifest and bounded transport.

ZZZ and Genshin run the same bundled reader; each game's runtime module supplies its
archive validation and the command flag that selects its game layout.
"""

import hashlib
import json
from pathlib import Path

from . import runtime
from .bundle import runtime_directory

PARSER_COMMIT = "76234e9f6f5a839504f41f9612719529fe2309a5"
# Persisted bundle manifest version; the bundle kind and file names are part of the contract.
VERSION = "zzz-17-" + PARSER_COMMIT[:12]


def block_directories(root, paths):
    """Reject linked components before enumerating either block tree."""
    for name in paths:
        directory = root / name
        if not directory.exists():
            continue
        for member in (directory, *directory.parents):
            if member.is_symlink() or member.is_junction():
                raise ValueError("Game archives must not use linked directories.")
            if member == root:
                break
        yield directory


def ensure_runtime(cancel, bundle=None):
    root = Path(bundle) if bundle else runtime_directory("zzz-extract", cancel)
    runtime.check_cancelled(cancel)
    try:
        record = json.loads((root / "runtime.json").read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise ValueError("Unsupported extraction runtime manifest.")
        files = record.get("files")
        required = {"ModViewer.ZzzExtract.exe", "UnityReader.dll", "AnimeStudio.ACL.ZZZV2.dll", "AnimeStudio.ACL.DB.dll", "oodle-data-shared.dll",
                    "vcruntime140.dll", "ModViewer.ZzzExtract.deps.json", "ModViewer.ZzzExtract.runtimeconfig.json"}
        if (record.get("version") != VERSION or record.get("parser") != PARSER_COMMIT
                or not isinstance(files, dict) or not required.issubset(files) or len(files) > 2000):
            raise ValueError("Unsupported extraction runtime manifest.")
        for relative, digest in files.items():
            runtime.check_cancelled(cancel)
            file = (root / relative).resolve()
            if not file.is_relative_to(root.resolve()) or not file.is_file():
                raise ValueError("Unsafe or missing extraction runtime file.")
            with file.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise ValueError("Extraction runtime checksum verification failed.")
    except (OSError, TypeError, json.JSONDecodeError) as error:
        raise ValueError("The bundled game reader is unavailable. Build it with tools/build_zzz_extract.py or reinstall the viewer.") from error
    return root / "ModViewer.ZzzExtract.exe"


class Client(runtime.Client):
    # Games also index files holding materials or textures to locate prop textures.
    index_files = True
    # Command-line flag that selects the game layout; set by each game's runtime module.
    game_flag = None

    def __init__(self, executable, folder, work, cancel):
        self.root = self.validate_folder(folder)
        self.executable, self.work, self.cancel = Path(executable), Path(work), cancel
        self.serial, self.process = 0, None

    def command(self):
        return [str(self.executable), self.game_flag, str(self.root), "--work", str(self.work)]

    def scan(self, block):
        return self.call("scan", block=Path(block).relative_to(self.root).as_posix())["rows"]

    def scan_many(self, blocks):
        names = [Path(block).relative_to(self.root).as_posix() for block in blocks]
        items = self.call("scan_batch", blocks=names, files=self.index_files)["items"]
        if len(items) != len(names) or [item.get("block") for item in items] != names:
            raise ValueError("The native metadata scan is incomplete.")
        return [{**row, "block": item["block"]} for item in items for row in item["rows"]]

    def read(self, locator):
        return self.call("read", **{key: locator[key] for key in ("block", "offset", "cab", "file_ordinal", "path_id")})
