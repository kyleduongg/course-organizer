"""Homework version planning, execution, and CLI integration."""

import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from course_organizer import versioning
from course_organizer.cli import app
from course_organizer.config import Config, save_config
from course_organizer.duplicates import MatchKind
from course_organizer.history import history_path, open_journal
from course_organizer.organizer import (
    MOVEMENT_SUPPORTED,
    OperationStatus,
    build_plan,
    execute_plan,
)
from course_organizer.scanner import ScanStatus, scan_directory

pytestmark = pytest.mark.skipif(
    not MOVEMENT_SUPPORTED, reason="requires descriptor-relative verification"
)


@pytest.fixture
def workspace(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    config = Config("fall2026", tmp_path / "Academic", ["DSC140A", "COGS109"])
    save_config(config)
    return inbox, config


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def folder(config, course="DSC140A", quarter="fall2026"):
    return config.destination / quarter / course / "Homework" / "Homework03"


def preview(workspace, **options):
    inbox, config = workspace
    return scan_directory(inbox, config, version_homework=True, **options)


def test_first_and_multiple_versions_are_read_only_and_use_source_path_order(workspace):
    inbox, config = workspace
    second = write(inbox / "z" / "DSC140A hw3 (1).pdf", b"second by path")
    first = write(inbox / "a" / "DSC140A hw3 (9).pdf", b"first by path")
    os.utime(first, (200, 200))
    os.utime(second, (100, 100))
    result = preview(workspace, recursive=True)
    assert [entry.source_path for entry in result.entries] == [first, second]
    assert [entry.status for entry in result.entries] == [ScanStatus.READY] * 2
    assert [entry.absolute_destination for entry in result.entries] == [
        folder(config) / "homework.pdf",
        folder(config) / "homework_v2.pdf",
    ]
    assert result == preview(workspace, recursive=True)
    assert not config.destination.exists()
    assert not history_path().exists()
    assert first.read_bytes() == b"first by path"
    assert second.read_bytes() == b"second by path"


@pytest.mark.parametrize("name", ["homework.pdf", "homework_v4.pdf", "HOMEWORK_V4.PDF"])
def test_existing_duplicate_matches_exact_path(workspace, name):
    inbox, config = workspace
    existing = write(folder(config) / name, b"same bytes")
    incoming = write(inbox / "DSC140A hw3 (2).pdf", b"same bytes")
    (entry,) = preview(workspace).entries
    assert entry.status is ScanStatus.DUPLICATE
    assert entry.absolute_destination is None
    (evidence,) = entry.duplicate_evidence
    assert evidence.kind is MatchKind.DESTINATION
    assert evidence.matching_paths == (existing,)
    assert evidence.digest == hashlib.sha256(b"same bytes").hexdigest()
    assert incoming.read_bytes() == existing.read_bytes()


@pytest.mark.parametrize("with_existing", [False, True])
@pytest.mark.parametrize("check_duplicates", [False, True])
def test_mixed_incoming_duplicates_and_gaps(workspace, with_existing, check_duplicates):
    inbox, config = workspace
    first = write(inbox / "DSC140A hw3 (1).pdf", b"copy")
    second = write(inbox / "DSC140A hw3 (2).pdf", b"copy")
    write(inbox / "DSC140A hw3 (3).pdf", b"diff")
    if with_existing:
        for name, data in [
            ("homework.pdf", b"orig"),
            ("homework_v2.pdf", b"old2"),
            ("homework_v4.pdf", b"old4"),
        ]:
            write(folder(config) / name, data)
    a, b, distinct = preview(workspace, check_duplicates=check_duplicates).entries
    assert a.status is b.status is ScanStatus.DUPLICATE
    assert a.duplicate_evidence[0].matching_paths == (second,)
    assert b.duplicate_evidence[0].matching_paths == (first,)
    assert distinct.status is ScanStatus.READY
    assert distinct.absolute_destination == folder(config) / (
        "homework_v5.pdf" if with_existing else "homework.pdf"
    )
    if with_existing:
        assert "existing versions 1, 2, 4" in distinct.explanation


def test_families_separate_roles_courses_quarters_and_extensions(workspace):
    inbox, config = workspace
    write(folder(config) / "homework.pdf", b"assignment")
    write(folder(config) / "solutions_v2.pdf", b"solutions")
    write(folder(config, quarter="winter2027") / "homework_v99.pdf", b"winter")
    for name in (
        "DSC140A hw3.pdf",
        "DSC140A hw3.md",
        "DSC140A hw3 solutions.pdf",
        "COGS109 hw3.pdf",
    ):
        write(inbox / name, b"same across incoming families")
    entries = {entry.original_filename: entry for entry in preview(workspace).entries}
    assert all(entry.status is ScanStatus.READY for entry in entries.values())
    assert {
        name: entry.absolute_destination.relative_to(config.destination).as_posix()
        for name, entry in entries.items()
    } == {
        "COGS109 hw3.pdf": "fall2026/COGS109/Homework/Homework03/homework.pdf",
        "DSC140A hw3 solutions.pdf": "fall2026/DSC140A/Homework/Homework03/solutions_v3.pdf",
        "DSC140A hw3.pdf": "fall2026/DSC140A/Homework/Homework03/homework_v2.pdf",
        "DSC140A hw3.md": "fall2026/DSC140A/Homework/Homework03/homework.md",
    }


@pytest.mark.parametrize(
    "occupant", ["link", "directory", "fifo", "unreadable", "case"]
)
def test_unsafe_recognized_version_occupants(workspace, monkeypatch, occupant):
    inbox, config = workspace
    incoming = write(inbox / "DSC140A hw3.pdf", b"incoming")
    target = folder(config) / "homework_v2.pdf"
    target.parent.mkdir(parents=True)
    if occupant == "link":
        target.symlink_to(incoming)
    elif occupant == "directory":
        target.mkdir()
    elif occupant == "fifo":
        os.mkfifo(target)
    elif occupant == "unreadable":
        write(target, b"inaccessible")
        original_hash = versioning.hash_file

        def deny(path, identity):
            if path == target:
                raise PermissionError("permission denied")
            return original_hash(path, identity)

        monkeypatch.setattr(versioning, "hash_file", deny)
    else:
        write(target, b"first file")
        write(target.with_name(target.name.upper()), b"second file")
    (entry,) = preview(workspace).entries
    assert entry.status is ScanStatus.ERROR
    assert entry.absolute_destination is None
    assert entry.version_decision.verification_errors
    assert "Scan again" in entry.explanation
    assert incoming.read_bytes() == b"incoming"


@pytest.mark.parametrize("kind", ["link", "case", "non-directory", "root-link"])
def test_unsafe_version_parent(workspace, tmp_path, kind):
    inbox, config = workspace
    write(inbox / "DSC140A hw3.pdf", b"incoming")
    parent = config.destination / "fall2026" / "DSC140A"
    if kind == "root-link":
        directory = tmp_path / "redirected"
        directory.mkdir()
        config.destination.symlink_to(directory, target_is_directory=True)
        config = Config(config.quarter, config.destination, config.courses)
    elif kind == "case":
        parent.mkdir(parents=True)
        parent.with_name("dsc140a").mkdir()
    elif kind == "link":
        directory = tmp_path / "redirected"
        directory.mkdir()
        parent.parent.mkdir(parents=True)
        parent.symlink_to(directory, target_is_directory=True)
    else:
        write(parent, b"not a directory")
    (entry,) = preview((inbox, config)).entries
    assert entry.status is ScanStatus.ERROR
    assert "Scan again" in entry.explanation


@pytest.mark.parametrize("change", ["source", "existing"])
def test_changes_during_hashing_exclude_the_family(workspace, monkeypatch, change):
    from course_organizer import hashing

    inbox, config = workspace
    a = write(inbox / "DSC140A hw3.pdf", b"incoming")
    write(inbox / "DSC140A hw3 (1).pdf", b"another version")
    existing = write(folder(config) / "homework_v2.pdf", b"existing")
    change_path = a if change == "source" else existing
    inode = change_path.stat().st_ino
    read = os.read

    def mutate(descriptor, size):
        data = read(descriptor, size)
        if data and os.fstat(descriptor).st_ino == inode:
            change_path.write_bytes(b"changed while hashing")
        return data

    monkeypatch.setattr(hashing.os, "read", mutate)
    assert all(entry.status is ScanStatus.ERROR for entry in preview(workspace).entries)


@pytest.mark.parametrize(
    "change", ["target", "case-variant", "edit", "disappear", "higher"]
)
def test_approved_move_refuses_inventory_changes(workspace, change):
    inbox, config = workspace
    source = write(inbox / "DSC140A hw3.pdf", b"new version")
    existing = write(folder(config) / "homework.pdf", b"original")
    plan = build_plan(preview(workspace), config)
    target = folder(config) / "homework_v2.pdf"
    assert plan.entries[0].absolute_destination == target
    if change == "target":
        write(target, b"unexpected")
    elif change == "case-variant":
        write(target.with_name(target.name.upper()), b"unexpected")
    elif change == "edit":
        existing.write_bytes(b"changed")
    elif change == "disappear":
        existing.unlink()
    else:
        write(folder(config) / "homework_v4.pdf", b"unexpected")
    before = {path: path.read_bytes() for path in folder(config).iterdir()}
    (outcome,) = execute_plan(plan).operations
    assert outcome.status is OperationStatus.FAILED
    assert "Scan again" in outcome.explanation
    assert source.read_bytes() == b"new version"
    assert {path: path.read_bytes() for path in folder(config).iterdir()} == before


@pytest.mark.parametrize(
    "forgery",
    [
        "different-version",
        "different-family",
        "outside-root",
        "no-decision",
        "rewritten-decision",
        "rewritten-plan",
    ],
)
def test_organizer_rejects_forged_version_destination(workspace, forgery):
    inbox, config = workspace
    source = write(inbox / "DSC140A hw3.pdf", b"new version")
    write(folder(config) / "homework.pdf", b"original")
    plan = build_plan(preview(workspace), config)
    (entry,) = plan.entries
    decision = entry.version_decision
    target = folder(config) / "homework_v3.pdf"
    if forgery == "different-family":
        target = folder(config, course="COGS109") / "homework_v2.pdf"
    elif forgery == "outside-root":
        target = config.destination.parent / "homework_v2.pdf"
    elif forgery == "no-decision":
        decision = None
    elif forgery in {"rewritten-decision", "rewritten-plan"}:
        decision = replace(decision, version=3, destination=target)
        if forgery == "rewritten-plan":
            plan = replace(plan, approved_versions=(decision,))
    forged = replace(
        entry,
        version_decision=decision,
        absolute_destination=target,
        relative_destination=target.relative_to(config.destination)
        if target.is_relative_to(config.destination)
        else Path(target.name),
    )
    (outcome,) = execute_plan(replace(plan, entries=(forged,))).operations
    assert outcome.status is OperationStatus.FAILED
    assert "approved" in outcome.explanation
    assert source.read_bytes() == b"new version"
    assert not target.exists()
    assert history_path().read_bytes() == b""


def test_successful_batch_preserves_bytes_and_existing_history(workspace):
    inbox, config = workspace
    lecture = write(inbox / "DSC140A lecture8.pdf", b"older phase data")
    original = execute_plan(build_plan(scan_directory(inbox, config), config))
    assert original.operations[0].status is OperationStatus.MOVED
    old_history = history_path().read_bytes()

    existing = write(folder(config) / "homework_v4.pdf", b"old\x00contents")
    a = write(inbox / "DSC140A hw3 (1).pdf", b"a\x00contents")
    b = write(inbox / "DSC140A hw3 (2).pdf", b"b\x00contents")
    dup = write(inbox / "DSC140A hw3 (3).pdf", existing.read_bytes())
    solution = write(inbox / "DSC140A hw3 solutions.pdf", b"solution\x00contents")
    plan = build_plan(preview(workspace), config)
    results = execute_plan(plan)
    assert results.counts()[OperationStatus.MOVED] == 3
    assert results.counts()[OperationStatus.UNCHANGED] == 1
    assert not any(path.exists() for path in (a, b, solution, lecture))
    assert existing.read_bytes() == dup.read_bytes() == b"old\x00contents"
    assert (folder(config) / "homework_v5.pdf").read_bytes() == b"a\x00contents"
    assert (folder(config) / "homework_v6.pdf").read_bytes() == b"b\x00contents"
    assert (folder(config) / "solutions.pdf").read_bytes() == b"solution\x00contents"

    with open_journal(history_path()):
        journal = history_path().read_bytes()
    assert journal.startswith(old_history)
    records = [json.loads(line) for line in journal[len(old_history) :].splitlines()]
    intents = [record for record in records if "source" in record]
    assert [
        (Path(record["source"]), Path(record["destination"])) for record in intents
    ] == [
        (path, folder(config) / name)
        for path, name in [
            (a, "homework_v5.pdf"),
            (b, "homework_v6.pdf"),
            (solution, "solutions.pdf"),
        ]
    ]
    assert [record["sha256"] for record in intents] == [
        hashlib.sha256(data).hexdigest()
        for data in [b"a\x00contents", b"b\x00contents", b"solution\x00contents"]
    ]


@pytest.mark.parametrize("mode", ["dry-run", "cancel", "approve"])
def test_cli_combines_review_hashing_pairs_and_approval(workspace, monkeypatch, mode):
    inbox, config = workspace
    original = write(inbox / "DSC140A hw3.pdf", b"first revision")
    manual = write(inbox / "hw3 (9).pdf", b"second revision")
    write(inbox / "DSC140A lecture8.pdf", b"lecture first")
    write(inbox / "DSC140A lecture8 (1).pdf", b"lecture second")
    monkeypatch.setattr("course_organizer.cli._approval_terminal", lambda: True)
    result = CliRunner().invoke(
        app,
        [
            "organize",
            str(inbox),
            "--recursive",
            "--inspect-content",
            "--interactive",
            "--check-duplicates",
            "--version-homework",
            "--show-pairs",
        ]
        + (["--dry-run"] if mode == "dry-run" else []),
        input="1\n" + ("y\n" if mode == "approve" else "n\n"),
    )
    assert result.exit_code == 0, result.output
    assert "homework_v2.pdf" in result.output
    assert "allocated version 2" in result.output
    assert "Projected" in result.output
    assert result.output.count("Excluded (Collision)") == 2
    if mode != "dry-run":
        assert result.output.index("homework_v2.pdf") < result.output.index(
            "Move these"
        )
    if mode == "approve":
        assert not original.exists() and not manual.exists()
        assert (folder(config) / "homework_v2.pdf").read_bytes() == b"second revision"
    else:
        assert original.exists() and manual.exists()
        assert not config.destination.exists()
        assert not history_path().exists()


def test_scan_cli_flag_is_optional_and_explains_duplicates(workspace):
    inbox, config = workspace
    write(inbox / "DSC140A hw3.pdf", b"matching version")
    write(folder(config) / "homework.pdf", b"old version")
    write(folder(config) / "homework_v2.pdf", b"matching version")
    runner = CliRunner()
    plain = runner.invoke(app, ["scan", str(inbox)])
    versioned = runner.invoke(
        app, ["scan", str(inbox), "--version-homework"], terminal_width=160
    )
    assert plain.exit_code == versioned.exit_code == 0
    assert "Collision: 1" in plain.output and "Duplicate: 0" in plain.output
    assert "Duplicate: 1" in versioned.output
    assert "homework_v2.pdf" in versioned.output


def test_case_insensitive_existing_version_advances_allocation(workspace):
    inbox, config = workspace
    write(inbox / "DSC140A hw3.pdf", b"new revision")
    existing = write(folder(config) / "HOMEWORK.PDF", b"old revision")
    (entry,) = preview(workspace).entries
    assert entry.status is ScanStatus.READY
    assert entry.absolute_destination == folder(config) / "homework_v2.pdf"
    assert entry.version_decision.inventory.versions[0].path == existing


def test_case_insensitive_proposed_path_conflict_preserves_exclusion(workspace):
    from course_organizer.scanner import finalize_scan

    inbox, config = workspace
    write(inbox / "DSC140A hw3.pdf", b"new revision")
    write(inbox / "DSC140A lecture8.pdf", b"some lecture data")
    write(folder(config) / "homework.pdf", b"old revision")
    result = scan_directory(inbox, config)
    homework, lecture = result.entries
    reserved = folder(config) / "HOMEWORK_V2.PDF"
    other_proposal = replace(
        lecture,
        status=ScanStatus.SKIPPED,
        absolute_destination=reserved,
        relative_destination=reserved.relative_to(config.destination),
    )
    a, b = finalize_scan(
        inbox, [homework, other_proposal], 2, version_config=config
    ).entries
    assert a.status is ScanStatus.COLLISION
    assert a.absolute_destination is None
    assert b == other_proposal


@pytest.mark.parametrize("change", ["edit", "new-version", "occupied"])
def test_inventory_change_between_moves_preserves_later_source(
    workspace, monkeypatch, change
):
    from course_organizer.history import Journal

    inbox, config = workspace
    first = write(inbox / "DSC140A hw3 (1).pdf", b"first revision")
    second = write(inbox / "DSC140A hw3 (2).pdf", b"second revision")
    plan = build_plan(preview(workspace), config)
    finish = Journal.finish

    target = folder(config) / "homework_v2.pdf"
    unexpected = (
        folder(config) / "homework_v4.pdf" if change == "new-version" else target
    )

    def finish_then_change(self, intent, status, explanation):
        finish(self, intent, status, explanation)
        if intent.source == first:
            path = intent.destination if change == "edit" else unexpected
            path.write_bytes(b"external edit")

    monkeypatch.setattr(Journal, "finish", finish_then_change)
    a, b = execute_plan(plan).operations
    assert a.status is OperationStatus.MOVED
    assert b.status is OperationStatus.FAILED
    assert "Scan again" in b.explanation
    assert second.read_bytes() == b"second revision"
    if change == "occupied":
        assert target.read_bytes() == b"external edit"
    else:
        assert not target.exists()


@pytest.mark.parametrize("at_close", ["stable", "settle-ctime", "edit"])
def test_interleaved_homework_revisions_and_undo(workspace, monkeypatch, at_close):
    from course_organizer.undo import UndoStatus, build_undo_plan, execute_undo

    inbox, config = workspace
    empty = folder(config).with_name("Homework02")
    existing = write(folder(config) / "homework.pdf", b"existing revision")
    inputs = {
        write(inbox / f"{prefix}/DSC140A hw{number}.pdf", data): (target, data)
        for prefix, number, target, data in (
            ("a", 2, empty / "homework.pdf", b"first hw2"),
            ("b", 3, existing.with_name("homework_v2.pdf"), b"second hw3"),
            ("c", 2, empty / "homework_v2.pdf", b"second hw2"),
            ("d", 3, existing.with_name("homework_v3.pdf"), b"third hw3"),
        )
    }
    plan = build_plan(preview(workspace, recursive=True), config)
    assert [entry.absolute_destination for entry in plan.entries] == [
        target for target, _ in inputs.values()
    ]
    by_inode = {source.stat().st_ino: source for source in inputs}
    settled = set()
    close = os.close

    def close_then_settle(fd):
        source = by_inode.get(os.fstat(fd).st_ino)
        close(fd)
        if source is not None and source not in settled and not source.exists():
            destination, data = inputs[source]
            before = destination.stat()
            if at_close == "edit":
                destination.write_bytes(b"x" * len(data))
                os.utime(destination, ns=(before.st_atime_ns, before.st_mtime_ns))
            else:
                # Simulate a filesystem exposing the move's final ctime at close.
                destination.chmod(before.st_mode)
            assert destination.stat().st_ctime_ns != before.st_ctime_ns
            settled.add(source)

    with monkeypatch.context() as patch:
        if at_close != "stable":
            patch.setattr(os, "close", close_then_settle)
        result = execute_plan(plan)

    if at_close == "edit":
        first, *remaining = result.operations
        assert first.status is OperationStatus.UNCERTAIN
        assert "Destination changed after closing the source" in first.explanation
        assert result.stopped
        assert settled == {first.entry.source_path}
        for op in remaining:
            assert op.status is OperationStatus.UNCHANGED
            target, data = inputs[op.entry.source_path]
            assert op.entry.source_path.read_bytes() == data
            assert not target.exists()
        return
    assert [
        (op.status, op.explanation)
        for op in result.operations
        if op.status is not OperationStatus.MOVED
    ] == []
    if at_close == "settle-ctime":
        assert settled == inputs.keys()
    for source, (target, data) in inputs.items():
        assert not source.exists()
        assert target.read_bytes() == data

    undo = build_undo_plan()
    assert undo is not None
    assert [op.status for op in execute_undo(undo).operations] == [
        UndoStatus.RESTORED
    ] * 4
    for source, (target, data) in inputs.items():
        assert source.read_bytes() == data
        assert not target.exists()
    assert existing.read_bytes() == b"existing revision"


@pytest.mark.parametrize(
    ("name", "target"),
    [
        ("lecture03", "Lectures/Lecture03/slides"),
        ("lecture03 transcript", "Lectures/Lecture03/transcript"),
        ("homework03", "Homework/Homework03/homework"),
        ("homework03 solutions", "Homework/Homework03/solutions"),
        ("exam03", "Exams/Exam03/exam"),
        ("practice exam03", "Exams/Exam03/practice"),
        ("exam03 solutions", "Exams/Exam03/solutions"),
    ],
)
def test_version_materials_extends_the_existing_allocator(workspace, name, target):
    inbox, config = workspace
    first = write(inbox / f"DSC140A {name} (1).pdf", b"first version")
    second = write(inbox / f"DSC140A {name} (2).pdf", b"second version")
    result = scan_directory(inbox, config, version_materials=True)
    assert [entry.source_path for entry in result.entries] == [first, second]
    assert [entry.status for entry in result.entries] == [ScanStatus.READY] * 2
    assert [entry.relative_destination.as_posix() for entry in result.entries] == [
        f"fall2026/DSC140A/{target}.pdf",
        f"fall2026/DSC140A/{target}_v2.pdf",
    ]


def test_parts_versions_pairing_and_exact_undo(workspace):
    from course_organizer.pairing import (
        PairingStatus,
        inventory_lectures,
        project_lectures,
    )
    from course_organizer.undo import UndoStatus, build_undo_plan, execute_undo

    inbox, config = workspace
    lecture = config.destination / "fall2026/DSC140A/Lectures/Lecture03"
    existing = write(lecture / "SLIDES_PART01_V4.PDF", b"earlier revision")
    inputs = {
        "DSC140A Lecture 03 - Part 1 (3).pdf": b"part one revision",
        "DSC140A Lecture 03 - Part 2.pdf": b"part two",
        "DSC140A Lecture 03 - Part 1 transcript.txt": b"part one transcript",
        "DSC140A Lecture 03 (4).pdf": b"unnumbered part",
    }
    for name, content in inputs.items():
        write(inbox / name, content)
    scan = scan_directory(inbox, config, version_materials=True)
    assert {entry.absolute_destination.name for entry in scan.entries} == {
        "slides_part01_v5.pdf",
        "slides_part02.pdf",
        "transcript_part01.txt",
        "slides.pdf",
    }
    projected = {
        p.key.part: p.projected_status
        for p in project_lectures(config, scan.entries).lectures
    }
    assert projected == {
        0: PairingStatus.MISSING_TRANSCRIPT,
        1: PairingStatus.PAIRED,
        2: PairingStatus.MISSING_TRANSCRIPT,
    }
    result = execute_plan(build_plan(scan, config))
    assert result.counts()[OperationStatus.MOVED] == len(inputs)
    assert {
        p.key.part: p.existing_status for p in inventory_lectures(config).lectures
    } == projected
    undo = build_undo_plan()
    assert undo is not None
    assert [op.status for op in execute_undo(undo).operations] == [
        UndoStatus.RESTORED
    ] * len(inputs)
    assert {p.name: p.read_bytes() for p in inbox.iterdir()} == inputs
    assert list(lecture.iterdir()) == [existing]


def test_identical_bytes_at_different_lecture_destinations_are_reported(workspace):
    inbox, config = workspace
    a = write(inbox / "DSC140A lecture3.pdf", b"co-listed content")
    b = write(inbox / "COGS109 lecture3.pdf", a.read_bytes())
    scan = scan_directory(inbox, config, version_materials=True)
    assert all(entry.status is ScanStatus.READY for entry in scan.entries)
    peers = {a: b, b: a}
    for entry in scan.entries:
        (evidence,) = entry.duplicate_evidence
        assert evidence.matching_paths == (peers[entry.source_path],)
        assert "another destination" in evidence.explanation
