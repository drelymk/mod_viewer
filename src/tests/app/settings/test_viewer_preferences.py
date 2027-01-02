"""Global viewer preference persistence, validation and config preservation."""

import json

import pytest

from app.settings import mod_folders, viewer_preferences


def test_viewer_preferences_explicit_lifecycle_preserves_other_config(tmp_path):
    filename = tmp_path / "config.json"
    assert viewer_preferences.load_preferences(filename) == {}
    assert viewer_preferences.save_preferences({}, filename) == {}
    assert not filename.exists()

    original = {
        "version": 1, "modFolders": [], "panelOpacity": 35, "language": "ja",
        "assetFolders": [{"name": "Library", "enabled": True}],
    }
    legacy = {**original, "viewerPreferences": {"ambientOcclusion": 0.5, "toonShading": True}}
    filename.write_text(json.dumps(legacy), encoding="utf-8")
    assert viewer_preferences.load_preferences(filename) == {}
    settings = {
        "environment": "sunset", "wireframe": True, "outlines": True,
        "ambientFill": 40, "cameraFill": 50, "warmth": 65, "shadowTint": 130,
        "diffuseWrap": 75, "studioShading": 0, "selfShadow": 25, "bloom": True, "glossy": 73,
        "shadowBrightness": 0, "shadowSoftness": 200, "lightCoverage": 150, "rimStrength": 50,
        "highlightCompression": 200, "grid": False, "smoothShading": False,
        "environmentLight": True,
        "textureMode": "diffuse", "keyLightIntensity": 0.75,
        "navigationGizmo": False, "autoRestoreMissingAssetParts": True,
        "panelAutoHide": True, "ambientMotion": True, "panelOpacity": 0, "language": "es",
        "autoLoadWeight": True, "autoLoadRig": False, "autoLoadAnimation": True,
        "leftDockWidth": 400, "rightDockWidth": 500,
    }
    for name, value in settings.items():
        viewer_preferences.save_preferences({name: value}, filename)
    assert viewer_preferences.load_preferences(filename) == settings
    assert json.loads(filename.read_text(encoding="utf-8")) == {
        **original, "viewerPreferences": settings,
    }

    defaults = {
        "environment": "default", "wireframe": False, "outlines": False,
        "ambientFill": 100, "cameraFill": 100, "warmth": 0, "shadowTint": 100,
        "diffuseWrap": 28, "studioShading": 65, "selfShadow": 62, "bloom": False, "glossy": 0,
        "shadowBrightness": 100, "shadowSoftness": 100, "lightCoverage": 100, "rimStrength": 100,
        "highlightCompression": 100, "grid": True, "smoothShading": True,
        "textureMode": "all", "keyLightIntensity": 1, "environmentLight": False,
        "navigationGizmo": True, "autoRestoreMissingAssetParts": False,
        "panelAutoHide": False, "ambientMotion": False, "panelOpacity": 58, "language": "en",
        "autoLoadWeight": False, "autoLoadRig": False, "autoLoadAnimation": False,
        "leftDockWidth": 338, "rightDockWidth": 316,
    }
    assert viewer_preferences.save_preferences(defaults, filename) == defaults
    root = tmp_path / "root"
    root.mkdir()
    mod_folders.add_folder("Library", str(root), filename)
    saved = json.loads(filename.read_text(encoding="utf-8"))
    assert saved["viewerPreferences"] == defaults
    assert saved["panelOpacity"] == 35
    assert saved["language"] == "ja"
    assert saved["assetFolders"] == original["assetFolders"]
    assert not filename.with_suffix(".json.tmp").exists()


@pytest.mark.parametrize("legacy,level", [(True, 50), (False, 0)])
def test_legacy_glossy_preferences_load_and_save_as_numeric_levels(tmp_path, legacy, level):
    filename = tmp_path / "config.json"
    value = {"version": 1, "modFolders": [],
             "viewerPreferences": {"glossy": legacy}}
    filename.write_text(json.dumps(value), encoding="utf-8")

    loaded = viewer_preferences.load_preferences(filename)
    assert loaded == {"glossy": level}
    assert type(loaded["glossy"]) is int
    viewer_preferences.save_preferences({"grid": False}, filename)
    saved = json.loads(filename.read_text(encoding="utf-8"))["viewerPreferences"]
    assert saved == {"glossy": level, "grid": False}
    assert type(saved["glossy"]) is int


def test_legacy_auto_load_weight_rig_migrates_to_split_preferences(tmp_path):
    filename = tmp_path / "config.json"
    value = {"version": 1, "modFolders": [], "viewerPreferences": {
        "autoLoadWeightRig": True, "autoLoadRig": False,
    }}
    filename.write_text(json.dumps(value), encoding="utf-8")
    assert viewer_preferences.load_preferences(filename) == {
        "autoLoadWeight": True, "autoLoadRig": False, "autoLoadAnimation": True,
    }

    assert viewer_preferences.save_preferences({"autoLoadAnimation": False}, filename) == {
        "autoLoadWeight": True, "autoLoadRig": False, "autoLoadAnimation": False,
    }
    saved = json.loads(filename.read_text(encoding="utf-8"))["viewerPreferences"]
    assert saved == {
        "autoLoadWeight": True, "autoLoadRig": False, "autoLoadAnimation": False,
    }

    fresh = tmp_path / "fresh.json"
    viewer_preferences.save_preferences({"autoLoadWeightRig": True}, fresh)
    assert json.loads(fresh.read_text(encoding="utf-8"))["viewerPreferences"] == {
        "autoLoadWeight": True, "autoLoadRig": True, "autoLoadAnimation": True,
    }


@pytest.mark.parametrize("changes", [
    {"panelOpacity": -1}, {"panelOpacity": True}, {"panelOpacity": "58"},
    {"language": "unknown"}, None, [], {"orientation": 90},
    {"wireframe": 1}, {"grid": "false"}, {"autoLoadWeightRig": 1}, {"autoLoadAnimation": "true"},
    {"environment": "unknown"}, {"textureMode": "unknown"}, {"ambientFill": True},
    {"keyLightIntensity": float("inf")}, {"glossy": float("nan")},
    {"environment": "studio", "bloom": "true"},
])
def test_invalid_preference_patch_never_partially_writes(tmp_path, changes):
    filename = tmp_path / "config.json"
    viewer_preferences.save_preferences({"environment": "indoor"}, filename)
    original = filename.read_bytes()
    with pytest.raises(ValueError):
        viewer_preferences.save_preferences(changes, filename)
    assert filename.read_bytes() == original


@pytest.mark.parametrize("original", [
    "{", '{"version": 2, "modFolders": []}',
    '{"version": 1, "modFolders": [], "viewerPreferences": []}',
    '{"version": 1, "modFolders": [], "viewerPreferences": {"bloom": 1}}',
])
def test_malformed_preference_config_remains_untouched(tmp_path, original):
    filename = tmp_path / "config.json"
    filename.write_text(original, encoding="utf-8")
    with pytest.raises(ValueError):
        viewer_preferences.load_preferences(filename)
    with pytest.raises(ValueError):
        viewer_preferences.save_preferences({"grid": False}, filename)
    assert filename.read_text(encoding="utf-8") == original


def test_lighting_controls_match_preference_limits():
    from pathlib import Path
    import re

    source = Path(__file__).resolve().parents[3] / "web/js/mesh/character-lighting.js"
    controls = source.read_text(encoding="utf-8").split("export const lightingControls = {")[1].split("};")[0]
    limits = {key: int(high) for key, high in re.findall(r"(\w+):\s*\{[^}]*max:\s*(\d+)", controls)}
    assert limits == viewer_preferences.LIGHTING_LIMITS
    for key, high in limits.items():
        for value in (0, high):
            assert viewer_preferences._validated_preferences({key: value}) == {key: value}
        for value in (-1, high + 1, 0.5, True):
            with pytest.raises(ValueError):
                viewer_preferences._validated_preferences({key: value})



@pytest.mark.parametrize("key,low,high,invalid", [
    ("panelOpacity", 0, 100, (2.5, float("nan"), float("inf"), 10 ** 1000)),
    ("glossy", 0, 100, (-1, 101, float("nan"))),
    ("keyLightIntensity", 0, 1.5, (-0.1, 1.6, float("nan"), float("inf"), 10 ** 1000)),
    ("leftDockWidth", 270, 690, (269, 691, 300.5)),
    ("rightDockWidth", 260, 640, (259, 641, True, "316")),
])
def test_non_lighting_preference_boundaries(key, low, high, invalid):
    for value in (low, high):
        assert viewer_preferences._validated_preferences({key: value}) == {key: value}
    for value in invalid:
        with pytest.raises(ValueError):
            viewer_preferences._validated_preferences({key: value})


@pytest.mark.parametrize("key,value", [
    ("autoRestoreMissingAssetParts", "true"), ("autoLoadWeight", "true"),
    ("autoLoadRig", 1), ("environmentLight", 1), ("environmentLight", "true"),
])
def test_boolean_preferences_reject_non_booleans(key, value):
    with pytest.raises(ValueError):
        viewer_preferences._validated_preferences({key: value})
