"""Lifecycle tests for the process-wide parsed 3DMigoto dump cache."""

import dataclasses
import os

import pytest

from app.assets import dump_cache
from core.geometry.migoto_dump import MigotoDumpError


@pytest.fixture(autouse=True)
def _fresh_cache():
    dump_cache.clear()
    yield
    dump_cache.clear()


@pytest.fixture
def parse_counts(monkeypatch):
    counts = {"vb": 0, "ib": 0}
    real_vb = dump_cache.parse_vertex_dump
    real_ib = dump_cache.parse_index_dump

    def counting_vb(*args, **kwargs):
        counts["vb"] += 1
        return real_vb(*args, **kwargs)

    def counting_ib(*args, **kwargs):
        counts["ib"] += 1
        return real_ib(*args, **kwargs)

    monkeypatch.setattr(dump_cache, "parse_vertex_dump", counting_vb)
    monkeypatch.setattr(dump_cache, "parse_index_dump", counting_ib)
    return counts


def _write_vb(path, count):
    lines = ["stride: 72", f"vertex count: {count}", "vertex-data:"]
    for vertex in range(count):
        lines.extend(
            [
                f"vb0[{vertex}]+000 POSITION: {vertex}, 1, 2",
                f"vb0[{vertex}]+012 NORMAL: 0, 0, 1",
                f"vb0[{vertex}]+024 TEXCOORD: .25, .75",
                f"vb0[{vertex}]+032 BLENDINDICES: 0, 1, 0, 0",
                f"vb0[{vertex}]+048 BLENDWEIGHTS: 1, 0, 0, 0",
            ]
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _vb_cost(parsed):
    return sum(
        len(data)
        for data in (parsed.positions, parsed.normals, parsed.uvs, parsed.blend_data)
        if data is not None
    )


def test_dump_cache_lifecycle(tmp_path, monkeypatch, parse_counts):
    vb = tmp_path / "Body-vb0=12345678.txt"
    _write_vb(vb, 3)

    # a) Repeat reads of one file parse once and share the same object.
    first = dump_cache.read_vertex_dump(vb)
    assert dump_cache.read_vertex_dump(vb) is first
    assert parse_counts["vb"] == 1

    # b) Skinning-only parsing is a separate cache key.
    skinned = dump_cache.read_vertex_dump(vb, skinning_only=True)
    assert skinned.positions is None
    assert parse_counts["vb"] == 2

    # c) A different spelling of the same path hits the cache.
    assert dump_cache.read_vertex_dump(str(vb)) is first
    assert (
        dump_cache.read_vertex_dump(os.path.join(str(vb.parent), ".", vb.name)) is first
    )
    assert parse_counts["vb"] == 2

    # d) Rewriting the file changes its identity and forces a re-parse.
    _write_vb(vb, 4)
    third = dump_cache.read_vertex_dump(vb)
    assert third is not first
    assert len(third.positions) == 4 * 12
    assert parse_counts["vb"] == 3

    # e) Index dumps are keyed by vertex_count.
    ib = tmp_path / "Body-ib=87654321.txt"
    ib.write_text(
        "first index: 0\nindex count: 3\ntopology: trianglelist\n0 1 2\n",
        encoding="utf-8",
    )
    unbounded = dump_cache.read_index_dump(ib)
    bounded = dump_cache.read_index_dump(ib, vertex_count=3)
    assert parse_counts["ib"] == 2
    assert dump_cache.read_index_dump(ib, vertex_count=3) is bounded
    assert dump_cache.read_index_dump(ib) is unbounded
    assert parse_counts["ib"] == 2

    # f) Missing and malformed dumps raise and are never cached.
    with pytest.raises(MigotoDumpError):
        dump_cache.read_vertex_dump(tmp_path / "Missing-vb0=00000000.txt")
    broken = tmp_path / "Broken-vb0=abcdef01.txt"
    broken.write_text("not a dump\n", encoding="utf-8")
    with pytest.raises(MigotoDumpError):
        dump_cache.read_vertex_dump(broken)
    assert parse_counts["vb"] == 5
    _write_vb(broken, 2)
    repaired = dump_cache.read_vertex_dump(broken)
    assert len(repaired.positions) == 2 * 12
    assert parse_counts["vb"] == 6

    # g) Eviction removes the oldest entries once the budget is exceeded, and
    # entries above a quarter of the budget are never stored.
    files = []
    for number in range(5):
        path = tmp_path / f"Part{number}-vb0=0000000{number}.txt"
        _write_vb(path, 3)
        files.append(path)
    unit = _vb_cost(dump_cache.read_vertex_dump(files[0]))
    dump_cache.clear()
    monkeypatch.setattr(dump_cache, "MAX_CACHE_BYTES", 4 * unit)
    base = parse_counts["vb"]
    for path in files[:4]:
        dump_cache.read_vertex_dump(path)
    assert parse_counts["vb"] == base + 4
    dump_cache.read_vertex_dump(files[4])
    assert parse_counts["vb"] == base + 5
    dump_cache.read_vertex_dump(files[0])
    assert parse_counts["vb"] == base + 6
    dump_cache.read_vertex_dump(files[4])
    assert parse_counts["vb"] == base + 6

    big = tmp_path / "Big-vb0=ffffffff.txt"
    _write_vb(big, 4)
    dump_cache.read_vertex_dump(big)
    dump_cache.read_vertex_dump(big)
    assert parse_counts["vb"] == base + 8

    # h) Returned vertex dumps are immutable.
    with pytest.raises(dataclasses.FrozenInstanceError):
        first.positions = None
