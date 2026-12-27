"""Focused direct Asset loading regressions."""

import json
import math
import os
import shutil
import struct
from dataclasses import replace

import pytest

from app.assets import folders as asset_folders
from app.assets import index as asset_index
from app.assets import textures as asset_textures
from app.settings import paths as paths
from app.runtime import server as server
from app.assets.index import build_index
from app.assets.loader import (AssetLoadResult, AssetMeshPart, AssetTexture, hash_asset,
                               load_asset, load_asset_parts)
from app.assets.loader.models import build_asset_fill_payload
from app.bridge.api import ModViewerAPI
from core.games.registry import PROFILE_DIRECTORY, use_profile_directory
from core.geometry.component_coverage import ComponentCoverageKey
from core.geometry.transport import GeometryBlob
from core.geometry.migoto_dump import MigotoDumpError, parse_index_dump, parse_vertex_dump


def _write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def _text_vb(path, stride, rows):
    lines = [f"stride: {stride}", f"vertex count: {len(rows)}",
             "element[0]: POSITION0, format: R32G32B32_FLOAT",
             "element[1]: NORMAL0, format: R32G32B32_FLOAT",
             "element[2]: TEXCOORD0, format: R32G32_FLOAT"]
    for index, (position, normal, uv) in enumerate(rows):
        lines.extend([
            f"vb0[{index}]+000 POSITION: {position[0]}, {position[1]}, {position[2]}",
            f"vb0[{index}]+012 NORMAL: {normal[0]}, {normal[1]}, {normal[2]}",
            f"vb0[{index}]+024 TEXCOORD0: {uv[0]}, {uv[1]}",
            f"vb0[{index}]+032 COLOR: 1, 0, 0, 1",
        ])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _fmt(path, stride, index_format, elements):
    lines = [f"stride: {stride}", "topology: trianglelist",
             f"format: {index_format}", ""]
    for ordinal, (name, index, encoding, offset) in enumerate(elements):
        lines.extend([
            f"element[{ordinal}]:",
            f"  SemanticName: {name}",
            f"  SemanticIndex: {index}",
            f"  Format: {encoding}",
            f"  AlignedByteOffset: {offset}",
            "",
        ])
    path.write_text("\n".join(lines), encoding="utf-8")


def _index_text(indices):
    return ("first index: 0\n"
            f"index count: {len(indices)}\n"
            "topology: trianglelist\n"
            + "\n".join(" ".join(str(value) for value in indices[index:index + 3])
                         for index in range(0, len(indices), 3)) + "\n")


def test_same_hash_geometry_prefers_component_files_and_rejects_ambiguous_payloads(tmp_path):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    asset.mkdir(parents=True)
    entries = []
    expected = {}
    for ordinal, name in enumerate(("Surface01", "Surface02", "Unique")):
        rows = [((ordinal * 10 + x, y, 0), (0, 0, 1), (0, 0))
                for x, y in ((0, 0), (1, 0), (0, 1), (1, 1))]
        vb_hash = "11111111" if ordinal < 2 else "22222222"
        ib_hash = "aaaaaaaa" if ordinal < 2 else "bbbbbbbb"
        prefix = name if ordinal < 2 else "Unlabelled"
        _text_vb(asset / f"Asset01{prefix}-vb0={vb_hash}.txt", 32, rows)
        indices = (0, 1, 2) if ordinal != 1 else (0, 2, 3)
        (asset / f"Asset01{prefix}A-ib={ib_hash}.txt").write_text(
            _index_text(indices), encoding="utf-8")
        entries.append({"component_name": name, "ib": ib_hash, "position_vb": vb_hash,
                        "object_indexes": [0], "object_index_counts": [3]})
        expected[name] = struct.pack("<9f", *(value for i in indices for value in rows[i][0]))
    _write_json(asset / "hash.json", entries)
    record = build_index("ZZMI", str(root))["assets"][0]
    loaded = load_asset("ZZMI", str(root), record, geometry=GeometryBlob())
    assert {part.component_name: part.positions for part in loaded.parts} == expected
    for entry in entries[:2]:
        entry["component_name"] = "Unassociated" + entry["component_name"]
    _write_json(asset / "hash.json", entries)
    record = build_index("ZZMI", str(root))["assets"][0]
    ambiguous = load_asset("ZZMI", str(root), record, geometry=GeometryBlob())
    assert [part.component_name for part in ambiguous.parts] == ["Unique"]


def _gimi_face_asset(root, *, include_eyes=True):
    asset = root / "Asset01"
    asset.mkdir(parents=True)
    entries = []
    body_rows = []
    if include_eyes:
        body_rows = [
            ((-0.79, 2, 3), (0, 0, 1), (0, 0)),
            ((-0.75, 2, 3), (0, 0, 1), (1, 0)),
            ((-0.75, 2.04, 3), (0, 0, 1), (0, 1)),
            ((-0.71, 1.96, 3), (0, 0, 1), (1, 1)),
            ((0.71, 2, 3), (0, 0, 1), (0, 0)),
            ((0.75, 2, 3), (0, 0, 1), (1, 0)),
            ((0.75, 2.04, 3), (0, 0, 1), (0, 1)),
            ((0.79, 1.96, 3), (0, 0, 1), (1, 1)),
        ]
        body_indices = (0, 1, 2, 4, 5, 6)
        _text_vb(asset / "Asset01EyesA-vb0=11111111.txt", 92, body_rows)
        (asset / "Asset01EyesA-ib=aaaaaaaa.txt").write_text(
            _index_text(body_indices), encoding="utf-8")
        entries.append({
            "ib": "aaaaaaaa", "vb0": "11111111", "component_name": "Eyes",
            "object_indexes": [0], "object_index_counts": [len(body_indices)],
        })

    face_centers = ((4, -2, 6.25), (4, -2, 7.75))
    face_rows = []
    face_indices = []
    for center in face_centers:
        center_index = len(face_rows)
        face_rows.append((center, (-1, 0, 0), (0, 0)))
        ring = []
        for ordinal in range(8):
            angle = 2 * 3.141592653589793 * ordinal / 8
            ring.append(len(face_rows))
            face_rows.append((
                (center[0], center[1] + 0.15 * math.sin(angle),
                 center[2] + 0.15 * math.cos(angle)),
                (-1, 0, 0), (0, 0)))
        for ordinal, first in enumerate(ring):
            face_indices.extend((center_index, first, ring[(ordinal + 1) % 8]))
    _text_vb(asset / "Asset01FaceEyeA-vb0=22222222.txt", 92, face_rows)
    (asset / "Asset01FaceEyeA-ib=bbbbbbbb.txt").write_text(
        _index_text(face_indices), encoding="utf-8")
    entries.append({
        "ib": "bbbbbbbb", "vb0": "22222222", "component_name": "FaceEye",
        "object_indexes": [0], "object_index_counts": [len(face_indices)],
    })

    mouth_rows = [
        ((4, -2.4, 7.1), (-1, 0, 0), (0, 0)),
        ((4, -2.3, 7), (-1, 0, 0), (1, 0)),
        ((4, -2.4, 6.9), (-1, 0, 0), (0, 1)),
    ]
    mouth_indices = (0, 1, 2)
    _text_vb(asset / "Asset01FaceMouthA-vb0=33333333.txt", 92, mouth_rows)
    (asset / "Asset01FaceMouthA-ib=cccccccc.txt").write_text(
        _index_text(mouth_indices), encoding="utf-8")
    entries.append({
        "ib": "cccccccc", "vb0": "33333333", "component_name": "Mouth",
        "object_indexes": [0], "object_index_counts": [3],
    })
    _write_json(asset / "hash.json", entries)
    return asset, body_rows, face_centers, mouth_rows


def _wwmi_triangle(folder, *, component_name="Body", vb_hash="11111111",
                   image=False, **component):
    _write_json(folder / "Metadata.json", {
        "vb0_hash": vb_hash,
        "components": [{"vertex_count": 3, "index_offset": 0,
                         "index_count": 3, "name": component_name,
                         **component}],
    })
    _fmt(folder / "Component 0.fmt", 32, "DXGI_FORMAT_R16_UINT", [
        ("POSITION", 0, "R32G32B32_FLOAT", 0),
        ("TEXCOORD", 0, "R32G32_FLOAT", 12),
        ("NORMAL", 0, "R32G32B32_FLOAT", 20),
    ])
    data = bytearray()
    for position, uv in [((0, 0, 0), (0, 0)),
                         ((1, 0, 0), (1, 0)),
                         ((0, 1, 0), (0, 1))]:
        data.extend(struct.pack("<fff", *position))
        data.extend(struct.pack("<ff", *uv))
        data.extend(struct.pack("<fff", 0, 0, 1))
    (folder / "Component 0.vb").write_bytes(data)
    (folder / "Component 0.ib").write_bytes(struct.pack("<3H", 0, 2, 1))
    if image:
        (folder / "Components-0 t=candidate.dds").write_bytes(
            b"not decoded during load")


@pytest.mark.parametrize("asset_type,game,profile_id,normal_source", [
    ("ZZMI", "zzz", "zzz:zzmi", "normal_map"),
    ("GIMI", "genshin", "genshin:gimi", "normal_map"),
    ("WWMI", "wuwa", "wuwa:wwmi", "normal_data"),
])
def test_asset_preview_and_fill_use_authoritative_material_profile(
        tmp_path, asset_type, game, profile_id, normal_source):
    part = AssetMeshPart(
        key="part-01", label="Component01", asset_type=asset_type,
        asset_path="Asset01", geometry_hash="12345678",
        component_name="Component01", classification="A",
        component_ordinal=0, first_index=0, index_count=3,
        positions=struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0),
        indices=struct.pack("<3I", 0, 1, 2))
    record = {"path": "Asset01"}
    preview = AssetLoadResult.from_parts(
        asset_type, str(tmp_path), record, [part],
        geometry=GeometryBlob()).payload
    fill = build_asset_fill_payload(
        asset_type, str(tmp_path), record, [part], geometry=GeometryBlob())
    for payload in (preview, fill):
        metadata = payload["metadata"]
        assert metadata["game"]["id"] == game
        assert metadata["game"]["texture_api"] == asset_type.lower()
        assert set(metadata["material_profiles"]) == {profile_id}
        profile = metadata["material_profiles"][profile_id]
        assert profile["game"] == game
        assert profile["texture_api"] == metadata["game"]["texture_api"]
        assert profile["normal_xy"] == ["r", "g"]
        assert profile["normal_source"] == normal_source
        mesh = next(iter(payload["meshes"].values()))
        assert mesh["material_profile_id"] == profile_id
        assert mesh["material_kind"] == "unknown"
        assert mesh["asset_source"] == part.asset_source
    assert preview["metadata"]["material_profiles"] == fill["metadata"]["material_profiles"]
    preview_identity = next(iter(preview["meshes"].values()))["identity"]
    assert preview_identity == next(iter(fill["meshes"].values()))["identity"]
    assert preview_identity["source"].startswith("asset/")
    assert preview_identity["geometry"] == {
        "hash": "12345678", "first_index": 0, "index_count": 3}
    assert json.loads(preview_identity["key"].removeprefix("mesh:"))[0] == 5


@pytest.mark.parametrize("asset_type", ["GIMI", "ZZMI", "WWMI"])
def test_asset_identity_keeps_root_and_part_provenance_across_selective_fill(
        tmp_path, asset_type):
    part = AssetMeshPart(
        key="Asset01/ObjectA/part-01", label="Component01", asset_type=asset_type,
        asset_path="Asset01", geometry_hash="12345678",
        component_name="Component01", classification="A",
        component_ordinal=0, first_index=0, index_count=3,
        positions=struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0),
        indices=struct.pack("<3I", 0, 1, 2))
    parts = [part, replace(part, key="Asset01/ObjectB/part-01"),
             replace(part, key="Asset01/ObjectA/part-02", first_index=3),
             replace(part, key="Asset01/ObjectC/part-01", geometry_hash="87654321")]
    record = {"path": "Asset01"}

    def identities(root, selected, fill=False):
        payload = (build_asset_fill_payload(
            asset_type, str(root), record, selected, geometry=GeometryBlob())
            if fill else AssetLoadResult.from_parts(
                asset_type, str(root), record, selected,
                geometry=GeometryBlob()).payload)
        return [entry["identity"] for entry in payload["meshes"].values()]

    all_identities = identities(tmp_path, parts)
    assert len({identity["key"] for identity in all_identities}) == len(parts)
    assert all_identities == identities(tmp_path, list(reversed(parts)))[::-1]
    assert identities(tmp_path, [part]) == [all_identities[0]]
    assert identities(tmp_path, [part], fill=True) == [all_identities[0]]
    assert identities(tmp_path / "other-root", [part])[0]["key"] != all_identities[0]["key"]
    shared = [replace(
        part, key=f"Asset01/Object{ordinal}/part-01",
        metadata_path=f"Asset01/Object{ordinal}/hash.json",
        texture_candidates=(AssetTexture(
            None, f"texture-{ordinal}.png", f"diffuse::texture-{ordinal}.png", f"Texture{ordinal}"),))
        for ordinal in (1, 2)]
    for fill in (False, True):
        payload = (build_asset_fill_payload(
            asset_type, str(tmp_path), record, shared, geometry=GeometryBlob())
            if fill else AssetLoadResult.from_parts(
                asset_type, str(tmp_path), record, shared, geometry=GeometryBlob()).payload)
        entries = list(payload["meshes"].values())
        expected_groups = 1 if fill else 2
        assert len({entry["source"] for entry in entries}) == expected_groups
        assert len({entry["texture_pool_id"] for entry in entries}) == expected_groups


def test_migoto_dump_uses_declared_semantics_and_streams_layouts(tmp_path):
    rows = [((0, 0, 0), (0, 0, 1), (0, 0)),
            ((1, 0, 0), (0, 1, 0), (1, 0)),
            ((0, 1, 0), (1, 0, 0), (0, 1))]
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    _text_vb(first, 92, rows)
    _text_vb(second, 120, rows)

    parsed_first = parse_vertex_dump(first)
    parsed_second = parse_vertex_dump(second)

    assert parsed_first.layout.stride == 92
    assert parsed_second.layout.stride == 120
    assert parsed_first.positions == parsed_second.positions
    assert parsed_first.normals == parsed_second.normals
    assert parsed_first.uvs == parsed_second.uvs
    assert struct.unpack("<6f", parsed_first.uvs) == (
        0.0, 1.0, 1.0, 1.0, 0.0, 0.0)


@pytest.mark.parametrize("encoding,weights,indices,valid", [
    ("R32_UINT", None, "7", True),
    ("DXGI_FORMAT_R32_UINT", None, "7", True),
    ("R32G32B32A32_UINT", None, "7, 0, 0, 0", False),
    (None, None, "7", False),
    ("R32_UINT", "", "7", False),
    ("R32G32B32A32_UINT", ".75, .25, 0, 0", "7, 9, 0, 0", True),
    ("R32G32B32A32_UINT", ".75, .25", "7, 9, 0, 0", False),
    ("R32_UINT", None, "7.5", False),
    ("R32_UINT", None, "-1", False),
])
def test_migoto_multiline_skin_layout_requires_proven_rigid_format(
        tmp_path, encoding, weights, indices, valid):
    path = tmp_path / "mesh.txt"
    elements = [("POSITION", 0, "R32G32B32_FLOAT", 0),
                ("BLENDINDICES", 0, encoding, 12),
                ("TANGENT", 0, "R32G32B32A32_FLOAT", 28),
                ("TEXCOORD", 0, "R32G32_FLOAT", 44),
                ("TEXCOORD", 1, "R16G16_FLOAT", 52)]
    if weights is not None:
        elements.append(("BLENDWEIGHTS", 0, "R32G32B32A32_FLOAT", 56))
    lines = ["stride: 72", "vertex count: 1"]
    for number, (name, index, fmt, offset) in enumerate(elements):
        lines.extend([f"element[{number}]:", f"  SemanticName: {name}",
                      f"  SemanticIndex: {index}", f"  AlignedByteOffset: {offset}"])
        if fmt:
            lines.append(f"  Format: {fmt}")
    lines.extend(["vertex-data:", "vb0[0]+000 POSITION: 0, 0, 0",
                  f"vb0[0]+012 BLENDINDICES: {indices}",
                  "vb0[0]+044 TEXCOORD: .25, .75",
                  "vb0[0]+052 TEXCOORD1: .5, .5"])
    if weights:
        lines.append(f"vb0[0]+056 BLENDWEIGHTS: {weights}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if not valid:
        with pytest.raises(MigotoDumpError, match="invalid skin-weight record"):
            parse_vertex_dump(path, include_skinning=True)
        return
    parsed = parse_vertex_dump(path, include_skinning=True)
    assert [(item.name, item.index, item.format, item.offset)
            for item in parsed.layout.semantics] == [
                element for element in elements if element[0] != "TANGENT"]
    expected = ((1, 0, 0, 0, 7, 0, 0, 0) if weights is None
                else (.75, .25, 0, 0, 7, 9, 0, 0))
    assert struct.unpack("<4f4I", parsed.blend_data) == expected
    assert struct.unpack("<2f", parsed.uvs) == (.25, .25)


@pytest.mark.parametrize("position,normal,uv", [
    # Canonical rows take the fast path; the rest use the tolerant reader.
    ("vb0[0]+000 POSITION: 1.5, -2, 3e-1", "vb0[0]+012 NORMAL: 0, 0, 1",
     "vb0[0]+024 TEXCOORD: .25, .75"),
    ("vb0[0] + 000 POSITION: 1.5, -2, 3e-1", "vb0[0]+012 NORMAL:0,0,1",
     "vb0[0]+024 TEXCOORD: .25 .75"),
    ("vb0[0]+000  POSITION: 1.5, -2, 0.3", "vb0[0]+012 normal: 0, 0, 1,",
     "vb0[0]+024 TEXCOORD: 0.25, 0.75 // uv"),
])
def test_migoto_vertex_rows_parse_alike_on_fast_and_tolerant_paths(
        tmp_path, position, normal, uv):
    path = tmp_path / "rows.txt"
    path.write_text("\n".join(
        ["stride: 32", "vertex count: 1", "vertex-data:", position, normal, uv,
         "vb0[0]+012 TANGENT: 1, 0, 0, 1"]) + "\n", encoding="utf-8")

    parsed = parse_vertex_dump(path)

    assert struct.unpack("<3f", parsed.positions) == pytest.approx((1.5, -2, .3))
    assert struct.unpack("<3f", parsed.normals) == (0, 0, 1)
    assert struct.unpack("<2f", parsed.uvs) == (.25, .25)


@pytest.mark.parametrize("value", ["nan", "-inf", "Infinity"])
def test_migoto_vertex_dump_rejects_non_finite_canonical_values(tmp_path, value):
    path = tmp_path / "rows.txt"
    path.write_text(f"vertex count: 1\nvb0[0]+000 POSITION: 0, {value}, 0\n",
                    encoding="utf-8")
    with pytest.raises(MigotoDumpError, match="non-finite"):
        parse_vertex_dump(path)


def test_migoto_index_dump_separates_headers_from_index_rows(tmp_path):
    path = tmp_path / "range.txt"
    path.write_text(
        "byte offset: 0\nfirst index: 12\nindex count: 6\n"
        "topology: trianglelist\nformat: DXGI_FORMAT_R16_UINT\n\n"
        "8 9 10\n11 12 13\n", encoding="utf-8")

    parsed = parse_index_dump(path)

    assert parsed.indices == (8, 9, 10, 11, 12, 13)
    assert parsed.first_index == 12
    assert parsed.index_count == 6
    assert parsed.index_format == "DXGI_FORMAT_R16_UINT"


def test_gimi_face_parts_align_to_native_eyes_and_keep_eyes_unchanged(tmp_path):
    root = tmp_path / "assets"
    asset, body_rows, face_centers, mouth_rows = _gimi_face_asset(root)
    index = build_index("GIMI", str(root))

    result = load_asset("GIMI", str(root), index["assets"][0],
                        geometry=GeometryBlob())

    parts = {part.component_name: part for part in result.parts}
    assert set(parts) == {"Eyes", "FaceEye", "Mouth"}
    assert struct.unpack("<18f", parts["Eyes"].positions) == pytest.approx(
        tuple(value for index in (0, 1, 2, 4, 5, 6)
              for value in body_rows[index][0]))
    face_positions = struct.unpack("<3f", parts["FaceEye"].positions[:12])
    assert face_positions == pytest.approx((-0.75, 2, 3))
    filtered = load_asset(
        "GIMI", str(root), index["assets"][0], geometry=GeometryBlob(),
        part_filter={ComponentCoverageKey(
            parts["Mouth"].geometry_hash, parts["Mouth"].first_index,
            parts["Mouth"].index_count)})
    assert len(filtered.parts) == 1
    assert filtered.parts[0].component_name == "Mouth"
    assert filtered.parts[0].positions == parts["Mouth"].positions
    mouth_positions = struct.unpack("<3f", parts["Mouth"].positions[:12])
    assert mouth_positions == pytest.approx((0.1, 1.6, 3), abs=1e-5)
    assert struct.unpack("<3f", parts["Mouth"].normals[:12]) == pytest.approx(
        (0, 0, 1))
    assert not any(item["reason"] == "face_alignment_unavailable"
                   for item in result.payload["metadata"]["asset"]["warnings"])


def test_gimi_face_alignment_failure_keeps_raw_geometry_and_warns(tmp_path):
    root = tmp_path / "assets"
    asset, _body_rows, face_centers, _mouth_rows = _gimi_face_asset(
        root, include_eyes=False)
    index = build_index("GIMI", str(root))

    result = load_asset("GIMI", str(root), index["assets"][0],
                        geometry=GeometryBlob())

    face = next(part for part in result.parts
                if part.component_name == "FaceEye")
    assert struct.unpack("<3f", face.positions[:12]) == pytest.approx(face_centers[0])
    assert any(item["reason"] == "face_alignment_unavailable"
               for item in result.payload["metadata"]["asset"]["warnings"])


def test_zzmi_face_named_parts_are_not_gimi_aligned(tmp_path):
    root = tmp_path / "assets"
    _asset, _body_rows, _face_centers, mouth_rows = _gimi_face_asset(root)
    index = build_index("ZZMI", str(root))

    result = load_asset("ZZMI", str(root), index["assets"][0],
                        geometry=GeometryBlob())

    mouth = next(part for part in result.parts
                 if part.component_name == "Mouth")
    assert struct.unpack("<3f", mouth.positions[:12]) == pytest.approx(
        mouth_rows[0][0])


def test_hash_asset_does_not_use_same_label_wrong_hash_vertex_dump(tmp_path):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    asset.mkdir(parents=True)
    _write_json(asset / "hash.json", [{
        "ib": "87654321", "vb0": "12345678", "component_name": "Body",
        "object_indexes": [0], "object_index_counts": [3],
    }, {
        "ib": "abcdef12", "vb0": "fedcba98", "component_name": "Face",
        "object_indexes": [0], "object_index_counts": [3],
    }])
    rows = [((0, 0, 0), (0, 0, 1), (0, 0)),
            ((1, 0, 0), (0, 0, 1), (1, 0)),
            ((0, 1, 0), (0, 0, 1), (0, 1))]
    _text_vb(asset / "Body-vb0=deadbeef.txt", 92, rows)
    _text_vb(asset / "Face-vb0=fedcba98.txt", 92, rows)
    (asset / "Body-ib=87654321.txt").write_text(
        "first index: 0\nindex count: 3\ntopology: trianglelist\n"
        "0 1 2\n", encoding="utf-8")
    (asset / "Face-ib=abcdef12.txt").write_text(
        "first index: 0\nindex count: 3\ntopology: trianglelist\n"
        "0 1 2\n", encoding="utf-8")

    index = build_index("ZZMI", str(root))
    result = load_asset("ZZMI", str(root), index["assets"][0],
                        geometry=GeometryBlob())

    assert len(result.parts) == 1
    assert result.parts[0].component_name == "Face"
    assert any(item["component"] == "Body"
               and item["reason"] == "vertex_dump_missing"
               for item in result.payload["metadata"]["asset"]["warnings"])


def test_hash_asset_skips_corrupt_same_hash_ib_and_keeps_valid_ranges(tmp_path):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    asset.mkdir(parents=True)
    _write_json(asset / "hash.json", [{
        "ib": "87654321", "vb0": "12345678", "component_name": "Body",
        "object_indexes": [0, 3], "object_index_counts": [3, 3],
        "object_classifications": ["A", "B"],
    }])
    _text_vb(asset / "Body-vb0=12345678.txt", 92, [
        ((0, 0, 0), (0, 0, 1), (0, 0)),
        ((1, 0, 0), (0, 0, 1), (1, 0)),
        ((0, 1, 0), (0, 0, 1), (0, 1)),
        ((0, 0, 0), (0, 0, 1), (0, 0)),
        ((1, 0, 0), (0, 0, 1), (1, 0)),
        ((0, 1, 0), (0, 0, 1), (0, 1)),
    ])
    (asset / "BodyA-ib=87654321.txt").write_text(
        "this index dump is corrupt", encoding="utf-8")
    (asset / "BodyB-ib=87654321.txt").write_text(
        "first index: 3\nindex count: 3\ntopology: trianglelist\n"
        "3 4 5\n", encoding="utf-8")

    index = build_index("GIMI", str(root))
    result = load_asset("GIMI", str(root), index["assets"][0],
                        geometry=GeometryBlob())

    assert len(result.parts) == 1
    assert result.parts[0].label == "Body B 2"


def test_hash_asset_preserves_duplicate_position_vertices_and_authored_normals(
        tmp_path, monkeypatch):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    asset.mkdir(parents=True)
    _write_json(asset / "hash.json", [{
        "ib": "87654321", "vb0": "12345678",
        "component_name": "BodyA", "object_indexes": [0],
        "object_index_counts": [6],
        "texture_hashes": [[[
            "Diffuse", "dds", "abcdef12"]]],
    }, {
        "ib": "87654321", "vb0": "12345678",
        "component_name": "BodyB", "object_indexes": [6],
        "object_index_counts": [3],
    }])
    rows = [((0, 0, 0), (1, 0, 0), (0, 0)),
            ((1, 0, 0), (0, 1, 0), (1, 0)),
            ((0, 1, 0), (0, 0, 1), (0, 1)),
            ((0, 0, 0), (-1, 0, 0), (0, 0)),
            ((1, 0, 0), (0, -1, 0), (1, 0)),
            ((0, 1, 0), (0, 0, -1), (0, 1))]
    _text_vb(asset / "BodyA-vb0=12345678.txt", 92, rows)
    (asset / "BodyA-ib=87654321.txt").write_text(
        "byte offset: 0\nfirst index: 0\nindex count: 6\n"
        "topology: trianglelist\nformat: DXGI_FORMAT_R16_UINT\n"
        "ib[0]+000: 0\nib[1]+004: 1\n"
        "ib[2]+008: 2\nib[3]+012: 3\nib[4]+016: 4\nib[5]+020: 5\n",
        encoding="utf-8")
    (asset / "BodyB-ib=87654321.txt").write_text(
        "byte offset: 0\nfirst index: 6\nindex count: 3\n"
        "topology: trianglelist\nformat: DXGI_FORMAT_R16_UINT\n"
        "3 4 5\n", encoding="utf-8")
    (asset / "BodyADiffuse.dds").write_bytes(b"not decoded during load")

    index = build_index("ZZMI", str(root))
    parsed_vbs = []
    original_read_vertex_dump = hash_asset.read_vertex_dump

    def count_vertex_dump(path):
        parsed_vbs.append(path)
        return original_read_vertex_dump(path)

    monkeypatch.setattr(hash_asset, "read_vertex_dump", count_vertex_dump)
    result = load_asset("ZZMI", str(root), index["assets"][0],
                        geometry=GeometryBlob(),
                        texture_source=lambda path, role: f"uri:{role}:{path}")
    assert len(result.parts) == 2
    assert len(parsed_vbs) == 1
    part = result.parts[0]
    assert len(part.positions) == 6 * 3 * 4
    normals = struct.unpack("<18f", part.normals)
    assert normals[:3] == (1.0, 0.0, 0.0)
    assert normals[9:12] == (-1.0, 0.0, 0.0)
    assert part.asset_source["component_name"] == "BodyA"
    assert result.payload["textures"]
    assert all(value.startswith("uri:diffuse:")
               for value in result.payload["textures"].values())


def test_hash_asset_part_filter_skips_unrequested_ranges(tmp_path, monkeypatch):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    asset.mkdir(parents=True)
    _write_json(asset / "hash.json", [{
        "ib": "87654321", "vb0": "12345678", "component_name": "Body",
        "object_indexes": [0, 3], "object_index_counts": [3, 3],
    }])
    _text_vb(asset / "Body-vb0=12345678.txt", 92, [
        ((0, 0, 0), (0, 0, 1), (0, 0)),
        ((1, 0, 0), (0, 0, 1), (1, 0)),
        ((0, 1, 0), (0, 0, 1), (0, 1)),
        ((0, 0, 0), (0, 0, 1), (0, 0)),
        ((1, 0, 0), (0, 0, 1), (1, 0)),
        ((0, 1, 0), (0, 0, 1), (0, 1)),
    ])
    for name, first in (("BodyA", 0), ("BodyB", 3)):
        (asset / f"{name}-ib=87654321.txt").write_text(
            f"first index: {first}\nindex count: 3\n"
            "topology: trianglelist\n0 1 2\n", encoding="utf-8")

    index = build_index("ZZMI", str(root))
    parsed_vbs = []
    original_read = hash_asset.read_vertex_dump

    def count_vertex_dump(path):
        parsed_vbs.append(path)
        return original_read(path)

    monkeypatch.setattr(hash_asset, "read_vertex_dump", count_vertex_dump)
    result = load_asset(
        "ZZMI", str(root), index["assets"][0], geometry=GeometryBlob(),
        part_filter={ComponentCoverageKey("87654321", 3, 3)})

    assert len(result.parts) == 1
    assert result.parts[0].first_index == 3
    assert len(parsed_vbs) == 1


def test_hash_asset_prefers_generic_texture_over_more_specific_suffix_match(
        tmp_path):
    root = tmp_path / "assets"
    asset = root / "Asset07"
    asset.mkdir(parents=True)
    _write_json(asset / "hash.json", [{
        "ib": "87654321", "vb0": "12345678", "component_name": "",
        "object_indexes": [0], "object_classifications": ["Head"],
        "texture_hashes": [[["Diffuse", ".dds", "deadbeef"]]],
    }])
    _text_vb(asset / "Asset07-vb0=12345678.txt", 92, [
        ((0, 0, 0), (0, 0, 1), (0, 0)),
        ((1, 0, 0), (0, 0, 1), (1, 0)),
        ((0, 1, 0), (0, 0, 1), (0, 1)),
    ])
    (asset / "Asset07-ib=87654321.txt").write_text(
        "first index: 0\nindex count: 3\ntopology: trianglelist\n"
        "0 1 2\n", encoding="utf-8")
    (asset / "Asset07HeadDiffuse.dds").write_bytes(b"generic")
    (asset / "Asset07FaceHeadDiffuse.dds").write_bytes(b"specific")

    index = build_index("GIMI", str(root))
    result = load_asset("GIMI", str(root), index["assets"][0],
                        geometry=GeometryBlob())

    entry = next(iter(result.payload["meshes"].values()))
    assert entry["tex_key"].endswith("/Asset07/Asset07HeadDiffuse.dds")


def test_hash_asset_recovers_unique_range_texture_families(tmp_path):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    asset.mkdir(parents=True)
    _write_json(asset / "hash.json", [{
        "ib": "87654321", "vb0": "12345678", "component_name": "Component01",
        "object_indexes": [0, 3], "object_index_counts": [3, 3],
        "object_classifications": ["Head", "Body"],
        "texture_hashes": [[], []],
    }])
    _text_vb(asset / "Component01-vb0=12345678.txt", 92, [
        ((0, 0, 0), (0, 0, 1), (0, 0)),
        ((1, 0, 0), (0, 0, 1), (1, 0)),
        ((0, 1, 0), (0, 0, 1), (0, 1)),
        ((0, 0, 0), (0, 0, 1), (0, 0)),
        ((1, 0, 0), (0, 0, 1), (1, 0)),
        ((0, 1, 0), (0, 0, 1), (0, 1)),
    ])
    for name, first in (
            ("Component01Head", 0), ("Component02A", 0),
            ("Component01Body", 3), ("Component02B", 3)):
        (asset / f"{name}-ib=87654321.txt").write_text(
            f"first index: {first}\nindex count: 3\ntopology: trianglelist\n"
            f"{first} {first + 1} {first + 2}\n", encoding="utf-8")
    (asset / "Component02ADiffuse.dds").write_bytes(b"fixture-01")
    (asset / "Component02BDiffuse.dds").write_bytes(b"fixture-02")

    index = build_index("GIMI", str(root))
    result = load_asset("GIMI", str(root), index["assets"][0],
                        geometry=GeometryBlob())

    entries = list(result.payload["meshes"].values())
    assert entries[0]["tex_key"].endswith("/Component02ADiffuse.dds")
    assert entries[1]["tex_key"].endswith("/Component02BDiffuse.dds")


def test_hash_asset_loads_both_metadata_sources_for_shared_geometry_hash(tmp_path):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    nested = asset / "Face"
    nested.mkdir(parents=True)
    _write_json(asset / "hash.json", [{
        "ib": "87654321", "vb0": "12345678", "component_name": "Body",
        "object_indexes": [0], "object_classifications": ["Head"],
    }])
    _write_json(nested / "hash.json", [{
        "ib": "87654321", "vb0": "fedcba98", "component_name": "Face",
        "object_indexes": [0], "object_classifications": ["Head"],
    }])
    rows = [((0, 0, 0), (0, 0, 1), (0, 0)),
            ((1, 0, 0), (0, 0, 1), (1, 0)),
            ((0, 1, 0), (0, 0, 1), (0, 1))]
    _text_vb(asset / "Body-vb0=12345678.txt", 92, rows)
    _text_vb(nested / "Face-vb0=fedcba98.txt", 92, rows)
    (asset / "Body-ib=87654321.txt").write_text(
        "first index: 0\nindex count: 3\ntopology: trianglelist\n"
        "0 1 2\n", encoding="utf-8")
    (nested / "Face-ib=87654321.txt").write_text(
        "first index: 0\nindex count: 3\ntopology: trianglelist\n"
        "0 1 2\n", encoding="utf-8")

    index = build_index("GIMI", str(root))
    result = load_asset("GIMI", str(root), index["assets"][0],
                        geometry=GeometryBlob())

    assert {part.component_name for part in result.parts} == {"Body", "Face"}
    assert {part.key.split("::")[1] for part in result.parts} == {
        "Asset01/hash.json", "Asset01/Face/hash.json"}


@pytest.mark.parametrize("rows, expected, invalid, cutoff", [
    ({".": [{"index_offset": 0, "index_count": 3, "blend_mode": "masked", "alpha_cutoff": 0.4}]},
     {"Body": ("masked", None), "Face": (None, None)}, False, 0.4),
    ({".": [{"index_offset": 0, "index_count": 3, "blend_mode": "translucent", "opacity": 0.6}]},
     {"Body": ("translucent", 0.6), "Face": (None, None)}, False, None),
    # Each object folder keys its own components; another folder's key or range names another component.
    ({"Face": [{"index_offset": 0, "index_count": 3, "blend_mode": "opaque"}],
      ".": [{"index_offset": 0, "index_count": 6, "blend_mode": "translucent", "opacity": 0.6}]},
     {"Body": (None, None), "Face": ("opaque", None)}, False, None),
    ({".": [{"index_offset": 0, "index_count": 3, "blend_mode": "additive"}]},
     {"Body": (None, None), "Face": (None, None)}, True, None),
])
def test_hash_asset_blend_comes_from_the_sidecar_by_object_folder_and_range(tmp_path, rows, expected, invalid, cutoff):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    nested = asset / "Face"
    nested.mkdir(parents=True)
    for folder, name, vb in ((asset, "Body", "12345678"), (nested, "Face", "fedcba98")):
        _write_json(folder / "hash.json", [{
            "ib": "87654321", "vb0": vb, "component_name": name,
            "object_indexes": [0], "object_classifications": ["Head"]}])
        _text_vb(folder / f"{name}-vb0={vb}.txt", 92, [
            ((0, 0, 0), (0, 0, 1), (0, 0)), ((1, 0, 0), (0, 0, 1), (1, 0)), ((0, 1, 0), (0, 0, 1), (0, 1))])
        (folder / f"{name}-ib=87654321.txt").write_text(
            "first index: 0\nindex count: 3\ntopology: trianglelist\n0 1 2\n", encoding="utf-8")
    if cutoff is None:
        _write_json(asset / "Opacity.json", {"format": "mod-viewer-opacity", "version": 1, "objects": rows})
    else:
        _write_json(asset / "Materials.json", {"format": "mod-viewer-materials", "version": 2, "objects": rows})

    result = load_asset("GIMI", str(root), build_index("GIMI", str(root))["assets"][0], geometry=GeometryBlob())

    assert {part.component_name: (part.blend_mode, part.opacity) for part in result.parts} == expected
    assert {part.component_name: part.alpha_cutoff for part in result.parts} == {"Body": cutoff, "Face": None}
    reasons = [item["reason"] for item in result.payload["metadata"]["asset"]["warnings"]]
    assert ("opacity_invalid" in reasons) is invalid


def _opacity_document(*rows, key="ObjectA"):
    return {"format": "mod-viewer-opacity", "version": 1, "objects": {key: list(rows)}}


def _opacity_row(blend, opacity=None, first=0, count=3, mask=None, mask_offset=None, mask_width=None):
    row = {"index_offset": first, "index_count": count, "blend_mode": blend}
    if opacity is not None:
        row["opacity"] = opacity
    if mask is not None:
        row.update({f"{mask}_mask": True, "mask_offset": mask_offset, "mask_width": mask_width})
    return row


@pytest.mark.parametrize("sidecar, expected, invalid", [
    (None, (None, None), False),
    (_opacity_document(_opacity_row("translucent", 0.5)), ("translucent", 0.5), False),
    (_opacity_document(_opacity_row("masked", 1)), ("masked", 1.0), False),
    (_opacity_document(_opacity_row("opaque")), ("opaque", None), False),
    # Another object folder or index range names another component.
    (_opacity_document(_opacity_row("translucent", 0.5), key="ObjectB"), (None, None), False),
    (_opacity_document(_opacity_row("translucent", 0.5, count=6)), (None, None), False),
    (_opacity_document(_opacity_row("additive", 0.5)), (None, None), True),
    (_opacity_document(_opacity_row("opaque", 1.5)), (None, None), True),
    (_opacity_document(_opacity_row("opaque", True)), (None, None), True),
    (_opacity_document(_opacity_row("translucent", "0.5")), (None, None), True),
    ({"format": "mod-viewer-opacity", "version": 2, "objects": {}}, (None, None), True),
])
def test_wwmi_component_blend_mode_and_opacity_come_from_the_sidecar(tmp_path, sidecar, expected, invalid):
    root = tmp_path / "assets"
    object_dir = root / "Asset01" / "ObjectA"
    object_dir.mkdir(parents=True)
    # Component fields never carry blend data; the legacy sidecar still works.
    _wwmi_triangle(object_dir, blend_mode="translucent", opacity=0.25)
    if sidecar is not None:
        _write_json(root / "Asset01" / "Opacity.json", sidecar)
    record = {"path": "Asset01", "geometry": [{
        "hash": "11111111", "metadata": "Asset01/ObjectA/Metadata.json",
    }]}

    result = load_asset("WWMI", str(root), record, geometry=GeometryBlob())

    part = result.parts[0]
    mesh = result.payload["meshes"][part.key]
    assert (part.blend_mode, part.opacity) == expected
    assert (mesh["blend_mode"], mesh["opacity"]) == expected
    reasons = [item["reason"] for item in result.payload["metadata"]["asset"]["warnings"]]
    assert ("opacity_invalid" in reasons) is invalid


def test_component_material_controls_reach_the_part_and_its_payload_entry(tmp_path):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    object_dir = asset / "ObjectA"
    object_dir.mkdir(parents=True)
    _wwmi_triangle(object_dir)
    row = {**_opacity_row("translucent"), "depth_write": True}
    _write_json(asset / "Opacity.json", _opacity_document(row))
    record = {"path": "Asset01", "geometry": [{"hash": "11111111", "metadata": "Asset01/ObjectA/Metadata.json"}]}

    (part,) = load_asset("WWMI", str(root), record, geometry=GeometryBlob()).parts

    assert (part.blend_mode, part.depth_write) == ("translucent", True)
    payload = load_asset("WWMI", str(root), record, geometry=GeometryBlob()).payload
    assert payload["meshes"][part.key]["depth_write"] is True

    ramp = dict(rgb="080706" * 512, strength=0.4)
    row = dict(_opacity_row("masked"), alpha_cutoff=0.3, shading_ramp=ramp)
    _write_json(asset / "Materials.json", dict(format="mod-viewer-materials", version=2, objects={"ObjectA": [row]}))
    result = load_asset("WWMI", str(root), record, geometry=GeometryBlob())
    mesh = result.payload["meshes"][part.key]
    assert mesh["alpha_cutoff"] == 0.3 and mesh["shading_ramp"] == ramp and not mesh["depth_write"]


@pytest.mark.parametrize("source", ["light_map", "diffuse_alpha"])
def test_wwmi_component_see_through_mask_names_a_channel_of_its_own_textures(tmp_path, source):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    object_dir = asset / "ObjectA"
    object_dir.mkdir(parents=True)
    _wwmi_triangle(object_dir)
    _write_json(asset / "Opacity.json", _opacity_document(_opacity_row(
        "masked", 1, mask=source, mask_offset=0, mask_width=1)))
    record = {"path": "Asset01", "geometry": [{"hash": "11111111", "metadata": "Asset01/ObjectA/Metadata.json"}]}

    result = load_asset("WWMI", str(root), record, geometry=GeometryBlob(),
                        texture_source=lambda path, role: f"uri:{role}:{path}")

    # Nothing extra is published: the cutout samples the part's own light map red channel or diffuse alpha.
    (part,) = result.parts
    assert part.translucent_mask == {"source": source, "offset": 0.0, "width": 1.0}
    assert result.payload["meshes"][part.key]["translucent_mask"] == part.translucent_mask


def test_wwmi_skips_corrupt_metadata_and_loads_valid_sibling(tmp_path):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    valid = asset / "ObjectA"
    invalid = asset / "ObjectB"
    valid.mkdir(parents=True)
    invalid.mkdir(parents=True)
    _wwmi_triangle(valid)
    (invalid / "Metadata.json").write_text("{", encoding="utf-8")
    record = {"path": "Asset01", "geometry": [
        {"hash": "11111111", "metadata": "Asset01/ObjectA/Metadata.json"},
        {"hash": "22222222", "metadata": "Asset01/ObjectB/Metadata.json"},
    ]}

    result = load_asset("WWMI", str(root), record, geometry=GeometryBlob())

    assert len(result.parts) == 1
    assert result.parts[0].component_name == "Body"
    assert any(item["reason"] == "metadata_invalid"
               and "ObjectB/Metadata.json" in item["message"]
               for item in result.payload["metadata"]["asset"]["warnings"])


def test_wwmi_texture_candidates_use_registered_asset_root(tmp_path):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    object_dir = asset / "ObjectA"
    object_dir.mkdir(parents=True)
    _wwmi_triangle(object_dir, image=True)
    (object_dir / "Components-0-1 t=shared.dds").write_bytes(b"synthetic texture")
    (object_dir / "Components-2 t=unrelated.dds").write_bytes(b"synthetic texture")
    nested = object_dir / "Nested"
    nested.mkdir()
    _wwmi_triangle(nested, image=True)
    (nested / "Components-0 t=unrelated.dds").write_bytes(b"other object")
    record = {"path": "Asset01", "geometry": [{
        "hash": "11111111", "metadata": "Asset01/ObjectA/Metadata.json",
    }]}

    result = load_asset("WWMI", str(root), record, geometry=GeometryBlob())
    candidates = result.parts[0].texture_candidates
    assert {os.path.relpath(item.path, object_dir).replace("\\", "/")
            for item in candidates} == {
        "Components-0 t=candidate.dds", "Components-0-1 t=shared.dds"}
    assert result.payload["meshes"][result.parts[0].key]["tex_key"] is None
    candidate = next(item for item in candidates
                     if os.path.basename(item.path) == "Components-0 t=candidate.dds")

    assert candidate.key == asset_textures.asset_texture_key(
        str(root), str(object_dir / "Components-0 t=candidate.dds"),
        "diffuse")
    assert candidate.key != asset_textures.asset_texture_key(
        str(object_dir), str(object_dir / "Components-0 t=candidate.dds"),
        "diffuse")


def test_wwmi_reverses_winding_without_rewriting_authored_normals(tmp_path):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    asset.mkdir(parents=True)
    _write_json(asset / "Metadata.json", {
        "vb0_hash": "11111111", "vertex_count": 3,
        "components": [{"vertex_offset": 0, "vertex_count": 3,
                         "index_offset": 300, "index_count": 3,
                         "name": "Body"}],
    })
    values = [((0, 0, 0), (0, 0)), ((1, 0, 0), (1, 0)),
              ((0, 1, 0), (0, 1))]
    data = bytearray()
    for position, uv in values:
        data.extend(struct.pack("<fff", *position))
        data.extend(struct.pack("<ff", *uv))
        data.extend(struct.pack("<fff", 0, 0, 1))
    _fmt(asset / "Component 0.fmt", 32, "DXGI_FORMAT_R32_UINT", [
        ("POSITION", 0, "R32G32B32_FLOAT", 0),
        ("TEXCOORD", 0, "R32G32_FLOAT", 12),
        ("NORMAL", 0, "R32G32B32_FLOAT", 20),
    ])
    (asset / "Component 0.vb").write_bytes(data)
    (asset / "Component 0.ib").write_bytes(
        struct.pack("<III", 0, 2, 1))
    (asset / "Components-0 t=candidate.dds").write_bytes(
        b"not decoded during load")

    index = build_index("WWMI", str(root))
    result = load_asset("WWMI", str(root), index["assets"][0],
                        geometry=GeometryBlob(),
                        texture_source=lambda path, role: f"uri:{role}:{path}")
    part = result.parts[0]
    assert struct.unpack("<3I", part.indices) == (0, 1, 2)
    assert struct.unpack("<9f", part.normals) == (0, 0, 1) * 3
    assert part.first_index == 300
    assert struct.unpack("<6f", part.uvs) == (0, 1, 1, 1, 0, 0)
    assert part.texture_candidates
    assert result.payload["meshes"][part.key]["tex_key"] is None
    assert result.payload["textures"][part.texture_candidates[0].key].startswith(
        "uri:diffuse:")


def test_wwmi_decodes_variable_stride_and_packed_normals(tmp_path):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    asset.mkdir(parents=True)
    _write_json(asset / "Metadata.json", {
        "vb0_hash": "33333333",
        "components": [{"vertex_count": 3, "index_offset": 300,
                         "index_count": 3, "name": "ShapeKeyPart"}],
    })
    _fmt(asset / "Component 0.fmt", 96, "DXGI_FORMAT_R16_UINT", [
        ("POSITION", 0, "R32G32B32_FLOAT", 0),
        ("NORMAL", 0, "R8G8B8A8_SNORM", 16),
        ("TEXCOORD", 0, "R16G16_FLOAT", 32),
    ])
    data = bytearray(3 * 96)
    for index, position in enumerate(((0, 0, 0), (1, 0, 0), (0, 1, 0))):
        offset = index * 96
        struct.pack_into("<fff", data, offset, *position)
        data[offset + 16:offset + 20] = bytes((127, 0, 0, 0))
        struct.pack_into("<ee", data, offset + 32, 0.25, 0.20)
    (asset / "Component 0.vb").write_bytes(data)
    (asset / "Component 0.ib").write_bytes(struct.pack("<3H", 0, 2, 1))

    index = build_index("WWMI", str(root))
    result = load_asset("WWMI", str(root), index["assets"][0],
                        geometry=GeometryBlob())
    part = result.parts[0]

    assert struct.unpack("<9f", part.normals) == (1, 0, 0) * 3
    assert struct.unpack("<6f", part.uvs) == pytest.approx(
        (0.25, 0.80) * 3, abs=1e-4)


def test_wwmi_keeps_component_with_invalid_authored_normal_stream(tmp_path):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    asset.mkdir(parents=True)
    _write_json(asset / "Metadata.json", {
        "vb0_hash": "44444444",
        "components": [{"vertex_count": 3, "index_offset": 0,
                         "index_count": 3, "name": "Body"}],
    })
    _fmt(asset / "Component 0.fmt", 32, "DXGI_FORMAT_R16_UINT", [
        ("POSITION", 0, "R32G32B32_FLOAT", 0),
        ("NORMAL", 0, "R8G8B8A8_SNORM", 16),
    ])
    data = bytearray(3 * 32)
    for index, position in enumerate(((0, 0, 0), (1, 0, 0), (0, 1, 0))):
        offset = index * 32
        struct.pack_into("<fff", data, offset, *position)
    data[16:20] = bytes((127, 0, 0, 0))
    data[48:52] = bytes((0, 0, 0, 127))
    data[80:84] = bytes((0, 127, 0, 0))
    (asset / "Component 0.vb").write_bytes(data)
    (asset / "Component 0.ib").write_bytes(struct.pack("<3H", 0, 2, 1))

    index = build_index("WWMI", str(root))
    result = load_asset("WWMI", str(root), index["assets"][0],
                        geometry=GeometryBlob())

    assert len(result.parts) == 1
    assert result.parts[0].normals is None


def test_hash_asset_skips_missing_components_and_reports_warning(tmp_path):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    asset.mkdir(parents=True)
    _write_json(asset / "hash.json", [{
        "ib": "aaaaaaaa", "vb0": "bbbbbbbb", "component_name": "Body",
        "object_indexes": [0], "object_index_counts": [3],
    }, {
        "ib": "cccccccc", "vb0": "", "component_name": "Face",
        "object_indexes": [0], "object_index_counts": [3],
    }])
    _text_vb(asset / "Body-vb0=bbbbbbbb.txt", 92, [
        ((0, 0, 0), (0, 0, 1), (0, 0)),
        ((1, 0, 0), (0, 0, 1), (1, 0)),
        ((0, 1, 0), (0, 0, 1), (0, 1)),
    ])
    (asset / "Body-ib=aaaaaaaa.txt").write_text(
        "first index: 0\nindex count: 3\ntopology: trianglelist\n"
        "0 1 2\n", encoding="utf-8")

    index = build_index("ZZMI", str(root))
    result = load_asset("ZZMI", str(root), index["assets"][0],
                        geometry=GeometryBlob())

    assert len(result.parts) == 1
    warnings = result.payload["metadata"]["asset"]["warnings"]
    assert any(item["component"] == "Face"
               and item["reason"] == "vertex_dump_missing"
               for item in warnings)


def test_api_load_asset_publishes_shared_payload_without_ini(tmp_path, monkeypatch):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    asset.mkdir(parents=True)
    _write_json(asset / "hash.json", [{
        "ib": "87654321", "vb0": "12345678", "component_name": "Body",
        "object_indexes": [0], "object_index_counts": [3],
    }])
    _text_vb(asset / "Body-vb0=12345678.txt", 92, [
        ((0, 0, 0), (0, 0, 1), (0, 0)),
        ((1, 0, 0), (0, 0, 1), (1, 0)),
        ((0, 1, 0), (0, 0, 1), (0, 1)),
    ])
    (asset / "Body-ib=87654321.txt").write_text(
        "0: 0\n1: 1\n2: 2\n", encoding="utf-8")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({
        "version": 1, "modFolders": [], "assetFolders": [{
            "type": "ZZMI", "path": asset_folders.normalize_path(str(root)),
            "enabled": False,
        }],
    }), encoding="utf-8")
    monkeypatch.setattr(paths, "config_path", lambda: str(config))
    index = build_index("ZZMI", str(root))
    from app.assets.index import save_index
    save_index(index)

    api = ModViewerAPI()
    result = api.load_asset(str(asset))

    assert result["metadata"]["source_kind"] == "asset"
    assert result["metadata"]["asset"]["type"] == "ZZMI"
    assert result["controls"] == {
        "toggles": {}, "menu": {}, "present": {"target_inis": [], "item": None}}
    assert result["geometry"]["url"].startswith("/geometry/")
    assert server.active_texture_publication(str(asset)) is not None


def test_api_load_missing_asset_parts_is_incremental_and_reversible(
        tmp_path, monkeypatch):
    asset_root = tmp_path / "assets"
    asset = asset_root / "Asset01"
    asset.mkdir(parents=True)
    _write_json(asset / "hash.json", [
        {"ib": "aaaaaaaa", "vb0": "11111111", "component_name": "Body",
         "object_indexes": [0], "object_index_counts": [3]},
        {"ib": "bbbbbbbb", "vb0": "22222222", "component_name": "Hair",
         "object_indexes": [0], "object_index_counts": [3]},
    ])
    rows = [
        ((0, 0, 0), (0, 0, 1), (0, 0)),
        ((1, 0, 0), (0, 0, 1), (1, 0)),
        ((0, 1, 0), (0, 0, 1), (0, 1)),
    ]
    _text_vb(asset / "Body-vb0=11111111.txt", 92, rows)
    _text_vb(asset / "Hair-vb0=22222222.txt", 92, rows)
    for name, hash_value in (("Body", "aaaaaaaa"), ("Hair", "bbbbbbbb")):
        (asset / f"{name}-ib={hash_value}.txt").write_text(
            "first index: 0\nindex count: 3\ntopology: trianglelist\n"
            "0 1 2\n", encoding="utf-8")
    index = build_index("ZZMI", str(asset_root))
    monkeypatch.setattr(asset_index, "load_index", lambda _type, _root: index)

    mod = tmp_path / "mod"
    mod.mkdir()
    (mod / "mod.ini").write_text(
        "[TextureOverrideBody]\n"
        "hash = aaaaaaaa\n"
        "drawindexed = 3, 0, 0\n"
        "run = CommandList\\ZZMI\\SetTextures\n", encoding="utf-8")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({
        "version": 1,
        "modFolders": [{"name": "Test", "path": str(mod)}],
        "assetFolders": [{"type": "ZZMI", "path": str(asset_root),
                           "enabled": True}],
    }), encoding="utf-8")
    monkeypatch.setattr(paths, "config_path", lambda: str(config))

    api = ModViewerAPI()
    result = api.load_missing_asset_parts(str(mod))

    assert result["status"] == "loaded"
    old_fill_id = result["fill_id"]
    assert result["coverage"]["handled_parts"] == 1
    assert result["coverage"]["missing_parts"] == 1
    assert len(result["payload"]["meshes"]) == 1
    entry = next(iter(result["payload"]["meshes"].values()))
    assert entry["asset_fill"] is True
    assert entry["conditions"] == []
    assert result["payload"]["metadata"]["source_kind"] == "asset-fill"

    preview = api.load_asset(str(asset))
    assert preview["metadata"]["source_kind"] == "asset"
    assert entry["identity"] in [
        mesh["identity"] for mesh in preview["meshes"].values()]

    replacement = api.load_missing_asset_parts(str(mod))
    assert replacement["status"] == "loaded"
    new_fill_id = replacement["fill_id"]
    assert new_fill_id != old_fill_id

    stale = api.remove_missing_asset_parts(str(mod), old_fill_id)
    assert stale == {"status": "removed", "removed": False, "stale": True}
    key = os.path.normcase(os.path.abspath(str(mod)))
    assert api._asset_preview._asset_fill_sessions[key]["fill_id"] == new_fill_id

    preview = api.load_asset(str(asset))
    assert preview["metadata"]["source_kind"] == "asset"

    removed = api.remove_missing_asset_parts(str(mod))
    assert removed == {"status": "removed", "removed": False}


def test_api_rejects_category_and_keeps_disabled_root_browsable(tmp_path, monkeypatch):
    root = tmp_path / "assets"
    asset = root / "Asset01"
    asset.mkdir(parents=True)
    _write_json(asset / "hash.json", [{"ib": "87654321"}])
    config = tmp_path / "config.json"
    config.write_text(json.dumps({
        "version": 1, "modFolders": [], "assetFolders": [{
            "type": "GIMI", "path": asset_folders.normalize_path(str(root)),
            "enabled": False,
        }],
    }), encoding="utf-8")
    monkeypatch.setattr(paths, "config_path", lambda: str(config))
    index = build_index("GIMI", str(root))
    from app.assets.index import save_index
    save_index(index)
    api = ModViewerAPI()

    listing = api.list_asset_subfolders(str(root))
    assert listing["folders"][0]["asset"] is True
    assert "error" in api.load_asset(str(root))


def test_new_asset_type_reuses_the_hash_layout_from_its_profile(tmp_path):
    games = tmp_path / "games"
    shutil.copytree(PROFILE_DIRECTORY, games)
    _write_json(games / "examplegame.json", {
        "schema": 1, "id": "examplegame", "label": "Example Game", "order": 50,
        "formats": ["zzmi"],
        "asset": {"type": "EXMI", "layout": "hash_components", "index_dialect": "zzmi"}})
    root = tmp_path / "assets"
    asset = root / "Asset01"
    asset.mkdir(parents=True)
    rows = [((x, y, 0), (0, 0, 1), (0, 0)) for x, y in ((0, 0), (1, 0), (0, 1))]
    _text_vb(asset / "Asset01Surface01-vb0=11111111.txt", 32, rows)
    (asset / "Asset01Surface01A-ib=aaaaaaaa.txt").write_text(
        _index_text((0, 1, 2)), encoding="utf-8")
    _write_json(asset / "hash.json", [{
        "component_name": "Surface01", "ib": "aaaaaaaa", "position_vb": "11111111",
        "object_indexes": [0], "object_index_counts": [3]}])
    with use_profile_directory(games):
        index = build_index("EXMI", str(root))
        assert index["type"] == "EXMI" and index["stats"]["assetCount"] == 1
        loaded = load_asset_parts("EXMI", str(root), index["assets"][0])
    assert [part.component_name for part in loaded.parts] == ["Surface01"]


@pytest.mark.parametrize("enabled", [True, False])
def test_preview_and_fill_use_declared_api_and_evidence(tmp_path, monkeypatch, enabled):
    from app.assets.loader.models import _build_asset_payload
    from app.assets import material_evidence

    profile = json.loads((PROFILE_DIRECTORY / "genshin.json").read_text(encoding="utf-8"))
    profile.update(id="sample", label="Sample")
    profile["asset"].update(type="SAMPLE", native_material_evidence=enabled)
    profile["materials"].append(dict(texture_apis=["gimi"], material_kind="hair", id="sample-hair"))
    _write_json(tmp_path / "sample.json", profile)
    option = AssetTexture("diffuse", "sample.dds", "diffuse::sample.dds", "sample")
    parts = [AssetMeshPart(str(i), "part", "SAMPLE", "sample", "aaaaaaaa", "body", None, 0, 0, 3,
                           bytes(36), bytes(12), texture_candidates=(option, option), metadata_path=str(i % 2))
             for i in range(40)]
    converted = []
    original = AssetTexture.as_candidate
    monkeypatch.setattr(AssetTexture, "as_candidate", lambda self: converted.append(self.key) or original(self))

    class Evidence:
        def asset(self, root, part, entry, *args):
            assert enabled
            if part.key != "0":
                entry.update(material_kind_reliable=True, material_kind="hair")

    with use_profile_directory(tmp_path):
        assert material_evidence.enabled("SAMPLE") is enabled
        for fill in (False, True):
            converted.clear()
            payload = _build_asset_payload("SAMPLE", str(tmp_path), {}, parts, geometry=GeometryBlob(),
                                           asset_fill=fill, resolver=Evidence())
            assert payload["metadata"]["game"]["texture_api"] == "gimi"
            first, second, *_ = payload["meshes"].values()
            assert first["material_profile_id"] == "sample:gimi"
            assert second["material_profile_id"] == ("sample-hair" if enabled else "sample:gimi")
            assert converted == [option.key] * (1 if fill else 2)
