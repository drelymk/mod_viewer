"""Evidence-based game, runtime and texture-API detection.

The viewer only needs a conservative profile for texture interpretation.  This
module deliberately looks at the already parsed section projection rather than
raw files: comments, filenames and folder names must not be able to identify a
game.  Runtime, game and texture API are separate axes because WWMI and
RabbitFX, for example, commonly appear together but describe different
layers.  Weights for all three axes come from the bundled game and format
profiles in ``core.games``, and so do the composite structural rules (format
``detection.rules``, see ``core.games.detection_rules``).  This module is the
one engine every game uses: it evaluates the declared conditions, and every
observation is structural.
"""

from collections import defaultdict
from dataclasses import dataclass
import re

from ..games.formats import format_profiles, has_emission_role, texture_namespaces
from ..ini.sections import line_source
from ..ini.texture_roles import _legacy_texture_evidence


@dataclass(frozen=True)
class GameEvidence:
    """One structural observation supporting a profile on one axis."""

    profile: str
    strength: int
    code: str
    source: dict | None = None


@dataclass(frozen=True)
class GameDetection:
    """Resolved mod-level identity used by the loader and texture pipeline."""

    game: str
    runtime: str
    texture_api: str
    confidence: str
    scores: dict[str, int]
    evidence: tuple[GameEvidence, ...] = ()

    def to_metadata(self):
        """Return the deliberately small JSON-safe public representation."""
        return {
            "id": self.game,
            "runtime": self.runtime,
            "texture_api": self.texture_api,
            "confidence": self.confidence,
        }


_RESOURCE_ROLE_RE = re.compile(
    r"^resource[\\/]([^\\/]+)[\\/]"
    r"(diffuse|normalmap|lightmap|materialmap|glowmap)\b", re.I)
_RESOURCE_ASSIGN_RE = re.compile(
    r"^resource[\\/]([^\\/]+)[\\/]"
    r"(diffuse|normalmap|lightmap|materialmap|glowmap)\b\s*=", re.I)
_COMMAND_TEXTURE_RE = re.compile(r"settextures", re.I)
_SET_TEXTURES_RUN_RE = re.compile(
    r"^run\s*=\s*commandlist[\\/]([^\\/]+)[\\/]settextures\b", re.I)
_VB_RE = re.compile(r"^vb(\d+)\s*=\s*(?:ref\s+)?(\S+)", re.I)
_DIRECT_TEXTURE_RE = re.compile(r"^ps-t\d+\s*=\s*(?:ref\s+)?(\S+)", re.I)


def _is_marker_structural(section, text, patterns):
    """Ignore asset filenames when looking for a format's runtime markers."""
    if re.match(r"filename\s*=", text, re.I):
        return False
    return any(pattern.search(text) or pattern.search(str(section))
               for pattern in patterns)


def _source(section, line):
    source = line_source(line)
    if source:
        return source
    return {"section": section, "line": str(line).strip()}


def _iter_lines(sections):
    for section, lines in (sections or {}).items():
        for line in lines:
            text = str(line).strip()
            if not text or text.startswith((";", "#")):
                continue
            yield section, line, text


def _add(evidence, profile, strength, code, section, line):
    evidence.append(GameEvidence(
        profile=profile, strength=strength, code=code,
        source=_source(section, line)))


def _observe(axes, code, section, line):
    """Weight one structural observation on every axis a profile declares it.

    The game axis reads game profiles; the runtime and texture-API axes read
    format profiles.  Per-axis evidence order follows the call order.
    """
    from ..games.registry import game_profiles
    game, runtime, texture_api = axes
    for profile in game_profiles():
        strength = profile.detection.get(code)
        if strength:
            _add(game, profile.id, strength, code, section, line)
    for fmt in format_profiles():
        strength = fmt.runtime_evidence.get(code)
        if strength:
            _add(runtime, fmt.id, strength, code, section, line)
        strength = fmt.texture_api_evidence.get(code)
        if strength:
            _add(texture_api, fmt.id, strength, code, section, line)


def _section_is(section, token):
    return token in str(section).lower()


def _binding_is_blend(section, value, sections):
    """Whether a vertex binding structurally names a blend resource."""
    value_low = value.lower()
    if "blend" in value_low:
        return True
    target = value_low
    if target == "ref":
        return False
    for name in sections:
        if str(name).lower() == target:
            # Once the binding target resolves, its resource name is the
            # authoritative signal. Do not let a parent `...Blend` override
            # turn an explicitly resolved Texcoord resource into a blend.
            return "blend" in str(name).lower()
    return "blend" in str(section).lower()


def _command_texture_namespace(section):
    """Return the known namespace embedded in a SetTextures section name."""
    lower = str(section).lower()
    if not lower.startswith("commandlist") or not _COMMAND_TEXTURE_RE.search(lower):
        return None
    for namespace in (ns.name.casefold() for ns in texture_namespaces()):
        if namespace in lower:
            return namespace
    return None


def _resource_namespace(value, pattern=_RESOURCE_ROLE_RE):
    match = pattern.match(str(value))
    if not match:
        return None
    namespace, role = match.groups()
    namespace = namespace.lower()
    # Only a namespace whose format declares an emission role owns GlowMap.
    if role.lower() == "glowmap" and not has_emission_role(namespace):
        return None
    return namespace


def _legacy_direct_texture_item(items, sections):
    """Return one validated classic direct texture binding, if present."""
    section_lookup = {
        str(name).casefold(): name for name in (sections or {})
    }
    for section, line, text in items:
        match = _DIRECT_TEXTURE_RE.match(text)
        if not match:
            continue
        if _legacy_texture_evidence(
                match.group(1), sections, section_lookup):
            return section, line
    return None


def _namespace_texture_item(items, namespace):
    """Return one real texture/API observation through ``namespace``, if present."""
    for section, line, text in items:
        if _command_texture_namespace(section) == namespace:
            return section, line, text
        run_match = _SET_TEXTURES_RUN_RE.match(text)
        if run_match and run_match.group(1).lower() == namespace:
            return section, line, text
        if (_resource_namespace(section) == namespace
                or _resource_namespace(text, _RESOURCE_ASSIGN_RE) == namespace):
            return section, line, text
        direct_match = _DIRECT_TEXTURE_RE.match(text)
        if direct_match and _resource_namespace(direct_match.group(1)) == namespace:
            return section, line, text
    return None


def _line_item(scan, condition):
    pattern = condition.param("pattern")
    return next((item for item in scan.items if pattern.search(item[2])), None)


def _blend_binding_item(scan, condition):
    slot = str(condition.param("slot"))
    found = None
    for section, line, text in scan.items:
        match = _VB_RE.match(text)
        if (match and match.group(1) == slot
                and _binding_is_blend(section, match.group(2), scan.sections)):
            found = (section, line, text)
    return found


def _section_token_item(scan, condition):
    token = condition.param("token")
    return next((item for item in scan.items if _section_is(item[0], token)), None)


def _legacy_direct_texture_condition(scan, _condition):
    item = _legacy_direct_texture_item(scan.items, scan.sections)
    return (*item, None) if item else None


# Condition kind -> evaluator returning the matching (section, line, text) or None.
# Keys equal ``core.games.detection_rules.CONDITION_KINDS``.
CONDITION_EVALUATORS = {
    "line": _line_item,
    "blend_binding": _blend_binding_item,
    "section_token": _section_token_item,
    "namespace_texture": lambda scan, condition: _namespace_texture_item(
        scan.items, condition.param("namespace")),
    "legacy_direct_texture": _legacy_direct_texture_condition,
    "runtime_marker": lambda scan, condition: scan.marker_items.get(
        condition.param("format")),
}


@dataclass
class _Scan:
    """One INI's statements and the observations shared by every rule."""

    sections: dict
    items: list
    marker_items: dict
    cache: dict

    def match(self, condition):
        if condition not in self.cache:
            self.cache[condition] = CONDITION_EVALUATORS[condition.kind](
                self, condition)
        return self.cache[condition]


def _apply_rules(axes, scan):
    """Evaluate every format's composite rules in format order."""
    for fmt in format_profiles():
        for rule in fmt.detection_rules:
            if any(scan.match(condition) for condition in rule.unless):
                continue
            found = {}
            for name, condition in rule.require:
                found[name] = scan.match(condition)
                if not found[name]:
                    break
            else:
                for name, condition in rule.optional:
                    found[name] = scan.match(condition)
                for code, at in rule.emit:
                    if found[at]:
                        section, line, _text = found[at]
                        _observe(axes, code, section, line)


def collect_game_evidence(sections, resources=None):
    """Collect ``(game, runtime, texture_api)`` evidence lists.

    Evidence codes are intentionally coarse and are later de-duplicated by
    code during resolution.  A mod with dozens of ``Resource\\GIMI`` lines
    therefore does not overpower one genuinely strong runtime marker.
    """
    del resources  # reserved for future structural resource metadata
    game, runtime, texture_api = [], [], []
    axes = (game, runtime, texture_api)
    items = list(_iter_lines(sections))

    # Each format's runtime markers are the strongest available runtime signal.
    # Formats are visited in format order, and the first structural line wins,
    # else the first section whose name matches.  Filenames never count.
    marker_items = {}
    for fmt in format_profiles():
        if not fmt.runtime_markers:
            continue
        item = next(
            (item for item in items
             if _is_marker_structural(item[0], item[2], fmt.runtime_markers)), None)
        if item is None:
            for section, lines in (sections or {}).items():
                if any(pattern.search(str(section)) for pattern in fmt.runtime_markers):
                    line = next(iter(lines), section)
                    item = (section, line, str(line))
                    break
        if item:
            marker_items[fmt.id] = item
            section, line, _text = item
            _observe(axes, f"{fmt.id}_runtime_marker", section, line)

    # Composite rules (format ``detection.rules``) combine structure that no
    # single line proves, such as a draw route with its blend binding.
    _apply_rules(axes, _Scan(sections or {}, items, marker_items, {}))

    # SetTextures sections are useful API evidence.  A command-list API is
    # stronger than a bare Resource namespace, but still does not use a
    # filename or folder name as a game signal.
    for section, lines in (sections or {}).items():
        namespace = _command_texture_namespace(section)
        if not namespace:
            continue
        line = next(iter(lines), section)
        _observe(axes, f"{namespace}_settextures", section, line)

    # Real mods normally invoke the command list from an override body rather
    # than exposing a section named CommandList\...\SetTextures.  Inspect the
    # parsed statement itself so detection does not depend on synthetic
    # section names.
    for section, line, text in items:
        match = _SET_TEXTURES_RUN_RE.match(text)
        if not match:
            continue
        namespace = match.group(1).lower()
        _observe(axes, f"{namespace}_settextures", section, line)

    # Texture role resource namespaces identify a binding API, but are weak
    # game evidence by design.  In particular, RabbitFX alone never forces
    # WuWa and a GIMI resource line alone never forces Genshin.
    seen_resource_namespaces = set()
    for section, line, _text in items:
        namespace = _resource_namespace(section)
        if namespace is None:
            namespace = _resource_namespace(_text, _RESOURCE_ASSIGN_RE)
            code = f"{namespace}_resource_assignment" if namespace else None
        else:
            code = f"{namespace}_resource_namespace"
        if not namespace:
            continue
        if namespace in seen_resource_namespaces:
            continue
        seen_resource_namespaces.add(namespace)
        _observe(axes, code, section, line)

    direct_item = next(
        (item for item in items if _DIRECT_TEXTURE_RE.match(item[2])), None)
    if direct_item:
        direct_match = _DIRECT_TEXTURE_RE.match(direct_item[2])
        direct_value = direct_match.group(1) if direct_match else ""
        namespace = _resource_namespace(direct_value)
        if namespace:
            _observe(axes, f"{namespace}_direct_binding",
                     direct_item[0], direct_item[1])
    if direct_item and not texture_api:
        _observe(axes, "direct_ps_texture_binding",
                 direct_item[0], direct_item[1])

    return game, runtime, texture_api


def _scores(evidence):
    """Score each profile, counting each evidence code at most once."""
    best = {}
    for item in evidence:
        key = (item.profile, item.code)
        best[key] = max(best.get(key, 0), int(item.strength))
    scores = defaultdict(int)
    for (profile, _code), strength in best.items():
        scores[profile] += strength
    return dict(scores)


def _resolve_axis(evidence, unknown, *, minimum, lead_required):
    scores = _scores(evidence)
    if not scores:
        return unknown
    ordered = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    winner, score = ordered[0]
    runner_score = ordered[1][1] if len(ordered) > 1 else 0
    if score < minimum or score - runner_score < lead_required:
        return unknown
    return winner


def resolve_game_detection(game_evidence=(), runtime_evidence=(),
                            texture_api_evidence=()):
    """Resolve aggregate evidence into one conservative ``GameDetection``."""
    game_scores = _scores(game_evidence)
    ordered = sorted(game_scores.items(), key=lambda item: (-item[1], item[0]))
    if not ordered:
        game = "unknown"
        confidence = "low"
    else:
        winner, score = ordered[0]
        runner_score = ordered[1][1] if len(ordered) > 1 else 0
        lead = score - runner_score
        if score < 20 or lead < 10:
            game = "unknown"
            confidence = "low"
        elif score >= 70 and lead >= 25:
            game = winner
            confidence = "high"
        elif score >= 30 and lead >= 15:
            game = winner
            confidence = "medium"
        else:
            game = winner
            confidence = "low"

    runtime = _resolve_axis(runtime_evidence, "unknown", minimum=25,
                            lead_required=10)
    texture_api = _resolve_axis(texture_api_evidence, "unknown", minimum=15,
                                 lead_required=5)
    return GameDetection(
        game=game,
        runtime=runtime,
        texture_api=texture_api,
        confidence=confidence,
        scores=game_scores,
        evidence=tuple(game_evidence) + tuple(runtime_evidence)
        + tuple(texture_api_evidence),
    )


def detect_game(sections, resources=None):
    """Convenience wrapper for direct callers and small fixtures."""
    game, runtime, texture_api = collect_game_evidence(sections, resources)
    return resolve_game_detection(game, runtime, texture_api)
