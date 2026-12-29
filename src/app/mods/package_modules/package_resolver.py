"""Resolve IoStore labels to virtual game paths using package identity, never filenames alone."""

from pathlib import Path
import tempfile

from app.assets.game_extract import archive_runtime, runtime
from core.package_mods.package_id import package_id

PREFIX = runtime.VIRTUAL_PREFIX
MAX_HEADERS = 4096


def candidate(stem, identity, roots):
    """Remove wrappers and splice any retained suffix onto a declared character root."""
    # Bound speculative work even for deep, adversarial indexes. Headers can recover the rest.
    if len(stem) > 1024:
        return None
    parts = stem.split("/")
    for start in range(min(12, len(parts))):
        suffix = "/".join(parts[start:])
        if package_id("/Game/" + suffix) == identity:
            return suffix
        if start + 1 < len(parts):
            for root in roots:
                candidate = root + "/" + suffix
                if package_id("/Game/" + candidate) == identity:
                    return candidate
    return None


def _probe(item, spec, ids, cancel):
    """Mount only this authorized pair, without game keys, mappings or installation access."""
    with tempfile.TemporaryDirectory() as directory:
        files = archive_runtime.validate_overlay([item.toc])
        client = archive_runtime.PackageClient(item.toc.parent, files, Path(directory), cancel)
        try:
            result = client.call("packageHeaders", files=files, engine=spec.engine, ids=ids,
                                 readContainerSoftReferences=spec.read_container_soft_references, timeout=30)
            return result["names"]
        finally:
            client.close()


def _headers(request, item, spec, ids):
    key = item.toc, spec.engine, spec.read_container_soft_references, tuple(ids)
    if key not in request.headers:
        try:
            result = _probe(item, spec, ids, request.cancel)
        except runtime.ExtractionCancelled:
            raise
        except (OSError, ValueError):
            result = {}
        request.read(item)  # Reject a container changed during the native read.
        request.headers[key] = {
            identity: name[len(PREFIX):] for identity in ids
            if isinstance(name := result.get(str(identity)), str) and name.startswith(PREFIX)
            and package_id("/Game/" + name[len(PREFIX):]) == identity}
    return request.headers[key]


def resolve(request, item, toc, spec):
    """Resolve before profile selection and duplicate detection. Keep shared files with a proven profile."""
    prefix = spec.content_root.casefold()
    roots = tuple(root.casefold() + "/" for root in spec.relative_roots)
    candidates = tuple(dict.fromkeys((*request.roots, *spec.relative_roots)))
    rows, pending = [], []
    outside = 0
    for path, identity in zip(toc.files, toc.package_ids):
        if request.cancel is not None:
            runtime.check_cancelled(request.cancel)
        rooted = path.casefold().startswith(prefix)
        if not path.lower().endswith(".uasset"):
            if not rooted and not path.casefold().startswith(roots):
                outside += 1
            continue
        stem = path[:-7]
        label = stem[len(prefix):] if rooted else stem
        # Older indexes may lack a chunk id. Preserve only the explicit content mount in that case.
        target = label if rooted and identity is None else None
        if identity is not None:
            target = request.candidate(label, identity, candidates)
            if target is None and identity and len(pending) < MAX_HEADERS:
                pending.append(identity)
        rows.append((rooted, label, identity, target))
    headers = {}
    if pending:
        if request.cancel is None:
            request.needs_headers = True
        else:
            headers = _headers(request, item, spec, pending)
    packages, identities, resolved = [], [], []
    matched = False
    for rooted, label, identity, target in rows:
        target = target or headers.get(identity)
        if not target:
            outside += 1
            continue
        matched |= rooted or target.casefold().startswith(roots)
        packages.append(PREFIX + target)
        identities.append(identity)
        if not rooted or label != target:
            resolved.append(PREFIX + target)
    if not matched:
        return (), (), len(toc.files), ()
    return tuple(packages), tuple(identities), outside, tuple(resolved)
