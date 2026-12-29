"""Automatic package defaults require both identity and spatial evidence."""

import struct
import threading

import pytest

from app.assets.game_extract.package_matching import match
from app.assets.game_extract.unity_dds import wrap


def _candidate(name, role, flat=False):
    normal = role == "normal_map"
    neutral = bytes([128]) * 16 if normal else bytes(8)
    detail = bytes([200]) * 16 if normal else bytes([255]) * 4 + bytes(4)
    blocks = b"".join(detail if not flat and x < 60 and y < 60 and (x + y) % 2 else neutral
                      for y in range(128) for x in range(128))
    return name, wrap(512, 512, 83 if normal else 72, blocks), role, "normal" if normal else "color"


@pytest.mark.parametrize("mask, roles", [
    (None, {"normal_map", "diffuse"}), (0, {"normal_map", "diffuse"}),
    (1 << 5, {"diffuse"}), (1 << 10, {"normal_map"}), (1 << 40, set()),
])
def test_shader_filters_spatial_guesses_and_matches_exact_default(mask, roles):
    blob = struct.pack("<8f6I", 0, 1, .5, 1, 0, .5, .5, .5, 0, 1, 2, 2, 1, 3)
    entry = dict(source="Shape", package_material="MI_Item_01", shader_mask=mask,
                 shader_defaults={"normal_map": "Client/Content/Common/Flat"},
                 uv=dict(offset=0, length=32), idx=dict(offset=32, length=24))
    candidates = [_candidate("T_Item_Body_01_D", "diffuse"), _candidate("Client/Content/Common/Flat", "normal_map", True),
                  _candidate("Client/Content/Other/Flat", "normal_map", True)]
    selected = match(blob, {"section": entry}, candidates, threading.Event()).get("section", {})
    assert set(selected) == roles
    if "normal_map" in roles:
        assert selected["normal_map"] == "normal_map::Client/Content/Common/Flat.dds"


def test_compiled_absence_vetoes_only_its_role_and_never_selects_a_file():
    path = "Client/Content/Common/Texture"
    candidate = _candidate(path, "diffuse", True)
    entry = dict(source="Shape", shader_defaults={"diffuse": path}, shader_mask=32)
    entries = {"inactive": dict(entry, shader_compiled={"diffuse": False}),
               "other": dict(entry, shader_compiled={"normal_map": False}),
               "unbound": dict(source="Shape", shader_compiled={"diffuse": True})}
    assert match(b"", entries, [candidate], threading.Event()) == {"other": {"diffuse": f"diffuse::{path}.dds"}}


@pytest.mark.parametrize("slot, origin, duplicate, flat, expected", [
    ("MI_Item_01", 0, False, False, {"diffuse", "normal_map"}),
    ("MI_Item_01_001", 0, False, False, {"diffuse", "normal_map"}),
    ("MI_Item_01", 0, True, False, {"normal_map"}),
    ("MI_Item_01", 0, False, True, set()),
    ("MI_Item_01", 0.5, False, False, set()),
    ("MI_Item_01", 1, False, False, set()),
    ("MI_Item_02", 0, False, False, set()),
    ("MI_Item_Hair_01", 0, False, False, set()),
    ("MI_01", 0, False, False, set()),
])
def test_slot_and_uv_match(slot, origin, duplicate, flat, expected):
    # Canonical V=1 is the top of the stored DDS.
    blob = struct.pack("<8f6I", origin, 1, origin + .5, 1, origin, .5, origin + .5, .5, 0, 1, 2, 2, 1, 3)
    entry = dict(source="Shape", package_material=slot, uv=dict(offset=0, length=32), idx=dict(offset=32, length=24))
    candidates = [_candidate("T_Item_Body_01_D", "diffuse", flat), _candidate("T_Item_N_01", "normal_map", flat)]
    if duplicate:
        candidates.append(_candidate("Other/T_Item_Body_01_D", "diffuse"))
    result = match(blob, {"section": entry}, candidates, threading.Event())
    assert set(result.get("section", {})) == expected


def _atlas_sections():
    blob = bytearray()
    entries = {}

    def section(name, slot, x, y, width):
        x, y, width = x / 128, 1 - y / 128, width / 128
        offset = len(blob)
        blob.extend(struct.pack("<8f6I", x, y, x + width, y, x, y - width, x + width, y - width, 0, 1, 2, 2, 1, 3))
        entries[name] = dict(source="Player_042_Example_Skin", package_material=slot,
                             uv=dict(offset=offset, length=32), idx=dict(offset=offset + 32, length=24))

    section("smooth", "MI_Player_042_Garment_B", 64, 64, 32)
    section("sparse", "MI_Player_042_Garment_C", 16, 80, 16)
    section("detail", "MI_Player_042_Garment_A", 8, 8, 16)
    section("other", "MI_Player_042_Hair_A", 8, 8, 16)
    section("outfit", "MI_Player_042_Garment_02", 8, 8, 16)
    section("foreign", "MI_Player_043_Garment_A", 8, 8, 16)
    section("proven", "MI_Player_042_Garment_D", 8, 8, 16)
    entries["proven"]["texture_pending"] = True
    return bytes(blob), entries


def _atlas_pair():
    color, normal = bytearray(), bytearray()
    for y in range(128):
        for x in range(128):
            small = 8 <= x < 24 and 8 <= y < 24
            smooth = 64 <= x <= 96 and 64 <= y <= 96
            edge = not smooth and 56 <= x < 104 and 56 <= y < 104
            checker = (x + y) % 2
            color.extend(bytes([255] * 4) + bytes(4) if checker and (small or smooth) else bytes(8))
            normal.extend(bytes([200 if checker and (small or edge) else 128]) * 16)
    return [("Garment/T_Player_042_Example_01_D", wrap(512, 512, 72, color), "diffuse", "color"),
            ("Garment/Player_042_Example_01_N", wrap(512, 512, 83, normal), "normal_map", "normal")]


def test_shared_atlas_requires_spatial_support_for_each_sibling():
    blob, entries = _atlas_sections()
    pair = _atlas_pair()
    expected = {role: role + "::" + path + ".dds" for path, _, role, _ in pair}
    result = match(blob, entries, pair, threading.Event())
    assert result == {"smooth": expected, "detail": expected}
    del entries["detail"]
    assert not match(blob, entries, pair, threading.Event())


@pytest.mark.parametrize("conflict", ["other_folder", "duplicate", "missing_normal", "different_mesh", "tiled"])
def test_ambiguous_atlas_remains_manual(conflict):
    blob, entries = _atlas_sections()
    pair = _atlas_pair()
    if conflict == "other_folder":
        pair += [("Other/" + path, *rest) for path, *rest in pair]
    elif conflict == "duplicate":
        pair.append(("Garment/Player_042_Example_01_Albedo", *pair[0][1:]))
    elif conflict == "missing_normal":
        pair.pop()
    elif conflict == "different_mesh":
        entries["detail"]["source"] = "Player_042_Other_Skin"
    else:
        offset = entries["detail"]["uv"]["offset"]
        blob = blob[:offset] + struct.pack("<f", 1.2) + blob[offset + 4:]
    assert not match(blob, entries, pair, threading.Event())


def test_discovery_spills_full_mips_without_losing_matches_or_cache_accounting(monkeypatch):
    from types import SimpleNamespace

    from app.assets.game_extract import package_candidates
    from app.mods.package_modules.direct_overlay import SceneCache
    from app.runtime import server

    blob, entries = _atlas_sections()
    pair = _atlas_pair()
    files = {path: data for path, data, _, _ in pair}
    files["Garment/Mask_ID"] = pair[0][1]
    cancel = threading.Event()
    warnings = []
    job = SimpleNamespace(cancel=cancel, warning=lambda *args: warnings.append(args))
    client = SimpleNamespace(search=lambda *_: list(files))

    def texture(path):
        normal = path == pair[1][0]
        return dict(width=512, height=512, format="PF_BC5" if normal else "PF_DXT1",
                    srgb=not normal, data=files[path][148:])

    state = SimpleNamespace(client=client, texture=texture, textures={})
    monkeypatch.setattr(package_candidates, "MAX_TEXTURE_BYTES", len(pair[0][1]))
    items, defaults = package_candidates.discover(state, job, blob, entries, set(), SimpleNamespace(parts={}))
    assert set(defaults) == {"detail", "smooth"} and not warnings
    assert len(items) == 3 and isinstance(items[0][1], bytes)
    publication = server.begin_texture_publication()
    try:
        for path, data, role, _ in items[1:]:
            assert not isinstance(data, bytes) and memoryview(data).readonly
            assert publication.register_dds_bytes(path + ".dds", data, role)
        source = server._lookup_texture(publication.token, "0")
        assert source.path is None and source.data[:] == pair[1][1]
        cache = SceneCache(budget=len(pair[1][1]) - 1)
        cache.put("scene", source.data, cancel)
        assert cache.get("scene") is None
    finally:
        publication.discard()


@pytest.mark.parametrize("slot, width, extra, expected, suggested", [
    ("MI_Unit_Basepanel", .5, "", {"diffuse", "normal_map"}, False),
    ("MI_Unit_BasePanel", .5, "", {"diffuse", "normal_map"}, False),
    ("MI_Unit_Panel", .5, "", {"diffuse", "normal_map"}, False),
    ("MI_Unit_Panel", 1, "", set(), True),
    ("MI_Unit_Basepanel", .5, "Other/Unit_Panel_Q", {"normal_map"}, False),
    ("MI_Unit_Basepanel", .5, "Unit_Basepanal_Q", {"normal_map"}, False),
    ("MI_Unit_Panel", .5, "Unit_Panel_Decoration", {"diffuse", "normal_map"}, False),
    ("MI_Unit_Pane", .5, "", set(), False),
    ("MI_Unit_Basepanel_02", .5, "", set(), False),
    ("MI_Other_Basepanel", .5, "", set(), False),
    ("MI_Unit_Trim", .5, "", set(), False),
])
def test_adaptive_package_defaults(slot, width, extra, expected, suggested):
    blob = struct.pack("<8f6I", 0, 1, width, 1, 0, 1 - width, width, 1 - width, 0, 1, 2, 2, 1, 3)
    entry = dict(source="Shape", package_material=slot, uv=dict(offset=0, length=32), idx=dict(offset=32, length=24))
    color = _candidate("Unit_Panel_Q", "diffuse")
    items = [(*color[:3], "srgb"), _candidate("Unit_Panel_N", "normal_map"),
             ("Unit_Panel_X", color[1], "diffuse", "linear"), ("Unit_Panel_Y", color[1], "diffuse", "mask")]
    if extra:
        items.append((extra, color[1], "diffuse", "srgb"))
    suggestions = {}
    result = match(blob, {"section": entry}, items, threading.Event(), suggestions)
    assert set(result.get("section", {})) == expected
    assert bool(suggestions) == suggested
    if suggested:
        assert suggestions["section"]["diffuse"] == ("diffuse::Unit_Panel_Q.dds", 80)


def test_large_uv_requires_alignment_against_translations():
    import numpy as np

    from app.assets.game_extract.package_matching import _spatial_support

    mask = np.zeros((128, 128), bool)
    mask[12:116, 12:116] = True
    detail = mask.copy()
    detail[20:108, 20:108] = False
    assert _spatial_support(detail, mask)
    assert not _spatial_support(np.roll(detail, 8, 0), mask)
    assert not _spatial_support(detail, np.ones_like(mask))


@pytest.mark.parametrize("change", ["none", "marker", "folder", "identity", "mesh", "weak", "partial", "duplicate"])
def test_full_coverage_learns_only_a_local_verified_color_marker(change):
    blob = bytearray()
    entries = {}
    for key, width, part in [("target", 1, "Trim"), ("anchor", .5, "Panel")]:
        offset = len(blob)
        blob.extend(struct.pack("<8f6I", 0, 1, width, 1, 0, 1 - width, width, 1 - width, 0, 1, 2, 2, 1, 3))
        entries[key] = dict(source="Shape", package_material="MI_Unit_" + part,
                            uv=dict(offset=offset, length=32), idx=dict(offset=offset + 32, length=24))
    stem = "Unit_Trim"
    if change == "mesh":
        entries["target"]["source"] = "Other"
    elif change == "identity":
        stem = "Other_Trim"
        entries["target"]["package_material"] = "MI_" + stem
    elif change == "partial":
        entries["target"]["package_material"] = "MI_Unit_Basetrim"
    path = ("Other/" if change == "folder" else "") + stem + ("_X" if change == "marker" else "_Q")
    color = _candidate(path, "diffuse")[1]
    candidates = [(path, color, "diffuse", "srgb"), ("Unit_Panel_Q", color, "diffuse", "srgb"),
                  _candidate("Unit_Panel_N", "normal_map", flat=change == "weak")]
    if change == "duplicate":
        candidates.append(("Other/" + path, color, "diffuse", "srgb"))
    suggestions = {}
    result = match(blob, entries, candidates, threading.Event(), suggestions)
    if change == "none":
        assert result["target"] == {"diffuse": "diffuse::" + path + ".dds"}
        assert "target" not in suggestions
    else:
        assert "target" not in result
