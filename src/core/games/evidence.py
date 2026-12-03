"""Vocabulary of structural evidence codes that game profiles may weight.

These are structural observations made from parsed INI sections (command
lists, resource bindings, draw routing).  They are never filenames or folder
names.  A profile may weight any of these codes; codes that no profile scores
still feed the runtime and texture-API axes.
"""


GAME_EVIDENCE_CODES = frozenset({
    "wwmi_runtime_marker", "srmi_runtime_marker",
    "zzz_draw_type_vb2_blend", "zzmi_vb2_blend_binding", "zzz_draw_type_checktextureoverride",
    "gimi_position_blend_texcoord", "gimi_classic_direct_textures",
    "rabbitfx_settextures", "gimi_settextures", "zzmi_settextures", "wwmi_settextures",
    "rabbitfx_resource_namespace", "gimi_resource_namespace", "zzmi_resource_namespace", "wwmi_resource_namespace",
    "rabbitfx_resource_assignment", "gimi_resource_assignment", "zzmi_resource_assignment", "wwmi_resource_assignment",
    "rabbitfx_direct_binding", "gimi_direct_binding", "zzmi_direct_binding",
    "direct_ps_texture_binding",
})
