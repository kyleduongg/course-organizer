"""Append-only, synchronized operation journal for approved moves."""

import json
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
from pathlib import Path

from course_organizer.classifier import ClassificationResult, MaterialType
from course_organizer.config import config_path, validate_quarter
from course_organizer.file_classifier import DetectionSource
from course_organizer.filesystem import FileIdentity, directory_fd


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


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    record: dict[str, object] = {}
    for key, value in pairs:
        if key in record:
            raise ValueError("Duplicate journal field.")
        record[key] = value
    return record


def _validate_classification(value: object) -> bool:
    return (
        isinstance(value, dict)
        and value.keys() == {field.name for field in fields(ClassificationResult)}
        and isinstance(value["original_filename"], str)
        and isinstance(value["extension"], str)
        and value["material_type"] in tuple(MaterialType)
        and type(value["complete"]) is bool
        and (value["course_code"] is None or isinstance(value["course_code"], str))
        and (value["explanation"] is None or isinstance(value["explanation"], str))
        and (value["material_number"] is None or type(value["material_number"]) is int)
    )


def _validate_history(descriptor: int) -> None:
    pending: dict[str, tuple[str, bool]] = {}
    seen: set[str] = set()
    with os.fdopen(os.dup(descriptor), encoding="utf-8") as stream:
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
                timestamp = datetime.fromisoformat(record["timestamp"])
                if timestamp.tzinfo != UTC or type(record["version"]) is not int:
                    raise ValueError
                if record["version"] != 1:
                    raise ValueError
                common = {"operation_id", "batch_id", "timestamp", "version", "status"}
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
                        if (
                            not root.is_absolute()
                            or ".." in root.parts
                            or not path.is_relative_to(root)
                            or ".." in path.parts
                            or path == root
                        ):
                            raise ValueError
                    identity = record["identity"]
                    if (
                        not isinstance(identity, dict)
                        or identity.keys()
                        != {field.name for field in fields(FileIdentity)}
                        or any(type(value) is not int for value in identity.values())
                        or not stat.S_ISREG(identity["mode"])
                    ):
                        raise ValueError
                    if (
                        not _validate_classification(record["classification"])
                        or not _validate_classification(
                            record["original_classification"]
                        )
                        or record["detection_source"] not in (None, *DetectionSource)
                        or not isinstance(record["manual_fields"], list)
                        or any(
                            field not in ("course", "material type", "material number")
                            for field in record["manual_fields"]
                        )
                    ):
                        raise ValueError
                    seen.add(operation_id)
                    pending[operation_id] = (batch_id, record["sha256"] is not None)
                    continue
                intended = pending.pop(operation_id, None)
                if (
                    status not in ("moved", "failed", "uncertain")
                    or record.keys() != common | {"explanation"}
                    or not isinstance(record["explanation"], str)
                    or intended is None
                    or intended[0] != batch_id
                    or (status in ("moved", "uncertain") and not intended[1])
                ):
                    raise ValueError
            except (ValueError, TypeError, KeyError) as exc:
                raise HistoryError(
                    f"Malformed operation history at line {number}."
                ) from exc


class Journal:
    def __init__(self, path: Path, parent: int, descriptor: int) -> None:
        self.path = path
        self.parent = parent
        self.descriptor = descriptor
        self.identity = FileIdentity.from_stat(os.fstat(descriptor))

    def verify(self) -> None:
        with directory_fd(self.path.parent) as current_parent:
            if not os.path.samestat(os.fstat(current_parent), os.fstat(self.parent)):
                raise HistoryError("Operation history directory changed.")
        current = os.stat(self.path.name, dir_fd=self.parent, follow_symlinks=False)
        if (
            FileIdentity.from_stat(current) != self.identity
            or not stat.S_ISREG(current.st_mode)
            or current.st_nlink != 1
            or current.st_uid != os.geteuid()
            or current.st_mode & 0o077
        ):
            raise HistoryError(
                "Operation history must be a private, singly linked regular file."
            )

    def _append(self, record: dict[str, object]) -> None:
        try:
            self.verify()
            record.update(version=1, timestamp=datetime.now(UTC).isoformat())
            data = (json.dumps(record, ensure_ascii=True) + "\n").encode("utf-8")
            if os.write(self.descriptor, data) != len(data):
                raise HistoryError("Incomplete journal write.")
            os.fsync(self.descriptor)
            self.identity = FileIdentity.from_stat(os.fstat(self.descriptor))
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


@contextmanager
def open_journal(path: Path) -> Iterator[Journal]:
    """Lock and validate the existing journal before yielding a writer."""
    try:
        import fcntl
    except ImportError as exc:
        raise HistoryError("Safe operation history locking is unavailable.") from exc

    with directory_fd(path.parent) as parent:
        info = os.fstat(parent)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise HistoryError(
                "Operation history requires a user-owned directory without group or public write access."
            )
        # Reject existing special files before opening; verify the opened object again.
        try:
            candidate = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            flags = os.O_CREAT | os.O_EXCL
        else:
            if not stat.S_ISREG(candidate.st_mode):
                raise HistoryError("Operation history is not a regular file.")
            flags = 0
        descriptor = os.open(
            path.name,
            os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK | flags,
            0o600,
            dir_fd=parent,
        )
        try:
            journal = Journal(path, parent, descriptor)
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            journal.verify()
            try:
                _validate_history(descriptor)
            except UnicodeError as exc:
                raise HistoryError("Operation history is not valid UTF-8.") from exc
            os.fsync(descriptor)
            os.fsync(parent)
            # The configuration directory may have been created just before
            # this command. Sync its ancestor entries before relying on it.
            for ancestor in path.parent.parents:
                with directory_fd(ancestor) as ancestor_fd:
                    os.fsync(ancestor_fd)
            journal.verify()
            yield journal
        finally:
            os.close(descriptor)
