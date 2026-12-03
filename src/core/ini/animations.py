"""Public interface for baked, compute and WWMI sparse animation discovery."""

from .animation_clocks import (
    AnimationAnalysis, AnimationClock, compute_animation_control_vars,
    discover_animation_clocks, frame_condition,
)
from .animation_compute import discover_compute_animations
from .animation_sparse import discover_sparse_present_animations


__all__ = [
    "AnimationAnalysis", "AnimationClock", "discover_animation_clocks",
    "frame_condition", "discover_compute_animations",
    "discover_sparse_present_animations",
    "compute_animation_control_vars",
]
