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
_INDEXED = re.compile(r"(blend|alpha|mask)\[\s*\d+\s*\]", re.I)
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


def custom_shader_opacity(lines):
    """``(declares_blend, opacity)`` of one CustomShader section's command texts.

    ``declares_blend`` is False when the section sets no blend key, so it leaves the caller's state in
    force. ``opacity`` is the constant colour opacity in [0, 1) the section's blend equation applies to
    its draws, or None when the section blends in a way this cannot prove (including full opacity,
    which draws exactly like an unblended part).
    """
    settings = {}
    factors = {}
    for text in lines:
        match = _KEY.fullmatch(text.strip())
        if not match:
            continue
        key, value = match.group(1).casefold().replace(" ", ""), match.group(2)
        factor = _FACTOR.fullmatch(key)
        if factor:
            factors[int(factor.group(1))] = value
        elif key in _BLEND_KEYS or _INDEXED.fullmatch(key):
            settings[key] = value
    if not settings and not factors:
        return False, None
    if any(_INDEXED.fullmatch(key) for key in settings):
        # Per-target equations: the viewer cannot tell which target carries the colour.
        return True, None
    if (settings.get("blend_state_merge", "").casefold() in _TRUE
            or settings.get("alpha_to_coverage", "").casefold() in _TRUE):
        return True, None
    if "mask" in settings:
        try:
            if int(settings["mask"], 16) & 0xF != 0xF:
                return True, None
        except ValueError:
            return True, None
    equation = settings.get("blend", "").split()
    if len(equation) != 3 or "ADD" != _token(equation[0]):
        return True, None
    source, destination = _token(equation[1]), _token(equation[2])
    if (source, destination) == ("BLEND_FACTOR", "INV_BLEND_FACTOR"):
        invert = False
    elif (source, destination) == ("INV_BLEND_FACTOR", "BLEND_FACTOR"):
        invert = True
    else:
        return True, None
    channels = []
    for index in range(3):
        number = _float(factors[index]) if index in factors else 0.0
        if number is None:
            return True, None
        channels.append(min(1.0, max(0.0, number)))
    if channels[0] != channels[1] or channels[1] != channels[2]:
        return True, None
    opacity = 1.0 - channels[0] if invert else channels[0]
    return True, (opacity if opacity < 1.0 else None)
