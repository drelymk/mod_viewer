"""Uncaptured Genshin Impact props skinned to the verified rig, shown only during clip playback.

A prop takes the ZZZ attachment proof (a mesh in the verified Avatar's bundle that no
captured component came from, whose inverse binds prove a placement against that Avatar
and whose positive skin weight lies only on bones no captured palette uses). Genshin
clips carry no visibility curves, so the timing evidence is the game's own prefabs and clips:
a prop every renderer under a verified Avatar copy draws (enabled, GameObject chain active)
is shown in every clip. A prop any such prefab hides (skill objects, burst forms) is shown only
while a clip moves its own bones (the ZZZ clip windows). Names never decide.
Textures follow ZZZ's byte-exact slot learning; renderers route through these explicit
pointers, and captured roles come from the GIMI Asset's own resolved texture files.
"""

import hashlib
from pathlib import Path
import zlib

from app.assets.loader.hash_asset import load_hash_asset
from core.games.registry import extraction_profile
from . import gi_runtime, unity_dds, unity_index, unity_prop_textures, unity_props
from .runtime import ExtractionCancelled, check_cancelled

MAX_RENDERERS = 64
MAX_TEXTURE_BYTES = 512 * 1024 * 1024


def _null_avatar(row, renderer, prefabs):
    """Whether a renderer with a null Avatar pointer sits in one of the ``prefabs`` (block, offset) files."""
    return (row["block"], row["offset"]) in prefabs and (renderer.get("avatar") or {}).get("path_id") == 0


def routes(index, sources, avatar, prefabs=frozenset()):
    """Mesh identity -> renderer rows that draw exactly that mesh under an Avatar of ``sources``
    (row identities), on a path under ``avatar``. A generic-rig object has no Avatar to point at:
    its renderers with a null Avatar pointer inside one of ``prefabs`` ((block, offset) files) route too."""
    lookup = {}
    for row in index:
        if row["type"] in ("Mesh", "Avatar"):
            lookup.setdefault((row["type"], row["cab"].casefold(), row["path_id"]), []).append(row)
    paths = {bone["hash"] for bone in avatar["bones"]}
    found = {}
    for row in index:
        renderer = row.get("renderer") if row["type"] == "SkinnedMeshRenderer" else None
        if not isinstance(renderer, dict) or not isinstance(renderer.get("path"), str):
            continue
        # The path may start with the model prefab's own root, which the Avatar's skeleton leaves out.
        names = [renderer["path"], *([renderer["path"].split("/", 1)[1]] if "/" in renderer["path"] else [])]
        if not any(zlib.crc32(name.encode("utf-8")) in paths for name in names):
            continue
        avatars = unity_index.references(lookup, row, renderer.get("avatar"), "Avatar")
        meshes = unity_index.references(lookup, row, renderer.get("mesh"), "Mesh")
        if len(meshes) == 1 and (avatars and avatars <= sources or _null_avatar(row, renderer, prefabs)):
            found.setdefault(next(iter(meshes)), []).append(row)
    return found


def admission(client, routed, cancel, hidden):
    """``admit`` callback: every routed prefab must prove the prop's default visibility.

    A prop some prefab hides is admitted, and its identity added to ``hidden``, for clip windows."""

    def admit(row, _mesh):
        renderers = sorted(routed.get(unity_index.identity(row), ()), key=unity_index.identity)
        if not renderers:
            return "No prefab under the verified Avatar draws the prop."
        if len(renderers) > MAX_RENDERERS:
            return "Too many prefabs draw the prop to verify its visibility."
        hides = False
        for renderer in renderers:
            check_cancelled(cancel)
            try:
                visible = client.read(renderer).get("visible")
            except ExtractionCancelled:
                raise
            except (ValueError, KeyError, TypeError, AttributeError):
                visible = None
            if visible is False:
                hides = True
            elif visible is not True:
                return "The prop's prefab visibility could not be proven."
        if hides:
            hidden.add(unity_index.identity(row))
        return None

    return admit


def captured_payloads(root, record):
    """``payloads(asset, part)`` for GIMI: digests of a captured part's resolved role textures."""
    roles = set(unity_prop_textures.CAPTURED_ROLES.values())
    files = None

    def payloads(_asset, captured):
        nonlocal files
        if files is None:
            # Loaded once, only when a prop needs textures; a load failure leaves props untextured.
            files = {(part.geometry_hash, part.metadata_entry, part.component_ordinal):
                     {role: texture.path for role, texture in part.textures.items() if role in roles}
                     for part in load_hash_asset(extraction_profile(gi_runtime.EXTRACTION).asset_type, root, record).parts}
        key = (captured.get("geometry_hash"), captured.get("metadata_entry"), captured.get("component_ordinal"))
        result = {}
        for role, file in sorted(files.get(key, {}).items()):
            try:
                path = Path(file)
                if path.stat().st_size > MAX_TEXTURE_BYTES:
                    continue
                payload = unity_dds.top_mip(path.read_bytes())
            except OSError:
                continue
            if payload is not None:
                # A payload two roles share proves neither.
                digest = hashlib.sha256(payload).hexdigest()
                result[digest] = role if result.get(digest, role) == role else None
        return {digest: role for digest, role in result.items() if role}

    return payloads


def extract(client, chosen, rig, index, library, cancel, mesh_hint, placement_tolerance, captured, routed, payloads, clips):
    """Write verified props under ``library/Props``; returns (entries, skipped).

    ``routed`` is :func:`routes` for the verified Avatar copies, ``payloads`` :func:`captured_payloads`
    and ``clips`` yields (clip_id, metadata, data) for the windows of props a prefab hides.
    """
    textures = dict(route=lambda _chosen, _mesh, source: sorted(routed.get(source, ()), key=unity_index.identity),
                    payloads=payloads)
    hidden = set()
    return unity_props.extract(client, chosen, rig, index, library, cancel, mesh_hint, captured, None,
                             placement_tolerance=placement_tolerance,
                             admit=admission(client, routed, cancel, hidden), textures=textures, clips=clips,
                             timed=lambda row: unity_index.identity(row) in hidden)
