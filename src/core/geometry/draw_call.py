"""Typed draw-call records shared by INI discovery and mesh construction.

The parser first captures an :class:`AuthoredDrawCall`, whose resources still
use INI names. Resource resolution then produces :class:`DrawCall`. The latter
retains a small mapping compatibility surface because ``build_draw_groups`` is
also used by low-level fixtures and external scripts, but its schema and render
identity are explicit: adding a field requires deciding whether it changes
rendered output instead of silently changing deduplication behavior.
"""

from collections.abc import Iterator, Mapping, MutableMapping
from dataclasses import dataclass, field, fields
from typing import ClassVar

from .identity import DrawOccurrence, GeometryMatch
from .vertex_attributes import VertexAttributeSource
from .skinning import SkinningSource


def _freeze(value, memo=None):
    """Return a deterministic, hashable projection of nested IR state.

    ``memo`` (one read-only pass over many draws) maps ``id`` of plain lists and
    dicts to ``(container, frozen)``; holding the container pins its id.
    """
    cacheable = memo is not None and type(value) in (list, dict)
    if cacheable and id(value) in memo:
        return memo[id(value)][1]
    if isinstance(value, Mapping):
        frozen = tuple(sorted((key, _freeze(item, memo))
                              for key, item in value.items()))
    elif isinstance(value, (list, tuple)):
        frozen = tuple(_freeze(item, memo) for item in value)
    else:
        return value
    if cacheable:
        memo[id(value)] = (value, frozen)
    return frozen


@dataclass(slots=True)
class AuthoredDrawCall:
    """One parsed ``drawindexed`` row before resource-name resolution."""

    count: int | None
    start: int
    base: int
    conditions: list = field(default_factory=list)
    # Binding guards distinguish streams without becoming visibility controls.
    binding_conditions: list = field(default_factory=list)
    animation_conditions: list = field(default_factory=list)
    animation_bindings: list = field(default_factory=list)
    source: dict | None = None
    occurrence: DrawOccurrence | tuple | None = None
    index_resource: str | None = None
    diffuse_variants: list = field(default_factory=list)
    diffuse_history: list = field(default_factory=list)
    # Mask-slot bindings effective at this draw, [{"resource", "conditions"}]; see core.ini.effects_mask.
    effects_mask: list = field(default_factory=list)
    # Missing slot = no authored state in this execution path; None = an
    # explicit `vbN = null`; a string = the resource bound at this draw.
    vertex_resources: dict[int, str | None] = field(default_factory=dict)
    auxiliary_maps: dict = field(default_factory=dict)
    texture_provenance: dict = field(default_factory=dict)
    geometry_match: GeometryMatch | None = None
    skinning_bone_offset: int = 0
    # Compute-resource bindings captured at the draw's execution point.  The
    # WWMI remapper uses cs-t35 for the per-vertex full VertexVG identities.
    skinning_remap_resources: dict[int, str | None] = field(default_factory=dict)
    slot_textures: list = field(default_factory=list)
    # None preserves implicit compatibility when execution is unknown; an empty
    # list means this draw precedes any supported check in an explicit scope.
    texture_checks: list | None = None
    # Constant opacity the enclosing CustomShader's blend state applies (core.ini.blend_state).
    mod_opacity: float | None = None
    output_pass: tuple[int, str] | None = None


@dataclass(frozen=True, slots=True)
class SlotTextureBinding:
    """Raw shader texture-slot evidence before semantic role resolution."""

    slot: int
    resource: str | None
    file: str | None = None
    texture_hashes: tuple[str, ...] = ()
    role_hint: str | None = None
    role_hint_source: str | None = None
    conditions: tuple = ()
    # ``ps-t[FilterName]`` bindings carry no slot number (``slot`` is -1): the
    # runtime picks the slot by ``(format name or None, dhash, confidence)``.
    filter: str | None = None
    filter_match: tuple = ()
    # Shared execution trace, write offset and draw boundary. Never render identity.
    replay: tuple = field(default=(), compare=False, repr=False)
    # Numeric and named writes share a single command execution order.
    order: int = field(default=0, compare=False, repr=False)

    def __post_init__(self):
        hashes = self.texture_hashes
        if isinstance(hashes, str):
            hashes = (hashes,)
        else:
            hashes = tuple(hashes or ())
        object.__setattr__(self, "texture_hashes", hashes)

    @property
    def texture_hash(self):
        """Compatibility view for callers that only handle one hash."""
        return self.texture_hashes[0] if len(self.texture_hashes) == 1 else None

    @property
    def dnf(self):
        return [[{"var": var, "value": value, "negate": negate}
                 for var, value, negate in group] for group in self.conditions]


@dataclass(slots=True)
class DrawCall(MutableMapping):
    """Resolved draw geometry, material state, visibility and provenance.

    Buffer fields are effective resolved state. ``None`` means that slot is
    unbound or unsupported, never "inherit from the group". Legacy dictionary
    fixtures receive inheritance only in :meth:`from_mapping`.
    """

    label: str = ""
    count: int | None = None
    start: int = 0
    base: int = 0
    conditions: list = field(default_factory=list)
    animation_conditions: list = field(default_factory=list)
    # Ordered geometry snapshots of one authored draw's frame bindings.
    animation_bindings: list = field(default_factory=list)
    sources: list = field(default_factory=list)
    # Authored provenance used to distinguish separate displayed rows, not
    # rendered output and therefore not part of render_identity().
    occurrence: DrawOccurrence | tuple | None = None

    # Authored full-buffer draw ownership; provenance only, never render state.
    auto_draw: dict | None = None
    ib_file: str | None = None
    index_size: int | None = None
    position_file: str | None = None
    texcoord_file: str | None = None
    position_stride: int | None = None
    # Source vertex ID of the position stream's first record. Texcoords keep
    # the unshifted ID: a stream-out window appends a frame's vertices after
    # the vertices of earlier draws in one shared vertex space.
    position_bias: int = 0
    texcoord_stride: int | None = None
    normal_source: VertexAttributeSource | None = None

    texture_default_file: str | None = None
    texture_variants: list = field(default_factory=list)
    texture_assignments: list = field(default_factory=list)
    texture_hashes: dict = field(default_factory=dict)
    normal_map_default_file: str | None = None
    normal_map_variants: list = field(default_factory=list)
    light_map_default_file: str | None = None
    light_map_variants: list = field(default_factory=list)
    material_map_default_file: str | None = None
    material_map_variants: list = field(default_factory=list)
    emission_map_default_file: str | None = None
    emission_map_variants: list = field(default_factory=list)
    opacity_map_default_file: str | None = None
    opacity_map_variants: list = field(default_factory=list)
    geometry_match: GeometryMatch | None = None
    slot_textures: list = field(default_factory=list)
    texture_checks: list | None = None
    asset_binding: object | None = None
    texture_provenance: dict = field(default_factory=dict)
    # Resolved explicit rules sharing a role with provisional slot assignments.
    semantic_texture_rules: dict = field(default_factory=dict)
    asset_texture_defaults: dict = field(default_factory=dict)
    asset_slot_evidence: list = field(default_factory=list)
    # The matched Asset component's authored blend/opacity (and see-through mask), or None.
    asset_opacity: dict | None = None
    # The mod's own constant opacity from its CustomShader blend state; it replaces the Asset's blend.
    mod_opacity: float | None = None
    # Experimental, non-render metadata.  This is resolved from the active
    # vertex-resource bindings but is intentionally excluded from geometry and
    # material identity.
    skinning_bone_offset: int = 0
    skinning_source: SkinningSource | None = None
    skinning_error: str | None = None
    skinning_resolution: dict = field(default_factory=dict)
    # Non-render provenance from the same-INI stock skeleton template adapter.
    skinning_merged_layout: tuple = ()

    _ALWAYS_PRESENT: ClassVar[frozenset[str]] = frozenset({
        "count", "start", "base", "conditions", "sources",
    })
    _TEXTURE_PREFIX: ClassVar[dict[str, str]] = {
        "diffuse": "texture",
        "normal_map": "normal_map",
        "light_map": "light_map",
        "material_map": "material_map",
        "emission_map": "emission_map",
        "opacity_map": "opacity_map",
    }
    _NON_RENDER_FIELDS: ClassVar[frozenset[str]] = frozenset({
        "label", "conditions", "animation_conditions", "sources",
        "occurrence", "geometry_match", "auto_draw",
        "slot_textures", "texture_checks", "asset_binding", "texture_provenance",
        "asset_slot_evidence", "texture_hashes", "semantic_texture_rules",
        "skinning_bone_offset",
        "skinning_source", "skinning_error", "skinning_resolution",
        "skinning_merged_layout",
    })
    _RENDER_IDENTITY_FIELDS: ClassVar[tuple[str, ...]] = (
        "count", "start", "base",
        "ib_file", "index_size",
        "position_file", "position_stride", "position_bias",
        "texcoord_file", "texcoord_stride",
        "normal_source",
        "animation_bindings",
        "texture_default_file", "texture_variants", "texture_assignments",
        "normal_map_default_file", "normal_map_variants",
        "light_map_default_file", "light_map_variants",
        "material_map_default_file", "material_map_variants",
        "emission_map_default_file", "emission_map_variants",
        "opacity_map_default_file", "opacity_map_variants",
        "asset_opacity", "mod_opacity",
        "asset_texture_defaults",
    )

    @classmethod
    def field_names(cls):
        return tuple(item.name for item in fields(cls))

    @classmethod
    def from_mapping(cls, value, group=None):
        if isinstance(value, cls):
            return value
        if not isinstance(value, Mapping):
            raise TypeError(
                f"draw call must be a mapping, got {type(value).__name__}")
        unknown = set(value) - set(cls.field_names())
        if unknown:
            names = ", ".join(sorted(unknown))
            raise TypeError(f"unsupported DrawCall field(s): {names}")
        values = dict(value)
        for name in ("ib_file", "index_size", "position_file",
                     "position_stride", "texcoord_file", "texcoord_stride",
                     "normal_source"):
            if name not in values and group is not None:
                values[name] = group.get(name)
        return cls(**values)

    def to_dict(self):
        """Return the legacy sparse mapping projection for external callers."""
        return {name: self[name] for name in self}

    def render_identity(self, memo=None):
        """Stable identity for geometry/material deduplication.

        Visibility alternatives, provenance and the generated label are
        deliberately excluded.  Every field below has been reviewed as state
        that can change the rendered result.  ``memo`` is an optional
        ``_freeze`` memo for one read-only pass over many draws.
        """
        classified = (set(self._RENDER_IDENTITY_FIELDS)
                      | set(self._NON_RENDER_FIELDS))
        schema = set(self.field_names())
        if classified != schema:
            missing = ", ".join(sorted(schema - classified)) or "none"
            stale = ", ".join(sorted(classified - schema)) or "none"
            raise TypeError(
                "DrawCall identity classification is incomplete "
                f"(unclassified: {missing}; stale: {stale})")
        values = {name: getattr(self, name) for name in self._RENDER_IDENTITY_FIELDS}
        values.update(self._resolved_texture_state())
        return _freeze(tuple(values[name] for name in self._RENDER_IDENTITY_FIELDS), memo)

    def _resolved_texture_state(self):
        """Texture fields reduced to the textures the viewer can resolve.

        The viewer applies the last satisfied variant, so an unconditional one
        replaces the default and every earlier variant. A lone unconditional
        diffuse variant is not published, leaving the default in force.
        """
        state = {}
        for role, prefix in self._TEXTURE_PREFIX.items():
            default, rules = f"{prefix}_default_file", self.texture_rules(role)
            if role == "diffuse" and not (len(rules) > 1 or (rules and rules[0].get("conditions"))):
                rules = []
            last = next((index for index in range(len(rules) - 1, -1, -1)
                         if not rules[index].get("conditions")), None)
            if last is None:
                continue
            state[default] = rules[last].get("file")
            state[f"{prefix}_variants"] = list(rules[last + 1:])
            if role == "diffuse":
                state["texture_assignments"] = []
        return state

    def set_texture_default(self, role, path):
        prefix = self._TEXTURE_PREFIX[role]
        setattr(self, f"{prefix}_default_file", path)

    def texture_default(self, role):
        prefix = self._TEXTURE_PREFIX[role]
        return getattr(self, f"{prefix}_default_file")

    def set_texture_variants(self, role, variants):
        prefix = self._TEXTURE_PREFIX[role]
        setattr(self, f"{prefix}_variants", variants)

    def texture_rules(self, role):
        if role == "diffuse" and self.texture_assignments:
            return self.texture_assignments
        prefix = self._TEXTURE_PREFIX[role]
        return getattr(self, f"{prefix}_variants")

    # MutableMapping compatibility for existing low-level consumers.
    def _present(self, key):
        value = getattr(self, key)
        if key == "texture_checks":
            return value is not None
        if key in self._ALWAYS_PRESENT:
            return True
        if isinstance(value, (list, dict)):
            return bool(value)
        return value is not None and value != ""

    def __getitem__(self, key):
        if key not in self.field_names() or not self._present(key):
            raise KeyError(key)
        return getattr(self, key)

    def __setitem__(self, key, value):
        if key not in self.field_names():
            raise KeyError(f"unsupported DrawCall field: {key}")
        setattr(self, key, value)

    def __delitem__(self, key):
        if key not in self.field_names():
            raise KeyError(key)
        if key in self._ALWAYS_PRESENT:
            raise KeyError(f"cannot delete required DrawCall field: {key}")
        if key in {"texture_variants", "texture_assignments",
                   "normal_map_variants", "light_map_variants",
                   "material_map_variants", "emission_map_variants",
                   "opacity_map_variants"}:
            setattr(self, key, [])
        elif key == "label":
            setattr(self, key, "")
        else:
            setattr(self, key, None)

    def __iter__(self) -> Iterator[str]:
        return (name for name in self.field_names() if self._present(name))

    def __len__(self):
        return sum(1 for _ in self)
