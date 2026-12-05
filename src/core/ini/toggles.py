"""Discovery of `[Key...]` cycle toggles and `[Constants]` variable defaults."""

import re

from .sections import canonical_var_names, line_source


def _format_key_combo(combo):
    """Turn 'no_ctrl no_Shift no_alt l' into a short display like 'L'."""
    mods, main = [], None
    for tok in combo.split():
        tl = tok.lower()
        if tl.startswith("no_"):
            continue
        if tl in ("ctrl", "shift", "alt"):
            mods.append(tl.capitalize())
        else:
            main = tok
    if main is None:
        return combo
    key_part = main.upper() if len(main) == 1 else main
    return "+".join(mods + [key_part])


# A Key line that runs commands: a helper call, an assignment or a conditional.
_COMMAND_LINE_RE = re.compile(r"(?:run\s*=|\$\w+\s*=|if\s)", re.I)


def extract_toggle_keys(sections, var_prefix=None, source=None,
                        canonical_vars=None):
    """Return {group: {name, key, key_display, vars, source}} for cycle-type
    [Key...] sections, where `vars` is {variable: [cycle values]}.

    A single Key section can drive several variables at once (3DMigoto advances
    them all on one keypress), so entries are keyed by section rather than by
    variable and `vars` may hold more than one. When multiple ini files share a
    folder (AllInOne mods), the same section/variable name can appear in more
    than one file — var_prefix keeps keys unique, while `source` (e.g. the ini
    filename) tags each entry so the UI can group same-named keys into per-ini
    sub-sections instead of lengthening every display name."""
    keys = {}
    canon = (canonical_vars if canonical_vars is not None
             else canonical_var_names(sections))
    command_keys = {}
    for name, lines in sections.items():
        if not name.lower().startswith("key"):
            continue
        key_combo, back_combo, ktype, cvars = None, None, None, {}
        src = None
        commands = False
        for line in lines:
            if src is None:
                src = line_source(line)
            if _COMMAND_LINE_RE.match(line.split(";", 1)[0].strip()):
                commands = True
            if "=" not in line:
                continue
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip()
            kl = k.lower()
            if kl == "key":
                key_combo = v
            elif kl == "back":
                back_combo = v
            elif kl == "type":
                ktype = v.lower()
            elif k.startswith("$"):
                var = k[1:].strip()
                var = canon.get(var.lower(), var)
                values = [p.strip() for p in v.split(",") if p.strip()]
                if var and values:
                    cvars[f"{var_prefix}{var}" if var_prefix else var] = values
        if commands and ktype in (None, "activate"):
            command_keys[name] = (key_combo, back_combo, src)
        if ktype == "cycle" and cvars:
            label = name[3:] if name[:3].lower() == "key" else name
            keys[f"{var_prefix}{name}" if var_prefix else name] = {
                "name": label,
                "key": key_combo or "",
                "back": back_combo or "",
                "key_display": _format_key_combo(key_combo) if key_combo else "",
                "vars": cvars,
                "source": source,
                "ini_path": (src or {}).get("ini_path"),
                "section": name,
            }
    if command_keys:
        _add_command_cycles(keys, sections, command_keys, canon, var_prefix, source)
    return keys


def _add_command_cycles(keys, sections, command_keys, canon, var_prefix, source):
    """Add keys whose cycle is carried by commands instead of `type = cycle`.

    The result is read-only: the cycle lives in command lists, so the Toggle
    editor cannot rewrite it and Record has no `$var = a,b` line to replace.
    """
    from .menu import resolve_key_cycles  # menu analysis is only needed here

    for name, cycles in resolve_key_cycles(sections, command_keys).items():
        key_combo, back_combo, src = command_keys[name]
        cvars = {}
        for var, values in cycles:
            var = canon.get(var.lower(), var)
            cvars[f"{var_prefix}{var}" if var_prefix else var] = values
        label = name[3:] if name[:3].lower() == "key" else name
        keys[f"{var_prefix}{name}" if var_prefix else name] = {
            "name": label,
            "key": key_combo or "",
            "back": back_combo or "",
            "key_display": _format_key_combo(key_combo) if key_combo else "",
            "vars": cvars,
            "source": source,
            "ini_path": (src or {}).get("ini_path"),
            "section": name,
            "readonly": True,
        }


def extract_toggle_var_names(sections, var_prefix=None, toggle_keys=None,
                             canonical_vars=None):
    """Flat set of every variable driven by a cycle-type [Key...] section."""
    toggle_keys = (toggle_keys if toggle_keys is not None else
                   extract_toggle_keys(sections, var_prefix=var_prefix,
                                       canonical_vars=canonical_vars))
    return {var
            for info in toggle_keys.values()
            for var in info["vars"]}


_DEFAULT_VAR_RE = re.compile(r'^(?:global\s+)?(?:persist\s+)?\$(\w+)\s*=\s*([^,]+)$', re.I)


def extract_variable_defaults(sections, var_prefix=None, canonical_vars=None,
                              zero_initialized=()):
    """Return {variable: default_value} from `global [persist] $var = value` lines
    (comma-separated cycle-list assignments inside Key sections don't match).
    var_prefix namespaces keys so same-named vars from different ini files don't collide.

    ``zero_initialized`` names rule-derived variables: without a [Constants]
    value they start at 3DMigoto's 0 instead of their first later assignment."""
    defaults = {}
    canon = (canonical_vars if canonical_vars is not None
             else canonical_var_names(sections))
    zero_keys = {str(var).casefold() for var in zero_initialized}
    # Constants initialize the model independently of where the section appears.
    # Keep the legacy assignment fallback only for variables without a default.
    ordered = sorted(sections.items(), key=lambda item: item[0].casefold() != "constants")
    for section, lines in ordered:
        constants = section.casefold() == "constants"
        for line in lines:
            m = _DEFAULT_VAR_RE.match(line.strip())
            if m:
                var = canon.get(m.group(1).lower(), m.group(1))
                var_key = f"{var_prefix}{var}" if var_prefix else var
                if var.casefold() in zero_keys and not constants:
                    defaults.setdefault(var_key, "0")
                if var_key not in defaults:
                    defaults[var_key] = m.group(2).strip()
    return defaults
