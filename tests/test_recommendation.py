"""End-to-end recommendations over isolated synthetic document collections."""

import os
from hashlib import sha256
from itertools import product
from pathlib import Path
from string import ascii_lowercase
from unittest.mock import Mock

import pytest
from test_content import make_pdf
from typer.testing import CliRunner

from course_organizer import hashing, recommendation
from course_organizer.classifier import MaterialType as Kind
from course_organizer.cli import app
from course_organizer.config import Config, save_config
from course_organizer.content import MAX_DOCUMENT_BYTES, ExtractionStatus
from course_organizer.material_prediction import MaterialPredictionStatus
from course_organizer.profiles import (
    MAX_COURSES_PER_BUILD,
    ProfileLimitation,
    build_course_profiles,
)
from course_organizer.recommendation import (
    CourseEvidenceSource,
    RecommendationEngine,
    recommend_file,
)
from course_organizer.recommendation import (
    RecommendationField as Field,
)
from course_organizer.recommendation import (
    RecommendationStatus as Status,
)
from course_organizer.scanner import ScanStatus, propose_destination, scan_directory
from course_organizer.similarity import PredictionStatus

MODEL = "NEXA281"
FUNGI = "LOMI394"
QUARTER = "winter2097"
PRACTICE_FILENAME = "DSC140A_e2_practice_problems.pdf"
PRACTICE_TASKS = (
    "Time limit: 50 minutes\nProblem 1 Compare estimates.\nProblem 2 Derive variance."
)
MODELING = (
    (
        "Statistical learning estimates regression coefficients from training observations. "
        "Predictive models compare classification accuracy with validation error."
    ),
    (
        "Regression coefficients describe the predictor response. Statistical learning "
        "uses cross validation to compare classification models and prediction errors."
    ),
)
MYCOLOGY = (
    (
        "Fungal spores disperse through airborne currents. Mycelial hyphae colonize "
        "decomposing wood and absorb nutrients from organic tissues."
    ),
    (
        "Fungal mycelium produces fruiting bodies. Spore germination depends on moisture "
        "and temperature, and hyphal growth supports nutrient absorption."
    ),
)
BOOK = (
    "Contents\nPreface\nChapter 1 Statistical learning\nChapter 2 Regression coefficients\n"
    "Chapter 3 Classification models\nIndex\nStatistical learning compares regression "
    "coefficients and classification models. Training observations estimate predictive "
    "accuracy and validation error."
)


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(
        QUARTER,
        tmp_path / "organized",
        quarters={QUARTER: [MODEL, FUNGI], "fall2096": ["ZORI221"]},
    )


def write(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def references(config: Config, course: str, bodies: tuple[str, ...]) -> None:
    for index, body in enumerate(bodies):
        write(
            config.destination
            / config.quarter
            / course
            / "StudyGuides"
            / f"{index}.txt",
            body,
        )


@pytest.fixture
def corpus(config: Config) -> Config:
    references(config, MODEL, MODELING)
    references(config, FUNGI, MYCOLOGY)
    return config


def test_unfamiliar_textbook_has_provisional_destination_even_when_occupied(
    tmp_path: Path, corpus: Config
) -> None:
    source = write(tmp_path / "incoming" / "Foundations.txt", BOOK)
    relative = Path(QUARTER, MODEL, "Textbooks", "Foundations.txt")
    occupied = write(corpus.destination / relative, "Unrelated existing material.")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    result = recommend_file(source, corpus)

    assert result.status is Status.COMPLETE
    assert result.original_classification.material_type is Kind.UNKNOWN
    assert not result.original_classification.complete
    assert result.recommended_course == MODEL
    assert result.recommended_material_type is Kind.TEXTBOOK
    assert result.recommended_material_number is None
    assert result.unresolved_fields == ()
    assert result.proposed_classification and result.proposed_classification.complete
    assert result.proposed_relative_destination == relative
    assert result.proposed_absolute_destination == occupied
    assert result.course_prediction
    assert result.course_prediction.ranked_similarities[0].shared_terms
    assert result.material_prediction.candidates[0].material_type is Kind.TEXTBOOK
    assert result.requires_user_approval is True
    assert result == recommend_file(source, corpus)
    scan = scan_directory(source.parent, corpus)
    assert scan.entries[0].status is ScanStatus.NEEDS_REVIEW
    reviewed = propose_destination(
        scan.entries[0], result.proposed_classification, corpus
    )
    assert reviewed.status is ScanStatus.COLLISION
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize(
    ("filename", "kind", "number", "tail"),
    [
        (
            f"{MODEL}exam2flashcards.txt",
            Kind.FLASHCARDS,
            None,
            f"Flashcards/{MODEL}exam2flashcards.txt",
        ),
        (
            f"{MODEL}_exam3lecture2flashcards.txt",
            Kind.FLASHCARDS,
            None,
            "Flashcards/exam3lecture2flashcards.txt",
        ),
        (
            f"{MODEL}exam4study.md",
            Kind.STUDY_GUIDE,
            None,
            f"StudyGuides/{MODEL}exam4study.md",
        ),
        (
            f"{MODEL}_exampreparation.md",
            Kind.STUDY_GUIDE,
            None,
            "StudyGuides/exampreparation.md",
        ),
        (
            f"{MODEL}homework1merged.txt",
            Kind.HOMEWORK,
            1,
            "Homework/Homework01/homework.txt",
        ),
        (
            f"{MODEL}hw09solutions.txt",
            Kind.HOMEWORK_SOLUTIONS,
            9,
            "Homework/Homework09/solutions.txt",
        ),
        (
            f"{MODEL}_lecture2flashcards.txt",
            Kind.FLASHCARDS,
            2,
            "Flashcards/Lecture02.txt",
        ),
    ],
)
def test_compact_material_recommendations(
    tmp_path: Path,
    config: Config,
    filename: str,
    kind: Kind,
    number: int | None,
    tail: str,
) -> None:
    result = recommend_file(write(tmp_path / filename, ""), config)
    assert result.status is Status.COMPLETE
    assert (result.recommended_material_type, result.recommended_material_number) == (
        kind,
        number,
    )
    assert result.proposed_relative_destination == Path(QUARTER, MODEL, tail)
    assert result.course_prediction is None
    if "exam2flashcards" in filename:
        assert result.original_classification.material_type is Kind.EXAM
        assert result.original_classification.material_number is None
        assert any("revises" in item for item in result.explanations)


def test_explicit_filename_course_skips_similarity(
    tmp_path: Path, corpus: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    build = Mock(side_effect=AssertionError("profiles should stay lazy"))
    predict = Mock(side_effect=AssertionError("similarity should be skipped"))
    monkeypatch.setattr(recommendation, "build_course_profiles", build)
    monkeypatch.setattr(recommendation, "predict_course", predict)
    result = recommend_file(write(tmp_path / f"{FUNGI}_Foundations.txt", BOOK), corpus)
    assert result.recommended_course == FUNGI
    assert result.recommended_material_type is Kind.TEXTBOOK
    assert result.explicit_courses[0].source is CourseEvidenceSource.FILENAME
    build.assert_not_called()
    predict.assert_not_called()


@pytest.mark.parametrize(
    ("extension", "expected_source"),
    [
        ("pdf", CourseEvidenceSource.LEGACY_PDF),
        ("txt", CourseEvidenceSource.DOCUMENT_TEXT),
        ("md", CourseEvidenceSource.DOCUMENT_TEXT),
    ],
)
def test_explicit_course_conflicts_preserve_sources(
    tmp_path: Path,
    corpus: Config,
    extension: str,
    expected_source: CourseEvidenceSource,
) -> None:
    path = tmp_path / f"{MODEL}_homework2.{extension}"
    if extension == "pdf":
        make_pdf(path, [f"{FUNGI}\nHomework 2"])
    else:
        write(path, f"{FUNGI}\nHomework 2\n")
    result = recommend_file(path, corpus)
    assert result.status is Status.CONFLICTING_EVIDENCE
    assert result.original_classification.course_code == MODEL
    assert result.recommended_course is None
    assert result.course_prediction is None
    assert result.recommended_material_type is Kind.HOMEWORK
    assert result.recommended_material_number == 2
    assert result.conflicts[0].values == (FUNGI, MODEL)
    assert result.unresolved_fields == (Field.COURSE,)
    assert result.proposed_classification is None
    assert expected_source in {evidence.source for evidence in result.explicit_courses}


def test_multiple_registered_filename_courses(tmp_path: Path, config: Config) -> None:
    path = write(tmp_path / f"{FUNGI}_{MODEL}_hw7.txt", "")
    result = recommend_file(path, config)
    assert result.status is Status.CONFLICTING_EVIDENCE
    assert result.explicit_courses[0].courses == (FUNGI, MODEL)
    assert result.course_prediction is None


def test_pdf_course_metadata_and_sampled_pages(tmp_path: Path, config: Config) -> None:
    path = make_pdf(
        tmp_path / "homework2.pdf",
        ["Overview"] * 14 + [FUNGI],
        metadata={"/Title": f"{MODEL} | Homework 2"},
    )
    result = recommend_file(path, config)
    assert result.status is Status.CONFLICTING_EVIDENCE
    assert result.legacy_pdf and not result.legacy_pdf.matches
    assert {evidence.source for evidence in result.explicit_courses} == {
        CourseEvidenceSource.DOCUMENT_TEXT,
        CourseEvidenceSource.PDF_METADATA,
    }
    assert result.material_prediction.extraction.limitations
    assert result.material_prediction.extraction.inspected_pages[-1] == 15


@pytest.mark.parametrize(
    ("text", "field", "kind", "numbers"),
    [
        ("Flashcards\nQ: term\nA: definition", Field.MATERIAL_TYPE, None, None),
        ("Homework 3\nDue: Thursday", Field.MATERIAL_NUMBER, Kind.HOMEWORK, (2, 3)),
    ],
)
def test_material_conflicts(
    tmp_path: Path,
    config: Config,
    text: str,
    field: Field,
    kind: Kind | None,
    numbers: tuple[int, ...] | None,
) -> None:
    result = recommend_file(write(tmp_path / f"{MODEL}_homework2.txt", text), config)
    assert result.status is Status.CONFLICTING_EVIDENCE
    assert result.recommended_course == MODEL
    assert result.recommended_material_type is kind
    assert result.recommended_material_number is None
    assert result.conflicts[0].field is field
    if numbers:
        assert result.conflicts[0].values == numbers
    assert field in result.unresolved_fields
    assert result.proposed_relative_destination is None


def test_related_profiles_abstain_and_stay_in_active_scope(
    tmp_path: Path, config: Config
) -> None:
    references(config, MODEL, MODELING)
    references(config, FUNGI, MODELING)
    references(config, "ZORI221", MYCOLOGY)
    write(config.destination / "fall2096" / MODEL / "Textbooks" / "old.txt", BOOK)
    result = recommend_file(write(tmp_path / "Foundations.txt", BOOK), config)
    assert result.status is Status.PARTIAL
    assert (
        result.course_prediction
        and result.course_prediction.status is PredictionStatus.AMBIGUOUS
    )
    assert {profile.course_code for profile in result.profile_coverage} == {
        MODEL,
        FUNGI,
    }
    assert all(
        profile.coverage.eligible_documents == 2 for profile in result.profile_coverage
    )
    assert result.recommended_material_type is Kind.TEXTBOOK


def test_weak_similarity_abstains(tmp_path: Path, config: Config) -> None:
    words = [
        "lex" + "".join(chars) for chars in product(ascii_lowercase[:12], repeat=2)
    ]
    references(
        config,
        MODEL,
        (
            "Regression. Classification. Validation. " + " ".join(words[:72]),
            "Regression. Classification. Validation. " + " ".join(words[72:]),
        ),
    )
    references(config, FUNGI, MYCOLOGY)
    source = write(
        tmp_path / "notes.txt",
        "Regression. Classification. Validation. Basalt. Erosion. Sediment. Volcano. Calderas.",
    )
    result = recommend_file(source, config)
    assert result.status is Status.INSUFFICIENT_EVIDENCE
    assert (
        result.course_prediction
        and result.course_prediction.status is PredictionStatus.WEAK_SIMILARITY
    )
    assert result.recommended_course is None


def test_single_profile_and_missing_required_number(
    tmp_path: Path, config: Config
) -> None:
    references(config, MODEL, MODELING)
    result = recommend_file(write(tmp_path / "Foundations.txt", BOOK), config)
    assert result.status is Status.PARTIAL
    assert result.course_prediction
    assert result.course_prediction.status is PredictionStatus.SINGLE_USABLE_PROFILE
    assert result.course_prediction.ranked_similarities[0].course_code == MODEL

    explicit = recommend_file(
        write(tmp_path / f"{MODEL}_homework.txt", "Homework"), config
    )
    assert explicit.status is Status.PARTIAL
    assert explicit.recommended_material_type is Kind.HOMEWORK
    assert explicit.unresolved_fields == (Field.MATERIAL_NUMBER,)
    assert explicit.proposed_classification is None


def test_exact_byte_exclusion_and_reference_reuse(
    tmp_path: Path, corpus: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    candidate = write(tmp_path / "volume.txt", BOOK)
    exact_copy = write(
        corpus.destination / QUARTER / FUNGI / "Textbooks" / "renamed.txt", BOOK
    )
    digest = sha256(candidate.read_bytes()).hexdigest()
    build = Mock(wraps=recommendation.build_course_profiles)
    predict = Mock(wraps=recommendation.predict_course)
    monkeypatch.setattr(recommendation, "build_course_profiles", build)
    monkeypatch.setattr(recommendation, "predict_course", predict)
    engine = RecommendationEngine(corpus)

    first = write(tmp_path / "packet.txt", BOOK + "\nBibliography")
    engine.recommend(first)  # Cache a reference snapshot containing the exact copy.
    second = write(tmp_path / "second.txt", BOOK + "\nAppendix")
    engine.recommend(second)
    assert build.call_count == 1
    assert predict.call_count == 2

    excluded = engine.recommend(candidate)
    assert build.call_count == 2
    assert build.call_args.kwargs["exclude_content_identity"] == digest
    assert predict.call_args.kwargs["candidate_content_identity"] == digest
    assert excluded.candidate_content_identity == digest
    in_place = engine.recommend(exact_copy)
    assert in_place.course_prediction == excluded.course_prediction
    assert in_place.profile_coverage == excluded.profile_coverage
    assert in_place.candidate_content_identity == digest
    assert excluded.recommended_course == MODEL
    assert (
        next(
            p for p in excluded.profile_coverage if p.course_code == FUNGI
        ).coverage.candidates_excluded
        == 1
    )


@pytest.mark.parametrize(
    "stage", ["before_hash", "during_hash", "extraction", "prediction"]
)
def test_candidate_changes_discard_content(
    tmp_path: Path, corpus: Config, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    candidate = write(tmp_path / "packet.txt", BOOK)

    def update() -> None:
        candidate.write_text(BOOK.replace("Index", "Notes"), encoding="utf-8")

    if stage == "before_hash":
        original_hash = recommendation.hash_descriptor

        def change_before_hash(fd: int, **kwargs: object) -> str:
            update()
            return original_hash(fd, **kwargs)

        monkeypatch.setattr(recommendation, "hash_descriptor", change_before_hash)
    elif stage == "during_hash":
        original_read = os.read

        def change_during_read(fd: int, count: int) -> bytes:
            data = original_read(fd, count)
            if data:
                update()
            return data

        monkeypatch.setattr(hashing.os, "read", change_during_read)
    elif stage == "extraction":
        original_extract = recommendation.extract_document

        def change_after_extract(*args: object, **kwargs: object):
            extraction = original_extract(*args, **kwargs)
            update()
            return extraction

        monkeypatch.setattr(recommendation, "extract_document", change_after_extract)
    else:
        original_predict = recommendation.predict_course

        def change_during_prediction(*args: object, **kwargs: object):
            prediction = original_predict(*args, **kwargs)
            update()
            return prediction

        monkeypatch.setattr(recommendation, "predict_course", change_during_prediction)

    result = recommend_file(candidate, corpus)
    assert result.status is Status.CANDIDATE_CHANGED
    assert result.candidate_content_identity is None
    assert result.course_prediction is None
    assert result.profile_coverage == ()
    assert result.recommended_material_type is None
    assert result.proposed_classification is None
    assert result.material_prediction.extraction.status is ExtractionStatus.CHANGED


@pytest.mark.parametrize(
    ("filename", "body", "status", "extraction_status"),
    [
        ("packet.bin", b"anything", Status.UNSUPPORTED, ExtractionStatus.UNSUPPORTED),
        (
            "packet.pdf",
            b"not a PDF",
            Status.EXTRACTION_FAILED,
            ExtractionStatus.INVALID_PDF,
        ),
        (
            "packet.txt",
            b"\xff",
            Status.EXTRACTION_FAILED,
            ExtractionStatus.INVALID_ENCODING,
        ),
        (
            f"{MODEL}_homework2.pdf",
            b"not a PDF",
            Status.EXTRACTION_FAILED,
            ExtractionStatus.INVALID_PDF,
        ),
        (
            f"{MODEL}_homework2.docx",
            b"anything",
            Status.COMPLETE,
            ExtractionStatus.UNSUPPORTED,
        ),
    ],
)
def test_unsupported_and_malformed_sources(
    tmp_path: Path,
    config: Config,
    filename: str,
    body: bytes,
    status: Status,
    extraction_status: ExtractionStatus,
) -> None:
    path = tmp_path / filename
    path.write_bytes(body)
    result = recommend_file(path, config)
    assert result.status is status
    assert result.material_prediction.extraction.status is extraction_status
    assert result.course_prediction is None
    assert result.requires_user_approval
    assert bool(result.proposed_relative_destination) == filename.startswith(MODEL)


def test_unsafe_candidates_and_destination_escape(
    tmp_path: Path, config: Config
) -> None:
    source = write(tmp_path / "incoming" / f"{MODEL}_hw2.txt", "")
    link = tmp_path / "file-link.txt"
    link.symlink_to(source)
    parent_link = tmp_path / "parent-link"
    parent_link.symlink_to(source.parent, target_is_directory=True)
    hard_link = tmp_path / "hard-link.txt"
    hard_link.hardlink_to(source)
    fifo = tmp_path / "fifo.txt"
    os.mkfifo(fifo)
    for path in (
        link,
        parent_link / source.name,
        hard_link,
        source,
        fifo,
        Path(source.name),
        source.parent / ".." / source.name,
    ):
        result = recommend_file(path, config)
        assert result.status is Status.UNSAFE_PATH
        assert result.proposed_relative_destination is None
    hard_link.unlink()
    course_dir = config.destination / QUARTER / MODEL
    course_dir.mkdir(parents=True)
    (course_dir / "Homework").symlink_to(tmp_path / "outside", target_is_directory=True)
    result = recommend_file(source, config)
    assert result.status is Status.PARTIAL
    assert result.proposed_classification
    assert result.destination and not result.destination.generated
    assert result.proposed_absolute_destination is None
    assert not (tmp_path / "outside").exists()


def test_candidate_byte_cap_before_hash_and_extraction(
    tmp_path: Path, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "large.pdf"
    with path.open("wb") as stream:
        stream.truncate(MAX_DOCUMENT_BYTES + 1)
    for name in (
        "hash_descriptor",
        "extract_document",
        "detect_pdf_course",
        "build_course_profiles",
    ):
        monkeypatch.setattr(
            recommendation, name, Mock(side_effect=AssertionError(name))
        )
    result = recommend_file(path, config)
    assert result.status is Status.EXTRACTION_FAILED
    assert result.material_prediction.extraction.status is ExtractionStatus.TOO_LARGE
    assert result.candidate_content_identity is None


def test_cli_continues_using_original_classification(
    config: Config, isolated_config: Path
) -> None:
    save_config(config)
    name = f"{MODEL}exam2flashcards.txt"
    result = CliRunner().invoke(app, ["classify", name])
    assert result.exit_code == 0
    assert "Exams" in result.output
    assert "Flashcards" not in result.output


def test_reference_course_bound_and_batch_scope_switch(
    tmp_path: Path, corpus: Config
) -> None:
    active_courses = corpus.courses
    active_courses.extend(f"QORI{index}" for index in range(MAX_COURSES_PER_BUILD))
    engine = RecommendationEngine(corpus)
    source = write(tmp_path / "Foundations.txt", BOOK)
    result = engine.recommend(source)
    assert result.status is Status.COMPLETE
    assert [
        profile.course_code for profile in result.profile_coverage
    ] == active_courses
    assert all(
        profile.coverage.limitations == (ProfileLimitation.COURSE_LIMIT,)
        for profile in result.profile_coverage[MAX_COURSES_PER_BUILD:]
    )
    corpus.active_quarter = "fall2096"
    switched = engine.recommend(source)
    assert switched.status is Status.PARTIAL
    assert [profile.course_code for profile in switched.profile_coverage] == ["ZORI221"]
    assert switched.course_prediction
    assert switched.course_prediction.status is PredictionStatus.NO_USABLE_PROFILES


def test_explicit_pdf_course_can_complete_without_filename_course(
    tmp_path: Path, config: Config
) -> None:
    path = make_pdf(tmp_path / "homework5.pdf", [MODEL])
    result = recommend_file(path, config)
    assert result.status is Status.COMPLETE
    assert result.original_classification.course_code is None
    assert result.legacy_pdf and result.legacy_pdf.course_code == MODEL
    assert result.course_prediction is None
    assert result.proposed_relative_destination == Path(
        QUARTER, MODEL, "Homework", "Homework05", "homework.pdf"
    )


def test_recommendations_do_not_log_coursework(
    tmp_path: Path, corpus: Config, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "privatecourseworksentinel"
    caplog.set_level("DEBUG")
    source = make_pdf(
        tmp_path / "homework5.pdf", [MODEL, secret], metadata={"/Author": secret}
    )
    result = recommend_file(source, corpus)
    assert result.status is Status.COMPLETE
    assert secret not in caplog.text
    assert secret not in repr(result)


@pytest.mark.parametrize("suffix", ["-1", " - Part 2", "Part2", " (3)", "-v2"])
def test_lecture_suffix_retains_filename_number(tmp_path, config, suffix):
    source = make_pdf(tmp_path / f"{MODEL}-Lecture7{suffix}.pdf", ["Predictive models"])
    result = recommend_file(source, config)
    assert result.status is Status.COMPLETE
    assert result.recommended_material_number == 7


@pytest.mark.parametrize(
    ("heading", "kind", "number"),
    [
        ("Lecture 03 | Part 1", Kind.LECTURE, 3),
        ("Lecture 06 - Part II", Kind.LECTURE, 6),
        ("Lecture No. 05", Kind.LECTURE, 5),
        ("Lecture\n03\nPart 1", Kind.LECTURE, 3),
        ("Homework 04: Model Fitting", Kind.HOMEWORK, 4),
        ("Midterm Exam 02", Kind.EXAM, 2),
    ],
)
def test_generic_pdf_academic_title_page(tmp_path, config, heading, kind, number):
    source = make_pdf(
        tmp_path / "packet.pdf",
        [
            f"NEXA 281: Data Analysis\nAvery Smith\nExample University\nFall 2096\n{heading}\nModel Fitting"
        ],
    )
    result = recommend_file(source, config)
    assert result.status is Status.COMPLETE
    assert result.recommended_course == MODEL
    assert result.recommended_material_type is kind
    assert result.recommended_material_number == number


def test_generic_lecture_later_introductory_page(tmp_path, config):
    source = make_pdf(
        tmp_path / "packet.pdf",
        [
            f"{MODEL}: Data Analysis",
            "Avery Smith",
            "Example University",
            "Lecture 08 | Part 1",
        ]
        + ["Predictive models"] * 24,
    )
    result = recommend_file(source, config)
    assert result.status is Status.COMPLETE
    assert result.recommended_material_number == 8


def test_large_generic_lecture_pdf(tmp_path, config):
    source = make_pdf(
        tmp_path / "packet.pdf",
        [f"{MODEL}: Data Analysis\nLecture 3"],
        attachment_size=29 * 1024 * 1024,
    )
    assert source.stat().st_size > 29 * 1024 * 1024
    result = recommend_file(source, config)
    assert result.status is Status.COMPLETE
    assert result.recommended_material_number == 3
    assert result.candidate_content_identity is not None

    target = config.destination / config.quarter / MODEL / "Textbooks" / "packet.pdf"
    target.parent.mkdir(parents=True)
    source.rename(target)
    profile = build_course_profiles(config)[0]
    assert profile.coverage.input_bytes_budgeted == target.stat().st_size
    assert profile.samples[0].content_identity == result.candidate_content_identity


def test_generic_book_publication_and_front_matter(tmp_path, config):
    pages = (
        [
            f"{MODEL}\nField Methods\nAn Introduction to Practical Measurement\nAvery Smith",
            "Northfield University Press\nSecond Edition\nCopyright 2091",
            "ISBN 978 1 234 56789 7\nAll rights reserved",
            "Preface\nThis work introduces practical techniques.",
            "Contents\n1 Measurement\n2 Calibration",
        ]
        + ["Measurement and calibration"] * 30
        + ["Bibliography", "Index"]
    )
    source = make_pdf(
        tmp_path / "packet.pdf", pages, metadata={"/Author": "Avery Smith"}
    )
    result = recommend_file(source, config)
    assert result.status is Status.COMPLETE
    assert result.recommended_material_type is Kind.TEXTBOOK


def test_abbreviated_exam_number_is_preserved_but_can_conflict(tmp_path, config):
    source = write(tmp_path / f"{MODEL} practice e2.txt", "No academic heading")
    assert recommend_file(source, config).recommended_material_number == 2
    source.write_text("Practice Exam 3", encoding="utf-8")
    result = recommend_file(source, config)
    assert result.status is Status.CONFLICTING_EVIDENCE
    assert result.recommended_material_number is None
    assert result.conflicts[0].values == (2, 3)


def test_introductory_numbered_headings_of_different_types_conflict(tmp_path, config):
    source = make_pdf(
        tmp_path / "packet.pdf",
        [f"{MODEL}: Data Analysis\nLecture 3", "Homework 4: Model Fitting"],
    )
    result = recommend_file(source, config)
    assert result.status is Status.CONFLICTING_EVIDENCE
    assert result.proposed_relative_destination is None
    assert result.unresolved_fields == (Field.MATERIAL_TYPE,)
    assert {str(value) for value in result.conflicts[0].values} == {
        Kind.LECTURE.value,
        Kind.HOMEWORK.value,
    }


def test_suffixed_lecture_conflicts_with_explicit_other_number(tmp_path, config):
    source = make_pdf(tmp_path / f"{MODEL}-Lecture7-1.pdf", ["Lecture 8 | Part 1"])
    result = recommend_file(source, config)
    assert result.status is Status.CONFLICTING_EVIDENCE
    assert result.recommended_material_number is None
    assert result.conflicts[0].values == (7, 8)


def test_book_like_title_and_single_chapter_are_insufficient(tmp_path, config):
    source = make_pdf(
        tmp_path / "packet.pdf",
        [
            f"{MODEL}\nMethods in Data Analysis\nAn Introduction to Practical Measurement",
            "Chapter 2 Further Reading",
        ],
        metadata={"/Author": "Avery Smith", "/Title": "Fields: Practical Measurement"},
    )
    result = recommend_file(source, config)
    assert result.recommended_material_type is None
    assert result.status is Status.PARTIAL


def test_abbreviated_practice_exam_conflicts_with_document_title(tmp_path, config):
    source = write(tmp_path / f"{MODEL} practice e2.txt", "Homework 3")
    result = recommend_file(source, config)
    assert result.status is Status.CONFLICTING_EVIDENCE
    assert result.recommended_material_type is None
    assert result.recommended_material_number is None
    assert result.conflicts[0].field is Field.MATERIAL_TYPE


@pytest.mark.parametrize(
    ("body", "metadata", "expected_status", "rivals"),
    [
        (
            PRACTICE_TASKS,
            {"/Title": "Homework"},
            MaterialPredictionStatus.AMBIGUOUS,
            {Kind.EXAM: 5, Kind.HOMEWORK: 4},
        ),
        ("Distribution of estimates", {}, MaterialPredictionStatus.RECOMMENDED, {}),
    ],
)
def test_reliable_practice_filename_survives_inconclusive_pdf(
    tmp_path, body, metadata, expected_status, rivals
):
    config = Config(QUARTER, tmp_path / "organized", courses=["DSC140A"])
    source = make_pdf(tmp_path / PRACTICE_FILENAME, [body], metadata=metadata)

    result = recommend_file(source, config)

    assert result.material_prediction.extraction.status is ExtractionStatus.SUCCESS
    assert result.material_prediction.status is expected_status
    assert {
        item.material_type: item.score
        for item in result.material_prediction.candidates
        if item.material_type is not Kind.PRACTICE_EXAM
    } == rivals
    assert result.original_classification.material_type is Kind.PRACTICE_EXAM
    assert result.original_classification.material_number == 2
    assert result.status is Status.COMPLETE
    assert result.recommended_material_type is Kind.PRACTICE_EXAM
    assert result.recommended_material_number == 2
    assert result.proposed_relative_destination == Path(
        QUARTER, "DSC140A", "Exams", "Exam02", "practice.pdf"
    )
    assert not result.conflicts


def test_compact_practice_filename_survives_weak_pdf_signals(tmp_path):
    config = Config(QUARTER, tmp_path / "organized", courses=[MODEL])
    source = make_pdf(
        tmp_path / f"{MODEL}_practiceproblemse03.pdf",
        [PRACTICE_TASKS],
        metadata={"/Title": "Homework"},
    )
    result = recommend_file(source, config)
    assert result.original_classification.material_type is Kind.UNKNOWN
    assert result.status is Status.COMPLETE
    assert result.recommended_material_type is Kind.PRACTICE_EXAM
    assert result.recommended_material_number == 3


@pytest.mark.parametrize("title", ["Exam 2", "Exam 2 Solutions", "Homework 2"])
def test_strong_pdf_title_conflicts_with_explicit_practice_filename(tmp_path, title):
    config = Config(QUARTER, tmp_path / "organized", courses=["DSC140A"])
    source = make_pdf(tmp_path / PRACTICE_FILENAME, [title, PRACTICE_TASKS])
    result = recommend_file(source, config)
    assert result.status is Status.CONFLICTING_EVIDENCE
    assert result.conflicts[0].field is Field.MATERIAL_TYPE
    assert result.proposed_classification is None


@pytest.mark.parametrize(
    "stem",
    [
        "e2",
        "practice_problems",
        "e2_e3_practice_problems",
        "e2_practice_problems_homework3",
        "lecture_4.2",
    ],
)
def test_subthreshold_pdf_signals_cannot_resolve_ambiguous_filename(tmp_path, stem):
    config = Config(QUARTER, tmp_path / "organized", courses=["DSC140A"])
    source = make_pdf(
        tmp_path / f"DSC140A_{stem}.pdf",
        [PRACTICE_TASKS],
        metadata={"/Title": "Homework"},
    )
    result = recommend_file(source, config)
    assert result.status in {Status.PARTIAL, Status.CONFLICTING_EVIDENCE}
    assert result.proposed_classification is None


def test_strong_pdf_title_corrects_generic_download_label(tmp_path, config):
    source = make_pdf(tmp_path / f"{MODEL} homework (17).pdf", ["Midterm II"])
    result = recommend_file(source, config)
    assert result.original_classification.material_type is Kind.HOMEWORK
    assert result.status is Status.COMPLETE
    assert result.recommended_material_type is Kind.EXAM
    assert result.recommended_material_number == 2


def test_incidental_opening_sentence_is_not_an_authoritative_heading(tmp_path, config):
    source = make_pdf(
        tmp_path / "packet.pdf",
        [f"{MODEL}: Course schedule\nHomework 3 was optional last year."],
    )
    result = recommend_file(source, config)
    assert result.status is Status.PARTIAL
    assert result.recommended_material_type is None


@pytest.mark.parametrize("fragment", ["4.2", "4 and 2", "4 - 2", "4-2-26"])
def test_ambiguous_filename_digits_do_not_restore_legacy_number(
    tmp_path, config, fragment
):
    source = make_pdf(
        tmp_path / f"{MODEL} Lecture {fragment}.pdf", ["Predictive models"]
    )
    result = recommend_file(source, config)
    assert result.original_classification.material_number == 4
    assert result.status is Status.PARTIAL
    assert result.recommended_material_number is None
