"""Exercise approved movement using isolated, nonempty synthetic files."""

import errno
import os
import stat
from dataclasses import replace
from pathlib import Path

import pytest

from course_organizer import organizer, scanner
from course_organizer.classifier import MaterialType
from course_organizer.config import Config, save_config
from course_organizer.history import Journal, history_path
from course_organizer.manual import ManualDecision, apply_manual_decision
from course_organizer.organizer import OperationStatus, build_plan, execute_plan
from course_organizer.scanner import ScanStatus, scan_directory

pytestmark = pytest.mark.skipif(
    not organizer.MOVEMENT_SUPPORTED, reason="requires descriptor-relative movement"
)

COURSE_FILE = "DSC190 lecture 1.pdf"
CONTENTS = b"Synthetic lecture one\x00\xff\n"


@pytest.fixture
def workspace(tmp_path: Path) -> tuple[Path, Config]:
    source = tmp_path / "incoming"
    source.mkdir()
    config = Config("fall2026", tmp_path / "Academic", ["DSC190"])
    save_config(config)
    return source, config


def source_file(source: Path, name: str = COURSE_FILE, data: bytes = CONTENTS) -> Path:
    path = source / name
    path.write_bytes(data)
    return path


def destination(config: Config, number: int = 1) -> Path:
    return (
        config.destination / f"fall2026/DSC190/Lectures/Lecture{number:02d}/slides.pdf"
    )


@pytest.mark.parametrize("count", [1, 3])
def test_approved_moves_preserve_contents_and_metadata(workspace, count):
    source, config = workspace
    inputs = {}
    for number in range(1, count + 1):
        data = CONTENTS + bytes([number])
        path = source_file(source, f"DSC190 lecture {number}.pdf", data)
        path.chmod(0o640)
        os.utime(path, ns=(1_700_000_000_000_000_000, 1_700_000_001_012_345_678))
        inputs[path] = (number, data, path.stat())

    plan = build_plan(scan_directory(source, config), config)
    assert not config.destination.exists()
    assert not history_path().exists()
    added_late = source_file(source, "DSC190 lecture 9.pdf", b"not in plan")
    batch = execute_plan(plan)
    assert batch.counts()[OperationStatus.MOVED] == count, batch
    for path, (number, data, before) in inputs.items():
        target = destination(config, number)
        assert not path.exists()
        assert target.read_bytes() == data
        after = target.stat()
        assert (after.st_mode, after.st_uid, after.st_gid, after.st_mtime_ns) == (
            before.st_mode,
            before.st_uid,
            before.st_gid,
            before.st_mtime_ns,
        )
    assert source.is_dir()
    assert added_late.read_bytes() == b"not in plan"
    assert not destination(config, 9).exists()


def test_manual_decision_and_excluded_sources(workspace):
    source, config = workspace
    manual = source_file(source, "mystery.pdf")
    others = {
        ".DSC190 lecture 7.pdf": b"hidden",
        "unresolved.pdf": b"unresolved",
        "unresolved again.pdf": b"also skipped during review",
        "audio.mp3": b"unsupported",
        "DSC190 lecture 2.pdf": b"conflict A",
        "DSC190 lec 2.pdf": b"conflict B",
    }
    for name, data in others.items():
        source_file(source, name, data)
    scanned = scan_directory(source, config, recursive=True)
    entries = tuple(
        apply_manual_decision(
            entry, ManualDecision("DSC190", MaterialType.LECTURE, 5), config, source
        )
        if entry.source_path == manual
        else entry
        for entry in scanned.entries
    )
    batch = execute_plan(build_plan(replace(scanned, entries=entries), config))
    result = next(item for item in batch.operations if item.entry.source_path == manual)
    assert result.status is OperationStatus.MOVED
    assert result.original_classification.course_code is None
    assert result.entry.manual_fields == ("course", "material type", "material number")
    assert destination(config, 5).read_bytes() == CONTENTS
    assert not manual.exists()
    assert batch.counts()[OperationStatus.UNCHANGED] == len(others)
    for name, data in others.items():
        assert (source / name).read_bytes() == data


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("kind", ["exact", "casefold", "directory", "dangling"])
def test_destination_collision_preserves_occupant_and_source(workspace, late, kind):
    source, config = workspace
    original = source_file(source)
    target = destination(config)
    occupied = target.with_name("SLIDES.PDF") if kind == "casefold" else target

    def occupy():
        target.parent.mkdir(parents=True)
        if kind == "directory":
            occupied.mkdir()
        elif kind == "dangling":
            occupied.symlink_to("nonexistent")
        else:
            occupied.write_bytes(b"already here and distinct")

    if not late:
        occupy()
    plan = build_plan(scan_directory(source, config), config)
    if late:
        occupy()
    batch = execute_plan(plan)
    assert batch.operations[0].status is (
        OperationStatus.FAILED if late else OperationStatus.UNCHANGED
    )
    assert original.read_bytes() == CONTENTS
    if kind == "directory":
        assert occupied.is_dir()
    elif kind == "dangling":
        assert occupied.readlink() == Path("nonexistent")
    else:
        assert occupied.read_bytes() == b"already here and distinct"


@pytest.mark.parametrize("change", ["removed", "modified", "replaced", "symlink"])
def test_source_changed_after_scan_is_rejected(workspace, tmp_path, change):
    source, config = workspace
    original = source_file(source)
    scanned = scan_directory(source, config)
    parked = tmp_path / "parked"
    replacement = b"different source data"
    if change == "modified":
        original.write_bytes(replacement)
    else:
        original.rename(parked)
        if change == "replaced":
            original.write_bytes(replacement)
        elif change == "symlink":
            original.symlink_to(parked)
    # A plan built after the change still uses the identity from classification.
    batch = execute_plan(build_plan(scanned, config))
    assert batch.operations[0].status is OperationStatus.FAILED, batch
    assert not config.destination.exists()
    if change == "removed":
        assert not original.exists()
    else:
        assert original.read_bytes() == (
            CONTENTS if change == "symlink" else replacement
        )
    if parked.exists():
        assert parked.read_bytes() == CONTENTS


def test_snapshot_is_bound_to_classification(workspace, monkeypatch):
    source, config = workspace
    original = source_file(source)
    classify_file = scanner.classify_file

    def replace_during_classification(*args, **kwargs):
        result = classify_file(*args, **kwargs)
        original.rename(source / ".original.pdf")
        original.write_bytes(b"replacement after classification")
        return result

    monkeypatch.setattr(scanner, "classify_file", replace_during_classification)
    plan = build_plan(scan_directory(source, config), config)
    assert plan.entries[0].status is ScanStatus.ERROR
    assert execute_plan(plan).operations[0].status is OperationStatus.UNCHANGED
    assert not config.destination.exists()
    assert original.read_bytes() == b"replacement after classification"
    assert (source / ".original.pdf").read_bytes() == CONTENTS


@pytest.mark.parametrize("kind", ["symlink", "file", "casefold"])
def test_late_unsafe_destination_parent(workspace, tmp_path, kind):
    source, config = workspace
    original = source_file(source)
    config.destination.mkdir()
    plan = build_plan(scan_directory(source, config), config)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    sentinel = source_file(outside, "sentinel.pdf", b"unrelated")
    parent = config.destination / "fall2026"
    if kind == "symlink":
        parent.symlink_to(outside, target_is_directory=True)
    elif kind == "file":
        parent.write_bytes(b"existing file")
    else:
        parent.with_name("FALL2026").mkdir()
    batch = execute_plan(plan)
    assert batch.operations[0].status is OperationStatus.FAILED, batch
    assert original.read_bytes() == CONTENTS
    assert list(outside.iterdir()) == [sentinel]
    assert sentinel.read_bytes() == b"unrelated"


def test_configuration_change_stops_batch(workspace):
    source, config = workspace
    original = source_file(source)
    plan = build_plan(scan_directory(source, config), config)
    config.courses.clear()
    save_config(config)
    batch = execute_plan(plan)
    assert "Configuration changed" in batch.stopped
    assert original.read_bytes() == CONTENTS
    assert not config.destination.exists()
    assert not history_path().exists()


@pytest.mark.parametrize("same_source", [False, True])
def test_duplicate_plan_proposals_are_excluded(workspace, same_source):
    source, config = workspace
    original = source_file(source)
    scanned = scan_directory(source, config)
    entry = scanned.entries[0]
    duplicate = (
        entry if same_source else replace(entry, source_path=source / "other.pdf")
    )
    plan = build_plan(replace(scanned, entries=(entry, duplicate)), config)
    assert all(entry.status is ScanStatus.COLLISION for entry in plan.entries)
    assert execute_plan(plan).counts()[OperationStatus.UNCHANGED] == 2
    assert original.read_bytes() == CONTENTS
    assert not history_path().exists()


@pytest.mark.parametrize("error", [errno.EXDEV, errno.EACCES, errno.ENOSPC])
def test_link_failure_preserves_source(workspace, monkeypatch, error):
    source, config = workspace
    original = source_file(source)
    plan = build_plan(scan_directory(source, config), config)

    def fail(*args, **kwargs):
        raise OSError(error, os.strerror(error))

    monkeypatch.setattr(organizer.os, "link", fail)
    result = execute_plan(plan).operations[0]
    assert result.status is OperationStatus.FAILED, result
    if error == errno.EXDEV:
        assert "Choose a destination on the source filesystem" in result.explanation
    assert not destination(config).exists()
    assert original.read_bytes() == CONTENTS


def test_atomic_link_refuses_even_last_moment_collision(workspace, monkeypatch):
    source, config = workspace
    original = source_file(source)
    plan = build_plan(scan_directory(source, config), config)
    target = destination(config)
    link = os.link

    def collide(*args, **kwargs):
        target.write_bytes(b"created after the casefold check")
        return link(*args, **kwargs)

    monkeypatch.setattr(organizer.os, "link", collide)
    result = execute_plan(plan).operations[0]
    assert result.status is OperationStatus.FAILED
    assert target.read_bytes() == b"created after the casefold check"
    assert original.read_bytes() == CONTENTS


def test_destination_mkdir_failure_preserves_source(workspace, monkeypatch):
    source, config = workspace
    original = source_file(source)
    plan = build_plan(scan_directory(source, config), config)

    def deny(*args, **kwargs):
        raise PermissionError(errno.EACCES, "Cannot create directory")

    monkeypatch.setattr(organizer.os, "mkdir", deny)
    assert execute_plan(plan).operations[0].status is OperationStatus.FAILED
    assert original.read_bytes() == CONTENTS
    assert not config.destination.exists()


@pytest.mark.parametrize("interrupt", [False, True])
def test_failure_before_source_removal_leaves_both_names(
    workspace, monkeypatch, interrupt
):
    source, config = workspace
    original = source_file(source)
    subsequent = source_file(source, "DSC190 lecture 2.pdf", b"should stay")
    plan = build_plan(scan_directory(source, config), config)

    def deny(*args, **kwargs):
        if interrupt:
            raise KeyboardInterrupt
        raise PermissionError(errno.EACCES, "Cannot remove source")

    with monkeypatch.context() as scoped:
        scoped.setattr(organizer.os, "unlink", deny)
        batch = execute_plan(plan)
    assert [result.status for result in batch.operations] == [
        OperationStatus.UNCERTAIN,
        OperationStatus.UNCHANGED,
    ]
    assert batch.stopped
    assert original.read_bytes() == destination(config).read_bytes() == CONTENTS
    assert subsequent.read_bytes() == b"should stay"


def test_interrupt_after_previous_move_counts_confirmed_and_uncertain(
    workspace, monkeypatch
):
    source, config = workspace
    first = source_file(source)
    second = source_file(source, "DSC190 lecture 2.pdf", b"second recording")
    third = source_file(source, "DSC190 lecture 3.pdf", b"third untouched")
    plan = build_plan(scan_directory(source, config), config)
    unlink = os.unlink

    def interrupt_after_unlink(path, **kwargs):
        unlink(path, **kwargs)
        if path == second.name:
            raise KeyboardInterrupt

    with monkeypatch.context() as scoped:
        scoped.setattr(organizer.os, "unlink", interrupt_after_unlink)
        batch = execute_plan(plan)
    assert list(batch.counts().values()) == [1, 1, 0, 1]
    assert not first.exists() and not second.exists()
    assert destination(config).read_bytes() == CONTENTS
    assert destination(config, 2).read_bytes() == b"second recording"
    assert third.read_bytes() == b"third untouched"


def test_durability_failure_before_unlink_preserves_both_names(workspace, monkeypatch):
    source, config = workspace
    original = source_file(source)
    plan = build_plan(scan_directory(source, config), config)
    target = destination(config)
    sync = os.fsync

    def fail_destination_sync(descriptor):
        if target.exists() and os.path.samestat(
            os.fstat(descriptor), target.parent.stat()
        ):
            raise OSError(errno.EIO, "destination sync failed")
        sync(descriptor)

    monkeypatch.setattr(organizer.os, "fsync", fail_destination_sync)
    assert execute_plan(plan).operations[0].status is OperationStatus.UNCERTAIN
    assert original.read_bytes() == target.read_bytes() == CONTENTS


def test_history_failure_before_movement_leaves_source(workspace, monkeypatch):
    source, config = workspace
    original = source_file(source)
    plan = build_plan(scan_directory(source, config), config)

    def fail(journal, record):
        raise OSError(errno.ENOSPC, "history disk full")

    monkeypatch.setattr(Journal, "_append", fail)
    batch = execute_plan(plan)
    assert batch.stopped
    assert batch.operations[0].status is OperationStatus.FAILED
    assert original.read_bytes() == CONTENTS
    assert not config.destination.exists()


def test_read_failure_never_creates_partial_destination(workspace, monkeypatch):
    source, config = workspace
    original = source_file(source)
    plan = build_plan(scan_directory(source, config), config)
    read = os.read
    seen = False

    def fail_after_partial_read(descriptor, size):
        nonlocal seen
        if stat.S_ISREG(os.fstat(descriptor).st_mode):
            if seen:
                raise OSError(errno.EIO, "read failed after partial data")
            seen = True
            return read(descriptor, 4)
        return read(descriptor, size)

    monkeypatch.setattr(organizer.os, "read", fail_after_partial_read)
    assert execute_plan(plan).operations[0].status is OperationStatus.FAILED
    assert original.read_bytes() == CONTENTS
    assert not config.destination.exists()


def test_destination_symlink_swap_after_link_preserves_source(
    workspace, tmp_path, monkeypatch
):
    source, config = workspace
    original = source_file(source)
    target = destination(config)
    parked = tmp_path / "parked-destination"
    outside = tmp_path / "outside"
    outside.mkdir()
    unrelated = source_file(outside, "slides.pdf", b"unrelated destination contents")
    plan = build_plan(scan_directory(source, config), config)
    link = os.link

    def swap_after_link(*args, **kwargs):
        link(*args, **kwargs)
        target.parent.rename(parked)
        target.parent.symlink_to(outside, target_is_directory=True)

    monkeypatch.setattr(organizer.os, "link", swap_after_link)
    batch = execute_plan(plan)
    assert batch.operations[0].status is OperationStatus.UNCERTAIN
    assert original.read_bytes() == CONTENTS
    assert (parked / "slides.pdf").read_bytes() == CONTENTS
    assert unrelated.read_bytes() == b"unrelated destination contents"


def test_replacement_before_manual_classification_cannot_be_approved(workspace):
    source, config = workspace
    original = source_file(source, "lecture 1.pdf")
    scanned = scan_directory(source, config)
    original.rename(source / ".old.pdf")
    original.write_bytes(b"replacement manual source")
    reviewed = apply_manual_decision(
        scanned.entries[0], ManualDecision(course_code="DSC190"), config, source
    )
    assert reviewed.status is ScanStatus.ERROR
    assert original.read_bytes() == b"replacement manual source"
    assert (source / ".old.pdf").read_bytes() == CONTENTS
    assert not config.destination.exists()


def test_pdf_detection_uses_the_same_open_file_as_snapshot(workspace, monkeypatch):
    from test_content import make_pdf

    source, config = workspace
    original = source / "lecture 1.pdf"
    make_pdf(original, ["DSC 190"])
    sample = original.read_bytes()
    classify_file = scanner.classify_file

    def inspect_with_pinned_descriptor(*args, source_fd, **kwargs):
        assert os.path.samestat(os.fstat(source_fd), original.stat())
        return classify_file(*args, source_fd=source_fd, **kwargs)

    monkeypatch.setattr(scanner, "classify_file", inspect_with_pinned_descriptor)
    scanned = scan_directory(source, config, inspect_content=True)
    assert scanned.entries[0].detection_source.value == "PDF content"
    batch = execute_plan(build_plan(scanned, config))
    assert batch.counts()[OperationStatus.MOVED] == 1
    assert destination(config).read_bytes() == sample
    assert not original.exists()
