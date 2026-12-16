"""Frame-dump capture family contract shared by the extractor pipeline."""

from dataclasses import dataclass
from typing import Callable, Optional


def default_pass_kind(roles):
    return "color" if roles else "unknown"


@dataclass(frozen=True)
class CaptureFamily:
    """One frame-dump classifier family; profiles name it by ``id`` (core ASSET_CAPTURE_FAMILIES)."""
    id: str
    # (textures, color_target, shader) -> (roles_by_slot, level)
    material_evidence: Callable
    # Classify passes that have no o0 color target (outline passes).
    roles_without_color_target: bool = False
    # (roles) -> "color" | "outline" | "unknown"
    pass_kind: Callable = default_pass_kind
    # (level) -> str | None, note attached to captured roles
    captured_role_note: Optional[Callable] = None
    # (texture, roles) -> dict | None, applied after auxiliary classification
    texture_override: Optional[Callable] = None
    # (sample) -> role | None, pixel fallback for packed channels
    packed_pixel_role: Optional[Callable] = None
    # evidence["game_profile"] value for packed candidates
    packed_pixel_profile: Optional[str] = None
    # role_note for a packed-channel LightMap
    packed_light_note: Optional[str] = None
    # (component, mesh) -> bool, keep decoded mesh for finish_components
    keep_decoded_mesh: Optional[Callable] = None
    # (inv, calls, components, decoded_meshes, context) -> None
    finish_components: Optional[Callable] = None
