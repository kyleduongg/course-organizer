"""Exercise scan proposals using temporary directories and synthetic files."""

import os
import socket
from pathlib import Path

import pytest
from test_content import make_pdf
from typer.testing import CliRunner

from course_organizer import scanner
from course_organizer.cli import app
from course_organizer.config import Config, save_config
from course_organizer.file_classifier import DetectionSource
from course_organizer.scanner import ScanError, ScanStatus, scan_directory


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "source"
    path.mkdir()
    return path


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config("fall2026", tmp_path / "Academic", ["DSC140A", "COGS109"])


def test_empty(source: Path, config: Config) -> None:
    result = scan_directory(source, config)
    assert result.entries == ()
    assert result.summary.files_examined == 0
    assert result.summary.counts == dict.fromkeys(ScanStatus, 0)


def test_traversal_and_order(source: Path, config: Config) -> None:
    (source / "nested").mkdir()
    names = [
        "DSC140A-Homework3.md",
        "nested/DSC140A-Lecture5.pdf",
        "COGS109-Syllabus.txt",
    ]
    for name in names:
        (source / name).touch()
    assert len(scan_directory(source, config).entries) == 2
    result = scan_directory(source, config, recursive=True)
    assert [
        entry.source_path.relative_to(source).as_posix() for entry in result.entries
    ] == sorted(names)
    assert result.summary.counts[ScanStatus.READY] == 3
    lecture = result.entries[-1]
    assert lecture.original_filename == "DSC140A-Lecture5.pdf"
    assert lecture.detection_source is DetectionSource.FILENAME
    assert lecture.relative_destination == Path(
        "fall2026/DSC140A/Lectures/Lecture05/slides.pdf"
    )
    assert (
        lecture.absolute_destination
        == config.destination / lecture.relative_destination
    )
    assert scan_directory(source, config, recursive=True) == result


def test_excluded_entries(
    source: Path, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Config(config.quarter, source / "Academic", config.courses)
    for directory in (".hidden", ".course-organizer", "settings", "Academic"):
        (source / directory).mkdir()
        (source / directory / "DSC140A-Lecture1.pdf").touch()
    (source / ".DSC140A-Lecture2.pdf").touch()
    settings = source / "settings" / "config.json"
    monkeypatch.setenv("COURSE_ORGANIZER_CONFIG", str(settings))
    save_config(config)
    result = scan_directory(source, config, recursive=True)
    assert result.summary.files_examined == 0
    assert result.summary.counts[ScanStatus.SKIPPED] == 5
    with pytest.raises(ScanError, match="outside the academic destination"):
        scan_directory(config.destination, config)
    child = config.destination / "nested"
    child.mkdir()
    with pytest.raises(ScanError, match="outside the academic destination"):
        scan_directory(child, config)
    with pytest.raises(ScanError, match="internal configuration"):
        scan_directory(source / ".course-organizer", config)


def test_config_file_in_source(
    source: Path, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = source / "DSC140A-Project.txt"
    monkeypatch.setenv("COURSE_ORGANIZER_CONFIG", str(settings))
    save_config(config)
    (source / "DSC140A-Lecture2.pdf").touch()
    result = scan_directory(source, config)
    assert [entry.status for entry in result.entries] == [
        ScanStatus.READY,
        ScanStatus.SKIPPED,
    ]


def symlink(path: Path, target: Path, *, directory: bool = False) -> None:
    try:
        path.symlink_to(target, target_is_directory=directory)
    except (NotImplementedError, OSError):
        pytest.skip("Symlinks unavailable")


def test_config_symlink_target_is_excluded(
    source: Path, config: Config, isolated_config: Path
) -> None:
    save_config(config)
    target = source / "DSC140A-Project.txt"
    isolated_config.rename(target)
    symlink(isolated_config, target)
    (entry,) = scan_directory(source, config, inspect_content=True).entries
    assert entry.status is ScanStatus.SKIPPED
    assert entry.classification is None


def test_symlinks(source: Path, config: Config, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    lecture = other / "DSC140A-Lecture2.pdf"
    lecture.touch()
    symlink(source / lecture.name, lecture)
    alias = source / "alias"
    symlink(alias, other, directory=True)
    symlink(source / "dangling.pdf", other / "missing")
    result = scan_directory(source, config, recursive=True, inspect_content=True)
    assert result.summary.files_examined == 0
    assert result.summary.counts[ScanStatus.SKIPPED] == 3
    for path in (alias, alias / "..", alias / "missing"):
        with pytest.raises(ScanError, match="without symbolic links"):
            scan_directory(path, config)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX special files required")
def test_special_files(
    source: Path, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.mkfifo(source / "DSC140A-Lecture1.pdf")
    monkeypatch.chdir(source)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind("socket")
        result = scan_directory(source, config, inspect_content=True)
    assert result.summary.files_examined == 0
    assert result.summary.counts[ScanStatus.SKIPPED] == 2


def test_invalid_source(source: Path, config: Config) -> None:
    with pytest.raises(ScanError, match="Check the path and permissions"):
        scan_directory(source / "missing", config)
    regular_file = source / "file.txt"
    regular_file.touch()
    with pytest.raises(ScanError, match="Choose a directory"):
        scan_directory(regular_file, config)


def test_inaccessible_paths(
    source: Path, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    nested = source / "nested"
    nested.mkdir()
    (nested / "DSC140A-Lecture3.pdf").touch()
    unreadable = source / "DSC140A-Lecture1.pdf"
    unreadable.touch()
    (source / "DSC140A-Lecture2.pdf").touch()
    children = scanner._children
    access = os.access

    def list_directory(path):
        if path == nested:
            raise PermissionError("test directory denied")
        return children(path)

    monkeypatch.setattr(scanner, "_children", list_directory)
    monkeypatch.setattr(
        os, "access", lambda path, mode: path != unreadable and access(path, mode)
    )
    result = scan_directory(source, config, recursive=True)
    assert [entry.status for entry in result.entries] == [
        ScanStatus.ERROR,
        ScanStatus.READY,
        ScanStatus.ERROR,
    ]
    assert result.summary.files_examined == 2
    with pytest.raises(ScanError, match="Check read permissions"):
        scan_directory(nested, config)


@pytest.mark.parametrize(
    "name,status,detection",
    [
        ("DSC140A-Lecture2.PDF", ScanStatus.READY, DetectionSource.FILENAME),
        ("DSC140A-Lecture2.jpg", ScanStatus.UNSUPPORTED, DetectionSource.FILENAME),
        ("Lecture2.pdf", ScanStatus.NEEDS_REVIEW, DetectionSource.UNRESOLVED),
        ("DSC180B-Lecture2.pdf", ScanStatus.NEEDS_REVIEW, DetectionSource.UNRESOLVED),
        (
            "DSC140A-COGS109-Lecture2.pdf",
            ScanStatus.NEEDS_REVIEW,
            DetectionSource.AMBIGUOUS,
        ),
        ("DSC140A-Lecture.pdf", ScanStatus.NEEDS_REVIEW, DetectionSource.FILENAME),
    ],
)
def test_classifications(source: Path, config: Config, name, status, detection) -> None:
    (source / name).touch()
    (entry,) = scan_directory(source, config).entries
    assert entry.status is status
    assert entry.detection_source is detection
    assert entry.classification is not None
    assert bool(entry.relative_destination) == (status is ScanStatus.READY)


@pytest.mark.skipif(
    os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"),
    reason="PDF safe opening unavailable",
)
def test_pdf_inspection_and_active_quarter(source: Path, config: Config) -> None:
    config.quarters["winter2027"] = ["DSC180B"]
    make_pdf(source / "lec22.pdf", ["COGS 109"])
    (source / "DSC140A-Lecture1.md").touch()
    (source / "DSC180B-Lecture2.md").touch()
    assert scan_directory(source, config).entries[-1].status is ScanStatus.NEEDS_REVIEW
    entry = scan_directory(source, config, inspect_content=True).entries[-1]
    assert entry.detection_source is DetectionSource.PDF_CONTENT
    assert entry.relative_destination == Path(
        "fall2026/COGS109/Lectures/Lecture22/slides.pdf"
    )
    config.active_quarter = "winter2027"
    fall, winter, content = scan_directory(source, config, inspect_content=True).entries
    assert fall.status is content.status is ScanStatus.NEEDS_REVIEW
    assert winter.status is ScanStatus.READY
    assert winter.relative_destination.parts[0] == "winter2027"


def test_batch_collisions_and_summary(source: Path, config: Config) -> None:
    names = (
        "DSC140A-Lecture8.pdf",
        "DSC140A-Lecture8 (1).pdf",
        "DSC140A-Project-Report.md",
        "DSC140A-Project-report.md",
        "COGS109-Lecture2.pdf",
        "COGS109-Lecture.jpg",
        "lec2.pdf",
        ".other",
    )
    (source / "nested").mkdir()
    for index, name in enumerate(names):
        parent = source / "nested" if index in (1, 3) else source
        (parent / name).touch()
    result = scan_directory(source, config, recursive=True)
    assert result.summary.files_examined == 7
    assert result.summary.counts == {
        ScanStatus.READY: 1,
        ScanStatus.NEEDS_REVIEW: 1,
        ScanStatus.UNSUPPORTED: 1,
        ScanStatus.COLLISION: 4,
        ScanStatus.DUPLICATE: 0,
        ScanStatus.SKIPPED: 1,
        ScanStatus.ERROR: 0,
    }
    for entry in result.entries:
        if entry.status is ScanStatus.COLLISION:
            assert entry.relative_destination is not None
            assert "Multiple source files" in entry.explanation


@pytest.mark.parametrize("existing", ["file", "directory", "symlink", "case_variant"])
def test_occupied_destination(source: Path, config: Config, existing: str) -> None:
    (source / "DSC140A-Lecture8.pdf").touch()
    proposed = config.destination / "fall2026/DSC140A/Lectures/Lecture08/slides.pdf"
    occupied = (
        proposed
        if existing != "case_variant"
        else config.destination / "FALL2026/dsc140a/lectures/lecture08/SLIDES.PDF"
    )
    occupied.parent.mkdir(parents=True)
    if existing == "directory":
        occupied.mkdir()
    elif existing == "symlink":
        symlink(occupied, source / "missing.pdf")
    else:
        occupied.touch()
    (entry,) = scan_directory(source, config).entries
    assert entry.status is ScanStatus.COLLISION
    assert entry.absolute_destination == proposed
    assert "already occupied" in entry.explanation


@pytest.mark.parametrize("link", [False, True])
def test_unsafe_destination_parents(source: Path, config: Config, link: bool) -> None:
    (source / "DSC140A-Lecture8.pdf").touch()
    config.destination.mkdir()
    parent = config.destination / "fall2026"
    if link:
        symlink(parent, source, directory=True)
    else:
        parent.touch()
    (entry,) = scan_directory(source, config).entries
    assert entry.status is ScanStatus.ERROR
    assert entry.absolute_destination is None
    assert "Unsafe destination parent" in entry.explanation


def test_cli_scan_read_only(
    source: Path, config: Config, isolated_config: Path
) -> None:
    save_config(config)
    (source / "nested").mkdir()
    make_pdf(source / "nested" / "lec22.pdf", ["COGS 109"])
    (source / "DSC140A-Lecture8.md").write_text("synthetic notes")

    def snapshot():
        return {
            path.relative_to(source): path.read_bytes() if path.is_file() else None
            for path in source.rglob("*")
        }

    original = snapshot()
    settings = isolated_config.read_bytes()
    runner = CliRunner()
    for flags in (
        [],
        ["--recursive"],
        ["--inspect-content"],
        ["--recursive", "--inspect-content"],
    ):
        result = runner.invoke(
            app, ["scan", str(source), *flags], env={"COLUMNS": "160"}
        )
        assert result.exit_code == 0, result.output
        assert "fall2026" in result.output
        assert "No files have been modified." in result.output
        size = 2 if "--recursive" in flags else 1
        assert f"Files examined: {size}" in result.output
        assert ("nested/lec22.pdf" in result.output) == (size == 2)
        if (
            len(flags) == 2
            and os.open in os.supports_dir_fd
            and hasattr(os, "O_NOFOLLOW")
        ):
            assert "PDF content" in result.output
            assert "Ready: 2" in result.output

    assert snapshot() == original
    assert isolated_config.read_bytes() == settings
    assert not config.destination.exists()
    failed = runner.invoke(app, ["scan", str(source / "missing")])
    assert failed.exit_code == 1
    assert "Check the path and permissions" in failed.output
