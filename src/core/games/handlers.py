"""Named handlers: the proof and animation procedures a format profile may select.

Each handler is a structure-describing procedure implemented in ``core.ini``.
Format profiles list the handlers they use, and a mod runs only the handlers of
its detected formats.  The canonical order below is behavior: it is the order in
which the draw-group pipeline consults the palette proofs.
"""

# Canonical order is behavior: it is the order the draw-group pipeline consults proofs.
PALETTE_HANDLERS = (
    "compute_concat_palette",     # palettes concatenated by a proven compute kernel
    "binding_history_palette",    # native palette proven from a Blend pass's binding history
    "stock_skin_pass_palette",    # native palette proven from a stock vb1 skinning pass
    "merged_skeleton_program",    # stock merged-skeleton program (merge-status / proxy adapters)
    "native_component_skeleton",  # untouched per-component skeleton
)
ANIMATION_HANDLERS = ("sparse_present_animation",)
HANDLER_IDS = PALETTE_HANDLERS + ANIMATION_HANDLERS
