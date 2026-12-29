"""Conservative, reversible defaults for missing Unreal materials."""

import re
import struct

import numpy as np
from PIL import Image, ImageDraw

from app.assets.shader_evidence import connected
from .package_similarity import _GENERIC, is_pair, rank, tokens as _tokens
from .runtime import check_cancelled

_GRID = 128
# DXGI format -> bytes per block, Pillow mode, BC decoder.
_FORMATS = {72: (8, "RGBA", 1), 78: (16, "RGBA", 3), 99: (16, "RGBA", 7), 83: (16, "RGB", 5)}


def _compatible(slot, texture):
    words = [word for word in _tokens(slot) if word not in _GENERIC]
    # Some exporters append a duplicate counter to an already numbered slot.
    if len(words) >= 3 and words[-2].isdigit() and re.fullmatch("0[0-9]{2}", words[-1]):
        words.pop()
    names = {word for word in words if word.isalpha()}
    numbers = [word.lstrip("0") for word in words if word.isdigit()]
    named = set(texture) - _GENERIC - {"d", "n", "diffuse", "normal", "albedo", "bc", "base", "color", "basecolor"}
    return (bool(names) and names.issubset(texture)
            and numbers == [word.lstrip("0") for word in texture if word.isdigit()]
            and (bool(numbers) or len(names) >= 2 or names == named))


def _coverage(blob, entry):
    def stream(field, dtype):
        ref = entry[field]
        return np.frombuffer(blob, dtype, ref["length"] // 4, ref["offset"])

    uv = stream("uv", "<f4").reshape(-1, 2).copy()
    if not len(uv) or not np.isfinite(uv).all() or uv.min() < 0 or uv.max() > 1:
        return None
    uv[:, 1] = 1 - uv[:, 1]
    triangles = uv[stream("idx", "<u4")].reshape(-1, 3, 2)
    a, b = triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]
    area = np.abs(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0])
    if area.sum() < 0.02:
        return None
    image = Image.new("L", (_GRID, _GRID))
    draw = ImageDraw.Draw(image)
    for triangle in (triangles[area > 0] * _GRID).reshape(-1, 6):
        draw.polygon(triangle.tolist(), fill=1)
    mask = np.asarray(image).astype(bool)
    return mask if mask.mean() >= .01 else None


def _detail(data, role):
    height, width = struct.unpack_from("<II", data, 12)
    fmt, = struct.unpack_from("<I", data, 128)
    if (fmt not in _FORMATS or (fmt == 83) != (role == "normal_map")
            or min(width, height) < _GRID * 4 or width % 4 or height % 4):
        return None
    size, mode, codec = _FORMATS[fmt]
    # Sample one native block per cell without decoding or resizing a full mip.
    blocks = np.frombuffer(data, f"V{size}", offset=148).reshape(height // 4, width // 4)
    centers = np.arange(_GRID) * 2 + 1
    sample = blocks[np.ix_(centers * height // (8 * _GRID), centers * width // (8 * _GRID))]
    image = Image.frombytes(mode, (_GRID * 4, _GRID * 4), sample.tobytes(), "bcn", (codec, f"BC{codec}"))
    pixels = np.asarray(image).reshape(_GRID, 4, _GRID, 4, -1).mean((1, 3))
    if role == "normal_map":
        return np.abs(pixels[:, :, :2] - 128).max(2) > 10
    rgb = pixels[:, :, :3]
    dx = np.abs(np.diff(rgb, axis=1, prepend=rgb[:, :1]))
    dy = np.abs(np.diff(rgb, axis=0, prepend=rgb[:1]))
    return (np.maximum(dx, dy).max(2) > 18) & (pixels[:, :, 3] > 128)


def _atlas_identity(path):
    """Group role siblings by folder and stem, allowing a role before a numeric suffix."""
    words = _tokens(path)
    while words and words[0] in _GENERIC:
        words.pop(0)
    suffix = next((i for i in reversed(range(len(words))) if words[i].isalpha()), None)
    if suffix is not None:
        words.pop(suffix)
    return path.rpartition("/")[0].casefold(), tuple(words)


def _family(source, slot, identity):
    folder, stem = identity
    mesh = set(_tokens(source)) - _GENERIC
    words = _tokens(slot)
    numbers = [word for word in words if word.isdigit()]
    # Require a shared mesh/atlas name and corroborate it with the slot's ID or name.
    # Additional slot numbers can denote a different material or outfit.
    names = {word for word in stem if word.isalpha() and len(word) > 1 and word in mesh}
    if not names or len(numbers) > 1:
        return None
    if numbers and (numbers[0] not in mesh or numbers[0] not in stem):
        return None
    if not numbers and names.isdisjoint(words):
        return None
    # Require separate part evidence, e.g. a slot and texture folder both naming a garment.
    parts = (set(_tokens(folder)) | set(stem)) - mesh - _GENERIC
    if not any(word.isalpha() and len(word) > 1 and word in parts for word in words):
        return None
    if words[-1].isalpha() and len(words[-1]) == 1:
        words.pop()
    return source, tuple(words), identity


def _concentrated(detail, mask):
    share = detail[mask].sum() / detail.sum()
    area = mask.mean()
    return (share >= 0.45 and share >= 1.75 * area) or (share >= 0.10 and share >= 2 * area)


def _smooth_sibling(mask, anchor, color, normal):
    # A smoother island may concentrate little normal detail. Require a distinct footprint
    # and compare both channels against nearby translations of that exact UV layout.
    if (mask & anchor).sum() > 0.15 * min(mask.sum(), anchor.sum()):
        return False
    diffuse = color[mask].sum()
    relief = normal[mask].sum()
    if diffuse < 0.10 * color.sum() or relief > 0.5 * mask.mean() * normal.sum():
        return False
    offsets = [np.roll(mask, shift, axis) for axis in (0, 1) for shift in (-_GRID // 16, _GRID // 16)]
    return (all(diffuse > 1.05 * color[other].sum() for other in offsets)
            and all(relief < 0.90 * normal[other].sum() for other in offsets))


def _detail_map(data, role):
    try:
        detail = _detail(data, role)
    except (OSError, ValueError):
        return None
    return detail if detail is not None and detail.sum() >= 128 else None


def _matches(entry, eligible, atlases):
    slot = entry["package_material"]
    exact = [(path, data, role) for path, data, role, tokens in eligible if _compatible(slot, tokens)]
    if exact:
        return None, exact
    possible = [(family, items) for identity, items in atlases.items()
                if (family := _family(entry["source"], slot, identity))]
    if len(possible) != 1:
        return None, []
    family, items = possible[0]
    if not is_pair(items):
        return None, []
    return family, items


def _spatial_support(detail, mask):
    area = mask.mean()
    if area <= .55:
        return _concentrated(detail, mask)
    if area > .85:
        return False
    inside = detail[mask].sum()
    return (inside >= 1.1 * area * detail.sum()
            and all(inside > 1.10 * detail[np.roll(mask, shift, axis)].sum()
                    for axis in (0, 1) for shift in (-_GRID // 16, _GRID // 16)))


def _fallback(leaders, mask, details, selected, suggestions):
    if len({option[3] for option in leaders.values()}) > 1:
        return
    for role, (score, path, data, _) in leaders.items():
        if path not in details:
            details[path] = _detail_map(data, role)
        detail = details[path]
        if detail is None:
            continue
        supported = _spatial_support(detail, mask)
        score += 15 if supported else 0
        texture = role + "::" + path + ".dds"
        if supported and score >= 80:
            selected[role] = texture
        elif score >= 65 and (supported or mask.mean() > .85):
            suggestions[role] = (texture, score)


def _apply_local_conventions(entries, families, defaults, proposed):
    """Learn a color marker from independently aligned pairs, never from other suggestions."""
    colors = {}
    for (folder, stem), items in families.items():
        if len(stem) < 2 or not stem[-1].isalpha() or len(stem[-1]) < 2:
            continue
        normal = next((p for p, _, role, _ in items if role == "normal_map"), None) if is_pair(items) else None
        pair = "normal_map::" + normal + ".dds" if normal else None
        for path, _, _, hint in items:
            words = _tokens(path)
            if hint != "srgb" or not words or not words[-1].isalpha() or words[-1] in _GENERIC:
                continue
            colors["diffuse::" + path + ".dds"] = (folder, stem, words[-1], pair)

    def convention(key, info):
        folder, stem, marker, _ = info
        return entries[key]["source"], folder, stem[:-1], marker

    verified = set()
    for key, selected in defaults.items():
        info = colors.get(selected.get("diffuse"))
        if info and info[3] and selected.get("normal_map") == info[3]:
            verified.add(convention(key, info))
    for key, offered in list(proposed.items()):
        texture, _ = offered.get("diffuse", (None, None))
        info = colors.get(texture)
        if not info or convention(key, info) not in verified:
            continue
        words = _tokens(entries[key]["package_material"])
        while words and words[0] in _GENERIC:
            words.pop(0)
        if tuple(words) == info[1] and len(families[info[:2]]) == 1:
            defaults.setdefault(key, {})["diffuse"] = texture
            del offered["diffuse"]
            if not offered:
                del proposed[key]


def _spatial(blob, entries, candidates, cancel, suggestions=None):
    """Prefer exact slot matches. A shared atlas needs independent color and normal evidence."""
    defaults, details, groups = {}, {}, {}
    eligible, atlases = [], {}
    families, rankings, proposed = {}, {}, {}
    for path, data, role, hint in candidates:
        if (hint, role) not in {("color", "diffuse"), ("srgb", "diffuse"), ("normal", "normal_map")}:
            continue
        # Never strip an arbitrary descriptive word as though it were a role marker.
        words = _tokens(path)
        if hint == "srgb" and len(next((w for w in reversed(words) if w.isalpha()), "")) > 2:
            continue
        identity = _atlas_identity(path)
        families.setdefault(identity, []).append((path, data, role, hint))
        if hint != "srgb":
            eligible.append((path, data, role, words))
            atlases.setdefault(identity, []).append((path, data, role))
    if not families:
        return {}
    remaining = 250_000
    for key, entry in entries.items():
        slot = entry.get("package_material")
        if not slot or entry.get("texture_pending") or slot == entry["source"]:
            continue
        check_cancelled(cancel)
        family, matches = _matches(entry, eligible, atlases)
        if family is None and slot not in rankings:
            rankings[slot] = rank(slot, families)
        if not matches and not rankings[slot]:
            continue
        # Charge tiny sections too, bounding retained coverage masks as well as triangle work.
        remaining -= max(256, entry["idx"]["length"] // 12)
        if remaining < 0:
            return {}
        mask = _coverage(blob, entry)
        if mask is None:
            continue
        if family is None:
            exact = {_atlas_identity(path) for path, _, _ in matches}
            roles = {role for _, _, role in matches}
            leaders = {role: item for role, item in rankings[slot].items()
                       if not matches or (exact == {item[3]} and (role not in roles or mask.mean() > .85))}
            chosen, offered = {}, {}
            _fallback(leaders, mask, details, chosen, offered)
            if chosen:
                defaults[key] = chosen
            if offered:
                proposed[key] = offered
        if family is not None and mask.mean() > .55:
            continue
        selected = {}
        for path, data, role in matches:
            if sum(other == role for _, _, other in matches) != 1:
                continue
            if path not in details:
                details[path] = _detail_map(data, role)
            detail = details[path]
            if detail is None:
                continue
            selected[role] = role + "::" + path + ".dds"
            if family is None and _spatial_support(detail, mask):
                defaults.setdefault(key, {})[role] = selected[role]
        if family is not None and len(selected) == 2:
            maps = {role: details[path] for path, _, role in matches}
            _, _, members = groups.setdefault(family, (selected, maps, {}))
            members[key] = mask

    for selected, maps, members in groups.values():
        anchors = []
        for key, mask in members.items():
            if all(_concentrated(detail, mask) for detail in maps.values()):
                defaults[key] = selected
                anchors.append(mask)
        if not anchors:
            continue
        anchor = np.logical_or.reduce(anchors)
        for key, mask in members.items():
            check_cancelled(cancel)
            if key not in defaults and _smooth_sibling(mask, anchor, maps["diffuse"], maps["normal_map"]):
                defaults[key] = selected
    if proposed:
        _apply_local_conventions(entries, families, defaults, proposed)
    if suggestions is not None:
        suggestions.update(proposed)
    return defaults



def match(blob, entries, candidates, cancel, suggestions=None):
    """Apply verified shader evidence to automatic bindings and reversible suggestions."""
    proposed = {}
    guesses = _spatial(blob, entries, candidates, cancel, proposed)
    available = {}
    for path, _, role, hint in candidates:
        if (role, hint) in {("diffuse", "color"), ("diffuse", "srgb"), ("normal_map", "normal")}:
            identity = role, path.casefold()
            available[identity] = None if identity in available else path
    result = {}
    for key, entry in entries.items():
        check_cancelled(cancel)
        selected = dict(guesses.get(key, {}))
        for role, package in entry.get("shader_defaults", {}).items():
            path = available.get((role, package.casefold()))
            if path and not (role == "diffuse" and entry.get("texture_pending")):
                selected[role] = role + "::" + path + ".dds"
        def allowed(role):
            return (connected(entry.get("shader_mask"), role) is not False
                    and entry.get("shader_compiled", {}).get(role) is not False)
        selected = {role: value for role, value in selected.items() if allowed(role)}
        if selected:
            result[key] = selected
        if suggestions is not None:
            offered = {role: value for role, value in proposed.get(key, {}).items()
                       if role not in selected and allowed(role)}
            if offered:
                suggestions[key] = offered
    return result
