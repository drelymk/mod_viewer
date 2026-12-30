"""Lifecycle of the process-wide memo of Asset file checksum checks."""

import hashlib
import os

import pytest

from app.assets import verified_files


@pytest.fixture(autouse=True)
def _fresh_memo():
    verified_files.clear()
    yield
    verified_files.clear()


def test_checksum_memo_lifecycle(tmp_path, monkeypatch):
    texture = tmp_path / "Prop01Diffuse.dds"
    texture.write_bytes(b"texture-one")
    digest = hashlib.sha256(b"texture-one").hexdigest()
    hashed = []
    real = hashlib.sha256
    monkeypatch.setattr(verified_files.hashlib, "sha256", lambda data: hashed.append(len(data)) or real(data))

    # A match is read and hashed once, then remembered, also under another path spelling.
    assert verified_files.sha256_matches(texture, digest, 64)
    assert verified_files.sha256_matches(str(texture), digest, 64)
    assert verified_files.sha256_matches(os.path.join(str(tmp_path), ".", texture.name), digest, 64)
    assert len(hashed) == 1

    # A different expected digest or read limit is its own check; a mismatch is remembered too.
    assert not verified_files.sha256_matches(texture, "0" * 64, 64)
    assert not verified_files.sha256_matches(texture, "0" * 64, 64)
    assert len(hashed) == 2
    # Past the read limit the file never matches.
    assert not verified_files.sha256_matches(texture, digest, 4)

    # A rewritten file is checked again.
    texture.write_bytes(b"texture-two!")
    assert not verified_files.sha256_matches(texture, digest, 64)
    assert verified_files.sha256_matches(texture, real(b"texture-two!").hexdigest(), 64)

    # A missing file raises, as reading it directly would.
    with pytest.raises(OSError):
        verified_files.sha256_matches(tmp_path / "Missing.dds", digest, 64)

    # The memo is bounded: the oldest checks are forgotten first.
    monkeypatch.setattr(verified_files, "MAX_ENTRIES", 1)
    hashed.clear()
    other = tmp_path / "Prop02Diffuse.dds"
    other.write_bytes(b"texture-three")
    other_digest = real(b"texture-three").hexdigest()
    assert verified_files.sha256_matches(other, other_digest, 64)
    assert verified_files.sha256_matches(texture, digest, 64) is False
    assert verified_files.sha256_matches(other, other_digest, 64)
    assert len(hashed) == 3


def test_streaming_file_digest_without_python_311_helper(tmp_path, monkeypatch):
    monkeypatch.delattr(hashlib, "file_digest", raising=False)
    path = tmp_path / "payload.bin"
    data = bytes(range(256)) * 4096 + b"tail"
    path.write_bytes(data)
    digest = verified_files.file_sha256(path)
    assert digest.digest() == hashlib.sha256(data).digest()
    assert digest.hexdigest() == hashlib.sha256(data).hexdigest()
