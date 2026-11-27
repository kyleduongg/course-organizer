"""Descriptor-relative filesystem helpers."""

import errno
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


def open_directory_no_follow(path: Path) -> int:
    """Open an absolute directory without following any component symlinks."""
    directory = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in path.parts[1:]:
            child = os.open(
                component,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=directory,
            )
            os.close(directory)
            directory = child
        return directory
    except BaseException:
        os.close(directory)
        raise


@dataclass(frozen=True)
class FileIdentity:
    device: int
    inode: int
    mode: int
    size: int
    modified_ns: int
    changed_ns: int
    links: int
    uid: int
    gid: int

    @classmethod
    def from_stat(cls, info: os.stat_result) -> "FileIdentity":
        return cls(
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
            info.st_nlink,
            info.st_uid,
            info.st_gid,
        )


@contextmanager
def directory_fd(path: Path) -> Iterator[int]:
    descriptor = open_directory_no_follow(path)
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def open_regular_candidate(parent: int, name: str) -> int:
    return os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)


def identity_at(parent: int, name: str) -> FileIdentity:
    return FileIdentity.from_stat(os.stat(name, dir_fd=parent, follow_symlinks=False))


def case_matches(parent: int, name: str) -> set[str]:
    return {
        entry for entry in os.listdir(parent) if entry.casefold() == name.casefold()
    }


def directory_identity(parent: int) -> tuple[int, int]:
    info = os.fstat(parent)
    return info.st_dev, info.st_ino


# Other errors, such as EIO, can be reported after a link has been established.
LINK_NO_MUTATION_ERRORS = frozenset(
    (
        errno.EACCES,
        errno.EEXIST,
        errno.EMLINK,
        errno.ENOENT,
        errno.ENOSPC,
        errno.EPERM,
        errno.EROFS,
        errno.EXDEV,
        errno.EOPNOTSUPP,
    )
)
