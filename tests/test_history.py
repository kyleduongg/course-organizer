"""Operation journal validation and durability using isolated temp files."""

import errno
import hashlib
import json
from pathlib import Path

import pytest

from course_organizer import organizer
from course_organizer.config import Config, save_config
from course_organizer.history import Journal, history_path, open_journal
from course_organizer.organizer import OperationStatus, build_plan, execute_plan
from course_organizer.scanner import ScanStatus, scan_directory

pytestmark = pytest.mark.skipif(
    not organizer.MOVEMENT_SUPPORTED, reason="requires descriptor-relative movement"
)


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    settings = tmp_path / "local-settings.json"
    monkeypatch.setenv("COURSE_ORGANIZER_CONFIG", str(settings))
    config = Config("fall2026", tmp_path / "academic", ["DSC190"])
    save_config(config)
    return tmp_path, config


def test_journal_persists_batches_and_is_excluded_from_scans(workspace):
    root, config = workspace
    path = history_path()
    assert path == root / ".local-settings.json.operations.jsonl"
    first_batch_id = None
    for number in (1, 2):
        data = f"distinct synthetic lecture {number}".encode()
        source = root / f"DSC190 lecture {number}.pdf"
        source.write_bytes(data)
        plan = build_plan(scan_directory(root, config, recursive=True), config)
        if number == 2:
            history_entry = next(
                entry for entry in plan.entries if entry.source_path == path
            )
            assert history_entry.status is ScanStatus.SKIPPED
        result = execute_plan(plan)
        assert result.counts()[OperationStatus.MOVED] == 1, result
        records = [json.loads(line) for line in path.read_text().splitlines()]
        assert len(records) == 2 * number
        intent, outcome = records[-2:]
        assert intent["batch_id"] == outcome["batch_id"] == plan.batch_id
        assert intent["operation_id"] == outcome["operation_id"]
        assert intent["quarter"] == "fall2026"
        assert intent["timestamp"].endswith("+00:00")
        assert intent["source_directory"] == str(root)
        assert intent["destination_root"] == str(config.destination)
        assert intent["source"] == str(source)
        assert intent["classification"]["course_code"] == "DSC190"
        assert intent["detection_source"] == "Filename"
        assert intent["manual_fields"] == []
        assert intent["sha256"] == hashlib.sha256(data).hexdigest()
        assert intent["identity"]["size"] == len(data)
        assert Path(intent["destination"]).read_bytes() == data
        assert [intent["status"], outcome["status"]] == ["intended", "moved"]
        if first_batch_id is None:
            first_batch_id = plan.batch_id
        else:
            assert first_batch_id != plan.batch_id
            assert records[0]["batch_id"] == first_batch_id


@pytest.mark.parametrize("malformed", [b"garbage\n", b"{}", b"{}\n", b"\xff\n"])
def test_malformed_journal_refuses_without_changing_files(workspace, malformed):
    root, config = workspace
    path = history_path()
    path.write_bytes(malformed)
    path.chmod(0o600)
    source = root / "DSC190 lecture 1.pdf"
    source.write_bytes(b"source content to preserve")
    result = execute_plan(build_plan(scan_directory(root, config), config))
    assert "history" in result.stopped
    assert result.counts()[OperationStatus.MOVED] == 0
    assert source.read_bytes() == b"source content to preserve"
    assert path.read_bytes() == malformed
    assert not config.destination.exists()


@pytest.mark.parametrize(
    "kind", ["symlink", "directory", "hardlink", "public", "locked"]
)
def test_unsafe_or_locked_journal_refuses_movement(workspace, kind):
    root, config = workspace
    path = history_path()
    source = root / "DSC190 lecture 1.pdf"
    source.write_bytes(b"source bytes")
    unrelated = root / "unrelated"
    unrelated.write_bytes(b"history must not write here")
    if kind == "symlink":
        path.symlink_to(unrelated)
    elif kind == "directory":
        path.mkdir()
    elif kind == "hardlink":
        path.hardlink_to(unrelated)
    elif kind == "public":
        path.touch(mode=0o644)
    plan = build_plan(scan_directory(root, config), config)
    if kind == "locked":
        with open_journal(path):
            result = execute_plan(plan)
    else:
        result = execute_plan(plan)
    assert result.stopped
    assert source.read_bytes() == b"source bytes"
    assert unrelated.read_bytes() == b"history must not write here"
    assert not config.destination.exists()


def test_failed_outcome_write_keeps_durable_intent_and_stops(workspace, monkeypatch):
    root, config = workspace
    source = root / "DSC190 lecture 1.pdf"
    source.write_bytes(b"first lecture payload")
    next_source = root / "DSC190 lecture 2.pdf"
    next_source.write_bytes(b"second lecture payload")
    plan = build_plan(scan_directory(root, config), config)

    def fail(*args, **kwargs):
        raise OSError(errno.EIO, "failed to write outcome")

    with monkeypatch.context() as scoped:
        scoped.setattr(Journal, "finish", fail)
        batch = execute_plan(plan)
    assert batch.stopped
    assert batch.counts()[OperationStatus.MOVED] == 0
    assert batch.counts()[OperationStatus.UNCERTAIN] == 1
    assert batch.counts()[OperationStatus.UNCHANGED] == 2
    assert not source.exists()
    assert next_source.read_bytes() == b"second lecture payload"
    intent = json.loads(history_path().read_text())
    assert intent["status"] == "intended"
    assert Path(intent["destination"]).read_bytes() == b"first lecture payload"
    # A pending intent remains visible and does not invalidate the entire journal.
    with open_journal(history_path()):
        pass


def test_partial_journal_write_leaves_source_and_blocks_retry(workspace, monkeypatch):
    root, config = workspace
    source = root / "DSC190 lecture 1.pdf"
    source.write_bytes(b"distinct source remains")
    plan = build_plan(scan_directory(root, config), config)
    write = organizer.os.write

    def short_write(descriptor, data):
        return write(descriptor, data[:17])

    with monkeypatch.context() as scoped:
        scoped.setattr(organizer.os, "write", short_write)
        batch = execute_plan(plan)
    assert batch.counts()[OperationStatus.FAILED] == 1
    assert source.read_bytes() == b"distinct source remains"
    assert not config.destination.exists()
    partial = history_path().read_bytes()
    assert len(partial) == 17
    assert "Malformed" in execute_plan(plan).stopped
    assert history_path().read_bytes() == partial


def test_interrupted_intent_write_is_never_retried(workspace, monkeypatch):
    root, config = workspace
    source = root / "DSC190 lecture 1.pdf"
    source.write_bytes(b"source whose history write was interrupted")
    plan = build_plan(scan_directory(root, config), config)
    intend = Journal.intend

    def interrupt(journal, intent):
        intend(journal, intent)
        raise KeyboardInterrupt

    monkeypatch.setattr(Journal, "intend", interrupt)
    batch = execute_plan(plan)
    assert batch.counts()[OperationStatus.FAILED] == 1
    assert batch.stopped
    assert source.read_bytes() == b"source whose history write was interrupted"
    assert not config.destination.exists()
    records = history_path().read_text().splitlines()
    assert len(records) == 1 and json.loads(records[0])["status"] == "intended"
