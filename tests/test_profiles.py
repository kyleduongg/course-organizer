"""Profile generation against an isolated, synthetic academic destination."""

from pathlib import Path

import pytest
from test_content import make_pdf

from course_organizer import profiles
from course_organizer.config import Config
from course_organizer.content import (
    MAX_DOCUMENT_BYTES,
    DocumentFormat,
    ExtractionStatus,
)
from course_organizer.hashing import hash_file, regular_identity
from course_organizer.profiles import (
    ProfileLimitation,
    ProfileStatus,
    build_course_profiles,
)

QUARTER = "spring2091"
COURSE = "SYN101"
OTHER = "MOCK206A"


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(
        QUARTER,
        tmp_path / "academic",
        quarters={QUARTER: [COURSE, OTHER], "winter2091": [COURSE]},
    )


def material(
    config: Config,
    relative: str,
    data: str | bytes,
    *,
    course: str = COURSE,
    quarter: str = QUARTER,
) -> Path:
    path = config.destination / quarter / course / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode() if isinstance(data, str) else data)
    return path


def test_distinct_courses_quarter_registration_and_formats(config: Config) -> None:
    material(
        config, "Syllabus/syllabus.TXT", "Oscillations and coupled pendulums. " * 9
    )
    material(
        config, "Homework/Homework01/homework.markdown", "Damping and resonance. " * 9
    )
    slides = material(config, "Lectures/Lecture01/slides.pdf", "")
    make_pdf(slides, ["Normal modes", "Forced oscillation"])
    material(
        config, "Syllabus/syllabus.md", "Alpine mycology specimens. " * 9, course=OTHER
    )
    material(
        config,
        "StudyGuides/spores.txt",
        "Spore dispersal mechanisms. " * 9,
        course=OTHER,
    )
    material(config, "Syllabus/syllabus.md", "Prior quarter", quarter="winter2091")
    material(config, "Syllabus/syllabus.md", "Unregistered course", course="OUT300")
    downloads = config.destination.parent / "Downloads"
    downloads.mkdir()
    (downloads / "syllabus.md").write_text("Source material", encoding="utf-8")

    first, second = build_course_profiles(config)
    assert [(p.course_code, p.quarter, p.status) for p in (first, second)] == [
        (COURSE, QUARTER, ProfileStatus.READY),
        (OTHER, QUARTER, ProfileStatus.READY),
    ]
    assert first.coverage.eligible_documents == first.coverage.extracted_documents == 3
    assert (
        second.coverage.eligible_documents == second.coverage.extracted_documents == 2
    )
    assert [s.file_format for s in first.samples] == [
        DocumentFormat.TEXT,
        DocumentFormat.PDF,
        DocumentFormat.MARKDOWN,
    ]
    assert "coupled pendulums" in first.samples[0].text
    assert first.samples[1].inspected_pages == (1, 2)
    assert "Forced oscillation" in first.samples[1].text
    assert "Alpine mycology" in second.samples[0].text
    assert "coupled pendulums" not in repr(first)


def test_sampling_balanced_deterministic_and_bounded(config: Config) -> None:
    for index in reversed(range(14)):
        material(
            config,
            f"Lectures/Lecture{index + 1:02d}/slides.txt",
            f"{index} waveform " * 3000,
        )
    for path in (
        "Syllabus/syllabus.md",
        "Textbooks/waves.txt",
        "StudyGuides/exercises.txt",
    ):
        material(config, path, f"{path} " * 1500)

    first = build_course_profiles(config)[0]
    assert build_course_profiles(config)[0] == first
    assert first.coverage.eligible_documents == 17
    assert (
        first.coverage.inspected_documents
        == first.coverage.extracted_documents
        == profiles.MAX_SAMPLES_PER_COURSE
    )
    assert first.coverage.extracted_characters == profiles.MAX_CHARACTERS_PER_COURSE
    assert ProfileLimitation.SAMPLE_LIMIT in first.coverage.limitations
    assert [s.relative_path.parts[0] for s in first.samples[:4]] == [
        "Syllabus",
        "Lectures",
        "Textbooks",
        "StudyGuides",
    ]
    assert first.samples[1].relative_path == Path("Lectures/Lecture01/slides.txt")
    assert all(s.truncated and s.incomplete for s in first.samples)


def test_duplicate_and_candidate_exclusion_are_by_bytes(config: Config) -> None:
    path = material(config, "Syllabus/syllabus.txt", "Quantum tunneling")
    material(config, "Lectures/Lecture01/transcript.md", path.read_bytes())
    material(config, "StudyGuides/barriers.txt", "Potential barriers")
    material(config, "Syllabus/syllabus.md", path.read_bytes(), course=OTHER)

    first, second = build_course_profiles(config)
    assert first.coverage.duplicates_excluded == 1
    assert second.coverage.duplicates_excluded == 0
    assert len(first.samples) == 2
    digest = hash_file(path, regular_identity(path))
    assert first.samples[0].content_identity == digest
    first, second = build_course_profiles(
        config, exclude_content_identity=digest.upper()
    )
    assert first.coverage.candidates_excluded == 2
    assert second.coverage.candidates_excluded == 1
    assert second.status is ProfileStatus.UNUSABLE
    assert first.coverage.duplicates_excluded == 0
    assert [sample.text for sample in first.samples] == ["Potential barriers"]
    with pytest.raises(ValueError, match="SHA-256"):
        build_course_profiles(config, exclude_content_identity=str(path))


def test_missing_empty_sparse_and_unusable(config: Config) -> None:
    empty = config.destination / QUARTER / COURSE
    empty.mkdir(parents=True)
    first, second = build_course_profiles(config)
    assert (first.status, second.status) == (ProfileStatus.EMPTY, ProfileStatus.MISSING)
    assert not (empty.parent / OTHER).exists()
    assert first.explanation and second.explanation
    material(config, "Syllabus/syllabus.docx", "Unsupported")
    material(config, "Syllabus/.hidden.md", "Hidden")
    material(config, "Syllabus/unorganized/notes.md", "Nested")
    material(config, "Lectures/Lecture1/slides.md", "Noncanonical")
    material(config, "Elsewhere/notes.md", "Unorganized")
    assert build_course_profiles(config)[0].status is ProfileStatus.EMPTY

    material(config, "Syllabus/syllabus.txt", b"\xff")
    material(config, "Lectures/Lecture01/slides.pdf", "Invalid PDF")
    material(config, "StudyGuides/blank.md", " \n\t")
    first = build_course_profiles(config)[0]
    assert first.status is ProfileStatus.UNUSABLE
    assert first.coverage.eligible_documents == 3
    assert dict(first.coverage.failures) == {
        ExtractionStatus.INVALID_ENCODING: 1,
        ExtractionStatus.INVALID_PDF: 1,
        ExtractionStatus.NO_TEXT: 1,
    }
    material(config, "Homework/Homework01/homework.txt", "A small sample.")
    first = build_course_profiles(config)[0]
    assert first.status is ProfileStatus.SPARSE
    assert first.coverage.extracted_documents == 1


def test_unsafe_directories_files_and_root(config: Config, tmp_path: Path) -> None:
    external = tmp_path / "outside"
    external.mkdir()
    target = external / "notes.txt"
    target.write_text("Outside words", encoding="utf-8")
    course = config.destination / QUARTER / COURSE
    (course / "Syllabus").mkdir(parents=True)
    (course / "Syllabus/linked.txt").symlink_to(target)
    (course / "Syllabus/hardlink.txt").hardlink_to(target)
    (course / "Lectures").mkdir()
    (course / "Lectures/Lecture01").symlink_to(external, target_is_directory=True)
    (course / "Textbooks").symlink_to(external, target_is_directory=True)
    (course.parent / OTHER).symlink_to(external, target_is_directory=True)
    first, second = build_course_profiles(config)
    assert first.status is second.status is ProfileStatus.INACCESSIBLE
    assert not first.samples and not second.samples
    assert first.coverage.eligible_documents == 0
    assert ProfileLimitation.UNSAFE_ENTRY in first.coverage.limitations
    root_alias = tmp_path / "root_alias"
    root_alias.symlink_to(config.destination, target_is_directory=True)
    assert (
        build_course_profiles(Config(QUARTER, root_alias, [COURSE]))[0].status
        is ProfileStatus.INACCESSIBLE
    )
    traversal = Config(QUARTER, config.destination / ".." / "academic", [COURSE])
    assert build_course_profiles(traversal)[0].status is ProfileStatus.INACCESSIBLE


def test_changed_file_between_hash_and_extraction(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = material(config, "Syllabus/syllabus.txt", "Original")
    candidate = config.destination.parent / "candidate.txt"
    candidate.write_text("Excluded replacement", encoding="utf-8")
    digest = hash_file(candidate, regular_identity(candidate))

    def replace_after_hash(path: Path, identity: profiles.FileIdentity) -> str:
        hashed = hash_file(path, identity)
        candidate.replace(path)
        return hashed

    monkeypatch.setattr(profiles, "hash_file", replace_after_hash)
    result = build_course_profiles(config, exclude_content_identity=digest)[0]
    assert path.read_text(encoding="utf-8") == "Excluded replacement"
    assert result.status is ProfileStatus.INACCESSIBLE
    assert dict(result.coverage.failures) == {ExtractionStatus.CHANGED: 1}
    assert not result.samples


def test_hash_failure_is_reported(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    material(config, "Syllabus/syllabus.txt", "Permission failure fixture")

    def denied(*args: object) -> str:
        raise PermissionError("Synthetic permission denial")

    monkeypatch.setattr(profiles, "hash_file", denied)
    result = build_course_profiles(config)[0]
    assert result.status is ProfileStatus.INACCESSIBLE
    assert dict(result.coverage.failures) == {ExtractionStatus.UNAVAILABLE: 1}


def test_discovery_and_inspection_limits(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(profiles, "MAX_ENTRIES_PER_CATEGORY", 5)
    monkeypatch.setattr(profiles, "MAX_DOCUMENTS_INSPECTED_PER_COURSE", 2)
    for index in range(6):
        material(config, f"Textbooks/book{index}.txt", "Overflow")
    for index in range(4):
        material(config, f"StudyGuides/guide{index}.txt", b"\xff")
    result = build_course_profiles(config)[0]
    assert result.status is ProfileStatus.LIMITED
    assert result.coverage.eligible_documents == 4
    assert result.coverage.inspected_documents == 2
    assert result.coverage.limitations == (
        ProfileLimitation.DISCOVERY_LIMIT,
        ProfileLimitation.INSPECTION_LIMIT,
    )


def test_file_byte_and_build_limits(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(profiles, "MAX_COURSES_PER_BUILD", 1)
    monkeypatch.setattr(profiles, "MAX_INPUT_BYTES_PER_COURSE", 25)
    material(config, "Syllabus/syllabus.txt", "X" * 22)
    material(config, "Textbooks/book.txt", "Too expensive")
    large = material(config, "StudyGuides/big.pdf", "")
    with large.open("wb") as stream:
        stream.truncate(MAX_DOCUMENT_BYTES + 1)
    material(config, "StudyGuides/small.txt", "abc")
    material(config, "Syllabus/syllabus.txt", "Deferred course", course=OTHER)

    first, second = build_course_profiles(config)
    assert first.coverage.input_bytes_budgeted == 25
    assert first.coverage.inspected_documents == 4
    assert first.coverage.extracted_documents == 2
    assert dict(first.coverage.failures) == {ExtractionStatus.TOO_LARGE: 1}
    assert first.coverage.limitations == (ProfileLimitation.INPUT_BYTE_LIMIT,)
    assert second.status is ProfileStatus.LIMITED
    assert second.coverage.limitations == (ProfileLimitation.COURSE_LIMIT,)
    assert second.coverage.inspected_documents == 0


def test_profile_reads_leave_no_artifacts(
    config: Config, isolated_config: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = material(
        config, "Syllabus/syllabus.txt", "Invented private coursework phrase"
    )

    def snapshot() -> dict[Path, tuple[int, int, bytes | None]]:
        return {
            entry.relative_to(config.destination.parent): (
                entry.stat().st_mode,
                entry.stat().st_mtime_ns,
                entry.read_bytes() if entry.is_file() else None,
            )
            for entry in config.destination.parent.rglob("*")
        }

    before = snapshot()
    assert build_course_profiles(config)[0].samples[0].text == path.read_text(
        encoding="utf-8"
    )
    assert snapshot() == before
    assert not isolated_config.exists()
    assert "Invented private coursework phrase" not in caplog.text


def test_lecture_sampling_spans_the_course_before_retaining_revisions(
    config, monkeypatch
):
    monkeypatch.setattr(profiles, "MAX_SAMPLES_PER_COURSE", 4)
    for number in range(1, 11):
        material(
            config, f"Lectures/Lecture{number:02d}/slides.txt", f"Topic number {number}"
        )
        material(
            config,
            f"Lectures/Lecture{number:02d}/slides_v2.txt",
            f"Revision number {number}",
        )
    profile = build_course_profiles(config)[0]
    assert [sample.relative_path.parent.name for sample in profile.samples] == [
        "Lecture01",
        "Lecture10",
        "Lecture05",
        "Lecture03",
    ]
    assert all(sample.relative_path.name == "slides.txt" for sample in profile.samples)


def test_reference_profiles_skip_near_redundant_lecture_topics(config):
    topic = (
        "spectrometer diffraction absorption wavelength refractive prism nitrogen detector "
        "amplitude polarization dispersion emission intensity mercury calibration alignment "
        "frequency density photons wavelength aperture grating chromatic spectrum"
    )
    material(config, "Lectures/Lecture01/slides.txt", topic)
    material(
        config,
        "Lectures/Lecture02/slides.txt",
        "histogram quantiles skewed residuals fitting",
    )
    material(config, "Lectures/Lecture03/transcript.txt", topic + " spectroscopy")
    profile = build_course_profiles(config)[0]
    assert profile.coverage.extracted_documents == 2
    assert profile.coverage.redundant_lectures_excluded == 1
    assert profile.coverage.duplicates_excluded == 0
