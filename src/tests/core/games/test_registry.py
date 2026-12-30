import json
import shutil
from types import SimpleNamespace

import pytest

from core.games.detection_rules import CONDITION_KINDS
from core.games.formats import enabled_handlers, enabled_unformatted_blend, format_profile, format_profiles, load_formats
from core.games.handlers import HANDLER_IDS
from core.games.registry import (
    PROFILE_DIRECTORY,
    GameProfileError,
    asset_spec,
    asset_type_for_game,
    asset_types,
    extraction_profile,
    game_for_asset_type,
    game_profile,
    game_profiles,
    load_profiles,
    use_profile_directory,
)
from core.geometry.conventions import geometry_convention_for
from core.ini.parser import extract_resources
from core.ini.shapes import extract_shape_sliders
from core.ini.sections import parse_sections
from core.ini.texture_roles import _semantic_texture_role
from core.materials.game_profile import CONDITION_EVALUATORS, detect_game
from core.materials.profiles import material_profile_for
from core.textures.profiles import texture_profile_for

FORMAT_DIRECTORY = PROFILE_DIRECTORY.parent / "format_profiles"

# The runtime-marker patterns the detector used before they moved into format files.
OLD_WWMI_MARKER = (r"(?:required[_\\]?wwmi[_\\]?version|object[_\\]?guid|"
                   r"\\wwmi(?:v\d+)?\\)")
OLD_SRMI_MARKER = (r"(?:resource[\\/]srmi(?:v\d+)?[\\/]"
                   r"(?:positionbuffer|blendbuffer|drawbuffer)\b|"
                   r"\$\s*[\\/]?srmi(?:v\d+)?[\\/]"
                   r"(?:vertex_count|vertcount)\b|"
                   r"\bnamespace\s*=\s*srmi(?:v\d+)?\b)")


def sections(text):
    return parse_sections("shapes.ini", text=text)


# A sparse shape key whose ID and value variables are the example namespace's.
SPARSE_SHAPE_TEXT = r"""
[Constants]
global persist $shape01 = 0
global $shapekey_vertex_offset_batch1 = 3

[CommandListDrawSlider.Shape01]
x87 = $shape01 * x87

[CommandListSetshape01]
$\ExampleNS\shapekey_id = 161
$\ExampleNS\shapekey_value = $shape01

[CommandListSetupShapeKeysBatch]
cs-t33 = ResourceShapeKeyOffsetBuffer
[CommandListLoadShapeKeysBatch]
cs-t0 = ResourceShapeKeyVertexIdBuffer
cs-t1 = ResourceShapeKeyVertexOffsetBuffer
[CommandListApplyShapeKeys]
cs-t6 = ResourcePositionBuffer

[ResourcePositionBuffer]
stride = 12
filename = Meshes/Position.buf
[ResourceShapeKeyOffsetBuffer]
filename = Meshes/ShapeKeyOffset.buf
[ResourceShapeKeyVertexIdBuffer]
filename = Meshes/ShapeKeyVertexId.buf
[ResourceShapeKeyVertexOffsetBuffer]
filename = Meshes/ShapeKeyVertexOffset.buf
"""


def test_bundled_profiles_define_the_supported_games():
    assert [profile.id for profile in game_profiles()] == [
        "genshin", "zzz", "wuwa", "hsr", "nte", "silver_palace"]
    assert asset_types() == ("GIMI", "ZZMI", "WWMI", "NTE", "SVP")
    assert game_for_asset_type("WWMI") == "wuwa"
    assert asset_type_for_game("GENSHIN") == "GIMI"
    assert asset_type_for_game("hsr") is None
    assert game_profile("genshin").asset.face_alignment is True
    assert game_profile("zzz").asset.layout == "hash_components"
    assert game_profile("zzz").asset.merged_skeleton_layout is True
    assert game_profile("wuwa").asset.layout == "component_metadata"
    assert game_profile("zzz").view.upright_rotation is True
    assert game_profile("wuwa").view.initial_rotation_y_deg == 180.0
    assert game_profile("genshin").view.upright_rotation is False
    assert asset_spec("WWMI").rig_rest_positions is True
    assert asset_spec("GIMI").weightless_attachment is True
    assert asset_spec("hsr") is None
    assert asset_spec("GIMI").add_fields == ("dump_folder",) and asset_spec("GIMI").folder_fields == ()
    assert asset_spec("NTE").add_fields == ("character",)
    assert asset_spec("NTE").folder_fields == ("game_folder", "aes_key", "mappings")
    assert [extraction_profile(backend).asset_type for backend in ("wuwa", "zzz", "gi")] == [
        "WWMI", "ZZMI", "GIMI"]
    assert asset_spec("GIMI").capture == "gimi"
    assert asset_spec("ZZMI").capture == "zzz"
    assert asset_spec("WWMI").capture == "wwmi"
    assert game_profile("hsr").asset is None
    archive = asset_spec("SVP").unreal_archive
    assert extraction_profile("silver_palace").asset_type == "SVP" and asset_spec("NTE").unreal_archive is None
    assert asset_spec("SVP").folder_fields == ("game_folder", "key_manifest", "mappings")
    assert asset_spec("SVP").optional_fields == ("mappings",) and not asset_spec("SVP").requires("mappings")
    assert asset_spec("NTE").requires("mappings")
    assert archive.allow_extra_chains
    assert archive.engine.startswith("GAME_") and archive.archive_folders and archive.recursive_archives is True
    assert [archive.recursive_for(folder) for folder in archive.archive_folders] == [False, True, True]
    assert archive.folder(archive.animation_root, "Hero01").endswith("/Hero01")
    assert archive.rig_mesh.search("SK_Hero01_Body01") and archive.exclude_meshes.search("SK_Hero01_State01_Body01")
    assert game_profile("unknown") is None
    assert game_profile(None) is None
    assert [fmt.id for fmt in format_profiles()] == [
        "rabbitfx", "gimi", "zzmi", "wwmi", "srmi", "raw"]
    assert game_profile("zzz").formats == ("zzmi",)
    assert format_profile("wwmi").handlers == frozenset(
        {"merged_skeleton_program", "native_component_skeleton", "sparse_present_animation"})
    assert [p.pattern for p in format_profile("wwmi").runtime_markers] == [OLD_WWMI_MARKER]
    assert [p.pattern for p in format_profile("srmi").runtime_markers] == [OLD_SRMI_MARKER]


def test_new_format_and_game_work_without_code(tmp_path):
    game_dir = tmp_path / "games"
    format_dir = tmp_path / "format_profiles"
    game_dir.mkdir()
    format_dir.mkdir()
    for path in PROFILE_DIRECTORY.glob("*.json"):
        shutil.copy(path, game_dir / path.name)
    for path in FORMAT_DIRECTORY.glob("*.json"):
        shutil.copy(path, format_dir / path.name)
    example_format = {
        "schema": 1,
        "id": "exfmt",
        "label": "Example Format",
        "order": 70,
        "texture_namespace": {"name": "ExampleNS"},
        "runtime_markers": [r"\\examplens\\marker"],
        "detection": {
            "runtime": {"exfmt_runtime_marker": 100},
            "texture_api": {"examplens_settextures": 45},
        },
        "vocabulary": {
            "bone_offset_variable": "$\\ExampleNS\\vg_offset",
            "shapekey_id_variable": "$\\ExampleNS\\shapekey_id",
            "shapekey_value_variable": "$\\ExampleNS\\shapekey_value",
        },
    }
    example_game = {
        "schema": 1,
        "id": "examplegame",
        "label": "Example Game",
        "order": 50,
        "formats": ["exfmt"],
        "detection": {"evidence": {"exfmt_runtime_marker": 100}},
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
    (format_dir / "exfmt.json").write_text(json.dumps(example_format), encoding="utf-8")
    (game_dir / "examplegame.json").write_text(json.dumps(example_game), encoding="utf-8")

    with use_profile_directory(game_dir, format_dir):
        text_sections = {
            r"Constants": [r"global \ExampleNS\marker = 1",
                           r"global $shapekey_vertex_offset_batch1 = 3"],
            r"CommandList\ExampleNS\SetTextures": ["ps-t0 = ResourceExampleDiffuse"],
            r"CommandListDrawSlider.Shape01": [r"x87 = $shape01 * x87"],
            r"CommandListSetshape01": [
                r"$\ExampleNS\shapekey_id = 161",
                r"$\ExampleNS\shapekey_value = $shape01"],
        }
        detection = detect_game(text_sections)
        assert (detection.game, detection.runtime, detection.texture_api) == (
            "examplegame", "exfmt", "exfmt")
        assert _semantic_texture_role(r"Resource\ExampleNS\Diffuse") == "diffuse"

        shape_sections = sections(SPARSE_SHAPE_TEXT)
        sliders = extract_shape_sliders(
            shape_sections, extract_resources(shape_sections), include_derived=True)
        assert len(sliders) == 1
        assert sliders[0].get("shape_id") == 161

    assert game_profile("examplegame") is None
    assert format_profile("exfmt") is None


def test_every_condition_kind_has_an_evaluator():
    assert CONDITION_EVALUATORS.keys() == CONDITION_KINDS.keys()


def test_new_format_declares_a_composite_detection_rule(tmp_path):
    game_dir = tmp_path / "games"
    format_dir = tmp_path / "format_profiles"
    game_dir.mkdir()
    format_dir.mkdir()
    for path in PROFILE_DIRECTORY.glob("*.json"):
        shutil.copy(path, game_dir / path.name)
    for path in FORMAT_DIRECTORY.glob("*.json"):
        shutil.copy(path, format_dir / path.name)
    (format_dir / "exfmt.json").write_text(json.dumps({
        "schema": 1, "id": "exfmt", "label": "Example Format", "order": 70,
        "texture_namespace": {"name": "ExampleNS"},
        "detection": {"rules": [{
            "id": "example_route",
            "require": {
                "route": {"kind": "line", "pattern": r"^\$example_route\s*=\s*1\b"},
                "blend": {"kind": "blend_binding", "slot": 3},
                "texture": {"kind": "namespace_texture", "namespace": "ExampleNS"},
            },
            "optional": {"textures": {"kind": "legacy_direct_texture"}},
            "unless": [{"kind": "runtime_marker", "format": "srmi"}],
            "emit": [{"code": "exfmt_route", "at": "route"},
                     {"code": "exfmt_route_textures", "at": "textures"}],
        }]},
    }), encoding="utf-8")
    (game_dir / "examplegame.json").write_text(json.dumps({
        "schema": 1, "id": "examplegame", "label": "Example Game", "order": 50,
        "formats": ["exfmt"], "detection": {"evidence": {"exfmt_route": 80}},
    }), encoding="utf-8")
    mod = {
        "TextureOverrideBody": [r"$example_route = 1",
                                "vb3 = ResourceBodyBlend",
                                r"run = CommandList\ExampleNS\SetTextures"],
        "ResourceBodyBlend": ["filename = body.buf"],
    }

    def codes(sections):
        detection = detect_game(sections)
        return detection.game, {item.code for item in detection.evidence}

    with use_profile_directory(game_dir, format_dir):
        game, found = codes(mod)
        assert game == "examplegame"
        assert "exfmt_route" in found
        # An optional condition that did not match emits nothing.
        assert "exfmt_route_textures" not in found
        # Every required condition must hold.
        game, found = codes({**mod, "TextureOverrideBody": [
            r"$example_route = 1", r"run = CommandList\ExampleNS\SetTextures"]})
        assert (game, "exfmt_route" in found) == ("unknown", False)
        # A matching ``unless`` condition suppresses the rule.
        game, found = codes({**mod, "Constants": ["namespace = SRMI"]})
        assert "exfmt_route" not in found


def test_new_profile_works_without_code(tmp_path):
    for path in PROFILE_DIRECTORY.glob("*.json"):
        shutil.copy(path, tmp_path / path.name)
    example = {
        "schema": 1,
        "id": "examplegame",
        "label": "Example Game",
        "order": 50,
        "formats": ["rabbitfx"],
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


_MINIMAL = {"schema": 1, "id": "examplegame", "label": "Example Game", "formats": []}


def _archive_asset(change):
    """A valid profile-driven archive Asset spec with *change* applied (None removes a key)."""
    archive = {"engine": "GAME_UE5_4", "content_root": "Game/Content", "archive_folders": ["Game/Content/Paks"],
               "recursive_archives": False, "character_roots": ["Client/Content/Characters"],
               "character_meshes": "{character}/Meshes", "rig_mesh": "_Body$",
               "animation_root": "Client/Content/Animations/{character}", "base_color_parameter": "BaseMap"}
    asset = {"type": "XMI", "layout": "component_metadata", "extraction": "examplegame", "unreal_archive": archive}
    for key, value in change.items():
        target = asset if key in ("extraction", "layout", "index_dialect") else archive
        if value is None:
            target.pop(key, None)
        else:
            target[key] = value
    return asset


def _extraction_fields(backend):
    spec = extraction_profile(backend).asset
    return dict(extraction=backend, extraction_paths=dict(spec.extraction_paths),
                extraction_materials=dict(spec.extraction_materials))


@pytest.mark.parametrize("mutate, fragment", [
    pytest.param(lambda d: d.update(bogus=1), "bogus", id="unknown-top-level-key"),
    pytest.param(lambda d: d.update(schema=2), "schema", id="schema-not-one"),
    pytest.param(lambda d: d.update(notes=5), "notes", id="notes-not-text"),
    pytest.param(lambda d: d.update(id="unknown"), "reserved", id="reserved-id"),
    pytest.param(lambda d: d.update(id="other"), "file name stem", id="id-not-file-stem"),
    pytest.param(lambda d: d.update(formats=["missing"]), "missing", id="unknown-format"),
    pytest.param(lambda d: d.update(detection={"evidence": {"not_a_code": 10}}),
                 "not_a_code", id="unknown-evidence-code"),
    pytest.param(lambda d: d.update(detection={"evidence": {"rabbitfx_settextures": True}}),
                 "rabbitfx_settextures", id="evidence-strength-bool"),
    pytest.param(lambda d: d.update(detection={"evidence": {"rabbitfx_settextures": 0}}),
                 "rabbitfx_settextures", id="evidence-strength-zero"),
    pytest.param(lambda d: d.update(asset_type="XXMI"), "asset_type", id="legacy-asset-type-key"),
    pytest.param(lambda d: d.update(asset=[]), "asset", id="asset-not-object"),
    pytest.param(lambda d: d.update(asset={"type": "xmi", "layout": "component_metadata"}),
                 "asset.type", id="asset-type-bad-pattern"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "unknown_layout"}),
                 "asset.layout", id="unknown-layout"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": ["hash_components"]}),
                 "asset.layout", id="layout-not-text"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "hash_components"}),
                 "asset.index_dialect", id="index-dialect-missing-for-hash-layout"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "hash_components",
                                           "index_dialect": "bogus"}),
                 "asset.index_dialect", id="unknown-index-dialect"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "component_metadata",
                                           "index_dialect": "gimi"}),
                 "asset.index_dialect", id="index-dialect-forbidden-for-component-metadata"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "component_metadata",
                                           "face_alignment": True}),
                 "asset.face_alignment", id="hash-only-capability-on-component-metadata"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "hash_components",
                                           "index_dialect": "gimi", "face_alignment": "yes"}),
                 "asset.face_alignment", id="capability-not-boolean"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "component_metadata",
                                           "clip_label_pattern": "(a)(b)"}),
                 "asset.clip_label_pattern", id="clip-label-pattern-needs-one-group"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "component_metadata",
                                           "clip_label_pattern": "("}),
                 "asset.clip_label_pattern", id="invalid-clip-label-pattern"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "component_metadata", "extraction": "zzz"}),
                 "asset.extraction_paths", id="missing-extraction-paths"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "component_metadata",
                                           "extraction": "unknown"}),
                 "asset.extraction", id="unknown-extraction-backend"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "component_metadata",
                                           "capture": "unknown"}),
                 "asset.capture", id="unknown-capture-family"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "component_metadata",
                                           "bogus": 1}),
                 "asset.bogus", id="unknown-asset-key"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "component_metadata",
                                           "add_fields": ["unknown_field"]}),
                 "asset.add_fields", id="unknown-add-field"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "component_metadata",
                                           "folder_fields": ["aes_key", "aes_key"]}),
                 "asset.folder_fields", id="duplicate-folder-field"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "component_metadata",
                                           "folder_fields": "aes_key"}),
                 "asset.folder_fields", id="folder-fields-not-list"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "component_metadata",
                                           "settings_fields": ["folder"]}),
                 "asset.settings_fields", id="unknown-settings-field"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "component_metadata",
                                           "optional_fields": [[]]}),
                 "asset.optional_fields", id="optional-field-invalid-type"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "component_metadata",
                                           "optional_fields": ["mappings"]}),
                 "asset.optional_fields", id="optional-field-not-listed"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "component_metadata",
                                           "folder_fields": ["game_folder"], "optional_fields": ["game_folder"]}),
                 "asset.optional_fields", id="optional-field-not-optional"),
    *[pytest.param(lambda d, value=value: d.update(asset=dict(
        _archive_asset({}), package_mods={"preview_limits": value})),
        "asset.package_mods.preview_limits", id=f"invalid-preview-{key}")
      for key, value in [("type", None), ("bool", {"indices": True}), ("zero", {"vertices": 0}),
                         ("ceiling", {"buffer_mib": 257}), ("unknown", {"uv": 1})]],
    pytest.param(lambda d: d.update(asset=dict(_archive_asset({}), package_mods={"content_root": "AB/Content/"})),
                 "asset.package_mods", id="archive-duplicate-package-root"),
    *[pytest.param(lambda d, change=change: d.update(asset=_archive_asset(change)), fragment, id=name)
      for name, change, fragment in [
          ("archive-unknown-key", {"bogus": 1}, "asset.unreal_archive.bogus"),
          ("archive-missing-engine", {"engine": None}, "asset.unreal_archive.engine"),
          ("archive-bad-engine", {"engine": "UE5"}, "asset.unreal_archive.engine"),
          ("archive-missing-folders", {"archive_folders": None}, "asset.unreal_archive.archive_folders"),
          ("archive-malformed-folder", {"archive_folders": [{}]}, "asset.unreal_archive.archive_folders"),
          ("archive-duplicate-folder", {"archive_folders": ["Paks", "paks"]}, "asset.unreal_archive.archive_folders"),
          ("archive-escaping-folder", {"archive_folders": ["../Paks"]}, "asset.unreal_archive.archive_folders"),
          ("archive-absolute-folder", {"archive_folders": ["C:/Paks"]}, "asset.unreal_archive.archive_folders"),
          ("archive-non-virtual-root", {"character_roots": ["Game/Characters"]}, "asset.unreal_archive.character_roots"),
          ("archive-template-outside-segment", {"character_meshes": "A{character}/Meshes"},
           "asset.unreal_archive.character_meshes"),
          ("archive-meshes-without-character", {"character_meshes": "Meshes"}, "asset.unreal_archive.character_meshes"),
          ("archive-animation-without-character", {"animation_root": "Client/Content/Anim"},
           "asset.unreal_archive.animation_root"),
          ("archive-bad-chain-flag", {"allow_extra_chains": 1}, "asset.unreal_archive.allow_extra_chains"),
          ("archive-bad-rig-pattern", {"rig_mesh": "("}, "asset.unreal_archive.rig_mesh"),
          ("archive-unknown-flat-root", {"non_recursive_archive_folders": ["Unknown"]},
           "asset.unreal_archive.non_recursive_archive_folders"),
          ("archive-not-boolean-recursion", {"recursive_archives": "yes"}, "asset.unreal_archive.recursive_archives"),
          ("archive-unknown-companion-rest", {"companion_rest": "some"}, "asset.unreal_archive.companion_rest"),
          ("archive-malformed-companion-rest", {"companion_rest": []}, "asset.unreal_archive.companion_rest"),
          ("archive-code-extraction-id", {"extraction": "nte"}, "asset.extraction"),
          ("archive-missing-extraction", {"extraction": None}, "asset.extraction"),
          ("archive-hash-layout", {"layout": "hash_components", "index_dialect": "gimi"}, "asset.unreal_archive"),
      ]],
    pytest.param(lambda d: d.update(view={"bogus": 1}), "view.bogus", id="unknown-view-key"),
    pytest.param(lambda d: d.update(view={"upright_rotation": 1}), "view.upright_rotation",
                 id="upright-rotation-not-boolean"),
    pytest.param(lambda d: d.update(view={"initial_rotation_y_deg": True}),
                 "view.initial_rotation_y_deg", id="initial-rotation-bool"),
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
        {"texture_apis": ["rabbitfx"], "fields": {"direct_specular_model": "made_up"}}]),
        "made_up", id="unknown-specular-model"),
    pytest.param(lambda d: d.update(materials=[
        {"texture_apis": [], "fields": {}}]), "texture_apis", id="empty-texture-apis"),
    pytest.param(lambda d: d.update(modules=[]), "modules", id="modules-not-object"),
    pytest.param(lambda d: d.update(modules={"export": {}}), "modules.export",
                 id="unknown-pipeline"),
    pytest.param(lambda d: d.update(modules={"load_mod": {"skinning": "buffer_draws"}}),
                 "modules.load_mod.skinning", id="unknown-slot"),
    pytest.param(lambda d: d.update(modules={"load_mod": {"controls": "buffer_draws"}}),
                 "unknown controls module", id="module-from-another-slot"),
    pytest.param(lambda d: d.update(modules={"load_mod": {"controls": 3}}),
                 "modules.load_mod.controls", id="module-id-not-text"),
    pytest.param(lambda d: d.update(modules={"load_mod": {"toggle_discovery": "made_up"}}),
                 "unknown toggle_discovery module", id="unknown-toggle-discovery-module"),
    pytest.param(lambda d: d.update(modules={"load_package_mod": {"package_index": "made_up"}}),
                 "unknown package_index module", id="unknown-package-module"),
    pytest.param(lambda d: d.update(modules={"load_package_mod": {"package_index": "unreal_iostore"}}),
                 "modules.load_package_mod", id="package-module-without-package-mods"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "component_metadata",
                                           **_extraction_fields("nte"),
                                           "package_mods": {"content_root": "AB/Content/", "engine": "GAME_UE5_4"}}),
                 "modules.load_package_mod", id="package-mods-without-package-module"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "component_metadata",
                                           "package_mods": {"content_root": "AB/Content/", "engine": "GAME_UE5_4"}}),
                 "asset.package_mods", id="package-mods-without-extraction"),
    pytest.param(lambda d: d.update(asset={"type": "XMI", "layout": "hash_components",
                                           "index_dialect": "gimi", "extraction": "gi",
                                           "package_mods": {"content_root": "AB/Content/", "engine": "GAME_UE5_4"}}),
                 "asset.package_mods", id="package-mods-on-hash-layout"),
    pytest.param(lambda d: d.update(
        asset={"type": "XMI", "layout": "component_metadata", "extraction": "nte",
               "package_mods": {"content_root": "../Content/"}},
        modules={"load_package_mod": {"package_index": "unreal_iostore"}}),
        "asset.package_mods.content_root", id="package-mods-bad-content-root"),
    pytest.param(lambda d: d.update(
        asset={"type": "XMI", "layout": "component_metadata", "extraction": "nte",
               "package_mods": {"content_root": "AB/Content/", "bogus": 1}},
        modules={"load_package_mod": {"package_index": "unreal_iostore"}}),
        "asset.package_mods.bogus", id="package-mods-unknown-key"),
    pytest.param(lambda d: d.update(
        asset={"type": "XMI", "layout": "component_metadata", "extraction": "nte",
               "package_mods": {"content_root": "AB/Content/", "engine": "invalid"}},
        modules={"load_package_mod": {"package_index": "unreal_iostore"}}),
        "asset.package_mods.engine", id="package-mods-invalid-engine"),
    pytest.param(lambda d: d.update(geometry={"packed_half_uvs": "yes"}),
                 "geometry.packed_half_uvs", id="invalid-packed-uv-flag"),
    pytest.param(lambda d: d.update(geometry={"uv_layouts": [{"stride": 4, "offset": 2, "format": "<ee"}]}),
                 "geometry.uv_layouts[0]", id="uv-pair-outside-stride"),
    pytest.param(lambda d: d.update(geometry={"uv_layouts": [
        {"stride": 36, "offset": 16, "format": "<ee"},
        {"stride": 36, "offset": 20, "format": "<ff"}]}),
                 "geometry.uv_layouts[1]", id="duplicate-uv-stride"),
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


@pytest.mark.parametrize("backend, changes", [
    (None, {}),
    ("wuwa", {"unknown": "Directory"}),
    ("wuwa", {"body_folders": ["Nested/Body"]}),
    ("wuwa", {"body_folders": ["Body", "body"]}),
    ("wuwa", {"role_root": "Client/Content/Role"}),
    ("wuwa", {"role_root": ["Role"]}),
    ("wuwa", {"paks_candidates": []}),
    ("wuwa", {"paks_candidates": ["Root", "root"]}),
    ("nte", {"archive_dirs": ["PatchPaks", "Paks"]}),
    ("nte", {"player_roots": "Player"}),
    ("gi", {"block_dirs": ["Base"]}),
    ("zzz", {"unsupported_data": "Other"}),
    *(("wuwa", {"paks_candidates": [value]}) for value in (
        None, 3, "", ".", "..", "../root", "a/../b", "/a", "a//b", "a/", "a/./b", "C:/a",
        "C:a", "a/b:c", r"a\b", r"\\server\share", "a/NUL", "a. ", "a\n",
    )),
])
def test_extraction_paths_are_backend_specific_and_relative(tmp_path, backend, changes):
    paths = dict(extraction_profile(backend or "wuwa").asset.extraction_paths)
    asset = {"type": "XMI", "layout": "component_metadata", "extraction_paths": {**paths, **changes}}
    if backend:
        asset["extraction"] = backend
    (tmp_path / "examplegame.json").write_text(json.dumps(dict(_MINIMAL, asset=asset)), encoding="utf-8")
    with pytest.raises(GameProfileError, match=r"examplegame.json.*asset.extraction_paths"):
        load_profiles(tmp_path)


@pytest.mark.parametrize("backend, changes", [
    (None, {}),
    ("gi", None),
    ("gi", {"blend_source": None}),
    ("gi", {"blend_destination": "_SrcBlendMode"}),
    ("zzz", {"opacity_scalar": "Unexpected"}),
    ("zzz", {"depth_write": 1}),
    ("nte", {"diffuse_parameter": "Bad/Name"}),
    ("nte", {"opacity_scalar": ""}),
    ("wuwa", {"translucent_switch": "1Switch"}),
    ("wuwa", {"translucent_mask_parameter": ["Mask"]}),
])
def test_extraction_materials_require_the_adapters_parameter_names(tmp_path, backend, changes):
    asset = {"type": "XMI", "layout": "component_metadata"}
    if backend:
        asset.update(_extraction_fields(backend))
    if changes is None:
        del asset["extraction_materials"]
    else:
        asset.setdefault("extraction_materials", {}).update(changes)
    (tmp_path / "examplegame.json").write_text(json.dumps(dict(_MINIMAL, asset=asset)), encoding="utf-8")
    with pytest.raises(GameProfileError, match=r"examplegame.json.*asset.extraction_materials"):
        load_profiles(tmp_path)


@pytest.mark.parametrize("backend, master", [
    ("nte", "Client/Content"),
    ("nte", "Client/Content/../Family"),
    ("wuwa", "Client/Content/Family"),
])
def test_solid_mask_requires_nte_master_package(tmp_path, backend, master):
    asset = dict(type="XMI", layout="component_metadata", solid_mask_master=master, **_extraction_fields(backend))
    (tmp_path / "examplegame.json").write_text(json.dumps(dict(_MINIMAL, asset=asset)), encoding="utf-8")
    with pytest.raises(GameProfileError, match="solid_mask_master"):
        load_profiles(tmp_path)


@pytest.mark.parametrize("assets, fragment", [
    ([{"type": "GIMI"}, {"type": "GIMI"}], "duplicate asset type"),
    ([{"type": "GIMI", "extraction": "gi"}, {"type": "ZZMI", "extraction": "gi"}],
     "duplicate extraction backend"),
])
def test_duplicate_asset_values_name_both_files(tmp_path, assets, fragment):
    for stem, asset in zip(("alpha", "beta"), assets):
        if "extraction" in asset:
            asset = dict(asset, **_extraction_fields(asset["extraction"]))
        data = {"schema": 1, "id": stem, "label": stem.title(), "formats": [],
                "asset": {"layout": "component_metadata", **asset}}
        (tmp_path / f"{stem}.json").write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(GameProfileError) as excinfo:
        load_profiles(tmp_path)

    message = str(excinfo.value)
    assert fragment in message
    assert "alpha.json" in message and "beta.json" in message


_MINIMAL_FORMAT = {"schema": 1, "id": "exfmt", "label": "Example Format"}


def _rule(kind="line", at="a", unless=(), **params):
    """One composite rule with a single required condition ``a``."""
    condition = {"kind": kind, **({"pattern": "x"} if kind == "line" else {}), **params}
    return {"id": "r", "require": {"a": condition}, "unless": list(unless),
            "emit": [{"code": "exfmt_rule", "at": at}]}


@pytest.mark.parametrize("mutate, fragment", [
    pytest.param(lambda d: d.update(bogus=1), "bogus", id="unknown-format-key"),
    pytest.param(lambda d: d.update(runtime_markers=["("]), "runtime_markers[0]",
                 id="bad-runtime-marker-regex"),
    pytest.param(lambda d: d.update(detection={"runtime": {"not_a_code": 10}}),
                 "not_a_code", id="detection-code-outside-vocabulary"),
    pytest.param(lambda d: d.update(vocabulary={"bone_offset_variable": ""}),
                 "bone_offset_variable", id="empty-vocabulary-variable"),
    pytest.param(lambda d: d.update(handlers=["made_up_handler"]), "made_up_handler",
                 id="unknown-handler-id"),
    pytest.param(lambda d: d.update(handlers=["stock_skin_pass_palette"] * 2), "duplicate",
                 id="duplicate-handler-id"),
    pytest.param(lambda d: d.update(skinning={"unformatted_blend": {"16": "made_up"}}),
                 "unknown skinning encoding", id="unknown-blend-encoding"),
    pytest.param(lambda d: d.update(skinning={"unformatted_blend": {"32": "gimi_f32_u32_2"}}),
                 "has stride 16", id="blend-encoding-stride-mismatch"),
    pytest.param(lambda d: d.update(skinning={"unformatted_blend": {"wide": "gimi_f32_u32_2"}}),
                 "Blend stride", id="blend-stride-not-numeric"),
    pytest.param(lambda d: d.update(skinning={"layouts": {}}), "layouts",
                 id="unknown-skinning-key"),
    pytest.param(lambda d: d.update(detection={"rules": [_rule(kind="made_up")]}),
                 "unknown condition kind", id="rule-unknown-condition-kind"),
    pytest.param(lambda d: d.update(detection={"rules": [_rule(pattern="(")]}),
                 "invalid regex", id="rule-bad-regex"),
    pytest.param(lambda d: d.update(detection={"rules": [_rule(kind="blend_binding")]}),
                 "slot", id="rule-condition-missing-parameter"),
    pytest.param(lambda d: d.update(detection={"rules": [_rule(at="missing")]}),
                 "unknown condition name", id="rule-emit-at-unknown-name"),
    pytest.param(lambda d: d.update(detection={"rules": [_rule(), _rule()]}),
                 "duplicate rule id", id="rule-duplicate-id"),
    pytest.param(lambda d: d.update(detection={"rules": [_rule(
        unless=[{"kind": "runtime_marker", "format": "srmi"}])]}),
        "no format 'srmi'", id="rule-unknown-marker-format"),
    pytest.param(lambda d: d.update(detection={"rules": [_rule(
        kind="namespace_texture", namespace="missing")]}),
        "unknown texture namespace", id="rule-unknown-namespace"),
])
def test_invalid_formats_are_rejected(tmp_path, mutate, fragment):
    data = dict(_MINIMAL_FORMAT)
    mutate(data)
    (tmp_path / "exfmt.json").write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(GameProfileError) as excinfo:
        load_formats(tmp_path)

    message = str(excinfo.value)
    assert "exfmt.json" in message
    assert fragment in message


@pytest.mark.parametrize("game, runtime, expected", [
    pytest.param("genshin", "gimi", frozenset({"stock_skin_pass_palette",
                                               "binding_history_palette"}), id="genshin"),
    pytest.param("zzz", "zzmi", frozenset({"compute_concat_palette", "compute_pool_skin", "compute_copy_skin",
                                           "binding_history_palette"}), id="zzz"),
    pytest.param("wuwa", "wwmi", frozenset({"merged_skeleton_program",
                                            "native_component_skeleton",
                                            "sparse_present_animation"}), id="wuwa"),
    pytest.param("unknown", "unknown", HANDLER_IDS, id="nothing-detected"),
    pytest.param("unknown", "zzmi", frozenset({"compute_concat_palette", "compute_pool_skin", "compute_copy_skin",
                                               "binding_history_palette"}),
                 id="runtime-only"),
    pytest.param("hsr", "srmi", frozenset({"binding_history_palette"}), id="hsr"),
    pytest.param("unknown", "rabbitfx", frozenset(), id="format-without-handlers"),
])
def test_enabled_handlers_follow_detected_formats(game, runtime, expected):
    assert enabled_handlers(SimpleNamespace(game=game, runtime=runtime)) == expected


@pytest.mark.parametrize("game, runtime, expected", [
    pytest.param("zzz", "zzmi", {16: "gimi_f32_u32_2"}, id="zzz"),
    pytest.param("unknown", "zzmi", {16: "gimi_f32_u32_2"}, id="runtime-only"),
    pytest.param("genshin", "gimi", {}, id="genshin"),
    pytest.param("wuwa", "wwmi", {}, id="wuwa"),
    pytest.param("unknown", "unknown", {}, id="nothing-detected"),
])
def test_unformatted_blend_layouts_follow_detected_formats(game, runtime, expected):
    detection = SimpleNamespace(game=game, runtime=runtime)
    assert dict(enabled_unformatted_blend(detection)) == expected


def test_duplicate_texture_namespace_names_both_formats(tmp_path):
    for stem in ("alpha", "beta"):
        data = {"schema": 1, "id": stem, "label": stem.title(),
                "texture_namespace": {"name": "SharedNS"}}
        (tmp_path / f"{stem}.json").write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(GameProfileError) as excinfo:
        load_formats(tmp_path)

    message = str(excinfo.value)
    assert "alpha.json" in message and "beta.json" in message


def test_toggle_discovery_slot_defaults_to_static_and_accepts_simulation():
    from core.games import modules as game_modules

    assert game_modules.LOAD_MOD_SLOTS[0] == "toggle_discovery"
    assert tuple(game_modules.DEFAULT_MODULES["load_mod"]) == game_modules.LOAD_MOD_SLOTS
    assert game_modules.parse_modules(None, "examplegame.json")[
        "load_mod"]["toggle_discovery"] == "static_patterns"
    selected = game_modules.parse_modules(
        {"load_mod": {"toggle_discovery": "xxmi_simulation"}}, "examplegame.json")
    assert selected["load_mod"]["toggle_discovery"] == "xxmi_simulation"
    assert selected["load_mod"]["mesh_build"] == "buffer_draws"


def test_package_mod_pipeline_defaults_to_none_and_archive_games_declare_their_modules():
    from core.games import modules as game_modules
    from core.games.registry import package_mod_profiles

    defaults = game_modules.DEFAULT_MODULES["load_package_mod"]
    assert tuple(defaults) == game_modules.LOAD_PACKAGE_MOD_SLOTS
    assert set(defaults.values()) == {"none"}
    assert [profile.id for profile in package_mod_profiles()] == ["nte", "silver_palace"]
    nte = game_profile("nte")
    assert dict(nte.modules["load_package_mod"]) == {
        "package_index": "unreal_iostore", "asset_link": "extraction_source",
        "model_build": "direct_overlay"}
    assert nte.asset.package_mods.content_root == "HT/Content/"
    assert nte.asset.package_mods.preview_limits.buffer_mib == 64
    limits = game_profile("silver_palace").asset.package_mods.preview_limits
    assert (limits.vertices, limits.indices, limits.uv_values, limits.buffer_mib) == (
        1_000_000, 6_000_000, 4_000_000, 128)
    assert "mappings" in nte.asset.folder_fields
    for profile in game_profiles():
        if profile.asset and profile.asset.unreal_archive and profile.asset.package_mods:
            mods, archive = profile.asset.package_mods, profile.asset.unreal_archive
            assert mods.content_root == archive.content_root + "/"
            assert mods.engine == archive.engine
            assert mods.read_container_soft_references == archive.read_container_soft_references
            assert profile.modules["load_package_mod"] == nte.modules["load_package_mod"]
        elif profile.id != "nte":
            assert dict(profile.modules["load_package_mod"]) == dict(defaults)
            assert profile.asset is None or profile.asset.package_mods is None


def test_format_pixel_permissions_stay_scoped(tmp_path):
    import json
    from core.games import formats
    from core.ini import binding_history_palette, skin_pass_palette

    shared, narrow = "commandlistsample", "commandlistlimited"
    profile = json.loads((formats.FORMAT_DIRECTORY / "rabbitfx.json").read_text(encoding="utf-8"))
    profile["id"] = "sample"
    profile["vocabulary"] = dict(skeleton_pixel_helpers=[shared], skin_pass_helpers=[narrow])
    (tmp_path / "sample.json").write_text(json.dumps(profile), encoding="utf-8")
    with formats.use_format_directory(tmp_path):
        assert formats.skeleton_pixel_helpers() == {shared}
        assert shared in binding_history_palette.texture_helpers()
        assert narrow not in binding_history_palette.texture_helpers()
        helpers = skin_pass_palette._helpers()
        assert narrow in helpers
        commands = {"caller": [(None, "run = " + narrow)], narrow: [("post", "vb1 = resourceother")]}
        assert "caller" not in binding_history_palette.safe_call_sections(commands, helpers)
