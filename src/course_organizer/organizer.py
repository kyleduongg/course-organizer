"""Build an immutable plan and execute only its approved entries."""

import errno
import os
import stat
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from uuid import uuid4

from course_organizer.classifier import (
    ACADEMIC_EXTENSIONS,
    ClassificationResult,
    classification_reasons,
)
from course_organizer.config import Config, ConfigError, config_path, load_config
from course_organizer.filesystem import (
    LINK_NO_MUTATION_ERRORS,
    FileIdentity,
    case_matches,
    directory_fd,
    directory_identity,
    identity_at,
    open_regular_candidate,
)
from course_organizer.hashing import hash_descriptor, hash_file
from course_organizer.history import (
    HistoryError,
    Journal,
    MoveIntent,
    history_path,
    open_journal,
)
from course_organizer.naming import generate_destination
from course_organizer.scanner import (
    ScanEntry,
    ScanResult,
    ScanStatus,
    review_source_issue,
)
from course_organizer.versioning import (
    ExistingVersion,
    MaterialFamily,
    VersionDecision,
    VersionInventory,
    VersionStatus,
    material_family,
    verify_inventory,
)


@dataclass(frozen=True)
class ApprovedSettings:
    quarter: str
    destination: Path
    registrations: tuple[tuple[str, tuple[str, ...]], ...]
    path: Path

    @classmethod
    def capture(cls, config: Config) -> "ApprovedSettings":
        registrations = tuple(
            (quarter, tuple(courses))
            for quarter, courses in sorted(config.quarters.items())
        )
        return cls(
            config.active_quarter,
            config.destination,
            registrations,
            Path(os.path.abspath(config_path())),
        )


@dataclass(frozen=True)
class OrganizationPlan:
    batch_id: str
    settings: ApprovedSettings
    journal_path: Path
    source_directory: Path
    root_identity: tuple[int, int] | None
    entries: tuple[ScanEntry, ...]
    approved_versions: tuple[VersionDecision, ...] = ()


class OperationStatus(str, Enum):
    MOVED = "moved"
    UNCHANGED = "unchanged"
    FAILED = "failed"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True)
class OperationResult:
    entry: ScanEntry
    status: OperationStatus
    explanation: str

    @property
    def original_classification(self) -> ClassificationResult | None:
        evidence = self.entry.automatic_evidence
        return evidence.classification if evidence else self.entry.classification


@dataclass(frozen=True)
class BatchResult:
    operations: tuple[OperationResult, ...]
    stopped: str | None = None

    def counts(self) -> dict[OperationStatus, int]:
        totals = Counter(result.status for result in self.operations)
        return {status: totals[status] for status in OperationStatus}


def build_plan(scan: ScanResult, config: Config) -> OrganizationPlan:
    """Freeze the reviewed proposals, excluding ambiguous or unsnapshotted entries."""
    sources = Counter(entry.source_path for entry in scan.entries)
    destinations = Counter(
        str(entry.absolute_destination).casefold()
        for entry in scan.entries
        if entry.absolute_destination is not None
    )
    entries: list[ScanEntry] = []
    for entry in scan.entries:
        if entry.status is ScanStatus.READY:
            if (
                sources[entry.source_path] > 1
                or destinations[str(entry.absolute_destination).casefold()] > 1
            ):
                entry = replace(
                    entry,
                    status=ScanStatus.COLLISION,
                    explanation="Duplicate source or conflicting destination in the plan.",
                )
            elif (
                entry.source_identity is None
                or entry.absolute_destination is None
                or scan.root_identity is None
            ):
                entry = replace(
                    entry,
                    status=ScanStatus.ERROR,
                    explanation="Source identity or destination is missing from the scan.",
                )
        entries.append(entry)
    return OrganizationPlan(
        uuid4().hex,
        ApprovedSettings.capture(config),
        history_path(),
        scan.source_directory,
        scan.root_identity,
        tuple(entries),
        tuple(
            entry.version_decision
            for entry in entries
            if entry.status is ScanStatus.READY and entry.version_decision is not None
        ),
    )


def _current_config(plan: OrganizationPlan) -> Config:
    config = load_config()
    if (
        ApprovedSettings.capture(config) != plan.settings
        or history_path() != plan.journal_path
    ):
        raise ConfigError("Configuration changed after preview. Run organize again.")
    return config


MOVEMENT_SUPPORTED = (
    all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK"))
    and {os.open, os.stat, os.mkdir, os.link, os.unlink} <= os.supports_dir_fd
    and os.link in os.supports_follow_symlinks
    and os.listdir in os.supports_fd
)


def _same_directory(path: Path, descriptor: int) -> None:
    with directory_fd(path) as current:
        if not os.path.samestat(os.fstat(current), os.fstat(descriptor)):
            raise OSError(f"Directory changed during movement: {path}")


@contextmanager
def _destination_parent(
    root: Path, destination: Path, *, create: bool
) -> Iterator[int]:
    """Open or create the exact approved parent path, one component at a time."""
    with ExitStack() as stack:
        parent = stack.enter_context(directory_fd(Path(root.anchor)))
        for index, part in enumerate(destination.parent.parts[1:], 2):
            if index > len(root.parts) and case_matches(parent, part) - {part}:
                raise OSError(f"Case-insensitive destination parent conflict: {part}")
            try:
                child = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
                )
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(part, dir_fd=parent)
                except FileExistsError:
                    pass
                child = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
                )
            stack.callback(os.close, child)
            # Also covers a directory left by an earlier failed execution.
            if create:
                os.fsync(parent)
            parent = child
        yield parent


def _verify_destination_parent(root: Path, destination: Path, descriptor: int) -> None:
    with _destination_parent(root, destination, create=False) as current:
        if not os.path.samestat(os.fstat(current), os.fstat(descriptor)):
            raise OSError(
                f"Destination parent changed during movement: {destination.parent}"
            )


class UnapprovedDestination(OSError):
    """An entry has no valid authorization for its destination."""


def _validate_entry(plan: OrganizationPlan, entry: ScanEntry, config: Config) -> None:
    source = entry.source_path
    if not source.is_absolute() or ".." in source.parts:
        raise OSError("Unsafe source path.")
    if issue := review_source_issue(source, plan.source_directory, config):
        raise OSError(issue)
    if source == plan.journal_path:
        raise OSError("Source is reserved for operation history.")
    classification = entry.classification
    extension = source.suffix.lower()
    if (
        classification is None
        or classification.original_filename != source.name
        or extension not in ACADEMIC_EXTENSIONS
        or classification.extension != extension
        or classification_reasons(
            classification.course_code,
            classification.material_type,
            classification.material_number,
            classification.extension,
        )
    ):
        raise OSError("Source has an invalid or incomplete academic classification.")
    proposal = generate_destination(classification, config, resolve_symlinks=False)
    decision = entry.version_decision
    if decision is not None:
        family = material_family(classification, config, proposal)
        version = decision.version
        if (
            family is None
            or decision not in plan.approved_versions
            or decision.status is not VersionStatus.ALLOCATED
            or decision.family != family
            or decision.source.path != source
            or decision.source.identity != entry.source_identity
            or not decision.sha256
            or version is None
            or type(version) is not int
            or version
            != max((item.number for item in decision.inventory.versions), default=0)
            + 1
            + sum(
                other.family == family
                and other.source.path.as_posix() < source.as_posix()
                for other in plan.approved_versions
            )
            or any(
                item.sha256 == decision.sha256 for item in decision.inventory.versions
            )
            or decision.destination != family.destination_for(version)
            or entry.absolute_destination != decision.destination
            or entry.relative_destination
            != decision.destination.relative_to(config.destination)
        ):
            raise UnapprovedDestination(
                f"{family.label.capitalize() if family else 'Material'} destination does not agree with the approved version allocation."
            )
        return
    if (
        proposal.absolute_destination is None
        or any(item.source.path == source for item in plan.approved_versions)
        or proposal.absolute_destination != entry.absolute_destination
        or proposal.relative_destination != entry.relative_destination
    ):
        raise UnapprovedDestination(
            "Destination no longer agrees with the approved plan."
        )


def _verify_source_root(plan: OrganizationPlan) -> None:
    with directory_fd(plan.source_directory) as root:
        info = os.fstat(root)
        if (info.st_dev, info.st_ino) != plan.root_identity:
            raise OSError("Approved source directory changed after the scan.")


def _move_one(
    plan: OrganizationPlan,
    entry: ScanEntry,
    journal: Journal,
    cancelled: Callable[[], bool],
    moved_versions: dict[MaterialFamily, VersionInventory],
) -> tuple[OperationResult, str | None]:
    identity = entry.source_identity
    source = entry.source_path
    destination = entry.absolute_destination
    classification = entry.classification
    if identity is None or destination is None or classification is None:
        return OperationResult(
            entry, OperationStatus.FAILED, "Incomplete plan entry."
        ), None

    intent = MoveIntent(
        plan.batch_id,
        uuid4().hex,
        plan.settings.quarter,
        plan.source_directory,
        plan.settings.destination,
        source,
        destination,
        classification,
        entry.automatic_evidence.classification
        if entry.automatic_evidence
        else classification,
        entry.detection_source,
        entry.manual_fields,
        identity,
        None,
    )
    intent_started = False
    recorded = False
    mutation_pending = False
    stopped = None
    try:
        config = _current_config(plan)
        _validate_entry(plan, entry, config)
        _verify_source_root(plan)
        decision = entry.version_decision
        inventory = None
        if decision is not None:
            inventory = moved_versions.get(decision.family, decision.inventory)
            verify_inventory(decision.family, config, inventory)
        with ExitStack() as stack:
            source_parent = stack.enter_context(directory_fd(source.parent))
            source_file = stack.enter_context(ExitStack())
            source_fd = open_regular_candidate(source_parent, source.name)
            source_file.callback(os.close, source_fd)
            if FileIdentity.from_stat(
                os.fstat(source_fd)
            ) != identity or not stat.S_ISREG(identity.mode):
                raise OSError("Source changed since classification.")
            digest = hash_descriptor(source_fd)
            if (
                entry.approved_content_digest is not None
                and digest != entry.approved_content_digest
            ):
                raise OSError(
                    "Source no longer matches the accepted recommendation. Scan again."
                )
            if decision is not None and digest != decision.sha256:
                raise OSError(
                    f"Source no longer matches the approved {decision.family.label} content. Scan again."
                )
            os.fsync(source_fd)
            if identity_at(source_parent, source.name) != identity:
                raise OSError("Source changed during verification.")
            intent = replace(intent, sha256=digest)
            intent_started = True
            journal.intend(intent)
            recorded = True
            parent = stack.enter_context(
                _destination_parent(plan.settings.destination, destination, create=True)
            )
            if os.fstat(parent).st_dev != identity.device:
                raise OSError(
                    "Cross-filesystem movement is unavailable. Choose a destination on the source filesystem."
                )
            # Check directory synchronization support before establishing the link.
            os.fsync(parent)
            os.fsync(source_parent)
            _current_config(plan)
            _verify_source_root(plan)
            _same_directory(source.parent, source_parent)
            _verify_destination_parent(plan.settings.destination, destination, parent)
            if case_matches(parent, destination.name):
                raise FileExistsError(f"Destination is occupied: {destination}")
            if identity_at(source_parent, source.name) != identity:
                raise OSError("Source changed before movement.")
            journal.verify()
            if cancelled():
                raise KeyboardInterrupt
            if decision is not None and inventory is not None:
                verify_inventory(decision.family, config, inventory, parent=parent)
            mutation_pending = True
            try:
                os.link(
                    source.name,
                    destination.name,
                    src_dir_fd=source_parent,
                    dst_dir_fd=parent,
                    follow_symlinks=False,
                )
            except OSError as exc:
                # Some filesystems can report an I/O failure after creating a link.
                mutation_pending = exc.errno not in LINK_NO_MUTATION_ERRORS
                if exc.errno == errno.EXDEV:
                    raise OSError(
                        "Cross-filesystem movement is unavailable. Choose a destination on the source filesystem."
                    ) from exc
                raise

            linked = identity_at(parent, destination.name)
            if (
                linked
                != replace(
                    identity, changed_ns=linked.changed_ns, links=identity.links + 1
                )
                or linked != FileIdentity.from_stat(os.fstat(source_fd))
                or hash_descriptor(source_fd) != digest
            ):
                raise OSError(
                    "Could not verify the linked destination. Inspect both paths."
                )
            os.fsync(parent)
            journal.verify()
            _verify_source_root(plan)
            _verify_destination_parent(plan.settings.destination, destination, parent)
            _same_directory(source.parent, source_parent)
            if (
                case_matches(parent, destination.name) != {destination.name}
                or identity_at(parent, destination.name) != linked
                or identity_at(source_parent, source.name) != linked
            ):
                raise OSError(
                    "Source or destination changed after linking. Inspect both paths."
                )
            version = decision.version if decision is not None else None
            if decision is not None and inventory is not None and version is not None:
                linked_inventory = VersionInventory(
                    directory_identity(parent),
                    (
                        *inventory.versions,
                        ExistingVersion(version, destination, linked, digest),
                    ),
                )
                verify_inventory(
                    decision.family, config, linked_inventory, parent=parent
                )
            if cancelled():
                raise KeyboardInterrupt
            os.unlink(source.name, dir_fd=source_parent)
            os.fsync(source_parent)
            _verify_destination_parent(plan.settings.destination, destination, parent)
            _same_directory(source.parent, source_parent)
            final = identity_at(parent, destination.name)
            if final != replace(
                identity, changed_ns=final.changed_ns
            ) or final != FileIdentity.from_stat(os.fstat(source_fd)):
                raise OSError(
                    "Destination changed after source removal. Inspect both paths."
                )
            try:
                identity_at(source_parent, source.name)
            except FileNotFoundError:
                pass
            else:
                raise OSError(
                    "Source path was recreated during movement. Inspect both paths."
                )
            if decision is not None and inventory is not None and version is not None:
                # A filesystem can expose the final ctime when the source
                # descriptor closes. Verify only the file this move produced.
                source_file.close()
                settled = identity_at(parent, destination.name)
                if settled != final and (
                    settled != replace(final, changed_ns=settled.changed_ns)
                    or hash_file(destination, settled) != digest
                ):
                    raise OSError(
                        "Destination changed after closing the source. Inspect both paths."
                    )
                _verify_destination_parent(
                    plan.settings.destination, destination, parent
                )
                moved_versions[decision.family] = VersionInventory(
                    directory_identity(parent),
                    (
                        *inventory.versions,
                        ExistingVersion(version, destination, settled, digest),
                    ),
                )
        status = OperationStatus.MOVED
        explanation = (
            "Established and verified the destination before removing the source."
        )
    except UnapprovedDestination as exc:
        return OperationResult(entry, OperationStatus.FAILED, str(exc)), None
    except HistoryError as exc:
        status = (
            OperationStatus.UNCERTAIN if mutation_pending else OperationStatus.FAILED
        )
        return OperationResult(
            entry, status, str(exc)
        ), "Operation history could not be updated."
    except (OSError, ConfigError, KeyboardInterrupt) as exc:
        if intent_started and not recorded:
            detail = str(exc) or "Interrupted while recording the intended move."
            return OperationResult(
                entry, OperationStatus.FAILED, detail
            ), "Operation history intent could not be confirmed."
        status = (
            OperationStatus.UNCERTAIN if mutation_pending else OperationStatus.FAILED
        )
        explanation = str(exc)
        if isinstance(exc, KeyboardInterrupt):
            explanation = "Execution interrupted."
            stopped = explanation
        elif isinstance(exc, ConfigError):
            stopped = explanation
        if mutation_pending:
            stopped = "Movement outcome is uncertain. Inspect both paths and the operation history."

    try:
        if not recorded:
            journal.intend(intent)
        journal.finish(intent, status.value, explanation)
    except (OSError, KeyboardInterrupt) as exc:
        if mutation_pending:
            status = OperationStatus.UNCERTAIN
        detail = str(exc) or "Interrupted while recording the outcome."
        return OperationResult(
            entry, status, detail
        ), "Operation history outcome could not be confirmed."
    return OperationResult(entry, status, explanation), stopped


def execute_plan(
    plan: OrganizationPlan, *, cancelled: Callable[[], bool] = lambda: False
) -> BatchResult:
    """Execute an explicitly approved plan. An uncertain outcome stops the batch."""
    results: list[OperationResult] = []
    moved_versions: dict[MaterialFamily, VersionInventory] = {}
    stopped = None
    try:
        if any(entry.status is ScanStatus.READY for entry in plan.entries):
            if not MOVEMENT_SUPPORTED:
                raise OSError("Safe movement is unavailable on this platform.")
            _current_config(plan)
            if cancelled():
                raise KeyboardInterrupt
            with open_journal(plan.journal_path) as journal:
                for entry in plan.entries:
                    if stopped:
                        break
                    if cancelled():
                        raise KeyboardInterrupt
                    if entry.status is ScanStatus.READY:
                        result, stopped = _move_one(
                            plan, entry, journal, cancelled, moved_versions
                        )
                    else:
                        result = OperationResult(
                            entry, OperationStatus.UNCHANGED, entry.explanation
                        )
                    results.append(result)
    except (OSError, ConfigError, KeyboardInterrupt) as exc:
        stopped = str(exc) or "Execution interrupted."
    for entry in plan.entries[len(results) :]:
        explanation = (
            "Batch stopped before this entry was attempted."
            if entry.status is ScanStatus.READY and stopped
            else entry.explanation
        )
        results.append(OperationResult(entry, OperationStatus.UNCHANGED, explanation))
    return BatchResult(tuple(results), stopped)
