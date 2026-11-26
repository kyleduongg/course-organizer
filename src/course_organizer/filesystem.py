"""Descriptor-relative path opening for read-only operations."""

import os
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
