"""A ``[CustomShader...]`` section's own blend state, reduced to a constant opacity.

3DMigoto applies a section's ``blend``/``alpha``/``blend_factor`` keys to the draws it issues
(``CustomShader::merge_blend_states`` and ``ParseBlendState`` in the XXMI sources):

* ``blend = OP SRC DST`` sets the colour equation of every render target; ``alpha =`` is separate, so
  the target's alpha never changes the colour result.
* ``blend_factor[i]`` defaults to 0.0 when a section sets any blend key but not that index.
* ``blend_state_merge = 1`` keeps the game's own state for every field the section leaves out, which the
  viewer cannot see, so a merging section proves nothing.

``ADD BLEND_FACTOR INV_BLEND_FACTOR`` is therefore ``src * f + dst * (1 - f)`` per colour channel: an
alpha blend of constant opacity ``f`` over what is already drawn, whatever the part's own alpha is.
Only that exact form (or its mirror) is decoded; every other equation is unresolved, never guessed.
"""

import re


_KEY = re.compile(r"([A-Za-z_][A-Za-z_0-9]*(?:\[\s*\d+\s*\])?)\s*=\s*(.*?)\s*$")
_INDEXED = re.compile(r"(blend|alpha|mask)\[\s*(\d+)\s*\]", re.I)
_FACTOR = re.compile(r"blend_factor\[\s*(\d+)\s*\]", re.I)
_BLEND_KEYS = {"blend", "alpha", "mask", "alpha_to_coverage", "sample_mask", "blend_state_merge"}
_TRUE = {"1", "true", "yes", "on"}


def _token(value):
    """An XXMI enum word without its optional ``D3D11_BLEND_OP_``/``D3D11_BLEND_`` prefix, upper-case."""
    word = value.strip().upper()
    for prefix in ("D3D11_BLEND_OP_", "D3D11_BLEND_"):
        if word.startswith(prefix):
            return word[len(prefix):]
    return word


def _float(value):
    try:
        number = float(value)
    except ValueError:
        return None
    return number if number == number and abs(number) != float("inf") else None


def _blend_settings(lines):
    """Read XXMI's global settings, target overrides and blend factors."""
    settings, targets, factors = {}, {}, {}
    for text in lines:
        match = _KEY.fullmatch(text.strip())
        if not match:
            continue
        key, value = re.sub(r"\s+", "", match.group(1).casefold()), match.group(2)
        factor = _FACTOR.fullmatch(key)
        indexed = _INDEXED.fullmatch(key)
        if factor:
            index = int(factor.group(1))
            if index < 4:
                factors[index] = value
        elif indexed:
            index = int(indexed.group(2))
            if index < 8:
                targets.setdefault(index, {})[indexed.group(1)] = value
        elif key in _BLEND_KEYS:
            settings[key] = value
    return settings, targets, factors


def _target_settings(settings, targets, index):
    """XXMI copies unindexed settings to every target, then applies indexed overrides."""
    target = {**settings, **targets.get(index, {})}
    # The unindexed 'disable' returns before XXMI reads the global alpha.
    if settings.get("blend", "").casefold() == "disable" and "alpha" not in targets.get(index, {}):
        target.pop("alpha", None)
    # ParseBlendRenderTarget assigns the default write mask on each indexed
    # visit, even when mask[index] is absent (XXMI IniHandler.cpp).
    if "mask" not in targets.get(index, {}):
        target.pop("mask", None)
    return target


def _equation(value):
    return tuple(_token(word) for word in value.split())


def custom_shader_blend(lines):
    """Return (declares_blend, constant target-0 opacity, color_noop).

    The viewer displays the primary color target. Other targets can override
    its defaults independently. A proven color/alpha destination pass changes
    no displayed pixels and is omitted from the viewer's color draws.
    """
    settings, targets, factors = _blend_settings(lines)
    if not settings and not targets and not factors:
        return False, None, False
    if settings.get("blend_state_merge", "").casefold() in _TRUE:
        return True, None, False
    effective = _target_settings(settings, targets, 0)
    noop = all(
        _equation(target.get("blend", "")) == ("ADD", "ZERO", "ONE")
        and _equation(target.get("alpha", "")) == ("ADD", "ZERO", "ONE")
        for target in (_target_settings(settings, targets, i) for i in range(8))
    )
    if settings.get("alpha_to_coverage", "").casefold() in _TRUE:
        return True, None, False
    if "mask" in effective:
        try:
            if int(effective["mask"], 16) & 0xF != 0xF:
                return True, None, noop
        except ValueError:
            return True, None, False
    equation = _equation(effective.get("blend", ""))
    if len(equation) != 3 or equation[0] != "ADD":
        return True, None, noop
    source, destination = equation[1:]
    if (source, destination) == ("BLEND_FACTOR", "INV_BLEND_FACTOR"):
        invert = False
    elif (source, destination) == ("INV_BLEND_FACTOR", "BLEND_FACTOR"):
        invert = True
    else:
        return True, None, noop

    channels = []
    for index in range(3):
        number = _float(factors[index]) if index in factors else 0.0
        if number is None:
            return True, None, False
        channels.append(min(1.0, max(0.0, number)))
    if channels[0] != channels[1] or channels[1] != channels[2]:
        return True, None, False
    opacity = 1.0 - channels[0] if invert else channels[0]
    return True, (opacity if opacity < 1.0 else None), False


def custom_shader_opacity(lines):
    """Return (declares_blend, constant target-0 opacity).

    ``declares_blend`` is False when the section sets no blend key, so it leaves the caller's state in
    force. ``opacity`` is the constant colour opacity in [0, 1) the section's blend equation applies to
    its draws, or None when the section blends in a way this cannot prove (including full opacity,
    which draws exactly like an unblended part).
    """
    declared, opacity, _ = custom_shader_blend(lines)
    return declared, opacity
