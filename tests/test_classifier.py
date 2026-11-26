"""Synthetic filename classification examples and conservative boundaries."""

import pytest

from course_organizer.classifier import MaterialType, classify


@pytest.mark.parametrize(
    "filename,course,kind,number",
    [
        ("DSC140A-Lecture5-1.pdf", "DSC140A", "Lecture slides", 5),
        ("DSC140A-Lecture8 (1).pdf", "DSC140A", "Lecture slides", 8),
        (
            "en-Lecture 8 - November 16th 2026 - DSC 140A.txt",
            "DSC140A",
            "Transcripts",
            8,
        ),
        ("dsc140ahw3(2).pdf", "DSC140A", "Homework and assignments", 3),
        ("DSC140A_e2_practice_problems.pdf", "DSC140A", "Practice exams", 2),
        ("DSC140A_e2_solutions.pdf", "DSC140A", "Exam solutions", 2),
        ("COGS109_lec22.pdf", "COGS109", "Lecture slides", 22),
        (
            "DSC180A_Methodology_Assignment_4.pdf",
            "DSC180A",
            "Homework and assignments",
            4,
        ),
        ("DSC190_Final_Project.md", "DSC190", "Projects", None),
        ("COGS109_Lecture22_Flashcards.md", "COGS109", "Flashcards", 22),
        ("lec22.pdf", None, "Lecture slides", 22),
        ("Homework 8 (1).pdf", None, "Homework and assignments", 8),
        ("YSK (1)(2).md", None, "Unknown", None),
        ("IMG_1234.jpg", None, "Unknown", None),
        ("DSC140A_hw3_revision2.pdf", "DSC140A", "Homework and assignments", 3),
        ("DSC140A_lecture_2026-11-16.pdf", "DSC140A", "Lecture slides", None),
        ("DSC140A_midterm_2_answers.pdf", "DSC140A", "Exam solutions", 2),
        ("DSC140A_hw_answer_key.pdf", "DSC140A", "Homework solutions", None),
        ("DSC140A_sample_exam.pdf", "DSC140A", "Practice exams", None),
        ("DSC140A_final.pdf", "DSC140A", "Exams", None),
        ("DSC140A_knowt.md", "DSC140A", "Flashcards", None),
        ("DSC140A_cheatsheet.pdf", "DSC140A", "Study guides and cheat sheets", None),
        ("DSC140A_textbook.xyz", "DSC140A", "Textbooks", None),
        ("DSC140A_syllabus.pdf", "DSC140A", "Syllabi", None),
        ("DSC140A_report.pdf", "DSC140A", "Projects", None),
        ("DSC140A_finally_projectile_reviewing.pdf", "DSC140A", "Unknown", None),
        ("DSC140A_e2.pdf", "DSC140A", "Unknown", None),
        ("DSC140A_solution.pdf", "DSC140A", "Unknown", None),
    ],
)
def test_examples(
    filename: str, course: str | None, kind: str, number: int | None
) -> None:
    result = classify(filename, ["DSC140A", "COGS109", "DSC180A", "DSC190"])
    assert result.original_filename == filename
    assert result.course_code == course
    assert result.material_type.value == kind
    assert result.material_number == number
    assert result.extension == "." + filename.rsplit(".", 1)[1]
    assert bool(result.explanation) is not result.complete


@pytest.mark.parametrize("code", ["dsc140a", "DSC 140A", "DSC-140-A", "dsc_140a"])
def test_course_separators(code: str) -> None:
    assert classify(f"{code}_hw3.PDF", ["DSC 140A"]).course_code == "DSC140A"


@pytest.mark.parametrize(
    "filename",
    ["DSC190A_hw3.pdf", "DSC1900_hw3.pdf", "XDSC190_hw3.pdf", "COGS109_hw3.pdf"],
)
def test_no_partial_or_unregistered_course(filename: str) -> None:
    assert classify(filename, ["DSC190"]).course_code is None


def test_ambiguity_and_repeated_course() -> None:
    result = classify("DSC190_COGS109_hw3.pdf", ["DSC190", "COGS109"])
    assert result.course_code is None
    assert "Ambiguous" in (result.explanation or "")
    assert classify("DSC190_DSC190_hw3.pdf", ["DSC190"]).complete


def test_completeness_and_path() -> None:
    assert not classify("DSC190_hw.pdf", ["DSC190"]).complete
    assert classify("/synthetic/DSC190_hw3.pdf", ["DSC190"]).complete
    assert classify("DSC190_syllabus", ["DSC190"]).complete is False
    assert classify("unknown.pdf", []).material_type is MaterialType.UNKNOWN


@pytest.mark.parametrize("suffix", ["2026-11-16", "11-16-2026", "2026", "(1)"])
def test_dates_and_copy_suffix_are_not_numbers(suffix: str) -> None:
    result = classify(f"DSC190_lecture_{suffix}.pdf", ["DSC190"])
    assert result.material_number is None
    assert not result.complete


def test_conflicting_numbers_are_incomplete() -> None:
    result = classify("DSC190_hw3_hw4.pdf", ["DSC190"])
    assert result.material_number is None
    assert not result.complete
