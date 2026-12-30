"""Role recovery from explicit and legacy texture slot mappings."""

import json

import pytest

from core.ini.parser import (build_draw_groups, extract_resources, merge_sections,
                              _scan_sections_for_draws)
from tests.support.model_data import standard_component_resources
from tests.support.provenance import visible


def _draw(tmp_path, assignments, resources, prefix=""):
    tmp_path.mkdir(parents=True, exist_ok=True)
    lines = [
        prefix,
        "[TextureOverrideComponent01Blend]",
        "vb0 = ResourceComponent01Position",
        "vb1 = ResourceComponent01Texcoord",
        "",
        "[TextureOverrideComponent01]",
        "ib = ResourceComponent01IB",
        assignments,
        "drawindexed = 3, 0, 0",
        standard_component_resources(
            position_file="position.buf", texcoord_file="texcoord.buf",
            position_stride=40, texcoord_stride=20),
    ]
    for resource, filename in resources.items():
        lines.extend(["", f"[{resource}]", f"filename = {filename}"])
    path = tmp_path / "mod.ini"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sections = merge_sections([str(path)])
    groups = build_draw_groups(sections, extract_resources(sections))
    return groups[0]["draws"][0]


@pytest.mark.parametrize("suffixes", [
    ("",), (".0", ".1"), ("1", "2"), ("-1", "*2"), ("_A", "-First"),
    ("A", "First"), ("Blue+Green[2]", "@next:3"),
    ("FirstNormalMap", "SecondLightMap"), ("α", "β"),
], ids=["singleton", "dotted", "numeric", "punctuation", "separators",
        "words", "symbols", "role-words", "unicode"])
@pytest.mark.parametrize("diffuse_slots", [(0,), (3, 9)],
                         ids=["single-slot", "duplicate-slots"])
def test_legacy_roles_stay_with_their_component(
        tmp_path, suffixes, diffuse_slots):
    components = ("Component01", "Component02")
    roles = (("Diffuse", "diffuse", diffuse_slots),
             ("NormalMap", "normal_map", (2,)),
             ("LightMap", "light_map", (1,)),
             ("MaterialMap", "material_map", (4,)))
    lines = ["[KeyStyle]", "type = cycle", "$style = 0,1"]
    for component in components:
        lines.extend([
            f"[TextureOverride{component}]",
            f"ib = Resource{component}IB",
            f"vb0 = Resource{component}Position",
            f"vb1 = Resource{component}Texcoord",
            f"run = CommandList{component}",
            "drawindexed = 3, 0, 0",
            f"[CommandList{component}]",
        ])
        for variant, suffix in enumerate(suffixes):
            if len(suffixes) > 1:
                lines.append("if $style == 0" if variant == 0 else "else")
            for role, _channel, slots in roles:
                lines.extend(f"ps-t{slot} = Resource{component}{role}{suffix}"
                             for slot in slots)
        if len(suffixes) > 1:
            lines.append("endif")
        lines.append(standard_component_resources(
            position_file=f"{component}-position.buf",
            texcoord_file=f"{component}-texcoord.buf",
            ib_file=f"{component}.ib").replace("Component01", component))
        for variant, suffix in enumerate(suffixes):
            for role, _channel, _slots in roles:
                lines.extend([
                    f"[Resource{component}{role}{suffix}]",
                    f"filename = {component}-{role}-{variant}.dds",
                ])
    path = tmp_path / "mod.ini"
    path.write_text("\n".join(lines), encoding="utf-8")
    sections = merge_sections([str(path)])
    groups = build_draw_groups(sections, extract_resources(sections))

    assert [group["name"] for group in groups] == list(components)
    for group in groups:
        draw = group["draws"][0]
        for role, channel, slots in roles:
            expected = [f"{group['name']}-{role}-{variant}.dds"
                        for variant in range(len(suffixes))]
            files = [item["file"] for item in draw.texture_rules(channel)]
            if channel == "diffuse":
                expected_history = [filename for filename in expected
                                    for _ in slots]
            else:
                expected_history = expected
            assert (files or [draw.texture_default(channel)]) == expected_history
            if len(suffixes) > 1:
                for value, filename in enumerate(expected):
                    applicable = [item["file"]
                                  for item in draw.texture_rules(channel)
                                  if visible(item["conditions"],
                                             {"style": str(value)})]
                    assert applicable and set(applicable) == {filename}
        assert {item.slot: item.role_hint for item in draw.slot_textures} == {
            slot: channel for _role, channel, slots in roles for slot in slots}


@pytest.mark.parametrize("assignments, resources", [
    ("ps-t3 = ResourceComponent01Diffuse.0\n"
     "ps-t9 = ResourceComponent01Diffuse.1",
     {"ResourceComponent01Diffuse.0": "diffuse-0.dds",
      "ResourceComponent01Diffuse.1": "diffuse-1.dds"}),
    ("ps-t3 = ResourceComponent01Diffuse.0\n"
     "ps-t9 = ResourceComponent01Diffuse.0\n"
     "ps-t3 = ResourceComponent01Diffuse.1",
     {"ResourceComponent01Diffuse.0": "diffuse-0.dds",
      "ResourceComponent01Diffuse.1": "diffuse-1.dds"}),
    ("ps-t3 = ResourceComponent01Diffuse\n"
     "ps-t9 = ResourceComponent01Diffuse\n"
     "ps-t9 = ResourceComponent01NormalMap",
     {"ResourceComponent01Diffuse": "diffuse.dds",
      "ResourceComponent01NormalMap": "normal.dds"}),
    ("ps-t3 = ResourceComponent01Diffuse\n"
     "ps-t9 = ResourceComponent01Diffuse\n"
     "ps-t3 = ResourceComponent01DiffuseExtra",
     {"ResourceComponent01Diffuse": "diffuse.dds",
      "ResourceComponent01DiffuseExtra": "extra.dds"}),
], ids=["split-variants", "partial-duplicate", "role-conflict", "prefix-conflict"])
def test_inconsistent_legacy_slot_sets_are_rejected(
        tmp_path, assignments, resources):
    draw = _draw(tmp_path, assignments, resources)

    assert all(item.role_hint is None for item in draw.slot_textures)
    assert draw.texture_default("diffuse") is None
    assert draw.texture_default("normal_map") is None


def test_resource_name_alone_does_not_imply_diffuse(tmp_path):
    draw = _draw(
        tmp_path,
        "ps-t0 = ResourceOpaque",
        {"ResourceSuperDiffuseTexture": "named.dds",
         "ResourceOpaque": "opaque.dds"},
    )

    assert draw.texture_default("diffuse") is None
    assert draw.slot_textures[0].role_hint is None


def test_repeated_legacy_slot_names_recover_texture_roles(tmp_path):
    draw = _draw(
        tmp_path,
        r"""run = CommandList\LegacySlots""",
        {"ResourceDiffuseFirst": "component01-diffuse-0.dds",
         "ResourceDiffuseA": "component01-diffuse-1.dds",
         "ResourceLightMapFirst": "component01-light-map-0.dds",
         "ResourceLightMapA": "component01-light-map-1.dds"},
        prefix=(r"[CommandList\LegacySlots]" "\n"
                r"ps-t0 = ResourceDiffuseFirst" "\n"
                r"ps-t0 = ResourceDiffuseA" "\n"
                r"ps-t1 = ResourceLightMapFirst" "\n"
                r"ps-t1 = ResourceLightMapA" "\n"),
    )

    assert draw.texture_default("diffuse") == "component01-diffuse-1.dds"
    assert draw.texture_default("light_map") == "component01-light-map-1.dds"
    assert draw.texture_provenance == {"diffuse": "mod_slot_legacy",
                                       "light_map": "mod_slot_legacy"}


def test_conflicting_legacy_roles_on_one_slot_are_rejected(tmp_path):
    draw = _draw(
        tmp_path,
        r"""ps-t0 = ResourceComponent01Diffuse.0
ps-t0 = ResourceComponent01Diffuse.1
ps-t0 = ResourceComponent01NormalMap.0
ps-t0 = ResourceComponent01NormalMap.1""",
        {"ResourceComponent01Diffuse.0": "component01-diffuse-0.dds",
         "ResourceComponent01Diffuse.1": "component01-diffuse-1.dds",
         "ResourceComponent01NormalMap.0": "component01-normal-0.dds",
         "ResourceComponent01NormalMap.1": "component01-normal-1.dds"},
    )

    assert draw.slot_textures[0].role_hint is None
    assert draw.texture_default("diffuse") is None
    assert draw.texture_default("normal_map") is None


def test_unreachable_legacy_scope_does_not_leak_into_a_draw(tmp_path):
    draw = _draw(
        tmp_path,
        "ps-t0 = ResourceOpaque",
        {"ResourceOpaque": "opaque.dds",
         "ResourceComponent01Diffuse.0": "component01-diffuse-0.dds",
         "ResourceComponent01Diffuse.1": "component01-diffuse-1.dds"},
        prefix=(r"[CommandList\Unrelated]" "\n"
                r"ps-t0 = ResourceComponent01Diffuse.0" "\n"
                r"ps-t0 = ResourceComponent01Diffuse.1" "\n"),
    )

    assert draw.slot_textures[0].role_hint is None
    assert draw.texture_default("diffuse") is None


def test_structural_slot_mapping_wins_over_legacy_mapping(tmp_path):
    draw = _draw(
        tmp_path,
        r"""ps-t0 = Resource\GIMI\Diffuse
ps-t0 = ResourceComponent01Diffuse.0
ps-t0 = ResourceComponent01Diffuse.1
ps-t0 = ResourceOpaque""",
        {"ResourceComponent01Diffuse.0": "component01-diffuse-0.dds",
         "ResourceComponent01Diffuse.1": "component01-diffuse-1.dds",
         "ResourceOpaque": "opaque.dds"},
    )

    assert draw.texture_default("diffuse") == "opaque.dds"
    assert draw.texture_provenance == {"diffuse": "mod_slot_semantic"}


@pytest.mark.parametrize("fallback, resources", [
    ("ps-t0 = ResourceComponent01Diffuse.0\nps-t0 = ResourceComponent01Diffuse.1",
     {"ResourceComponent01Diffuse.0": "component01-diffuse-0.dds",
      "ResourceComponent01Diffuse.1": "component01-diffuse-1.dds"}),
    (r"ps-t0 = Resource\GIMI\Diffuse" "\nps-t0 = ResourceOpaque",
     {"ResourceOpaque": "opaque.dds"}),
], ids=["legacy", "mapped"])
def test_semantic_and_slot_variants_keep_disjoint_conditions(
        tmp_path, fallback, resources):
    draw = _draw(
        tmp_path,
        rf"""if $style == 0
Resource\GIMI\Diffuse = ResourceExplicit
else
{fallback}
endif""",
        {"ResourceExplicit": "explicit.dds", **resources},
        prefix="[KeyStyle]\ntype = cycle\n$style = 0,1\n",
    )

    assert [[item["file"] for item in draw.texture_rules("diffuse")
             if visible(item["conditions"], {"style": value})]
            for value in ("0", "1")] == [["explicit.dds"], list(resources.values())]


@pytest.mark.parametrize("shared", [False, True])
def test_explicit_texture_survives_asset_replay(tmp_path, monkeypatch, shared):
    from app.assets import enrichment
    from app.assets.resolver import AssetComponentBinding

    draw = _draw(
        tmp_path,
        r"""run = SnapshotInitialTextures
if $style == 0
ps-t0 = ResourceComponent01Diffuse.0
ps-t0 = ResourceComponent01Diffuse.1
else
Resource\RabbitFX\Diffuse = ref ResourceExplicit
run = CommandList\RabbitFX\SetTextures
""" + ("endif" if shared else "drawindexed = 3, 0, 0\nendif"),
        {"ResourceComponent01Diffuse.0": "first.dds",
         "ResourceComponent01Diffuse.1": "second.dds", "ResourceExplicit": "explicit.dds"},
        prefix="[KeyStyle]\ntype = cycle\n$style = 0,1\n",
    )
    usage = {"Component 0": {"ps-t0": ["aaaaaaaa-vs=11111111-ps=22222222"]}}
    (tmp_path / "TextureUsage.json").write_text(json.dumps(usage), encoding="utf-8")
    binding = AssetComponentBinding(status="exact", component_status="exact", range_status="exact",
                                    asset_type="WWMI", root=str(tmp_path), asset="Asset", component_ordinal=0,
                                    detail_metadata="TextureUsage.json")
    monkeypatch.setattr(enrichment, "_hash_evidence", lambda b, cache: [
        enrichment.TextureSemanticEvidence("diffuse", "aaaaaaaa", slot=0)])
    assert any(item.replay and item.role_hint == "diffuse" for item in draw.slot_textures)
    enrichment.apply([{"draws": [draw]}], [[binding]], inventory={})
    if shared:
        assert [[rule["file"] for rule in draw.texture_rules("diffuse")
                 if visible(rule["conditions"], {"style": value})][-1]
                for value in ("0", "1")] == ["second.dds", "explicit.dds"]
    else:
        assert draw.texture_default("diffuse") == "explicit.dds"
    assert draw.texture_provenance["diffuse"] == "mod_semantic"


def test_proven_slotfix_assignment_keeps_conditional_variants(tmp_path):
    draw = _draw(
        tmp_path,
        r"""if $skin == 0
ps-t0 = Resource\GIMI\Diffuse
ps-t0 = ResourceRed
else
ps-t0 = ResourceBlue
endif""",
        {"ResourceRed": "red.dds", "ResourceBlue": "blue.dds"},
        prefix="[KeySkin]\ntype = cycle\n$skin = 0,1\n",
    )

    assert [item["file"] for item in draw.texture_variants] == [
        "red.dds", "blue.dds"]
    assert draw.texture_provenance == {"diffuse": "mod_slot_semantic"}


def test_explicit_role_in_one_path_does_not_suppress_another_path():
    sections = {
        "TextureOverrideComponent01": [
            r"Resource\GIMI\Diffuse = ResourceComponent01Diffuse",
            "drawindexed = 3, 0, 0",
        ],
        "TextureOverrideComponent02": [
            "ps-t0 = ResourceComponent02Diffuse",
            "drawindexed = 3, 0, 0",
        ],
        r"CommandList\SlotMap": [
            r"ps-t0 = Resource\GIMI\Diffuse",
        ],
    }

    info = _scan_sections_for_draws(sections)
    component02 = info["TextureOverrideComponent02"]["draws"][0]

    assert component02.slot_textures[0].role_hint == "diffuse"
    assert component02.diffuse_variants == [{
        "res": "ResourceComponent02Diffuse", "cond": [], "source": "slot",
    }]


def test_ambiguous_slot_role_does_not_guess(tmp_path):
    draw = _draw(
        tmp_path,
        r"""ps-t0 = Resource\GIMI\Diffuse
ps-t0 = Resource\GIMI\NormalMap
ps-t0 = ResourceOpaque""",
        {"ResourceOpaque": "opaque.dds"},
    )

    assert draw.slot_textures[0].role_hint is None
    assert draw.texture_default("diffuse") is None
    assert draw.texture_default("normal_map") is None


def test_slot_role_hints_do_not_leak_between_inis(tmp_path):
    mapped = _draw(
        tmp_path / "mapped",
        r"""ps-t0 = Resource\GIMI\Diffuse
ps-t0 = ResourceMapped""",
        {"ResourceMapped": "mapped.dds"},
    )
    opaque = _draw(
        tmp_path / "opaque",
        "ps-t0 = ResourceOpaque",
        {"ResourceOpaque": "opaque.dds"},
    )

    assert mapped.slot_textures[0].role_hint == "diffuse"
    assert opaque.slot_textures[0].role_hint is None
    assert opaque.texture_default("diffuse") is None


_FILTER_SECTIONS = (
    "[FilterBodyDiffuse]\nmatch_dhash = 0000000000000001\n\n"
    "[FilterBodyNormalMap]\nmatch_dhash = 0000000000000002\n\n"
    "[FilterBodyLightMap]\nmatch_dhash = 0000000000000003\n\n"
    "[FilterBodyMaterialMap]\nmatch_dhash = 0000000000000004\n\n"
    "[FilterBodyTexture]\nmatch_dhash = 0000000000000005\n\n"
    "[SlotBodyDiffuse]\nmatch_dhash = 0000000000000006\n")
_FILTER_RESOURCES = {
    "ResourceBody.Fair": "fair.dds", "ResourceBody.Tan": "tan.dds",
    "ResourceBody.Normal": "normal.dds", "ResourceBody.Light": "light.dds",
    "ResourceBody.Material": "material.dds",
}


def test_named_filter_slots_recover_roles_in_execution_order(tmp_path):
    draw = _draw(
        tmp_path,
        "ps-t[FilterBodyDiffuse] = ref ResourceBody.Tan\n"
        "ps-t[FilterBodyDiffuse] = ref ResourceBody.Fair\n"
        "ps-t[FilterBodyNormalMap] = ref ResourceBody.Normal\n"
        "ps-t[FilterBodyLightMap] = ResourceBody.Light\n"
        "ps-t[FilterBodyMaterialMap] = ref ResourceBody.Material",
        _FILTER_RESOURCES, prefix=_FILTER_SECTIONS)

    assert draw.texture_default("diffuse") == "fair.dds"
    assert draw.texture_default("normal_map") == "normal.dds"
    assert draw.texture_default("light_map") == "light.dds"
    assert draw.texture_default("material_map") == "material.dds"
    assert set(draw.texture_provenance.values()) == {"mod_slot_legacy"}
    # Named slots are not numeric slot evidence: they keep their Filter
    # selector, and a later write through the same Filter replaces the earlier.
    assert [(item.slot, item.filter, item.resource) for item in draw.slot_textures] == [
        (-1, "FilterBodyDiffuse", "ResourceBody.Fair"),
        (-1, "FilterBodyNormalMap", "ResourceBody.Normal"),
        (-1, "FilterBodyLightMap", "ResourceBody.Light"),
        (-1, "FilterBodyMaterialMap", "ResourceBody.Material"),
    ]


@pytest.mark.parametrize("assignment", [
    "ps-t[FilterUndeclaredDiffuse] = ref ResourceBody.Fair",
    "ps-t[FilterBodyTexture] = ref ResourceBody.Fair",
    "ps-t[SlotBodyDiffuse] = ref ResourceBody.Fair",
], ids=["undeclared-section", "no-role-marker", "not-a-filter-section"])
def test_named_slots_without_declared_role_evidence_stay_unresolved(
        tmp_path, assignment):
    draw = _draw(tmp_path, assignment, _FILTER_RESOURCES,
                 prefix=_FILTER_SECTIONS)

    assert draw.texture_default("diffuse") is None
    assert draw.texture_provenance == {}


def test_filter_selectors_follow_the_texture_snapshot_lifecycle(tmp_path):
    prefix = (_FILTER_SECTIONS
              + "\n[FilterTint]\nmatch_format = BC7_UNORM_SRGB\nmatch_dhash = 00000000000000ff\n"
              "match_confidence = 0.9\n")
    draw = _draw(
        tmp_path,
        "run = SnapshotInitialTextures\n"
        "ps-t[FilterBodyTexture] = ref ResourceBody.Fair\n"
        # A restore returns every slot to the snapshot before later draws.
        "run = RestoreInitialTextures\n"
        "ps-t[FilterTint] = ref ResourceBody.Tan\n"
        "ps-t[SlotBodyDiffuse] = ref ResourceBody.Light",
        _FILTER_RESOURCES, prefix=prefix)

    assert [(item.slot, item.filter, item.file, item.filter_match)
            for item in draw.slot_textures] == [
        (-1, "FilterTint", "tan.dds", ("bc7_srgb", 0xff, 0.9))]
    # The selector is evidence for Asset slot replay only, never a role.
    assert draw.texture_default("diffuse") is None
