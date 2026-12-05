"""Named handlers: the proof and animation procedures a format profile may select.

Each handler is a structure-describing procedure implemented in ``core.ini``.
Format profiles list the handlers they use, and a mod runs only the handlers of
its detected formats.
"""

HANDLER_IDS = frozenset({
    "compute_concat_palette",     # palettes concatenated by a proven compute kernel
    "compute_pool_skin",          # vertex pool written only by the proven skinning kernel
    "compute_copy_skin",          # Blend of a stock cs-t1/cs-t2 dispatch whose UAV is copied back
    "binding_history_palette",    # native palette proven from a Blend pass's binding history
    "stock_skin_pass_palette",    # native palette proven from a stock vb1 skinning pass
    "merged_skeleton_program",    # stock merged-skeleton program (merge-status / proxy adapters)
    "native_component_skeleton",  # untouched per-component skeleton
    "sparse_present_animation",   # sparse present-state animation discovery
})
