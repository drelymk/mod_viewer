import os
import struct
import json
import zipfile
from types import SimpleNamespace
from dataclasses import replace
from unittest.mock import patch

import pytest

from app.mods import metadata as metadata
from app.mods.analysis import analyze_mod_inis, build_mod_ini_snapshot
from app.mods.enrichment import _apply_texture_enrichment
from app.mods.loader import ModLoadContext, load_mod, load_semantic_state
from app.assets import index as asset_index
from app.assets.enrichment import (
    _clear_null_texture_assignments, _apply_hash_replacements, _apply_slot_hashes,
    TextureSemanticEvidence,
)
from app.assets.textures import collect_texture_inventory
from app.assets.resolver import AssetComponentBinding
from app.assets.textures import asset_texture_key
from core.geometry.mesh_builder import GeometryBlob, build_mesh_result
from core.geometry.draw_call import DrawCall, SlotTextureBinding
from core.ini import draw_scan
from core.ini.texture_roles import TextureOverrideIndex, TextureReplacement
from core.mod_discovery import discover_ini_paths
from core.mod_source import DirectoryModSource, ZipModSource
from tests.support.model_data import standard_component_resources
from core.materials.game_profile import GameDetection
from tests.support.provenance import visible


@pytest.mark.parametrize("resource, asset_role, replayed, expected", [
    ("ResourceColorDiffuse", "diffuse", True, "color.dds"),
    ("ResourceColorDiffuse", "normal_map", True, None),
    ("ResourceColor", "diffuse", True, None),
    ("ResourceColorDiffuse", "diffuse", False, None),
])
def test_replayed_named_resource_uses_corroborated_asset_role(
        resource, asset_role, replayed, expected):
    binding = SlotTextureBinding(0, resource, "color.dds", replay=(None,) if replayed else ())
    draw = DrawCall(slot_textures=[binding])
    evidence = [TextureSemanticEvidence(asset_role, "11111111", slot=2)]
    _apply_slot_hashes(draw, evidence)
    assert draw.texture_default("diffuse") == expected


@pytest.mark.parametrize("role", ["diffuse", "normal_map", "light_map", "material_map", "emission_map"])
def test_hash_replacement_and_conditional_null_preserve_independently_stored_default(role):
    draw = DrawCall()
    replacement = TextureReplacement("11111111", "ResourceBase", file="base.dds")
    _apply_hash_replacements(draw, [TextureSemanticEvidence(role, "11111111")],
                             TextureOverrideIndex(replacements_by_hash={"11111111": (replacement,)}))
    assert draw.texture_default(role) == "base.dds"
    assert draw.texture_rules(role)[0]["file"] == "base.dds"
    draw.set_texture_variants(role, [{
        "conditions": [[{"var": "mode", "value": "1", "negate": False}]],
        "file": None}])

    _clear_null_texture_assignments(draw)

    assert draw.texture_default(role) is None
    for mode in ("0", "1", "2"):
        selected = next((rule["file"] for rule in reversed(draw.texture_rules(role))
                         if visible(rule["conditions"], {"mode": mode})), None)
        assert selected == (None if mode == "1" else "base.dds")


def test_slot_replay_reuses_only_shared_draw_snapshots_for_the_same_asset(tmp_path, monkeypatch):
    from app.assets import enrichment

    sections = {"TextureOverrideMesh": [
        "run = SnapshotInitialTextures", "ps-t2 = ResourceColor", "drawindexed = 3,0,0",
        "run = RestoreInitialTextures", "drawindexed = 3,3,0",
    ]}
    snapshots = draw_scan._scan_sections_for_draws(sections)["TextureOverrideMesh"]["draws"]
    before, after = ([replace(item, file="color.dds") for item in draw.slot_textures] for draw in snapshots)
    assert before == after and before[0].replay != after[0].replay
    draws = [DrawCall(slot_textures=list(snapshot)) for snapshot in (before, before, after, before)]
    usage = {
        "Component 0": {"ps-t2": ["aaaaaaaa-vs=11111111-ps=22222222", "aaaaaaaa-vs=33333333-ps=44444444"],
                        "ps-t4": ["bbbbbbbb-vs=11111111-ps=22222222", "bbbbbbbb-vs=33333333-ps=44444444"]},
        "Component 1": {"ps-t3": ["aaaaaaaa-vs=11111111-ps=22222222"]},
    }
    (tmp_path / "TextureUsage.json").write_text(json.dumps(usage), encoding="utf-8")
    binding = AssetComponentBinding(status="exact", component_status="exact", range_status="exact",
                                    asset_type="WWMI", root=str(tmp_path), asset="Asset", component_ordinal=0,
                                    detail_metadata="TextureUsage.json")
    bindings = [binding, binding, binding, replace(binding, component_ordinal=1)]
    monkeypatch.setattr(enrichment, "_hash_evidence", lambda b, cache: [
        TextureSemanticEvidence("diffuse", "aaaaaaaa", slot=2 + b.component_ordinal)])
    with patch.object(enrichment, "_replay_texture_slots", wraps=enrichment._replay_texture_slots) as replay:
        enrichment.apply([{"draws": draws}], [bindings], inventory={})
    assert replay.call_count == 3
    assert [draw.texture_default("diffuse") for draw in draws] == ["color.dds", "color.dds", None, None]
    assert [[row["slot"] for row in draw.asset_slot_evidence] for draw in draws] == [[2, 2, 4]] * 3 + [[3]]
    assert draws[0].asset_slot_evidence is not draws[1].asset_slot_evidence


def _write_geometry(root):
    (root / "p.buf").write_bytes(struct.pack(
        "<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0))
    (root / "t.buf").write_bytes(struct.pack(
        "<6f", 0, 0, 1, 0, 0, 1))
    (root / "i.buf").write_bytes(struct.pack("<3I", 0, 1, 2))


def test_native_wwmi_uses_ordinal_candidates_and_exact_role_references(tmp_path, monkeypatch):
    from app.assets.extractor.discovery import analyze
    from app.assets.extractor.export import Selection, export, extract
    from tests.support.extraction_data import make_attribute_capture

    export(extract(analyze(make_attribute_capture(tmp_path)), Selection("Asset01")),
           tmp_path / "assets")
    root = tmp_path / "assets"
    asset = root / "Asset01" / "11111111"
    path = asset / "Metadata.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    def texture_file(ordinal, stem):
        native_hash = {"color": "aaaaaaaa", "map": "bbbbbbbb", "choice": "cccccccc"}[stem]
        return f"Components-{ordinal} t={native_hash}-{stem}.dds"

    for ordinal, entry in enumerate(raw["components"]):
        entry["texture_hashes"] = [[["TextureSlot02", ".dds", "cccccccc", texture_file(ordinal, "choice")],
                                    ["Diffuse", ".dds", "aaaaaaaa", texture_file(ordinal, "color")],
                                    ["TextureSlot04", ".dds", "dddddddd", texture_file(ordinal, "choice")],
                                    ["NormalMap", ".dds", "bbbbbbbb", texture_file(ordinal, "map")]]]
        for stem in ("color", "map", "choice"):
            (asset / texture_file(ordinal, stem)).write_bytes(f"synthetic {ordinal} {stem}".encode())
    path.write_text(json.dumps(raw), encoding="utf-8")
    (asset / "TextureUsage.json").write_text(json.dumps({
        f"Component {ordinal}": {"ps-t3": ["aaaaaaaa-vs=12345678-ps=87654321"],
                                  "ps-t1": ["cccccccc-vs=12345678-ps=87654321"],
                                  "ps-t6": ["aaaaaaaa-vs=11112222-ps=33334444",
                                            "aaaaaaaa-vs=55556666-ps=77778888"]}
        for ordinal in range(2)}), encoding="utf-8")
    sibling = asset.parent / "22222222"
    sibling.mkdir()
    (sibling / "opaque-aaaaaaaa.dds").write_bytes(b"unrelated object")
    index = asset_index.build_index("WWMI", str(root))
    monkeypatch.setattr(asset_index, "load_index", lambda *_args: index)
    monkeypatch.setattr("app.mods.analysis.resolve_game_detection", lambda *_args: GameDetection(
        game="wuwa", runtime="wwmi", texture_api="wwmi", confidence="high", scores={}))

    def no_decode(*_args, **_kwargs):
        raise AssertionError("Metadata-proven candidates must stay lazy")

    monkeypatch.setattr("core.textures.classifier.classify_dds", no_decode)
    monkeypatch.setattr("core.textures.pipeline._open_texture_image", no_decode)
    from app.assets.loader import load_asset
    preview = load_asset("WWMI", str(root), index["assets"][0], geometry=GeometryBlob())
    for ordinal, mesh in enumerate(preview.payload["meshes"].values()):
        assert mesh["normal_map_key"] is None
        assert mesh["normal_data_key"] == asset_texture_key(
            str(root), str(asset / texture_file(ordinal, "map")), "normal_data")
    mod = tmp_path / "mod"
    mod.mkdir()
    _write_geometry(mod)
    (mod / "owned.dds").write_bytes(b"mod texture")
    for name in ("replacement", "conflicting"):
        (mod / f"Components-0-1 t={name}.dds").write_bytes(b"mod texture")
    (mod / "Components-2 t=foreign.dds").write_bytes(b"other component")
    ini = mod / "mod.ini"
    text = "[Constants]\nglobal persist $mode = 0\n[KeyMode]\nkey = x\ntype = cycle\n$mode = 0,1,2\n"
    for ordinal in range(2):
        text += f"""[TextureOverrideComponent{ordinal}]
hash = 11111111
match_first_index = {ordinal * 3}
match_index_count = 3
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
__BINDING__
drawindexed = 3,0,0
"""
    text += "[ResourceOwned]\nfilename = owned.dds\n"
    color_pass = "[ShaderOverrideColor]\nhash = 12345678\nfilter_index = 41\n"
    text += "[ShaderOverrideFirst]\nhash = 11112222\nfilter_index = 42\n"
    text += "[ShaderOverrideSecond]\nhash = 77778888\nfilter_index = 43\n"
    text += "[ResourceMissing]\nfilename = missing.dds\n"
    text += "[ResourceSlot]\nfilename = Components-0-1 t=replacement.dds\n"
    text += "[ResourceOther]\nfilename = Components-0-1 t=conflicting.dds\n"
    text += "[ResourceForeign]\nfilename = Components-2 t=foreign.dds\n"
    text += standard_component_resources(position_file="p.buf", texcoord_file="t.buf", ib_file="i.buf")
    for binding, selected in (("", None), (r"Resource\WWMI\Diffuse = ResourceOwned", "owned.dds"),
                              ("ps-t3 = ResourceSlot", "Components-0-1 t=replacement.dds"),
                              ("ps-t3 = ResourceOwned", "owned.dds"),
                              ("if vs == 42\nps-t6 = ResourceOwned\nelif ps == 43\n"
                               "ps-t6 = ResourceOwned\nendif", "owned.dds"),
                              ("if vs == 42\nps-t6 = ResourceOwned\nelif ps == 43\n"
                               "ps-t6 = ResourceOther\nendif", None),
                              ("ps-t6 = ResourceOwned unless_null", None),
                              ("ps-t3 = ResourceSlot\nif vs == 42 || ps == 43\n"
                               "ps-t6 = ResourceOwned\nendif", "Components-0-1 t=replacement.dds"),
                              ("if ps == 41\nps-t3 = ResourceOther\nelif vs == 41\n"
                               "ps-t3 = ref ResourceMissing unless_null\nendif", None),
                              ("if vs == 41\nps-t3 = ResourceOwned\nelse\nps-t3 = ResourceOther\nendif",
                               "owned.dds"),
                              ("if vs == 41\nps-t3 = ResourceSlot\nif $mode == 1\n"
                               "ps-t3 = ResourceOther\nelif $mode == 2\nps-t3 = null\nendif\n"
                               "else\nps-t3 = ResourceForeign\nendif", "Components-0-1 t=replacement.dds"),
                              ("ps-t3 = ResourceForeign", "Components-2 t=foreign.dds"),
                              (r"Resource\WWMI\Diffuse = ResourceOwned" + "\nps-t3 = ResourceSlot", "owned.dds"),
                              ("ps-t1 = ResourceSlot", None),
                              ("ps-t3 = ResourceSlot\nif $mode == 1\nps-t3 = ResourceOther\n"
                               "elif $mode == 2\nps-t3 = null\nendif", "Components-0-1 t=replacement.dds"),
                              ("ps-t3 = ResourceOwned\nif $mode == 1\nps-t3 = ResourceOther\n"
                               "elif $mode == 2\nps-t3 = null\nendif", "owned.dds"),
                              ("ps-t3 = ResourceSlot\nif $native_pass\nps-t3 = ResourceOther\nendif",
                               "Components-0-1 t=replacement.dds")):
        overrides = "" if "ps-t6" in binding else color_pass
        ini.write_text(text.replace("__BINDING__", binding) + "\n" + overrides, encoding="utf-8")
        context = ModLoadContext(str(mod), build_mod_ini_snapshot([str(ini)], str(mod)),
                                 asset_folders=[{"type": "WWMI", "path": str(root), "enabled": True}])
        payload = load_mod(context=context, geometry=GeometryBlob(),
                           texture_source=lambda _path, role: f"/texture/test/{role}")
        assert payload["asset_resolution"]["exact_draws"] == 2
        metadata.hydrate_textures(str(mod), payload, data={}, source=context.source)
        for ordinal, mesh in enumerate(payload["meshes"].values()):
            choices = payload["texture_pools"][mesh["texture_pool_id"]]
            asset_keys = {item["tex_key"] for item in choices if "::asset/" in item["tex_key"]}
            assert asset_keys == {asset_texture_key(str(root), str(asset / texture_file(ordinal, stem)))
                                  for stem in ("color", "map", "choice")}
            mod_default = selected and "if $mode" not in binding
            assert mesh["tex_key"] == ("diffuse::" + selected if mod_default else
                                       asset_texture_key(str(root), str(asset / texture_file(ordinal, "color"))))
            assert mesh.get("normal_data_key") == (None if mod_default else asset_texture_key(
                str(root), str(asset / texture_file(ordinal, "map")), "normal_data"))
            if "if $mode" in binding:
                for mode, expected in (("0", "diffuse::" + selected),
                                       ("1", "diffuse::Components-0-1 t=conflicting.dds"),
                                       ("2", asset_texture_key(str(root), str(asset / texture_file(ordinal, "color"))))):
                    key = next((rule["tex_key"] for rule in reversed(mesh["texture_variants"])
                                if visible(rule["conditions"], {"mode": mode})), mesh["tex_key"])
                    assert key == expected
        semantic = load_semantic_state(context)
        assert {key: mesh["tex_key"] for key, mesh in semantic["meshes"].items()} == {
            key: mesh["tex_key"] for key, mesh in payload["meshes"].items()}
        assert {key: mesh.get("texture_variants") for key, mesh in semantic["meshes"].items()} == {
            key: mesh.get("texture_variants") for key, mesh in payload["meshes"].items()}

@pytest.mark.parametrize(("labels", "expected"), [
    (["TextureSlot00", "TextureSlot01", "TextureSlot02", "Diffuse", "TextureSlot04"], {3: 3}),
    (["TextureSlot00", "Diffuse", "TextureSlot02"], {1: 1}),
    (["TextureSlot00", "Diffuse", "TextureSlot03"], {}),
    (["TextureSlot00", "TextureSlot01", "Diffuse"], {}),
    (["Diffuse", "TextureSlot01"], {}),
    (["TextureSlot00", "Diffuse", "TextureSlot02", "TextureSlot00Variant001",
      "TextureSlot01Variant001"], {1: 1}),
])
def test_labelled_slots_are_proven_only_between_gapless_named_neighbours(labels, expected):
    from app.assets.texture_rows import labelled_slots as _labelled_slots

    row = [[label, ".dds", f"{index:08x}", "x.dds"] for index, label in enumerate(labels)]
    assert _labelled_slots(row) == expected


_DIFFUSE_LABELS = [
    ("TextureSlot03", ["Diffuse"], "replacement.dds"),
    ("TextureSlot03", [], None),
    ("TextureSlot03Variant001", ["Diffuse"], None),
    ("TextureExtra01", ["Diffuse"], None),
    ("Diffuse", [], None),
]


@pytest.mark.parametrize("asset_type,component_metadata,label,role_marker,expected", [
    (asset_type, component, *label)
    for asset_type, component in (("GIMI", False), ("ZZMI", False), ("WWMI", True), ("NTE", True))
    for label in _DIFFUSE_LABELS[:2]
] + [
    (asset_type, component, *_DIFFUSE_LABELS[index])
    for asset_type, component, index in (
        ("GIMI", False, 2), ("ZZMI", False, 3), ("GIMI", False, 4),
        ("WWMI", True, 2), ("NTE", True, 3), ("WWMI", True, 4))
])
def test_only_metadata_proves_the_diffuse_slot(asset_type, component_metadata, label, role_marker, expected):
    from core.geometry.draw_call import SlotTextureBinding
    from app.assets.enrichment import _apply_slot_hashes, _texture_records

    entry = {
        "component_name": "Component01",
        "texture_hashes": [[[label, ".dds", "aaaaaaaa", None, *role_marker]]],
    }
    if component_metadata:
        entry["index_offset"] = 12
        raw = {"format": "mod-viewer", "vb0_hash": "11111111", "components": [entry]}
    else:
        entry.update(ib="11111111", object_indexes=[12], object_classifications=["A"])
        raw = [entry]

    binding = AssetComponentBinding(
        status="exact", range_status="exact", asset_type=asset_type,
        geometry_hash="11111111", first_index=12,
    )
    draw = DrawCall(slot_textures=[
        SlotTextureBinding(0, "ResourceAux", "auxiliary.dds"),
        SlotTextureBinding(3, "ResourceBase", "replacement.dds"),
    ])

    _apply_slot_hashes(draw, _texture_records(binding, raw))
    assert draw.texture_default("diffuse") == expected


@pytest.mark.parametrize("asset_type", ["ZZMI", "GIMI", "WWMI", "NTE", "FutureGame"])
def test_named_filter_replay_is_available_for_every_asset_layout(tmp_path, monkeypatch, asset_type):
    import numpy as np
    from app.assets import enrichment
    from core.textures.dhash import dhash_pixels
    from tests.support.dds_data import uncompressed_dds

    pixels = np.full((8, 9, 4), 255, dtype=np.uint8)
    pixels[..., :3] = np.linspace(255, 0, 9, dtype=np.uint8)[None, :, None]
    original = tmp_path / "original.dds"
    original.write_bytes(uncompressed_dds(pixels.tobytes(), width=9, height=8, dxgi_format=28))
    reference = dhash_pixels(pixels / 255.0, srgb=False)
    monkeypatch.setattr(enrichment, "_hash_evidence", lambda binding, cache: [
        TextureSemanticEvidence("diffuse", "aaaaaaaa", file_reference=str(original), slot=3)])
    binding = AssetComponentBinding(status="exact", component_status="exact", range_status="exact",
                                    asset_type=asset_type, root=str(tmp_path))
    draw = DrawCall(slot_textures=[
        SlotTextureBinding(-1, "ResourceFirst", "first.dds", filter="FilterOne",
                           filter_match=("rgba8_unorm", reference, 0.75), order=1),
        SlotTextureBinding(-1, "ResourceLast", "last.dds", filter="FilterTwo",
                           filter_match=("rgba8_unorm", reference, 0.75), order=2),
    ])

    enrichment.apply([{"draws": [draw]}], [[binding]], inventory={})

    assert draw.texture_default("diffuse") == "last.dds"
    assert [(row["filter"], row["slot"]) for row in draw.asset_slot_evidence if "filter" in row] == [
        ("FilterOne", 3), ("FilterTwo", 3)]


def test_filter_replay_shares_only_selector_results(monkeypatch):
    from app.assets import enrichment
    from core.geometry.draw_call import SlotTextureBinding

    calls = []

    def match(reference, candidates, *, format_name, confidence):
        calls.append((format_name, reference, confidence))
        return ((candidates[0][0],), 0) if reference else None

    monkeypatch.setattr(enrichment, "match_filter", match)
    hit = ("rgba8_unorm", 1, 0.75)
    miss = ("rgba8_unorm", 0, 0.75)
    writes = [
        SlotTextureBinding(-1, resource, filter=name, filter_match=selector,
                           conditions=((("$state", state),),))
        for state, (resource, name, selector) in enumerate([
            ("First", "FilterA", hit), ("Missing", "FilterB", miss),
            (None, "FilterA", hit), ("Last", "FilterC", hit)])]
    for slot in (1, 4):
        evidence = [TextureSemanticEvidence(None, "aaaaaaaa", file_reference="sample.dds", slot=slot)]
        resolve = enrichment._filter_resolver(evidence)
        for history in (writes[:2], writes):
            bindings, diagnostics = enrichment._filter_slot_bindings(DrawCall(slot_textures=history), resolve)
            assert [(b.slot, b.resource, b.conditions) for b in bindings] == [
                (slot, w.resource, w.conditions) for w in history if w.filter_match == hit]
            assert [d["filter"] for d in diagnostics] == [w.filter for w in history]
            assert diagnostics[1]["unresolved"]
    assert calls == [hit, miss, hit, miss]


def test_filter_slots_resolve_onto_metadata_slots_by_runtime_dhash_replay(tmp_path):
    import numpy as np
    from core.geometry.draw_call import SlotTextureBinding
    from core.textures.dhash import dhash_pixels
    from app.assets.enrichment import _apply_slot_hashes, _filter_resolver, _filter_slot_bindings
    from tests.support.dds_data import uncompressed_dds

    def texture(name, columns):
        pixels = np.ones((8, 9, 4))
        pixels[..., :3] = np.asarray(columns, dtype=float)[None, :, None]
        data = (pixels * 255).round().astype(np.uint8)
        (tmp_path / name).write_bytes(uncompressed_dds(data.tobytes(), width=9, height=8, dxgi_format=28))
        return str(tmp_path / name), dhash_pixels(data / 255.0, srgb=False)

    color, color_hash = texture("color.dds", np.linspace(1, 0, 9))
    mask, mask_hash = texture("mask.dds", [1, 0, 1, 0, 1, 0, 1, 0, 1])
    evidence = [TextureSemanticEvidence("diffuse", "aaaaaaaa", file_reference=color, slot=0),
                TextureSemanticEvidence(None, "bbbbbbbb", file_reference=mask, slot=1),
                TextureSemanticEvidence(None, "bbbbbbbb", file_reference=mask, slot=4),
                # Variant/extra rows prove no slot and never take part.
                TextureSemanticEvidence(None, "cccccccc", file_reference=color)]

    def bound(name, dhash_value, resource, file, format_name="rgba8_unorm", confidence=0.75):
        return SlotTextureBinding(-1, resource, file, filter=name,
                                  filter_match=(format_name, dhash_value, confidence))

    draw = DrawCall(slot_textures=[
        # Within the default 16-bit limit of the colour texture only.
        bound("FilterColor", color_hash ^ 0b111, "ResourceColor", "c=0 f=R8G8B8A8_UNORM t=x d=y.dds"),
        bound("FilterMask", mask_hash, "ResourceMask", "mask-new.dds"),
        bound("FilterFormat", color_hash, "ResourceWrong", "wrong.dds", format_name="bc7_unorm"),
        bound("FilterFar", ~color_hash & ((1 << 64) - 1), "ResourceFar", "far.dds"),
    ])
    slots, diagnostics = _filter_slot_bindings(draw, _filter_resolver(evidence))

    # A tie (one hash at two proven slots) binds both slots, as the runtime does.
    assert [(item.slot, item.resource, item.texture_hashes) for item in slots] == [
        (0, "ResourceColor", ("aaaaaaaa",)), (1, "ResourceMask", ("bbbbbbbb",)),
        (4, "ResourceMask", ("bbbbbbbb",))]
    assert [(item["filter"], item.get("dhash_distance"), item.get("unresolved"))
            for item in diagnostics] == [
        ("FilterColor", 3, None), ("FilterMask", 0, None), ("FilterMask", 0, None),
        ("FilterFormat", None, True), ("FilterFar", None, True)]
    _apply_slot_hashes(draw, evidence, slot_textures=[*draw.slot_textures, *slots])
    assert draw.texture_default("diffuse") == "c=0 f=R8G8B8A8_UNORM t=x d=y.dds"
    # Unresolved Filter bindings never reach role selection on their own.
    plain = DrawCall(slot_textures=list(draw.slot_textures))
    _apply_slot_hashes(plain, evidence)
    assert plain.texture_default("diffuse") is None


@pytest.mark.parametrize(("name", "ordinals"), [
    ("Components-0-4 t=aaaaaaaa.dds", {0, 4}),
    ("c=2-6 f=BC3_UNORM_SRGB t=a0a0a0a0 d=0123456789abcdef.dds", {2, 6}),
    ("Body c=1 f=BC7_UNORM t=a0a0a0a0 d=0123456789abcdef Alt.png", {1}),
    ("abc=1 f=BC7_UNORM t=a0a0a0a0 d=0123456789abcdef.dds", None),
    ("c=1 f=BC7_UNORM t=a0a0a0a0.dds", None),
    ("c=1 f=BC7_UNORM t=a0a0a0a0 d=0123456789abcdef.txt", None),
])
def test_component_texture_names_read_both_wwmi_exporter_shapes(name, ordinals):
    from app.assets.component_texture_names import texture_component_ordinals

    assert texture_component_ordinals(name) == (frozenset(ordinals) if ordinals else None)


@pytest.mark.parametrize(("files", "expected"), [
    (["first.dds", "aaaaaaaa.dds"], "aaaaaaaa.dds"),
    (["first.dds", "second.dds"], "first.dds"),
])
def test_conflicting_unconditional_diffuse_routes_keep_the_likely_or_first(files, expected):
    from core.geometry.draw_call import SlotTextureBinding
    from app.assets.enrichment import _apply_slot_hashes

    draw = DrawCall(slot_textures=[
        SlotTextureBinding(3, f"Resource{index}", name) for index, name in enumerate(files)])
    _apply_slot_hashes(draw, [TextureSemanticEvidence("diffuse", "aaaaaaaa", slot=3)])
    assert draw.texture_default("diffuse") == expected
    assert draw.texture_variants == []


@pytest.mark.parametrize(("name", "authored", "directory", "ordinal", "expected"), [
    ("Components-4 t=aaaaaaaa.dds", False, "Asset01/11111111", 4, True),
    ("Components-0-4 t=aaaaaaaa.dds", False, "Asset01/11111111", 4, True),
    ("Components-3 t=aaaaaaaa.dds", False, "Asset01/11111111", 4, False),
    ("Components-4 t=aaaaaaaa.dds", False, "Asset01/22222222", 4, False),
    ("Components-3 t=aaaaaaaa.dds", True, "Asset01/11111111", 4, True),
    ("Components-4 t=aaaaaaaa.txt", True, "Asset01/11111111", 4, False),
    ("../../Components-4 t=aaaaaaaa.dds", True, "Asset01/11111111", 4, False),
])
def test_metadata_texture_file_is_one_rule_for_asset_and_mod_loading(
        tmp_path, name, authored, directory, ordinal, expected):
    from app.assets.textures import metadata_texture_file

    root = tmp_path / "assets"
    reference = os.path.normpath(str(root / "Asset01" / "11111111" / name))
    result = metadata_texture_file(
        reference, authored=authored, ordinal=ordinal,
        directory=str(root / directory), asset_dir=str(root / "Asset01"))
    assert bool(result) is expected


@pytest.mark.parametrize("reference", ["missing.dds", "../Other/color.dds", "../../../outside.dds",
                                       "C:/outside.dds", "Components-1 t=aaaaaaaa.dds", "", None])
def test_compact_wwmi_invalid_reference_never_uses_legacy_name(tmp_path, reference):
    mod = tmp_path / "mod"
    mod.mkdir()
    root = tmp_path / "assets"
    asset = root / "Asset01" / "11111111"
    asset.mkdir(parents=True)
    (asset / "Components-0 t=aaaaaaaa.dds").write_bytes(b"own candidate")
    (asset / "Components-1 t=aaaaaaaa.dds").write_bytes(b"other component")
    other = asset.parent / "Other"
    other.mkdir()
    (other / "color.dds").write_bytes(b"other object")
    (tmp_path / "outside.dds").write_bytes(b"outside root")
    (asset / "Metadata.json").write_text(json.dumps({
        "format": "mod-viewer", "vb0_hash": "11111111", "components": [{
            "component_name": "Part", "index_offset": 0, "index_count": 3,
            "texture_hashes": [[["Diffuse", ".dds", "aaaaaaaa", reference]]]}, {
            "component_name": "OtherPart", "index_offset": 3, "index_count": 3,
            "texture_hashes": [[["Diffuse", ".dds", "aaaaaaaa", "Components-1 t=aaaaaaaa.dds"]]]}]}), encoding="utf-8")
    binding = AssetComponentBinding(
        status="exact", component_status="exact", range_status="exact", asset_type="WWMI",
        root=str(root), asset="Asset01", metadata="Asset01/11111111/Metadata.json",
        geometry_hash="11111111", first_index=0, classification="Part", component_name="Part", component_ordinal=0)
    draw = DrawCall()
    other_draw = DrawCall()
    other_binding = replace(binding, first_index=3, component_ordinal=1,
                            classification="OtherPart", component_name="OtherPart")
    parsed = SimpleNamespace(groups=[{"name": "Component0", "draws": [draw, other_draw]}],
                             resource_files=[], texture_override_indexes=[],
                             game=SimpleNamespace(game="wuwa"))
    context = SimpleNamespace(mod_dir=str(mod), source=DirectoryModSource(mod))
    _apply_texture_enrichment(parsed, context, [[binding, other_binding]], complete_index=True)
    assert not draw.asset_texture_defaults
    assert other_draw.asset_texture_defaults["diffuse"]["path"] == str(asset / "Components-1 t=aaaaaaaa.dds")


def test_asset_defaults_share_picker_candidates_with_blank_component_metadata(
        tmp_path, monkeypatch):
    mod = tmp_path / "mod"
    mod.mkdir()
    _write_geometry(mod)
    (mod / "owned.dds").write_bytes(b"mod texture")
    root = tmp_path / "assets"
    asset = root / "Asset07"
    asset.mkdir(parents=True)
    roles = ("Diffuse", "NormalMap", "LightMap")
    record = {
        "component_name": "", "ib": "10101010", "object_indexes": [0, 3],
        "object_classifications": ["Head", "Body"],
        "texture_hashes": [
            [[role, ".dds", f"{number * 0x11111111:08x}"]
             for number, role in enumerate(roles, 1)],
            [["Diffuse", ".dds", "44444444"]]],
    }
    metadata_path = asset / "hash.json"
    metadata_path.write_text(json.dumps([record]), encoding="utf-8")
    for filename in [*(f"Asset07Head{role}.dds" for role in roles),
                     "Asset07BodyDiffuse.dds", "Asset07FaceHeadDiffuse.dds",
                     "Asset07EffectHeadDiffuse.dds", "Asset07HeadChoice.dds",
                     "Asset07DetailHeadDiffuse.dds"]:
        (asset / filename).write_bytes(b"asset texture")
    unrelated = root / "Unrelated"
    unrelated.mkdir()
    (unrelated / "Asset07HeadDiffuse.dds").write_bytes(b"unrelated texture")
    index = asset_index.build_index("GIMI", str(root))
    monkeypatch.setattr(asset_index, "load_index", lambda *_args: index)
    monkeypatch.setattr("app.mods.analysis.resolve_game_detection", lambda *_args: GameDetection(
        game="genshin", runtime="gimi", texture_api="gimi", confidence="high", scores={}))

    def no_decode(*_args, **_kwargs):
        raise AssertionError("Candidate association must not decode textures")

    monkeypatch.setattr("core.textures.classifier.classify_dds", no_decode)
    monkeypatch.setattr("core.textures.pipeline._open_texture_image", no_decode)
    text = ""
    for component, first, diffuse in (("Head", 0, "__HEAD_BINDING__"),
                                       ("Body", 3, r"Resource\GIMI\Diffuse = ResourceOwned"),
                                       ("DetailHead", 0, "")):
        text += f"""[TextureOverrideAsset07{component}]
hash = 10101010
match_first_index = {first}
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
{diffuse}
drawindexed = 3,0,0
"""
    text += "[ResourceOwned]\nfilename = owned.dds\n"
    text += standard_component_resources(position_file="p.buf", texcoord_file="t.buf", ib_file="i.buf")
    ini = mod / "mod.ini"

    def load(head_binding=""):
        ini.write_text(text.replace("__HEAD_BINDING__", head_binding), encoding="utf-8")
        context = ModLoadContext(str(mod), build_mod_ini_snapshot([str(ini)], str(mod)),
                                 asset_folders=[{"type": "GIMI", "path": str(root), "enabled": True}])
        payload = load_mod(context=context, geometry=GeometryBlob(),
                           texture_source=lambda _path, role: f"/texture/test/{role}")
        assert not payload.get("error")
        assert payload["asset_resolution"]["exact_draws"] == 3
        semantic = load_semantic_state(context)["meshes"]["Asset07Head-1"]
        head = payload["meshes"]["Asset07Head-1"]
        assert semantic["tex_key"] == head["tex_key"]
        metadata.hydrate_textures(str(mod), payload, data={}, source=context.source)
        assert payload["meshes"]["Asset07Body-1"]["tex_key"] == "diffuse::owned.dds"
        detail = payload["meshes"]["Asset07DetailHead-1"]
        assert detail["tex_key"] == asset_texture_key(
            str(root), str(asset / "Asset07DetailHeadDiffuse.dds"))
        choices = payload["texture_pools"][head["texture_pool_id"]]
        assert all("FaceHead" not in item["file"] and "EffectHead" not in item["file"]
                   and "DetailHead" not in item["file"] and "Unrelated" not in item["file"]
                   for item in choices)
        return head, choices

    diffuse_key = asset_texture_key(str(root), str(asset / "Asset07HeadDiffuse.dds"))
    head, choices = load()
    assert head["tex_key"] == diffuse_key
    assert diffuse_key in {item["tex_key"] for item in choices}
    assert any(item["file"].endswith("Asset07HeadChoice.dds") for item in choices)
    for role, suffix in (("normal_map", "NormalMap"), ("light_map", "LightMap")):
        assert head[role + "_key"] == asset_texture_key(
            str(root), str(asset / f"Asset07Head{suffix}.dds"), role)

    duplicate = asset / "variants" / "Asset07HeadDiffuse.dds"
    duplicate.parent.mkdir()
    duplicate.write_bytes(b"alternate asset texture")
    head, choices = load()
    assert head["tex_key"] is None
    assert {diffuse_key, asset_texture_key(str(root), str(duplicate))} <= {
        item["tex_key"] for item in choices}
    duplicate.unlink()
    head, _choices = load(r"Resource\GIMI\Diffuse = ResourceOwned")
    assert head["tex_key"] == "diffuse::owned.dds"
    assert not head.get("normal_map_key") and not head.get("light_map_key")

    record["component_name"] = "   "
    record["texture_hashes"][0] = [item for item in record["texture_hashes"][0]
                                   if item[0] != "NormalMap"]
    metadata_path.write_text(json.dumps([record]), encoding="utf-8")
    head, choices = load()
    assert head["tex_key"] == diffuse_key
    assert not head.get("normal_map_key")
    assert any(item["file"].endswith("Asset07HeadNormalMap.dds") for item in choices)


def test_shared_asset_diffuse_keeps_check_scope_implicit_compatibility_and_range_fallback(
        tmp_path, monkeypatch):
    mod = tmp_path / "mod"
    mod.mkdir()
    _write_geometry(mod)
    names = ("PartA", "PartB", "PartC")
    colors = [f"color-{value:02}.dds" for value in range(21)]
    for filename in [*colors, "normal.dds", "normal-base.dds", "normal-alt.dds"]:
        (mod / filename).write_bytes(b"synthetic texture")
    text = "[Constants]\nglobal persist $style = 0\n"
    text += "[KeyStyle]\nkey = x\ntype = cycle\n$style = " + ",".join(map(str, range(21))) + "\n"
    for name, geometry_hash, first in zip(names, ("10101010", "10101010", "20202020"), (0, 3, 0)):
        normal_history = "ps-t7 = ResourceMapBase\n" if name == "PartC" else ""
        if normal_history:
            for value in range(14, 21):
                normal_history += f"if $style == {value}\nps-t7 = ResourceMapAlternate\nendif\n"
        text += f"""[TextureOverride{name}]
hash = {geometry_hash}
match_first_index = {first}
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
{"__NORMAL_BINDING__" if name == "PartC" else ""}
{normal_history}
run = CommandListDraw {name}
[CommandListDraw {name}]
drawindexed = 3,0,0
"""
    text += standard_component_resources(position_file="p.buf", texcoord_file="t.buf", ib_file="i.buf")
    text += "[ResourceNormal]\nfilename = normal.dds\n"
    text += """[ResourceMapBase]
filename = normal-base.dds
[ResourceMapAlternate]
filename = normal-alt.dds
[Resource_20202020_1_22222222_Slot_NormalMap]
filename = normal-base.dds
"""
    override = "[TextureOverrideColor]\nhash = 11111111\nthis = ResourceColor0\n"
    for value in range(1, 21):
        override += f"if $style == {value}\nthis = ResourceColor{value}\nendif\n"
    for value, filename in enumerate(colors):
        text += f"[ResourceColor{value}]\nfilename = {filename}\n"
    root = tmp_path / "assets"
    asset = root / "Asset01"
    asset.mkdir(parents=True)
    (asset / "hash.json").write_text(json.dumps([
        {"component_name": "Component01", "ib": "10101010", "object_indexes": [0, 3],
         "object_classifications": ["A", "B"], "texture_hashes": [
             [["Diffuse", ".dds", "11111111"], ["NormalMap", ".dds", "22222222"]],
             [["Diffuse", ".dds", "11111111"], ["NormalMap", ".dds", "22222222"]]]},
        {"component_name": "Component02", "ib": "20202020", "object_indexes": [0],
         "object_classifications": ["A"],
         "texture_hashes": [[["Diffuse", ".dds", "11111111"], ["NormalMap", ".dds", "22222222"]]]},
    ]), encoding="utf-8")
    originals = [asset / f"Asset01{component}Diffuse.dds"
                 for component in ("Component01A", "Component01B", "Component02A")]
    for path in originals:
        path.write_bytes(b"shared original")
        path.with_name(path.name.replace("Diffuse", "NormalMap")).write_bytes(b"original normal")
    index = asset_index.build_index("ZZMI", str(root))
    monkeypatch.setattr(asset_index, "load_index", lambda *_args: index)
    monkeypatch.setattr("app.mods.analysis.resolve_game_detection", lambda *_args: GameDetection(
        game="zzz", runtime="unknown", texture_api="zzmi", confidence="high", scores={}))
    path = mod / "mod.ini"
    # Adding an unrelated slot reference cannot claim another draw's diffuse.
    for normal_binding, replacements in (("", override), ("ps-t4 = ResourceNormal", override),
                                         ("ps-t3 = ResourceNormal\nchecktextureoverride = ps-t3", override),
                                         ("run = CommandListSkinTexture\nps-t4 = ResourceNormal", override),
                                         ("ps-t4 = ResourceNormal", "")):
        path.write_text(text.replace("__NORMAL_BINDING__", normal_binding) + replacements, encoding="utf-8")
        context = ModLoadContext(str(mod), build_mod_ini_snapshot([str(path)], str(mod)),
                                 asset_folders=[{"type": "ZZMI", "path": str(root), "enabled": True}])
        payload = load_mod(context=context, geometry=GeometryBlob(),
                           texture_source=lambda _path, role: f"/texture/test/{role}")
        assert not payload.get("error")
        metadata.hydrate_textures(str(mod), payload, data={}, source=context.source)
        assert payload["asset_resolution"]["exact_draws"] == 3
        assert set(payload["controls"]["toggles"]) == {"KeyStyle"}
        for name, original in zip(names, originals):
            mesh = payload["meshes"][name + "-1"]
            explicit_check = "SkinTexture" in normal_binding or "checktextureoverride" in normal_binding
            replaced = bool(replacements) and (not explicit_check or
                                               ("SkinTexture" in normal_binding and name == "PartC"))
            assert mesh["tex_key"] == ("diffuse::" + colors[0] if replaced
                                       else asset_texture_key(str(root), str(original)))
            pool = payload["texture_pools"][mesh["texture_pool_id"]]
            assert asset_texture_key(str(root), str(original)) in {item["tex_key"] for item in pool}
            if replacements:
                assert {"diffuse::" + color for color in colors} <= {item["tex_key"] for item in pool}
            if replaced:
                for value, color in enumerate(colors):
                    assert next(rule["tex_key"] for rule in reversed(mesh["texture_variants"])
                                if visible(rule["conditions"], {"style": str(value)})) == "diffuse::" + color
            else:
                assert not mesh.get("texture_variants")
            if name == "PartC":
                assert mesh["normal_map_key"] == "normal_map::normal-base.dds"
                for value in range(21):
                    expected = "normal_map::normal-" + ("base" if value < 14 else "alt") + ".dds"
                    assert next(rule["tex_key"] for rule in reversed(mesh["normal_map_variants"])
                                if visible(rule["conditions"], {"style": str(value)})) == expected
                if "ResourceNormal" in normal_binding:
                    assert "diffuse::normal.dds" in {item["tex_key"] for item in pool}
            elif explicit_check:
                original_normal = original.with_name(original.name.replace("Diffuse", "NormalMap"))
                assert mesh["normal_map_key"] == asset_texture_key(
                    str(root), str(original_normal), "normal_map")
                assert not mesh.get("normal_map_variants")
    # A matching filename and descriptive name alone cannot prove the role.
    path.write_text((text + override).replace("20202020_1_22222222_Slot", "10101010_1_22222222_Slot")
                    .replace("__NORMAL_BINDING__", "run = CommandListSkinTexture"), encoding="utf-8")
    context = ModLoadContext(str(mod), build_mod_ini_snapshot([str(path)], str(mod)),
                             asset_folders=[{"type": "ZZMI", "path": str(root), "enabled": True}])
    unproven = load_mod(context=context, geometry=GeometryBlob(),
                        texture_source=lambda _path, role: f"/texture/test/{role}")
    assert not unproven.get("error")
    assert not unproven["meshes"]["PartC-1"].get("normal_map_key")
    assert not unproven["meshes"]["PartC-1"].get("normal_map_variants")


@pytest.mark.parametrize("namespace", ["RabbitFX", "WWMI", "GIMI", "ZZMI"])
@pytest.mark.parametrize("native_binding", [False, True], ids=["asset", "native-slot"])
def test_null_texture_assignments_restore_asset_material(
        tmp_path, monkeypatch, namespace, native_binding):
    mod = tmp_path / "mod"
    mod.mkdir()
    _write_geometry(mod)
    (mod / "i.buf").write_bytes(struct.pack("<6I", 0, 1, 2, 0, 2, 1))
    for name in ("color-base", "color-alt", "normal-base", "native-diffuse", "native-normalmap"):
        (mod / (name + ".dds")).write_bytes(b"synthetic texture")
    root = tmp_path / "assets"
    asset = root / "Asset01" / "10101010"
    asset.mkdir(parents=True)
    references = [[role, ".dds", value, f"Components-0 t={value}.dds"]
                  for role, value in (("Diffuse", "11111111"), ("NormalMap", "22222222"),
                                      ("LightMap", "33333333"), ("MaterialMap", "44444444"))]
    (asset / "Metadata.json").write_text(json.dumps({
        "format": "mod-viewer", "vb0_hash": "10101010", "components": [{
            "component_name": "Component01", "classification": "A", "index_offset": 0,
            "index_count": 6, "texture_hashes": [references]}]}), encoding="utf-8")
    for entry in references:
        (asset / entry[3]).write_bytes(b"original texture")
    index = asset_index.build_index("WWMI", str(root))
    monkeypatch.setattr(asset_index, "load_index", lambda *_args: index)
    monkeypatch.setattr("app.mods.analysis.resolve_game_detection", lambda *_args: GameDetection(
        game="wuwa", runtime="rabbitfx", texture_api="rabbitfx", confidence="high", scores={}))
    native = "ps-t3 = ResourceNativeDiffuse\nps-t4 = ResourceNativeNormalMap" if native_binding else ""
    text = rf"""[Constants]
global persist $mode = 0
[KeyMode]
key = x
type = cycle
$mode = 0,1,2,3
[TextureOverrideComponent01]
hash = 10101010
match_first_index = 0
match_index_count = 6
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
{native}
Resource\{namespace}\Diffuse = ref ResourceColorBase
Resource\{namespace}\NormalMap = ref ResourceNormalBase
Resource\{namespace}\LightMap = ref ResourceNormalBase
Resource\{namespace}\MaterialMap = ref ResourceNormalBase
if $mode == 1
Resource\{namespace}\Diffuse = null
Resource\{namespace}\NormalMap = null
Resource\{namespace}\LightMap = null
Resource\{namespace}\MaterialMap = null
elif $mode == 2
Resource\{namespace}\Diffuse = ref ResourceColorAlternate
Resource\{namespace}\NormalMap = null
Resource\{namespace}\LightMap = null
Resource\{namespace}\MaterialMap = null
endif
drawindexed = 3,0,0
run = CommandListClear
drawindexed = 3,3,0
[CommandListClear]
Resource\{namespace}\Diffuse = null
Resource\{namespace}\NormalMap = null
Resource\{namespace}\LightMap = null
Resource\{namespace}\MaterialMap = null
[ResourceColorBase]
filename = color-base.dds
[ResourceColorAlternate]
filename = color-alt.dds
[ResourceNormalBase]
filename = normal-base.dds
[ResourceNativeDiffuse]
filename = native-diffuse.dds
[ResourceNativeNormalMap]
filename = native-normalmap.dds
""" + standard_component_resources(position_file="p.buf", texcoord_file="t.buf", ib_file="i.buf")
    path = mod / "mod.ini"
    path.write_text(text, encoding="utf-8")
    context = ModLoadContext(str(mod), build_mod_ini_snapshot([str(path)], str(mod)),
                             asset_folders=[{"type": "WWMI", "path": str(root), "enabled": True}])
    payload = load_mod(context=context, geometry=GeometryBlob(),
                       texture_source=lambda _path, role: f"/texture/test/{role}")
    assert not payload.get("error")
    refreshed = load_semantic_state(context)
    assert len(payload["meshes"]) == 2
    for ordinal, (key, mesh) in enumerate(payload["meshes"].items()):
        for field, variants, role, filename, reference in (
                ("tex_key", "texture_variants", "diffuse", "color-base.dds", references[0][3]),
                ("normal_data_key", "normal_data_variants", "normal_data", "normal-base.dds", references[1][3]),
                ("light_map_key", "light_map_variants", "light_map", "normal-base.dds", references[2][3]),
                ("material_map_key", "material_map_variants", "material_map", "normal-base.dds", references[3][3])):
            assert refreshed["meshes"][key].get(field) == mesh.get(field)
            assert refreshed["meshes"][key].get(variants) == mesh.get(variants)
            original = asset_texture_key(str(root), str(asset / reference), role)
            for value in range(4):
                effective = next((rule["tex_key"] for rule in reversed(mesh.get(variants, []))
                                  if visible(rule["conditions"], {"mode": str(value)})), mesh.get(field))
                if ordinal == 1 or value == 1:
                    expected = original
                elif value == 2:
                    expected = "diffuse::color-alt.dds" if role == "diffuse" else None
                else:
                    expected = role + "::" + filename
                assert effective == expected, (ordinal, role, value)


def test_slot_material_lifecycle_keeps_native_defaults_replacements_and_null(tmp_path, monkeypatch):
    mod = tmp_path / "mod"
    mod.mkdir()
    _write_geometry(mod)
    for name in ("color-base", "color-alt", "data-base", "data-alt"):
        (mod / (name + ".dds")).write_bytes(b"synthetic texture")
    root = tmp_path / "assets"
    asset = root / "Asset01"
    asset.mkdir(parents=True)
    roles = ("Diffuse", "NormalMap", "LightMap")
    (asset / "hash.json").write_text(json.dumps([{
        "component_name": "Component01", "ib": "10101010", "object_indexes": [0],
        "object_classifications": ["A"], "texture_hashes": [[
            [role, ".dds", f"{value * 0x11111111:08x}"] for value, role in enumerate(roles, 1)]]
    }]), encoding="utf-8")
    for role in roles:
        (asset / f"Asset01Component01A{role}.dds").write_bytes(b"original")
    index = asset_index.build_index("ZZMI", str(root))
    monkeypatch.setattr(asset_index, "load_index", lambda *_args: index)
    monkeypatch.setattr("app.mods.analysis.resolve_game_detection", lambda *_args: GameDetection(
        game="zzz", runtime="unknown", texture_api="zzmi", confidence="high", scores={}))
    text = """[Constants]
global persist $mode = 0
[KeyMode]
key = x
type = cycle
$mode = 0,1,2,3
[TextureOverrideComponent01]
hash = 10101010
match_first_index = 0
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
__BASE__
if $mode == 1
ps-t5 = ResourceColorBase
ps-t8 = ResourceDataBase
elif $mode == 2
ps-t5 = ResourceColorAlternate
ps-t8 = ResourceDataAlternate
elif $mode == 3
ps-t5 = null
ps-t8 = null
endif
drawindexed = 3,0,0
[ResourceColorBase]
filename = color-base.dds
[ResourceColorAlternate]
filename = color-alt.dds
[ResourceDataBase]
filename = data-base.dds
[ResourceDataAlternate]
filename = data-alt.dds
[Resource_10101010_1_11111111_Slot_Diffuse]
filename = color-base.dds
[Resource_10101010_1_22222222_Slot_NormalMap]
filename = data-base.dds
""" + standard_component_resources(position_file="p.buf", texcoord_file="t.buf", ib_file="i.buf")
    path = mod / "mod.ini"
    for base, branches in (("ps-t5 = ResourceColorBase\nps-t8 = ResourceDataBase", True),
                           ("", True), ("", False)):
        current = text.replace("__BASE__", base)
        if not branches:
            current = current.replace("elif $mode == 2\nps-t5 = ResourceColorAlternate\nps-t8 = ResourceDataAlternate\n"
                                      "elif $mode == 3\nps-t5 = null\nps-t8 = null\n", "")
        path.write_text(current, encoding="utf-8")
        context = ModLoadContext(str(mod), build_mod_ini_snapshot([str(path)], str(mod)),
                                 asset_folders=[{"type": "ZZMI", "path": str(root), "enabled": True}])
        payload = load_mod(context=context, geometry=GeometryBlob(),
                           texture_source=lambda _path, role: f"/texture/test/{role}")
        assert not payload.get("error")
        mesh = payload["meshes"]["Component01-1"]
        refreshed = load_semantic_state(context)
        assert set(payload["controls"]["toggles"]) == {"KeyMode"}
        assert refreshed["controls"] == payload["controls"]
        semantic = refreshed["meshes"]["Component01-1"]
        for field, role, filename in (("tex_key", "diffuse", "color"),
                                       ("normal_map_key", "normal_map", "data"),
                                       ("light_map_key", "light_map", None)):
            variants = "texture_variants" if role == "diffuse" else role + "_variants"
            assert semantic.get(field) == mesh.get(field)
            assert semantic.get(variants) == mesh.get(variants)
            for value in range(4):
                effective = next((rule["tex_key"] for rule in reversed(mesh.get(variants, []))
                                  if visible(rule["conditions"], {"mode": str(value)})), mesh.get(field))
                if ((not base and (value == 0 or (not branches and value != 1)))
                        or (branches and value == 3)):
                    suffix = {"diffuse": "Diffuse", "normal_map": "NormalMap", "light_map": "LightMap"}[role]
                    expected = asset_texture_key(str(root), str(asset / f"Asset01Component01A{suffix}.dds"), role)
                else:
                    expected = (role + "::" + filename + ("-alt.dds" if value == 2 else "-base.dds")
                                if filename and value != 3 else None)
                assert effective == expected, (base, role, value)


@pytest.mark.parametrize("archived", [False, True], ids=["directory", "zip"])
def test_cross_ini_candidates_keep_branch_references_manual_and_source_local(
        tmp_path, monkeypatch, archived):
    named = "Textures/Components-2 t=aaaaaaaa.dds"
    foreign = "nested/Textures/Components-2 t=bbbbbbbb.dds"
    shared = "Textures/Components-0-2 t=shared.dds"
    root_ini = f"""[TextureOverrideComponent2]
hash = 12345678
ib = ResourceIB
vb0 = ResourcePosition
vb1 = ResourceTexcoord
Resource\\WWMI\\Diffuse = ref ResourceExisting
if ps-t0->format == 98
    ps-t0 = ref ResourceChoice
elif ps-t0->format == 99
    ps-t0 = ref ResourceAlternateChoice
endif
run = CommandListExtraTextures
ps-t3 = null
drawindexed = 3, 0, 0
[CommandListExtraTextures]
ps-t3 = ref ResourceExtraChoice
ps-t4 = ref resourcechoice
ps-t5 = ref ResourceUnsafeChoice
ps-t6 = ref ResourceBuffer
ps-t7 = ref ResourceMissingChoice
[ResourceChoice]
filename = Textures/map-01.dds
[ResourceAlternateChoice]
filename = Textures/map-02.dds
[ResourceExtraChoice]
filename = Textures/map-03.dds
[ResourceUnsafeChoice]
filename = ../../outside.dds
[ResourceBuffer]
filename = p.buf
[ResourceMissingChoice]
filename = missing.dds
[ResourceIB]
filename = i.buf
format = DXGI_FORMAT_R32_UINT
[ResourcePosition]
filename = p.buf
stride = 12
[ResourceTexcoord]
filename = t.buf
stride = 8
[ResourceExisting]
filename = existing.dds
[ResourceTexture]
filename = {named}
[ResourceShared]
filename = {shared}
[TextureOverrideRootSkin]
hash = aaaaaaaa
this = ResourceTexture
"""
    texture_ini = """[Constants]
global persist $variant = 0
[KeyVariant]
key = x
type = cycle
$variant = 0,1
[TextureOverrideSkin]
hash = aaaaaaaa
if $variant == 0
    this = ResourceTexture
else
    this = ResourceAlternate
endif
[ResourceTexture]
filename = custom_skin.png
[ResourceAlternate]
filename = ../alternate/custom_skin.png
[ResourceComponent]
filename = Textures/Components-2 t=bbbbbbbb.dds
[ResourceShared]
filename = ../Textures/Components-0-2 t=shared.dds
[ResourceWrongComponent]
filename = Textures/Components-3 t=cccccccc.dds
[ResourceMissing]
filename = Textures/Components-2 t=missing.dds
[ResourceChoice]
filename = sibling-map.dds
"""
    files = {
        "Body.ini": root_ini,
        "nested/Textures.ini": texture_ini,
        "DISABLED-textures.ini": (
            "[ResourceDisabled]\nfilename = Components-2 t=disabled.dds\n"),
        named: b"synthetic", foreign: b"synthetic", shared: b"synthetic",
        "nested/custom_skin.png": b"synthetic",
        "alternate/custom_skin.png": b"synthetic",
        "nested/Textures/Components-3 t=cccccccc.dds": b"synthetic",
        "Textures/Components-2 t=loose.dds": b"undeclared",
        "Components-2 t=disabled.dds": b"inactive",
        "existing.dds": b"synthetic",
        **{f"Textures/map-{index:02d}.dds": b"synthetic"
           for index in range(1, 4)},
        "nested/sibling-map.dds": b"unrelated",
        "p.buf": struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0),
        "t.buf": struct.pack("<6f", 0, 0, 1, 0, 0, 1),
        "i.buf": struct.pack("<3I", 0, 1, 2),
    }
    if archived:
        mod = tmp_path / "mod.zip"
        with zipfile.ZipFile(mod, "w") as archive:
            for name, data in files.items():
                archive.writestr("Wrapped/" + name, data)
        source = ZipModSource(mod)
    else:
        mod = tmp_path / "mod"
        for name, data in files.items():
            path = mod / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data.encode() if isinstance(data, str) else data)
        source = DirectoryModSource(mod)
    inis = discover_ini_paths(str(mod), source=source)
    assert [source.logical_path(path) for path in inis] == [
        "Body.ini", "nested/Textures.ini"]
    with patch.object(draw_scan, "_collect_texture_override_index",
                      wraps=draw_scan._collect_texture_override_index) as collect:
        parsed = analyze_mod_inis(inis, str(mod), source=source)
    assert collect.call_count == len(inis)
    assert len(parsed.groups) == 1
    assert len(parsed.texture_override_indexes) == 2
    group = parsed.groups[0]
    assert group["_texture_override_index"] is parsed.texture_override_indexes[0]
    resolved = [
        [item.file.replace("\\", "/")
         for item in index.replacements_by_hash["aaaaaaaa"]]
        for index in parsed.texture_override_indexes]
    assert resolved == [
        [named], ["nested/custom_skin.png", "alternate/custom_skin.png"]]

    assets = tmp_path / "assets"
    matched = assets / "Asset01"
    matched.mkdir(parents=True)
    asset_file = matched / "Components-2 t=aaaaaaaa.dds"
    asset_file.write_bytes(b"synthetic asset")
    (matched / "unrelated_cccccccc.dds").write_bytes(b"unrelated asset")
    (matched / "Metadata.json").write_text("{}", encoding="utf-8")
    (matched / "TextureUsage.json").write_text(json.dumps({
        "Component 2": {"ps-t0": ["aaaaaaaa-vs=12345678-ps=87654321"]},
    }), encoding="utf-8")
    binding = AssetComponentBinding(
        status="exact", component_status="exact", range_status="exact",
        asset_type="WWMI", root=str(assets), asset="Asset01",
        component_ordinal=2, metadata="Asset01/Metadata.json",
        detail_metadata="Asset01/TextureUsage.json")
    context = SimpleNamespace(
        mod_dir=str(mod), source=source)
    parsed.game = SimpleNamespace(game="wuwa")

    def unexpected(*args, **kwargs):
        raise AssertionError("Discovery must not decode textures")

    monkeypatch.setattr("core.textures.pipeline._open_texture_image",
                        unexpected)
    monkeypatch.setattr("core.textures.classifier.classify_dds", unexpected)
    with patch.object(source, "list_files", wraps=source.list_files) as enumerate_files:
        _apply_texture_enrichment(parsed, context, [[binding]], complete_index=True)
    enumerate_files.assert_called_once()
    expected_files = [
        named, shared, "Textures/Components-2 t=loose.dds", foreign,
        "Components-2 t=disabled.dds",
        "Textures/map-01.dds", "Textures/map-02.dds", "Textures/map-03.dds",
        "nested/custom_skin.png",
        "alternate/custom_skin.png"]
    candidates = group["texture_candidates"]
    assert {item["file"].replace("\\", "/") for item in candidates[:-1]} == (
        {"existing.dds", *expected_files})
    assert candidates[-1]["source"] == "asset"
    assert all(item["source"] == "mod" for item in candidates[:-1])
    draw = group["draws"][0]
    assert draw.texture_default("diffuse") == "existing.dds"
    assert draw.texture_provenance == {"diffuse": "mod_semantic"}
    assert draw.asset_texture_defaults == {}
    assert draw.texture_default("normal_map") is None
    published = []

    def register(path, role):
        published.append((path, role))
        return f"/texture/{len(published)}"

    built = build_mesh_result(
        parsed.groups, str(mod), geometry=GeometryBlob(),
        texture_source=register, game_profile="wuwa", source=source)
    asset_key = asset_texture_key(str(assets), str(asset_file))
    assert asset_key in built.textures
    assert not any("custom_skin" in str(path) for path, _role in published)
    payload = {"meshes": built.meshes, "textures": built.textures}
    metadata.hydrate_textures(
        str(mod), payload, data={}, texture_source=register,
        texture_profile="wuwa", source=source)
    entry = payload["meshes"]["Component2-1"]
    assert entry["tex_key"] == "diffuse::existing.dds"
    assert list(payload["texture_pools"]) == [entry["texture_pool_id"]]
    pool = payload["texture_pools"][entry["texture_pool_id"]]
    assert {item["tex_key"] for item in pool} == {
        "diffuse::existing.dds",
        *["diffuse::" + filename for filename in expected_files], asset_key}
    assert pool[-1]["label"] == "Components-2 t=aaaaaaaa (Asset)"
    assert all(item["tex_key"] in payload["textures"] for item in pool)
    assert sum(os.path.normcase(str(path)) == os.path.normcase(str(asset_file))
               for path, _role in published) == 1
    assert all(not {"normal_map", "normal_data", "light_map",
                    "material_map", "emission_map"}.intersection(item)
               for item in pool)
    assert draw.texture_default("diffuse") == "existing.dds"
    assert draw.texture_provenance == {"diffuse": "mod_semantic"}
    assert draw.asset_texture_defaults == {}


def test_hash_wide_references_reach_only_same_ini_family_candidates(tmp_path):
    mod = tmp_path / "mod"
    mod.mkdir()
    _write_geometry(mod)
    root_ini = """[TextureOverrideFamilyIB]
hash = 0x1234ABCD
run = CommandListShared
[CommandListShared]
run = CommandListAssignShared
[CommandListAssignShared]
ps-t3 = ref ResourceShared
[TextureOverrideFamilyA]
hash = 1234abcd
match_first_index = 0
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
ps-t4 = ref ResourcePrivate
drawindexed = 3, 0, 0
[TextureOverrideFamilyB]
hash = 1234abcd
match_first_index = 3
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
drawindexed = 3, 0, 0
[TextureOverrideCountScoped]
hash = 1234abcd
match_index_count = 6
ps-t6 = ResourceCountScoped
[TextureOverrideOtherFamily]
hash = 99999999
ps-t7 = ResourceOtherFamily
[ResourceShared]
filename = shared.dds
[ResourcePrivate]
filename = private.dds
[ResourceCountScoped]
filename = count-scoped.dds
[ResourceOtherFamily]
filename = other-family.dds
""" + standard_component_resources(
        position_file="p.buf", texcoord_file="t.buf", ib_file="i.buf")
    (mod / "Body.ini").write_text(root_ini, encoding="utf-8")
    nested = mod / "nested"
    nested.mkdir()
    (nested / "Textures.ini").write_text("""[TextureOverrideForeignFamily]
hash = 1234abcd
run = CommandListShared
[CommandListShared]
ps-t3 = ResourceShared
[ResourceShared]
filename = foreign.dds
""", encoding="utf-8")
    for filename in ("shared.dds", "private.dds", "count-scoped.dds",
                     "other-family.dds", "nested/foreign.dds"):
        (mod / filename).write_bytes(b"synthetic texture")
    source = DirectoryModSource(mod)
    parsed = analyze_mod_inis(
        discover_ini_paths(str(mod), source=source), str(mod), source=source)
    assert [group["name"] for group in parsed.groups] == ["FamilyA", "FamilyB"]
    expected = [["shared.dds", "private.dds"], ["shared.dds"]]
    assert [group["referenced_texture_files"] for group in parsed.groups] == expected
    parsed.game = SimpleNamespace(game="wuwa")
    context = SimpleNamespace(
        mod_dir=str(mod), source=source)
    _apply_texture_enrichment(parsed, context, [], complete_index=False)
    built = build_mesh_result(
        parsed.groups, str(mod), geometry=GeometryBlob(),
        texture_source=lambda path, role: "/texture/" + os.path.basename(path),
        game_profile="wuwa", source=source)
    for group, filenames in zip(parsed.groups, expected):
        entry = built.meshes[group["name"] + "-1"]
        choices = entry["texture_options"]
        assert [choice["tex_key"] for choice in choices] == [
            "diffuse::" + filename for filename in filenames]
        assert all(choice["candidate_source"] == "mod"
                   for choice in choices)
        assert entry["tex_key"] is None
        assert all(entry.get(role + "_key") is None for role in (
            "normal_map", "normal_data", "light_map", "material_map", "emission_map"))


@pytest.mark.parametrize("game,asset_type,configured_assets,archived", [
    ("genshin", "GIMI", False, False), ("genshin", "GIMI", True, True),
    ("zzz", "ZZMI", False, True), ("zzz", "ZZMI", True, False),
    ("wuwa", "WWMI", False, False), ("wuwa", "WWMI", True, True),
    ("wuwa", "WWMI", False, True), ("wuwa", "WWMI", True, False),
])
def test_unified_texture_load_and_saved_choice_lifecycle(
        tmp_path, monkeypatch, game, asset_type, configured_assets, archived):
    names = ["Component0", "Component1", "Component2"] if game == "wuwa" else [
        "Body", "BodySuit", "Face"]
    loose = (["Components-0-1 t=loose.dds", "Components-1 t=detail.dds",
              "Components-2 t=face.dds"] if game == "wuwa" else [
        "CharacterBodyDiffuse.PNG", "CharacterBodySuitNormalMap.jpg",
        "CharacterFaceNormalMap.jpeg"])
    ini = "[Constants]\nglobal persist $variant = 0\n"
    ini += "[KeyVariant]\nkey = x\ntype = cycle\n$variant = 0,1\n"
    for ordinal, name in enumerate(names):
        ini += f"""[TextureOverride{name}]
hash = {0x10101010 if game == "wuwa" else (ordinal + 1) * 0x10101010:08x}
match_first_index = {ordinal * 6 if game == "wuwa" else 0}
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
"""
        if ordinal == 0:
            ini += rf"""Resource\{asset_type}\Diffuse = ResourceFirst
Resource\{asset_type}\NormalMap = ResourceNormal
ps-t7 = ResourceSlot
drawindexed = 3,0,0
if $variant == 1
Resource\{asset_type}\Diffuse = ResourceAlternate
endif
drawindexed = 3,3,0
"""
        else:
            ini += "drawindexed = 3,0,0\n"
    ini += standard_component_resources(
        position_file="p.buf", texcoord_file="t.buf", ib_file="i.buf")
    ini += """[ResourceFirst]
filename = base.dds
[ResourceAlternate]
filename = alternate.dds
[ResourceNormal]
filename = normal.dds
[ResourceSlot]
filename = slot.png
[TextureOverrideSkin]
hash = 11111111
this = ResourceReplacement
[ResourceReplacement]
filename = replacement.dds
"""
    files = {"mod.ini": ini.encode(),
             "p.buf": struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0),
             "t.buf": struct.pack("<6f", 0, 0, 1, 0, 0, 1),
             "i.buf": struct.pack("<6I", 0, 1, 2, 0, 1, 2)}
    for filename in [*loose, "base.dds", "alternate.dds", "normal.dds",
                     "slot.png", "replacement.dds", "unmatched.png",
                     "CharacterBodyFace.png", "variants/" + loose[0]]:
        files[filename] = b"synthetic texture"
    mod = tmp_path / ("mod.zip" if archived else "mod")
    if archived:
        with zipfile.ZipFile(mod, "w") as archive:
            for filename, data in files.items():
                archive.writestr("Wrapped/" + filename, data)
        source = ZipModSource(mod)
    else:
        for filename, data in files.items():
            path = mod / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        source = DirectoryModSource(mod)
    context = ModLoadContext(str(mod), build_mod_ini_snapshot(
        discover_ini_paths(str(mod), source=source), str(mod), source=source))
    monkeypatch.setattr("app.mods.analysis.resolve_game_detection", lambda *_args: GameDetection(
        game=game, runtime="unknown", texture_api=asset_type.casefold(),
        confidence="high", scores={}))
    root = tmp_path / "assets"
    asset = root / "Asset01"
    asset.mkdir(parents=True)
    asset_filename = "Components-0-2 t=original.dds" if game == "wuwa" else "Asset01FaceDiffuse.dds"
    (asset / asset_filename).write_bytes(b"synthetic original")
    (asset / "Asset01FaceNormalMap.dds").write_bytes(b"synthetic normal")
    if game == "wuwa":
        (asset / "Metadata.json").write_text(json.dumps({
            "vb0_hash": "10101010", "components": [
                {"name": name, "index_offset": ordinal * 6, "index_count": 6}
                for ordinal, name in enumerate(names)]}), encoding="utf-8")
        (asset / "TextureUsage.json").write_text(json.dumps({
            "Component 0": {"ps-t7": ["11111111-vs=12345678-ps=87654321"]},
        }), encoding="utf-8")
    else:
        (asset / "hash.json").write_text(json.dumps([
            {"ib": f"{(ordinal + 1) * 0x10101010:08x}", "component_name": name,
             "object_indexes": [0], "object_index_counts": [6],
             "texture_hashes": [[
                 ["Diffuse", ".dds", f"{(ordinal + 1) * 0x11111111:08x}"],
                 ["NormalMap", ".dds", f"{(ordinal + 1) * 0x12121212:08x}"],
             ]]}
            for ordinal, name in enumerate(names)]), encoding="utf-8")
    index = asset_index.build_index(asset_type, str(root))
    monkeypatch.setattr(asset_index, "load_index", lambda *_args: index)
    if configured_assets:
        context.asset_folders = [{"type": asset_type, "path": str(root), "enabled": True}]
    published = []

    def publish(path, role):
        published.append((path, role))
        return f"/texture/{len(published)}"

    def no_decode(*_args, **_kwargs):
        raise AssertionError("Texture discovery and publication must stay lazy")

    monkeypatch.setattr("core.textures.classifier.classify_dds", no_decode)
    monkeypatch.setattr("core.textures.pipeline._open_texture_image", no_decode)
    with patch.object(context.source, "list_files", wraps=context.source.list_files) as enumerate_files:
        payload = load_mod(context=context, geometry=GeometryBlob(), texture_source=publish)
    assert not payload.get("error")
    enumerate_files.assert_called_once()
    first = payload["meshes"][names[0] + "-1"]
    second = payload["meshes"][names[0] + "-2"]
    face = payload["meshes"][names[2] + "-1"]
    assert first["tex_key"] == "diffuse::base.dds"
    assert second["tex_key"] == "diffuse::alternate.dds"
    assert {item["tex_key"] for item in second["texture_variants"]} == {
        "diffuse::base.dds", "diffuse::alternate.dds"}
    normal_role = "normal_data" if game == "wuwa" else "normal_map"
    assert first[normal_role + "_key"] == normal_role + "::normal.dds"
    saved_key = "diffuse::variants/" + loose[0]
    saved = {"textures": {first["identity"]["key"]: {
        "tex_key": saved_key, "label": "Saved choice", "manual": True}}}
    metadata.hydrate_textures(str(mod), payload, data=saved,
                              texture_source=publish, texture_profile=game,
                              source=context.source)
    pools = payload["texture_pools"]
    assert first["texture_pool_id"] == second["texture_pool_id"]
    assert first["saved_texture_override"] == saved_key
    assert first["tex_key"] == "diffuse::base.dds"
    component_files = [{item["file"] for item in pools[payload["meshes"][name + "-1"]["texture_pool_id"]]}
                       for name in names]
    assert loose[0] in component_files[0]
    assert loose[1] in component_files[1]
    assert loose[2] in component_files[2]
    assert "slot.png" in component_files[0]
    assert all("slot.png" not in pool for pool in component_files[1:])
    assert loose[1] not in component_files[0]
    assert all("unmatched.png" not in pool and "CharacterBodyFace.png" not in pool
               for pool in component_files)
    assert all(len(pool) == len({item["tex_key"] for item in pool}) for pool in pools.values())
    asset_key = asset_texture_key(str(root), str(asset / asset_filename))
    if configured_assets:
        assert payload["asset_resolution"]["exact_draws"] == 4
        assert "replacement.dds" in component_files[0]
        assert all("replacement.dds" not in pool for pool in component_files[1:])
        assert asset_key in payload["textures"]
        assert face["tex_key"] == (None if game == "wuwa" else asset_key)
        assert (face.get("normal_map_key") is not None) == (game != "wuwa")
        assert not any("asset/" in str(first.get(role + "_key", "")) for role in (
            "normal_map", "normal_data", "light_map", "material_map"))
    else:
        assert face["tex_key"] is None
        assert asset_key not in payload["textures"]

    if game != "wuwa":
        sibling_ini = rf"""[TextureOverrideBody]
hash = 10101010
match_first_index = 0
ib = ResourceComponent01IB
vb0 = ResourceComponent01Position
vb1 = ResourceComponent01Texcoord
Resource\{asset_type}\Diffuse = ResourceOwned
drawindexed = 3,0,0
[ResourceOwned]
filename = {loose[0]}
""" + standard_component_resources(
            position_file="p.buf", texcoord_file="t.buf", ib_file="i.buf")
        if archived:
            with zipfile.ZipFile(mod, "a") as archive:
                archive.writestr("Wrapped/Other.ini", sibling_ini)
            source = ZipModSource(mod)
        else:
            (mod / "Other.ini").write_text(sibling_ini, encoding="utf-8")
            source = DirectoryModSource(mod)
        reloaded_context = ModLoadContext(str(mod), build_mod_ini_snapshot(
            discover_ini_paths(str(mod), source=source), str(mod), source=source),
            asset_folders=context.asset_folders)
        reloaded = load_mod(context=reloaded_context, geometry=GeometryBlob(),
                            texture_source=publish)
        assert not reloaded.get("error")
        metadata.hydrate_textures(str(mod), reloaded, data={},
                                  texture_source=publish, texture_profile=game,
                                  source=reloaded_context.source)
        original = next(entry for entry in reloaded["meshes"].values()
                        if entry["identity"]["source"] == "mod.ini"
                        and entry["tex_key"] == "diffuse::base.dds")
        sibling = next(entry for entry in reloaded["meshes"].values()
                       if entry["identity"]["source"] == "Other.ini")
        for entry, owned in ((original, False), (sibling, True)):
            choices = {item["file"] for item in reloaded["texture_pools"][entry["texture_pool_id"]]}
            assert (loose[0] in choices) == owned
            assert "variants/" + loose[0] not in choices
        assert sibling["tex_key"] == "diffuse::" + loose[0]


def test_wwmi_asset_candidates_keep_metadata_object_and_draw_scope(tmp_path):
    mod = tmp_path / "mod"
    root = tmp_path / "assets"
    asset = root / "Asset01"
    mod.mkdir()
    files = {
        "ObjectA/Components-0 t=owned-a.dds": b"named",
        "ObjectA/Components-1 t=unrelated.dds": b"other ordinal",
        "ObjectA/opaque_aaaaaaaa.dds": b"hash",
        "ObjectA/opaque_cccccccc.dds": b"other object hash",
        "ObjectB/Components-0 t=owned-b.dds": b"named",
        "ObjectB/Components-1-2 t=shared-b.dds": b"multi component",
        "ObjectB/opaque_bbbbbbbb.dds": b"hash",
        "ObjectB/opaque_cccccccc.dds": b"hash",
        "ObjectB/opaque_aaaaaaaa.dds": b"other object hash",
        "Components-0 t=parent.dds": b"parent object",
        "ObjectA/Nested/Components-0 t=aaaaaaaa.dds": b"nested object",
        "ObjectC/Components-0 t=aaaaaaaa.dds": b"sibling object",
    }
    for relative, data in files.items():
        path = asset / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    for name, hashes in (("ObjectA", ("aaaaaaaa",)),
                         ("ObjectB", ("bbbbbbbb", "cccccccc"))):
        directory = asset / name
        (directory / "Metadata.json").write_text("{}", encoding="utf-8")
        (directory / "TextureUsage.json").write_text(json.dumps({
            f"Component {ordinal}": {"ps-t0": [
                f"{value}-vs=12345678-ps=87654321"]}
            for ordinal, value in enumerate(hashes)}), encoding="utf-8")

    def binding(object_name, ordinal):
        return AssetComponentBinding(
            status="exact", component_status="exact", range_status="exact",
            asset_type="WWMI", root=str(root), asset="Asset01",
            component_ordinal=ordinal,
            metadata=f"Asset01/{object_name}/Metadata.json",
            detail_metadata=f"Asset01/{object_name}/TextureUsage.json")

    groups = [{"name": "Component0", "draws": [DrawCall(), DrawCall()]},
              {"name": "Component0_2", "display_name": "Component0",
               "draws": [DrawCall()]}]
    parsed = SimpleNamespace(groups=groups, resource_files=[],
                             texture_override_indexes=[],
                             game=SimpleNamespace(game="wuwa"))
    context = SimpleNamespace(mod_dir=str(mod), source=DirectoryModSource(mod))
    _apply_texture_enrichment(parsed, context, [
        [binding("ObjectA", 0), binding("ObjectB", 1)],
        [binding("ObjectB", 0)]], complete_index=True)

    assert [{os.path.relpath(item["path"], asset).replace("\\", "/")
             for item in group["texture_candidates"]} for group in groups] == [
        {"ObjectA/Components-0 t=owned-a.dds", "ObjectB/Components-1-2 t=shared-b.dds"},
        {"ObjectB/Components-0 t=owned-b.dds"},
    ]
    assert all(draw.texture_default("diffuse") is None
               and not draw.asset_texture_defaults
               for group in groups for draw in group["draws"])


def test_inventory_boundaries_and_matched_asset_scan_lifecycle(tmp_path):
    mod = tmp_path / "mod"
    root = tmp_path / "assets"
    matched = root / "Matched"
    mod.mkdir()
    (matched / "textures").mkdir(parents=True)
    for filename in ("Body.dds", "buffer.buf"):
        (mod / filename).write_bytes(b"synthetic")
    for filename in ("Body.dds", "textures/Body.png"):
        (matched / filename).write_bytes(b"synthetic")
    (root / "Sibling").mkdir()
    (root / "Sibling" / "Body.dds").write_bytes(b"unrelated")
    binding = AssetComponentBinding(
        status="exact", component_status="exact", range_status="exact",
        asset_type="GIMI", root=str(root), asset="Matched",
        metadata="Matched/textures/hash.json")
    with patch.object(DirectoryModSource, "list_files", autospec=True,
                      side_effect=DirectoryModSource.list_files) as scans:
        inventory = collect_texture_inventory(str(mod), [[binding, binding]], resource_files=[
            "./Body.dds", "Body.dds", "../../outside.dds", str(mod / "Body.dds"),
            "buffer.buf", "missing.dds"])
    assert [os.path.normcase(call.args[0].root) for call in scans.call_args_list] == [
        os.path.normcase(str(mod)), os.path.normcase(str(matched.resolve()))]
    assert len(inventory) == 3
    assert {item["source"] for item in inventory.values()} == {"mod", "asset"}
    invalid = AssetComponentBinding(
        status="exact", component_status="exact", range_status="exact",
        root=str(root), asset="../", metadata="../hash.json")
    assert len(collect_texture_inventory(str(mod), [[invalid]])) == 1
    ambiguous = AssetComponentBinding(status="ambiguous", root=str(root), asset="Matched")
    assert len(collect_texture_inventory(str(mod), [[ambiguous]])) == 1


def _rows(*labels):
    return [[label, ".dds", f"{index:08x}", f"f{index}.dds"] for index, label in enumerate(labels)]


@pytest.mark.parametrize(("name", "rows", "expected"), [
    ("in-place role", _rows("TextureSlot00", "Diffuse", "TextureSlot02"),
     [["TextureSlot00", ".dds", "00000000", "f0.dds"],
      ["TextureSlot01", ".dds", "00000001", "f1.dds", "Diffuse"],
      ["TextureSlot02", ".dds", "00000002", "f2.dds"]]),
    ("renamed row and its later choice meet on one slot",
     [*_rows("Diffuse")[:1], *[["NormalMap", "", "", None]] * 2,
      ["TextureSlot00", ".dds", "00000010", "a.dds"], ["TextureSlot01", ".dds", "00000011", "b.dds"],
      ["TextureCandidate", ".dds", "00000000", "f0.dds", "diffuse"], ["TextureSlot03", ".dds", "00000013", "c.dds"]],
     [["TextureSlot00", ".dds", "00000010", "a.dds"], ["TextureSlot01", ".dds", "00000011", "b.dds"],
          ["TextureSlot02", ".dds", "00000000", "f0.dds", "Diffuse"], ["TextureSlot03", ".dds", "00000013", "c.dds"]]),
    ("later choice with the hash of one slot",
     [*_rows("Diffuse"), ["TextureSlot00", ".dds", "00000001", "a.dds"], ["TextureSlot01", ".dds", "00000000", "f0.dds"]],
     [["TextureSlot00", ".dds", "00000001", "a.dds"], ["TextureSlot01", ".dds", "00000000", "f0.dds", "Diffuse"]]),
    ("later choice naming no captured slot is kept as an extra row",
     [*_rows("Diffuse"), ["TextureSlot00", ".dds", "00000001", "a.dds"]],
     [["TextureSlot00", ".dds", "00000001", "a.dds"], ["TextureExtra01", ".dds", "00000000", "f0.dds", "Diffuse"]]),
    ("two slots with the same hash prove neither",
     [*_rows("Diffuse"), ["TextureSlot00", ".dds", "00000000", "f0.dds"], ["TextureSlot01", ".dds", "00000000", "f0.dds"]],
     [["TextureSlot00", ".dds", "00000000", "f0.dds"], ["TextureSlot01", ".dds", "00000000", "f0.dds"],
      ["TextureExtra01", ".dds", "00000000", "f0.dds", "Diffuse"]]),
])
def test_canonical_rows_read_old_and_new_shapes_as_slot_first_rows(name, rows, expected):
    from app.assets.texture_rows import canonical_rows

    assert canonical_rows(rows) == expected
    assert canonical_rows(expected) == expected  # the new shape is its own canonical form


def test_extracted_wwmi_rows_start_with_the_captured_slot():
    from app.assets.texture_rows import captured_row

    base = {"slot": 2, "hash": "aaaaaaaa"}
    assert captured_row({**base, "role": "Diffuse"}, ".dds", "x.dds") == [
        "TextureSlot02", ".dds", "aaaaaaaa", "x.dds", "Diffuse"]
    assert captured_row({**base, "role": "TextureSlot02"}, ".dds", "x.dds") == [
        "TextureSlot02", ".dds", "aaaaaaaa", "x.dds"]
    assert captured_row({**base, "role": "TextureSlot02Variant001"}, ".dds", "x.dds") == [
        "TextureSlot02Variant001", ".dds", "aaaaaaaa", "x.dds"]


def test_directory_candidates_keep_inventory_order_and_root_scope(tmp_path, monkeypatch):
    from app.assets import enrichment, textures

    first, second = tmp_path / "first", tmp_path / "second"
    inventory = {}
    for root, relative in [(first, "a/0.dds"), (second, "a/1.dds"), (first, "b/2.dds"),
                           (first, "a/sub/3.dds"), (first, "a/4.dds")]:
        path = str(root / relative)
        key = textures.asset_logical_key(str(root), path)
        inventory[key] = dict(source="asset", path=path)
    binding = SimpleNamespace(root=str(first))
    monkeypatch.setattr(textures, "texture_asset_directories",
                        lambda _: (str(first / "b"), str(first / "a")))
    _, _, index = enrichment._candidate_indexes(inventory, {}, False)
    assert [n for n, *_ in enrichment._directory_candidates(index, binding, True)] == [0, 2, 4]
    assert [n for n, *_ in enrichment._directory_candidates(index, binding, False)] == [0, 2, 3, 4]
