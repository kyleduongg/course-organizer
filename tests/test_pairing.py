"""Read-only lecture inventories and finalized pairing projections."""

from dataclasses import replace
from pathlib import Path

import pytest

from course_organizer import pairing
from course_organizer.config import Config
from course_organizer.pairing import (
    LectureKey,
    PairingStatus,
    inventory_lectures,
    project_lectures,
)
from course_organizer.scanner import ScanStatus, scan_directory


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(
        "fall2026",
        tmp_path / "Academic",
        quarters={"fall2026": ["DSC140A", "COGS109"], "winter2027": ["DSC140A"]},
    )


def put(path: Path, data: bytes = b"synthetic") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_existing_inventory_by_course_quarter_and_numeric_order(config):
    root = config.destination
    fall = root / "fall2026"
    dsc = fall / "DSC140A/Lectures"
    slides = put(dsc / "Lecture08/slides.pptx")
    transcript = put(dsc / "Lecture08/transcript.docx")
    put(dsc / "Lecture100/slides.md")
    put(dsc / "Lecture10/transcript.pdf")
    put(fall / "COGS109/Lectures/Lecture08/transcript.txt")
    put(root / "winter2027/DSC140A/Lectures/Lecture08/slides.pdf")

    report = inventory_lectures(config)
    assert [(row.key, row.existing_status) for row in report.lectures] == [
        (LectureKey("fall2026", "COGS109", 8), PairingStatus.MISSING_SLIDES),
        (LectureKey("fall2026", "DSC140A", 8), PairingStatus.PAIRED),
        (LectureKey("fall2026", "DSC140A", 10), PairingStatus.MISSING_SLIDES),
        (LectureKey("fall2026", "DSC140A", 100), PairingStatus.MISSING_TRANSCRIPT),
    ]
    assert report.lectures[1].existing_slides == (slides,)
    assert report.lectures[1].existing_transcripts == (transcript,)
    winter = inventory_lectures(config, quarter="winter2027", course="dsc 140a")
    assert len(winter.lectures) == 1
    assert winter.lectures[0].key == LectureKey("winter2027", "DSC140A", 8)
    assert winter.lectures[0].existing_status is PairingStatus.MISSING_TRANSCRIPT
    assert config.active_quarter == "fall2026"


def test_missing_and_empty_inventory_ignores_unrelated_paths(config):
    root = config.destination
    assert not inventory_lectures(config).lectures
    assert not root.exists()
    dsc = root / "fall2026/DSC140A"
    (dsc / "Lectures/Lecture08").mkdir(parents=True)
    for rel in (
        "Lectures/.Lecture09/slides.pdf",
        "Lectures/Lecture8/slides.pdf",
        "Lectures/Lecture0008/slides.pdf",
        "Lectures/Lecture00/slides.pdf",
        "Lectures/LectureX/slides.pdf",
        "Lectures/Lecture08/.slides.pdf",
        "Lectures/Lecture08/unrelated.mp3",
        "Lectures/Lecture08/nested/slides.pdf",
        "Homework/Lecture08/slides.pdf",
        "../UNREG1/Lectures/Lecture09/slides.pdf",
    ):
        put(dsc / rel)
    report = inventory_lectures(config)
    assert not report.lectures
    assert not report.issues


@pytest.mark.parametrize("stem", ["slides", "transcript"])
def test_multiple_role_candidates_including_case_variants(config, stem):
    lecture = config.destination / "fall2026/DSC140A/Lectures/Lecture08"
    first = put(lecture / f"{stem}.pdf")
    second = put(lecture / f"{stem.upper()}.PDF")
    if first.samefile(second):
        pytest.skip("requires a case-sensitive filesystem")
    third = put(lecture / f"{stem}.md")
    (row,) = inventory_lectures(config).lectures
    assert row.existing_status is PairingStatus.REVIEW
    assert set(row.existing_slides or row.existing_transcripts) == {
        first,
        second,
        third,
    }
    assert "Multiple" in row.issues[0].explanation


def test_unsupported_extensions_and_symbolic_links(config, tmp_path):
    base = config.destination / "fall2026/DSC140A/Lectures"
    outside = put(tmp_path / "outside/slides.pdf")
    unsupported = put(base / "Lecture08/transcript.mp3")
    link = unsupported.with_name("slides.pdf")
    link.symlink_to(outside)
    (base / "Lecture09").symlink_to(outside.parent, target_is_directory=True)
    first, second = inventory_lectures(config).lectures
    assert first.existing_status is second.existing_status is PairingStatus.REVIEW
    assert not first.existing_slides and not second.existing_slides
    assert {issue.path for issue in first.issues} == {link, unsupported}
    assert "Unsupported" in next(
        issue.explanation for issue in first.issues if issue.path == unsupported
    )


@pytest.mark.parametrize("component", ["root", "quarter", "course", "Lectures"])
def test_unsafe_parent(config, tmp_path, component):
    root = config.destination
    path = {
        "root": root,
        "quarter": root / "fall2026",
        "course": root / "fall2026/DSC140A",
        "Lectures": root / "fall2026/DSC140A/Lectures",
    }[component]
    path.parent.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    path.symlink_to(outside, target_is_directory=True)
    rel = (root / "fall2026/DSC140A/Lectures/Lecture08/slides.pdf").relative_to(path)
    put(outside / rel)
    report = inventory_lectures(config)
    assert not report.lectures
    assert report.issues
    assert any(
        "Unsafe" in issue.explanation or "symbolic links" in issue.explanation
        for issue in report.issues
    )


@pytest.mark.parametrize("component", ["course", "lecture"])
def test_case_insensitive_directory_ambiguities(config, component):
    course = config.destination / "fall2026/DSC140A"
    lecture = course / "Lectures/Lecture08"
    put(lecture / "slides.pdf")
    path = course if component == "course" else lecture
    variant = path.with_name(path.name.lower())
    if variant.exists():
        pytest.skip("requires a case-sensitive filesystem")
    variant.mkdir()
    report = inventory_lectures(config)
    if component == "course":
        assert not report.lectures
        assert "ambiguity" in report.issues[0].explanation
    else:
        (row,) = report.lectures
        assert row.existing_status is PairingStatus.REVIEW
        assert not row.existing_slides


def test_inaccessible_files_and_directories(config, monkeypatch):
    base = config.destination / "fall2026/DSC140A/Lectures"
    unreadable = put(base / "Lecture08/slides.pdf")
    denied = base / "Lecture09"
    denied.mkdir()
    open_candidate = pairing.open_regular_candidate
    children = pairing._children

    def inaccessible_file(parent, name):
        if name == unreadable.name:
            raise PermissionError("permission denied")
        return open_candidate(parent, name)

    def inaccessible_directory(path):
        if path == denied:
            raise PermissionError("permission denied")
        return children(path)

    monkeypatch.setattr(pairing, "open_regular_candidate", inaccessible_file)
    monkeypatch.setattr(pairing, "_children", inaccessible_directory)
    monkeypatch.setattr(pairing.os, "access", lambda *args: False)
    rows = inventory_lectures(config).lectures
    assert [row.existing_status for row in rows] == [PairingStatus.REVIEW] * 2
    assert [row.issues[0].path for row in rows] == [unreadable, denied]


@pytest.mark.parametrize("existing", [None, "slides.pdf", "transcript.txt"])
def test_projected_pair_reuses_destination_rules(config, tmp_path, existing):
    source = tmp_path / "source"
    source.mkdir()
    dest = config.destination / "fall2026/DSC140A/Lectures/Lecture08"
    if existing:
        put(dest / existing)
    if existing != "slides.pdf":
        put(source / "DSC140A-Lecture8 (1).pdf")
    if existing != "transcript.txt":
        put(source / "en-Lecture 8 - November 16th 2026 - DSC 140A.txt")
    put(source / "Lecture 8.pdf")  # No reliable course.
    scan = scan_directory(source, config)
    (row,) = project_lectures(config, scan.entries).lectures
    assert row.projected_status is PairingStatus.PAIRED
    assert (
        row.existing_status
        is {
            None: None,
            "slides.pdf": PairingStatus.MISSING_TRANSCRIPT,
            "transcript.txt": PairingStatus.MISSING_SLIDES,
        }[existing]
    )
    assert row.existing_slides + row.proposed_slides == (dest / "slides.pdf",)
    assert row.existing_transcripts + row.proposed_transcripts == (
        dest / "transcript.txt",
    )
    assert not row.excluded
    assert not (
        dest / ("transcript.txt" if existing == "slides.pdf" else "slides.pdf")
    ).exists()


@pytest.mark.parametrize(
    "status", [status for status in ScanStatus if status is not ScanStatus.READY]
)
def test_excluded_entries_never_supply_projected_availability(config, tmp_path, status):
    source = put(tmp_path / "source/DSC140A transcript lecture 8.txt").parent
    put(config.destination / "fall2026/DSC140A/Lectures/Lecture08/slides.pdf")
    (entry,) = scan_directory(source, config).entries
    excluded = replace(entry, status=status)
    (row,) = project_lectures(config, (excluded,)).lectures
    assert row.existing_status is PairingStatus.MISSING_TRANSCRIPT
    assert row.projected_status is not PairingStatus.PAIRED
    assert not row.proposed_transcripts
    assert row.excluded == (excluded,)


def test_proposal_from_another_quarter_does_not_pair(config, tmp_path):
    source = put(tmp_path / "source/DSC140A transcript lecture 8.txt").parent
    put(config.destination / "fall2026/DSC140A/Lectures/Lecture08/slides.pdf")
    winter = Config("winter2027", config.destination, quarters=config.quarters)
    (row,) = project_lectures(config, scan_directory(source, winter).entries).lectures
    assert row.projected_status is PairingStatus.MISSING_TRANSCRIPT


def test_multiple_ready_extensions_are_ambiguous(config, tmp_path):
    source = put(tmp_path / "source/DSC140A lecture 8.pdf").parent
    put(source / "DSC140A lecture 8.pptx")
    put(source / "DSC140A transcript lecture 8.txt")
    scan = scan_directory(source, config)
    assert all(entry.status is ScanStatus.READY for entry in scan.entries)
    (row,) = project_lectures(config, scan.entries).lectures
    assert row.projected_status is PairingStatus.REVIEW
    assert len(row.proposed_slides) == 2


def test_duplicate_and_different_content_collisions(config, tmp_path):
    root = config.destination / "fall2026/DSC140A/Lectures"
    put(root / "Lecture08/slides.pdf", b"matching slides")
    put(root / "Lecture09/slides.pdf")
    source = put(tmp_path / "source/DSC140A lecture 8.pdf", b"matching slides").parent
    put(source / "DSC140A transcript lecture 8.txt")
    put(source / "DSC140A transcript lecture 9.txt", b"version A")
    put(source / "DSC140A transcript lecture 9 (1).txt", b"version B")
    scan = scan_directory(source, config, check_duplicates=True)
    eight, nine = project_lectures(config, scan.entries).lectures
    assert eight.existing_status is PairingStatus.MISSING_TRANSCRIPT
    assert eight.projected_status is PairingStatus.PAIRED
    (duplicate,) = eight.excluded
    assert duplicate.status is ScanStatus.DUPLICATE and duplicate.duplicate_evidence
    assert not eight.proposed_slides
    assert nine.projected_status is PairingStatus.REVIEW
    assert not nine.proposed_transcripts
    assert all(entry.status is ScanStatus.COLLISION for entry in nine.excluded)
    assert all("contents differ" in entry.explanation for entry in nine.excluded)
