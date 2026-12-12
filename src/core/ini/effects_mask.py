"""The ``ps-t69`` effects mask of an external post-pass library.

GIMI's TexFx library documents ``ps-t69`` as its effects-mask slot: a texture bound there before the
library's command list runs lets the red channel carry transparency (0 draws solid, 255 discards, any
other value blends with opacity ``1 - red / 255``). The library body is outside every parsed INI, so the
slot number only discovers the mask; it is trusted for one draw only when the mod itself shows the
consumer:

- a file-backed resource is bound to the slot, and
- a command list defined in no parsed INI was called after that bind on every path to the draw: either
  from the draw's own branch or an enclosing one, or from branches whose conditions together cover the
  draw's (sibling ``if``/``else if`` arms each calling it). A later write to the slot starts the proof
  over for the paths it can run on.

The draw issued by such a call proves it by construction. Any other shape leaves the mask unresolved and
the part draws solid. Only the red channel is modelled; the green, blue and alpha effects are not.
"""

from .dnf import DNF_TRUE, dnf_and
from .texture_roles import _condition_difference, _condition_group_is_consistent

EFFECTS_MASK_SLOT = 69

_EXTERNAL_PREFIXES = ("commandlist", "customshader")


def is_external_library_call(target):
    """Whether an unparsed ``run =`` target is a user command list, not a 3DMigoto built-in."""
    return str(target or "").casefold().startswith(_EXTERNAL_PREFIXES)


def call_dominates(calls, phase, scope):
    """Whether an external call recorded as ``(phase, branch scope, ...)`` encloses a draw's branch."""
    return any(call_phase == phase and call_scope is not None
               and scope[:len(call_scope)] == call_scope
               for call_phase, call_scope, _conditions in calls)


def path_conditions(combined):
    """A branch stack's combined DNF, untracked variables kept; ``[]`` is unconditional, ``None`` impossible."""
    if not combined:
        return None
    return [] if any(not group for group in combined) else combined


def call_conditions(combined, guarded, traceable):
    """The conditions an external call ran under, in the parser's DNF form.

    ``[]`` is unconditional. ``None`` means no proof: a guard the parser cannot fully trace, impossible
    conditions, or guards that collapsed to "always true" (a growth cap) instead of staying unconditional.
    """
    conditions = path_conditions(combined)
    if not traceable or (guarded and conditions == []):
        return None
    return conditions


def calls_after_write(calls, write_conditions):
    """Calls still proven after a slot write that runs under ``write_conditions``.

    The write replaces the mask on its own paths, so a call survives only where it ran and the write did
    not. Branch-scope proof never survives a write.
    """
    kept = []
    for phase, _scope, conditions in calls:
        if conditions is None:
            continue
        remaining = _condition_difference(conditions, write_conditions)
        # A real write is never "always false", so an unconditional result is the DNF growth cap
        # failing open, not a proof that the call ran on every path.
        if remaining:
            kept.append((phase, None, remaining))
    return kept


def _possible_in_domains(group, domains):
    """Whether a conjunction survives the variables' known finite cycle domains."""
    equal = set()
    excluded = {}
    for clause in group:
        key = clause["var"].casefold()
        if clause["negate"]:
            excluded.setdefault(key, set()).add(str(clause["value"]))
        else:
            equal.add(key)
    for key, values in excluded.items():
        # Domains are this INI's own variables; a namespaced name may be another INI's same-named one.
        domain = domains.get(key)
        if domain and key not in equal and {str(value) for value in domain} <= values:
            return False
    return True


def calls_cover(calls, phase, conditions, domains=None):
    """Whether calls' conditions together cover every path (``conditions``) on which a draw runs.

    ``domains`` maps lower-case variable names to their complete cycle values: a path that needs a value
    outside that domain cannot run, so it needs no call.
    """
    if conditions is None:
        return False
    domains = domains or {}
    remaining = conditions
    for call_phase, _scope, call in calls:
        if call_phase != phase or call is None:
            continue
        remaining = _condition_difference(remaining, call)
        if remaining:
            remaining = [group for group in remaining if _possible_in_domains(group, domains)] or None
        if remaining is None:
            return True
    return False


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
