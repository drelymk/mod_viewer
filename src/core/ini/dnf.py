"""Conditions in DNF ("disjunctive normal form") — the READ-path view of an
`if` expression: good for answering "is this mesh visible right now?".

A condition is a list of OR'd alternatives, each alternative a list of AND'd
{var, value, negate} clauses. Two sentinel values matter:
    DNF_TRUE  = [[]]  -> one alternative with no constraints (always visible)
    DNF_FALSE = []    -> no satisfiable alternative (never visible)
`[]` doubles as "no tracked constraint" once untracked vars are filtered out,
which is why normalize_dnf() collapses an always-true result back to [].

core/ini/condition.py is the complementary WRITE-path view: a syntax tree
that renders back to the original text.
"""

import re
from decimal import Decimal, InvalidOperation
import operator

from .toggles import extract_toggle_keys

_VAR_TOKEN = r'(?:\\[^\\\s()&|!=<>]+(?:\\[^\\\s()&|!=<>]+)+|\w+)'
_CLAUSE_RE = re.compile(rf'\$({_VAR_TOKEN})\s*(==|!=)\s*(-?[\w.]+)')
_ORDER_RE = re.compile(rf'\$({_VAR_TOKEN})\s*(<=|>=|<|>)\s*([-+\w.]+)')
_ORDER_OPERATORS = {"<": operator.lt, "<=": operator.le,
                    ">": operator.gt, ">=": operator.ge}
_ASSIGN_BOOL_RE = re.compile(rf'^\$({_VAR_TOKEN})\s*=\s*(.+)$')
_WRITE_RE = re.compile(
    r"^(?:(?:pre|post)\s+)?(?:(?:global(?:\s+persist)?|local)\s+)?"
    r"\$([\w\\]+)\s*(\+=|-=|\*=|/=|%=|=(?!=))", re.I)
_CONSTANT_DEFAULT_RE = re.compile(
    r"global\s+(?:persist\s+)?\$(\w+)\s*=\s*(.+)", re.I)
_STRUCT_RE = re.compile(r'(\(|\)|&&|\|\||!(?!=))')

DNF_TRUE:  list = [[]]
DNF_FALSE: list = []

# Cap DNF growth: AND-ing/negating deeply nested ||-expressions can blow up
# combinatorially. Past this many alternatives the condition is treated as
# unconstrained (always visible), which fails open rather than hiding meshes.
_MAX_DNF_GROUPS = 128


class _BoolAliases(dict):
    """Boolean aliases and finite numeric cycle domains from the same INI."""

    def __init__(self, domains):
        super().__init__()
        self.domains = domains
        self.unsupported = set()


def _numeric_value(value):
    try:
        number = Decimal(value)
        return number if number.is_finite() else None
    except InvalidOperation:
        return None


def _without_prefix(name, var_prefix):
    name = str(name)
    prefix = str(var_prefix or "")
    if prefix and name.casefold().startswith(prefix.casefold()):
        return name[len(prefix):]
    return name


def _cycle_domains(sections, toggle_keys, menu, var_prefix):
    values = {}
    cycle_sections = {}
    for info in toggle_keys.values():
        section = str(info.get("section", "")).casefold()
        for name, cycle in info["vars"].items():
            name = _without_prefix(name, var_prefix)
            domain = values.setdefault(name.casefold(), [])
            domain.extend(value for value in cycle if value not in domain)
            cycle_sections.setdefault(name.casefold(), set()).add(section)

    for info in menu.values():
        name = _without_prefix(info["var"], var_prefix)
        domain = values.setdefault(name.casefold(), [])
        domain.extend(value for value in info["values"] if value not in domain)
        section = str(info.get("section", "")).casefold()
        cycle_sections.setdefault(name.casefold(), set()).add(section)
        # Arrow menus use a separate command list for each direction.
        button = re.fullmatch(r"(commandlistbutton\d+)(?:left|right)",
                              section)
        if button:
            cycle_sections[name.casefold()].update(
                (button[1] + "left", button[1] + "right"))

    for section, lines in sections.items():
        if str(section).casefold() != "constants":
            continue
        for line in lines:
            match = _CONSTANT_DEFAULT_RE.fullmatch(str(line).strip())
            if match and match[1].casefold() in values:
                name = match[1].casefold()
                domain = values[name]
                value = match[2].strip()
                if value not in domain:
                    domain.append(value)

    # A helper that counts down to zero then wraps is closed over 0..N.
    # Require the entire cycle and still reject any other writer below.
    for section, lines in sections.items():
        if not section.casefold().startswith("commandlist") or len(lines) != 5:
            continue
        match = re.fullmatch(
            r"if \$(\w+) > 0\n\$\1 = \$\1 - 1\nelse\n\$\1 = (\d+)\nendif",
            "\n".join(str(line).strip().casefold() for line in lines))
        if match and match[1] in values and len(match[2]) <= 4:
            domain = values[match[1]]
            if len(domain) == int(match[2]) + 1 and set(domain) == {str(i) for i in range(len(domain))}:
                cycle_sections[match[1]].add(section.casefold())

    # A discovered cycle is a complete domain only while its known cycle
    # sections (and one Constants default) are the variable's only writers.
    # Other writes make ordered comparisons fail open; their values are not
    # inferred here.
    unknown_writes = set()
    for section, lines in sections.items():
        section_key = str(section).casefold()
        for raw in lines:
            line = str(raw).split(";", 1)[0].strip()
            match = _WRITE_RE.match(line)
            if not match:
                continue
            name, assignment = match.groups()
            name = name.rsplit("\\", 1)[-1].casefold()
            if name not in values:
                continue
            if section_key in cycle_sections.get(name, ()) and assignment == "=":
                continue
            if (section_key == "constants" and assignment == "="
                    and _CONSTANT_DEFAULT_RE.fullmatch(line)):
                continue
            unknown_writes.add(name)

    return {name: domain for name, domain in values.items()
            if name not in unknown_writes
            and 0 < len(domain) <= _MAX_DNF_GROUPS
            and all(_numeric_value(value) is not None for value in domain)}


def _ordered_comparison(match, alias_map, unknown=DNF_TRUE):
    name, op, threshold = match.groups()
    domain = getattr(alias_map, "domains", {}).get(name.casefold())
    number = _numeric_value(threshold)
    if not domain or number is None:
        return unknown
    selected = [value for value in domain
                if _ORDER_OPERATORS[op](_numeric_value(value), number)]
    if selected:
        return [[{"var": name, "value": value, "negate": False}]
                for value in selected]
    # Empty draw DNF means untracked/visible downstream. Keep an explicit
    # contradiction so an impossible numeric comparison stays invisible.
    return [[{"var": name, "value": domain[0], "negate": False},
             {"var": name, "value": domain[0], "negate": True}]]


def ordered_conditions_supported(content, alias_map):
    """Require a known finite domain for every numeric comparison in a guard.

    Draw discovery can ignore unknown runtime guards. State-rule replay cannot
    safely do that, because it would turn a conditional write into a real one.
    """
    domains = getattr(alias_map, "domains", {})
    unsupported = getattr(alias_map, "unsupported", set())
    for token in _STRUCT_RE.split(content):
        atom = token.strip()
        if not atom:
            continue
        if "<" in atom or ">" in atom:
            match = _ORDER_RE.fullmatch(atom)
            if (not match or match[1].casefold() in unsupported
                    or not domains.get(match[1].casefold())
                    or _numeric_value(match[3]) is None):
                return False
            continue
        clause = _CLAUSE_RE.fullmatch(atom)
        if clause:
            if clause[1].casefold() in unsupported:
                return False
            continue
        bare = atom
        while bare.startswith("!"):
            bare = bare[1:].strip()
        alias = re.fullmatch(rf"\$({_VAR_TOKEN})", bare)
        if alias and alias[1].casefold() in unsupported:
            return False
    return True


def guard_fully_traceable(content, alias_map):
    """Whether every atom of an ``if`` guard becomes real DNF clauses.

    ``parse_condition_dnf`` turns anything it cannot trace (``DRAW_TYPE``, runtime
    expressions) into "always true", which suits draw discovery but would let a
    guarded library call look unconditional. Proofs that a call ran use this to
    refuse such guards.
    """
    if not ordered_conditions_supported(content, alias_map):
        return False
    for token in _STRUCT_RE.split(content):
        atom = token.strip()
        if not atom or atom in ("(", ")", "&&", "||", "!"):
            continue
        bare = atom.lstrip("!").strip()
        if (_CLAUSE_RE.fullmatch(bare) or _ORDER_RE.fullmatch(bare)
                or re.fullmatch(rf"\$({_VAR_TOKEN})", bare)):
            continue
        return False
    return True


def _clause_key(c):
    """Hashable clause identity; equal exactly when the clause dicts are."""
    return c["var"], c["value"], c["negate"]


def dnf_or(a, b):
    out = list(a)
    keys = {tuple(map(_clause_key, g)) for g in out}
    for g in b:
        key = tuple(map(_clause_key, g))
        if key not in keys:
            keys.add(key)
            out.append(g)
    return out if len(out) <= _MAX_DNF_GROUPS else DNF_TRUE


def _simplify_group(group):
    """Drop `$v != x` clauses made redundant by a `$v == y` clause on the same
    variable. An elif chain accumulates the negation of every earlier branch, so
    `$v != 0 AND $v != 1 AND $v == 2` is common -- and `$v == 2` alone says it.

    Deliberately conservative: contradictions (`$v == 1 AND $v != 1`, or two
    different `==` values) are left intact rather than collapsed to an empty
    group, because an empty group is DNF_TRUE ("always visible") and would flip
    an impossible condition into an unconditional one."""
    eq: dict = {}
    for c in group:
        if not c["negate"]:
            eq.setdefault(c["var"], set()).add(c["value"])
    redundant = {v: vals.pop() for v, vals in eq.items() if len(vals) == 1}
    if not redundant:
        return group
    return [c for c in group
            if not (c["negate"] and redundant.get(c["var"], c["value"]) != c["value"])]


def _absorbed_product(a, b):
    """Try exact absorption (X or X Y = X) before losing a wide guard."""
    # Repeated guards can reach the cap before matching arms meet, depending
    # on their order. Detect containment before expanding the product.
    left_keys = {frozenset(map(_clause_key, group)) for group in a}
    right_keys = {frozenset(map(_clause_key, group)) for group in b}
    if len(a) <= _MAX_DNF_GROUPS and left_keys <= right_keys:
        return a
    if len(b) <= _MAX_DNF_GROUPS and right_keys <= left_keys:
        return b
    terms = {}
    for left in a:
        for right in b:
            group = _simplify_group(left + [c for c in right if c not in left])
            key = frozenset(map(_clause_key, group))
            if any(other <= key for other in terms):
                continue
            for other in [other for other in terms if key < other]:
                del terms[other]
            if len(terms) >= _MAX_DNF_GROUPS:
                return DNF_TRUE
            terms[key] = group
    return list(terms.values())


def dnf_and(a, b):
    if len(a) * len(b) > _MAX_DNF_GROUPS:
        return _absorbed_product(a, b)
    # Hashable clause keys replace list membership on dicts; the merged
    # groups, their order and the simplification are unchanged.
    keys_b = [list(map(_clause_key, gb)) for gb in b]
    out: list = []
    seen = set()
    for ga in a:
        keys_a = set(map(_clause_key, ga))
        for gb, kb in zip(b, keys_b):
            merged = list(ga)
            present = set(keys_a)
            for c, key in zip(gb, kb):
                if key not in present:
                    present.add(key)
                    merged.append(c)
            merged = _simplify_group(merged)
            key = tuple(map(_clause_key, merged))
            if key not in seen:
                seen.add(key)
                out.append(merged)
    return out


def _dnf_not_extend(negated, groups):
    """Continue ``dnf_not``'s fold: ``dnf_not(a + groups)`` equals
    ``_dnf_not_extend(dnf_not(a), groups)``."""
    result = negated
    for group in groups:
        neg_group = [[{"var": c["var"], "value": c["value"], "negate": not c["negate"]}]
                     for c in group]
        result = dnf_and(result, neg_group)
    return result


def dnf_not(dnf):
    """NOT of a DNF, via De Morgan: NOT(g1 OR g2) == NOT(g1) AND NOT(g2),
    and NOT(c1 AND c2) == (NOT c1) OR (NOT c2)."""
    return _dnf_not_extend(DNF_TRUE, dnf)


def open_branch(branch, proven=None):
    """Start an ``if`` frame whose later branches negate earlier ones.

    ``proven`` is the guard's under-approximation (``parse_branch_dnf``); later
    branches negate it so an untraceable guard never makes them impossible.
    """
    return {"cur": branch, "seen": branch if proven is None else proven,
            "not_seen": None}


def next_branch(frame, branch=None, proven=None):
    """Advance ``frame`` to an ``elif branch`` (or ``else`` without one).

    The negation of the earlier branches is kept and extended, so an elif
    chain costs one negation per branch instead of re-negating every earlier
    branch. The result equals ``dnf_and(dnf_not(seen), branch)`` exactly, where
    ``seen`` ORs every earlier branch's ``proven`` DNF (default: the branch).
    """
    not_seen = frame["not_seen"]
    if not_seen is None:
        not_seen = frame["not_seen"] = dnf_not(frame["seen"])
    if branch is None:
        frame["cur"] = not_seen
        return
    frame["cur"] = dnf_and(not_seen, branch)
    seen = frame["seen"]
    merged = dnf_or(seen, branch if proven is None else proven)
    frame["not_seen"] = (dnf_not(merged) if merged is DNF_TRUE else
                         _dnf_not_extend(not_seen, merged[len(seen):]))
    frame["seen"] = merged


def _unknown(upper):
    """An untraceable atom: true in the draw over-approximation, false in the proven under-approximation."""
    return DNF_TRUE if upper else DNF_FALSE


def _atom_to_dnf(atom, alias_map, upper=True):
    """Convert a single comparison / bare-boolean token into DNF. Anything that
    can't be traced to a real variable (numeric literals, DRAW_TYPE, unsupported
    operators without a known finite domain) becomes DNF_TRUE so it never
    hides a mesh; with ``upper`` false it becomes DNF_FALSE instead (proven)."""
    atom = atom.strip()
    if not atom:
        return _unknown(upper)
    negate_atom = False
    while atom.startswith("!"):
        negate_atom = not negate_atom
        atom = atom[1:].strip()
    unknown = _unknown(upper != negate_atom)

    m = _CLAUSE_RE.fullmatch(atom)
    if m:
        v, op, val = m.group(1), m.group(2), m.group(3)
        dnf = [[{"var": v, "value": val, "negate": op == "!="}]]
    elif (ordered := _ORDER_RE.fullmatch(atom)):
        dnf = _ordered_comparison(ordered, alias_map, unknown)
    else:
        m = re.fullmatch(rf'\$({_VAR_TOKEN})', atom)
        if m:
            # Alias-map values are already DNF. A non-alias bare variable is
            # an ordinary 3DMigoto truthiness test (`if $hat` means non-zero),
            # not an untracked runtime expression. normalize_dnf() will still
            # discard it later when the variable is not a viewer control.
            name = m.group(1)
            dnf = alias_map.get(name)
            if dnf is None:
                dnf = [[{"var": name, "value": "0", "negate": True}]]
        else:
            dnf = unknown
    return dnf_not(dnf) if negate_atom else dnf


def parse_condition_dnf(content, alias_map):
    """Parse an `if <expr>` expression into DNF, honouring &&, || and
    parentheses. Previously every comparison found anywhere in the expression
    was blindly AND'd together, so `$x == 0 || $x == 2` became the impossible
    `$x == 0 && $x == 2` and its mesh could never be shown."""
    return _parse_condition(content, alias_map, True)


def parse_branch_dnf(content, alias_map):
    """Return ``(branch, proven)`` DNFs for an ``if``/``elif`` guard.

    ``branch`` over-approximates the guard (untraceable atoms are true, see
    ``parse_condition_dnf``); ``proven`` under-approximates it (untraceable
    atoms are false). Later branches must negate ``proven``: negating the
    over-approximation of a runtime check such as ``@ps-t3`` yields an empty
    DNF that swallows every nested toggle clause of the ``else`` branch.
    """
    branch = parse_condition_dnf(content, alias_map)
    if guard_fully_traceable(content, alias_map):
        return branch, branch
    return branch, _parse_condition(content, alias_map, False)


def _parse_condition(content, alias_map, upper):
    tokens = [t.strip() for t in _STRUCT_RE.split(content) if t and t.strip()]
    pos = 0

    def parse_or(upper):
        nonlocal pos
        node = parse_and(upper)
        while pos < len(tokens) and tokens[pos] == "||":
            pos += 1
            node = dnf_or(node, parse_and(upper))
        return node

    def parse_and(upper):
        nonlocal pos
        node = parse_atom(upper)
        while pos < len(tokens) and tokens[pos] == "&&":
            pos += 1
            node = dnf_and(node, parse_atom(upper))
        return node

    def parse_atom(upper):
        nonlocal pos
        if pos >= len(tokens):
            return _unknown(upper)
        tok = tokens[pos]
        if tok == "!":
            pos += 1
            return dnf_not(parse_atom(not upper))
        if tok == "(":
            pos += 1
            node = parse_or(upper)
            if pos < len(tokens) and tokens[pos] == ")":
                pos += 1
            return node
        if tok in (")", "&&", "||"):
            pos += 1
            return _unknown(upper)
        pos += 1
        return _atom_to_dnf(tok, alias_map, upper)

    try:
        return parse_or(upper)
    except RecursionError:
        return _unknown(upper)


def normalize_dnf(dnf, toggle_vars, var_prefix=None, qualified_vars=None):
    """Drop clauses on untracked variables (they're assumed satisfied, matching
    long-standing behaviour), then apply var_prefix. An alternative left with no
    clauses is unconditionally true, which makes the whole condition true -> [].

    Matching is case-insensitive and rewrites each clause to the tracked
    spelling: 3DMigoto doesn't care whether a draw is gated on `$hair` or
    `$Hair`, but a mod that spells it one way in [Constants] and the other in
    the draw would otherwise leave the mesh untracked, hence always visible.
    """
    tracked = {str(v).casefold(): v for v in toggle_vars}
    qualified = {
        str(key).casefold(): value
        for key, value in (qualified_vars or {}).items()
    }
    # A scan may normalize the same DNF more than once. Keep resolved provider
    # identities valid on subsequent passes without applying the consumer's
    # prefix to them.
    qualified.update({
        str(value).casefold(): value
        for value in (qualified_vars or {}).values()
    })
    out: list = []
    for group in dnf:
        kept = []
        for clause in group:
            key = str(clause["var"]).casefold()
            if key in tracked:
                variable = tracked[key]
                if var_prefix:
                    variable = f"{var_prefix}{variable}"
            elif key in qualified:
                variable = qualified[key]
            else:
                continue
            kept.append({"var": variable, "value": clause["value"],
                         "negate": clause["negate"]})
        if not kept:
            return []
        if kept not in out:
            out.append(kept)
    return out


def build_bool_alias_map(sections, *, toggle_keys=None, menu=None, var_prefix=None):
    """Resolve WWMI-style boolean aliases such as
    `$draw_component_4_heels_flat = ($swapvar_heels == 1)` into a map of
    alias_var -> DNF, so a later bare `if $draw_component_4_heels_flat` can
    be traced back to the real toggle var. The RHS is parsed as a full
    boolean expression (not just AND'd clauses) so an ||-alias like
    `($swapvar_arm == 0) || ($swapvar_arm == 2)` doesn't collapse to the
    impossible `== 0 && == 2`. Two passes let an alias reference an earlier one."""
    toggle_keys = (toggle_keys if toggle_keys is not None
                   else extract_toggle_keys(sections))
    if menu is None:
        from .menu import extract_menu_toggles
        menu = extract_menu_toggles(sections)
    alias_map = _BoolAliases(_cycle_domains(sections, toggle_keys, menu, var_prefix))
    raw_defs: dict = {}
    for lines in sections.values():
        for raw in lines:
            line = raw.split(";")[0].strip()
            m = _ASSIGN_BOOL_RE.match(line)
            if not m:
                continue
            alias, rhs = m.group(1), m.group(2).strip()
            # Only boolean expressions are aliases; `$swapvar = 0` is a value init.
            if not any(op in rhs for op in ("==", "!=", "<", ">")):
                continue
            if alias not in raw_defs:
                raw_defs[alias] = rhs

    for alias, rhs in raw_defs.items():
        if not ordered_conditions_supported(rhs, alias_map):
            alias_map.unsupported.add(alias.casefold())
    changed = True
    while changed:
        changed = False
        for alias, rhs in raw_defs.items():
            if (alias.casefold() not in alias_map.unsupported
                    and not ordered_conditions_supported(rhs, alias_map)):
                alias_map.unsupported.add(alias.casefold())
                changed = True

    for _ in range(2):
        for alias, rhs in raw_defs.items():
            if alias.casefold() in alias_map.unsupported:
                continue
            dnf = parse_condition_dnf(rhs, alias_map)
            if dnf and dnf != DNF_TRUE:
                alias_map[alias] = dnf
    return alias_map
