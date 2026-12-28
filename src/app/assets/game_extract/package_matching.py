"""Conservative, reversible defaults for missing Unreal materials."""

from collections import Counter
import re
import struct

import numpy as np
from PIL import Image, ImageDraw

from app.assets.shader_evidence import connected
from .runtime import check_cancelled

_GRID = 128
_GENERIC = {"mi", "m", "mat", "material", "instance", "t", "tex", "texture", "player", "default"}
# DXGI format -> bytes per block, Pillow mode, BC decoder.
_FORMATS = {72: (8, "RGBA", 1), 78: (16, "RGBA", 3), 99: (16, "RGBA", 7), 83: (16, "RGB", 5)}


def name_tokens(path):
    stem = path.rsplit("/", 1)[-1]
    return re.findall("[a-z]+|[0-9]+", re.sub("([a-z])([A-Z])", r"\1_\2", stem).casefold())


def _slot_identity(slot):
    words = [word for word in slot if word not in _GENERIC]
    # Some exporters append a duplicate counter to an already numbered slot.
    if len(words) >= 3 and words[-2].isdigit() and re.fullmatch("0[0-9]{2}", words[-1]):
        words.pop()
    names = {word for word in words if word.isalpha()}
    numbers = [word.lstrip("0") for word in words if word.isdigit()]
    return names, numbers


def _compatible(names, numbers, texture):
    if not names or not names.issubset(texture):
        return False
    if numbers != [word.lstrip("0") for word in texture if word.isdigit()]:
        return False
    return bool(numbers) or len(names) >= 2 or names == set(texture) - _GENERIC - {
        "d", "n", "diffuse", "normal", "albedo", "bc", "base", "color", "basecolor"}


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
    return mask if 0.01 <= mask.mean() <= 0.55 else None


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


def _atlas_identity(path, tokens):
    """Group role siblings by folder and stem, allowing a role before a numeric suffix."""
    words = tokens.copy()
    while words and words[0] in _GENERIC:
        words.pop(0)
    suffix = next((i for i in reversed(range(len(words))) if words[i].isalpha()), None)
    if suffix is not None:
        words.pop(suffix)
    return path.rpartition("/")[0].casefold(), tuple(words)


def _family(source, mesh, words, identity):
    folder, stem = identity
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
    parts = (set(name_tokens(folder)) | set(stem)) - mesh - _GENERIC
    if not any(word.isalpha() and len(word) > 1 and word in parts for word in words):
        return None
    if words[-1].isalpha() and len(words[-1]) == 1:
        words = words[:-1]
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
    slot = name_tokens(entry["package_material"])
    names, numbers = _slot_identity(slot)
    exact = [(path, data, role) for path, data, role, tokens in eligible if _compatible(names, numbers, tokens)]
    if exact:
        return None, exact
    source = entry["source"]
    mesh = set(name_tokens(source)) - _GENERIC
    possible = [(family, items) for identity, items in atlases.items()
                if (family := _family(source, mesh, slot, identity))]
    if len(possible) != 1:
        return None, []
    family, items = possible[0]
    if (len(items) != 2 or items[0][2] == items[1][2]
            or items[0][1][12:20] != items[1][1][12:20]):  # DDS height and width
        return None, []
    return family, items


def _spatial(blob, entries, candidates, cancel):
    """Prefer exact slot matches. A shared atlas needs independent color and normal evidence."""
    defaults, details, groups = {}, {}, {}
    eligible = [(path, data, role, name_tokens(path)) for path, data, role, hint in candidates
                if (hint, role) in {("color", "diffuse"), ("normal", "normal_map")}]
    if not eligible:
        return {}
    atlases = {}
    for path, data, role, tokens in eligible:
        atlases.setdefault(_atlas_identity(path, tokens), []).append((path, data, role))
    remaining = 250_000
    for key, entry in entries.items():
        slot = entry.get("package_material")
        if not slot or entry.get("texture_pending") or slot == entry["source"]:
            continue
        check_cancelled(cancel)
        family, matches = _matches(entry, eligible, atlases)
        if not matches:
            continue
        # Charge tiny sections too, bounding retained coverage masks as well as triangle work.
        remaining -= max(256, entry["idx"]["length"] // 12)
        if remaining < 0:
            return {}
        mask = _coverage(blob, entry)
        if mask is None:
            continue
        selected = {}
        counts = Counter(role for _, _, role in matches)
        for path, data, role in matches:
            if counts[role] != 1:
                continue
            if path not in details:
                details[path] = _detail_map(data, role)
            detail = details[path]
            if detail is None:
                continue
            selected[role] = role + "::" + path + ".dds"
            if family is None and _concentrated(detail, mask):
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
    return defaults


def match(blob, entries, candidates, cancel):
    """Apply shader hints only to reversible suggestions, never to proven or manual bindings."""
    guesses = _spatial(blob, entries, candidates, cancel)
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
        selected = {role: value for role, value in selected.items()
                    if connected(entry.get("shader_mask"), role) is not False
                    and entry.get("shader_compiled", {}).get(role) is not False}
        if selected:
            result[key] = selected
    return result
