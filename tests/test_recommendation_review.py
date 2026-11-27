"""Interactive recommendation review using only synthetic files and terminal input."""

from dataclasses import replace
from io import StringIO
from unittest.mock import Mock

import pytest
from rich.console import Console
from test_recommendation import BOOK, FUNGI, MODEL, QUARTER, config, corpus, write

from course_organizer.classifier import MaterialType as Kind
from course_organizer.manual import (
    MATERIAL_TYPES,
    ManualDecision,
    apply_manual_decision,
)
from course_organizer.organizer import build_plan
from course_organizer.recommendation import RecommendationStatus as Status
from course_organizer.recommendation import recommend_file
from course_organizer.recommendation_review import ReviewStatus, review_recommendations
from course_organizer.scanner import (
    ScanStatus,
    finalize_scan,
    propose_destination,
    scan_directory,
)

# Fixtures used transitively by corpus.
__all__ = ["config", "corpus"]


def run_review(config, results, *commands, interactive=True):
    stream = StringIO()
    console = Console(file=stream, width=260, force_terminal=False)
    read = Mock(side_effect=commands)
    reviewed = review_recommendations(
        results, config, console=console, read=read, interactive=interactive
    )
    return reviewed, stream.getvalue(), read


def kind_command(kind):
    return f"type {MATERIAL_TYPES.index(kind) + 1}"


def homework(tmp_path, config):
    return recommend_file(write(tmp_path / f"{MODEL}_hw2.txt", ""), config)


def test_consolidated_review_and_bulk_acceptance(tmp_path, config):
    first = homework(tmp_path, config)
    correction = recommend_file(
        write(tmp_path / f"{MODEL}exam2flashcards.txt", ""), config
    )
    partial = recommend_file(write(tmp_path / "homework3.txt", ""), config)
    conflict = recommend_file(
        write(tmp_path / f"{MODEL}_hw4.txt", "Homework 5\nDue: Thursday"), config
    )
    assert partial.status is Status.PARTIAL
    assert conflict.status is Status.CONFLICTING_EVIDENCE

    reviewed, output, read = run_review(
        config, [first, correction, partial, conflict], "bulk", "done"
    )

    assert read.call_count == 2
    assert [item.status for item in reviewed.decisions] == [
        ReviewStatus.ACCEPTED,
        ReviewStatus.ACCEPTED,
        ReviewStatus.UNRESOLVED,
        ReviewStatus.UNRESOLVED,
    ]
    assert output.count("Classification recommendations") == 1
    for result in (first, correction, partial, conflict):
        assert result.original_classification.original_filename in output
    assert "Provisional destination" in output
    assert "Homework02/homework.txt" in output
    assert "filename" in output
    assert "Changes original" in output
    assert "material_number: 4, 5" in output
    accepted = reviewed.decisions[1]
    assert accepted.original_classification.material_type is Kind.EXAM
    assert accepted.accepted.classification.material_type is Kind.FLASHCARDS
    assert accepted.accepted.corrections == ManualDecision()


def test_individual_accept_and_inspect_similarity(tmp_path, corpus):
    result = recommend_file(write(tmp_path / "Foundations.txt", BOOK), corpus)
    reviewed, output, _ = run_review(corpus, [result], "inspect 1", "accept 1", "")
    assert (
        reviewed.decisions[0].accepted.classification == result.proposed_classification
    )
    assert reviewed.decisions[0].status is ReviewStatus.ACCEPTED
    assert "Course similarity rankings" in output
    assert MODEL in output and FUNGI in output
    assert "Material evidence" in output
    assert "structure" in output
    assert "Extraction: success" in output
    assert BOOK not in output


def test_correct_populated_course(tmp_path, config):
    result = homework(tmp_path, config)
    reviewed, _, _ = run_review(config, [result], "edit 1", "course 2", "save", "")
    decision = reviewed.decisions[0]
    assert decision.status is ReviewStatus.EDITED
    assert decision.original_classification.course_code == MODEL
    assert decision.accepted.classification.course_code == FUNGI
    assert decision.accepted.classification.material_number == 2
    assert decision.accepted.corrections == ManualDecision(course_code=FUNGI)


def test_correct_populated_type_and_discard_old_number(tmp_path, config):
    reviewed, output, _ = run_review(
        config,
        [homework(tmp_path, config)],
        "edit 1",
        kind_command(Kind.SYLLABUS),
        "number 2",
        "save",
        "",
    )
    decision = reviewed.decisions[0]
    assert decision.original_classification.material_number == 2
    assert decision.accepted.classification.material_type is Kind.SYLLABUS
    assert decision.accepted.classification.material_number is None
    assert decision.accepted.corrections == ManualDecision(material_type=Kind.SYLLABUS)
    assert "Select a material type that uses a number first" in output


def test_numbered_category_change_requires_new_number(tmp_path, config):
    reviewed, output, _ = run_review(
        config,
        [homework(tmp_path, config)],
        "edit 1",
        "number 7",
        kind_command(Kind.LECTURE),
        "save",
        "number 9",
        "save",
        "",
    )
    accepted = reviewed.decisions[0].accepted
    assert "Material number is missing or ambiguous" in output
    assert accepted.classification.material_type is Kind.LECTURE
    assert accepted.classification.material_number == 9
    assert accepted.corrections == ManualDecision(
        material_type=Kind.LECTURE, material_number=9
    )


def test_correct_populated_number(tmp_path, config):
    reviewed, _, _ = run_review(
        config, [homework(tmp_path, config)], "edit 1", "number 3", "save", ""
    )
    decision = reviewed.decisions[0]
    assert decision.original_classification.material_number == 2
    assert decision.accepted.classification.material_number == 3
    assert decision.accepted.corrections == ManualDecision(material_number=3)


@pytest.mark.parametrize("conflicting", [False, True])
def test_supply_only_unresolved_course(tmp_path, config, conflicting):
    name = f"{MODEL}_hw2.txt" if conflicting else "homework2.txt"
    path = write(tmp_path / name, f"{FUNGI}\nHomework 2" if conflicting else "")
    result = recommend_file(path, config)
    assert result.status is (
        Status.CONFLICTING_EVIDENCE if conflicting else Status.PARTIAL
    )
    reviewed, output, _ = run_review(
        config, [result], "inspect 1", "accept 1", "edit 1", "course 2", "save", ""
    )
    assert "Open: course" in output
    assert "Only complete, unconflicted" in output
    accepted = reviewed.decisions[0].accepted
    assert accepted.classification.material_type is Kind.HOMEWORK
    assert accepted.classification.material_number == 2
    assert accepted.corrections == ManualDecision(course_code=FUNGI)


def test_invalid_course_type_and_number_are_rejected(tmp_path, config):
    reviewed, output, _ = run_review(
        config,
        [homework(tmp_path, config)],
        "yes",
        "accept 2",
        "edit 1",
        "course ZORI221",
        "course 3",
        "type 0",
        "number 1000",
        "number -3",
        "save",
        "",
        "",
    )
    assert reviewed.decisions[0].status is ReviewStatus.UNRESOLVED
    assert "valid file number" in output
    assert "active-quarter list" in output
    assert "Select a material type from the list" in output
    assert "positive integer" in output
    assert "ZORI221" not in output


def test_skip_single_and_all_unresolved(tmp_path, config):
    items = [
        homework(tmp_path, config),
        recommend_file(write(tmp_path / "homework3.txt", ""), config),
        recommend_file(write(tmp_path / "notes.txt", "grocery list"), config),
        recommend_file(write(tmp_path / f"{MODEL}_hw4.txt", ""), config),
    ]
    assert items[2].status is Status.INSUFFICIENT_EVIDENCE
    reviewed, _, read = run_review(
        config, items, "skip 1", "skip unresolved", "bulk", "done"
    )
    assert [item.status for item in reviewed.decisions] == [
        ReviewStatus.SKIPPED,
        ReviewStatus.SKIPPED,
        ReviewStatus.SKIPPED,
        ReviewStatus.ACCEPTED,
    ]
    assert read.call_count == 4


@pytest.mark.parametrize("stop", ["q", EOFError(), KeyboardInterrupt(), OSError()])
def test_cancel_discards_pending_and_previous_approvals(tmp_path, config, stop):
    reviewed, output, _ = run_review(config, [homework(tmp_path, config)], "bulk", stop)
    assert reviewed.cancelled
    assert reviewed.decisions[0].status is ReviewStatus.CANCELLED
    assert reviewed.decisions[0].accepted is None
    assert "review cancelled" in output


def test_cancel_inside_edit_discards_draft(tmp_path, config):
    reviewed, _, _ = run_review(
        config, [homework(tmp_path, config)], "edit 1", "course 2", "q"
    )
    assert reviewed.cancelled
    assert reviewed.decisions[0].accepted is None


@pytest.mark.parametrize("interactive", [False, None])
def test_noninteractive_never_reads(tmp_path, config, monkeypatch, interactive):
    monkeypatch.setattr("sys.stdin", StringIO("bulk\n"))
    reviewed, output, read = run_review(
        config, [homework(tmp_path, config)], interactive=interactive
    )
    read.assert_not_called()
    assert "requires an interactive terminal" in output
    assert reviewed.decisions[0].status is ReviewStatus.UNRESOLVED


@pytest.mark.parametrize("command", ["bulk", "accept 1", "save"])
@pytest.mark.parametrize("change", ["rewrite", "replace", "link"])
def test_change_after_review_starts_requires_fresh_analysis(
    tmp_path, config, command, change
):
    result = homework(tmp_path, config)
    path = result.candidate_path
    commands = iter(
        ["edit 1", "number 3", "save", "done"]
        if command == "save"
        else [command, "done"]
    )

    def read(_prompt):
        answer = next(commands)
        if answer == command:
            if change == "rewrite":
                path.write_text("Changed", encoding="utf-8")
            elif change == "replace":
                write(tmp_path / "replacement", "").replace(path)
            else:
                path.unlink()
                path.symlink_to(write(tmp_path / "target.txt", ""))
        return answer

    stream = StringIO()
    reviewed = review_recommendations(
        [result], config, read=read, interactive=True, console=Console(file=stream)
    )
    decision = reviewed.decisions[0]
    assert decision.status is ReviewStatus.UNRESOLVED
    assert decision.recommendation_status is Status.CANDIDATE_CHANGED
    assert decision.accepted is None
    assert "Run fresh analysis" in stream.getvalue()


def test_digest_is_verified_even_with_current_snapshot(tmp_path, config):
    result = replace(homework(tmp_path, config), candidate_content_identity="wrong")
    reviewed, _, _ = run_review(config, [result], "bulk", "")
    assert reviewed.decisions[0].recommendation_status is Status.CANDIDATE_CHANGED


def test_failed_unsupported_unsafe_and_insufficient_cannot_be_edited_or_accepted(
    tmp_path, config
):
    target = write(tmp_path / f"{MODEL}_hw2.txt", "")
    link = tmp_path / f"{MODEL}_hw3.txt"
    link.symlink_to(target)
    results = [
        recommend_file(write(tmp_path / f"{MODEL}_hw4.zip", ""), config),
        recommend_file(link, config),
        recommend_file(tmp_path / f"{MODEL}_hw5.txt", config),
        recommend_file(write(tmp_path / "receipt.txt", "grocery list"), config),
    ]
    statuses = [
        Status.UNSUPPORTED,
        Status.UNSAFE_PATH,
        Status.EXTRACTION_FAILED,
        Status.INSUFFICIENT_EVIDENCE,
    ]
    assert [item.status for item in results] == statuses
    reviewed, output, _ = run_review(
        config, results, "bulk", *(f"edit {i}" for i in range(1, 5)), "done"
    )
    assert all(item.status is ReviewStatus.UNRESOLVED for item in reviewed.decisions)
    assert output.count("unavailable for editing") == 4


def test_markup_and_terminal_controls_are_literal(tmp_path, config):
    result = recommend_file(
        write(tmp_path / f"{MODEL}_hw2_[bold]\x1b[31m\n\u202e.txt", ""), config
    )
    result = replace(result, explanations=("[italic]\x1b]0;unsafe\x07",))
    _, output, _ = run_review(config, [result], "inspect 1", "")
    assert "[bold]" in output and "[italic]" in output
    assert "\\x1b" in output and "\\n" in output and "\\u202e" in output
    assert "\x1b" not in output and "\x07" not in output and "\u202e" not in output


def test_review_read_only_and_compatible_with_scanner_and_manual_interfaces(
    tmp_path, config, monkeypatch
):
    monkeypatch.setenv("COURSE_ORGANIZER_CONFIG", str(tmp_path / "settings.json"))
    path = write(tmp_path / "incoming" / "homework2.txt", "")
    result = recommend_file(path, config)
    scan = scan_directory(path.parent, config)
    before = {
        item: item.read_bytes() if item.is_file() else None
        for item in tmp_path.rglob("*")
    }

    reviewed, output, _ = run_review(
        config, [result], "edit 1", "course 1", "save", "done"
    )
    accepted = reviewed.decisions[0].accepted
    original = scan.entries[0]
    assert accepted.source_path == original.source_path
    assert accepted.source_identity == original.source_identity
    manual_entry = apply_manual_decision(
        original, accepted.corrections, config, scan.source_directory
    )
    proposed = propose_destination(original, accepted.classification, config)
    assert proposed.classification == manual_entry.classification
    assert proposed.relative_destination == manual_entry.relative_destination
    assert proposed.relative_destination.parts[0] == QUARTER
    updated = finalize_scan(
        scan.source_directory,
        [proposed],
        scan.summary.files_examined,
        duplicate_config=config,
        version_config=config,
    )
    plan = build_plan(replace(updated, root_identity=scan.root_identity), config)
    assert plan.entries[0].status is ScanStatus.READY
    assert "File movement requires separate authorization" in output
    assert not hasattr(accepted, "move_authorized")
    assert {
        item: item.read_bytes() if item.is_file() else None
        for item in tmp_path.rglob("*")
    } == before


def test_filename_only_recommendation_without_content_snapshot_is_excluded(
    tmp_path, config
):
    result = recommend_file(write(tmp_path / f"{MODEL}_hw2.docx", ""), config)
    assert result.status is Status.COMPLETE
    reviewed, output, _ = run_review(config, [result], "bulk", "accept 1", "edit 1", "")
    assert reviewed.decisions[0].accepted is None
    assert "Content format unsupported for recommendation review" in output
