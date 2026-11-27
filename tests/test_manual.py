"""Interactive decisions and read-only scan updates."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from test_content import make_pdf

from course_organizer.classifier import MaterialType
from course_organizer.config import Config
from course_organizer.file_classifier import DetectionSource
from course_organizer.manual import ManualDecision, apply_manual_decision, review_scan
from course_organizer.scanner import ScanStatus, scan_directory


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(
        "fall2026",
        tmp_path / "Academic",
        quarters={"fall2026": ["DSC140A", "COGS109"], "winter2027": ["MATH18"]},
    )


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "source"
    path.mkdir()
    return path


@pytest.mark.parametrize(
    "name,inspect,source_type",
    [
        ("lecture 7.pdf", False, DetectionSource.UNRESOLVED),
        ("DSC140A COGS109 lecture 7.pdf", False, DetectionSource.AMBIGUOUS),
        ("DSC140A lecture 7.pdf", True, DetectionSource.AMBIGUOUS),
    ],
)
def test_choose_course(
    source: Path, config: Config, name: str, inspect: bool, source_type: DetectionSource
) -> None:
    path = make_pdf(source / name, ["COGS109"])
    before = path.read_bytes()
    initial = scan_directory(source, config, inspect_content=inspect)
    entry = initial.entries[0]
    read, write = Mock(side_effect=["0", "3", "MATH18", "2"]), Mock()
    reviewed = review_scan(initial, config, read=read, write=write)
    resolved = reviewed.entries[0]

    assert entry.detection_source is source_type
    assert entry.classification and not entry.classification.complete
    assert resolved.detection_source is DetectionSource.MANUAL
    assert resolved.manual_fields == ("course",)
    assert resolved.automatic_evidence is entry.automatic_evidence
    assert resolved.classification and resolved.classification.complete
    assert resolved.classification.explanation is None
    assert resolved.classification.original_filename == name
    assert resolved.classification.extension == ".pdf"
    assert resolved.classification.material_number == 7
    assert resolved.classification.material_type is MaterialType.LECTURE
    assert resolved.relative_destination == Path(
        "fall2026/COGS109/Lectures/Lecture07/slides.pdf"
    )
    assert resolved.status is ScanStatus.READY
    shown = "\n".join(call.args[0] for call in write.call_args_list)
    assert name in shown and "MATH18" not in shown
    assert shown.count("Enter a selection from 1 to 2") == 3
    assert all("Select course" in call.args[0] for call in read.call_args_list)
    if inspect:
        assert "Filename course evidence: DSC140A" in shown
        assert resolved.automatic_evidence and resolved.automatic_evidence.content
        assert resolved.automatic_evidence.content.matches == ("COGS109",)
    assert path.read_bytes() == before
    assert not config.destination.exists()


def test_material_and_required_number(source: Path, config: Config) -> None:
    (source / "DSC140A 2026-11-26 draft 2.md").touch()
    read = Mock(
        side_effect=["14", "oops", "3", "0", "-2", "1.5", "1000", "2026", "999"]
    )
    write = Mock()
    reviewed = review_scan(
        scan_directory(source, config), config, read=read, write=write
    )
    entry = reviewed.entries[0]

    assert entry.manual_fields == ("material type", "material number")
    assert entry.detection_source is DetectionSource.FILENAME
    assert entry.relative_destination == Path(
        "fall2026/DSC140A/Homework/Homework999/homework.md"
    )
    prompts = [call.args[0] for call in read.call_args_list]
    assert all("Select material type" in prompt for prompt in prompts[:3])
    assert all("Material number" in prompt for prompt in prompts[3:])
    assert sum("positive integer" in call.args[0] for call in write.call_args_list) == 5
    assert all("13. Unknown" not in call.args[0] for call in write.call_args_list)


@pytest.mark.parametrize(
    "answer,stem,fields",
    [
        ("", "Recall_notes", ("material type",)),
        ("004", "Lecture04", ("material type", "material number")),
    ],
)
def test_flashcards(
    source: Path, config: Config, answer: str, stem: str, fields: tuple[str, ...]
) -> None:
    (source / "DSC140A Recall notes.TXT").touch()
    scanned = scan_directory(source, config)
    reviewed = review_scan(
        scanned, config, read=Mock(side_effect=["8", answer]), write=Mock()
    )
    entry = reviewed.entries[0]
    assert entry.manual_fields == fields
    assert entry.relative_destination == Path(f"fall2026/DSC140A/Flashcards/{stem}.txt")
    assert entry.classification and entry.classification.original_filename.endswith(
        ".TXT"
    )


def test_category_change_requires_new_number(source: Path, config: Config) -> None:
    (source / "lecture 7.txt").touch()
    entry = scan_directory(source, config).entries[0]
    with pytest.raises(ValueError, match="number is missing"):
        apply_manual_decision(
            entry, ManualDecision("DSC140A", MaterialType.HOMEWORK), config, source
        )
    resolved = apply_manual_decision(
        entry, ManualDecision("DSC140A", MaterialType.HOMEWORK, 2), config, source
    )
    assert resolved.relative_destination == Path(
        "fall2026/DSC140A/Homework/Homework02/homework.txt"
    )


def test_empty_active_quarter(source: Path, config: Config) -> None:
    (source / "MATH18 lecture 7.txt").touch()
    config.quarters["fall2026"].clear()
    scanned = scan_directory(source, config)
    read, write = Mock(), Mock()
    assert review_scan(scanned, config, read=read, write=write) == scanned
    read.assert_not_called()
    assert "course-organizer course add" in write.call_args.args[0]


@pytest.mark.parametrize("ending", ["q", EOFError(), KeyboardInterrupt(), OSError()])
def test_skip_and_stop(
    source: Path, config: Config, ending: str | BaseException
) -> None:
    for title in ("a", "b", "c", "d"):
        (source / f"{title} lecture 7.txt").touch()
    scanned = scan_directory(source, config)
    write = Mock()
    reviewed = review_scan(
        scanned, config, read=Mock(side_effect=["s", "1", ending]), write=write
    )
    assert reviewed.entries[0] == scanned.entries[0]
    assert reviewed.entries[1].status is ScanStatus.READY
    assert reviewed.entries[2:] == scanned.entries[2:]
    assert reviewed.summary.counts[ScanStatus.NEEDS_REVIEW] == 3
    assert reviewed.summary.counts[ScanStatus.READY] == 1
    assert "stopped" in write.call_args.args[0]


def test_ineligible_files_are_skipped(source: Path, config: Config) -> None:
    for name in ("DSC140A lecture 5.txt", "lecture 5.exe", ".lecture 5.txt"):
        (source / name).touch()
    (config.destination / "fall2026").mkdir(parents=True)
    (config.destination / "fall2026/DSC140A").touch()
    scanned = scan_directory(source, config)
    assert {entry.status for entry in scanned.entries} == {
        ScanStatus.ERROR,
        ScanStatus.SKIPPED,
        ScanStatus.UNSUPPORTED,
    }
    read = Mock()
    assert review_scan(scanned, config, read=read, write=Mock()) == scanned
    read.assert_not_called()
    for entry in scanned.entries:
        with pytest.raises(ValueError, match="Only files needing review"):
            apply_manual_decision(entry, ManualDecision("DSC140A"), config, source)


@pytest.mark.parametrize("occupied", [False, True])
def test_existing_and_batch_collisions(
    source: Path, config: Config, occupied: bool
) -> None:
    (source / "DSC140A lecture 1.txt").write_bytes(b"automatic")
    (source / "lecture 1.txt").write_bytes(b"pending")
    config.destination.mkdir()
    scanned = scan_directory(source, config)
    assert scanned.summary.counts[ScanStatus.READY] == 1
    if occupied:
        destination = (
            config.destination / "fall2026/DSC140A/Lectures/Lecture01/SLIDES.TXT"
        )
        destination.parent.mkdir(parents=True)
        destination.write_bytes(b"existing")
    reviewed = review_scan(scanned, config, read=Mock(return_value="1"), write=Mock())
    assert reviewed.summary.files_examined == 2
    assert reviewed.summary.counts[ScanStatus.COLLISION] == 2
    assert reviewed.summary.counts[ScanStatus.READY] == 0
    assert reviewed.summary.counts[ScanStatus.NEEDS_REVIEW] == 0
    ready, manual = reviewed.entries
    assert ready.status is manual.status is ScanStatus.COLLISION
    assert ready.relative_destination == manual.relative_destination
    assert "Multiple source files" in manual.explanation
    assert manual.manual_fields == ("course",)
    if occupied:
        assert "already occupied" in manual.explanation
        assert destination.read_bytes() == b"existing"
    assert (source / "lecture 1.txt").read_bytes() == b"pending"


@pytest.mark.parametrize("changed_path", ["source", "destination"])
def test_manual_review_rechecks_symbolic_links(
    source: Path, config: Config, changed_path: str
) -> None:
    path = source / "lecture 1.txt"
    path.touch()
    scanned = scan_directory(source, config)
    outside = source.parent / "outside"
    outside.mkdir()
    try:
        if changed_path == "source":
            path.unlink()
            path.symlink_to(outside / "lecture 1.txt")
        else:
            config.destination.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Symbolic links unavailable")
    reviewed = review_scan(scanned, config, read=Mock(return_value="1"), write=Mock())
    assert reviewed.entries[0].status is ScanStatus.ERROR
    assert reviewed.entries[0].absolute_destination is None
    assert not list(outside.iterdir())


def test_missing_number_keeps_detected_course_and_material(
    source: Path, config: Config
) -> None:
    (source / "DSC140A homework 2026-11-26 draft 5.txt").touch()
    scanned = scan_directory(source, config)
    read = Mock(return_value="3")
    reviewed = review_scan(scanned, config, read=read, write=Mock())
    entry = reviewed.entries[0]
    assert entry.status is ScanStatus.READY
    assert entry.manual_fields == ("material number",)
    assert entry.relative_destination == Path(
        "fall2026/DSC140A/Homework/Homework03/homework.txt"
    )
    read.assert_called_once()
    assert "Material number" in read.call_args.args[0]


def test_skip_discards_partial_decision(source: Path, config: Config) -> None:
    (source / "lecture.txt").touch()
    scanned = scan_directory(source, config)
    reviewed = review_scan(
        scanned, config, read=Mock(side_effect=["1", "s"]), write=Mock()
    )
    assert reviewed == scanned


def test_existing_destination_collision_is_skipped_and_retained(
    source: Path, config: Config
) -> None:
    (source / "DSC140A lecture 1.md").touch()
    (source / "lecture 2.md").touch()
    for number in (1, 2):
        target = (
            config.destination
            / f"fall2026/DSC140A/Lectures/Lecture{number:02d}/slides.md"
        )
        target.parent.mkdir(parents=True)
        target.write_bytes(b"occupied")
    scanned = scan_directory(source, config)
    read = Mock(return_value="1")
    reviewed = review_scan(scanned, config, read=read, write=Mock())
    read.assert_called_once()
    assert reviewed.entries[0] == scanned.entries[0]
    assert reviewed.entries[1].status is ScanStatus.COLLISION
    assert "already occupied" in reviewed.entries[1].explanation
    assert reviewed.summary.counts[ScanStatus.COLLISION] == 2
