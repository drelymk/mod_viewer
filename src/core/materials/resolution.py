"""Shared material selection and model-local profile registration."""

from .kind import detect_material_kind
from .profiles import material_identity, material_profile_for


def binding_kind_evidence(entry):
    """Return only classifications whose proof depends on texture bindings."""
    proof = entry.get("material_features") or {}
    if not proof.get("bindings"):
        return None
    evidence = entry.get("material_kind_evidence")
    if evidence is None and proof.get("portrait"):
        detection = detect_material_kind(entry)
        if detection.reliable:
            evidence = dict(kind=detection.kind, reliable=True, reason=detection.reason)
    return evidence if evidence and evidence.get("reliable") is True else None


def bindings_match(proof, entry):
    """An absent primary must stay absent. Other slots constrain only proofs that use them."""
    required = {"tex_key": None, "normal_map_key": None, "light_map_key": None, **proof["bindings"]}
    return all(entry.get(field) == key for field, key in required.items())


def invalidate_kind(entry):
    if not entry.get("material_kind_override"):
        entry.pop("material_kind_evidence", None)
        entry.update(material_kind="unknown", material_kind_reliable=False,
                     material_kind_reason="Material inputs changed.")


def apply_saved_binding(entry, option):
    """Select the fallback without destroying the proof needed to restore the source."""
    if entry.get("material_kind_override") or not (source := binding_kind_evidence(entry)):
        return
    selected = dict(tex_key=option["tex_key"], normal_map_key=option.get("normal_map"),
                    normal_data_key=option.get("normal_data"), light_map_key=option.get("light_map"),
                    material_map_key=option.get("material_map"), emission_map_key=option.get("emission_map"))
    if not bindings_match(entry["material_features"], selected):
        entry["material_source_kind"] = source
        invalidate_kind(entry)


def render_features(proof, profile):
    """Project source-verified slots once, keeping the original proof for diagnostics and Fill."""
    result = proof.copy()
    models = profile.surface_models
    if "portrait" not in models:
        result.pop("portrait", None)
    if surface := result.pop("surface", None):
        selected = {}
        for key, config in surface.items():
            if key == "packed":
                enabled = all(effect["kind"] in models for effect in config.get("effects", [config]))
            elif key == "highlights":
                enabled = config["kind"] in models
            else:
                enabled = ("matcap" if key.startswith("matcap") else key) in models
            if enabled:
                selected[key] = config
        if selected:
            result["surface"] = selected
    result.pop("renderTextures", None)
    if profile.native_bindings:
        source = proof.get("native_bindings", dict(profile.native_bindings))
        textures = proof.get("textures", {})
        result["renderTextures"] = {role: textures[source[role]] for role, _ in profile.native_bindings
                                    if role in source and source[role] in textures}
    return result


class MaterialResolver:
    """Resolve verified evidence once per kind and register immutable metadata."""

    def __init__(self):
        self._selected = {}
        self._registered = {}

    @property
    def profiles(self):
        return {key: profile.to_metadata() for key, profile in self._registered.items()}

    def register(self, profile):
        existing = self._registered.setdefault(profile.id, profile)
        if existing != profile:
            raise RuntimeError(f"Material profile ID collision: {profile.id}")
        return existing

    def profile(self, game, texture_api, kind, profile=None):
        game, texture_api = material_identity(game, texture_api)
        key = (game, texture_api, kind, profile)
        if key not in self._selected:
            self._selected[key] = self.register(profile or material_profile_for(game, texture_api, kind))
        return self._selected[key]

    def resolve(self, entry, game, texture_api=None, *, profile=None):
        detection = detect_material_kind(entry)
        kind = detection.kind if detection.reliable else "unknown"
        if profile is not None and kind != "unknown":
            raise ValueError("A format fallback cannot replace a verified material kind")
        profile = self.profile(game, texture_api, kind, profile)
        entry.update(material_kind=detection.kind, material_kind_reliable=detection.reliable,
                     material_kind_reason=detection.reason, material_profile_id=profile.id)
        if proof := entry.get("material_features"):
            entry["material_features"] = render_features(proof, profile)
        source = entry.get("material_source_kind")
        if not source and not entry.get("material_kind_override"):
            source = binding_kind_evidence(entry)
        if source and source.get("reliable") is True:
            entry["material_source_kind"] = source
            entry["material_source_profile_id"] = self.profile(game, texture_api, source["kind"]).id
            entry["material_base_profile_id"] = self.profile(game, texture_api, "unknown").id
            entry["material_fallback_kind"] = dict(kind="unknown", reliable=False, reason="Material inputs changed.")
        return profile
