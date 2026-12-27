"""Game profiles select the Load Mod modules; a new game needs no edits to existing ones."""

import json
import shutil
from types import MappingProxyType

import pytest

from app.mods import analysis as mod_analysis
from app.mods import load_modules
from app.mods import loader
from core.games import modules as game_modules
from core.games.registry import PROFILE_DIRECTORY, game_profiles, use_profile_directory
from core.geometry.mesh_builder import GeometryBlob
from core.ini.toggles import extract_toggle_keys
from tests.support.model_data import basic_model_ini, triangle_geometry


def test_every_listed_module_is_implemented_and_every_profile_resolves():
    assert load_modules.registered_modules() == dict(
        game_modules.PIPELINES["load_mod"])
    defaults = game_modules.DEFAULT_MODULES["load_mod"]
    for game in [profile.id for profile in game_profiles()] + ["unknown", None]:
        for slot in game_modules.LOAD_MOD_SLOTS:
            module = load_modules.resolve(game, slot)
            expected = ("xxmi_simulation" if slot == "toggle_discovery"
                        and game in {"genshin", "hsr", "wuwa", "zzz"} else defaults[slot])
            assert module is load_modules._registry[slot][expected]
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


class _RenamingToggleDiscovery:
    """Stand-in module: static toggles under renamed keys, recording mod_globals."""

    def __init__(self):
        self.calls = []

    def discover(self, sections, *, var_prefix=None, source=None,
                 canonical_vars=None, mod_globals=None):
        self.calls.append(mod_globals)
        found = extract_toggle_keys(
            sections, var_prefix=var_prefix, source=source,
            canonical_vars=canonical_vars)
        return {f"fake::{key}": info for key, info in found.items()}


def test_toggle_discovery_modules_are_registered_and_default_is_static():
    assert load_modules.registered_modules()["toggle_discovery"] == frozenset(
        {"static_patterns", "xxmi_simulation"})
    assert game_modules.DEFAULT_MODULES["load_mod"]["toggle_discovery"] == "static_patterns"
    assert type(load_modules.resolve(None, "toggle_discovery")).__name__ == (
        "StaticToggleDiscovery")
    assert type(load_modules.module("toggle_discovery", "xxmi_simulation")).__name__ == (
        "SimulatedToggleDiscovery")
    with pytest.raises(LookupError):
        load_modules.module("toggle_discovery", "not_registered")


def test_profile_selected_toggle_discovery_runs_and_explicit_id_overrides(
        tmp_path, monkeypatch):
    ini = tmp_path / "mod.ini"
    ini.write_text(
        "[Constants]\nglobal $flag = 1\n\n"
        "[KeyFlip]\nkey = h\ntype = cycle\n$flip = 0,1\n", encoding="utf-8")
    static_keys = set(mod_analysis.analyze_mod_inis(
        [str(ini)], str(tmp_path)).toggles)
    assert static_keys

    recorder = _RenamingToggleDiscovery()
    monkeypatch.setitem(load_modules._registry["toggle_discovery"],
                        "xxmi_simulation", recorder)
    # The profile selects the recording module for this game.
    monkeypatch.setattr(load_modules, "pipeline_module",
                        lambda game, pipeline, slot: "xxmi_simulation")
    monkeypatch.setattr(mod_analysis, "namespaced_initial_globals",
                        lambda namespace, sections: {"Ns::flag": "1"})

    selected = mod_analysis.analyze_mod_inis([str(ini)], str(tmp_path))
    assert recorder.calls == [{"Ns::flag": "1"}]
    assert set(selected.toggles) == {f"fake::{key}" for key in static_keys}

    explicit = mod_analysis.analyze_mod_inis(
        [str(ini)], str(tmp_path), toggle_discovery_id="static_patterns")
    assert set(explicit.toggles) == static_keys
    assert len(recorder.calls) == 1


def test_profile_simulation_wires_pulse_to_draw_on_load_and_reload(tmp_path):
    text = (
        "[Constants]\nglobal $Part = 0\nglobal $pulse = 0\n"
        "[KeyPart]\nkey = k\n$pulse = 1\n"
        "[Present]\nif $pulse\n$Part = 1 - $Part\n$pulse = 0\nendif\n"
        + basic_model_ini().replace(
            "drawindexed = 3, 0, 0\n",
            "hash = 12345678\nrun = CommandList\\GIMI\\SetTextures\n"
            "if $Part == 0\ndrawindexed = 3, 0, 0\nendif\n"))
    (tmp_path / "mod.ini").write_text(text, encoding="utf-8")
    for name, data in triangle_geometry().items():
        (tmp_path / name).write_bytes(data)

    payload = loader.load_mod(str(tmp_path), geometry=GeometryBlob())
    assert payload["metadata"]["game"]["id"] == "genshin"
    toggle = payload["controls"]["toggles"]["KeyPart"]
    assert toggle["readonly"] and toggle["wired"]
    assert toggle["vars"] == [{"var": "Part", "values": ["0", "1"], "default": "0"}]
    refreshed = loader.load_control_state(loader._resolve_context(str(tmp_path)))
    assert refreshed["controls"]["toggles"]["KeyPart"] == toggle


def test_registry_initializes_once_and_rejects_duplicate_or_unknown_modules():
    from concurrent.futures import ThreadPoolExecutor
    from app.mods._registry import Registry

    calls = []

    def load():
        calls.append(1)
        registry.register("mesh_build", "buffer_draws")(object)

    registry = Registry("load_mod", load)
    with ThreadPoolExecutor(max_workers=8) as pool:
        loaded = list(pool.map(lambda _: registry.module("mesh_build", "buffer_draws"), range(32)))
    assert calls == [1] and all(item is loaded[0] for item in loaded)
    with pytest.raises(ValueError, match="duplicate"):
        registry.register("mesh_build", "buffer_draws")(object)
    with pytest.raises(ValueError, match="unknown"):
        registry.register("mesh_build", "missing")
