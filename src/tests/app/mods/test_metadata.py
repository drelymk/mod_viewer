import json

import pytest

from app.mods import metadata


def test_metadata_domains_serialize_updates_and_preserve_failed_replacement(
        tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.mods import metadata_storage

    root = str(tmp_path)
    path = tmp_path / metadata.METADATA_NAME
    path.write_text(json.dumps({"future": {"keep": True}}), encoding="utf-8")
    ready = Barrier(3)

    def update(operation):
        ready.wait(timeout=10)
        return operation()

    operations = [
        lambda: metadata.save_mesh_names(root, {"mesh-01": "Part"}),
        lambda: metadata.save_rig_pose_preset(root, {
            "id": "pose-01", "name": "Pose", "roots": [], "joints": []}),
        lambda: metadata.save_present_name(
            root, metadata.PRESENT_NAMES_KEY, 0, "Style"),
    ]
    with ThreadPoolExecutor(max_workers=3) as workers:
        results = list(workers.map(update, operations))
    assert all(result["saved"] for result in results)
    saved = metadata.load(root)
    assert saved == {
        "future": {"keep": True}, "mesh_names": {"mesh-01": "Part"},
        "rig": {"version": 1, "presets": [{
            "id": "pose-01", "name": "Pose", "roots": [], "joints": []}]},
        "present_names": {metadata.PRESENT_NAMES_KEY: {"0": "Style"}},
    }
    before = path.read_bytes()

    def fail_replace(*_args):
        raise OSError("metadata replacement failed")

    with monkeypatch.context() as patch:
        patch.setattr(metadata_storage.os, "replace", fail_replace)
        with pytest.raises(OSError, match="metadata replacement failed"):
            metadata.rename_rig_pose_preset(root, "pose-01", "Changed")
    assert path.read_bytes() == before
    assert metadata.save_present_name(
        root, metadata.PRESENT_NAMES_KEY, 0, "Updated")["saved"]
    assert metadata.rig_pose_presets(root)["presets"] == saved["rig"]["presets"]


def test_save_weight_selected_bones_preserves_unrelated_metadata(tmp_path):
    path = tmp_path / metadata.METADATA_NAME
    original = {
        "mesh_names": {"mesh": "Component01"},
        "weight": {"future_option": "preserve"},
    }
    path.write_text(json.dumps(original), encoding="utf-8")

    result = metadata.save_weight_selected_bones(str(tmp_path), [
        {"source": "Component02\\Component02Blend.buf", "bone_id_offset": 0,
         "bone_ids": [53, True, 45, -1, 53, 49]},
    ])

    assert result["saved"] is True
    assert metadata.weight_selected_bones(str(tmp_path)) == result["selected_bones"]
    saved_bytes = path.read_bytes()
    assert metadata.save_weight_selected_bones(str(tmp_path), "invalid")["saved"] is False
    assert path.read_bytes() == saved_bytes
    assert result["selected_bones"] == [{
        "source": "Component02/Component02Blend.buf", "bone_id_offset": 0,
        "source_key": "component02/component02blend.buf|offset=0",
        "bone_ids": [45, 49, 53],
    }]
    assert json.loads(path.read_text(encoding="utf-8")) == {
        **original,
        "weight": {
            "future_option": "preserve",
            "selected_bones": [{
                "source": "Component02/Component02Blend.buf", "bone_id_offset": 0,
                "source_key": "component02/component02blend.buf|offset=0",
                "bone_ids": [45, 49, 53],
            }],
        },
    }


def test_rig_pose_preset_lifecycle_preserves_unrelated_metadata(tmp_path):
    preset = {
        "id": "pose-1",
        "name": "  Look Left ",
        "roots": [{"joint_signature": '["component01#bone=7"]'}],
        "joints": [{"joint_signature": '["component01#bone=8"]',
                    "rotation": [0, 0, 2, 0]}],
    }
    result = metadata.save_rig_pose_preset(str(tmp_path), preset)
    assert result["saved"] is True
    assert result["preset"] == {
        "id": "pose-1", "name": "Look Left",
        "roots": [{"joint_signature": '["component01#bone=7"]'}],
        "joints": [{"joint_signature": '["component01#bone=8"]',
                    "rotation": [0, 0, 2, 0]}],
    }

    path = tmp_path / metadata.METADATA_NAME
    saved = json.loads(path.read_text(encoding="utf-8"))
    saved["future"] = {"keep": True}
    path.write_text(json.dumps(saved), encoding="utf-8")

    renamed = metadata.rename_rig_pose_preset(
        str(tmp_path), "pose-1", "  Turned  ")
    assert renamed["saved"] is True
    assert renamed["preset"]["id"] == "pose-1"
    assert renamed["preset"]["name"] == "Turned"
    deleted = metadata.delete_rig_pose_preset(str(tmp_path), "pose-1")
    assert deleted["saved"] is True
    final = json.loads(path.read_text(encoding="utf-8"))
    assert final["future"] == {"keep": True}
    assert final["rig"] == {"version": 1, "presets": []}


def test_humanoid_control_rig_lifecycle_preserves_presets_and_metadata(tmp_path):
    value = {
        "version": 2,
        "model_rig_builder_version": metadata.MODEL_RIG_BUILDER_VERSION,
        "model_rig_identity": "a" * 64,
        "controls": {
            "leftShoulder": {
                "semantic": {"sideN": -0.18, "height01": 0.7,
                              "depthN": 0.01},
                "joint_id": 17,
            },
        },
    }
    metadata.save_rig_pose_preset(str(tmp_path), {
        "id": "pose-1", "name": "Pose", "roots": [], "joints": [],
    })
    path = tmp_path / metadata.METADATA_NAME
    data = json.loads(path.read_text(encoding="utf-8"))
    data["future"] = {"keep": True}
    data["rig"]["limb_mappings"] = {"legacy": "discard"}
    data["rig"]["future_option"] = {"keep": True}
    path.write_text(json.dumps(data), encoding="utf-8")

    semantic = {"version": 2, "controls": {"leftShoulder": {
        "semantic": value["controls"]["leftShoulder"]["semantic"]}}}
    assert metadata.save_humanoid_control_rig(str(tmp_path), semantic)["saved"] is True
    before = path.read_bytes()
    assert metadata.save_humanoid_control_rig(str(tmp_path), {
        "version": 2, "controls": value["controls"],
    })["saved"] is False
    assert path.read_bytes() == before
    assert metadata.humanoid_control_rig(str(tmp_path)) == semantic
    older = {**value, "model_rig_builder_version": metadata.MODEL_RIG_BUILDER_VERSION - 1}
    data["rig"]["humanoid_control_rig"] = older
    path.write_text(json.dumps(data), encoding="utf-8")
    before = path.read_bytes()
    assert metadata.humanoid_control_rig(str(tmp_path)) == older
    assert path.read_bytes() == before
    assert metadata.save_humanoid_control_rig(str(tmp_path), older)["saved"] is False
    assert path.read_bytes() == before
    result = metadata.save_humanoid_control_rig(str(tmp_path), value)

    assert result["saved"] is True
    assert metadata.humanoid_control_rig(str(tmp_path)) == value
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["rig"]["presets"] == data["rig"]["presets"]
    assert "limb_mappings" not in saved["rig"]
    assert saved["rig"]["future_option"] == {"keep": True}
    assert saved["future"] == {"keep": True}

    cleared = metadata.clear_humanoid_control_rig(str(tmp_path))
    assert cleared["saved"] is True
    final = json.loads(path.read_text(encoding="utf-8"))
    assert "humanoid_control_rig" not in final["rig"]
    assert final["rig"]["presets"] == data["rig"]["presets"]


@pytest.mark.parametrize("invalid", [
    {"version": 3, "controls": {}},
    {"version": 1, "controls": {"unknown": {
        "semantic": {"sideN": 0, "height01": 0, "depthN": 0}}}},
    {"version": 1, "controls": {"chest": {
        "semantic": {"sideN": True, "height01": 0, "depthN": 0}}}},
    {"version": 1, "controls": {"chest": {
        "semantic": {"sideN": 0, "height01": 0, "depthN": 0},
        "joint_id": -1}}},
])
def test_save_humanoid_control_rig_rejects_malformed_values(tmp_path, invalid):
    result = metadata.save_humanoid_control_rig(str(tmp_path), invalid)
    assert result["saved"] is False
    assert not (tmp_path / metadata.METADATA_NAME).exists()


def test_malformed_humanoid_rig_does_not_hide_valid_pose_presets():
    result = metadata.rig_pose_presets(data={
        "rig": {
            "version": 1,
            "presets": [{"id": "pose-1", "name": "Pose",
                         "roots": [], "joints": []}],
            "humanoid_control_rig": {"version": 9, "controls": {}},
        },
    })
    assert result["presets"][0]["id"] == "pose-1"



def test_rig_pose_preset_metadata_preserves_malformed_entries_for_frontend():
    stored = {
        "rig": {"version": 1, "presets": [{
            "id": "pose-1", "name": "Partial",
            "roots": [None, {"joint_signature": "not-json"}],
            "joints": [{"joint_signature": "[]", "rotation": [1, 2]}],
        }]},
    }

    result = metadata.rig_pose_presets(data=stored)

    assert result["error"] is None
    assert result["presets"] == stored["rig"]["presets"]


@pytest.mark.parametrize("operation", [
    lambda path: metadata.save_rig_pose_preset(path, {
        "id": "pose-2", "name": "New", "roots": [], "joints": [],
    }),
    lambda path: metadata.rename_rig_pose_preset(path, "pose-1", "Renamed"),
    lambda path: metadata.delete_rig_pose_preset(path, "pose-1"),
])
def test_rig_pose_preset_writes_reject_unsupported_metadata_version(
        tmp_path, operation):
    path = tmp_path / metadata.METADATA_NAME
    path.write_text(json.dumps({
        "rig": {"version": 2, "presets": []}, "future": {"keep": True},
    }), encoding="utf-8")

    result = operation(str(tmp_path))

    assert result == {
        "saved": False,
        "error": "Pose preset metadata uses an unsupported version.",
    }
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "rig": {"version": 2, "presets": []}, "future": {"keep": True},
    }


def test_mesh_color_adjustments_normalize_and_preserve_unrelated_metadata(
        tmp_path):
    path = tmp_path / metadata.METADATA_NAME
    original = {"mesh_names": {"mesh": "Component01"}, "weight": {"future": True}}
    path.write_text(json.dumps(original), encoding="utf-8")

    result = metadata.save_mesh_color_adjustment(str(tmp_path), "mesh-key", {
        "hue": 240,
        "saturation": 1.15,
        "brightness": 1.0,
        "contrast": 0.5,
        "red": 0.25,
        "green": 1.0,
        "blue": 2.5,
        "tint": "#AABBCC",
        "tint_strength": 0.4,
    })

    assert result["saved"] is True
    assert json.loads(path.read_text(encoding="utf-8")) == {
        **original,
        "mesh_color_adjustments": {
            "mesh-key": {
                "hue": 180,
                "saturation": 1.15,
                "brightness": 1.0,
                "contrast": 0.5,
                "red": 0.25,
                "green": 1.0,
                "blue": 2.0,
                "tint": "#aabbcc",
                },
        },
    }

    before = path.read_bytes()
    assert metadata.save_mesh_color_adjustment(
        str(tmp_path), "mesh-key", {"brightness": float("nan")})["saved"] is False
    assert path.read_bytes() == before
    assert metadata.save_mesh_color_adjustment(
        str(tmp_path), "mesh-key", {
            "hue": 0, "saturation": 1, "brightness": 1, "contrast": 1,
            "red": 1, "green": 1, "blue": 1,
            "tint": "#ffffff", "tint_strength": 0,
        })["saved"] is True
    assert json.loads(path.read_text(encoding="utf-8")) == original


def test_clear_mesh_color_adjustments_if_unchanged_mixes_and_handles_absent(
        tmp_path):
    path = tmp_path / metadata.METADATA_NAME
    path.write_text(json.dumps({
        "future": {"setting": 7},
        "mesh_color_adjustments": {
            "matching": {"hue": 30},
            "newer": {"hue": 60},
            "malformed": {"hue": "invalid"},
        },
    }), encoding="utf-8")

    result = metadata.clear_mesh_color_adjustments_if_unchanged(
        str(tmp_path), {
            "matching": {"hue": 30},
            "newer": {"hue": 30},
            "absent": {"hue": 30},
            "malformed": {"hue": 30},
        })

    assert result["cleared"] == ["absent", "matching"]
    assert result["preserved"] == ["newer", "malformed"]
    assert result["failed"] == []
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["mesh_color_adjustments"] == {
        "newer": {"hue": 60}, "malformed": {"hue": "invalid"}}
    assert saved["future"] == {"setting": 7}


def test_clear_mesh_color_adjustments_if_unchanged_reports_save_failure(
        tmp_path, monkeypatch):
    path = tmp_path / metadata.METADATA_NAME
    original = {
        "mesh_color_adjustments": {
            "matching": {"hue": 30},
            "newer": {"hue": 60},
        },
    }
    path.write_text(json.dumps(original), encoding="utf-8")

    def fail_save(*_args, **_kwargs):
        raise OSError("metadata write failed")

    monkeypatch.setattr(metadata, "_save", fail_save)
    result = metadata.clear_mesh_color_adjustments_if_unchanged(
        str(tmp_path), {
            "matching": {"hue": 30},
            "newer": {"hue": 30},
        })

    assert result["cleared"] == []
    assert result["preserved"] == ["newer"]
    assert result["failed"] == ["matching"]
    assert json.loads(path.read_text(encoding="utf-8")) == original


def test_hydrate_mesh_color_adjustments_uses_canonical_and_safe_legacy_keys():
    canonical = "mesh:[5,\"A.ini\",\"Component01\",null,null,[3,0,0],[]]"
    second_canonical = canonical.replace("[3,0,0]", "[6,0,0]")
    payload = {"meshes": {
        "Component01-0": {
            "component": "Component01", "drawindexed": [3, 0, 0],
            "identity": {"key": canonical},
        },
        "Component01-1": {
            "component": "Component01", "drawindexed": [6, 0, 0],
            "identity": {"key": second_canonical},
        },
    }}
    adjustment = {
        "hue": 35, "saturation": 1, "brightness": 1, "contrast": 1,
        "red": 1, "green": 1, "blue": 1,
        "tint": "#ffffff",
    }
    hydrated = metadata.hydrate_mesh_color_adjustments(payload, {
        "mesh_color_adjustments": {
            canonical: adjustment,
            "Component01::6,0,0": adjustment,
        },
    })

    assert hydrated == {
        canonical: {**adjustment},
        second_canonical: {**adjustment},
    }


@pytest.mark.parametrize("kind", ["mesh_names", "mesh_color_adjustments", "textures"])
@pytest.mark.parametrize("identity", [None, {}, {"key": ""}, {"key": 5}])
def test_metadata_hydration_requires_canonical_payload_identity(tmp_path, kind, identity):
    entry = {"component": "Component01", "drawindexed": [3, 0, 0]}
    if identity is not None:
        entry["identity"] = identity
    payload = {"meshes": {"mesh-01": entry}, "textures": {}}
    value = {
        "mesh_names": "Legacy",
        "mesh_color_adjustments": {"hue": 30},
        "textures": {"tex_key": "diffuse::texture-01.png", "manual": True},
    }[kind]
    data = {kind: {"Component01::3,0,0": value}}
    with pytest.raises(ValueError, match="canonical identity"):
        if kind == "textures":
            metadata.hydrate_textures(str(tmp_path), payload, data)
        else:
            getattr(metadata, f"hydrate_{kind}")(payload, data)


@pytest.mark.parametrize("content", ["{", "[]", '{"package_textures":[]}', '{"package_textures":{"part":42}}'])
def test_package_texture_save_preserves_invalid_metadata(tmp_path, content):
    from app.mods import metadata_storage

    path = tmp_path / metadata.METADATA_NAME
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        metadata_storage.save_package_texture(tmp_path, "part", "diffuse", "diffuse::Color.dds", reset=False)
    assert path.read_text(encoding="utf-8") == content


def test_package_texture_write_uses_private_temp_and_preserves_other_roles(tmp_path):
    from app.mods import metadata_storage

    existing = tmp_path / (metadata.METADATA_NAME + ".tmp")
    existing.write_bytes(b"untouched")
    assert metadata_storage.save_package_texture(tmp_path, "part", "diffuse", None, reset=True)["saved"]
    assert not (tmp_path / metadata.METADATA_NAME).exists()
    metadata_storage.save_package_texture(tmp_path, "part", "normal_map", None, reset=False)
    metadata_storage.save_package_texture(tmp_path, "part", "diffuse", "diffuse::Color.dds", reset=False)
    metadata_storage.save_package_texture(tmp_path, "part", "diffuse", None, reset=True)
    assert metadata_storage.package_textures(tmp_path) == {"part": {"normal_map": None}}
    assert existing.read_bytes() == b"untouched"
