"""The ``ps-t69`` effects mask of an external post-pass library.

GIMI's TexFx library documents ``ps-t69`` as its effects-mask slot: a texture bound there before the
library's command list runs lets the red channel carry transparency (0 draws solid, 255 discards, any
other value blends with opacity ``1 - red / 255``). The library body is outside every parsed INI, so the
slot number only discovers the mask; it is trusted for one draw only when the mod itself shows the
consumer:

- a file-backed resource is bound to the slot, and
- a command list defined in no parsed INI was called after that bind, from the draw's own branch or an
  enclosing one (so every path to the draw ran it). A later write to the slot starts the proof over.

The draw issued by such a call proves it by construction. Any other shape leaves the mask unresolved and
the part draws solid. Only the red channel is modelled; the green, blue and alpha effects are not.
"""

from .dnf import DNF_TRUE, dnf_and
from .texture_roles import _condition_difference, _condition_group_is_consistent

EFFECTS_MASK_SLOT = 69
EFFECTS_MASK_ROLE = "opacity_map"

_EXTERNAL_PREFIXES = ("commandlist", "customshader")


def is_external_library_call(target):
    """Whether an unparsed ``run =`` target is a user command list, not a 3DMigoto built-in."""
    return str(target or "").casefold().startswith(_EXTERNAL_PREFIXES)


def call_dominates(calls, phase, scope):
    """Whether an external call recorded as ``(phase, branch scope)`` ran on every path to a draw."""
    return any(call_phase == phase and scope[:len(call_scope)] == call_scope
               for call_phase, call_scope in calls)


def mask_bindings_at_draw(history, conditions):
    """The file-backed mask resources a draw can see, each with the exclusive conditions it applies under.

    ``history`` is the slot's authored writes (``{"resource": name or None, "conditions": DNF}``), oldest
    first. Walking back from the newest, each write owns the part of the draw's conditions the later
    writes did not cover, so a ``null`` rebinding removes its share and the alternatives never overlap.
    """
    result = []
    remaining = conditions
    for assignment in reversed(history):
        guard = assignment["conditions"]
        applicable = [group for group in dnf_and(remaining or DNF_TRUE, guard or DNF_TRUE)
                      if _condition_group_is_consistent(group)]
        if applicable and assignment["resource"] is not None:
            result.append({"resource": assignment["resource"],
                           "conditions": [] if any(not group for group in applicable) else applicable})
        remaining = _condition_difference(remaining, guard)
        if remaining is None:
            break
    result.reverse()
    return result
