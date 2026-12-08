"""Draws issued by an external command list from arguments held in variables.

Some mods split a component into index ranges without writing ``drawindexed``:
they store ``(index count, first index, base vertex)`` in three variables of a
shared library's namespace (``$\\library\\name``) and call that library's entry
point, which draws from them. The library body is outside every parsed INI, so
the call is proven only by the shape of what the mod itself authored:

- the call target is defined in no parsed INI;
- exactly three variables of one explicitly qualified namespace were assigned
  integers on this execution path since the previous such call, and each still
  holds one known value;
- read in authored order they are a triangle-list range: a positive count and
  a first index that are multiples of three, and a non-negative base.

Anything else (more or fewer variables, several namespaces, unknown or
branch-dependent values, ranges that are not whole triangles) draws nothing and
stays unresolved. No library or variable is identified by name.
"""

import re

_QUALIFIED_WRITE = re.compile(
    r"^(?:local\s+|global\s+(?:persist\s+)?)?\$(\\[\w\\]+)\s*=(?!=)", re.I)
_ARGUMENTS = 3


def note_helper_assignment(pending, line):
    """Remember the authored order of qualified-variable writes."""
    match = _QUALIFIED_WRITE.match(line)
    if match:
        key = "$" + match.group(1).casefold()
        if key not in pending:
            pending.append(key)


def helper_draw_arguments(pending, values):
    """Return ``(consumed_keys, (count, start, base) | None)`` for one call.

    ``pending`` is the ordered qualified variables written since the previous
    call; ``values`` maps variables to the frozenset of values known on this
    path. The arguments are ``()`` when the writes do not have the shape of a
    draw (or the count is zero): nothing is drawn and nothing is unresolved.
    They are ``None`` for three same-namespace writes whose values cannot be
    proven a triangle-list range, which the caller must keep visible.
    """
    namespaces = {key.rpartition("\\")[0] for key in pending}
    if len(namespaces) != 1 or len(pending) != _ARGUMENTS:
        return list(pending), ()
    known = [values.get(key) for key in pending]
    if any(value is None or len(value) != 1 for value in known):
        return list(pending), None
    numbers = [next(iter(value)) for value in known]
    # Path values are numeric (floats); only whole numbers can be draw indices.
    if not all(isinstance(number, (int, float)) and not isinstance(number, bool)
               and float(number).is_integer() for number in numbers):
        return list(pending), None
    count, start, base = (int(number) for number in numbers)
    if count == 0:
        return list(pending), ()
    if count < 0 or count % 3 or start < 0 or start % 3 or base < 0:
        return list(pending), None
    return list(pending), (count, start, base)
