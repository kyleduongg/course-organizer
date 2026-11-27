from pathlib import Path

import pytest

from course_organizer.classifier import MaterialType as Kind
from course_organizer.classifier import classify
from course_organizer.content import (
    DocumentFormat,
    DocumentMetadata,
    ExtractionResult,
    ExtractionStatus,
    extract_document,
)
from course_organizer.material_prediction import (
    EvidenceSource,
    predict_material,
)
from course_organizer.material_prediction import (
    MaterialPredictionStatus as Status,
)

TASKS = "Problem 1: Compare the estimates.\nProblem 2: Derive the variance."
EXAM_RULES = "Time limit: 50 minutes\nTotal points: 30"
ANSWERS = "Answer 1: The first estimate is larger.\nAnswer 2: Apply the product rule."
CARDS = "Q: Define a span\nA: A set of combinations\nQ: Define rank\nA: Dimension of the image\nQ: Define nullity\nA: Dimension of the kernel"


def document(text: str) -> ExtractionResult:
    return ExtractionResult(ExtractionStatus.SUCCESS, DocumentFormat.TEXT, text)


@pytest.mark.parametrize(
    ("body", "kind", "number"),
    [
        ("Lecture 7: Noise\nSlide 1: Goal\nSlide 2: Model", Kind.LECTURE, 7),
        ("Slide 1: Goal\nSlide 2: Model", Kind.LECTURE, None),
        (f"Homework 3\nDue: next Friday\n{TASKS}", Kind.HOMEWORK, 3),
        (f"Homework 3 Solutions\n{ANSWERS}", Kind.HOMEWORK_SOLUTIONS, 3),
        (f"Homework 3 - Solutions\n{ANSWERS}", Kind.HOMEWORK_SOLUTIONS, 3),
        (f"Homework 3\nAnswer Key\n{ANSWERS}", Kind.HOMEWORK_SOLUTIONS, 3),
        (f"Practice Exam 4\n{EXAM_RULES}\n{TASKS}", Kind.PRACTICE_EXAM, 4),
        (f"Exam 4\n{EXAM_RULES}\n{TASKS}", Kind.EXAM, 4),
        (f"{EXAM_RULES}\n{TASKS}", Kind.EXAM, None),
        (f"Exam 4 Answer Key\n{ANSWERS}", Kind.EXAM_SOLUTIONS, 4),
        (f"Solutions to Exam 4\n{ANSWERS}", Kind.EXAM_SOLUTIONS, 4),
        (CARDS, Kind.FLASHCARDS, None),
        (
            "Vector\tAn element of a space\nRank\tDimension of the image\nBasis\tIndependent spanning set",
            Kind.FLASHCARDS,
            None,
        ),
        (
            "Exam 4 Study Guide\nKey concepts\nFormula sheet\nStudy checklist",
            Kind.STUDY_GUIDE,
            None,
        ),
        (
            "Study Guide for Exam 4\nKey concepts\nFormula sheet",
            Kind.STUDY_GUIDE,
            None,
        ),
        (
            "Key concepts\nFormula sheet\nStudy checklist\nReview exam 2 answers.",
            Kind.STUDY_GUIDE,
            None,
        ),
        (
            "00:01 Speaker 1: Welcome to lecture 2\n00:04 Speaker 2: Thanks\n00:08 Speaker 1: Review exam 4",
            Kind.TRANSCRIPT,
            None,
        ),
        (
            "Lecture 2 Transcript\nSpeaker 1: Hello\nSpeaker 2: Hi\nSpeaker 1: Open page 8",
            Kind.TRANSCRIPT,
            2,
        ),
        (
            "Course description\nOffice hours: noon\nGrading policy\nCourse schedule\nExam 4",
            Kind.SYLLABUS,
            None,
        ),
        ("Project scope\nDeliverables\nMilestones\nTeam roles", Kind.PROJECT, None),
    ],
)
def test_document_structure(body: str, kind: Kind, number: int | None) -> None:
    result = predict_material("packet.txt", document(body))
    assert (result.status, result.material_type, result.material_number) == (
        Status.RECOMMENDED,
        kind,
        number,
    )
    assert any(
        item.source is EvidenceSource.STRUCTURE
        for item in result.candidates[0].evidence
    )


def test_textbook_with_sampled_pdf_and_generic_filename() -> None:
    extracted = ExtractionResult(
        ExtractionStatus.SUCCESS,
        DocumentFormat.PDF,
        "Patterns of Uncertainty\nContents\nChapter 1 Methods\nChapter 2 Models\nChapter 5 Estimation",
        DocumentMetadata(author="Aster Vale"),
        page_count=217,
        inspected_pages=(1, 2, 23, 217),
        truncated=True,
        incomplete=True,
    )
    result = predict_material("patterns_web.pdf", extracted)
    assert result.material_type is Kind.TEXTBOOK
    assert result.material_number is None
    assert len(result.candidates[0].evidence) == 4
    assert result.extraction.page_count == 217
    assert result.extraction.inspected_pages == (1, 2, 23, 217)
    assert "PDF page coverage is incomplete." in result.extraction.limitations


@pytest.mark.parametrize(
    "body",
    [
        "See chapter 7 for more detail.",
        "Chapter 7: Models\nThis excerpt covers a single model.",
        "Chapter 3\nChapter 3\nChapter 3\nTable of Contents",
        "Chapter 2\nChapter 4",
        "Contents\nAuthor: Aster Vale\nThere are two sections.",
    ],
)
def test_book_indicators_in_isolation_abstain(body: str) -> None:
    assert predict_material("excerpt.pdf", document(body)).material_type is None


@pytest.mark.parametrize(
    ("name", "kind", "number"),
    [
        ("Vexa127exam2flashcards.txt", Kind.FLASHCARDS, None),
        ("vexa127aexam2studyguide.pdf", Kind.STUDY_GUIDE, None),
        ("exam4review.pdf", Kind.STUDY_GUIDE, None),
        ("exam4study.pdf", Kind.STUDY_GUIDE, None),
        ("exampreparation.md", Kind.STUDY_GUIDE, None),
        ("homework1merged.pdf", Kind.HOMEWORK, 1),
        ("vexa127hw09solutions.pdf", Kind.HOMEWORK_SOLUTIONS, 9),
        ("mockexam2.pdf", Kind.PRACTICE_EXAM, 2),
        ("DSC140A_e2_practice_problems.pdf", Kind.PRACTICE_EXAM, 2),
        ("DSC140A-Practice-Problems-E2.pdf", Kind.PRACTICE_EXAM, 2),
        ("DSC140A_E1_Prac.pdf", Kind.PRACTICE_EXAM, 1),
        ("DSC140Ae12practiceproblems.pdf", Kind.PRACTICE_EXAM, 12),
        ("DSC140Apracticeproblemse12.pdf", Kind.PRACTICE_EXAM, 12),
        ("DSC140A_exam02_practice_problems.pdf", Kind.PRACTICE_EXAM, 2),
        ("DSC140A_exam02.pdf", Kind.EXAM, 2),
        ("DSC140A_e2_practice_problems_solutions.pdf", Kind.EXAM_SOLUTIONS, 2),
        ("DSC140A_homework2_practice_problems.pdf", Kind.HOMEWORK, 2),
        ("DSC140A_hw2_solutions.pdf", Kind.HOMEWORK_SOLUTIONS, 2),
        ("midterm4answerkey.pdf", Kind.EXAM_SOLUTIONS, 4),
        ("lecture12slides.pdf", Kind.LECTURE, 12),
        ("lecture2flashcards.txt", Kind.FLASHCARDS, 2),
        ("exam3lecture2flashcards.txt", Kind.FLASHCARDS, None),
        ("lecture02transcript.txt", Kind.TRANSCRIPT, 2),
        (r"C:\synthetic\assignment_4_2026-11-09.pdf", Kind.HOMEWORK, 4),
    ],
)
def test_compact_and_separated_filenames(
    name: str, kind: Kind, number: int | None
) -> None:
    result = predict_material(name)
    assert (result.status, result.material_type, result.material_number) == (
        Status.RECOMMENDED,
        kind,
        number,
    )


@pytest.mark.parametrize(
    "name",
    [
        "reexamination.pdf",
        "examiner3.txt",
        "finalization31.pdf",
        "prehomework1.pdf",
        "lecturehall4.md",
        "vexa127exam2overview.md",
        "homework1mergedata.pdf",
        "DSC140A_e2.pdf",
        "DSC140A_practice_problems.pdf",
        "DSC140A_release2_practice_problems.pdf",
    ],
)
def test_compact_words_require_complete_recognition(name: str) -> None:
    assert predict_material(name).candidates == ()


@pytest.mark.parametrize(
    "body",
    [
        "Lecture 2026-11-12",
        "Lecture 11/12/2026",
        "Lecture 4.2",
        "Lecture 2–4",
        "Lecture 2 - 4",
        "Lecture 2 and 4",
        "Lecture 0",
        "Lecture 1000",
        "Lecture\nChapter 11\nPage 5\n24 samples",
    ],
)
def test_ignores_unrelated_or_ambiguous_numbers(body: str) -> None:
    result = predict_material(
        "lecture.pdf", document(f"{body}\nSlide 1: Start\nSlide 2: End")
    )
    assert result.material_type is Kind.LECTURE
    assert result.material_number is None


def test_conflicting_numbers_do_not_prevent_type_recommendation() -> None:
    result = predict_material(
        "homework1.pdf", document(f"Homework 2\nDue: Friday\n{TASKS}")
    )
    assert result.material_type is Kind.HOMEWORK
    assert result.material_number is None
    assert result.conflicts[0].numbers == (1, 2)
    assert {item.source for item in result.number_evidence} == {
        EvidenceSource.FILENAME,
        EvidenceSource.HEADING,
    }


def test_multiple_explicit_heading_numbers() -> None:
    result = predict_material(
        "packet.pdf", document(f"Homework 2\nHomework 8\nDue: Friday\n{TASKS}")
    )
    assert result.material_type is Kind.HOMEWORK
    assert result.material_number is None
    assert result.conflicts[0].numbers == (2, 8)


def test_later_heading_can_conflict_but_prose_reference_does_not() -> None:
    body = f"Homework 2\nDue: Friday\n{TASKS}\nHomework 5 was optional."
    assert predict_material("packet.pdf", document(body)).material_number == 2
    result = predict_material("packet.pdf", document(f"{body}\n# Homework 8"))
    assert result.material_number is None
    assert result.conflicts[0].numbers == (2, 8)


def test_transcript_number_and_parent_lecture_number_disagree() -> None:
    result = predict_material("transcript3lecture2.txt")
    assert result.material_type is Kind.TRANSCRIPT
    assert result.material_number is None
    assert result.conflicts[0].numbers == (2, 3)


def test_explicit_different_heading_is_visible_without_structural_support() -> None:
    result = predict_material("homework2.pdf", document("Syllabus"))
    assert result.status is Status.CONFLICTING_EVIDENCE
    assert {item.material_type for item in result.candidates} == {
        Kind.HOMEWORK,
        Kind.SYLLABUS,
    }


def test_metadata_supplies_a_label_and_number() -> None:
    extraction = ExtractionResult(
        ExtractionStatus.SUCCESS,
        DocumentFormat.PDF,
        TASKS,
        DocumentMetadata(title="untitled", subject="Practice Exam 5"),
    )
    result = predict_material("packet.pdf", extraction)
    assert result.material_type is Kind.PRACTICE_EXAM
    assert result.material_number == 5
    assert result.number_evidence[0].source is EvidenceSource.METADATA


def test_filename_content_disagreement_retains_both_sources() -> None:
    name = "Vexa127_exam2.txt"
    original = classify(name, ["VEXA127"])
    result = predict_material(name, document(CARDS))
    assert result.status is Status.CONFLICTING_EVIDENCE
    assert result.material_type is None
    assert result.material_number is None
    assert {candidate.material_type for candidate in result.candidates} == {
        Kind.FLASHCARDS,
        Kind.EXAM,
    }
    assert set(result.conflicts[0].material_types) == {Kind.FLASHCARDS, Kind.EXAM}
    assert classify(name, ["VEXA127"]) == original
    assert original.material_type is Kind.EXAM


@pytest.mark.parametrize(
    ("name", "body", "status"),
    [
        (
            "README.md",
            "# Readme\nInstall the tools. See the exam and homework examples.",
            Status.INSUFFICIENT_EVIDENCE,
        ),
        (
            "notes.txt",
            "What is the topic?\nWhat is the method?\nWhat follows?",
            Status.INSUFFICIENT_EVIDENCE,
        ),
        ("notes.txt", TASKS, Status.INSUFFICIENT_EVIDENCE),
        ("notes.txt", "Project", Status.WEAK_EVIDENCE),
        ("exam.pdf", "", Status.WEAK_EVIDENCE),
        ("transcriptome.txt", "Speaker 1: Hello", Status.INSUFFICIENT_EVIDENCE),
        ("notes.txt", "Syllabus\nAn exam is listed here.", Status.WEAK_EVIDENCE),
    ],
)
def test_generic_documents_abstain(name: str, body: str, status: Status) -> None:
    result = predict_material(name, document(body))
    assert result.status is status
    assert result.material_type is result.material_number is None


def test_rank_ties_are_stable() -> None:
    extracted = document(f"{CARDS}\nSlide 1: First\nSlide 2: Second")
    results = [predict_material("packet.txt", extracted) for _ in range(4)]
    assert all(result == results[0] for result in results)
    assert results[0].status is Status.AMBIGUOUS
    assert [item.material_type for item in results[0].candidates] == [
        Kind.FLASHCARDS,
        Kind.LECTURE,
    ]


def test_extraction_failure_keeps_filename_evidence() -> None:
    extraction = ExtractionResult(
        ExtractionStatus.INVALID_PDF, DocumentFormat.PDF, CARDS, incomplete=True
    )
    result = predict_material("homework5.pdf", extraction)
    assert result.material_type is Kind.HOMEWORK
    assert result.material_number == 5
    assert result.extraction.status is ExtractionStatus.INVALID_PDF
    assert result.extraction.limitations
    assert (
        predict_material("generic.pdf", extraction).status
        is Status.INSUFFICIENT_EVIDENCE
    )


def test_local_read_only_processing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "unknown.txt"
    path.write_text(CARDS, encoding="utf-8")
    before = path.stat()
    extraction = extract_document(path)
    result = predict_material(path, extraction)
    after = path.stat()
    assert result.material_type is Kind.FLASHCARDS
    assert path.read_bytes() == CARDS.encode()
    assert (after.st_size, after.st_mtime_ns, after.st_ino) == (
        before.st_size,
        before.st_mtime_ns,
        before.st_ino,
    )
    assert list(tmp_path.iterdir()) == [path]
    assert not caplog.records
    assert "Dimension of the kernel" not in repr(result)


@pytest.mark.parametrize(
    ("heading", "kind", "number"),
    [
        ("Assignment: Five", Kind.HOMEWORK, 5),
        ("Asst.\nNo. IV", Kind.HOMEWORK, 4),
        ("Problem Set XII", Kind.HOMEWORK, 12),
        ("Worksheet Two", Kind.HOMEWORK, 2),
        ("Midterm Exam II", Kind.EXAM, 2),
        ("Final Exam", Kind.EXAM, None),
        ("Mock Midterm III", Kind.PRACTICE_EXAM, 3),
        ("Review for Midterm II", Kind.STUDY_GUIDE, None),
        ("Answers to Exam II", Kind.EXAM_SOLUTIONS, 2),
        ("Homework Solutions III", Kind.HOMEWORK_SOLUTIONS, 3),
        ("Lecture Notes: Estimating Error", Kind.HANDOUT, None),
    ],
)
def test_refined_document_titles(heading, kind, number):
    result = predict_material("VEXA127 download (17).pdf", document(heading))
    assert result.material_type is kind
    assert result.material_number == number


def test_numbered_midterm_overrides_generic_homework_download_label():
    result = predict_material(
        "VEXA127 homework (17).pdf",
        document(f"Midterm II\n{EXAM_RULES}\n{TASKS}\nHomework 4"),
    )
    assert result.material_type is Kind.EXAM
    assert result.material_number == 2
    assert not result.conflicts


def test_bounded_fallback_recovers_a_title_from_later_sampled_pdf_pages():
    pages = [
        "Department",
        "Course policies",
        "Accessibility",
        "Notation",
        "Preface",
        "Problem Set\nNo. VII",
        TASKS,
        "Problem Set\nNo. VII",
    ]
    starts = []
    text = ""
    for page in pages:
        starts.append(len(text))
        text += page + "\n"
    result = predict_material(
        "download (9).pdf",
        ExtractionResult(
            ExtractionStatus.SUCCESS,
            DocumentFormat.PDF,
            text,
            page_starts=tuple(starts),
            inspected_pages=tuple(range(1, len(pages) + 1)),
        ),
    )
    assert result.material_type is Kind.HOMEWORK
    assert result.material_number == 7


def test_questions_without_category_evidence_abstain():
    result = predict_material("download (4).pdf", document(TASKS))
    assert result.material_type is None
    assert result.material_number is None
