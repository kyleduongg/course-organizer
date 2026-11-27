"""Read-only directory scanning and destination checks."""

import os
import stat
from collections import Counter
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

from course_organizer.classifier import ACADEMIC_EXTENSIONS, ClassificationResult
from course_organizer.config import Config, config_path
from course_organizer.file_classifier import (
    DetectionSource,
    FileClassificationResult,
    classify_file,
)
from course_organizer.filesystem import (
    FileIdentity,
    directory_fd,
    open_directory_no_follow,
    open_regular_candidate,
)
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
    automatic_evidence: FileClassificationResult | None = None
    manual_fields: tuple[str, ...] = ()
    source_identity: FileIdentity | None = None


@dataclass(frozen=True)
class ScanSummary:
    files_examined: int
    counts: dict[ScanStatus, int]


@dataclass(frozen=True)
class ScanResult:
    source_directory: Path
    entries: tuple[ScanEntry, ...]
    summary: ScanSummary
    root_identity: tuple[int, int] | None = None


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


def _scan_file(
    path: Path, config: Config, inspect_content: bool, info: os.stat_result
) -> ScanEntry:
    if not os.access(path, os.R_OK):
        return ScanEntry(
            path, path.name, ScanStatus.ERROR, "Source file is not readable."
        )
    identity = FileIdentity.from_stat(info)
    inspect_pdf = inspect_content and path.suffix.lower() == ".pdf"
    try:
        if inspect_pdf and hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd:
            with directory_fd(path.parent) as parent:
                descriptor = open_regular_candidate(parent, path.name)
                try:
                    if FileIdentity.from_stat(os.fstat(descriptor)) != identity:
                        raise OSError("Source changed before classification.")
                    detected = classify_file(
                        path, config.courses, inspect_content=True, source_fd=descriptor
                    )
                    if FileIdentity.from_stat(os.fstat(descriptor)) != identity:
                        raise OSError("Source changed during classification.")
                finally:
                    os.close(descriptor)
        else:
            detected = classify_file(path, config.courses, inspect_content=inspect_pdf)
        if FileIdentity.from_stat(path.lstat()) != identity:
            raise OSError("Source changed during classification.")
    except OSError as exc:
        return ScanEntry(path, path.name, ScanStatus.ERROR, str(exc))

    classification = detected.classification
    entry = ScanEntry(
        path,
        path.name,
        ScanStatus.NEEDS_REVIEW,
        detected.explanation,
        classification,
        detected.detection_source,
        source_identity=identity,
    )
    if classification.extension not in ACADEMIC_EXTENSIONS:
        return replace(
            entry,
            status=ScanStatus.UNSUPPORTED,
            explanation="Unsupported academic file extension.",
        )
    if not classification.complete:
        return replace(entry, automatic_evidence=detected)
    return propose_destination(entry, classification, config)


def propose_destination(
    entry: ScanEntry, classification: ClassificationResult, config: Config
) -> ScanEntry:
    """Apply the scanner's naming and destination checks."""
    proposal = generate_destination(classification, config, resolve_symlinks=False)
    relative = proposal.relative_destination
    absolute = proposal.absolute_destination
    if relative is None or absolute is None:
        status = ScanStatus.ERROR
        explanation = proposal.explanation or "Cannot generate a safe destination."
    else:
        issue = _destination_issue(config.destination, relative)
        status, explanation = issue or (ScanStatus.READY, entry.explanation)
    return replace(
        entry,
        classification=classification,
        status=status,
        explanation=explanation,
        relative_destination=relative if status is not ScanStatus.ERROR else None,
        absolute_destination=absolute if status is not ScanStatus.ERROR else None,
    )


def review_source_issue(path: Path, root: Path, config: Config) -> str | None:
    """Recheck that a pending source is still an eligible regular file."""
    if not path.is_relative_to(root):
        return "Source path is outside the scanned directory."
    relative = path.relative_to(root)
    settings = Path(os.path.abspath(config_path()))
    try:
        if (
            any(part.startswith(".") for part in relative.parts)
            or path.is_relative_to(config.destination)
            or path in {settings, settings.resolve()}
            or (
                settings.parent != root
                and settings.parent.is_relative_to(root)
                and path.is_relative_to(settings.parent)
            )
        ):
            return "Source is hidden or belongs to the destination or configuration."
        _source_directory(path.parent)
        info = path.lstat()
        if (
            _is_link(info)
            or not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN
            or not os.access(path, os.R_OK)
        ):
            return "Source is no longer a readable, visible regular file."
    except (OSError, RuntimeError, ScanError) as exc:
        return f"Cannot check source: {exc}"
    return None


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
        root_info = root.lstat()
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
                entries.append(_scan_file(path, config, inspect_content, info))
            else:
                entries.append(
                    ScanEntry(
                        path,
                        path.name,
                        ScanStatus.SKIPPED,
                        "Source is not a regular file.",
                    )
                )

    entries.sort(key=lambda entry: entry.source_path.relative_to(root).as_posix())
    return replace(
        finalize_scan(root, entries, files_examined),
        root_identity=(root_info.st_dev, root_info.st_ino),
    )


def finalize_scan(
    root: Path, entries: list[ScanEntry], files_examined: int
) -> ScanResult:
    """Mark shared destinations and rebuild counts for the current proposals."""
    batch_reason = "Multiple source files target this destination."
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
            reason = batch_reason
            if entry.status is ScanStatus.COLLISION:
                if entry.explanation.startswith(batch_reason):
                    continue
                reason += " " + entry.explanation
            entries[index] = replace(
                entry, status=ScanStatus.COLLISION, explanation=reason
            )
    counts = Counter(entry.status for entry in entries)
    return ScanResult(
        root,
        tuple(entries),
        ScanSummary(files_examined, {status: counts[status] for status in ScanStatus}),
    )
