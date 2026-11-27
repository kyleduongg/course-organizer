"""Exercise smart CLI workflows with isolated synthetic source and reference files."""

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_content import make_pdf
from test_recommendation import (
    BOOK,
    FUNGI,
    MODEL,
    PRACTICE_FILENAME,
    PRACTICE_TASKS,
    QUARTER,
    config,
    corpus,
    write,
)
from typer.testing import CliRunner

from course_organizer import recommendation, smart
from course_organizer.cli import app
from course_organizer.config import Config, save_config
from course_organizer.history import history_path, read_history
from course_organizer.organizer import MOVEMENT_SUPPORTED

__all__ = ["config", "corpus"]

runner = CliRunner()
TASKS = "Problem 1 Define the terms.\nProblem 2 Compare the examples."
movement = pytest.mark.skipif(
    not MOVEMENT_SUPPORTED, reason="requires descriptor-relative moves"
)


@pytest.fixture(autouse=True)
def wide_console(monkeypatch):
    monkeypatch.setenv("COLUMNS", "220")


@pytest.fixture
def inbox(tmp_path):
    path = tmp_path / "incoming"
    path.mkdir()
    return path


@pytest.fixture
def terminal(monkeypatch):
    monkeypatch.setattr("course_organizer.cli._approval_terminal", lambda: True)


def run(command, *args, answers=""):
    return runner.invoke(
        app, [command, *map(str, args)], input=answers, terminal_width=220
    )


def snapshot(root):
    return {
        p.relative_to(root): p.read_bytes() if p.is_file() else None
        for p in root.rglob("*")
    }


def test_recommend_textbook_read_only(inbox, corpus, tmp_path):
    save_config(corpus)
    source = write(inbox / "unknown.txt", BOOK)
    before = snapshot(tmp_path)

    result = run("recommend", source)

    assert result.exit_code == 0, result.output
    for phrase in (
        "Original classification",
        f"Recommended course: {MODEL}",
        "Recommended material type: Textbooks",
        "Provisional standardized destination",
        f"{QUARTER}/{MODEL}/Textbooks/unknown.txt",
        "Course similarity rankings",
        FUNGI,
        "Material evidence",
        "structure",
    ):
        assert phrase in result.output
    assert BOOK not in result.output
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize(
    ("filename", "text", "expected"),
    [
        (f"{MODEL}exam2flashcards.txt", "", "Flashcards"),
        (f"{MODEL}exam4study.md", "", "Study guides and cheat sheets"),
        (f"{MODEL}homework7merged.txt", "", "Homework07/homework.txt"),
        (
            "generic.md",
            f"# Homework 12\n{MODEL}\nDue: Friday\n{TASKS}",
            "Homework12/homework.md",
        ),
    ],
)
def test_smart_scan_displays_proposals_without_approval(
    inbox, config, filename, text, expected
):
    save_config(config)
    write(inbox / filename, text)
    result = run("scan", inbox, "--smart", answers="bulk\ndone\n")
    assert result.exit_code == 0, result.output
    assert expected in result.output
    assert "Classification approval pending" in result.output
    assert "Ready: 0" in result.output
    assert "Review [Enter" not in result.output
    if "flashcards" in filename:
        assert "Changes original type" in result.output
        assert "Exams" in result.output
    assert not config.destination.exists()
    assert not history_path().exists()


def test_explicit_smart_scan_review_and_legacy_pdf(
    inbox, config, terminal, monkeypatch
):
    save_config(config)
    make_pdf(inbox / "handout.pdf", ["Homework 7", MODEL, f"Due: Friday\n{TASKS}"])
    legacy = Mock(side_effect=AssertionError("Do not repeat scanned PDF inspection"))
    monkeypatch.setattr(recommendation, "detect_pdf_course", legacy)
    result = run(
        "scan",
        inbox,
        "--smart",
        "--interactive",
        "--inspect-content",
        "--check-duplicates",
        "--version-homework",
        "--show-pairs",
        answers="inspect 1\nbulk\ndone\n",
    )
    assert result.exit_code == 0, result.output
    assert "legacy_pdf" in result.output
    assert "Homework07/homework.pdf" in result.output
    assert "Ready: 1" in result.output
    assert "Accepted recommendation" in result.output
    assert "Projected" in result.output
    assert not config.destination.exists()


@movement
def test_bulk_textbook_to_history_undo_and_exact_restoration(
    inbox, corpus, terminal, isolated_config
):
    save_config(corpus)
    sources = (
        write(inbox / "unknown.txt", BOOK + "\r\n"),
        write(inbox / "worksheet.md", f"# Homework 8\n{MODEL}\nDue: Friday\n{TASKS}\n"),
    )
    source_bytes = {source: source.read_bytes() for source in sources}
    settings = isolated_config.read_bytes()

    result = run("organize", inbox, "--smart", answers="inspect 1\nbulk\ndone\ny\n")
    assert result.exit_code == 0, result.output
    assert result.output.index("Classification recommendations") < result.output.index(
        "#1 · accepted"
    )
    assert "Move these 2 Ready files?" in result.output, result.output
    assert result.output.index("Organization plan") < result.output.index(
        "Move these 2 Ready files?"
    )
    assert "Course similarity rankings" in result.output
    assert "Moved: 2" in result.output
    assert all(not source.exists() for source in sources)

    moves = read_history(history_path()).moves
    assert {
        move.source: move.destination.read_bytes() for move in moves
    } == source_bytes
    assert (
        moves[0].destination
        == corpus.destination / QUARTER / MODEL / "Textbooks/unknown.txt"
    )
    assert (
        moves[1].destination
        == corpus.destination / QUARTER / MODEL / "Homework/Homework08/homework.md"
    )
    intents = [
        record
        for line in history_path().read_text().splitlines()
        if (record := json.loads(line))["status"] == "intended"
    ]
    assert {intent["detection_source"] for intent in intents} == {
        "Accepted recommendation"
    }
    assert all(
        intent["original_classification"]["course_code"] is None for intent in intents
    )
    assert BOOK not in history_path().read_text()
    assert "Moved: 2" in run("history", "--batch", moves[0].batch_id).output

    undone = run("undo", "--batch", moves[0].batch_id, answers="y\n")
    assert undone.exit_code == 0, undone.output
    assert "Restored: 2" in undone.output
    assert {source: source.read_bytes() for source in sources} == source_bytes
    assert all(not move.destination.exists() for move in moves)
    assert isolated_config.read_bytes() == settings


@movement
def test_bulk_practice_exam_review_version_and_history(inbox, tmp_path, terminal):
    config = Config(QUARTER, tmp_path / "organized", courses=["DSC140A"])
    save_config(config)
    source = make_pdf(
        inbox / PRACTICE_FILENAME, [PRACTICE_TASKS], metadata={"/Title": "Homework"}
    )
    folder = config.destination / QUARTER / "DSC140A" / "Exams" / "Exam02"
    folder.mkdir(parents=True)
    existing = make_pdf(folder / "practice.pdf", ["Earlier synthetic revision"])
    version = folder / "practice_v2.pdf"
    before = snapshot(tmp_path)

    preview = run("organize", inbox, "--smart", "--dry-run", answers="bulk\ndone\n")
    assert preview.exit_code == 0, preview.output
    assert "#1 · accepted" in preview.output
    assert "practice_v2.pdf" in preview.output
    assert "Dry run. 1 Ready, 0 excluded." in preview.output
    assert "Move these" not in preview.output
    assert snapshot(tmp_path) == before

    declined = run("organize", inbox, "--smart", answers="bulk\ndone\nn\n")
    assert declined.exit_code == 0, declined.output
    assert "Move these 1 Ready files?" in declined.output
    assert snapshot(tmp_path) == before

    moved = run("organize", inbox, "--smart", answers="bulk\ndone\ny\n")
    assert moved.exit_code == 0, moved.output
    assert moved.output.index("#1 · accepted") < moved.output.index(
        "Move these 1 Ready files?"
    )
    assert "Moved: 1" in moved.output
    assert not source.exists()
    assert version.read_bytes() == before[source.relative_to(tmp_path)]
    assert existing.read_bytes() == before[existing.relative_to(tmp_path)]
    (move,) = read_history(history_path()).moves
    assert (move.source, move.destination, move.status) == (source, version, "moved")

    undo = run("undo", "--dry-run")
    assert undo.exit_code == 0, undo.output
    assert "1 Ready | 0 excluded" in undo.output
    assert version.exists()
    restored = run("undo", answers="y\n")
    assert restored.exit_code == 0, restored.output
    assert "Restored: 1" in restored.output
    assert not version.exists()
    assert source.read_bytes() == before[source.relative_to(tmp_path)]


def test_dry_run_preserves_tree_with_manual_fallback_and_skip(
    inbox, config, terminal, tmp_path
):
    save_config(config)
    write(inbox / "a.txt", f"Homework 4\nDue: Friday\n{TASKS}\n")
    write(inbox / "b.txt", "ineffable matter")
    write(inbox / "nested" / "c.txt", f"{MODEL}\nHomework 9\nDue: Monday\n{TASKS}")
    before = snapshot(tmp_path)
    result = run(
        "organize",
        inbox,
        "--smart",
        "--dry-run",
        "--recursive",
        answers="bulk\ninspect 1\nedit 1\ncourse 1\nsave\nbulk\nskip unresolved\ndone\n",
    )
    assert result.exit_code == 0, result.output
    assert "classification requires" not in result.output
    assert "Homework and assignments #4" in result.output
    assert "Homework04/homework.txt" in result.output
    assert "Homework09/homework.txt" in result.output
    assert "Corrected course" in result.output
    assert "Unresolved recommendations skipped" in result.output
    assert "Dry run. 2 Ready, 1 excluded" in result.output
    assert "Move these" not in result.output
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize(
    ("body", "field"),
    [
        (f"{FUNGI}\nHomework 2", "course"),
        ("Flashcards\nQ: term\nA: definition", "material_type"),
        ("Homework 3\nDue: Thursday", "material_number"),
    ],
)
def test_conflicting_complete_automatic_classifications_are_held(
    inbox, config, terminal, body, field
):
    save_config(config)
    write(inbox / f"{MODEL}_homework2.txt", body)
    result = run(
        "organize",
        inbox,
        "--smart",
        "--dry-run",
        answers="bulk\ninspect 1\nskip unresolved\ndone\n",
    )
    assert result.exit_code == 0, result.output
    assert f"{field}:" in result.output
    assert "conflicting evidence" in result.output
    assert "No eligible complete recommendations accepted" in result.output
    assert "No Ready files" in result.output


def test_insufficient_course_evidence(inbox, config):
    save_config(config)
    source = write(inbox / "unknown.txt", BOOK)
    result = run("recommend", source)
    assert result.exit_code == 0, result.output
    assert "Recommended course: Unresolved" in result.output
    assert "Recommended material type: Textbooks" in result.output
    assert "Provisional standardized destination: Unavailable" in result.output
    assert "Open: course" in result.output
    assert "Reference " in result.output


@pytest.mark.parametrize("stage", ["during review", "after acceptance", "after plan"])
@movement
def test_candidate_changes_are_rejected(inbox, config, terminal, monkeypatch, stage):
    save_config(config)
    source = write(inbox / f"{MODEL}exam2flashcards.txt", "Q: synthetic\nA: fixture")
    commands = iter(("bulk", "done", "y"))

    def answer(prompt):
        command = next(commands)
        if (
            (stage == "during review" and command == "bulk")
            or (stage == "after acceptance" and command == "done")
            or (stage == "after plan" and command == "y")
        ):
            source.write_text("Replacement bytes")
        return command

    monkeypatch.setattr("builtins.input", answer)
    result = run("organize", inbox, "--smart")
    assert result.exit_code == (1 if stage == "after plan" else 0), result.output
    assert source.read_text() == "Replacement bytes"
    assert not config.destination.exists()
    expected = {
        "during review": "Candidate could not be verified",
        "after acceptance": "Source could not be verified after classification acceptance",
        "after plan": "Source changed since classification",
    }
    assert expected[stage] in result.output


@pytest.mark.parametrize("same", [False, True])
def test_destination_changed_after_acceptance(
    inbox, config, terminal, monkeypatch, same
):
    save_config(config)
    source = write(inbox / "handout.txt", f"{MODEL}\nLecture 3\nSlide 1\nSlide 2")
    target = config.destination / QUARTER / MODEL / "Lectures/Lecture03/SLIDES.txt"
    commands = iter(("bulk", "done"))

    def answer(prompt):
        command = next(commands)
        if command == "done":
            write(target, source.read_text() if same else "Different destination bytes")
        return command

    monkeypatch.setattr("builtins.input", answer)
    result = run("organize", inbox, "--smart", "--dry-run")
    assert result.exit_code == 0, result.output
    assert "#1 · accepted" in result.output
    assert "Excluded (Error)" in result.output
    assert "inventory changed" in result.output
    assert "No Ready files" in result.output
    assert source.exists() and target.exists()
    assert not history_path().exists()


@movement
def test_distinct_homework_versions_and_duplicate_in_one_move(inbox, config, terminal):
    save_config(config)
    root = config.destination / QUARTER / MODEL / "Homework/Homework06"
    header = f"{MODEL}\nHomework 6\nDue: Friday\n{TASKS}\n"
    old = write(root / "homework.txt", header + "Original")
    first = write(inbox / "a.txt", header + "Revision one")
    second = write(inbox / "b.txt", header + "Revision two")
    duplicate = write(inbox / "c.txt", old.read_text())
    first_bytes, second_bytes = first.read_bytes(), second.read_bytes()

    result = run("organize", inbox, "--smart", answers="bulk\ndone\ny\n")
    assert result.exit_code == 0, result.output
    assert "Moved: 2" in result.output
    assert "Excluded (Duplicate)" in result.output
    assert duplicate.read_bytes() == old.read_bytes()
    assert (root / "homework_v2.txt").read_bytes() == first_bytes
    assert (root / "homework_v3.txt").read_bytes() == second_bytes
    assert not first.exists() and not second.exists()


@pytest.mark.parametrize(
    "answers",
    [
        "bulk\nq\n",
        "bulk\ndone\nn\n",
        "bulk\ndone\n\n",
        "bulk\ndone\ninvalid\ny\n",
        "bulk\ndone\n",
    ],
)
def test_cancellation_or_invalid_movement_answer(
    inbox, config, terminal, tmp_path, answers
):
    save_config(config)
    write(inbox / f"{MODEL}exam2flashcards.txt", "")
    write(inbox / f"{MODEL} lecture 2.txt", "Standard lecture")
    before = snapshot(tmp_path)
    result = run("organize", inbox, "--smart", answers=answers)
    assert result.exit_code == 0, result.output
    assert "Organization cancelled" in result.output
    assert ("Move these" in result.output) == ("done" in answers)
    assert snapshot(tmp_path) == before


def test_noninteractive_smart_never_accepts_or_moves(inbox, config, tmp_path):
    save_config(config)
    write(inbox / f"{MODEL}exam2flashcards.txt", "")
    write(inbox / f"{MODEL} lecture 2.txt", "Standard lecture")
    before = snapshot(tmp_path)
    result = run("organize", inbox, "--smart", answers="bulk\ndone\ny\n")
    assert result.exit_code == 1, result.output
    assert "Classification approval requires an interactive terminal" in result.output
    assert "Organization cancelled. Approval requires a terminal." in result.output
    assert "#1 · accepted" not in result.output
    assert "Move these" not in result.output
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize("limit", ["MAX_BATCH_CANDIDATES", "MAX_BATCH_INPUT_BYTES"])
def test_aggregate_limits_hold_unexamined_candidates(inbox, config, monkeypatch, limit):
    save_config(config)
    write(inbox / f"{MODEL}_homework1.txt", "abc")
    first = write(inbox / "unresolved.txt", "xyz")
    write(inbox / f"{MODEL} lecture 3.txt", "straightforward")
    monkeypatch.setattr(smart, limit, 1 if limit.endswith("CANDIDATES") else 3)
    inspect = Mock(wraps=recommendation._inspect_candidate)
    monkeypatch.setattr(recommendation, "_inspect_candidate", inspect)
    result = run("scan", inbox, "--smart")
    assert result.exit_code == 0, result.output
    assert (
        "analysis skipped: batch candidate or input-byte limit reached" in result.output
    )
    assert "Ready: 1" in result.output
    assert inspect.call_count == 1
    assert inspect.call_args.args[0] == first


def test_profile_reuse_and_exact_copy_exclusion_under_rebuild_limit(
    inbox, corpus, monkeypatch
):
    save_config(corpus)
    write(corpus.destination / QUARTER / FUNGI / "Textbooks" / "copy.txt", BOOK)
    write(inbox / "a.txt", BOOK + "\nBibliography")
    write(inbox / "b.txt", BOOK + "\nAppendix")
    write(inbox / "c.txt", BOOK)
    monkeypatch.setattr(smart, "MAX_BATCH_PROFILE_BUILDS", 1)
    build = Mock(wraps=recommendation.build_course_profiles)
    predict = Mock(wraps=recommendation.predict_course)
    monkeypatch.setattr(recommendation, "build_course_profiles", build)
    monkeypatch.setattr(recommendation, "predict_course", predict)
    result = run("scan", inbox, "--smart")
    assert result.exit_code == 0, result.output
    assert "batch profile build limit reached" in result.output
    assert build.call_count == 1
    assert predict.call_count == 2
    assert "Ready: 0" in result.output


def test_excluded_sources_are_never_analyzed(inbox, config, monkeypatch):
    save_config(config)
    body = f"{MODEL}\nHomework 2"
    write(inbox / ".hidden.txt", body)
    write(inbox / "not_academic.jpg", body)
    write(inbox / "opaque.docx", body)
    elsewhere = write(inbox.parent / "elsewhere.txt", body)
    (inbox / "symlink.txt").symlink_to(elsewhere)
    os.link(elsewhere, inbox / "hardlink.txt")
    monkeypatch.setattr(
        recommendation, "_inspect_candidate", Mock(side_effect=AssertionError)
    )
    result = run("scan", inbox, "--smart")
    assert result.exit_code == 0, result.output
    assert "Ready: 0" in result.output
    assert "Unsupported: 1" in result.output
    assert "Smart content extraction is unavailable" in result.output
    assert "Smart organization requires a verified single-link source" in result.output
    assert "Classification recommendations" not in result.output


def test_safe_terminal_rendering_and_extraction_failure(inbox, config, terminal):
    save_config(config)
    dangerous = "\x1b]52;marker\x07\u202e"
    source = write(
        inbox / f"[bold]{dangerous}.txt",
        f"{MODEL}\nHomework 2\nPRIVATE_DOCUMENT_SENTENCE",
    )
    source.with_suffix(".pdf").write_bytes(b"malformed PDF PRIVATE_DOCUMENT_SENTENCE")
    for result in (
        run("recommend", source),
        run("scan", inbox, "--smart"),
        run("organize", inbox, "--smart", "--dry-run", answers="bulk\ndone\n"),
    ):
        assert result.exit_code == 0, result.output
        assert "[bold]" in result.output
        assert "\\x1b" in result.output and "\\u202e" in result.output
        assert not any(char in result.output for char in ("\x1b", "\x07", "\u202e"))
        assert "PRIVATE_DOCUMENT_SENTENCE" not in result.output
    assert "extraction failed" in result.output


def test_help_and_legacy_scan_does_not_import_similarity(inbox, config):
    save_config(config)
    assert (
        "read-only classification recommendation" in run("recommend", "--help").output
    )
    for command in ("scan", "organize"):
        help_text = run(command, "--help").output
        for option in (
            "--smart",
            "--interactive",
            "--inspect-content",
            "--check-duplicates",
            "--version-homework",
            "--recursive",
            "--show-pairs",
        ):
            assert option in help_text
    script = """
import sys
from typer.testing import CliRunner
from course_organizer.cli import app
result = CliRunner().invoke(app, ['scan', sys.argv[1], '--check-duplicates', '--version-homework'])
assert result.exit_code == 0, result.output
assert 'course_organizer.similarity' not in sys.modules
assert 'sklearn' not in sys.modules
"""
    process = subprocess.run(
        [sys.executable, "-c", script, str(inbox)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0, process.stderr


@movement
def test_destination_occupied_after_final_plan_is_never_reallocated(
    inbox, config, terminal, monkeypatch
):
    save_config(config)
    source = write(inbox / "handout.txt", f"{MODEL}\nLecture 3\nSlide 1\nSlide 2")
    approved = config.destination / QUARTER / MODEL / "Lectures/Lecture03/slides.txt"
    alternate_case = approved.with_name("SLIDES.txt")
    commands = iter(("accept 1", "done", "y"))

    def answer(prompt):
        command = next(commands)
        if command == "y":
            write(alternate_case, "Racing destination")
        return command

    monkeypatch.setattr("builtins.input", answer)
    result = run("organize", inbox, "--smart")
    assert result.exit_code == 1, result.output
    assert str(approved) in result.output
    assert "inventory changed" in result.output
    assert "Moved: 0" in result.output
    assert source.exists()
    assert alternate_case.read_text() == "Racing destination"
    assert not approved.exists()


def test_distinct_versions_between_two_accepted_recommendations(
    inbox, config, terminal
):
    save_config(config)
    for index in range(2):
        write(
            inbox / f"lecture-copy-{index}.txt",
            f"{MODEL}\nLecture 3\nSlide 1\nSlide 2\nUnique line {index}",
        )
    result = run("organize", inbox, "--smart", "--dry-run", answers="bulk\ndone\n")
    assert result.exit_code == 0, result.output
    assert "Lecture03/slides.txt" in result.output
    assert "Lecture03/slides_v2.txt" in result.output
    assert "Dry run. 2 Ready, 0 excluded." in result.output
    assert not config.destination.exists()


@movement
def test_material_correction_preserves_legacy_classification_in_history(
    inbox, config, terminal
):
    save_config(config)
    source = write(inbox / f"{MODEL}exam2flashcards.txt", "")
    result = run("organize", inbox, "--smart", answers="accept 1\ndone\ny\n")
    assert result.exit_code == 0, result.output
    assert "Changes original type" in result.output
    assert "Moved: 1" in result.output
    intent = json.loads(history_path().read_text().splitlines()[0])
    assert intent["original_classification"]["material_type"] == "Exams"
    assert intent["classification"]["material_type"] == "Flashcards"
    assert intent["classification"]["material_number"] is None
    assert Path(intent["destination"]).read_bytes() == b""
    assert not source.exists()


def test_candidate_replaced_since_scan_does_not_enter_analysis(
    inbox, config, monkeypatch
):
    save_config(config)
    source = write(inbox / "handout.txt", f"{MODEL}\nLecture 3\nSlide 1\nSlide 2")
    original = recommendation.RecommendationEngine.recommend

    def swap(engine, path, **kwargs):
        source.unlink()
        write(source, f"{FUNGI}\nHomework 5\nDue: Friday\n{TASKS}")
        return original(engine, path, **kwargs)

    monkeypatch.setattr(recommendation.RecommendationEngine, "recommend", swap)
    extract = Mock(side_effect=AssertionError("The changed source should not be read"))
    monkeypatch.setattr(recommendation, "extract_document", extract)
    result = run("scan", inbox, "--smart")
    assert result.exit_code == 0, result.output
    assert "candidate changed" in result.output
    assert "Ready: 0" in result.output


def test_smart_preview_destination_column_labels_unapproved_path(inbox, config):
    save_config(config)
    write(inbox / f"{MODEL} homework 3.txt", "Homework 3")
    result = run("scan", inbox, "--smart")
    assert result.exit_code == 0, result.output
    # The summary and the main preview each display the proposal.
    assert result.output.count("Homework03/homework.txt") >= 2
    assert "Ready: 0" in result.output


def test_smart_pdf_limit_skips_before_analysis(inbox, config, monkeypatch):
    save_config(config)
    path = inbox / f"{MODEL} lecture 3.pdf"
    with path.open("wb") as stream:
        stream.truncate(50 * 1024 * 1024 + 1)
    inspect = Mock(side_effect=AssertionError("Oversize PDF should be skipped"))
    monkeypatch.setattr(recommendation, "_inspect_candidate", inspect)
    result = run("scan", inbox, "--smart")
    assert result.exit_code == 0, result.output
    assert "per-file byte limit" in result.output
    assert "Ready: 0" in result.output
    inspect.assert_not_called()


def test_smart_scan_recommends_large_pdf_without_movement(inbox, config):
    save_config(config)
    source = make_pdf(
        inbox / "packet.pdf",
        [
            f"{MODEL}: Data Analysis\nAvery Smith\nExample University\nFall 2096\nLecture 03 | Part 1"
        ],
        attachment_size=29 * 1024 * 1024,
    )
    result = run("scan", inbox, "--smart")
    assert result.exit_code == 0, result.output
    assert "Lecture slides #3" in result.output
    assert "Lecture03/slides.pdf" in result.output
    assert "Ready: 0" in result.output
    assert source.is_file()
    assert not config.destination.exists()


def test_pending_recommendation_does_not_stale_a_batch_only_collision(inbox, config):
    from io import StringIO

    from rich.console import Console

    from course_organizer.scanner import ScanStatus, scan_directory

    ready = inbox / f"{MODEL} Lecture 4.pdf"
    pending = inbox / f"{MODEL} Lecture 4 backup.pdf"
    make_pdf(ready, [f"{MODEL}\nLecture 4\nSlide 1\nSlide 2"])
    make_pdf(pending, [f"{MODEL}\nLecture 4\nSlide 1\nSlide 3"])
    scan = scan_directory(inbox, config, snapshot_versions=True)
    assert all(entry.status is ScanStatus.COLLISION for entry in scan.entries)

    reviewed = smart.smart_scan(
        scan,
        config,
        console=Console(file=StringIO()),
        review=False,
        interactive=False,
        read=lambda _: pytest.fail("Unexpected input"),
    )
    by_path = {entry.source_path: entry for entry in reviewed.entries}
    assert by_path[ready].status is ScanStatus.READY
    assert by_path[ready].relative_destination.name == "slides.pdf"
    assert by_path[pending].status is ScanStatus.NEEDS_REVIEW
    assert not config.destination.exists()


def test_accepted_lecture_copies_and_distinct_versions(inbox, config, terminal):
    save_config(config)
    common = f"{MODEL}\nLecture 3\nSlide 1\nSlide 2"
    write(inbox / "a.txt", common)
    write(inbox / "b.txt", common)
    write(inbox / "c.txt", common + "\nA distinct revision")
    result = run("organize", inbox, "--smart", "--dry-run", answers="bulk\ndone\n")
    assert result.exit_code == 0, result.output
    assert "Lecture03/slides.txt" in result.output
    assert "Lecture03/slides_v2.txt" in result.output
    assert "Excluded (Duplicate)" in result.output
    assert "Dry run. 2 Ready, 1 excluded." in result.output


@pytest.mark.parametrize("dry_run", [True, pytest.param(False, marks=movement)])
def test_content_lecture_part_reaches_the_approved_path(
    inbox, config, terminal, dry_run
):
    save_config(config)
    make_pdf(
        inbox / "packet (8).pdf", [f"{MODEL}\nLecture 03 | Part 2\nSlide 1\nSlide 2"]
    )
    args = ["--dry-run"] if dry_run else []
    answers = "bulk\ndone\n" if dry_run else "edit 1\npart 2\nsave\ndone\ny\n"
    result = run("organize", inbox, "--smart", *args, answers=answers)
    assert result.exit_code == 0, result.output
    assert "Lecture03/slides_part02.pdf" in result.output
    if dry_run:
        assert "Dry run. 1 Ready, 0 excluded." in result.output
    else:
        assert "Moved: 1" in result.output
        path = history_path()
        intent = json.loads(path.read_text().splitlines()[0])
        assert intent["classification"]["lecture_part"] == 2
        assert "lecture part" in intent["manual_fields"]
        (move,) = read_history(path).moves
        assert move.destination.name == "slides_part02.pdf"


def test_conflicting_explicit_lecture_parts_require_review(inbox, config, terminal):
    save_config(config)
    make_pdf(
        inbox / f"{MODEL} Lecture 03 Part 1.pdf",
        [f"{MODEL}\nLecture 03 | Part 2\nSlide 1\nSlide 2"],
    )
    result = run("organize", inbox, "--smart", "--dry-run", answers="bulk\ndone\n")
    assert result.exit_code == 0, result.output
    assert "lecture_part" in result.output
    assert "Dry run. 0 Ready, 1 excluded." in result.output
