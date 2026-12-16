"""Explicit game-specific layout and material conventions."""

from core.games.registry import ASSET_CAPTURE_FAMILIES
from . import gimi, wwmi, zzz

FAMILIES = {family.id: family for family in (gimi.FAMILY, wwmi.FAMILY, zzz.FAMILY)}
if set(FAMILIES) != ASSET_CAPTURE_FAMILIES:
    raise RuntimeError("Capture family registry and core ASSET_CAPTURE_FAMILIES disagree")


def capture_family(family_id):
    """Return the registered CaptureFamily for ``family_id``; None stays None; unknown ids raise ValueError."""
    if family_id is None:
        return None
    try:
        return FAMILIES[family_id]
    except KeyError:
        raise ValueError(f"Unknown capture family: {family_id!r}") from None
