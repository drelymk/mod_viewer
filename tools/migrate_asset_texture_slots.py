"""Migrate legacy hash.json texture rows using an Asset's extraction report."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import stat
import sys
import tempfile


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from app.assets.metadata import authored_roles, entries, texture_role  # noqa: E402
from app.assets.texture_rows import captured_row, row_role, row_slot  # noqa: E402


def relative_key(value):
    if not isinstance(value, str):
        return None
    path = PureWindowsPath(value)
    if path.anchor or not path.parts or ".." in path.parts:
        return None
    return tuple(part.casefold() for part in path.parts)


def folder_key(parts):
    # Asset removal can prefix an object folder without changing its report.
    return tuple(part.casefold().removeprefix("disabled_") for part in parts)


def asset_file_key(metadata_dir, filename):
    path = relative_key(filename)
    return (*metadata_dir, *folder_key(path[:-1]), path[-1]) if path else None


def evidence(report):
    if not isinstance(report, dict) or report.get("schema") != 1:
        raise ValueError("unsupported extraction report schema")
    ranges = defaultdict(list)
    for output in report["outputs"]:
        metadata = relative_key(output.get("metadata"))
        vb = relative_key(output.get("vb"))
        ib = relative_key(output.get("ib"))
        if not metadata or metadata[-1] != "hash.json" or not vb or not ib:
            continue
        source_range = output["original_range"]
        key = (
            folder_key(metadata[:-1]),
            (*folder_key(vb[:-1]), vb[-1]),
            (*folder_key(ib[:-1]), ib[-1]),
            output["part"],
            source_range["first"],
            source_range["count"],
        )
        textures = defaultdict(set)
        for texture in output["textures"]:
            path = relative_key(texture.get("output"))
            label = texture.get("role")
            role = texture_role(label)
            slot = texture.get("slot")
            digest = texture.get("hash")
            if (
                path
                and type(slot) is int
                and slot >= 0
                and (role or row_slot([label]) == slot)
                and texture.get("captured_pass") is not False
                and isinstance(digest, str)
                and digest
            ):
                match = ((*folder_key(path[:-1]), path[-1]), digest.casefold())
                textures[match].add((slot, role))
        ranges[key].append(textures)
    return ranges


def migrate_range(rows, metadata_dir, textures, authored):
    changed = skipped = 0
    redundant = []
    for index, row in enumerate(rows):
        role = texture_role(row[0]) if isinstance(row, list) and row else None
        if not role:
            continue
        if len(row) != 4 or not isinstance(row[2], str):
            skipped += 1
            continue
        key = (asset_file_key(metadata_dir, row[3]), row[2].casefold())
        bindings = textures.get(key, ())
        slots = {
            slot for slot, recorded in bindings if role == recorded or role in authored
        }
        if len(slots) != 1:
            skipped += 1
            continue
        (slot,) = slots
        replacement = captured_row(
            {"slot": slot, "role": row[0], "hash": row[2]}, row[1], row[3]
        )
        held = [item for item in rows if row_slot(item) == slot]
        if not held:
            row[:] = replacement
        elif (
            len(held) == 1
            and held[0][1:4] == row[1:4]
            and row_role(held[0]) in (None, role)
        ):
            held[0][4:] = replacement[4:]
            redundant.append(index)
        else:
            skipped += 1
            continue
        changed += 1
    for index in reversed(redundant):
        del rows[index]
    return changed, skipped


def migrate(document, metadata_dir, ranges, counts):
    changed = 0
    for entry in entries(document):
        if not isinstance(entry, dict):
            continue
        groups = entry.get("texture_hashes", entry.get("textureHashes"))
        if not isinstance(groups, list):
            continue
        fields = (
            entry.get("ib_files"),
            entry.get("object_classifications"),
            entry.get("object_indexes"),
            entry.get("object_index_counts"),
        )
        vb = asset_file_key(metadata_dir, entry.get("vb_file"))
        for index, rows in enumerate(groups):
            if not isinstance(rows, list):
                continue
            candidates = ()
            if vb and all(
                isinstance(field, list) and index < len(field) for field in fields
            ):
                ib, part, first, count = (field[index] for field in fields)
                if isinstance(part, str) and type(first) is int and type(count) is int:
                    candidates = ranges.get(
                        (
                            metadata_dir,
                            vb,
                            asset_file_key(metadata_dir, ib),
                            part,
                            first,
                            count,
                        ),
                        (),
                    )
            textures = candidates[0] if len(candidates) == 1 else {}
            updated, skipped = migrate_range(
                rows, metadata_dir, textures, authored_roles(entry, index)
            )
            changed += updated
            if skipped:
                kind = "an exact capture match" if ranges else "report evidence"
                counts[f"legacy rows without {kind}"] += skipped
    return changed


def plain_path(path):
    return (
        not (
            getattr(path.lstat(), "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT
        )
        and not path.is_symlink()
    )


def scan(root):
    reports, metadata_files = {}, []
    for directory, children, files in os.walk(root):
        folder = Path(directory)
        children[:] = sorted(name for name in children if plain_path(folder / name))
        for name in sorted(files):
            path = folder / name
            if name.casefold() == "extraction_report.json" and plain_path(path):
                reports[folder] = path
            elif name.casefold() == "hash.json" and plain_path(path):
                metadata_files.append(path)
    return reports, metadata_files


def backup_path(path):
    return path.with_name(f"{path.name}.pre-slot-migration.bak")


def json_bytes(original, document):
    encoding = "utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"
    content = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    if b"\r\n" in original:
        content = content.replace("\n", "\r\n")
    return content.encode(encoding)


def replace_bytes(path, content):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
        os.replace(temporary, path)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def apply_updates(updates):
    for path, (original, _) in updates.items():
        if not plain_path(path) or path.read_bytes() != original:
            raise ValueError(f"file changed during migration: {path.name}")
        backup = backup_path(path)
        try:
            with backup.open("xb") as stream:
                stream.write(original)
        except FileExistsError:
            if not plain_path(backup) or backup.read_bytes() != original:
                raise ValueError(f"existing backup differs: {backup.name}") from None
    replaced = []
    try:
        for path, (original, replacement) in updates.items():
            if not plain_path(path) or path.read_bytes() != original:
                raise ValueError(f"file changed during migration: {path.name}")
            replace_bytes(path, replacement)
            replaced.append(path)
    except (OSError, ValueError):
        for path in reversed(replaced):
            original, replacement = updates[path]
            if plain_path(path) and path.read_bytes() == replacement:
                replace_bytes(path, original)
        raise


def recovered_original(path, document, metadata_dir, ranges):
    backup = backup_path(path)
    if not backup.is_file() or not plain_path(backup):
        return None
    original = backup.read_bytes()
    replay = json.loads(original)
    if migrate(replay, metadata_dir, ranges, Counter()) and replay == document:
        return original
    return None


def sidecar_updates(folder, proofs):
    """Refresh only checksums still tied to the proven pre-migration bytes."""
    updates = {}
    count = 0
    for name, marker in (
        ("Rig.json", "mod-viewer-rig"),
        ("Materials.json", "mod-viewer-materials"),
    ):
        path = folder / name
        if not path.is_file() or not plain_path(path):
            continue
        original = path.read_bytes()
        document = json.loads(original)
        if document.get("format") != marker:
            continue
        updated = 0
        for component in document["components"]:
            if name == "Rig.json":
                metadata = relative_key(component.get("metadata_file"))
                if not metadata or metadata[-1] != "hash.json":
                    continue
                object_dir = folder_key(metadata[:-1])
            else:
                object_name = component.get("object")
                object_path = relative_key(object_name)
                if object_name != "." and not object_path:
                    continue
                object_dir = folder_key(object_path or ())
            proof = proofs.get(object_dir)
            if proof and component.get("metadata_sha256") == proof[0]:
                component["metadata_sha256"] = proof[1]
                updated += 1
        if updated:
            updates[path] = original, json_bytes(original, document)
            count += updated
    return updates, count


def run(root, *, apply, verbose):
    reports, metadata_files = scan(root)
    files_updated = "files updated" if apply else "files to update"
    rows_updated = "rows updated" if apply else "rows to update"
    counts = Counter(
        {
            "reports found": len(reports),
            "metadata files scanned": len(metadata_files),
            files_updated: 0,
            rows_updated: 0,
        }
    )
    report_evidence = {}
    for folder, path in reports.items():
        try:
            report_evidence[folder] = evidence(
                json.loads(path.read_text(encoding="utf-8-sig"))
            )
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            print(f"{path}: {error}", file=sys.stderr)
            counts["errors"] += 1
            report_evidence[folder] = {}
    scopes = {}
    for path in metadata_files:
        report_folder = next(
            (folder for folder in path.parents if folder in report_evidence), None
        )
        metadata_dir = (
            folder_key(path.parent.relative_to(report_folder).parts)
            if report_folder
            else ()
        )
        scopes[path] = report_folder, metadata_dir
    scope_counts = Counter(scopes.values())
    pending = defaultdict(dict)
    proofs = defaultdict(dict)
    changed_rows = Counter()
    for path, (report_folder, metadata_dir) in scopes.items():
        if report_folder is not None and scope_counts[report_folder, metadata_dir] != 1:
            counts["ambiguous metadata files skipped"] += 1
            if verbose:
                print(f"  {path.relative_to(root)}: ambiguous metadata path")
            continue
        ranges = report_evidence.get(report_folder, {})
        try:
            original = path.read_bytes()
            document = json.loads(original.decode("utf-8-sig"))
            changed = migrate(document, metadata_dir, ranges, counts)
            if changed:
                replacement = json_bytes(original, document)
                pending[report_folder][path] = original, replacement
                changed_rows[report_folder] += changed
                if verbose:
                    print(f"  {path.relative_to(root)}: {changed} rows")
            else:
                replacement = original
                original = (
                    recovered_original(path, document, metadata_dir, ranges)
                    if ranges
                    else None
                )
            if original is not None:
                proofs[report_folder][metadata_dir] = (
                    hashlib.sha256(original).hexdigest(),
                    hashlib.sha256(replacement).hexdigest(),
                )
        except (OSError, ValueError) as error:
            print(f"{path}: {error}", file=sys.stderr)
            counts["errors"] += 1
    for folder, fingerprints in proofs.items():
        try:
            updates = pending[folder]
            sidecars, checksums = sidecar_updates(folder, fingerprints)
            if apply:
                apply_updates(updates | sidecars)
            counts[files_updated] += len(updates)
            counts[rows_updated] += changed_rows[folder]
            if sidecars:
                counts[
                    "sidecar files updated" if apply else "sidecar files to update"
                ] += len(sidecars)
                counts[
                    "sidecar checksums updated"
                    if apply
                    else "sidecar checksums to update"
                ] += checksums
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            print(f"{folder}: {error}", file=sys.stderr)
            counts["errors"] += 1
    for name, count in counts.items():
        print(f"  {name}: {count:,}")
    return bool(counts["errors"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "roots", nargs="+", type=Path, help="Asset library folders to scan"
    )
    parser.add_argument(
        "--apply", action="store_true", help="Write changes with per-file backups"
    )
    parser.add_argument(
        "--verbose", action="store_true", help="List each file that would change"
    )
    args = parser.parse_args()
    roots = list(dict.fromkeys(path.resolve() for path in args.roots))
    for root in roots:
        if not root.is_dir():
            parser.error(f"not a directory: {root}")
    if not args.apply:
        print("Dry run. Use --apply to write the changes.")
    failed = False
    for root in roots:
        print(root)
        failed |= run(root, apply=args.apply, verbose=args.verbose)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
