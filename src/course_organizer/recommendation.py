"""Read-only recommendations for one candidate, with optional batch reference reuse.

Explicit registered courses from the filename, legacy PDF inspection, sampled text
and PDF metadata have equal precedence. A disagreement leaves the course open.
Similarity runs only in the absence of explicit evidence and keeps its own gates.
For material, the weighted predictor takes precedence over the original filename
heuristics. The latter can supply a type on weak or absent evidence when all
observed labels agree. An explicit filename type and number can also survive
a narrow margin caused by subthreshold document evidence. Number disagreements
remain open.

The candidate byte limit applies before hashing or parsing. Each supported PDF
can be parsed twice (bounded extraction and legacy three-page inspection).
Existing PDF bounds do not provide a hard CPU or decoded-memory limit. Callers
processing many files must bound their overall workload.
"""

import errno
import os
import re
import stat
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from course_organizer._compat import StrEnum
from course_organizer.classifier import (
    ACADEMIC_EXTENSIONS,
    NUMBER_REQUIRED_TYPES,
    ClassificationResult,
    MaterialType,
    classification_reasons,
    classify,
)
from course_organizer.config import Config
from course_organizer.content import (
    ContentResult,
    DocumentFormat,
    ExtractionResult,
    ExtractionStatus,
    detect_pdf_course,
    document_byte_limit,
    document_format,
    extract_document,
)
from course_organizer.filesystem import (
    FileIdentity,
    directory_fd,
    identity_at,
    open_regular_candidate,
)
from course_organizer.hashing import hash_descriptor, regular_identity
from course_organizer.material_prediction import (
    MIN_SCORE,
    EvidenceSource,
    MaterialPrediction,
    MaterialPredictionStatus,
    predict_material,
)
from course_organizer.naming import NamingResult, generate_destination
from course_organizer.profiles import (
    CourseProfile,
    ProfileCoverage,
    ProfileStatus,
    build_course_profiles,
)
from course_organizer.similarity import CoursePrediction, predict_course


class RecommendationStatus(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    CONFLICTING_EVIDENCE = "conflicting_evidence"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    UNSUPPORTED = "unsupported"
    EXTRACTION_FAILED = "extraction_failed"
    UNSAFE_PATH = "unsafe_path"
    CANDIDATE_CHANGED = "candidate_changed"


class RecommendationField(StrEnum):
    COURSE = "course"
    MATERIAL_TYPE = "material_type"
    MATERIAL_NUMBER = "material_number"
    LECTURE_PART = "lecture_part"


class CourseEvidenceSource(StrEnum):
    FILENAME = "filename"
    LEGACY_PDF = "legacy_pdf"
    DOCUMENT_TEXT = "document_text"
    PDF_METADATA = "pdf_metadata"


@dataclass(frozen=True)
class ExplicitCourseEvidence:
    source: CourseEvidenceSource
    courses: tuple[str, ...]


@dataclass(frozen=True)
class RecommendationConflict:
    field: RecommendationField
    values: tuple[str | int, ...]
    explanation: str


@dataclass(frozen=True)
class ReferenceCoverage:
    course_code: str
    status: ProfileStatus
    coverage: ProfileCoverage
    explanation: str | None


@dataclass(frozen=True)
class RecommendationResult:
    """An advisory result. Naming, when present, is a provisional proposal."""

    original_classification: ClassificationResult
    recommended_course: str | None
    recommended_material_type: MaterialType | None
    recommended_material_number: int | None
    proposed_classification: ClassificationResult | None
    destination: NamingResult | None
    status: RecommendationStatus
    candidate_content_identity: str | None
    explicit_courses: tuple[ExplicitCourseEvidence, ...]
    legacy_pdf: ContentResult | None
    course_prediction: CoursePrediction | None
    material_prediction: MaterialPrediction
    profile_coverage: tuple[ReferenceCoverage, ...]
    conflicts: tuple[RecommendationConflict, ...]
    unresolved_fields: tuple[RecommendationField, ...]
    explanations: tuple[str, ...]
    requires_user_approval: Literal[True] = True
    candidate_path: Path | None = None
    candidate_identity: FileIdentity | None = None
    profile_build_limited: bool = False

    @property
    def proposed_relative_destination(self) -> Path | None:
        return self.destination.relative_destination if self.destination else None

    @property
    def proposed_absolute_destination(self) -> Path | None:
        return self.destination.absolute_destination if self.destination else None


@dataclass(frozen=True)
class _Candidate:
    extraction: ExtractionResult
    legacy_pdf: ContentResult | None = None
    identity: FileIdentity | None = None
    digest: str | None = None


def _failure(path: Path, status: ExtractionStatus, explanation: str) -> _Candidate:
    return _Candidate(
        ExtractionResult(
            status, document_format(path), incomplete=True, explanation=explanation
        )
    )


def _changed(path: Path) -> _Candidate:
    return _failure(
        path, ExtractionStatus.CHANGED, "Candidate changed during analysis."
    )


def _still_current(path: Path, identity: FileIdentity) -> bool:
    try:
        return regular_identity(path) == identity
    except OSError:
        return False


def _inspect_candidate(
    path: Path,
    courses: tuple[str, ...],
    expected_identity: FileIdentity | None,
    scanned_pdf: ContentResult | None,
) -> _Candidate:
    if (
        not path.is_absolute()
        or ".." in path.parts
        or "\0" in str(path)
        or path == path.parent
        or not all(
            hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK")
        )
        or not {os.open, os.stat} <= os.supports_dir_fd
        or os.stat not in os.supports_follow_symlinks
    ):
        return _failure(
            path, ExtractionStatus.UNSAFE_PATH, "Safe candidate opening is unavailable."
        )

    before = None
    try:
        with directory_fd(path.parent) as parent:
            identity = identity_at(parent, path.name)
            if expected_identity is not None and identity != expected_identity:
                return _changed(path)
            if not stat.S_ISREG(identity.mode) or identity.links != 1:
                return _failure(
                    path,
                    ExtractionStatus.UNSAFE_PATH,
                    "Candidate must be a regular file with one link.",
                )
            before = identity
            file_format = document_format(path)
            if file_format is None:
                candidate = _failure(
                    path,
                    ExtractionStatus.UNSUPPORTED,
                    "Document extension is unsupported for extraction.",
                )
                return replace(candidate, identity=before)
            if before.size > document_byte_limit(file_format):
                candidate = _failure(
                    path,
                    ExtractionStatus.TOO_LARGE,
                    "Analysis skipped: candidate exceeds the per-file byte limit.",
                )
                return replace(candidate, identity=before)
            with os.fdopen(open_regular_candidate(parent, path.name), "rb") as stream:
                fd = stream.fileno()
                if FileIdentity.from_stat(os.fstat(fd)) != before:
                    return _changed(path)
                digest = hash_descriptor(fd, expected_identity=before)
                extraction = extract_document(path, expected_identity=before)
                if (
                    extraction.status is ExtractionStatus.CHANGED
                    or FileIdentity.from_stat(os.fstat(fd)) != before
                    or not _still_current(path, before)
                ):
                    return _changed(path)
                legacy_pdf = (
                    scanned_pdf or detect_pdf_course(path, courses, source_fd=fd)
                    if file_format is DocumentFormat.PDF
                    else None
                )
                if FileIdentity.from_stat(os.fstat(fd)) != before or not _still_current(
                    path, before
                ):
                    return _changed(path)
                return _Candidate(extraction, legacy_pdf, before, digest)
    except OSError as error:
        if before is not None and not _still_current(path, before):
            return _changed(path)
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            return _failure(
                path,
                ExtractionStatus.UNSAFE_PATH,
                "Candidate path contains an unsafe component.",
            )
        return _failure(
            path,
            ExtractionStatus.UNAVAILABLE,
            "Candidate could not be safely read and hashed.",
        )


def _explicit_document_courses(
    extraction: ExtractionResult, courses: tuple[str, ...]
) -> tuple[ExplicitCourseEvidence, ...]:
    if extraction.status not in (ExtractionStatus.SUCCESS, ExtractionStatus.NO_TEXT):
        return ()
    evidence = []
    metadata = extraction.metadata
    for source, fields in (
        (CourseEvidenceSource.DOCUMENT_TEXT, (extraction.text,)),
        (
            CourseEvidenceSource.PDF_METADATA,
            (metadata.title, metadata.subject, metadata.keywords),
        ),
    ):
        # Match registered codes only, with token boundaries and optional
        # separators between the department, number and suffix.
        matches = []
        for course in courses:
            parts = re.fullmatch(r"([A-Z]+)([0-9]+)([A-Z]?)", course)
            assert parts is not None
            pattern = r"[ \t_-]*".join(
                re.escape(part) for part in parts.groups() if part
            )
            suffix_guard = r"(?![ \t_-]*[A-Z]\b)" if not parts[3] else ""
            if any(
                field
                and re.search(
                    rf"(?<!\w){pattern}(?!\w){suffix_guard}",
                    field,
                    re.IGNORECASE | re.ASCII,
                )
                for field in fields
            ):
                matches.append(course)
        if matches:
            evidence.append(ExplicitCourseEvidence(source, tuple(sorted(matches))))
    return tuple(evidence)


def _filename_courses(
    original: ClassificationResult, courses: tuple[str, ...]
) -> tuple[ExplicitCourseEvidence, ...]:
    matches: tuple[str, ...]
    if original.course_code:
        matches = (original.course_code,)
    elif original.explanation and original.explanation.startswith(
        "Ambiguous registered courses:"
    ):
        # The filename classifier returns no course for ambiguous names.
        matches = tuple(
            sorted(
                code
                for code in courses
                if classify(original.original_filename, (code,)).course_code
            )
        )
    else:
        return ()
    return (ExplicitCourseEvidence(CourseEvidenceSource.FILENAME, matches),)


def _select_material(
    original: ClassificationResult, prediction: MaterialPrediction
) -> tuple[MaterialType | None, tuple[int, ...], str]:
    kind = prediction.material_type
    explanation = prediction.explanation
    if (
        prediction.status is MaterialPredictionStatus.AMBIGUOUS
        and not prediction.conflicts
        and not prediction.filename_number_ambiguous
    ):
        leader, *rivals = prediction.candidates
        if (
            leader.material_type in NUMBER_REQUIRED_TYPES
            and original.material_type in {leader.material_type, MaterialType.UNKNOWN}
            and any(
                item.source is EvidenceSource.FILENAME
                and item.material_type is leader.material_type
                for item in prediction.number_evidence
            )
            and all(
                rival.score < MIN_SCORE
                and all(
                    evidence.source is not EvidenceSource.FILENAME
                    for evidence in rival.evidence
                )
                for rival in rivals
            )
        ):
            kind = leader.material_type
            explanation += (
                " Used the explicit filename material type and number. "
                "Competing document evidence is below the minimum score."
            )
    if (
        kind is None
        and prediction.status
        in {
            MaterialPredictionStatus.INSUFFICIENT_EVIDENCE,
            MaterialPredictionStatus.WEAK_EVIDENCE,
        }
        and original.material_type is not MaterialType.UNKNOWN
        and all(
            item.material_type is original.material_type
            for item in prediction.candidates
        )
    ):
        kind = original.material_type
        explanation += " Retained the original filename material type."
    elif kind is not None and original.material_type not in (
        kind,
        MaterialType.UNKNOWN,
    ):
        explanation += " The material predictor revises the original filename type."
    numbers = {
        item.number for item in prediction.number_evidence if item.material_type is kind
    }
    if (
        kind is original.material_type
        and original.material_number is not None
        and not prediction.filename_number_ambiguous
    ):
        if not numbers:
            explanation += " Retained the original filename material number."
        numbers.add(original.material_number)
    elif prediction.filename_number_ambiguous and not numbers:
        explanation += " The filename number is ambiguous."
    return kind, tuple(sorted(numbers)), explanation


class RecommendationEngine:
    """Reuse sampled reference evidence during a caller-owned batch.

    Create a fresh engine when the organized reference collection changes.
    The first similarity attempt builds profiles with the candidate digest. A
    build that omitted candidate copies is specific to that candidate and is
    not cached. A reusable build is bypassed when the candidate matches any
    retained sample, allowing bounded discovery to fill the vacated slot.
    Every model invocation independently excludes the candidate's full digest.
    """

    def __init__(
        self, config: Config, *, max_profile_builds: int | None = None
    ) -> None:
        self._config = config
        self._remaining_builds = max_profile_builds
        self._scope: tuple[Path, str, tuple[str, ...]] | None = None
        self._reference: tuple[CourseProfile, ...] | None = None
        self._sample_identities: frozenset[str] = frozenset()

    def _profiles(self, digest: str) -> tuple[CourseProfile, ...] | None:
        config = self._config
        scope = (config.configured_destination, config.quarter, tuple(config.courses))
        if scope != self._scope:
            self._scope = scope
            self._reference = None
            self._sample_identities = frozenset()
        if self._reference is not None and digest not in self._sample_identities:
            return self._reference
        if self._remaining_builds is not None:
            if self._remaining_builds <= 0:
                return None
            self._remaining_builds -= 1
        profiles = build_course_profiles(config, exclude_content_identity=digest)
        if self._reference is None and all(
            not profile.coverage.candidates_excluded for profile in profiles
        ):
            self._reference = profiles
            self._sample_identities = frozenset(
                sample.content_identity
                for profile in profiles
                for sample in profile.samples
            )
        return profiles

    def recommend(
        self,
        path: str | Path,
        *,
        expected_identity: FileIdentity | None = None,
        scanned_pdf: ContentResult | None = None,
    ) -> RecommendationResult:
        """Analyze an absolute candidate path without authorizing organization."""
        path = Path(path)
        courses = tuple(self._config.courses)
        original = classify(path, courses)
        candidate = _inspect_candidate(
            path, courses, expected_identity, scanned_pdf if expected_identity else None
        )
        result = self._combine(path, original, candidate, courses)
        if candidate.identity is not None and not _still_current(
            path, candidate.identity
        ):
            return self._combine(path, original, _changed(path), courses)
        return result

    def _combine(
        self,
        path: Path,
        original: ClassificationResult,
        candidate: _Candidate,
        courses: tuple[str, ...],
    ) -> RecommendationResult:
        extraction = candidate.extraction
        legacy_pdf = candidate.legacy_pdf
        explicit = _filename_courses(original, courses)
        if legacy_pdf and legacy_pdf.matches:
            explicit += (
                ExplicitCourseEvidence(
                    CourseEvidenceSource.LEGACY_PDF, legacy_pdf.matches
                ),
            )
        explicit += _explicit_document_courses(extraction, courses)
        matches = tuple(
            sorted({code for evidence in explicit for code in evidence.courses})
        )
        course = None
        course_prediction = None
        profile_build_limited = False
        profiles: tuple[CourseProfile, ...] = ()
        conflicts = []
        explanations = [extraction.explanation] if extraction.explanation else []
        if legacy_pdf:
            explanations.append(legacy_pdf.explanation)
        if len(matches) > 1:
            reason = "Explicit evidence identifies different registered courses."
            conflicts.append(
                RecommendationConflict(RecommendationField.COURSE, matches, reason)
            )
            explanations.append(reason)
        elif matches:
            course = matches[0]
            explanations.append(
                "Explicit registered course evidence determines the recommendation."
            )
        elif (
            original.extension in ACADEMIC_EXTENSIONS
            and candidate.digest
            and extraction.status is ExtractionStatus.SUCCESS
            and extraction.text.strip()
        ):
            reference = self._profiles(candidate.digest)
            if reference is None:
                profile_build_limited = True
                explanations.append(
                    "Course similarity skipped: batch profile build limit reached."
                )
            else:
                profiles = reference
                course_prediction = predict_course(
                    extraction, profiles, candidate_content_identity=candidate.digest
                )
                course = course_prediction.recommended_course
                explanations.append(course_prediction.explanation)
        else:
            explanations.append(
                "No explicit registered course or usable candidate text for similarity."
            )

        material = predict_material(path, extraction)
        kind, numbers, material_explanation = _select_material(original, material)
        if (
            kind is not None
            and kind is not original.material_type
            and original.material_type in NUMBER_REQUIRED_TYPES
            and original.material_number is not None
            and not any(
                evidence.source is EvidenceSource.FILENAME
                for item in material.candidates
                if item.material_type is kind
                for evidence in item.evidence
            )
        ):
            material_explanation = (
                "The original filename and document identify different material types."
            )
            conflicts.append(
                RecommendationConflict(
                    RecommendationField.MATERIAL_TYPE,
                    (original.material_type.value, kind.value),
                    material_explanation,
                )
            )
            kind, numbers = None, ()
        number = numbers[0] if len(numbers) == 1 else None
        explanations.append(material_explanation)
        for conflict in material.conflicts:
            if conflict.numbers:
                conflicts.append(
                    RecommendationConflict(
                        RecommendationField.MATERIAL_NUMBER,
                        numbers
                        if kind in conflict.material_types
                        else conflict.numbers,
                        conflict.description,
                    )
                )
            else:
                conflicts.append(
                    RecommendationConflict(
                        RecommendationField.MATERIAL_TYPE,
                        tuple(item.value for item in conflict.material_types),
                        conflict.description,
                    )
                )

        if len(numbers) > 1 and not any(
            conflict.field is RecommendationField.MATERIAL_NUMBER
            and conflict.values == numbers
            for conflict in conflicts
        ):
            conflicts.append(
                RecommendationConflict(
                    RecommendationField.MATERIAL_NUMBER,
                    numbers,
                    "The original filename and deeper analysis identify different material numbers.",
                )
            )

        unresolved = []
        if len(material.lecture_parts) > 1:
            unresolved.append(RecommendationField.LECTURE_PART)
            conflicts.append(
                RecommendationConflict(
                    RecommendationField.LECTURE_PART,
                    material.lecture_parts,
                    "Multiple explicit lecture parts identify the same document.",
                )
            )
        if course is None:
            unresolved.append(RecommendationField.COURSE)
        if kind is None:
            unresolved.append(RecommendationField.MATERIAL_TYPE)
        if number is None and (
            kind in NUMBER_REQUIRED_TYPES
            or any(
                conflict.field is RecommendationField.MATERIAL_NUMBER
                for conflict in conflicts
            )
        ):
            unresolved.append(RecommendationField.MATERIAL_NUMBER)

        proposed = None
        destination = None
        fatal = {
            ExtractionStatus.CHANGED: RecommendationStatus.CANDIDATE_CHANGED,
            ExtractionStatus.UNSAFE_PATH: RecommendationStatus.UNSAFE_PATH,
            ExtractionStatus.UNAVAILABLE: RecommendationStatus.EXTRACTION_FAILED,
            ExtractionStatus.TOO_LARGE: RecommendationStatus.EXTRACTION_FAILED,
        }
        if extraction.status in fatal:
            status = fatal[extraction.status]
        elif original.extension not in ACADEMIC_EXTENSIONS:
            status = RecommendationStatus.UNSUPPORTED
        elif conflicts:
            status = RecommendationStatus.CONFLICTING_EVIDENCE
        else:
            reasons = classification_reasons(
                course, kind or MaterialType.UNKNOWN, number, original.extension
            )
            explanations.extend(reasons)
            if not reasons and kind is not None:
                proposed = replace(
                    original,
                    course_code=course,
                    material_type=kind,
                    material_number=number,
                    lecture_part=material.lecture_part
                    if kind in {MaterialType.LECTURE, MaterialType.TRANSCRIPT}
                    and number == material.material_number
                    else original.lecture_part
                    if kind is original.material_type
                    and number == original.material_number
                    else None,
                    complete=True,
                    explanation=None,
                )
                destination = generate_destination(proposed, self._config)
                if destination.explanation:
                    explanations.append(destination.explanation)
                else:
                    explanations.append(
                        "The destination is provisional and requires review and scan validation."
                    )
            if extraction.status not in (
                ExtractionStatus.SUCCESS,
                ExtractionStatus.NO_TEXT,
                ExtractionStatus.UNSUPPORTED,
            ):
                status = RecommendationStatus.EXTRACTION_FAILED
            elif destination and destination.generated:
                status = RecommendationStatus.COMPLETE
            elif course is not None or kind is not None:
                status = RecommendationStatus.PARTIAL
            else:
                status = RecommendationStatus.INSUFFICIENT_EVIDENCE

        return RecommendationResult(
            original,
            course,
            kind,
            number,
            proposed,
            destination,
            status,
            candidate.digest,
            explicit,
            legacy_pdf,
            course_prediction,
            material,
            tuple(
                ReferenceCoverage(p.course_code, p.status, p.coverage, p.explanation)
                for p in profiles
            ),
            tuple(conflicts),
            tuple(unresolved),
            tuple(explanations),
            candidate_path=path,
            candidate_identity=candidate.identity,
            profile_build_limited=profile_build_limited,
        )


def recommend_file(path: str | Path, config: Config) -> RecommendationResult:
    """Recommend a single file using a fresh, lazily built reference snapshot."""
    return RecommendationEngine(config).recommend(path)
