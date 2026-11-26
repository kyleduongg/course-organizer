"""Read-only directory scanning and destination checks."""

import os
import stat
from collections import Counter
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

from course_organizer.classifier import ACADEMIC_EXTENSIONS, ClassificationResult
from course_organizer.config import Config, config_path
from course_organizer.file_classifier import DetectionSource, classify_file
from course_organizer.filesystem import open_directory_no_follow
from course_organizer.naming import generate_destination


class ScanStatus(str, Enum):
    READY = "Ready"
    NEEDS_REVIEW = "Needs review"
    UNSUPPORTED = "Unsupported"
    COLLISION = "Collision"
    SKIPPED = "Skipped"
    ERROR = "Error"


class ScanError(ValueError):
    """The source directory could not be scanned."""


@dataclass(frozen=True)
class ScanEntry:
    source_path: Path
    original_filename: str
    status: ScanStatus
    explanation: str
    classification: ClassificationResult | None = None
    detection_source: DetectionSource | None = None
    relative_destination: Path | None = None
    absolute_destination: Path | None = None


@dataclass(frozen=True)
class ScanSummary:
    files_examined: int
    counts: dict[ScanStatus, int]


@dataclass(frozen=True)
class ScanResult:
    source_directory: Path
    entries: tuple[ScanEntry, ...]
    summary: ScanSummary


def _is_link(info: os.stat_result) -> bool:
    # Windows junctions and other reparse points can redirect traversal too.
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _source_directory(path: Path) -> Path:
    # Check each component before normalizing "..", which can hide a symlink.
    absolute = path.expanduser().absolute()
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current /= part
        info = current.lstat()
        if _is_link(info):
            raise ScanError(f"Choose a source path without symbolic links: {current}")
        if not stat.S_ISDIR(info.st_mode):
            raise ScanError(f"Choose a directory; this path is not one: {current}")
    return Path(os.path.abspath(absolute))


def _children(directory: Path) -> list[Path]:
    if (
        hasattr(os, "O_NOFOLLOW")
        and os.open in os.supports_dir_fd
        and os.listdir in os.supports_fd
    ):
        descriptor = open_directory_no_follow(directory)
        try:
            return [directory / name for name in os.listdir(descriptor)]
        finally:
            os.close(descriptor)
    _source_directory(directory)
    return list(directory.iterdir())


def _destination_issue(root: Path, relative: Path) -> tuple[ScanStatus, str] | None:
    """Check the actual directory entries, including case variants and links."""
    if relative.is_absolute() or not relative.parts or ".." in relative.parts:
        return ScanStatus.ERROR, "Unsafe destination path."
    try:
        for parent in (*reversed(root.parents), root):
            try:
                info = parent.lstat()
            except FileNotFoundError:
                return None
            if _is_link(info) or not stat.S_ISDIR(info.st_mode):
                return ScanStatus.ERROR, f"Unsafe destination directory: {parent}"

        parent = root
        for index, part in enumerate(relative.parts):
            matches = [
                child
                for child in _children(parent)
                if child.name.casefold() == part.casefold()
            ]
            if not matches:
                return None
            if index == len(relative.parts) - 1:
                return (
                    ScanStatus.COLLISION,
                    f"Destination is already occupied in {parent}.",
                )
            if len(matches) > 1:
                return (
                    ScanStatus.ERROR,
                    f"Ambiguous destination parent: {parent / part}",
                )
            parent = matches[0]
            info = parent.lstat()
            if _is_link(info) or not stat.S_ISDIR(info.st_mode):
                return ScanStatus.ERROR, f"Unsafe destination parent: {parent}"
    except (OSError, ScanError) as exc:
        return ScanStatus.ERROR, f"Cannot check destination: {exc}"
    return None


def _scan_file(path: Path, config: Config, inspect_content: bool) -> ScanEntry:
    if not os.access(path, os.R_OK):
        return ScanEntry(
            path, path.name, ScanStatus.ERROR, "Source file is not readable."
        )
    detected = classify_file(
        path,
        config.courses,
        inspect_content=inspect_content and path.suffix.lower() == ".pdf",
    )
    classification = detected.classification
    if classification.extension not in ACADEMIC_EXTENSIONS:
        status = ScanStatus.UNSUPPORTED
        explanation = "Unsupported academic file extension."
        relative = absolute = None
    elif not classification.complete:
        status = ScanStatus.NEEDS_REVIEW
        explanation = detected.explanation
        relative = absolute = None
    else:
        proposal = generate_destination(classification, config, resolve_symlinks=False)
        relative = proposal.relative_destination
        absolute = proposal.absolute_destination
        if relative is None or absolute is None:
            status = ScanStatus.ERROR
            explanation = proposal.explanation or "Cannot generate a safe destination."
        else:
            issue = _destination_issue(config.destination, relative)
            status, explanation = issue or (ScanStatus.READY, detected.explanation)
            if status is ScanStatus.ERROR:
                relative = absolute = None
    return ScanEntry(
        path,
        path.name,
        status,
        explanation,
        classification,
        detected.detection_source,
        relative,
        absolute,
    )


def scan_directory(
    source: Path,
    config: Config,
    *,
    recursive: bool = False,
    inspect_content: bool = False,
) -> ScanResult:
    """Build a read-only snapshot for the active quarter."""
    try:
        root = _source_directory(source)
        settings = config_path().absolute()
        settings = Path(os.path.abspath(settings))
        settings_paths = {settings}
        try:
            settings_paths.add(settings.resolve())
        except (OSError, RuntimeError):
            pass
        # A dedicated overridden settings folder nested in the source is internal.
        internal = settings.parent if settings.parent.is_relative_to(root) else None
        if internal == root:
            internal = None
        if root.is_relative_to(config.destination):
            raise ScanError("Choose a source outside the academic destination.")
        if ".course-organizer" in root.parts:
            raise ScanError(
                "Choose a source outside the internal configuration directory."
            )
    except ScanError:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        raise ScanError(
            f"Cannot access source directory {source}. Check the path and permissions. {exc}"
        ) from exc

    entries: list[ScanEntry] = []
    files_examined = 0
    directories = [root]
    while directories:
        directory = directories.pop()
        try:
            children = sorted(_children(directory))
        except (OSError, ScanError) as exc:
            if directory == root:
                raise ScanError(
                    f"Cannot list source directory {root}. Check read permissions. {exc}"
                ) from exc
            entries.append(
                ScanEntry(
                    directory,
                    directory.name,
                    ScanStatus.ERROR,
                    f"Cannot list directory: {exc}",
                )
            )
            continue

        for path in children:
            if (
                path in settings_paths
                or path == internal
                or path.is_relative_to(config.destination)
            ):
                entries.append(
                    ScanEntry(
                        path,
                        path.name,
                        ScanStatus.SKIPPED,
                        "Destination or configuration path.",
                    )
                )
                continue
            if path.name.startswith("."):
                entries.append(
                    ScanEntry(path, path.name, ScanStatus.SKIPPED, "Hidden path.")
                )
                continue
            try:
                info = path.lstat()
            except OSError as exc:
                entries.append(
                    ScanEntry(
                        path,
                        path.name,
                        ScanStatus.ERROR,
                        f"Cannot inspect source path: {exc}",
                    )
                )
                continue
            if (
                _is_link(info)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN
            ):
                entries.append(
                    ScanEntry(
                        path,
                        path.name,
                        ScanStatus.SKIPPED,
                        "Hidden path or symbolic link.",
                    )
                )
            elif stat.S_ISDIR(info.st_mode):
                if recursive:
                    directories.append(path)
            elif stat.S_ISREG(info.st_mode):
                files_examined += 1
                entries.append(_scan_file(path, config, inspect_content))
            else:
                entries.append(
                    ScanEntry(
                        path,
                        path.name,
                        ScanStatus.SKIPPED,
                        "Source is not a regular file.",
                    )
                )

    targets = Counter(
        str(entry.relative_destination).casefold()
        for entry in entries
        if entry.relative_destination is not None
    )
    for index, entry in enumerate(entries):
        if (
            entry.relative_destination is not None
            and targets[str(entry.relative_destination).casefold()] > 1
        ):
            reason = "Multiple source files target this destination."
            if entry.status is ScanStatus.COLLISION:
                reason += " " + entry.explanation
            entries[index] = replace(
                entry, status=ScanStatus.COLLISION, explanation=reason
            )
    entries.sort(key=lambda entry: entry.source_path.relative_to(root).as_posix())
    counts = Counter(entry.status for entry in entries)
    return ScanResult(
        root,
        tuple(entries),
        ScanSummary(files_examined, {status: counts[status] for status in ScanStatus}),
    )
