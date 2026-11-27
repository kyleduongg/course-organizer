"""Preview and execute the exact reverse of confirmed organization moves."""

import os
import stat
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from uuid import uuid4

from course_organizer.config import config_path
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
    HistoricalMove,
    HistoryBatch,
    HistoryError,
    HistorySnapshot,
    Journal,
    UndoIntent,
    history_batches,
    history_path,
    journal_parent_identity,
    open_journal,
    read_history,
    select_batch,
)
from course_organizer.organizer import MOVEMENT_SUPPORTED


class UndoStatus(str, Enum):
    READY = "ready"
    EXCLUDED = "excluded"
    RESTORED = "restored"
    FAILED = "failed"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True)
class SettingsSnapshot:
    path: Path
    parent: tuple[int, int]
    identity: FileIdentity | None
    sha256: str | None


@dataclass(frozen=True)
class UndoEvidence:
    identity: FileIdentity
    source_directories: tuple[tuple[int, int], ...]
    destination_directories: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class UndoEntry:
    move: HistoricalMove
    status: UndoStatus
    explanation: str
    evidence: UndoEvidence | None = None


@dataclass(frozen=True)
class UndoPlan:
    batch: HistoryBatch
    journal: HistorySnapshot
    settings: SettingsSnapshot
    entries: tuple[UndoEntry, ...]


@dataclass(frozen=True)
class UndoResult:
    operations: tuple[UndoEntry, ...]
    stopped: str | None = None


def _settings() -> SettingsSnapshot:
    path = Path(os.path.abspath(config_path()))
    with directory_fd(path.parent) as parent:
        parent_identity = directory_identity(parent)
        try:
            identity = identity_at(parent, path.name)
        except FileNotFoundError:
            return SettingsSnapshot(path, parent_identity, None, None)
        return SettingsSnapshot(
            path, parent_identity, identity, hash_file(path, identity)
        )


def _check_settings(plan: UndoPlan) -> None:
    if history_path() != plan.journal.path or _settings() != plan.settings:
        raise HistoryError("Configuration changed after preview. Run undo again.")


def _paths_overlap(left: Path, right: Path) -> bool:
    first = tuple(part.casefold() for part in left.parts[1:])
    second = tuple(part.casefold() for part in right.parts[1:])
    length = min(len(first), len(second))
    return first[:length] == second[:length]


def _overlap(left: HistoricalMove, right: HistoricalMove) -> bool:
    return any(
        _paths_overlap(first, second)
        for first in (left.source, left.destination)
        for second in (right.source, right.destination)
    )


def journal_exclusion(
    move: HistoricalMove, batch: HistoryBatch, snapshot: HistorySnapshot, settings: Path
) -> str | None:
    if move.status != "moved":
        return f"Organization outcome is {move.status}. A confirmed move is required."
    if not move.undoable:
        if move.undo_status == "restored":
            return "Already restored."
        return f"Undo attempt is {move.undo_status}. Inspect both paths and history."
    if (
        not move.sha256
        or _paths_overlap(move.source, move.destination)
        or _paths_overlap(move.source, move.destination_root)
        or any(
            _paths_overlap(path, reserved)
            for path in (move.source, move.destination)
            for reserved in (settings, snapshot.path)
        )
    ):
        return "Unsafe or inconsistent recorded paths or digest."
    if any(
        other.operation_id != move.operation_id and _overlap(move, other)
        for other in batch.moves
    ):
        return "Duplicate restore destination or overlapping paths in this batch."
    for other in snapshot.moves:
        if other.operation_id == move.operation_id:
            continue
        if (
            other.status in ("pending", "uncertain")
            or other.undo_status in ("pending", "uncertain")
        ) and _overlap(move, other):
            return f"Paths overlap unresolved operation {other.operation_id}."
        if (
            other.order > move.order
            and other.status == "moved"
            and other.undo_status != "restored"
            and _overlap(move, other)
        ):
            return f"Paths overlap a later confirmed move {other.operation_id}."
    return None


@contextmanager
def _checked_parent(path: Path) -> Iterator[tuple[int, tuple[tuple[int, int], ...]]]:
    """Walk the exact spelling and snapshot every directory, including both roots."""
    with ExitStack() as stack:
        parent = stack.enter_context(directory_fd(Path(path.anchor)))
        identities = [directory_identity(parent)]
        for part in path.parent.parts[1:]:
            if case_matches(parent, part) - {part}:
                raise OSError(f"Case-insensitive parent directory conflict: {part!r}")
            child = os.open(
                part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
            )
            stack.callback(os.close, child)
            parent = child
            identities.append(directory_identity(parent))
        yield parent, tuple(identities)


def _verify_parent(
    path: Path, parent: int, expected: tuple[tuple[int, int], ...]
) -> None:
    with _checked_parent(path) as (current, identities):
        if identities != expected or not os.path.samestat(
            os.fstat(current), os.fstat(parent)
        ):
            raise OSError(f"Directory changed since preview: {str(path.parent)!r}")


def _verify_paths(
    move: HistoricalMove,
    source_parent: int,
    destination_parent: int,
    evidence: UndoEvidence,
    *,
    linked: FileIdentity | None = None,
) -> None:
    _verify_parent(move.source, source_parent, evidence.source_directories)
    _verify_parent(
        move.destination, destination_parent, evidence.destination_directories
    )
    if case_matches(source_parent, move.source.name) != (
        {move.source.name} if linked else set()
    ):
        raise OSError(f"Original path is occupied or ambiguous: {str(move.source)!r}")
    if case_matches(destination_parent, move.destination.name) != {
        move.destination.name
    } or identity_at(destination_parent, move.destination.name) != (
        linked or evidence.identity
    ):
        raise OSError(
            f"Organized path changed or is ambiguous: {str(move.destination)!r}"
        )
    if linked and identity_at(source_parent, move.source.name) != linked:
        raise OSError("Restored path changed before organized name removal.")


@contextmanager
def _verify_move(
    move: HistoricalMove, expected: UndoEvidence | None = None
) -> Iterator[tuple[UndoEvidence, int, int, int]]:
    with ExitStack() as stack:
        source_parent, source_directories = stack.enter_context(
            _checked_parent(move.source)
        )
        destination_parent, destination_directories = stack.enter_context(
            _checked_parent(move.destination)
        )
        identity = identity_at(destination_parent, move.destination.name)
        if not stat.S_ISREG(identity.mode):
            raise OSError("Organized path must be a regular file without symlinks.")
        if (
            identity.device != os.fstat(source_parent).st_dev
            or identity.device != os.fstat(destination_parent).st_dev
        ):
            raise OSError("Cross-filesystem restoration is unavailable.")
        evidence = UndoEvidence(identity, source_directories, destination_directories)
        if expected is not None and expected != evidence:
            raise OSError("Organized file or directories changed after preview.")
        _verify_paths(move, source_parent, destination_parent, evidence)
        descriptor = open_regular_candidate(destination_parent, move.destination.name)
        stack.callback(os.close, descriptor)
        if FileIdentity.from_stat(os.fstat(descriptor)) != identity:
            raise OSError("Organized file changed before hashing.")
        if hash_descriptor(descriptor) != move.sha256:
            raise OSError("Organized file SHA-256 differs from the recorded digest.")
        if FileIdentity.from_stat(os.fstat(descriptor)) != identity:
            raise OSError("Organized file changed during hashing.")
        _verify_paths(move, source_parent, destination_parent, evidence)
        yield evidence, source_parent, destination_parent, descriptor


def build_undo_plan(prefix: str | None = None) -> UndoPlan | None:
    snapshot = read_history(history_path())
    batches = history_batches(snapshot.moves)
    if prefix is not None:
        batch = select_batch(batches, prefix)
    else:
        latest = next(
            (
                item
                for item in reversed(batches)
                if any(
                    move.status == "moved" and move.undo_status != "restored"
                    for move in item.moves
                )
            ),
            None,
        )
        if latest is None:
            return None
        batch = latest
    settings = _settings()
    if settings.parent != snapshot.parent_identity or history_path() != snapshot.path:
        raise HistoryError("Configuration or history directory changed during preview.")
    entries: list[UndoEntry] = []
    for move in batch.moves:
        reason = journal_exclusion(move, batch, snapshot, settings.path)
        if reason is None:
            try:
                if not MOVEMENT_SUPPORTED:
                    raise OSError("Safe restoration is unavailable on this platform.")
                with _verify_move(move) as (evidence, *_):
                    entries.append(
                        UndoEntry(move, UndoStatus.READY, "SHA-256 verified.", evidence)
                    )
                continue
            except OSError as exc:
                reason = str(exc)
        entries.append(UndoEntry(move, UndoStatus.EXCLUDED, reason))
    return UndoPlan(batch, snapshot, settings, tuple(entries))


def _restore(
    plan: UndoPlan,
    entry: UndoEntry,
    batch_id: str,
    journal: Journal,
    cancelled: Callable[[], bool],
) -> tuple[UndoEntry, str | None]:
    move = entry.move
    if entry.evidence is None or move.sha256 is None:
        raise HistoryError("Approved restoration is missing verification evidence.")
    intent = UndoIntent(
        batch_id,
        uuid4().hex,
        move.batch_id,
        move.operation_id,
        move.source,
        move.destination,
        entry.evidence.identity,
        move.sha256,
    )
    recorded = False
    mutation_possible = False
    stopped = None
    try:
        with _verify_move(move, entry.evidence) as (
            evidence,
            source,
            destination,
            file_fd,
        ):
            for fd in (file_fd, source, destination):
                os.fsync(fd)
            if cancelled():
                raise KeyboardInterrupt
            try:
                journal.append_undo(intent, "undo_intended")
            except (OSError, KeyboardInterrupt) as exc:
                detail = str(exc) or "Interrupted while writing undo intent."
                return replace(entry, status=UndoStatus.FAILED, explanation=detail), (
                    "Durable undo intent could not be confirmed."
                )
            recorded = True
            _check_settings(plan)
            journal.verify()
            _verify_paths(move, source, destination, evidence)
            if cancelled():
                raise KeyboardInterrupt
            mutation_possible = True
            try:
                os.link(
                    move.destination.name,
                    move.source.name,
                    src_dir_fd=destination,
                    dst_dir_fd=source,
                    follow_symlinks=False,
                )
            except OSError as exc:
                mutation_possible = exc.errno not in LINK_NO_MUTATION_ERRORS
                raise
            linked = identity_at(source, move.source.name)
            if (
                linked
                != replace(
                    evidence.identity,
                    links=evidence.identity.links + 1,
                    changed_ns=linked.changed_ns,
                )
                or linked != FileIdentity.from_stat(os.fstat(file_fd))
                or hash_descriptor(file_fd) != move.sha256
            ):
                raise OSError("Could not verify the restored hard link.")
            os.fsync(file_fd)
            os.fsync(source)
            _check_settings(plan)
            journal.verify()
            _verify_paths(move, source, destination, evidence, linked=linked)
            if cancelled():
                raise KeyboardInterrupt
            os.unlink(move.destination.name, dir_fd=destination)
            os.fsync(destination)
            _verify_parent(move.source, source, evidence.source_directories)
            _verify_parent(
                move.destination, destination, evidence.destination_directories
            )
            final = FileIdentity.from_stat(os.fstat(file_fd))
            if (
                final != replace(evidence.identity, changed_ns=final.changed_ns)
                or hash_descriptor(file_fd) != move.sha256
                or identity_at(source, move.source.name) != final
                or case_matches(source, move.source.name) != {move.source.name}
                or case_matches(destination, move.destination.name)
            ):
                raise OSError("Restored file changed after organized name removal.")
        status = UndoStatus.RESTORED
        detail = "Restored the exact original name and verified its contents."
    except (OSError, KeyboardInterrupt) as exc:
        status = UndoStatus.UNCERTAIN if mutation_possible else UndoStatus.FAILED
        detail = str(exc) or "Execution interrupted."
        if mutation_possible:
            stopped = "Restoration is uncertain. Inspect both paths and the journal."
        elif isinstance(exc, (HistoryError, KeyboardInterrupt)):
            stopped = detail

    if recorded:
        try:
            journal.append_undo(intent, f"undo_{status.value}", detail)
        except (OSError, KeyboardInterrupt) as exc:
            if mutation_possible:
                status = UndoStatus.UNCERTAIN
            detail = str(exc) or "Interrupted while writing undo outcome."
            stopped = "Durable undo outcome could not be confirmed. Inspect both paths and the journal."
    return replace(entry, status=status, explanation=detail), stopped


def execute_undo(
    plan: UndoPlan, *, cancelled: Callable[[], bool] = lambda: False
) -> UndoResult:
    """Execute only approved Ready entries under an exclusive journal lock."""
    ready = tuple(entry for entry in plan.entries if entry.status is UndoStatus.READY)
    if not ready:
        return UndoResult(())
    operations: list[UndoEntry] = []
    stopped = None
    try:
        if not MOVEMENT_SUPPORTED:
            raise OSError("Safe restoration is unavailable on this platform.")
        _check_settings(plan)
        batch = select_batch(history_batches(plan.journal.moves), plan.batch.batch_id)
        if (
            batch != plan.batch
            or tuple(entry.move for entry in plan.entries) != batch.moves
        ):
            raise HistoryError("Approved undo plan does not match the journal batch.")
        batch_id = uuid4().hex
        with open_journal(plan.journal.path, create=False) as journal:
            if (
                journal.identity != plan.journal.identity
                or journal_parent_identity(journal) != plan.journal.parent_identity
                or journal.moves != plan.journal.moves
            ):
                raise HistoryError(
                    "Operation history changed after preview. Run undo again."
                )
            for entry in ready:
                if cancelled():
                    raise KeyboardInterrupt
                journal.verify()
                _check_settings(plan)
                if reason := journal_exclusion(
                    entry.move, batch, plan.journal, plan.settings.path
                ):
                    raise HistoryError(
                        f"Approved operation is no longer eligible. {reason}"
                    )
                operation, stopped = _restore(plan, entry, batch_id, journal, cancelled)
                operations.append(operation)
                if stopped:
                    break
    except (OSError, KeyboardInterrupt) as exc:
        stopped = str(exc) or "Execution interrupted."
    return UndoResult(tuple(operations), stopped)
