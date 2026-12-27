import json
import struct
from types import SimpleNamespace

import pytest

from app.assets.game_extract import morphs, nte_layout, pipeline, wuwa_layout

SKELETON = "Client/Content/Synthetic/Skeleton"


def _sequence_file(tmp_path, row):
    file = tmp_path / "sequence.json"
    file.write_text(json.dumps([dict(Type="AnimSequence", Name="Idle", **row)]), encoding="utf-8")
    return str(file)


def _properties(**extra):
    return dict(Skeleton=dict(ObjectPath=SKELETON + ".Skeleton"), SequenceLength=1.0, AdditiveAnimType="AAT_None", **extra)


def test_sequence_reads_unreal5_frame_count_and_track_map(tmp_path):
    keys = [dict(Time=time, Value=time, ArriveTangent=0, LeaveTangent=0, InterpMode="RCIM_Linear",
                 TangentWeightMode="RCTWM_WeightedNone") for time in (0, 1)]
    file = _sequence_file(tmp_path, dict(
        Properties=_properties(), CompressedDataStructure=dict(CompressedNumberOfFrames=3),
        CompressedTrackToSkeletonMapTable=[0, 2], CompressedCurveNames=[dict(DisplayName="Smile")],
        CompressedCurveData=dict(FloatCurves=[dict(FloatCurve=dict(Keys=keys))])))

    item = pipeline.sequence(file, ("Smile",), skeleton=SKELETON)

    assert item["Properties"]["NumFrames"] == 3
    # Morph curves sample at the compressed frame count too.
    assert item["MorphWeights"] == dict(names=["Smile"], data=struct.pack("<3f", 0, .5, 1))
    assert item["Properties"]["TrackToSkeletonMapTable"] == [dict(BoneTreeIndex=0), dict(BoneTreeIndex=2)]
    assert pipeline.is_base_clip(item)


def test_sequence_prefers_authored_fields_over_compressed_ones(tmp_path):
    file = _sequence_file(tmp_path, dict(
        Properties=_properties(NumFrames=5, TrackToSkeletonMapTable=[dict(BoneTreeIndex=1)]),
        CompressedDataStructure=dict(CompressedNumberOfFrames=3), CompressedTrackToSkeletonMapTable=[0, 2]))

    item = pipeline.sequence(file, skeleton=SKELETON)

    assert item["Properties"]["NumFrames"] == 5
    assert item["Properties"]["TrackToSkeletonMapTable"] == [dict(BoneTreeIndex=1)]


def test_sequence_ignores_compressed_track_maps_that_are_not_integers(tmp_path):
    file = _sequence_file(tmp_path, dict(
        Properties=_properties(), CompressedTrackToSkeletonMapTable=[0, "two"]))

    item = pipeline.sequence(file, skeleton=SKELETON)

    assert "TrackToSkeletonMapTable" not in item["Properties"]


def test_morph_sampling_failure_keeps_the_clip(tmp_path, monkeypatch):
    def failing(sequence, names, frames=None):
        raise ValueError("Synthetic curve data is malformed.")

    monkeypatch.setattr(pipeline, "sample_curves", failing)
    file = _sequence_file(tmp_path, dict(Properties=_properties(NumFrames=2), TrackToSkeletonMapTable=[]))

    item = pipeline.sequence(file, ("Smile",), skeleton=SKELETON)

    assert item["MorphWeights"] is None
    assert item["Properties"]["NumFrames"] == 2


def test_layouts_derive_character_and_animation_folders():
    wuwa_mesh = "Client/Content/Aki/Character/Role/FemaleM/Model/Body/synthetic_body"
    nte_mesh = "Client/Content/Characters/Player/synthetic_char/synthetic_skin"

    assert wuwa_layout.LAYOUT.character_root(wuwa_mesh) == "Client/Content/Aki/Character/Role/FemaleM/Model"
    assert wuwa_layout.LAYOUT.animation_root is None
    assert (wuwa_layout.LAYOUT.extract_props is not None, wuwa_layout.LAYOUT.shared_layers,
            callable(wuwa_layout.LAYOUT.structural_fallback)) == (True, True, True)
    assert nte_layout.LAYOUT.game == "nte"
    assert nte_layout.LAYOUT.search_root == "Client/Content/Characters/Player"
    assert nte_layout.LAYOUT.character_root(nte_mesh) == "Client/Content/Characters/Player/synthetic_char"
    assert nte_layout.LAYOUT.animation_root(SKELETON) == "Client/Content/Synthetic/animation"
    assert (nte_layout.LAYOUT.extract_props is not None, nte_layout.LAYOUT.shared_layers,
            bool(nte_layout.LAYOUT.structural_fallback)) == (True, False, False)


def test_rig_build_searches_only_the_recorded_character_folder(monkeypatch, tmp_path):
    from app.assets.game_extract import nte

    calls = []
    monkeypatch.setattr(nte, "recorded_character", lambda root, record: "001_synthetic")
    monkeypatch.setattr(pipeline, "build", lambda *args, **kwargs: calls.append(args[4]))
    nte.build(None, tmp_path, {"path": "Synthetic"}, tmp_path / "out", "typed name", None, None)

    # A folder-scoped term: sibling outfit folders (001_synthetic_fashion1) and the mesh name do not matter.
    assert calls == ["Player/001_synthetic/"]


@pytest.mark.parametrize("normals, expected", [(True, (0.5, 0.25, 0.125)), (False, (0.0, 0.0, 0.0))])
def test_morph_export_keeps_normal_deltas_only_where_the_layout_does(tmp_path, normals, expected):
    mesh = dict(indices=[0, 1, 2], morphs=dict(Shape=[(1.0, 2.0, 3.0, 0.5, 0.25, 0.125, 1)]))
    captured = [dict(resources=dict(fmt=SimpleNamespace(index_format="DXGI_FORMAT_R32_UINT"),
                                    ib=struct.pack("<3I", 0, 1, 2)),
                     first_index=0, index_count=3, vertex_sha256="a" * 64, index_sha256="b" * 64)]

    result = morphs.export_morphs(mesh, captured, tmp_path, normals=normals)

    row = struct.unpack("<I6f", (tmp_path / result["file"]).read_bytes())
    assert row[1:4] == (1.0, 2.0, 3.0)
    assert row[4:] == expected
    assert nte_layout.LAYOUT.morph_normals is False and wuwa_layout.LAYOUT.morph_normals is True
