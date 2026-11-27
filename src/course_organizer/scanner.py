"""Read-only directory scanning and destination checks."""

from __future__ import annotations

import os
import stat
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from course_organizer.classifier import (
    ACADEMIC_EXTENSIONS,
    MAX_MATERIAL_NUMBER,
    NUMBER_REQUIRED_TYPES,
    ClassificationResult,
    MaterialType,
    classification_reasons,
)
from course_organizer.config import Config, config_path
from course_organizer.duplicates import (
    Candidate,
    DuplicateEvidence,
    MatchKind,
    compare_duplicates,
)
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
from course_organizer.hashing import regular_identity
from course_organizer.naming import generate_destination
from course_organizer.versioning import (
    HOMEWORK_TYPES,
    MaterialFamily,
    VersionDecision,
    VersionInventory,
    VersionSource,
    VersionStatus,
    material_family,
    plan_family,
    snapshot_inventory,
    verify_inventory,
)

if TYPE_CHECKING:
    from course_organizer.recommendation_review import AcceptedClassification


class ScanStatus(str, Enum):
    READY = "Ready"
    NEEDS_REVIEW = "Needs review"
    UNSUPPORTED = "Unsupported"
    COLLISION = "Collision"
    DUPLICATE = "Duplicate"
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
    duplicate_evidence: tuple[DuplicateEvidence, ...] = ()
    destination_occupied: bool = False
    version_decision: VersionDecision | None = None
    approved_content_digest: str | None = None
    provisional_destination: Path | None = None
    destination_issue: _DestinationIssue | None = None
    scanned_inventory: VersionInventory | None = None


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
    check_duplicates: bool = False
    version_homework: bool = False
    version_materials: bool = False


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


class _DestinationIssue(NamedTuple):
    status: ScanStatus
    explanation: str
    occupant: Path | None = None
    identities: tuple[tuple[Path, FileIdentity], ...] = ()


def _destination_issue(root: Path, relative: Path) -> _DestinationIssue | None:
    """Check the actual directory entries, including case variants and links."""
    if relative.is_absolute() or not relative.parts or ".." in relative.parts:
        return _DestinationIssue(ScanStatus.ERROR, "Unsafe destination path.")
    try:
        for parent in (*reversed(root.parents), root):
            try:
                info = parent.lstat()
            except FileNotFoundError:
                return None
            if _is_link(info) or not stat.S_ISDIR(info.st_mode):
                return _DestinationIssue(
                    ScanStatus.ERROR, f"Unsafe destination directory: {parent}"
                )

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
                return _DestinationIssue(
                    ScanStatus.COLLISION,
                    f"Destination is already occupied in {parent}.",
                    matches[0] if len(matches) == 1 else None,
                    tuple(
                        (path, FileIdentity.from_stat(path.lstat()))
                        for path in sorted(matches)
                    ),
                )
            if len(matches) > 1:
                return _DestinationIssue(
                    ScanStatus.ERROR,
                    f"Ambiguous destination parent: {parent / part}",
                )
            parent = matches[0]
            info = parent.lstat()
            if _is_link(info) or not stat.S_ISDIR(info.st_mode):
                return _DestinationIssue(
                    ScanStatus.ERROR, f"Unsafe destination parent: {parent}"
                )
    except (OSError, ScanError) as exc:
        return _DestinationIssue(ScanStatus.ERROR, f"Cannot check destination: {exc}")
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
        automatic_evidence=detected,
    )
    if classification.extension not in ACADEMIC_EXTENSIONS:
        return replace(
            entry,
            status=ScanStatus.UNSUPPORTED,
            explanation="Unsupported academic file extension.",
        )
    if not classification.complete:
        return entry
    return propose_destination(entry, classification, config)


def propose_destination(
    entry: ScanEntry, classification: ClassificationResult, config: Config
) -> ScanEntry:
    """Apply the scanner's naming and destination checks."""
    proposal = generate_destination(classification, config, resolve_symlinks=False)
    relative = proposal.relative_destination
    absolute = proposal.absolute_destination
    issue = None
    if relative is None or absolute is None:
        status = ScanStatus.ERROR
        explanation = proposal.explanation or "Cannot generate a safe destination."
    else:
        issue = _destination_issue(config.destination, relative)
        if relative == entry.relative_destination and issue != entry.destination_issue:
            status, explanation = (
                ScanStatus.ERROR,
                "Destination changed since scanning. Scan again.",
            )
        else:
            status, explanation = (
                issue or _DestinationIssue(ScanStatus.READY, entry.explanation)
            )[:2]
    return replace(
        entry,
        classification=classification,
        status=status,
        explanation=explanation,
        relative_destination=relative if status is not ScanStatus.ERROR else None,
        absolute_destination=absolute if status is not ScanStatus.ERROR else None,
        destination_occupied=issue is not None and issue.status is ScanStatus.COLLISION,
        destination_issue=issue,
        scanned_inventory=entry.scanned_inventory
        if relative == entry.relative_destination
        else None,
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


def apply_accepted_classification(
    entry: ScanEntry, accepted: AcceptedClassification, config: Config, root: Path
) -> ScanEntry:
    """Bind a reviewed classification to its scanned source and revalidate naming."""
    path = entry.source_path
    classification = accepted.classification
    kind = classification.material_type
    number = classification.material_number
    issue: str | None
    if (
        entry.status
        not in {ScanStatus.NEEDS_REVIEW, ScanStatus.READY, ScanStatus.COLLISION}
        or entry.automatic_evidence is None
        or accepted.source_path != path
        or accepted.source_identity != entry.source_identity
        or accepted.source_identity.links != 1
        or classification.original_filename != path.name
        or classification.extension != path.suffix.lower()
        or classification.course_code not in config.courses
        or not classification.complete
        or classification_reasons(
            classification.course_code, kind, number, classification.extension
        )
        or (
            number is not None
            and (
                (
                    kind not in NUMBER_REQUIRED_TYPES
                    and kind is not MaterialType.FLASHCARDS
                )
                or type(number) is not int
                or not 1 <= number <= MAX_MATERIAL_NUMBER
            )
        )
    ):
        issue = "Accepted classification does not match an eligible scanned source."
    else:
        issue = review_source_issue(path, root, config)
        if issue is None:
            try:
                if regular_identity(path) != accepted.source_identity:
                    raise OSError("Source changed after classification acceptance.")
            except OSError:
                issue = "Source could not be verified after classification acceptance."
    if issue is None and accepted.approved_destination is not None:
        proposal = generate_destination(classification, config, resolve_symlinks=False)
        family = material_family(classification, config, proposal)
        try:
            if proposal.absolute_destination != accepted.approved_destination:
                raise OSError(
                    "Destination no longer agrees with the accepted classification."
                )
            if family is not None and accepted.destination_inventory is not None:
                verify_inventory(family, config, accepted.destination_inventory)
        except OSError as exc:
            issue = str(exc)
    if issue:
        return replace(
            entry,
            status=ScanStatus.ERROR,
            explanation=issue,
            relative_destination=None,
            absolute_destination=None,
        )
    corrections = accepted.corrections
    fields = tuple(
        field
        for field, value in (
            ("course", corrections.course_code),
            ("material type", corrections.material_type),
            ("material number", corrections.material_number),
            ("lecture part", corrections.lecture_part),
        )
        if value is not None
    )
    updated = propose_destination(
        replace(
            entry,
            explanation="Classification complete.",
            detection_source=DetectionSource.RECOMMENDATION,
            manual_fields=fields,
            approved_content_digest=accepted.sha256,
        ),
        classification,
        config,
    )
    return replace(
        updated,
        scanned_inventory=updated.scanned_inventory or accepted.destination_inventory,
    )


def scan_directory(
    source: Path,
    config: Config,
    *,
    recursive: bool = False,
    inspect_content: bool = False,
    check_duplicates: bool = False,
    version_homework: bool = False,
    version_materials: bool = False,
    snapshot_versions: bool = False,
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

    if snapshot_versions or version_materials or version_homework:
        entries = [
            _snapshot_entry(entry, config)
            if snapshot_versions
            or version_materials
            or (
                entry.classification is not None
                and entry.classification.material_type in HOMEWORK_TYPES
            )
            else entry
            for entry in entries
        ]
    entries.sort(key=lambda entry: entry.source_path.relative_to(root).as_posix())
    return replace(
        finalize_scan(
            root,
            entries,
            files_examined,
            duplicate_config=config if check_duplicates or version_materials else None,
            version_config=config if version_homework or version_materials else None,
            version_materials=version_materials,
        ),
        root_identity=(root_info.st_dev, root_info.st_ino),
    )


def _snapshot_entry(entry: ScanEntry, config: Config) -> ScanEntry:
    if entry.classification is None or entry.absolute_destination is None:
        return entry
    proposal = generate_destination(
        entry.classification, config, resolve_symlinks=False
    )
    family = material_family(entry.classification, config, proposal)
    if family is None:
        return entry
    try:
        return replace(entry, scanned_inventory=snapshot_inventory(family, config))
    except OSError as exc:
        return replace(entry, status=ScanStatus.ERROR, explanation=str(exc))


def finalize_scan(
    root: Path,
    entries: list[ScanEntry],
    files_examined: int,
    *,
    duplicate_config: Config | None = None,
    version_config: Config | None = None,
    version_materials: bool = False,
) -> ScanResult:
    """Mark shared destinations and rebuild counts for the current proposals."""
    config = version_config or duplicate_config
    if config is not None:
        entries = [
            replace(
                entry,
                status=ScanStatus.ERROR,
                explanation="Destination changed since scanning. Scan again.",
                duplicate_evidence=(),
            )
            if entry.relative_destination is not None
            and entry.status
            in {ScanStatus.READY, ScanStatus.COLLISION, ScanStatus.DUPLICATE}
            and entry.version_decision is None
            and _destination_issue(config.destination, entry.relative_destination)
            != entry.destination_issue
            else entry
            for entry in entries
        ]
    families = (
        _material_proposals(entries, version_config, version_materials)
        if version_config
        else {}
    )
    version_sources = {source.path for group in families.values() for source in group}
    if duplicate_config is not None:
        entries = _apply_duplicate_checks(
            [
                replace(entry, relative_destination=None)
                if entry.source_path in version_sources
                else entry
                for entry in entries
            ],
            duplicate_config,
        )
    else:
        batch_reason = "Multiple source files target this destination."
        targets = Counter(
            str(entry.relative_destination).casefold()
            for entry in entries
            if entry.relative_destination is not None
        )
        for index, entry in enumerate(entries):
            if (
                entry.source_path not in version_sources
                and entry.status
                in {ScanStatus.READY, ScanStatus.COLLISION, ScanStatus.DUPLICATE}
                and entry.relative_destination is not None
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
    if version_config is not None:
        entries = _apply_material_versions(
            root, entries, version_config, families, version_sources
        )
    counts = Counter(entry.status for entry in entries)
    return ScanResult(
        root,
        tuple(entries),
        ScanSummary(files_examined, {status: counts[status] for status in ScanStatus}),
        check_duplicates=duplicate_config is not None,
        version_homework=version_config is not None,
        version_materials=version_materials,
    )


def _apply_duplicate_checks(
    entries: list[ScanEntry], config: Config
) -> list[ScanEntry]:
    candidates = []
    groups: dict[str, list[ScanEntry]] = defaultdict(list)
    occupied: dict[str, _DestinationIssue | None] = {}
    proposals: dict[str, Path] = {}
    for entry in entries:
        relative = entry.relative_destination
        target = relative.as_posix().casefold() if relative is not None else None
        if target is not None:
            groups[target].append(entry)
            if target not in occupied:
                assert relative is not None
                proposals[target] = relative
                occupied[target] = _destination_issue(config.destination, relative)
        if entry.source_identity is not None and entry.status in {
            ScanStatus.READY,
            ScanStatus.COLLISION,
            ScanStatus.DUPLICATE,
            ScanStatus.NEEDS_REVIEW,
        }:
            issue = occupied.get(target) if target is not None else None
            candidates.append(
                Candidate(
                    entry.source_path,
                    entry.source_identity,
                    target,
                    issue.occupant if issue else None,
                )
            )

    comparisons = compare_duplicates(candidates)
    changed_targets = {
        target
        for target, relative in proposals.items()
        if _destination_issue(config.destination, relative) != occupied[target]
    }
    group_results: dict[str, tuple[bool, bool]] = {}
    for target, group in groups.items():
        verified = [
            (entry.source_identity.size, comparison.source_digest)
            for entry in group
            if entry.source_identity is not None
            and (comparison := comparisons.get(entry.source_path)) is not None
            and comparison.source_error is None
        ]
        differs = (
            len({size for size, _ in verified}) > 1
            or len({digest for _, digest in verified if digest is not None}) > 1
        )
        identical = (
            len(group) > 1
            and len(verified) == len(group)
            and len(set(verified)) == 1
            and verified[0][1] is not None
        )
        group_results[target] = identical, differs

    updated = []
    for entry in entries:
        comparison = comparisons.get(entry.source_path)
        if comparison is None:
            updated.append(entry)
            continue
        status, reason = entry.status, entry.explanation
        relative = entry.relative_destination
        evidence = comparison.evidence
        if comparison.source_error:
            status, reason = (
                ScanStatus.ERROR,
                "Cannot verify source for duplicate detection.",
            )
        elif relative is not None:
            target = relative.as_posix().casefold()
            issue = occupied[target]
            identical, differs = group_results[target]
            if target in changed_targets or issue != entry.destination_issue:
                status, reason = (
                    ScanStatus.ERROR,
                    "Destination changed during comparison. Scan again.",
                )
                evidence = tuple(
                    item for item in evidence if item.kind is MatchKind.SOURCE
                )
            elif issue and issue.status is ScanStatus.ERROR:
                status, reason = issue[:2]
            elif len(groups[target]) > 1:
                status = ScanStatus.COLLISION
                reason = "Multiple source files target this destination."
                if identical and (issue is None or comparison.destination_matches):
                    status = ScanStatus.DUPLICATE
                    reason += " All sources have identical verified content."
                elif differs:
                    reason += " Source contents differ."
                elif not identical:
                    reason += " Could not verify identical content for every source."
                if issue:
                    reason += " " + issue.explanation
            elif issue:
                status, reason = issue[:2]
                if comparison.destination_matches:
                    status, reason = (
                        ScanStatus.DUPLICATE,
                        "Identical content is already present at the destination.",
                    )
            elif entry.destination_occupied:
                status, reason = (
                    ScanStatus.ERROR,
                    "Previously observed destination conflict is no longer present. Scan again.",
                )
            elif status in {ScanStatus.COLLISION, ScanStatus.DUPLICATE}:
                status, reason = ScanStatus.READY, "Classification complete."
            if target not in changed_targets and comparison.destination_differs:
                reason += " Source and destination contents differ."
        updated.append(
            replace(
                entry,
                status=status,
                explanation=reason,
                duplicate_evidence=evidence,
            )
        )
    return updated


def _material_proposals(
    entries: list[ScanEntry], config: Config, version_materials: bool
) -> dict[MaterialFamily, list[VersionSource]]:
    families: dict[MaterialFamily, list[VersionSource]] = defaultdict(list)
    for entry in entries:
        classification = entry.classification
        if (
            classification is None
            or (
                not version_materials
                and classification.material_type not in HOMEWORK_TYPES
            )
            or entry.source_identity is None
            or entry.status
            not in {
                ScanStatus.READY,
                ScanStatus.COLLISION,
                ScanStatus.DUPLICATE,
                ScanStatus.ERROR,
            }
        ):
            continue
        proposal = generate_destination(classification, config, resolve_symlinks=False)
        family = material_family(classification, config, proposal)
        if family is not None and (
            entry.absolute_destination == family.original_destination
            or entry.version_decision is not None
            or entry.status is ScanStatus.ERROR
        ):
            families[family].append(
                VersionSource(
                    entry.source_path,
                    entry.source_identity,
                    entry.destination_occupied,
                    entry.scanned_inventory,
                )
            )
    return families


def _apply_material_versions(
    root: Path,
    entries: list[ScanEntry],
    config: Config,
    families: dict[MaterialFamily, list[VersionSource]],
    version_sources: set[Path],
) -> list[ScanEntry]:
    reserved = {
        str(entry.absolute_destination).casefold()
        for entry in entries
        if entry.source_path not in version_sources
        and entry.absolute_destination is not None
    }
    prior_errors = {
        entry.source_path: tuple(
            error
            for item in entry.duplicate_evidence
            for error in item.verification_errors
        )
        or (entry.explanation,)
        for entry in entries
        if entry.status is ScanStatus.ERROR
    }
    decisions = {
        decision.source.path: decision
        for family, sources in families.items()
        for decision in plan_family(
            family, sources, config, root, reserved, prior_errors
        )
    }
    statuses = {
        VersionStatus.ALLOCATED: ScanStatus.READY,
        VersionStatus.DUPLICATE: ScanStatus.DUPLICATE,
        VersionStatus.CONFLICT: ScanStatus.COLLISION,
        VersionStatus.ERROR: ScanStatus.ERROR,
    }
    proposed_paths = {
        entry.source_path: entry.absolute_destination
        for entry in entries
        if entry.absolute_destination is not None
    }
    updated = []
    for entry in entries:
        decision = decisions.get(entry.source_path)
        if decision is not None:
            evidence = tuple(
                replace(item, matching_paths=paths, explanation=description)
                for item in entry.duplicate_evidence
                if not item.verification_errors and item.kind is MatchKind.SOURCE
                for known, description in (
                    (True, "Identical bytes targeting another destination."),
                    (False, item.explanation),
                )
                if (
                    paths := tuple(
                        path
                        for path in item.matching_paths
                        if (path in proposed_paths) == known
                        and (
                            path not in decisions
                            or decisions[path].family != decision.family
                        )
                    )
                )
            )
            entry = replace(
                entry,
                status=statuses[decision.status],
                explanation=decision.explanation,
                relative_destination=decision.destination.relative_to(
                    config.destination
                )
                if decision.destination is not None
                else None,
                absolute_destination=decision.destination,
                duplicate_evidence=decision.duplicate_evidence + evidence,
                version_decision=decision,
            )
        updated.append(entry)
    return updated
