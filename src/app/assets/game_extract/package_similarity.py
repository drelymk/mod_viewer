"""Rank unbound Unreal textures without treating a shared asset prefix as a part match."""

from difflib import SequenceMatcher
import re

_GENERIC = {"mi", "m", "mat", "material", "instance", "t", "tex", "texture", "player", "default"}


def tokens(path):
    stem = path.rsplit("/", 1)[-1]
    return re.findall("[a-z]+|[0-9]+", re.sub("([a-z])([A-Z])", r"\1_\2", stem).casefold())


def _parts(words):
    return [word for word in words if word.isalpha() and word not in _GENERIC]


def _similarity(left, right):
    if left == right:
        return 40
    short, long = sorted((left, right), key=len)
    if len(short) < 4 or len(long) > 96:
        return 0
    if long.startswith(short):
        return 0
    if long.endswith(short) and len(long) <= 2 * len(short):
        return 35
    ratio = SequenceMatcher(None, short, long, autojunk=False).ratio()
    return round(40 * ratio) if ratio >= .8 else 0


def _name_score(slot, stem):
    if [w.lstrip("0") for w in slot if w.isdigit()] != [w.lstrip("0") for w in stem if w.isdigit()]:
        return 0
    left, right = _parts(slot), _parts(stem)
    # Only compare the residual part after accounting for shared identity tokens.
    shared = set(left) & set(right)
    if not shared or max(map(len, shared)) < 2:
        return 0
    if sorted(left) == sorted(right):
        return 60 if len(shared) >= 2 else 0
    prefix = 0
    for a, b in zip(left[:-1], right[:-1]):
        if a != b:
            break
        prefix += 1
    if not prefix or max(map(len, left[:prefix])) < 2:
        return 0
    if left[-1] == right[-1] and len(left) == len(right):
        return 0
    part = _similarity("".join(left[prefix:]), "".join(right[prefix:]))
    return 20 + part if part else 0


def is_pair(items):
    """One color and one normal with matching DDS height and width."""
    return (len(items) == 2 and items[0][2] != items[1][2]
            and items[0][1][12:20] == items[1][1][12:20])


def rank(slot, families):
    """Return unique leaders per role before sampling any DDS blocks."""
    words = tokens(slot)
    leaders = {}
    for (folder, stem), items in families.items():
        name = _name_score(words, stem)
        if not name:
            continue
        paired = is_pair(items)
        for path, data, role, hint in items:
            score = name + (10 if hint == "srgb" else 15) + (10 if paired else 0)
            leaders.setdefault(role, []).append((score, path, data, (folder, stem)))
    result = {}
    for role, options in leaders.items():
        options.sort(key=lambda item: -item[0])
        if len(options) == 1 or options[0][0] - options[1][0] >= 12:
            result[role] = options[0]
    return result
