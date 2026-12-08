"""Shared WuWa texture filename association rules."""

import re


_COMPONENT_TEXTURE_RE = re.compile(
    r"^Components-(?P<components>\d+(?:-\d+)*)"
    r"\s+t=(?P<tag>.+?)\.(?:dds|png|jpe?g)$", re.I)
# WWMI Tools 1.9+ export names: ``c=<ordinals> f=<format> t=<hash> d=<dhash>``.
_TOOLS_TEXTURE_RE = re.compile(
    r"^(?:.*?(?<![a-z0-9_]))?c=(?P<components>\d+(?:-\d+)*)"
    r"\s+f=[a-z0-9_]+\s+t=[0-9a-f]{8}\s+d=[0-9a-f]{16}"
    r"(?:\s.*?)?\.(?:dds|png|jpe?g)$", re.I)


def texture_component_ordinals(filename: str) -> frozenset[int] | None:
    """Return component ordinals encoded by a WuWa texture filename.

    Accepts ``Components-N t=...`` and the WWMI Tools ``c=N f=... t=... d=...``
    names; both list component ordinals separated by ``-``.
    """
    basename = str(filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    match = (_COMPONENT_TEXTURE_RE.fullmatch(basename)
             or _TOOLS_TEXTURE_RE.fullmatch(basename))
    if not match:
        return None
    return frozenset(
        int(value) for value in match.group("components").split("-"))


__all__ = ["texture_component_ordinals"]
