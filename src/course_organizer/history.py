"""Append-only, synchronized operation journal for approved moves."""

import json
import os
import re
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from course_organizer.classifier import ClassificationResult, MaterialType
from course_organizer.config import config_path, validate_quarter
from course_organizer.file_classifier import DetectionSource
from course_organizer.filesystem import FileIdentity, directory_fd, directory_identity


class HistoryError(OSError):
    """The journal could not be safely read or updated."""


def history_path() -> Path:
    settings = Path(os.path.abspath(config_path()))
    return settings.with_name(f".{settings.name}.operations.jsonl")


@dataclass(frozen=True)
class MoveIntent:
    batch_id: str
    operation_id: str
    quarter: str
    source_directory: Path
    destination_root: Path
    source: Path
    destination: Path
    classification: ClassificationResult
    original_classification: ClassificationResult
    detection_source: DetectionSource | None
    manual_fields: tuple[str, ...]
    identity: FileIdentity
    sha256: str | None


@dataclass(frozen=True)
class UndoIntent:
    batch_id: str
    operation_id: str
    original_batch_id: str
    original_operation_id: str
    source: Path
    destination: Path
    identity: FileIdentity
    sha256: str


@dataclass(frozen=True)
class HistoricalMove:
    batch_id: str
    operation_id: str
    timestamp: str
    quarter: str
    source_directory: Path
    destination_root: Path
    source: Path
    destination: Path
    sha256: str | None
    order: int
    status: str = "pending"
    explanation: str = ""
    undo_status: str = "none"
    undo_explanation: str = ""

    @property
    def undoable(self) -> bool:
        return self.status == "moved" and self.undo_status in ("none", "failed")


@dataclass(frozen=True)
class HistoryBatch:
    batch_id: str
    moves: tuple[HistoricalMove, ...]

    @property
    def first(self) -> HistoricalMove:
        return self.moves[0]


def history_batches(moves: tuple[HistoricalMove, ...]) -> tuple[HistoryBatch, ...]:
    grouped: dict[str, list[HistoricalMove]] = {}
    for move in moves:
        grouped.setdefault(move.batch_id, []).append(move)
    return tuple(
        HistoryBatch(key, tuple(items))
        for key, items in sorted(
            grouped.items(), key=lambda pair: max(move.order for move in pair[1])
        )
    )


def select_batch(batches: tuple[HistoryBatch, ...], prefix: str) -> HistoryBatch:
    if not re.fullmatch(r"[a-f0-9]{1,32}", prefix):
        raise HistoryError("Invalid batch ID or prefix.")
    matches = [batch for batch in batches if batch.batch_id.startswith(prefix)]
    if not matches:
        raise HistoryError(f"No organization batch matches {prefix!r}.")
    if len(matches) != 1:
        raise HistoryError(f"Ambiguous organization batch prefix {prefix!r}.")
    return matches[0]


def _valid_identity(identity: object) -> bool:
    return (
        isinstance(identity, dict)
        and identity.keys() == {field.name for field in fields(FileIdentity)}
        and all(type(value) is int for value in identity.values())
        and stat.S_ISREG(identity["mode"])
    )


def _validate_undo(
    record: dict[str, Any],
    common: set[str],
    moves: dict[str, HistoricalMove],
    pending: dict[str, UndoIntent],
    undo_batches: dict[str, tuple[str, str]],
    organization_batches: set[str],
    seen: set[str],
) -> None:
    status = record["status"]
    operation_id = record["operation_id"]
    if status not in (
        "undo_intended",
        "undo_restored",
        "undo_failed",
        "undo_uncertain",
    ):
        raise ValueError
    keys = common | {field.name for field in fields(UndoIntent)}
    if record.keys() != (keys if status == "undo_intended" else keys | {"explanation"}):
        raise ValueError
    original = moves[record["original_operation_id"]]
    batch_id = record["batch_id"]
    previous = undo_batches.get(batch_id)
    if batch_id in organization_batches or (
        previous is not None and previous[0] != original.batch_id
    ):
        raise ValueError
    if (
        original.status != "moved"
        or record["original_batch_id"] != original.batch_id
        or record["source"] != str(original.source)
        or record["destination"] != str(original.destination)
        or record["sha256"] != original.sha256
        or not _valid_identity(record["identity"])
    ):
        raise ValueError
    intent = UndoIntent(
        record["batch_id"],
        operation_id,
        original.batch_id,
        original.operation_id,
        original.source,
        original.destination,
        FileIdentity(**record["identity"]),
        record["sha256"],
    )
    if status == "undo_intended":
        if (
            operation_id in seen
            or not original.undoable
            or (
                previous is not None
                and previous[1] in ("undo_intended", "undo_uncertain")
            )
        ):
            raise ValueError
        seen.add(operation_id)
        pending[operation_id] = intent
        moves[original.operation_id] = replace(
            original, undo_status="pending", undo_explanation=""
        )
    else:
        if pending.pop(operation_id, None) != intent or not isinstance(
            record["explanation"], str
        ):
            raise ValueError
        moves[original.operation_id] = replace(
            original,
            undo_status=status.removeprefix("undo_"),
            undo_explanation=record["explanation"],
        )
    undo_batches[batch_id] = (original.batch_id, status)


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    record: dict[str, object] = {}
    for key, value in pairs:
        if key in record:
            raise ValueError("Duplicate journal field.")
        record[key] = value
    return record


_LEGACY_CLASSIFICATION_KEYS = frozenset(
    {
        "original_filename",
        "course_code",
        "material_type",
        "material_number",
        "extension",
        "complete",
        "explanation",
    }
)
_CLASSIFICATION_KEYS = _LEGACY_CLASSIFICATION_KEYS | {"lecture_part"}


def _validate_classification(value: object) -> bool:
    # Version 1 intents were written both before and after lecture part support.
    return (
        isinstance(value, dict)
        and value.keys() in (_LEGACY_CLASSIFICATION_KEYS, _CLASSIFICATION_KEYS)
        and isinstance(value["original_filename"], str)
        and isinstance(value["extension"], str)
        and value["material_type"] in tuple(MaterialType)
        and type(value["complete"]) is bool
        and (value["course_code"] is None or isinstance(value["course_code"], str))
        and (value["explanation"] is None or isinstance(value["explanation"], str))
        and (value["material_number"] is None or type(value["material_number"]) is int)
        and (value.get("lecture_part") is None or type(value["lecture_part"]) is int)
    )


def _validate_history(descriptor: int) -> tuple[HistoricalMove, ...]:
    moves: dict[str, HistoricalMove] = {}
    undo_pending: dict[str, UndoIntent] = {}
    os.lseek(descriptor, 0, os.SEEK_SET)
    undo_batches: dict[str, tuple[str, str]] = {}
    organization_batches: set[str] = set()
    seen: set[str] = set()
    with os.fdopen(os.dup(descriptor), encoding="utf-8", newline="") as stream:
        for number, line in enumerate(stream, 1):
            try:
                record = json.loads(line, object_pairs_hook=_unique_keys)
                if not line.endswith("\n") or not isinstance(record, dict):
                    raise ValueError
                operation_id = record["operation_id"]
                batch_id = record["batch_id"]
                for identifier in (operation_id, batch_id):
                    if not isinstance(identifier, str) or not re.fullmatch(
                        r"[a-f0-9]{32}", identifier
                    ):
                        raise ValueError
                timestamp_text = record["timestamp"]
                if isinstance(timestamp_text, str) and timestamp_text.endswith("Z"):
                    timestamp_text = timestamp_text[:-1] + "+00:00"
                timestamp = datetime.fromisoformat(timestamp_text)
                if (
                    timestamp.tzinfo != timezone.utc
                    or type(record["version"]) is not int
                ):
                    raise ValueError
                common = {"operation_id", "batch_id", "timestamp", "version", "status"}
                if record["version"] == 2:
                    _validate_undo(
                        record,
                        common,
                        moves,
                        undo_pending,
                        undo_batches,
                        organization_batches,
                        seen,
                    )
                    continue
                if record["version"] != 1 or batch_id in undo_batches:
                    raise ValueError
                status = record["status"]
                if status == "intended":
                    if record.keys() != common | {
                        field.name for field in fields(MoveIntent)
                    }:
                        raise ValueError
                    if operation_id in seen or (
                        record["sha256"] is not None
                        and not re.fullmatch(r"[a-f0-9]{64}", record["sha256"])
                    ):
                        raise ValueError
                    validate_quarter(record["quarter"])
                    for key, root_key in (
                        ("source", "source_directory"),
                        ("destination", "destination_root"),
                    ):
                        path, root = Path(record[key]), Path(record[root_key])
                        os.fsencode(path)
                        os.fsencode(root)
                        if (
                            not root.is_absolute()
                            or "\0" in record[key]
                            or "\0" in record[root_key]
                            or ".." in root.parts
                            or not path.is_relative_to(root)
                            or ".." in path.parts
                            or path == root
                        ):
                            raise ValueError
                    if not _valid_identity(record["identity"]):
                        raise ValueError
                    if (
                        not _validate_classification(record["classification"])
                        or not _validate_classification(
                            record["original_classification"]
                        )
                        or record["detection_source"] not in (None, *DetectionSource)
                        or not isinstance(record["manual_fields"], list)
                        or any(
                            field
                            not in (
                                "course",
                                "material type",
                                "material number",
                                "lecture part",
                            )
                            for field in record["manual_fields"]
                        )
                    ):
                        raise ValueError
                    seen.add(operation_id)
                    organization_batches.add(batch_id)
                    moves[operation_id] = HistoricalMove(
                        batch_id,
                        operation_id,
                        timestamp.isoformat(),
                        record["quarter"],
                        Path(record["source_directory"]),
                        Path(record["destination_root"]),
                        Path(record["source"]),
                        Path(record["destination"]),
                        record["sha256"],
                        number,
                    )
                    continue
                intended = moves[operation_id]
                if (
                    status not in ("moved", "failed", "uncertain")
                    or record.keys() != common | {"explanation"}
                    or not isinstance(record["explanation"], str)
                    or intended.status != "pending"
                    or intended.batch_id != batch_id
                    or (status in ("moved", "uncertain") and intended.sha256 is None)
                ):
                    raise ValueError
                moves[operation_id] = replace(
                    intended,
                    status=status,
                    explanation=record["explanation"],
                    order=number,
                )
            except (ValueError, TypeError, KeyError, RecursionError) as exc:
                raise HistoryError(
                    f"Malformed or unsupported operation history at line {number}."
                ) from exc

    return tuple(moves.values())


class Journal:
    def __init__(self, path: Path, parent: int, descriptor: int) -> None:
        self.path = path
        self.parent = parent
        self.descriptor = descriptor
        self.moves: tuple[HistoricalMove, ...] = ()
        self.identity = FileIdentity.from_stat(os.fstat(descriptor))

    def verify(self) -> None:
        _verify_journal_directory(self.parent)
        with directory_fd(self.path.parent) as current_parent:
            if not os.path.samestat(os.fstat(current_parent), os.fstat(self.parent)):
                raise HistoryError("Operation history directory changed.")
        current = os.stat(self.path.name, dir_fd=self.parent, follow_symlinks=False)
        if (
            not stat.S_ISREG(current.st_mode)
            or current.st_nlink != 1
            or current.st_uid != os.geteuid()
            or current.st_mode & 0o077
        ):
            raise HistoryError(
                "Operation history must be a private, singly linked regular file."
            )
        if FileIdentity.from_stat(current) != self.identity:
            raise HistoryError("Operation history changed while open.")

    def _append(self, record: dict[str, object], *, version: int = 1) -> None:
        try:
            self.verify()
            record.update(
                version=version, timestamp=datetime.now(timezone.utc).isoformat()
            )
            data = (json.dumps(record, ensure_ascii=True) + "\n").encode("utf-8")
            if os.write(self.descriptor, data) != len(data):
                raise HistoryError("Incomplete journal write.")
            os.fsync(self.descriptor)
            current = FileIdentity.from_stat(os.fstat(self.descriptor))
            if current.size != self.identity.size + len(data):
                raise HistoryError("Operation history changed during append.")
            self.identity = current
            self.verify()
        except OSError as exc:
            raise HistoryError(
                f"Cannot durably write operation history: {exc}"
            ) from exc

    def intend(self, intent: MoveIntent) -> None:
        record = asdict(intent)
        for key in ("source_directory", "destination_root", "source", "destination"):
            record[key] = str(record[key])
        self._append({**record, "status": "intended"})

    def finish(self, intent: MoveIntent, status: str, explanation: str) -> None:
        self._append(
            {
                "operation_id": intent.operation_id,
                "batch_id": intent.batch_id,
                "status": status,
                "explanation": explanation,
            }
        )

    def append_undo(
        self, intent: UndoIntent, status: str, explanation: str | None = None
    ) -> None:
        record = asdict(intent)
        record.update(
            source=str(intent.source),
            destination=str(intent.destination),
            status=status,
        )
        if explanation is not None:
            record["explanation"] = explanation
        self._append(record, version=2)

    def read(self) -> tuple[HistoricalMove, ...]:
        self.verify()
        try:
            moves = _validate_history(self.descriptor)
        except UnicodeError as exc:
            raise HistoryError("Operation history is not valid UTF-8.") from exc
        self.verify()
        return moves


def _verify_journal_directory(parent: int) -> None:
    info = os.fstat(parent)
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise HistoryError(
            "Operation history requires a user-owned directory without group or public write access."
        )


@contextmanager
def open_journal(
    path: Path, *, readonly: bool = False, create: bool = True
) -> Iterator[Journal]:
    """Lock and validate the existing journal before yielding a writer."""
    try:
        import fcntl
    except ImportError as exc:
        raise HistoryError("Safe operation history locking is unavailable.") from exc

    with directory_fd(path.parent) as parent:
        _verify_journal_directory(parent)
        # Reject existing special files before opening; verify the opened object again.
        try:
            candidate = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            if readonly or not create:
                raise
            flags = os.O_CREAT | os.O_EXCL
        else:
            if not stat.S_ISREG(candidate.st_mode):
                raise HistoryError("Operation history is not a regular file.")
            flags = 0
        descriptor = os.open(
            path.name,
            (os.O_RDONLY if readonly else os.O_RDWR | os.O_APPEND)
            | os.O_NOFOLLOW
            | os.O_NONBLOCK
            | flags,
            0o600,
            dir_fd=parent,
        )
        try:
            journal = Journal(path, parent, descriptor)
            lock = fcntl.LOCK_SH if readonly else fcntl.LOCK_EX
            try:
                fcntl.flock(descriptor, lock | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise HistoryError(
                    "Operation history is locked by another command."
                ) from exc
            try:
                journal.moves = journal.read()
            except FileNotFoundError as exc:
                raise HistoryError(
                    "Operation history disappeared during inspection."
                ) from exc
            if not readonly:
                os.fsync(descriptor)
                os.fsync(parent)
                # Sync directory entries before relying on a newly created journal.
                for ancestor in path.parent.parents:
                    with directory_fd(ancestor) as ancestor_fd:
                        os.fsync(ancestor_fd)
                journal.verify()
            yield journal
        finally:
            os.close(descriptor)


@dataclass(frozen=True)
class HistorySnapshot:
    path: Path
    identity: FileIdentity | None
    parent_identity: tuple[int, int] | None
    moves: tuple[HistoricalMove, ...] = ()


def journal_parent_identity(journal: Journal) -> tuple[int, int]:
    return directory_identity(journal.parent)


def read_history(path: Path) -> HistorySnapshot:
    with ExitStack() as stack:
        try:
            journal = stack.enter_context(
                open_journal(path, readonly=True, create=False)
            )
        except FileNotFoundError:
            return HistorySnapshot(path, None, None)
        return HistorySnapshot(
            path, journal.identity, journal_parent_identity(journal), journal.moves
        )
