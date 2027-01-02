"""Rendering interpretations shared by source adapters."""

from dataclasses import replace
import json
from pathlib import Path
import re

import pytest

from core.materials.profiles import material_profile_for
from core.materials.resolution import MaterialResolver


def genshin_data():
    from core.games.registry import PROFILE_DIRECTORY

    return json.loads((PROFILE_DIRECTORY / "genshin.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("field", [
    "base_matcap_blend", "base_size", "base_intensity", "eye_matcap_blend",
    "eye_mask_enabled", "eye_matcap_binary", "eye_radius", "eye_feather", "eye_intensity",
    "layer_1_blend", "layer_1_ramp", "layer_1_clock", "layer_1_intensity",
    "layer_1_scale", "layer_1_depth",
])
def test_iris_requires_shared_and_layer_controls_after_composition(field):
    from core.games.registry import GameProfileError, parse_profile

    data = genshin_data()
    parameters = data["materials"][0]["fields"]["native_parameters"]
    del parameters[field]
    with pytest.raises(GameProfileError, match=field):
        parse_profile(data, source="sample.json")


@pytest.mark.parametrize("role", ["diffuse", "eye_mask", "eye_matcap", "iris_layer_1"])
def test_exact_rule_cannot_replace_required_iris_bindings(role):
    from core.games.registry import GameProfileError, parse_profile

    data = genshin_data()
    bindings = dict(data["materials"][0]["fields"]["native_bindings"])
    del bindings[role]
    data["materials"].append({"texture_apis": ["gimi"], "material_kind": "eye",
                              "fields": {"native_bindings": bindings}})
    with pytest.raises(GameProfileError, match=role):
        parse_profile(data, source="sample.json")


def test_independent_models_and_ordered_layer_subsets():
    from core.games.registry import GameProfileError, parse_profile

    data = genshin_data()
    base, specialized = data["materials"]
    for role in ("iris_layer_2", "iris_layer_3"):
        del base["fields"]["native_bindings"][role]
    params = base["fields"]["native_parameters"]
    for key in list(params):
        if key.startswith(("layer_2_", "layer_3_")):
            del params[key]
    # A wildcard base can supply mappings to a narrower capability rule.
    base["texture_apis"] = "*"
    specialized["fields"].pop("packed_model")
    specialized["fields"].pop("face_model")
    parse_profile(data, source="sample.json")
    specialized["fields"].pop("eye_model")
    params.pop("base_size")
    parse_profile(data, source="sample.json")
    specialized["fields"]["face_model"] = "directional_sdf"
    parse_profile(data, source="sample.json")
    del params["face_sdf"]
    with pytest.raises(GameProfileError, match="directional_sdf.*face_sdf"):
        parse_profile(data, source="sample.json")


def test_shipped_structural_models_do_not_follow_native_mappings():
    gimi = material_profile_for("genshin", "gimi")
    rabbit = material_profile_for("genshin", "rabbitfx")
    assert (gimi.packed_model, gimi.face_model, gimi.eye_model) == (
        "character_packed", "directional_sdf", "layered_iris")
    assert (rabbit.packed_model, rabbit.face_model, rabbit.eye_model) == (None, None, None)
    assert gimi.native_bindings == rabbit.native_bindings
    assert gimi.normal_strength_model == rabbit.normal_strength_model == "verified"
    assert "normal_strength" in dict(rabbit.native_parameters)
    assert material_profile_for("unsupported", "unknown").face_model is None


@pytest.mark.parametrize("field", ["face_model", "eye_model", "normal_strength_model"])
def test_unknown_structural_models_are_rejected(field):
    from core.games.registry import GameProfileError, parse_profile

    data = genshin_data()
    data["materials"][1]["fields"][field] = "unsupported"
    with pytest.raises(GameProfileError, match="Unknown"):
        parse_profile(data, source="sample.json")


def test_normal_strength_can_be_enabled_without_other_models():
    from core.games.registry import GameProfileError, parse_profile

    data = genshin_data()
    data["materials"][1]["fields"].clear()
    parse_profile(data, source="sample.json")
    del data["materials"][0]["fields"]["native_parameters"]["normal_strength"]
    with pytest.raises(GameProfileError, match="normal_strength"):
        parse_profile(data, source="sample.json")
    del data["materials"][0]["fields"]["normal_strength_model"]
    parse_profile(data, source="sample.json")


def test_verified_normal_strength_requires_normal_map_source():
    from core.games.registry import GameProfileError, parse_profile

    data = genshin_data()
    data["materials"][0]["fields"]["normal_source"] = "normal_data"
    with pytest.raises(GameProfileError, match="normal_source normal_map"):
        parse_profile(data, source="sample.json")


@pytest.mark.parametrize("game,api", [
    ("genshin", "gimi"), ("hsr", "srmi"), ("nte", "nte"),
    ("silver_palace", "svp"), ("wuwa", "wwmi"), ("zzz", "zzmi"),
    ("unsupported", "unknown"),
])
def test_shipped_material_interpretations_are_stable(game, api):
    profile = material_profile_for(game, api)
    # HSR currently has no validated packed material interpretation.
    assert profile.id == ("none" if game in ("hsr", "unsupported") else f"{game}:{api}")
    assert profile.to_metadata()["texture_api"] == api
    assert material_profile_for(game, api, "unknown") == profile


def test_resolver_shares_profiles_and_rejects_conflicts():
    resolver = MaterialResolver()
    weak = {"component": "hair"}
    verified = {"material_kind_evidence": {"kind": "hair", "reliable": True, "reason": "proof"}}
    base = resolver.resolve(weak, "genshin", "gimi")
    assert resolver.resolve(verified, "genshin", "gimi") is base
    assert not weak["material_kind_reliable"] and verified["material_kind_reliable"]
    assert len(resolver.profiles) == 1
    with pytest.raises(RuntimeError, match="collision"):
        resolver.register(replace(base, specular_scale=2))
    with pytest.raises(RuntimeError, match="collision"):
        resolver.register(replace(base, native_parameters=()))
    with pytest.raises(ValueError, match="verified material kind"):
        resolver.resolve(verified, "genshin", "gimi", profile=base)


@pytest.mark.parametrize("fields", [
    {"surface_models": ["region_caps", "metal"]}, {"surface_models": ["missing"]}, {"surface_models": ["hair", "hair"]},
    {"packed_model": "unsupported"}, {"native_bindings": {"unknown": "_Tex"}},
    {"native_bindings": {"diffuse": "_Tex", "normal_map": "_Tex"}},
    {"material_id_decoder": "unsupported"}, {"specular_influence": 2},
    {"metalness_scale": float("inf")},
])
def test_invalid_rendering_declarations_fail_with_profile_path(fields):
    import json
    from core.games.registry import PROFILE_DIRECTORY, GameProfileError, parse_profile

    data = json.loads((PROFILE_DIRECTORY / "genshin.json").read_text(encoding="utf-8"))
    data["materials"].append({"texture_apis": ["gimi"], "fields": fields})
    with pytest.raises(GameProfileError, match="example.json.*materials"):
        parse_profile(data, source="example.json")


@pytest.mark.parametrize("field", ["native_bindings", "native_parameters", "surface_models"])
def test_discovery_cannot_depend_on_the_kind_it_establishes(field):
    from core.games.registry import GameProfileError, parse_profile

    data = genshin_data()
    data["materials"].append({"texture_apis": ["gimi"], "material_kind": "face",
                              "fields": {field: data["materials"][0]["fields"][field]}})
    with pytest.raises(GameProfileError, match="base rules"):
        parse_profile(data)


def test_material_graph_does_not_parse_profile_ids_or_switch_on_game_identity():
    from core.games.registry import PROFILE_DIRECTORY

    games = [json.loads(path.read_text(encoding="utf-8"))
             for path in PROFILE_DIRECTORY.glob("*.json")]
    identities = {game["id"] for game in games}
    identities.update(api for game in games for api in game.get("formats", []))
    identities.update(api for game in games for rule in game.get("materials", [])
                      for api in rule.get("texture_apis", []))
    names = "|".join(re.escape(value) for value in sorted(identities, key=len, reverse=True))
    game_literal = re.compile(r"['\"`](?:" + names + r")(?:[:/_-][\w:/-]*)?['\"`]", re.I)
    native_names = {name for game in games for rule in game.get("materials", [])
                    for field in ("native_bindings", "native_parameters")
                    for name in rule.get("fields", {}).get(field, {}).values()}
    native_literal = re.compile(r"['\"`](?:" + "|".join(map(re.escape, native_names)) + r")['\"`]")
    profile_parse = re.compile(
        r"\b(?:profile|materialProfile|\w+\.materialProfile)(?:\?\.|\.)id"
        r"\s*(?:\?\.|\.)(?:split|startsWith|endsWith|includes|match|slice|substring)\s*\(")
    identity_test = re.compile(
        r"\b(?:profile|materialProfile|\w+\.materialProfile)(?:\?\.|\.)(?:game|texture_api)"
        r"\s*(?:===?|!==?|\?\.|\.)(?:\s*['\"`]|\w+)")
    root = Path(__file__).resolve().parents[4] / "src/web/js/mesh"
    modules = root.glob("*.js")
    game_helper = re.compile(r"\b(?:is|use|select|build)(?:Genshin|Gimi|RabbitFX|WuWa|ZZMI|WWMI|NTE)\w*")
    violations = []
    for module in modules:
        source = re.sub(r"/\*[\s\S]*?\*/|//[^\n]*", "", module.read_text(encoding="utf-8"))
        # The animation transport discriminator is independent of material profiles.
        if module.name == "animation-runtime.js":
            source = source.replace("'gimi_compute'", "''")
        if (game_helper.search(source) or game_literal.search(source) or native_literal.search(source)
                or profile_parse.search(source) or identity_test.search(source)):
            violations.append(module.name)
    assert not violations
