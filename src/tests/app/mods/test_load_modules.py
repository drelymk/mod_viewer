"""Game profiles select the Load Mod modules; a new game needs no edits to existing ones."""

import json
import shutil
from types import MappingProxyType

from app.mods import load_modules
from app.mods import loader
from core.games import modules as game_modules
from core.games.registry import PROFILE_DIRECTORY, game_profiles, use_profile_directory
from core.geometry.mesh_builder import GeometryBlob
from tests.support.model_data import basic_model_ini, triangle_geometry


def test_every_listed_module_is_implemented_and_every_profile_resolves():
    assert load_modules.registered_modules() == dict(
        game_modules.PIPELINES["load_mod"])
    defaults = game_modules.DEFAULT_MODULES["load_mod"]
    for game in [profile.id for profile in game_profiles()] + ["unknown", None]:
        for slot in game_modules.LOAD_MOD_SLOTS:
            module = load_modules.resolve(game, slot)
            assert module is load_modules._registry[slot][defaults[slot]]
    assert tuple(defaults) == game_modules.LOAD_MOD_SLOTS


def test_new_game_profile_selects_a_new_module_without_changing_others(
        tmp_path, monkeypatch):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    for path in PROFILE_DIRECTORY.glob("*.json"):
        shutil.copy(path, profiles / path.name)
    (profiles / "examplegame.json").write_text(json.dumps({
        "schema": 1, "id": "examplegame", "label": "Example Game",
        "order": 50, "formats": ["rabbitfx"],
        "detection": {"evidence": {"rabbitfx_settextures": 60}},
        "modules": {"load_mod": {"controls": "example_controls"}},
    }), encoding="utf-8")

    load_mod_ids = dict(game_modules.PIPELINES["load_mod"])
    load_mod_ids["controls"] = load_mod_ids["controls"] | {"example_controls"}
    monkeypatch.setattr(game_modules, "PIPELINES", MappingProxyType({
        **game_modules.PIPELINES, "load_mod": MappingProxyType(load_mod_ids)}))
    calls = []

    load_modules.registered_modules()  # the defaults register first
    # Restore the shared registry afterwards.
    monkeypatch.setitem(load_modules._registry, "controls", dict(
        load_modules._registry["controls"]))

    @load_modules.register("controls", "example_controls")
    class ExampleControls:
        def build(self, parsed, context, *, gating_vars,
                  pending_new_sections=None, menu_image_source=None):
            calls.append(parsed.game.game)
            return {"toggles": {"example": {"gating": sorted(gating_vars)}},
                    "menu": {}}

    mod = tmp_path / "mod"
    mod.mkdir()
    (mod / "mod.ini").write_text(basic_model_ini().replace(
        "drawindexed = 3, 0, 0\n",
        "run = CommandList\\RabbitFX\\SetTextures\ndrawindexed = 3, 0, 0\n"),
        encoding="utf-8")
    for name, data in triangle_geometry().items():
        (mod / name).write_bytes(data)

    with use_profile_directory(profiles):
        payload = loader.load_mod(str(mod), geometry=GeometryBlob())
        assert not payload.get("error")
        assert payload["metadata"]["game"]["id"] == "examplegame"
        # The selected controls module ran; the omitted slots kept the defaults.
        assert payload["controls"]["toggles"] == {"example": {"gating": []}}
        assert payload["meshes"]
        assert all("material_profile_id" in entry
                   for entry in payload["meshes"].values())

        refreshed = loader.load_control_state(
            loader.ModLoadContext(
                str(mod), loader.build_mod_ini_snapshot(
                    [str(mod / "mod.ini")], str(mod))))
        assert refreshed["controls"]["toggles"] == {"example": {"gating": []}}

        # Another game's mods still run the default controls module.
        default = load_modules.resolve("zzz", "controls")
        assert type(default).__name__ == "IniControls"

    assert calls == ["examplegame", "examplegame"]
