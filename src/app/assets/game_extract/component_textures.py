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
import struct
from pathlib import Path

from app.assets import paths, texture_match
from app.assets.metadata import authored_roles, texture_role
from app.assets.surface_effects import auxiliary_role, map_filename
from app.assets.texture_rows import ROLE_LABELS, canonical_rows, next_extra_label, row_role, row_slot, set_role
from core.textures.dds import inspect_dds_header
from core.textures.pipeline import load_texture_image_full


ASSET_FILES = "AssetFiles"
# A component-metadata component keeps its textures in its first (only) texture range.
_RANGE = 0


def _image(source, name=None):
    """Decode one texture for the tolerant, full-resolution matcher."""
    return load_texture_image_full(source if name else str(source), source_name=name)


def _existing_texture(asset, relative, data, name):
    """Whether an unreferenced existing file can safely be reused by its path."""
    path = paths.safe_asset_path(str(asset), relative)
    if not path:
        return False
    try:
        existing = Path(path).read_bytes()
    except OSError:
        return False
    if existing == data:
        return True
    return texture_match.match_reencoded(_image(data, name), _image(path)) is not None


def _row_file(asset, folder, row):
    """The Asset path of a row's ``.dds`` file, or None."""
    reference = row[3] if len(row) > 3 else None
    if not (isinstance(reference, str) and reference.lower().endswith(".dds")):
        return None
    return paths.safe_asset_path(str(asset), posixpath.normpath(posixpath.join(folder, reference)))


def _matching_row(rows, asset, folder, wanted):
    """Return the unique exact/near pixel match, or None when ambiguous."""
    files = {}
    for row in rows:
        path = _row_file(asset, folder, row)
        if path:
            files.setdefault(path, []).append(row)
    matches = {quality: [] for quality in ("exact", "near")}
    for path, held in files.items():
        quality = texture_match.match_reencoded(wanted, _image(path))
        if quality:
            matches[quality].append(held)
    for quality in ("exact", "near"):
        if len(matches[quality]) == 1:
            held = matches[quality][0]
            return next((row for row in held if row_slot(row) is not None), held[0])
        if matches[quality]:
            return None
    return None


def _surface_row(rows, asset, folder, name, data, legacy_srgb):
    wanted = load_texture_image_full(data, source_name=name)
    if wanted is None:
        return None, "unsupported"
    candidates = {}
    for row in rows:
        path = _row_file(asset, folder, row)
        if path and (row[0].startswith("TextureSlot") or row[0].startswith("TextureExtra")):
            candidates.setdefault(path, row)
    matches = {"exact": [], "near": []}
    role = auxiliary_role(data, legacy_srgb)
    for path, row in candidates.items():
        try:
            with open(path, "rb") as stream:
                header = stream.read(148)
        except OSError:
            continue
        info = inspect_dds_header(header)
        if info and (info.width, info.height) != wanted.size:
            continue
        if auxiliary_role(header, legacy_srgb) != role:
            continue
        quality = texture_match.match_reencoded(wanted, load_texture_image_full(path))
        if quality:
            matches[quality].append(row)
    for quality, found in matches.items():
        if found:
            return (found[0], quality) if len(found) == 1 else (None, "ambiguous")
    return None, "unmatched"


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


def portrait_inputs(profile, facts, diffuse, fetch):
    """Collect only explicit, switch-enabled bindings from a proven rig section."""
    from app.assets.portrait import LAYERS, layer_for
    from .materials import parameter_name
    from .unity_dds import top_mip, wrap

    native = facts.get("native") or {}
    parent = native.get("parent")
    layer = layer_for(profile, parent)
    if layer not in ("face", "iris"):
        return None
    params = facts["params"]

    def texture(parameter):
        name = parameter_name(params, parameter)
        return fetch(params[name]) if name and params[name] else None

    maps = {}
    for slot in LAYERS[layer]:
        flag = "glintSwitch" if slot == "glint" else "eyeSwitch" if layer == "iris" else "faceSwitch"
        switches = native["switches"]
        if slot not in profile or switches.get(parameter_name(switches, profile.get(flag))) is not True:
            continue
        item = texture(profile[slot])
        if not item:
            continue
        data = item[1]
        if len(data) < 148 or data[84:88] != b"DX10" or not top_mip(data):
            continue
        fmt, = struct.unpack_from("<I", data, 128)
        if fmt not in (71, 77, 87, 98, 28):
            continue
        if fmt == 87:
            # Keep all four linear channels in a format supported by the preview decoder.
            height, width = struct.unpack_from("<II", data, 12)
            if len(data) != 148 + 4 * height * width:
                continue
            pixels = bytearray(data[148:])
            pixels[0::4], pixels[2::4] = pixels[2::4], pixels[0::4]
            data = wrap(width, height, 28, pixels)
        maps[slot] = data
    paint = texture(diffuse) if maps else None
    if not paint:
        return None
    floats = native["floats"]
    power = floats.get(parameter_name(floats, profile.get("glintPower")))
    return dict(parent=parent, glintPower=power), paint[1], maps


def _stage_portrait(asset, folder, rows, item, put, written):
    from app.assets.portrait import map_filename
    from .unity_dds import top_mip

    descriptor, paint, maps = item
    paints = [row for row in rows if row_role(row) == "diffuse"]
    path = _row_file(asset, folder, paints[0]) if len(paints) == 1 else None
    if not path or paint[84:88] != b"DX10":
        return None
    try:
        with open(path, "rb") as stream:
            source = stream.read(len(paint))
    except OSError:
        return None
    if (source[12:20] != paint[12:20] or source[84:88] != b"DX10" or source[128:132] != paint[128:132]
            or not top_mip(paint) or top_mip(source) != top_mip(paint)):
        return None
    files = {}
    for slot, data in maps.items():
        name = map_filename(data)
        relative = posixpath.normpath(posixpath.join(folder, name))
        if relative not in written:
            put(relative, data)
        files[slot] = name
    return dict(descriptor, paint=Path(path).name, maps=files)


def _proven_slot(rows, labels, parameter):
    """Only a unique captured file and unambiguous parameter can replace a generated map."""
    found = {}
    for label in labels or ():
        params = label["parameters"]
        if len(params) != 1 or params[0]["name"] != parameter or params[0].get("match") not in ("exact", "near", "encoded"):
            continue
        for row in rows:
            if (row[0], row[3], row[2]) == (label["slot"], label["file"], label["hash"]):
                found.setdefault(row[3], (row, params[0]["match"]))
    return next(iter(found.values())) if len(found) == 1 else (None, None)


def _encoded_capture(asset, folder, row, quality):
    return (quality == "encoded" and row[3].lower().endswith((".png", ".jpg", ".jpeg"))
            and paths.safe_asset_path(str(asset), posixpath.normpath(posixpath.join(folder, row[3]))))


def _retire_extra(rows, name, label):
    rows[:] = [row for row in rows if not (row[0].startswith("TextureExtra") and not row[2]
                                          and row[3] == name and row[4:] in ([], [label]))]


def stage(asset, captured, fingerprints, roles, output, *, slot_labels=None, label_names=None, diagnostics=None, role_parameters=None,
          legacy_srgb=()):
    """Stage the files and ``Metadata.json`` rewrites that give components the game *roles*; returns their paths.

    *roles* is ``{captured index: {role: (file name, DDS bytes)}}`` with ``light_map``, ``diffuse`` or ``normal_map`` roles.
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

    reports = {}
    for record in diagnostics or ():
        if record["status"] == "unmatched":
            reports.setdefault(record["component"], []).append(record)
    by_object = {}
    slot_labels = slot_labels or {}
    for index in sorted(set(roles) | set(slot_labels)):
        by_object.setdefault(captured[index]["object"], []).append(
            (captured[index]["component_ordinal"], index, roles.get(index, {}), slot_labels.get(index)))
    for folder, items in by_object.items():
        relative = posixpath.normpath(posixpath.join(folder, "Metadata.json"))
        file = asset / relative
        data = file.read_bytes()
        if digests.get(file.resolve()) != hashlib.sha256(data).hexdigest():
            raise ValueError("The Asset changed during extraction. Reload it and retry.")
        document = json.loads(data.decode("utf-8-sig"))
        changed = False
        for ordinal, index, textures, labels in items:
            component = document["components"][ordinal]
            ranges = component.get("texture_hashes")
            ranges = ranges if isinstance(ranges, list) and ranges else [[]]
            rows = canonical_rows(ranges[_RANGE])
            tagged, added = False, []
            # Masks and normals replace a different captured role when the game proves the binding.
            for role in ("light_map", "diffuse", "normal_map"):
                if role not in textures:
                    continue
                name, texture = textures[role]
                parameter = (role_parameters or {}).get(role)
                if parameter:
                    slot, quality = _proven_slot(rows, labels, parameter)
                    if slot and row_role(slot) in (None, role) and (
                            _row_file(asset, folder, slot) or _encoded_capture(asset, folder, slot, quality)):
                        _retire_extra(rows, name, ROLE_LABELS[role])
                        set_role(rows, slot, role)
                        tagged = True
                        continue
                wanted = _image(texture, name)
                held = next((row for row in rows if row_role(row) == role), None)
                target = extra = None
                if held is None or (role in ("light_map", "normal_map") and (
                        (path := _row_file(asset, folder, held)) is None
                        or texture_match.match_reencoded(wanted, _image(path)) is None)):
                    free = [row for row in rows if row_role(row) in (None, role)]
                    target = _matching_row(free, asset, folder, wanted) if wanted is not None else None
                    if target is None:
                        # Only a texture the Asset does not hold is written, once even when components share it.
                        game_relative = posixpath.normpath(posixpath.join(folder, name))
                        if (game_relative not in written
                                and not _existing_texture(asset, game_relative, texture, name)):
                            put(game_relative, texture)
                        target = extra = [next_extra_label(rows), ".dds", "", name]
                        rows.append(extra)
                if target is None:
                    continue
                set_role(rows, target, role)
                tagged = True
                if extra is not None:
                    added.append(role)
            if "portrait" in textures:
                item = textures["portrait"]
                portrait = item and _stage_portrait(asset, folder, rows, item, put, written)
                if component.get("portrait") != portrait:
                    component.pop("portrait", None)
                    if portrait:
                        component["portrait"] = portrait
                    changed = True
            protected = set()
            reserved = set()
            outcomes = {}
            for parameter, (name, data) in (textures.get("surface") or {}).items():
                label = (label_names or {}).get(parameter, parameter)
                reserved.add(label)
                free = [row for row in rows if len(row) <= 4 or row[4:] in ([label], [parameter])]
                target, quality = _proven_slot(rows, labels, parameter)
                srgb = parameter in legacy_srgb
                if target and target in free and (
                        _encoded_capture(asset, folder, target, quality)
                        or ((path := _row_file(asset, folder, target)) and auxiliary_role(path, srgb) == auxiliary_role(data, srgb))):
                    _retire_extra(rows, map_filename(data), label)
                else:
                    target, quality = _surface_row(free, asset, folder, name, data, srgb)
                outcomes[parameter] = dict(status="matched" if target else "staged", comparison=quality)
                if target is None:
                    name = map_filename(data)
                    relative_map = posixpath.normpath(posixpath.join(folder, name))
                    if relative_map not in written:
                        put(relative_map, data)
                    target = next((r for r in free if r[3] == name), None)
                    if target is None:
                        target = [next_extra_label(rows), ".dds", "", name]
                        rows.append(target)
                for row in rows:
                    if row is not target and row[4:] in ([label], [parameter]):
                        del row[4:]
                target[4:] = [label]
                protected.add(id(target))
                tagged = True
            for label in labels or ():
                names = {(label_names or {}).get(p["name"], p["name"]) for p in label["parameters"]}
                if len(names) != 1:
                    continue
                name = next(iter(names))
                # A pixel match cannot displace or duplicate a staged game binding.
                if (name in reserved or texture_role(name) in textures) and not (
                        len(label["parameters"]) == 1 and label["parameters"][0].get("match") == "encoded"
                        and any(r[3] == label["file"] and r[4:] == [name] for r in rows)):
                    continue
                for row in rows:
                    if id(row) in protected:
                        continue
                    if row_role(row) in textures:
                        continue
                    if (row[0], row[3], row[2]) != (label["slot"], label["file"], label["hash"]):
                        continue
                    if row[4:] == [name]:
                        continue
                    row[4:] = [name]
                    tagged = True
            for record in reports.get(index, ()):
                parameter = record["parameter"]
                if parameter in outcomes:
                    record.update(outcomes[parameter])
                else:
                    label = (label_names or {}).get(parameter, parameter)
                    files = {r[3] for r in rows if r[4:] == [label] and isinstance(r[3], str)}
                    if files:
                        record["status"] = "matched" if len(files) == 1 else "ambiguous"
            if labels is not None and "game_texture_labels" in component:
                component.pop("game_texture_labels")
                changed = True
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
