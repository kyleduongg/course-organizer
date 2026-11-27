"""Synthetic reference corpora and candidates for the local similarity model."""

import math
from dataclasses import replace
from hashlib import sha256
from itertools import product
from pathlib import Path
from string import ascii_lowercase

import pytest

from course_organizer import similarity
from course_organizer.config import Config
from course_organizer.content import (
    DocumentFormat,
    DocumentMetadata,
    ExtractionResult,
    ExtractionStatus,
    extract_document,
)
from course_organizer.hashing import hash_file, regular_identity
from course_organizer.profiles import (
    CourseProfile,
    DocumentSample,
    ProfileStatus,
    build_course_profiles,
)
from course_organizer.similarity import PredictionStatus, predict_course

QUARTER = "spring2094"
FIRST = "SYN307"
SECOND = "MOCK412B"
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
CANDIDATE = (
    "Statistical learning compares regression coefficients and classification models. "
    "Training observations estimate predictive accuracy and validation error."
)


def extract(text: str) -> ExtractionResult:
    return ExtractionResult(ExtractionStatus.SUCCESS, DocumentFormat.TEXT, text)


def profile(code: str, *texts: str) -> CourseProfile:
    return CourseProfile(
        code,
        QUARTER,
        ProfileStatus.READY,
        tuple(
            DocumentSample(
                Path("StudyGuides/statistical-learning-regression.txt"),
                sha256(text.encode()).hexdigest(),
                DocumentFormat.TEXT,
                text,
                None,
                (),
                False,
                False,
            )
            for text in texts
        ),
    )


@pytest.fixture
def references() -> tuple[CourseProfile, CourseProfile]:
    return profile(FIRST, *MODELING), profile(SECOND, *MYCOLOGY)


def test_subject_match_and_shared_contributions(
    references: tuple[CourseProfile, CourseProfile],
) -> None:
    result = predict_course(extract(CANDIDATE), references)
    assert result.status is PredictionStatus.RECOMMENDED
    assert result.recommended_course == FIRST
    best, other = result.ranked_similarities
    assert best.similarity > 0.5
    assert other.similarity == 0.0  # A measured zero for a usable profile.
    assert result.margin == best.similarity
    assert result.vocabulary_coverage.fraction > 0.8
    phrases = {term.term for term in best.shared_terms}
    assert {"statistical learning", "regression coefficients"} <= phrases
    weights = [term.contribution for term in best.shared_terms]
    assert weights == sorted(weights, reverse=True)
    assert all(weight > 0 for weight in weights)
    assert sum(weights) <= best.similarity + 1e-12
    assert all(
        math.isfinite(item.similarity) and 0 <= item.similarity <= 1
        for item in result.ranked_similarities
    )


def test_related_courses_can_still_be_separated(
    references: tuple[CourseProfile, CourseProfile],
) -> None:
    other = profile(
        SECOND,
        "Statistical learning compares sequential forecasts with seasonal "
        "autoregressive smoothing and lagged autocorrelation.",
        "Regression coefficients estimate seasonality. Forecasting models "
        "use rolling windows and lagged autocorrelation.",
    )
    result = predict_course(extract(CANDIDATE), (other, references[0]))
    assert result.recommended_course == FIRST
    assert result.ranked_similarities[1].similarity > 0


@pytest.mark.parametrize("exact_tie", [True, False])
def test_close_competitors_abstain_deterministically(exact_tie: bool) -> None:
    second = MODELING if exact_tie else (MODELING[0] + " Bootstrap.", MODELING[1])
    profiles = (profile(FIRST, *MODELING), profile(SECOND, *second))
    result = predict_course(extract(CANDIDATE), profiles)
    assert result == predict_course(extract(CANDIDATE), profiles[::-1])
    assert result.status is PredictionStatus.AMBIGUOUS
    assert result.recommended_course is None
    assert result.margin is not None and result.margin < similarity.MIN_MARGIN
    if exact_tie:
        assert result.margin == 0
        assert [score.course_code for score in result.ranked_similarities] == sorted(
            (FIRST, SECOND)
        )
    else:
        assert result.margin > 0


def test_out_of_domain_and_unseen_words(
    references: tuple[CourseProfile, CourseProfile],
) -> None:
    result = predict_course(
        extract("Basalt erosion deposits sedimentary strata near volcanic calderas."),
        references,
    )
    assert result.status is PredictionStatus.INSUFFICIENT_OVERLAP
    assert result.recommended_course is None
    assert result.vocabulary_coverage.known_words == 0
    assert all(item.similarity == 0 for item in result.ranked_similarities)


def test_weak_similarity_despite_sufficient_overlap() -> None:
    filler = [
        "lex" + "".join(chars) for chars in product(ascii_lowercase[:12], repeat=2)
    ]
    prefix = "Regression. Classification. Validation."
    first = profile(
        FIRST,
        prefix + " ".join(filler[:72]),
        prefix + " ".join(filler[72:]),
    )
    result = predict_course(
        extract(
            "Regression. Classification. Validation. Basalt. Erosion. "
            "Sediment. Volcano. Calderas."
        ),
        (first, profile(SECOND, *MYCOLOGY)),
    )
    assert result.status is PredictionStatus.WEAK_SIMILARITY
    assert result.recommended_course is None
    assert result.vocabulary_coverage == similarity.VocabularyCoverage(3, 8)
    assert 0 < result.ranked_similarities[0].similarity < similarity.MIN_SIMILARITY


def test_small_familiar_fragment_cannot_decide_an_unfamiliar_document(
    references: tuple[CourseProfile, CourseProfile],
) -> None:
    unknown = " ".join(
        "lex" + "".join(chars) for chars in product(ascii_lowercase[:9], repeat=2)
    )
    baseline = predict_course(extract(CANDIDATE), references)
    result = predict_course(extract(CANDIDATE + " " + unknown), references)
    assert result.ranked_similarities == baseline.ranked_similarities
    assert result.vocabulary_coverage.known_words >= similarity.MIN_KNOWN_WORDS
    assert result.vocabulary_coverage.fraction < similarity.MIN_VOCABULARY_COVERAGE
    assert result.status is PredictionStatus.INSUFFICIENT_OVERLAP
    assert result.recommended_course is None


@pytest.mark.parametrize(
    "candidate",
    [
        extract(""),
        extract("Regression " * 90),
        extract("SYN - 307 MOCK 412 B. Course syllabus deadline page 42." * 20),
        replace(extract(CANDIDATE), status=ExtractionStatus.UNAVAILABLE),
        replace(extract(""), metadata=DocumentMetadata(title=CANDIDATE)),
    ],
)
def test_insufficient_text(
    candidate: ExtractionResult, references: tuple[CourseProfile, CourseProfile]
) -> None:
    result = predict_course(candidate, references)
    assert result.status is PredictionStatus.INSUFFICIENT_CONTENT
    assert result.recommended_course is None
    assert not result.ranked_similarities


def test_unavailable_profiles_keep_evidence_and_have_no_scores(
    references: tuple[CourseProfile, CourseProfile],
) -> None:
    statuses = (
        ProfileStatus.MISSING,
        ProfileStatus.SPARSE,
        ProfileStatus.INACCESSIBLE,
        ProfileStatus.UNUSABLE,
        ProfileStatus.EMPTY,
        ProfileStatus.LIMITED,
    )
    unavailable = tuple(
        CourseProfile(f"VOID{index}", QUARTER, status, explanation="Source reason.")
        for index, status in enumerate(statuses)
    )
    result = predict_course(extract(CANDIDATE), unavailable)
    assert result.status is PredictionStatus.NO_USABLE_PROFILES
    assert not result.ranked_similarities
    assert [item.profile_status for item in result.unavailable_profiles] == list(
        statuses
    )
    assert all(
        item.explanation == "Source reason." for item in result.unavailable_profiles
    )
    scored = predict_course(extract(CANDIDATE), unavailable + references)
    assert scored.unavailable_profiles == result.unavailable_profiles
    assert len(scored.ranked_similarities) == 2
    assert scored.recommended_course == FIRST


def test_single_profile_scores_but_abstains(
    references: tuple[CourseProfile, CourseProfile],
) -> None:
    result = predict_course(extract(CANDIDATE), references[:1])
    assert result.status is PredictionStatus.SINGLE_USABLE_PROFILE
    assert result.recommended_course is result.margin is None
    assert result.ranked_similarities[0].similarity > 0.5


def test_unequal_reference_counts_and_row_normalization() -> None:
    extra = (
        "Oscillation frequency measures harmonic modes in resonant cavities.",
        "Optical interferometry reconstructs wavefront phase from diffraction fringes.",
        "Surface tension drives capillary flow along narrow channels.",
        "Magnetic flux induces electrical current through conductive loops.",
    )
    result = predict_course(
        extract(CANDIDATE),
        (profile(FIRST, *MODELING), profile(SECOND, *MODELING, *extra)),
    )
    assert result.recommended_course == FIRST
    smaller, larger = result.ranked_similarities
    assert smaller.similarity > larger.similarity > 0


def test_duplicates_and_artifacts_do_not_add_weight(
    references: tuple[CourseProfile, CourseProfile],
) -> None:
    first, other = references
    sample = first.samples[0]
    duplicated = replace(
        first,
        samples=first.samples
        + (
            replace(sample, relative_path=Path("StudyGuides/copy.md")),
            replace(sample, content_identity="9" * 64, text=sample.text.upper()),
        ),
    )
    decorated = extract(
        CANDIDATE + "\n" + "sYn – 307\nMOCK 412 B\nCOURSE SYLLABUS PAGE 04\n" * 50
    )
    assert predict_course(decorated, (duplicated, other)) == predict_course(
        extract(CANDIDATE), references
    )
    repeated = profile(FIRST, MODELING[0], MODELING[0] + "\n" + MODELING[0])
    unusable = predict_course(extract(CANDIDATE), (repeated,))
    assert unusable.status is PredictionStatus.NO_USABLE_PROFILES
    assert unusable.unavailable_profiles[0].profile_status is ProfileStatus.READY


def test_vocabulary_and_idf_use_reference_documents_only(
    references: tuple[CourseProfile, CourseProfile], monkeypatch: pytest.MonkeyPatch
) -> None:
    fit_reference = similarity._fit_reference
    observed = []

    def capture(documents):
        vectorizer, matrix, rows = fit_reference(documents)
        observed.append(dict(zip(vectorizer.get_feature_names_out(), vectorizer.idf_)))
        assert matrix.format == "csr"
        for squared_length in matrix.multiply(matrix).sum(axis=1).A1:
            assert squared_length == pytest.approx(1)
        return vectorizer, matrix, rows

    monkeypatch.setattr(similarity, "_fit_reference", capture)
    first = predict_course(extract(CANDIDATE), references)
    second = predict_course(extract(CANDIDATE + " Quasar."), references)
    assert observed[0] == observed[1]
    assert "quasar" not in observed[0]
    assert observed[0]["regression"] == pytest.approx(1 + math.log(5 / 3))
    assert observed[0]["hyphae"] == pytest.approx(1 + math.log(5 / 2))
    assert first.ranked_similarities == second.ranked_similarities
    assert (
        second.vocabulary_coverage.total_words
        == first.vocabulary_coverage.total_words + 1
    )


def test_vocabulary_cap() -> None:
    words = tuple("".join(letters) for letters in product(ascii_lowercase, repeat=3))
    chunks = tuple(words[index : index + 2000] for index in range(0, len(words), 2000))
    vectorizer, matrix, _ = similarity._fit_reference({FIRST: chunks})
    assert len(vectorizer.vocabulary_) == matrix.shape[1] == similarity.MAX_VOCABULARY


def test_course_starved_by_vocabulary_cap_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(similarity, "MAX_VOCABULARY", 3)
    first = profile(
        FIRST,
        "Regression. Classification. Validation. " * 6 + "Predictors.",
        "Regression. Classification. Validation. " * 5 + "Coefficients.",
    )
    result = predict_course(extract(CANDIDATE), (first, profile(SECOND, *MYCOLOGY)))
    assert [item.course_code for item in result.ranked_similarities] == [FIRST]
    assert result.unavailable_profiles[0].course_code == SECOND
    assert "bounded vocabulary" in result.unavailable_profiles[0].explanation
    assert result.recommended_course is None


def test_candidate_exclusion_and_read_only_workflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.chdir(tmp_path)
    config = Config(QUARTER, tmp_path / "academic", [FIRST, SECOND])

    def write_material(course: str, name: str, text: str) -> Path:
        folder = config.destination / QUARTER / course / "StudyGuides"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_text(text, encoding="utf-8")
        return path

    path = tmp_path / "candidate.txt"
    path.write_text(CANDIDATE, encoding="utf-8")
    for course, texts in ((FIRST, MODELING), (SECOND, MYCOLOGY)):
        write_material(course, "candidate-copy.txt", CANDIDATE)
        for index, text in enumerate(texts):
            write_material(course, f"sample-{index}.txt", text)
    write_material(FIRST, "sample-duplicate.md", MODELING[0])

    def snapshot():
        return {
            item.relative_to(tmp_path): (
                item.stat().st_mode,
                item.stat().st_mtime_ns,
                item.read_bytes() if item.is_file() else None,
            )
            for item in tmp_path.rglob("*")
        }

    before = snapshot()
    identity = regular_identity(path)
    candidate = extract_document(path, expected_identity=identity)
    digest = hash_file(path, identity)
    references = build_course_profiles(config, exclude_content_identity=digest)
    assert [item.coverage.candidates_excluded for item in references] == [1, 1]
    assert references[0].coverage.duplicates_excluded == 1
    assert all(
        sample.content_identity != digest for p in references for sample in p.samples
    )
    result = predict_course(candidate, references, candidate_content_identity=digest)
    prebuilt = build_course_profiles(config)
    assert (
        predict_course(candidate, prebuilt, candidate_content_identity=digest) == result
    )
    assert predict_course(candidate, prebuilt).ranked_similarities[1].similarity > 0
    assert result.recommended_course == FIRST
    assert result.ranked_similarities[1].similarity == 0
    assert snapshot() == before
    assert not caplog.records


def test_section_fallback_discriminates_overlapping_courses():
    common = " ".join(
        "shared" + "".join(chars) for chars in product(ascii_lowercase[:16], repeat=2)
    )
    first_section = "Isotonic monotonic calibration reliability binning probability"
    second_section = "Conformal exchangeability quantile coverage intervals residuals"
    rival_section = (
        "Seasonality autoregressive forecasting lagged autocorrelation smoothing"
    )
    references = (
        profile(FIRST, common, first_section, second_section),
        profile(SECOND, common, rival_section),
    )
    candidate = extract(f"{common}\n\n{first_section}\n\n{second_section}")
    result = predict_course(candidate, references)
    assert result.margin is not None and 0 <= result.margin < similarity.MIN_MARGIN
    assert result.recommended_course == FIRST
    assert "sections" in result.explanation

    mixed = replace(candidate, text=candidate.text + "\n\n" + rival_section)
    prediction = predict_course(mixed, references)
    assert prediction.status is PredictionStatus.AMBIGUOUS
    assert prediction.recommended_course is None
    assert "sections" in prediction.explanation

    unrelated = extract(
        "Basalt erosion deposits sedimentary strata near volcanic calderas.\n\n"
        "Glaciers excavate valleys and transport granite boulders across moraines."
    )
    assert (
        predict_course(unrelated, references).status
        is PredictionStatus.INSUFFICIENT_OVERLAP
    )


def test_unique_required_textbook_citation_breaks_close_match():
    common = " ".join(
        "shared" + "".join(chars) for chars in product(ascii_lowercase[:18], repeat=2)
    )
    topic = "Isotonic monotonic calibration reliability binning probability"
    rival = "Calibrated regression coefficient precision validation smoothing"
    title = "Foundations of Probabilistic Calibration"
    required = f"{topic}\nRequired textbook: {title}"
    references = (profile(FIRST, common, required), profile(SECOND, common, rival))
    candidate = replace(
        extract(f"{common}\n\n{topic}"),
        file_format=DocumentFormat.PDF,
        metadata=DocumentMetadata(title=title),
    )
    result = predict_course(candidate, references)
    assert result.margin is not None and 0 <= result.margin < similarity.MIN_MARGIN
    assert result.recommended_course == FIRST
    assert "cites" in result.explanation

    no_title = replace(candidate, metadata=DocumentMetadata())
    assert predict_course(no_title, references).status is PredictionStatus.AMBIGUOUS
    excluded = predict_course(
        candidate,
        references,
        candidate_content_identity=sha256(required.encode()).hexdigest(),
    )
    assert excluded.recommended_course is None
