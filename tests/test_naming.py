"""Synthetic destination proposals and read-only preview checks."""

from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from course_organizer.classifier import classify
from course_organizer.cli import app
from course_organizer.config import Config, save_config
from course_organizer.naming import generate_destination


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config("fall2026", tmp_path / "Academic", ["DSC140A", "COGS109", "DSC190"])


@pytest.mark.parametrize(
    "filename,tail",
    [
        ("DSC140A-Lecture8 (1).pdf", "Lectures/Lecture08/slides.pdf"),
        (
            "en-Lecture 8 - November 16th 2026 - DSC 140A.txt",
            "Lectures/Lecture08/transcript.txt",
        ),
        ("dsc140ahw3(2).pdf", "Homework/Homework03/homework.pdf"),
        ("DSC140A_hw3_solutions.pdf", "Homework/Homework03/solutions.pdf"),
        ("DSC140A_e2_practice_problems.pdf", "Exams/Exam02/practice.pdf"),
        ("DSC140A_e2_solutions.pdf", "Exams/Exam02/solutions.pdf"),
        ("DSC140A_midterm2.pdf", "Exams/Exam02/exam.pdf"),
        ("DSC140A_Lecture123.PDF", "Lectures/Lecture123/slides.pdf"),
        ("DSC140A_syllabus.pdf", "Syllabus/syllabus.pdf"),
        ("DSC140A_Algorithms_Textbook.epub", "Textbooks/Algorithms_Textbook.epub"),
        ("DSC140A_Midterm_Study_Guide.md", "StudyGuides/Midterm_Study_Guide.md"),
        ("DSC140A_Flashcards_Week_A.md", "Flashcards/Flashcards_Week_A.md"),
    ],
)
def test_categories(config: Config, filename: str, tail: str) -> None:
    classification = classify(filename, config.courses)
    result = generate_destination(classification, config)
    assert result.generated, result.explanation
    assert result.relative_destination == Path("fall2026/DSC140A") / tail
    assert result.absolute_destination == config.destination / "fall2026/DSC140A" / tail
    assert result.standardized_filename == Path(tail).name
    assert result.classification == classification
    assert generate_destination(classification, config) == result


@pytest.mark.parametrize(
    "filename,expected",
    [
        ("COGS109_Lecture22_Flashcards.md", "COGS109/Flashcards/Lecture22.md"),
        ("DSC190_Final_Project.md", "DSC190/Projects/Final_Project.md"),
        (
            "DSC190_Final_Project_revision2(1).MD",
            "DSC190/Projects/Final_Project_revision2(1).md",
        ),
        ('DSC190_Project: A?*<>|".md', "DSC190/Projects/Project__A.md"),
    ],
)
def test_named_materials(config: Config, filename: str, expected: str) -> None:
    result = generate_destination(classify(filename, config.courses), config)
    assert result.relative_destination == Path("fall2026") / expected


@pytest.mark.parametrize(
    "filename",
    [
        "Lecture8.pdf",
        "DSC140A_Lecture.pdf",
        "DSC140A_Lecture8_Lecture9.pdf",
        "DSC140A_COGS109_Lecture8.pdf",
        "DSC140A_unknown.pdf",
        "DSC140A_Lecture8.exe",
        "DSC140A_Lecture8.zip",
        "DSC140A_Lecture8",
    ],
)
def test_incomplete(config: Config, filename: str) -> None:
    classification = classify(filename, config.courses)
    result = generate_destination(classification, config)
    assert not classification.complete
    assert not result.generated
    assert result.explanation
    assert result.absolute_destination is None


@pytest.mark.parametrize("prefix", ["../../", "/missing/../", "C:\\Users\\Synthetic\\"])
def test_input_paths(config: Config, prefix: str) -> None:
    result = generate_destination(
        classify(prefix + "DSC140A_hw3.pdf", config.courses), config
    )
    assert result.relative_destination == Path(
        "fall2026/DSC140A/Homework/Homework03/homework.pdf"
    )


def test_defensive_validation(config: Config) -> None:
    result = classify("DSC140A_hw3.pdf", config.courses)
    for changed in [
        replace(result, course_code="../outside"),
        replace(result, material_number=None),
        replace(result, extension="/escape"),
    ]:
        assert not generate_destination(changed, config).generated
    config.active_quarter = "../outside"
    assert not generate_destination(result, config).generated


def test_symlink_escape(config: Config, tmp_path: Path) -> None:
    config.destination.mkdir()
    (config.destination / "fall2026").symlink_to(tmp_path, target_is_directory=True)
    result = generate_destination(classify("DSC140A_hw3.pdf", config.courses), config)
    assert not result.generated
    assert "escapes" in (result.explanation or "")


def test_preview_read_only(config: Config, tmp_path: Path) -> None:
    save_config(config)
    source = tmp_path / "DSC140A_hw3.pdf"
    source.write_bytes(b"synthetic")
    before = {
        p.relative_to(tmp_path): p.read_bytes()
        for p in tmp_path.rglob("*")
        if p.is_file()
    }
    runner = CliRunner()
    for filename in [str(source), "DSC140A_Lecture8.exe", "Lecture8.pdf"]:
        result = runner.invoke(app, ["preview", filename], terminal_width=240)
        assert result.exit_code == 0, result.output
        assert "No files have been modified." in result.output
        if filename.endswith(".exe"):
            assert "Unsupported" in result.output
    after = {
        p.relative_to(tmp_path): p.read_bytes()
        for p in tmp_path.rglob("*")
        if p.is_file()
    }
    assert before == after
    assert not config.destination.exists()
    result = runner.invoke(
        app, ["classify", "DSC140A_Lecture8.exe"], terminal_width=240
    )
    assert result.exit_code == 0
    assert "Lecture slides" in result.output
    assert "Unsupported" in result.output


def test_preview_missing_configuration() -> None:
    result = CliRunner().invoke(app, ["preview", "DSC140A_hw3.pdf"])
    assert result.exit_code == 1
    assert "init" in result.output
