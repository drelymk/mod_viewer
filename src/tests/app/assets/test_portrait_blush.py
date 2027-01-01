"""Static portrait parameters require complete, matching native evidence."""

import hashlib
from types import SimpleNamespace

from app.assets import portrait
from app.assets.game_extract.archive_assets import _portrait
from app.assets.game_extract.materials import MaterialReader
from app.assets.game_extract.unreal_materials import cached_parameters
from app.assets.material_evidence import material_id


def test_face_multiplier_uses_native_linear_color_and_rejects_ambiguity(tmp_path):
    mask = dict(channel="a", uv=1, uv_switch="UseSecondUv", depth_fade=[100, 300])
    profile = dict(face="Parent", faceMulColor="Tint", faceMulMask=mask)
    native = dict(parent="Parent", vectors={"tint": dict(R=1, G=0.5, B=0.45, A=1)}, floats={},
                  switches={"UseSecondUv": True})
    assert portrait.face_color("Tint", native) == [1, 0.5, 0.45]
    data = _portrait(SimpleNamespace(portrait=profile), dict(native=native, effective=native, params={}), tmp_path, "paint")
    assert data["face_color"] == [1, 0.5, 0.45]
    assert data["face_color_uv"] == 1
    assert portrait.face_color_uv(mask, dict(native, switches={"UseSecondUv": False})) == 0
    assert portrait.face_color_uv(mask, dict(native, switches={"UseSecondUv": 1})) is None
    assert portrait.face_color_uv(mask, dict(native, switches={}), 1) == 1
    assert portrait.face_color("Tint", dict(native, vectors={}), data["face_color"]) == data["face_color"]
    for value in (None, dict(R=1, G=float("nan"), B=1), dict(R=-1, G=1, B=1)):
        assert portrait.face_color("Tint", dict(native, vectors={"Tint": value}), data["face_color"]) is None
    assert portrait.face_color("Tint", dict(native, vectors={"Tint": native["vectors"]["tint"], "tint": None})) is None


def test_static_blush_extraction_and_section_proof(tmp_path):
    config = dict(model="mirrored_uv", center=[0.5, 0.5], offset_y_scale=0.1, radius_scale=0.01,
                  parameters=dict(color="Tint", offset_x="X", offset_y="Y", width="Width", smooth="Smooth"))
    profile = dict(face="Parent", static_blush=config)
    native = dict(parent="Parent", package="Material", textures={"Base": dict(package="Image")},
                  vectors={"tint": dict(R=1, G=0.6, B=0.7)}, floats=dict(X=0.12, Y=0.15, Width=0.1, Smooth=0.7))
    values = portrait.blush_values(config, native)
    assert values == dict(color=[1, 0.6, 0.7], offset_x=0.12, offset_y=0.15, width=0.1, smooth=0.7)
    result = _portrait(SimpleNamespace(portrait=profile), dict(native=native, effective=native), tmp_path, "paint")
    assert result["blush"] == values
    row = dict(object="mesh", first_index=0, index_count=3, material=material_id(native), geometry_hash="hash",
               vertex_sha256=hashlib.sha256(b"vertices").hexdigest(), index_sha256=hashlib.sha256(b"indices").hexdigest())
    document = dict(game="game", components=[row], materials={row["material"]: native})
    section = portrait.face_sections(document, "game", profile)["mesh", 0, 3]
    unreal = dict(material="Material", textures={"Base": "Image"})
    assert portrait.face_matches(section, unreal, "hash", b"vertices", b"indices")
    ambiguous = dict(unreal, textures={"Base": "Image", "base": "Other"})
    assert not portrait.face_matches(section, ambiguous, "hash", b"vertices", b"indices")
    assert not portrait.face_matches(section, unreal, "hash", b"changed", b"indices")
    assert not portrait.face_matches(section, dict(unreal, textures={"Base": "Other"}), "hash", b"vertices", b"indices")
    document["components"].append(row)
    assert portrait.face_sections(document, "game", profile)["mesh", 0, 3] is None


def test_static_blush_rejects_missing_ambiguous_and_invalid_values():
    config = dict(parameters=dict(color="Tint", offset_x="X", offset_y="Y", width="Width", smooth="Smooth"))
    native = dict(vectors={"Tint": dict(R=1, G=0.5, B=0.5)}, floats=dict(X=0, Y=0, Width=1, Smooth=1))
    for change in ({"x": 0}, {"Smooth": 0}, {"Width": float("nan")}, {"Y": True}):
        assert portrait.blush_values(config, dict(native, floats={**native["floats"], **change})) is None
    assert portrait.blush_values(config, dict(native, vectors={})) is None
    defaults = portrait.blush_values(config, native)
    partial = dict(native, floats={"width": 0.25})
    assert portrait.blush_values(config, partial, defaults) == dict(defaults, width=0.25)
    assert portrait.blush_values(config, dict(partial, floats={"width": 0.25, "Width": 1}), defaults) is None


def test_static_blush_inherits_cooked_defaults_with_child_overrides(tmp_path):
    names = dict(color="Tint", offset_x="X", offset_y="Y", width="Width", smooth="Smooth")
    config = dict(parameters=names)
    def info(name):
        return dict(Name=name, Association="GlobalParameter", Index=-1)

    child, master = "Client/Content/Child", "Client/Content/Master"
    rows = {
        child: dict(Type="MaterialInstanceConstant", Properties=dict(
            Parent=dict(ObjectPath="/Game/Master.0"),
            ScalarParameterValues=[dict(ParameterInfo=info("width"), ParameterValue=0.2)])),
        master: dict(Type="Material", CachedExpressionData=dict(
            RuntimeEntries=dict(ParameterInfoSet=[info(n) for n in ("X", "Y", "Width", "Smooth")]),
            ScalarValues=[0.1, 0.2, 0.3, 0.4],
            **{"RuntimeEntries[1]": dict(ParameterInfoSet=[info("Tint")])},
            VectorValues=[dict(R=1, G=0.5, B=0.5, A=1)])),
    }
    parameters = dict(vectors={"color": "Tint"}, floats={k: v for k, v in names.items() if k != "color"})
    reader = MaterialReader(lambda path, folder: [rows[path]], tmp_path, None, inherit=True,
                            surface_parameters=parameters)
    facts = reader.facts(child)
    assert portrait.blush_values(config, facts["effective"]) == dict(
        color=[1, 0.5, 0.5], offset_x=0.1, offset_y=0.2, width=0.2, smooth=0.4)
    assert facts["native"]["floats"] == {"width": 0.2}
    cached = rows[master]["CachedExpressionData"]
    cached["RuntimeEntries"]["ParameterInfoSet"].append(info("width"))
    cached["ScalarValues"].append(0.9)
    assert "Width" not in cached_parameters(rows[master], parameters)["floats"]
