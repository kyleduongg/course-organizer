"""Undo planning, journal compatibility, and CLI safety using synthetic files."""

import errno
import json
import os
from dataclasses import replace
from uuid import uuid4

import pytest
from typer.testing import CliRunner

from course_organizer.cli import app
from course_organizer.config import Config, save_config
from course_organizer.filesystem import directory_fd
from course_organizer.history import (
    HistoryError,
    Journal,
    history_path,
    open_journal,
    read_history,
)
from course_organizer.organizer import (
    MOVEMENT_SUPPORTED,
    OperationStatus,
    build_plan,
    execute_plan,
)
from course_organizer.scanner import scan_directory
from course_organizer.undo import UndoStatus, build_undo_plan, execute_undo

pytestmark = pytest.mark.skipif(
    not MOVEMENT_SUPPORTED, reason="requires descriptor-relative moves"
)
runner = CliRunner()


@pytest.fixture
def workspace(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    config = Config("fall2026", tmp_path / "academic", ["DSC190"])
    save_config(config)
    return inbox, config


@pytest.fixture
def terminal(monkeypatch):
    monkeypatch.setattr("course_organizer.cli._approval_terminal", lambda: True)


def organize(workspace, *numbers, batch_id=None):
    inbox, config = workspace
    for number in numbers:
        (inbox / f"DSC190 lecture {number} (original).pdf").write_bytes(
            f"synthetic lecture {number}\n".encode()
        )
    plan = build_plan(scan_directory(inbox, config), config)
    if batch_id is not None:
        plan = replace(plan, batch_id=batch_id)
    result = execute_plan(plan)
    assert result.counts()[OperationStatus.MOVED] == len(numbers), result
    return plan.batch_id


def records():
    return [json.loads(line) for line in history_path().read_text().splitlines()]


def write_records(events):
    history_path().write_text("".join(json.dumps(event) + "\n" for event in events))


def one(workspace):
    batch = organize(workspace, 1)
    return build_undo_plan(batch).entries[0].move


def attempt_record(move, status="undo_intended"):
    intent = records()[0]
    record = {
        "version": 2,
        "timestamp": intent["timestamp"],
        "operation_id": uuid4().hex,
        "batch_id": uuid4().hex,
        "original_operation_id": move.operation_id,
        "original_batch_id": move.batch_id,
        "source": str(move.source),
        "destination": str(move.destination),
        "identity": intent["identity"],
        "sha256": move.sha256,
        "status": status,
    }
    return record


def test_missing_and_empty_journal(isolated_config, workspace):
    for command in ("history", "undo"):
        result = runner.invoke(app, [command])
        assert result.exit_code == 0 and "No " in result.output
    assert not history_path().exists()
    assert isolated_config.parent.exists()
    path = history_path()
    path.touch(mode=0o600)
    for command in ("history", "undo"):
        result = runner.invoke(app, [command])
        assert result.exit_code == 0 and "No " in result.output
    assert path.read_bytes() == b""


def test_read_commands_never_create_config_directory(isolated_config):
    assert not isolated_config.parent.exists()
    assert runner.invoke(app, ["history"]).exit_code == 0
    assert runner.invoke(app, ["undo", "--dry-run"]).exit_code == 0
    assert not isolated_config.parent.exists()


def test_history_views_prefixes_and_latest_by_event_order(workspace):
    early = organize(workspace, 1, batch_id="ab" + "1" * 30)
    late = organize(workspace, 2, batch_id="ac" + "2" * 30)
    events = records()
    for event in events[-2:]:
        event["timestamp"] = "2000-01-01T00:00:00+00:00"
    write_records(events)

    listing = runner.invoke(app, ["history"])
    assert listing.exit_code == 0
    assert listing.output.index(late) < listing.output.index(early)
    assert "Journal-reported eligibility" in listing.output
    assert "fall2026" in listing.output
    assert "Moved: 1" in listing.output
    assert "Potentially eligible: 1" in listing.output
    detail = runner.invoke(app, ["history", "--batch", "ab"])
    assert (
        detail.exit_code == 0 and early in detail.output and late not in detail.output
    )
    assert "DSC190 lecture 1 (original).pdf" in detail.output
    assert "slides.pdf" in detail.output
    assert "Undo: none" in detail.output
    for command in ("history", "undo"):
        assert "Ambiguous" in runner.invoke(app, [command, "--batch", "a"]).output
        assert (
            "No organization batch matches"
            in runner.invoke(app, [command, "--batch", "f"]).output
        )
    assert build_undo_plan().batch.batch_id == late
    assert build_undo_plan("ab").batch.batch_id == early
    build_undo_plan().entries[0].move.destination.unlink()
    assert build_undo_plan().batch.batch_id == late
    assert build_undo_plan().entries[0].status is UndoStatus.EXCLUDED


@pytest.mark.parametrize("count", [1, 3])
def test_restore_legacy_moves_and_metadata(workspace, count):
    inbox, config = workspace
    before = {}
    for number in range(1, count + 1):
        path = inbox / f"DSC190 lecture {number} (draft).pdf"
        data = f"synthetic lecture data {number}".encode()
        path.write_bytes(data)
        path.chmod(0o640)
        os.utime(path, ns=(1_700_000_000_000_000_000, 1_700_000_001_012_345_678))
        before[path] = (data, path.stat())
    result = execute_plan(build_plan(scan_directory(inbox, config), config))
    assert result.counts()[OperationStatus.MOVED] == count
    legacy = history_path().read_bytes()
    unrelated = config.destination / "keep.pdf"
    unrelated.write_bytes(b"existing academic contents")
    plan = build_undo_plan()
    result = execute_undo(plan)
    assert not result.stopped
    assert [entry.status for entry in result.operations] == [
        UndoStatus.RESTORED
    ] * count
    for entry in plan.entries:
        source, organized = entry.move.source, entry.move.destination
        data, info = before[source]
        assert source.read_bytes() == data
        actual = source.stat()
        for attribute in ("st_ino", "st_mode", "st_uid", "st_gid", "st_mtime_ns"):
            assert getattr(actual, attribute) == getattr(info, attribute)
        assert not organized.exists()
        assert organized.parent.is_dir()
    assert unrelated.read_bytes() == b"existing academic contents"
    assert history_path().read_bytes().startswith(legacy)
    events = records()
    assert [item["version"] for item in events] == [1] * (count * 2) + [2] * (count * 2)
    assert len({item["batch_id"] for item in events[count * 2 :]}) == 1
    assert build_undo_plan() is None
    assert execute_undo(build_undo_plan(plan.batch.batch_id)).operations == ()
    assert execute_undo(plan).stopped
    listing = runner.invoke(app, ["history", "--batch", plan.batch.batch_id])
    assert f"Restored: {count}" in listing.output and "Undo: restored" in listing.output
    assert "No operations" in runner.invoke(app, ["undo"]).output
    assert (
        execute_plan(build_plan(scan_directory(inbox, config), config)).counts()[
            OperationStatus.MOVED
        ]
        == count
    )


def test_earlier_quarter_and_configuration_isolation(workspace, monkeypatch, tmp_path):
    batch = organize(workspace, 1)
    inbox, config = workspace
    save_config(
        Config(
            "winter2027",
            config.destination,
            quarters={
                "fall2026": ["DSC190"],
                "winter2027": ["DSC190"],
            },
        )
    )
    plan = build_undo_plan(batch)
    assert "fall2026" in plan.entries[0].move.destination.parts
    monkeypatch.setenv("COURSE_ORGANIZER_CONFIG", str(tmp_path / "other.json"))
    assert build_undo_plan() is None
    assert execute_undo(plan).stopped
    monkeypatch.setenv("COURSE_ORGANIZER_CONFIG", str(plan.settings.path))
    assert execute_undo(plan).operations[0].status is UndoStatus.RESTORED
    assert json.loads(plan.settings.path.read_text())["active_quarter"] == "winter2027"
    assert len(list(inbox.iterdir())) == 1


def test_undo_manual_classification(workspace, terminal):
    inbox, _ = workspace
    source = inbox / "mystery lecture 8.pdf"
    source.write_bytes(b"synthetic manual content")
    result = runner.invoke(
        app, ["organize", str(inbox), "--interactive"], input="1\ny\n"
    )
    assert result.exit_code == 0 and not source.exists(), result.output
    assert records()[0]["manual_fields"]
    result = runner.invoke(app, ["undo"], input="y\n")
    assert result.exit_code == 0 and "Restored: 1" in result.output
    assert source.read_bytes() == b"synthetic manual content"


def test_versioned_homework_and_solutions(workspace):
    inbox, config = workspace
    base = config.destination / "fall2026/DSC190/Homework/Homework03"
    base.mkdir(parents=True)
    existing = {}
    inputs = {}
    for material in ("homework", "solutions"):
        original = base / f"{material}.pdf"
        existing[original] = f"previous {material}".encode()
        original.write_bytes(existing[original])
        name = "hw3 solutions" if material == "solutions" else "hw3"
        source = inbox / f"DSC190 {name} (draft).pdf"
        inputs[source] = f"new synthetic {material}".encode()
        source.write_bytes(inputs[source])
    organization = build_plan(
        scan_directory(inbox, config, version_homework=True), config
    )
    assert execute_plan(organization).counts()[OperationStatus.MOVED] == 2
    plan = build_undo_plan()
    assert {entry.move.destination.name for entry in plan.entries} == {
        "homework_v2.pdf",
        "solutions_v2.pdf",
    }
    assert all(
        entry.status is UndoStatus.RESTORED for entry in execute_undo(plan).operations
    )
    for path, data in (inputs | existing).items():
        assert path.read_bytes() == data


@pytest.mark.parametrize(
    "change, explanation",
    [
        ("occupied", "occupied"),
        ("casefold", "occupied"),
        ("missing", "No such file"),
        ("modified", "SHA-256"),
        ("source-parent-missing", "No such file"),
        ("source-link", "occupied"),
        ("organized-link", "regular file"),
        ("source-parent-link", "Not a directory"),
        ("organized-parent-link", "Not a directory"),
        ("source-parent-ambiguous", "Case-insensitive parent"),
        ("organized-parent-ambiguous", "Case-insensitive parent"),
    ],
)
def test_verification_excludes_unsafe_paths(workspace, tmp_path, change, explanation):
    move = one(workspace)
    other = tmp_path / "other"
    other.write_bytes(b"synthetic unrelated bytes")
    if change == "occupied":
        move.source.write_bytes(b"do not replace")
    elif change == "casefold":
        move.source.with_name(move.source.name.upper()).write_bytes(
            b"casefold occupant"
        )
    elif change == "missing":
        move.destination.unlink()
    elif change == "modified":
        move.destination.write_bytes(b"changed contents")
    elif change == "source-parent-missing":
        move.source.parent.rmdir()
    elif change == "source-link":
        move.source.symlink_to(other)
    elif change == "organized-link":
        move.destination.unlink()
        move.destination.symlink_to(other)
    else:
        parent = (
            move.source.parent
            if change.startswith("source")
            else move.destination.parent
        )
        if change.endswith("ambiguous"):
            parent.with_name(parent.name.upper()).mkdir()
        else:
            backup = parent.with_name("backup")
            parent.rename(backup)
            parent.symlink_to(backup, target_is_directory=True)
    old = history_path().read_bytes()
    plan = build_undo_plan()
    assert plan.entries[0].status is UndoStatus.EXCLUDED
    assert explanation in plan.entries[0].explanation
    assert execute_undo(plan).operations == ()
    assert history_path().read_bytes() == old
    assert other.read_bytes() == b"synthetic unrelated bytes"


@pytest.mark.parametrize(
    "change",
    [
        "replace-file",
        "replace-parent",
        "occupy",
        "change-config",
        "change-journal",
        "replace-journal",
        "lock",
    ],
)
def test_revalidation_after_preview(workspace, change):
    move = one(workspace)
    plan = build_undo_plan()
    if change == "replace-file":
        data = move.destination.read_bytes()
        move.destination.rename(move.destination.with_suffix(".backup"))
        move.destination.write_bytes(data)
    elif change == "replace-parent":
        move.source.parent.rename(move.source.parent.with_name("saved"))
        move.source.parent.mkdir()
    elif change == "occupy":
        move.source.write_bytes(b"late occupant")
    elif change == "change-config":
        save_config(Config("fall2026", workspace[1].destination, ["DSC190", "COGS109"]))
    elif change == "change-journal":
        events = records()
        write_records([*events, attempt_record(move)])
    elif change == "replace-journal":
        path = history_path()
        path.rename(path.with_suffix(".backup"))
        path.touch(mode=0o600)
        path.write_bytes(path.with_suffix(".backup").read_bytes())
    old = history_path().read_bytes()
    if change == "lock":
        with open_journal(history_path()):
            assert runner.invoke(app, ["history"]).exit_code == 1
            result = execute_undo(plan)
    else:
        result = execute_undo(plan)
    assert result.stopped or result.operations[0].status is UndoStatus.FAILED
    assert history_path().read_bytes() == old
    assert move.destination.read_bytes() == b"synthetic lecture 1\n"
    if change == "occupy":
        assert move.source.read_bytes() == b"late occupant"
    else:
        assert not move.source.exists()


def test_organized_file_changes_during_hashing(workspace, monkeypatch):
    move = one(workspace)
    read = os.read

    def mutate(fd, size):
        data = read(fd, size)
        if data and os.fstat(fd).st_ino == move.destination.stat().st_ino:
            move.destination.write_bytes(b"changed while reading")
        return data

    monkeypatch.setattr(os, "read", mutate)
    assert "during hashing" in build_undo_plan().entries[0].explanation
    assert not move.source.exists()


def test_cross_filesystem_refused_at_preview(workspace, monkeypatch):
    move = one(workspace)
    fstat = os.fstat
    inode = move.source.parent.stat().st_ino

    def fake_device(fd):
        result = fstat(fd)
        if result.st_ino == inode:
            values = list(result)
            values[2] += 1
            return os.stat_result(values)
        return result

    monkeypatch.setattr(os, "fstat", fake_device)
    assert "Cross-filesystem" in build_undo_plan().entries[0].explanation


@pytest.mark.parametrize(
    "kind", ["duplicate", "overlap", "other-batch-pending", "other-batch-uncertain"]
)
def test_path_overlap(workspace, kind):
    organize(workspace, 1, 2)
    events = records()
    if kind == "duplicate":
        events[2]["source"] = (
            events[0]["source"]
            .upper()
            .replace(str(workspace[0]).upper(), str(workspace[0]))
        )
    elif kind == "overlap":
        events[2]["source_directory"] = events[0]["destination_root"]
        events[2]["source"] = events[0]["destination"]
    else:
        events[2]["batch_id"] = events[3]["batch_id"] = "f" * 32
        events[2]["source"] = events[0]["source"]
        if kind.endswith("pending"):
            events.pop()
        else:
            events[3]["status"] = "uncertain"
    write_records(events)
    plan = build_undo_plan()
    assert plan.entries[0].status is UndoStatus.EXCLUDED
    assert "overlap" in plan.entries[0].explanation.lower()


@pytest.mark.parametrize("status", ["failed", "uncertain", "pending"])
def test_unconfirmed_organization_outcomes(workspace, status):
    move = one(workspace)
    events = records()
    if status == "pending":
        events.pop()
    else:
        events[-1]["status"] = status
    write_records(events)
    assert build_undo_plan() is None
    plan = build_undo_plan(move.batch_id)
    assert plan.entries[0].status is UndoStatus.EXCLUDED
    result = runner.invoke(app, ["history", "--batch", move.batch_id])
    assert f"Operation {move.operation_id}: {status}" in result.output


@pytest.mark.parametrize("status", ["pending", "uncertain"])
def test_unresolved_undo_blocks_latest_and_overlapping_operations(workspace, status):
    early = organize(workspace, 2)
    move = one(workspace)
    events = records()
    events[0]["source"] = str(move.source)
    intent = attempt_record(move)
    events.append(intent)
    if status == "uncertain":
        events.append(
            {**intent, "status": "undo_uncertain", "explanation": "synthetic fault"}
        )
    write_records(events)
    plan = build_undo_plan()
    assert plan.batch.batch_id == move.batch_id
    assert plan.entries[0].status is UndoStatus.EXCLUDED
    assert status in plan.entries[0].explanation
    assert "overlap unresolved" in build_undo_plan(early).entries[0].explanation


@pytest.mark.parametrize(
    "fault",
    [
        "reference",
        "original-batch",
        "path",
        "digest",
        "outcome-first",
        "duplicate-id",
        "mismatched-outcome",
        "twice",
        "retry-uncertain",
    ],
)
def test_invalid_undo_records_are_rejected(workspace, fault):
    move = one(workspace)
    events = records()
    intent = attempt_record(move)
    outcome = {**intent, "status": "undo_restored", "explanation": "synthetic outcome"}
    if fault == "reference":
        intent["original_operation_id"] = "f" * 32
    elif fault == "original-batch":
        intent["original_batch_id"] = "f" * 32
    elif fault == "path":
        intent["source"] = "/synthetic-outside"
    elif fault == "digest":
        intent["sha256"] = "0" * 64
    elif fault == "outcome-first":
        intent = outcome
    elif fault == "duplicate-id":
        intent["operation_id"] = move.operation_id
    elif fault == "mismatched-outcome":
        outcome["operation_id"] = "f" * 32
    elif fault == "retry-uncertain":
        outcome["status"] = "undo_uncertain"
    events.extend((intent, outcome))
    if fault in ("twice", "retry-uncertain"):
        events.append(attempt_record(move))
    write_records(events)
    with pytest.raises(HistoryError, match="Malformed"):
        build_undo_plan()


@pytest.mark.parametrize(
    "kind", ["malformed", "unsupported", "symlink", "public", "hardlink"]
)
def test_bad_journal_is_rejected_in_read_commands(workspace, kind):
    one(workspace)
    path = history_path()
    if kind == "malformed":
        path.write_bytes(b"torn event")
    elif kind == "unsupported":
        events = records()
        events[0]["version"] = 100
        write_records(events)
    elif kind == "public":
        path.chmod(0o644)
    else:
        backup = path.with_suffix(".bak")
        path.rename(backup)
        if kind == "symlink":
            path.symlink_to(backup)
        else:
            path.hardlink_to(backup)
    for args in (["history"], ["undo", "--dry-run"]):
        result = runner.invoke(app, args)
        assert result.exit_code == 1 and "Error:" in result.output


@pytest.mark.parametrize(
    "answer", ["n\n", "\n", "", "interrupt", "dry-run", "redirected"]
)
def test_cli_approval_and_dry_run(workspace, monkeypatch, answer):
    move = one(workspace)
    if answer != "redirected":
        monkeypatch.setattr("course_organizer.cli._approval_terminal", lambda: True)
    if answer == "interrupt":

        def interrupt(*args, **kwargs):
            raise KeyboardInterrupt

        monkeypatch.setattr("typer.confirm", interrupt)
    before = history_path().read_bytes()
    args = ["undo", "--batch", move.batch_id]
    if answer == "dry-run":
        args.append("--dry-run")
    result = runner.invoke(app, args, input="y\n" if answer == "redirected" else answer)
    assert (
        repr(str(move.destination)) + " -> " + repr(str(move.source))
    ) in result.output
    if answer == "dry-run":
        assert "Restore these" not in result.output and "Dry run" in result.output
    else:
        assert "Undo cancelled" in result.output
    assert result.exit_code == (1 if answer == "redirected" else 0)
    assert history_path().read_bytes() == before
    assert not move.source.exists()
    assert move.destination.read_bytes() == b"synthetic lecture 1\n"


def test_partial_batch_undo(workspace, terminal):
    batch = organize(workspace, 1, 2)
    first, second = build_undo_plan().batch.moves
    first.source.write_bytes(b"keep this original occupant")
    result = runner.invoke(app, ["undo"], input="y\n")
    assert result.exit_code == 0 and "Partial undo" in result.output
    assert "1 Ready | 1 excluded" in result.output
    assert first.source.read_bytes() == b"keep this original occupant"
    assert first.destination.exists() and second.source.exists()
    assert not second.destination.exists()
    retry = runner.invoke(app, ["undo", "--batch", batch], input="y\n")
    assert "Already restored" in retry.output and "Restore these" not in retry.output


@pytest.mark.parametrize("stage", ["intent", "outcome", "unlink"])
def test_journal_or_filesystem_failure_stops_remaining_entries(
    workspace, monkeypatch, stage
):
    organize(workspace, 1, 2)
    plan = build_undo_plan()
    first, second = plan.batch.moves
    before = history_path().read_bytes()
    append = Journal.append_undo

    def fail_append(self, intent, status, explanation=None):
        if (stage, status) in (
            ("intent", "undo_intended"),
            ("outcome", "undo_restored"),
        ):
            raise OSError(errno.EIO, "synthetic journal fault")
        append(self, intent, status, explanation)

    def fail_unlink(*args, **kwargs):
        raise OSError(errno.EIO, "synthetic unlink fault")

    with monkeypatch.context() as scoped:
        scoped.setattr(Journal, "append_undo", fail_append)
        if stage == "unlink":
            scoped.setattr(os, "unlink", fail_unlink)
        result = execute_undo(plan)
    assert result.stopped
    assert len(result.operations) == 1
    assert not second.source.exists() and second.destination.exists()
    assert history_path().read_bytes().startswith(before)
    if stage == "intent":
        assert result.operations[0].status is UndoStatus.FAILED
        assert not first.source.exists() and first.destination.exists()
        assert history_path().read_bytes() == before
    else:
        assert result.operations[0].status is UndoStatus.UNCERTAIN
        assert first.source.read_bytes() == b"synthetic lecture 1\n"
        assert first.destination.exists() == (stage == "unlink")
        assert build_undo_plan().entries[0].status is UndoStatus.EXCLUDED
        assert records()[-1]["status"] == (
            "undo_uncertain" if stage == "unlink" else "undo_intended"
        )


def test_atomic_no_overwrite_and_safe_retry_after_confirmed_failure(
    workspace, monkeypatch
):
    move = one(workspace)
    link = os.link

    def occupy_then_link(src, dst, **kwargs):
        # Introduce the occupant after the last path check, immediately before link.
        fd = os.open(
            dst,
            os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            0o600,
            dir_fd=kwargs["dst_dir_fd"],
        )
        with os.fdopen(fd, "wb") as stream:
            stream.write(b"last moment occupant")
        link(src, dst, **kwargs)

    plan = build_undo_plan()
    with monkeypatch.context() as scoped:
        scoped.setattr(os, "link", occupy_then_link)
        result = execute_undo(plan)
    assert result.operations[0].status is UndoStatus.FAILED
    assert read_history(history_path()).moves[0].undo_status == "failed"
    assert move.source.read_bytes() == b"last moment occupant"
    assert move.destination.read_bytes() == b"synthetic lecture 1\n"
    move.source.rename(move.source.with_suffix(".backup"))
    result = execute_undo(build_undo_plan())
    assert result.operations[0].status is UndoStatus.RESTORED
    assert move.source.with_suffix(".backup").read_bytes() == b"last moment occupant"


def test_fsync_failure_after_link_preserves_both_names(workspace, monkeypatch):
    move = one(workspace)
    plan = build_undo_plan()
    fsync = os.fsync
    with directory_fd(move.source.parent) as parent:
        parent_inode = os.fstat(parent).st_ino

    def fail_after_link(fd):
        if move.source.exists() and os.fstat(fd).st_ino == parent_inode:
            raise OSError(errno.EIO, "synthetic directory sync fault")
        fsync(fd)

    monkeypatch.setattr(os, "fsync", fail_after_link)
    result = execute_undo(plan)
    assert result.operations[0].status is UndoStatus.UNCERTAIN
    assert move.source.read_bytes() == move.destination.read_bytes()


def test_cli_revalidates_occupancy_after_approval(workspace, terminal, monkeypatch):
    move = one(workspace)
    journal = history_path().read_bytes()

    def approve(*args, **kwargs):
        move.source.write_bytes(b"created during approval")
        return True

    monkeypatch.setattr("typer.confirm", approve)
    result = runner.invoke(app, ["undo"])
    assert result.exit_code == 1
    assert "1 Ready" in result.output and "Failed: 1" in result.output
    assert move.source.read_bytes() == b"created during approval"
    assert move.destination.read_bytes() == b"synthetic lecture 1\n"
    assert history_path().read_bytes() == journal


def test_torn_undo_outcome_stops_batch_and_refuses_future_movement(
    workspace, monkeypatch
):
    organize(workspace, 1, 2)
    plan = build_undo_plan()
    first, second = plan.batch.moves
    legacy = history_path().read_bytes()
    write = os.write

    def tear_outcome(fd, data):
        if b'"status": "undo_restored"' in data:
            return write(fd, data[:19])
        return write(fd, data)

    with monkeypatch.context() as scoped:
        scoped.setattr(os, "write", tear_outcome)
        result = execute_undo(plan)
    assert result.stopped
    assert [operation.status for operation in result.operations] == [
        UndoStatus.UNCERTAIN
    ]
    assert history_path().read_bytes().startswith(legacy)
    assert first.source.read_bytes() == b"synthetic lecture 1\n"
    assert not first.destination.exists()
    assert second.destination.exists() and not second.source.exists()
    assert runner.invoke(app, ["history"]).exit_code == 1
    assert runner.invoke(app, ["undo", "--dry-run"]).exit_code == 1


@pytest.mark.parametrize("field", ["source", "destination"])
def test_journal_rejects_paths_outside_recorded_scope(workspace, tmp_path, field):
    move = one(workspace)
    unrelated = tmp_path / "outside.pdf"
    unrelated.write_bytes(b"synthetic outside file")
    events = records()
    events[0][field] = str(unrelated)
    write_records(events)
    with pytest.raises(HistoryError, match="Malformed"):
        build_undo_plan()
    assert unrelated.read_bytes() == b"synthetic outside file"
    assert move.destination.exists() and not move.source.exists()
