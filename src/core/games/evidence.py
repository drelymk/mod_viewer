"""Structural evidence codes that format and game profiles may weight.

These are structural observations made from parsed INI sections (command
lists, resource bindings, draw routing).  They are never filenames or folder
names.  The full vocabulary is ``evidence_codes()`` in ``core.games.formats``:
the fixed composite codes below plus the codes each format's texture namespace
and runtime markers generate.
"""


# Produced by the composite structural rules that stay in code (draw-type
# routing, classic Position/Blend/Texcoord routing, direct texture bindings).
FIXED_EVIDENCE_CODES = frozenset({
    "zzz_draw_type_vb2_blend", "zzmi_vb2_blend_binding", "zzz_draw_type_checktextureoverride",
    "gimi_position_blend_texcoord", "gimi_classic_direct_textures",
    "direct_ps_texture_binding",
})

# Suffixes appended to a texture namespace's casefolded name, e.g. ``gimi_settextures``.
NAMESPACE_EVIDENCE_SUFFIXES = ("settextures", "resource_namespace", "resource_assignment", "direct_binding")
