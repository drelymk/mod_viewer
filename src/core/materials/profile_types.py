"""Profile values independent of game selection."""

from dataclasses import dataclass

from .kind import MATERIAL_KINDS


_SOURCES = frozenset(("normal_data", "light_map", "material_map"))
_CHANNELS = frozenset("rgba")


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

    def to_metadata(self):
        result = {
            "id": self.id,
            "game": self.game,
            "texture_api": self.texture_api,
            "material_kind": self.material_kind,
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
