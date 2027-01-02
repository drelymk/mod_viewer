"""Profile values independent of game selection."""

from dataclasses import dataclass
import math
import re

from .kind import MATERIAL_KINDS


_SOURCES = frozenset(("normal_data", "light_map", "material_map"))
_CHANNELS = frozenset("rgba")
NATIVE_BINDING_ROLES = frozenset({
    "diffuse", "normal_map", "light_map", "face_sdf", "eye_mask", "eye_matcap",
    "iris_layer_1", "iris_layer_2", "iris_layer_3", "shell_height", "shell_mask",
    "crystal_matcap", "stockings_detail",
})
_IRIS_SHARED = {"eye_matcap_blend", "eye_mask_enabled", "eye_matcap_binary", "base_matcap_blend",
                "eye_radius", "eye_feather", "eye_intensity", "base_size", "base_intensity"}
_IRIS_LAYERS = {i: {f"layer_{i}_{field}" for field in
                    ("enabled", "blend", "ramp", "clock", "intensity", "scale", "depth")} for i in range(1, 4)}
NATIVE_PARAMETERS = frozenset({
    "face_sdf", "hair_map", "normal_strength", "normal_b_id", "light_map_ao",
    "shell", "crystal_light", "crystal_matcap", "crystal_refraction", "stockings", "shining",
}).union(_IRIS_SHARED, *_IRIS_LAYERS.values())


def validate_native_names(items, allowed):
    roles = [role for role, _ in items]
    names = [name for _, name in items]
    if (not set(roles) <= allowed or len(set(roles)) != len(roles)
            or len(set(names)) != len(names)
            or any(not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
                   for name in names)):
        raise ValueError("Invalid native material declarations")


@dataclass(frozen=True)
class ChannelRef:
    """One semantic channel in one role-aware packed texture."""

    source: str
    channel: str
    invert: bool = False

    def __post_init__(self):
        if self.source not in _SOURCES:
            raise ValueError(f"Unknown packed material source: {self.source}")
        if self.channel not in _CHANNELS:
            raise ValueError(f"Unknown packed material channel: {self.channel}")

    def to_metadata(self):
        return {
            "source": self.source,
            "channel": self.channel,
            "invert": self.invert,
        }


@dataclass(frozen=True)
class MaterialInterpretation:
    """Semantic packed-map channels understood by the frontend adapter."""

    id: str
    game: str
    texture_api: str
    material_kind: str = "unknown"
    surface_models: tuple[str, ...] = ()
    packed_model: str | None = None
    face_model: str | None = None
    eye_model: str | None = None
    normal_strength_model: str | None = None
    native_bindings: tuple[tuple[str, str], ...] = ()
    native_parameters: tuple[tuple[str, str], ...] = ()
    normal_xy: tuple[str, str] | None = None
    normal_source: str = "normal_map"
    # These are diagnostic-only views of packed normal data.  They are
    # deliberately separate from metalness/specular so the packed B/A
    # channels cannot become stock PBR inputs by accident.
    normal_data_b: ChannelRef | None = None
    normal_data_a: ChannelRef | None = None
    toon_specular_mask: ChannelRef | None = None
    metal_route: ChannelRef | None = None
    direct_specular_model: str | None = None
    shadow_mask: ChannelRef | None = None
    material_id: ChannelRef | None = None
    material_id_decoder: str | None = None
    roughness: ChannelRef | None = None
    metalness: ChannelRef | None = None
    specular: ChannelRef | None = None
    specular_area: ChannelRef | None = None
    # Genshin's R response remains deliberately bounded. The source channel
    # is classification data on some face materials, not a literal full-range
    # metalness map.
    metalness_scale: float = 1.0
    specular_scale: float = 1.0
    # An optional influence blend keeps a mask from replacing the stock
    # response outright. This is useful for Genshin's classification-like R
    # channel; ZZZ's authored specular mask remains a direct response.
    specular_influence: float | None = None
    hair_shadow_threshold: float | None = None
    body_specular_power: float = 1.0
    body_toon_specular_cutoff: float = 0.1
    body_specular_mask_cutoff: float = 0.5
    # Emission is only enabled by an explicit, game-owned colour binding.
    emission_source: str | None = None
    emission_strength: float = 1.0

    def __post_init__(self):
        allowed = {"portrait", "matcap", "masked_band", "hair", "relief", "metal", "shadow",
                   "stockings", "region_caps", "single", "regions", "strand", "hair_highlight", "luster", "coat"}
        if len(set(self.surface_models)) != len(self.surface_models) or set(self.surface_models) - allowed:
            raise ValueError("Unknown or duplicate surface_models")
        if "region_caps" in self.surface_models and {"metal", "shadow", "stockings"}.intersection(self.surface_models):
            raise ValueError("Region caps require their own packed material layout")
        if self.packed_model not in (None, "character_packed"):
            raise ValueError(f"Unknown packed model: {self.packed_model}")
        if self.face_model not in (None, "directional_sdf"):
            raise ValueError(f"Unknown face model: {self.face_model}")
        if self.eye_model not in (None, "layered_iris"):
            raise ValueError(f"Unknown eye model: {self.eye_model}")
        if self.normal_strength_model not in (None, "verified"):
            raise ValueError(f"Unknown normal strength model: {self.normal_strength_model}")
        if self.material_id_decoder not in (None, "five_region_scalar"):
            raise ValueError(f"Unknown material ID decoder: {self.material_id_decoder}")
        for name in ("metalness_scale", "specular_scale", "emission_strength", "body_specular_power"):
            value = getattr(self, name)
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and nonnegative")
        for name in ("specular_influence", "hair_shadow_threshold", "body_toon_specular_cutoff",
                     "body_specular_mask_cutoff"):
            value = getattr(self, name)
            if value is not None and (not math.isfinite(value) or not 0 <= value <= 1):
                raise ValueError(f"{name} must be between 0 and 1")
        validate_native_names(self.native_bindings, NATIVE_BINDING_ROLES)
        validate_native_names(self.native_parameters, NATIVE_PARAMETERS)
        if self.material_kind not in MATERIAL_KINDS:
            raise ValueError(
                f"Unknown material kind: {self.material_kind}")
        if self.normal_xy is not None:
            if (not isinstance(self.normal_xy, (tuple, list))
                    or len(self.normal_xy) != 2
                    or any(channel not in _CHANNELS
                           for channel in self.normal_xy)):
                raise ValueError(
                    "normal_xy must contain exactly two RGBA channels")
        if self.normal_source not in ("normal_map", "normal_data"):
            raise ValueError(f"Unknown normal source: {self.normal_source}")
        if self.direct_specular_model not in (None, "packed_body_specular"):
            raise ValueError(
                f"Unknown direct specular model: {self.direct_specular_model}")
        if self.emission_source not in (None, "emission_map_rgb", "diffuse_times_alpha"):
            raise ValueError(f"Unknown emission source: {self.emission_source}")

    def validate_native_composition(self):
        """Check dependencies after ordered material rules have been merged."""
        bindings, parameters = dict(self.native_bindings), dict(self.native_parameters)
        if bindings and "diffuse" not in bindings:
            raise ValueError("native_bindings requires diffuse")
        required = {
            "face_sdf": {"face_sdf"}, "hair_map": {"light_map"},
            "normal_strength": {"normal_map"}, "normal_b_id": {"normal_map"},
            "light_map_ao": {"light_map"}, "shell": {"shell_height", "shell_mask"},
            "stockings": {"stockings_detail"}, "crystal_matcap": {"crystal_matcap"},
        }
        for parameter, roles in required.items():
            if parameter in parameters and not roles <= bindings.keys():
                raise ValueError(f"native_parameters.{parameter} requires bindings {sorted(roles)}")
        if self.face_model:
            self._require_technique("directional_sdf", {"face_sdf"}, {"face_sdf"}, bindings, parameters)
        if self.normal_strength_model:
            if self.normal_source != "normal_map":
                raise ValueError("verified normal strength requires normal_source normal_map")
            self._require_technique("verified normal strength", {"normal_map"}, {"normal_strength"},
                                    bindings, parameters)
        if self.eye_model:
            # layered_iris supports both standard and verified embedded reflection.
            self._require_technique("layered_iris", {"diffuse", "eye_mask", "eye_matcap"}, _IRIS_SHARED,
                                    bindings, parameters)
            layers = {i for i in _IRIS_LAYERS if f"layer_{i}_enabled" in parameters}
            if not layers:
                raise ValueError("layered_iris requires at least one enabled layer declaration")
            for i, controls in _IRIS_LAYERS.items():
                role = f"iris_layer_{i}"
                if i in layers:
                    self._require_technique("layered_iris", {role}, controls, bindings, parameters)
                elif role in bindings or controls & parameters.keys():
                    raise ValueError(f"layered_iris {role} requires its enabled declaration")

    @staticmethod
    def _require_technique(model, roles, controls, bindings, parameters):
        missing = sorted([f"native_bindings.{key}" for key in roles - bindings.keys()]
                         + [f"native_parameters.{key}" for key in controls - parameters.keys()])
        if missing:
            raise ValueError(f"{model} requires {', '.join(missing)}")

    def to_metadata(self):
        result = {
            "id": self.id,
            "game": self.game,
            "texture_api": self.texture_api,
            "material_kind": self.material_kind,
            "packed_model": self.packed_model,
            "face_model": self.face_model,
            "eye_model": self.eye_model,
            "normal_strength_model": self.normal_strength_model,
            "normal_xy": list(self.normal_xy) if self.normal_xy else None,
            "normal_source": self.normal_source,
            "normal_data_b": (self.normal_data_b.to_metadata()
                              if self.normal_data_b else None),
            "normal_data_a": (self.normal_data_a.to_metadata()
                              if self.normal_data_a else None),
            "toon_specular_mask": (self.toon_specular_mask.to_metadata()
                                    if self.toon_specular_mask else None),
            "metal_route": (self.metal_route.to_metadata()
                             if self.metal_route else None),
            "direct_specular_model": self.direct_specular_model,
            "shadow_mask": (self.shadow_mask.to_metadata()
                            if self.shadow_mask else None),
            "material_id": (self.material_id.to_metadata()
                            if self.material_id else None),
            "material_id_decoder": self.material_id_decoder,
            "roughness": self.roughness.to_metadata() if self.roughness else None,
            "metalness": (self.metalness.to_metadata()
                          if self.metalness else None),
            "specular": (self.specular.to_metadata()
                          if self.specular else None),
            "specular_area": (self.specular_area.to_metadata()
                              if self.specular_area else None),
            "metalness_scale": self.metalness_scale,
            "specular_scale": self.specular_scale,
            "specular_influence": self.specular_influence,
            "hair_shadow_threshold": self.hair_shadow_threshold,
            "body_specular_power": self.body_specular_power,
            "body_toon_specular_cutoff": self.body_toon_specular_cutoff,
            "body_specular_mask_cutoff": self.body_specular_mask_cutoff,
            "emission_source": self.emission_source,
            "emission_strength": self.emission_strength,
        }
        return result
