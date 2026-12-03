import json
import shutil

import pytest

from core.games.registry import (
    PROFILE_DIRECTORY,
    GameProfileError,
    asset_type_for_game,
    asset_types,
    game_for_asset_type,
    game_profile,
    game_profiles,
    load_profiles,
    use_profile_directory,
)
from core.geometry.conventions import geometry_convention_for
from core.materials.game_profile import detect_game
from core.materials.profiles import material_profile_for
from core.textures.profiles import texture_profile_for


def test_bundled_profiles_define_the_supported_games():
    assert [profile.id for profile in game_profiles()] == [
        "genshin", "zzz", "wuwa", "hsr"]
    assert asset_types() == ("GIMI", "ZZMI", "WWMI")
    assert game_for_asset_type("WWMI") == "wuwa"
    assert asset_type_for_game("GENSHIN") == "GIMI"
    assert asset_type_for_game("hsr") is None
    assert game_profile("unknown") is None
    assert game_profile(None) is None


def test_new_profile_works_without_code(tmp_path):
    for path in PROFILE_DIRECTORY.glob("*.json"):
        shutil.copy(path, tmp_path / path.name)
    example = {
        "schema": 1,
        "id": "examplegame",
        "label": "Example Game",
        "order": 50,
        "asset_type": None,
        "detection": {"evidence": {"rabbitfx_settextures": 60}},
        "texture": {"normal_y_sign": -1, "bind_normal_map": True},
        "geometry": {"reverse_winding": True},
        "materials": [
            {"texture_apis": ["rabbitfx"], "fields": {
                "normal_xy": ["r", "g"],
                "metalness": "light_map.b",
                "metalness_scale": 0.5}},
            {"texture_apis": ["rabbitfx"], "material_kind": "body", "fields": {
                "specular": {"source": "material_map", "channel": "a",
                             "invert": True}}},
        ],
    }
    (tmp_path / "examplegame.json").write_text(
        json.dumps(example), encoding="utf-8")

    with use_profile_directory(tmp_path):
        detection = detect_game({
            r"CommandList\RabbitFX\SetTextures": ["ps-t0 = ResourceExampleDiffuse"]})
        assert detection.game == "examplegame"
        texture = texture_profile_for(detection)
        assert texture.normal_y_sign == -1
        assert texture.bind_normal_map
        assert geometry_convention_for("examplegame").reverse_winding

        base = material_profile_for(detection)
        assert base.id == "examplegame:rabbitfx"
        assert base.metalness.source == "light_map"
        assert base.metalness.channel == "b"
        assert base.metalness_scale == 0.5

        body = material_profile_for("examplegame", "rabbitfx", "body")
        assert body.id == "examplegame:rabbitfx:body"
        assert body.material_kind == "body"
        assert body.specular.invert is True
        assert body.metalness == base.metalness

        assert material_profile_for("examplegame", "gimi").id == "none"

    assert game_profile("examplegame") is None


_MINIMAL = {"schema": 1, "id": "examplegame", "label": "Example Game"}


@pytest.mark.parametrize("mutate, fragment", [
    pytest.param(lambda d: d.update(bogus=1), "bogus", id="unknown-top-level-key"),
    pytest.param(lambda d: d.update(schema=2), "schema", id="schema-not-one"),
    pytest.param(lambda d: d.update(notes=5), "notes", id="notes-not-text"),
    pytest.param(lambda d: d.update(id="unknown"), "reserved", id="reserved-id"),
    pytest.param(lambda d: d.update(id="other"), "file name stem", id="id-not-file-stem"),
    pytest.param(lambda d: d.update(detection={"evidence": {"not_a_code": 10}}),
                 "not_a_code", id="unknown-evidence-code"),
    pytest.param(lambda d: d.update(detection={"evidence": {"rabbitfx_settextures": True}}),
                 "rabbitfx_settextures", id="evidence-strength-bool"),
    pytest.param(lambda d: d.update(detection={"evidence": {"rabbitfx_settextures": 0}}),
                 "rabbitfx_settextures", id="evidence-strength-zero"),
    pytest.param(lambda d: d.update(asset_type="XXMI"), "asset_type", id="unknown-asset-type"),
    pytest.param(lambda d: d.update(texture={"normal_y_sign": 0}),
                 "normal_y_sign", id="normal-y-sign-zero"),
    pytest.param(lambda d: d.update(texture={"bogus": 1}), "texture.bogus",
                 id="unknown-texture-key"),
    pytest.param(lambda d: d.update(materials=[
        {"texture_apis": ["rabbitfx"], "fields": {"bogus_field": 1}}]),
        "bogus_field", id="unknown-material-field"),
    pytest.param(lambda d: d.update(materials=[
        {"texture_apis": ["rabbitfx"], "fields": {"metalness": "light_map.x"}}]),
        "materials[0].fields.metalness", id="unknown-channel"),
    pytest.param(lambda d: d.update(materials=[
        {"texture_apis": ["rabbitfx"], "material_kind": "cape", "fields": {}}]),
        "material_kind", id="unknown-material-kind"),
    pytest.param(lambda d: d.update(materials=[
        {"texture_apis": ["rabbitfx"], "fields": {"direct_shadow_model": "made_up"}}]),
        "made_up", id="unknown-shadow-model"),
    pytest.param(lambda d: d.update(materials=[
        {"texture_apis": [], "fields": {}}]), "texture_apis", id="empty-texture-apis"),
])
def test_invalid_profiles_are_rejected(tmp_path, mutate, fragment):
    data = dict(_MINIMAL)
    mutate(data)
    (tmp_path / "examplegame.json").write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(GameProfileError) as excinfo:
        load_profiles(tmp_path)

    message = str(excinfo.value)
    assert "examplegame.json" in message
    assert fragment in message


def test_duplicate_asset_type_names_both_files(tmp_path):
    for stem in ("alpha", "beta"):
        data = {"schema": 1, "id": stem, "label": stem.title(), "asset_type": "GIMI"}
        (tmp_path / f"{stem}.json").write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(GameProfileError) as excinfo:
        load_profiles(tmp_path)

    message = str(excinfo.value)
    assert "alpha.json" in message and "beta.json" in message
