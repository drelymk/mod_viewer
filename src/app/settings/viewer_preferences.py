"""Validated, explicitly changed global viewer preferences."""

from . import config


PREFERENCES_KEY = "viewerPreferences"
LEGACY_AUTO_LOAD_KEY = "autoLoadWeightRig"
AUTO_LOAD_KEYS = ("autoLoadWeight", "autoLoadRig", "autoLoadAnimation")
BOOLEAN_KEYS = {
    "wireframe", "outlines", "bloom", "grid",
    "smoothShading", "navigationGizmo", "autoRestoreMissingAssetParts", "panelAutoHide",
    "ambientMotion", "environmentLight",
    LEGACY_AUTO_LOAD_KEY, *AUTO_LOAD_KEYS,
}
CHOICES = {
    "characterLook": ("classic", "inspection", "anime-studio", "environment-matched"),
    "language": ("en", "zh-CN", "ja", "ko", "es", "ru"),
    "environment": ("default", "studio", "indoor", "outdoor", "sunset", "night"),
    "textureMode": ("all", "diffuse-normal", "diffuse", "none"),
}
LIGHTING_LIMITS = {
    "ambientFill": 200, "cameraFill": 200, "warmth": 100, "shadowTint": 200,
    "diffuseWrap": 100, "highlightCompression": 200, "studioShading": 100, "selfShadow": 100,
    "shadowBrightness": 200, "shadowSoftness": 200, "lightCoverage": 200, "rimStrength": 200,
}
RANGES = {**{key: (0, limit) for key, limit in LIGHTING_LIMITS.items()},
          "keyLightIntensity": (0, 1.5),
          "glossy": (0, 100), "panelOpacity": (0, 100),
          "leftDockWidth": (270, 690), "rightDockWidth": (260, 640)}
INTEGER_KEYS = {*LIGHTING_LIMITS, "panelOpacity", "leftDockWidth", "rightDockWidth"}


def _validated_preferences(value):
    if not isinstance(value, dict):
        raise ValueError("Viewer preferences must be an object.")
    validated = {}
    for key, setting in value.items():
        if key == "glossy" and isinstance(setting, bool):
            setting = 50 if setting else 0
        if key in BOOLEAN_KEYS:
            valid = isinstance(setting, bool)
        elif key in CHOICES:
            valid = isinstance(setting, str) and setting in CHOICES[key]
        elif key in RANGES:
            low, high = RANGES[key]
            valid = (not isinstance(setting, bool)
                     and isinstance(setting, (int, float))
                     and low <= setting <= high)
            if valid and key in INTEGER_KEYS:
                valid = setting == int(setting)
        else:
            raise ValueError(f"Unknown viewer preference: {key}.")
        if not valid:
            raise ValueError(f"Invalid viewer preference: {key}.")
        validated[key] = setting
    if LEGACY_AUTO_LOAD_KEY in validated:
        legacy = validated.pop(LEGACY_AUTO_LOAD_KEY)
        for key in AUTO_LOAD_KEYS:
            validated.setdefault(key, legacy)
    return validated


def _stored_preferences(document):
    value = document.get(PREFERENCES_KEY, {})
    if isinstance(value, dict):
        # Retired controls may still be on disk. Keep incoming patches strict.
        value = {k: v for k, v in value.items() if k not in ("ambientOcclusion", "toonShading")}
    return _validated_preferences(value)


def load_preferences(config_file=None):
    """Load only explicit settings; reading defaults never creates config."""
    return _stored_preferences(config.read_config(config_file))


@config.transaction()
def save_preferences(changes, config_file=None):
    """Merge a validated patch without losing other config or tool settings."""
    changes = _validated_preferences(changes)
    value = config.read_config(config_file)
    preferences = _stored_preferences(value)
    preferences.update(changes)
    if changes:
        value[PREFERENCES_KEY] = preferences
        config.write_config(value, config_file)
    return preferences
