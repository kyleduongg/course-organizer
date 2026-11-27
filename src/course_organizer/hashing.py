"""Read-only SHA-256 hashing for verified regular files."""

import hashlib
import os
import stat
from pathlib import Path

from course_organizer.filesystem import (
    FileIdentity,
    directory_fd,
    open_regular_candidate,
)

CHUNK_SIZE = 1024 * 1024


def hash_descriptor(
    descriptor: int, *, expected_identity: FileIdentity | None = None
) -> str:
    """Hash an open regular file from the beginning and reject changes."""
    before = FileIdentity.from_stat(os.fstat(descriptor))
    if not stat.S_ISREG(before.mode):
        raise OSError("Expected a regular file.")
    if expected_identity is not None and before != expected_identity:
        raise OSError("File changed before hashing. Scan again.")
    os.lseek(descriptor, 0, os.SEEK_SET)
    digest = hashlib.sha256()
    size = 0
    while chunk := os.read(descriptor, CHUNK_SIZE):
        size += len(chunk)
        if size > before.size:
            raise OSError(
                "File grew during hashing. Scan again after it stops changing."
            )
        digest.update(chunk)
    if size != before.size or FileIdentity.from_stat(os.fstat(descriptor)) != before:
        raise OSError(
            "File changed during hashing. Scan again after it stops changing."
        )
    return digest.hexdigest()


def _require_safe_path(path: Path) -> None:
    if not path.is_absolute() or ".." in path.parts or path == path.parent:
        raise OSError(f"Expected a safe absolute file path: {path}")
    if not (
        all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK"))
        and {os.open, os.stat} <= os.supports_dir_fd
        and os.stat in os.supports_follow_symlinks
    ):
        raise OSError("Safe file verification is unavailable on this platform.")


def _regular_identity(parent: int, name: str) -> FileIdentity:
    identity = FileIdentity.from_stat(
        os.stat(name, dir_fd=parent, follow_symlinks=False)
    )
    if not stat.S_ISREG(identity.mode):
        raise OSError(f"Expected a regular file: {name}")
    return identity


def regular_identity(path: Path) -> FileIdentity:
    """Snapshot a regular file without following symlinks."""
    _require_safe_path(path)
    with directory_fd(path.parent) as parent:
        return _regular_identity(parent, path.name)


def hash_file(path: Path, expected: FileIdentity) -> str:
    """Hash only the file identified by the caller's snapshot."""
    _require_safe_path(path)
    with directory_fd(path.parent) as parent:
        if _regular_identity(parent, path.name) != expected:
            raise OSError("File changed before hashing. Scan again.")
        descriptor = open_regular_candidate(parent, path.name)
        try:
            if FileIdentity.from_stat(os.fstat(descriptor)) != expected:
                raise OSError("File changed before hashing. Scan again.")
            digest = hash_descriptor(descriptor)
            if (
                FileIdentity.from_stat(os.fstat(descriptor)) != expected
                or regular_identity(path) != expected
            ):
                raise OSError("File changed during hashing. Scan again.")
            return digest
        finally:
            os.close(descriptor)
