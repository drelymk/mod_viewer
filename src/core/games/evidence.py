"""Structural evidence codes that format and game profiles may weight.

These are structural observations made from parsed INI sections (command
lists, resource bindings, draw routing).  They are never filenames or folder
names.  The full vocabulary is ``evidence_codes()`` in ``core.games.formats``:
the fixed codes below plus the codes each format's texture namespace, runtime
markers and composite detection rules (``detection.rules``) generate.
"""


# Produced by the engine's generic direct texture binding fallback.
FIXED_EVIDENCE_CODES = frozenset({"direct_ps_texture_binding"})

# Suffixes appended to a texture namespace's casefolded name, e.g. ``gimi_settextures``.
NAMESPACE_EVIDENCE_SUFFIXES = ("settextures", "resource_namespace", "resource_assignment", "direct_binding")
