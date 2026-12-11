"""Game material textures recorded as texture roles of an Asset's components.

A see-through garment's mask (the game's TypeMask) becomes the component's ``light_map``: WWMI captures that
texture in its light-map slot, so a mod's light map (by hash, shader slot or RabbitFX) replaces it like any role.
A translucent component's game base color becomes its ``diffuse`` only when its ``Metadata.json`` names none.
A captured texture with exactly the game texture's pixels takes the role (keeping its native hash for mod
replacements); otherwise the game file is written beside the component's textures as a ``TextureExtra`` row.
Only a role on such a new file is recorded as authored: the loader accepts a file outside the captured naming
only then, while a captured file's role label already loads it.
Rig extraction stages each file at its Asset-relative path below ``ASSET_FILES`` in its output; the install
moves them into the Asset with the other sidecars and rolls them back together.
"""

import hashlib
import json
import posixpath
from pathlib import Path

from app.assets import paths
from app.assets.metadata import authored_roles
from app.assets.texture_rows import canonical_rows, next_extra_label, row_role, row_slot, set_role
from core.textures.pipeline import load_texture_image_full


ASSET_FILES = "AssetFiles"
# A component-metadata component keeps its textures in its first (only) texture range.
_RANGE = 0


def _pixels(source, name=None):
    """Decoded ``(size, RGBA bytes)`` of a texture file, or of DDS bytes named *name*; None when undecodable."""
    image = load_texture_image_full(source if name else str(source), source_name=name)
    return (image.size, image.tobytes()) if image is not None else None


def _row_file(asset, folder, row):
    """The Asset path of a row's ``.dds`` file, or None."""
    reference = row[3] if len(row) > 3 else None
    if not (isinstance(reference, str) and reference.lower().endswith(".dds")):
        return None
    return paths.safe_asset_path(str(asset), posixpath.normpath(posixpath.join(folder, reference)))


def _matching_row(rows, asset, folder, wanted):
    """The row whose file decodes to exactly *wanted* pixels, or None when none or several files do."""
    files = {}
    for row in rows:
        path = _row_file(asset, folder, row)
        if path:
            files.setdefault(path, []).append(row)
    matches = [held for path, held in files.items() if _pixels(path) == wanted]
    if len(matches) != 1:
        return None
    return next((row for row in matches[0] if row_slot(row) is not None), matches[0][0])


def with_role(asset, captured, role):
    """The captured indices whose ``Metadata.json`` component already names *role*; unreadable metadata names none."""
    asset, documents, result = Path(asset), {}, set()
    for index, component in enumerate(captured):
        folder = component["object"]
        if folder not in documents:
            try:
                documents[folder] = json.loads((asset / folder / "Metadata.json").read_bytes().decode("utf-8-sig"))
            except (OSError, ValueError):
                documents[folder] = None
        try:
            entry = documents[folder]["components"][component["component_ordinal"]]
            ranges = entry.get("texture_hashes")
            rows = canonical_rows(ranges[_RANGE] if isinstance(ranges, list) and ranges else [])
        except (TypeError, KeyError, IndexError, AttributeError):
            continue
        if any(row_role(row) == role for row in rows):
            result.add(index)
    return result


def stage(asset, captured, fingerprints, roles, output):
    """Stage the files and ``Metadata.json`` rewrites that give components the game *roles*; returns their paths.

    *roles* is ``{captured index: {role: (file name, DDS bytes)}}`` with ``light_map`` and ``diffuse`` roles.
    *fingerprints* holds the sha256 the capture recorded for each ``Metadata.json``; a file that no longer
    matches raises ValueError. Returned paths are relative to the Asset folder."""
    asset, staged = Path(asset), Path(output) / ASSET_FILES
    digests = {Path(file).resolve(): digest for file, digest in fingerprints.items()}
    written = []

    def put(relative, data):
        target = staged / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        written.append(relative)
        return target

    by_object = {}
    for index, textures in roles.items():
        by_object.setdefault(captured[index]["object"], []).append((captured[index]["component_ordinal"], textures))
    for folder, items in by_object.items():
        relative = posixpath.normpath(posixpath.join(folder, "Metadata.json"))
        file = asset / relative
        data = file.read_bytes()
        if digests.get(file.resolve()) != hashlib.sha256(data).hexdigest():
            raise ValueError("The Asset changed during extraction. Reload it and retry.")
        document = json.loads(data.decode("utf-8-sig"))
        changed = False
        for ordinal, textures in items:
            component = document["components"][ordinal]
            ranges = component.get("texture_hashes")
            ranges = ranges if isinstance(ranges, list) and ranges else [[]]
            rows = canonical_rows(ranges[_RANGE])
            tagged, added = False, []
            # The mask is proven by the game material, so it goes first and replaces a different light map.
            for role in ("light_map", "diffuse"):
                if role not in textures:
                    continue
                name, texture = textures[role]
                wanted = _pixels(texture, name)
                held = next((row for row in rows if row_role(row) == role), None)
                target = extra = None
                if held is None or (role == "light_map" and (
                        (path := _row_file(asset, folder, held)) is None or _pixels(path) != wanted)):
                    free = [row for row in rows if row_role(row) in (None, role)]
                    target = _matching_row(free, asset, folder, wanted) if wanted is not None else None
                    if target is None:
                        # Only a texture the Asset does not hold is written, once even when components share it.
                        game_relative = posixpath.normpath(posixpath.join(folder, name))
                        if game_relative not in written:
                            put(game_relative, texture)
                        target = extra = [next_extra_label(rows), ".dds", "", name]
                        rows.append(extra)
                if target is None:
                    continue
                set_role(rows, target, role)
                tagged = True
                if extra is not None:
                    added.append(role)
            if not tagged:
                continue
            ranges[_RANGE] = rows
            component["texture_hashes"] = ranges
            if added:
                roles_value = component.get("texture_assignment_roles")
                roles_value = roles_value if isinstance(roles_value, dict) else {}
                component["texture_assignment_roles"] = {
                    **roles_value, str(_RANGE): sorted({*authored_roles(component, _RANGE), *added})}
            changed = True
        if changed:
            put(relative, (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return written
