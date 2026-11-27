import hashlib
from pathlib import Path

import pytest

from course_organizer import hashing


def test_hashes_incrementally(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "file"
    data = bytes(range(256)) * 10
    path.write_bytes(data)
    monkeypatch.setattr(hashing, "CHUNK_SIZE", 100)
    original_read = hashing.os.read
    read_sizes = []

    def read(descriptor: int, size: int) -> bytes:
        read_sizes.append(size)
        return original_read(descriptor, size)

    monkeypatch.setattr(hashing.os, "read", read)
    assert hashing.hash_file(path, hashing.regular_identity(path)) == (
        hashlib.sha256(data).hexdigest()
    )
    assert len(read_sizes) > 2
    assert set(read_sizes) == {100}


def test_hashes_beyond_default_chunk_size(tmp_path: Path) -> None:
    path = tmp_path / "file"
    data = b"a" * hashing.CHUNK_SIZE + b"tail"
    path.write_bytes(data)
    identity = hashing.regular_identity(path)
    assert hashing.hash_file(path, identity) == hashlib.sha256(data).hexdigest()


def test_refuses_unsafe_paths(tmp_path: Path) -> None:
    path = tmp_path / "file"
    path.touch()
    identity = hashing.regular_identity(path)
    leaf = tmp_path / "leaf"
    leaf.symlink_to(path)
    parent = tmp_path / "parent"
    parent.symlink_to(tmp_path, target_is_directory=True)
    for unsafe in (leaf, parent / path.name, tmp_path / "missing", tmp_path):
        with pytest.raises(OSError):
            hashing.hash_file(unsafe, identity)


def test_refuses_replaced_file(tmp_path: Path) -> None:
    path = tmp_path / "file"
    path.write_bytes(b"old")
    identity = hashing.regular_identity(path)
    path.rename(tmp_path / "old")
    path.write_bytes(b"new")
    with pytest.raises(OSError, match="changed before hashing"):
        hashing.hash_file(path, identity)


def test_detects_same_size_write_during_hashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "file"
    path.write_bytes(b"old")
    identity = hashing.regular_identity(path)
    original_read = hashing.os.read

    def read(descriptor: int, size: int) -> bytes:
        data = original_read(descriptor, size)
        if data:
            path.write_bytes(b"new")
        return data

    monkeypatch.setattr(hashing.os, "read", read)
    with pytest.raises(OSError, match="changed during hashing"):
        hashing.hash_file(path, identity)
