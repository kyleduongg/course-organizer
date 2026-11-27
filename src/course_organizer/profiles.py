"""Read-only representative document samples for the active quarter."""

import os
import re
import stat
from collections import Counter
from dataclasses import dataclass, field
from itertools import islice, zip_longest
from pathlib import Path

from course_organizer._compat import StrEnum
from course_organizer.config import Config, normalize_course, validate_quarter
from course_organizer.content import (
    DocumentFormat,
    ExtractionStatus,
    document_byte_limit,
    document_format,
    extract_document,
)
from course_organizer.filesystem import FileIdentity, directory_fd, identity_at
from course_organizer.hashing import hash_file
from course_organizer.naming import LECTURE_PREFIX, LECTURES_DIRECTORY

MAX_COURSES_PER_BUILD = 12
MAX_ENTRIES_PER_CATEGORY = 256
MAX_DOCUMENTS_INSPECTED_PER_COURSE = 36
MAX_SAMPLES_PER_COURSE = 16
MAX_CHARACTERS_PER_SAMPLE = 12_000
MAX_CHARACTERS_PER_COURSE = MAX_SAMPLES_PER_COURSE * MAX_CHARACTERS_PER_SAMPLE
MAX_INPUT_BYTES_PER_COURSE = 96 * 1024 * 1024
MIN_DOCUMENTS = 2
MIN_NONSPACE_CHARACTERS = 200

# Standardized category directories and, for numbered materials, their child prefix.
_LAYOUT = (
    ("Syllabus", None),
    (LECTURES_DIRECTORY, LECTURE_PREFIX),
    ("Homework", "Homework"),
    ("Textbooks", None),
    ("StudyGuides", None),
    ("Handouts", None),
    ("Exams", "Exam"),
    ("Projects", None),
    ("Flashcards", None),
)


class ProfileStatus(StrEnum):
    READY = "ready"
    SPARSE = "sparse"
    EMPTY = "empty"
    MISSING = "missing"
    INACCESSIBLE = "inaccessible"
    UNUSABLE = "unusable"
    LIMITED = "limited"


class ProfileLimitation(StrEnum):
    COURSE_LIMIT = "course_limit"
    DISCOVERY_LIMIT = "discovery_limit"
    DISCOVERY_ERROR = "discovery_error"
    UNSAFE_ENTRY = "unsafe_entry"
    INSPECTION_LIMIT = "inspection_limit"
    SAMPLE_LIMIT = "sample_limit"
    INPUT_BYTE_LIMIT = "input_byte_limit"


@dataclass(frozen=True)
class DocumentSample:
    """A course-relative document and its bounded, normalized text."""

    relative_path: Path
    content_identity: str
    file_format: DocumentFormat
    text: str = field(repr=False)
    page_count: int | None
    inspected_pages: tuple[int, ...]
    truncated: bool
    incomplete: bool


@dataclass(frozen=True)
class ProfileCoverage:
    """Counts describe observed entries. Discovery limits can lower the eligible count."""

    eligible_documents: int = 0
    inspected_documents: int = 0
    extracted_documents: int = 0
    duplicates_excluded: int = 0
    candidates_excluded: int = 0
    extracted_characters: int = 0
    input_bytes_budgeted: int = 0
    failures: tuple[tuple[ExtractionStatus, int], ...] = ()
    limitations: tuple[ProfileLimitation, ...] = ()
    redundant_lectures_excluded: int = 0


@dataclass(frozen=True)
class CourseProfile:
    course_code: str
    quarter: str
    status: ProfileStatus
    samples: tuple[DocumentSample, ...] = ()
    coverage: ProfileCoverage = field(default_factory=ProfileCoverage)
    explanation: str | None = None


@dataclass(frozen=True)
class _Document:
    relative_path: Path
    identity: FileIdentity


@dataclass
class _Discovery:
    remaining: int
    limitations: set[ProfileLimitation] = field(default_factory=set)

    def entries(self, directory: int) -> list[str]:
        with os.scandir(directory) as entries:
            names = [entry.name for entry in islice(entries, self.remaining + 1)]
        if len(names) > self.remaining:
            # Discard the entire batch so filesystem enumeration order cannot
            # determine which files survive the bound.
            self.remaining = 0
            self.limitations.add(ProfileLimitation.DISCOVERY_LIMIT)
            return []
        self.remaining -= len(names)
        return sorted(name for name in names if not name.startswith("."))

    def documents(self, root: Path, relative: Path) -> list[_Document]:
        documents = []
        try:
            with directory_fd(root / relative) as directory:
                for name in self.entries(directory):
                    path = relative / name
                    if document_format(path) is None:
                        continue
                    try:
                        identity = identity_at(directory, name)
                    except OSError:
                        self.limitations.add(ProfileLimitation.DISCOVERY_ERROR)
                        continue
                    if stat.S_ISREG(identity.mode) and identity.links == 1:
                        documents.append(_Document(path, identity))
                    elif not stat.S_ISDIR(identity.mode):
                        self.limitations.add(ProfileLimitation.UNSAFE_ENTRY)
        except FileNotFoundError:
            pass
        except OSError:
            self.limitations.add(ProfileLimitation.DISCOVERY_ERROR)
        return documents

    def category(
        self, root: Path, category: str, prefix: str | None
    ) -> list[_Document]:
        relative = Path(category)
        if prefix is None:
            return self.documents(root, relative)

        try:
            with directory_fd(root / relative) as directory:
                names = self.entries(directory)
        except FileNotFoundError:
            return []
        except OSError:
            self.limitations.add(ProfileLimitation.DISCOVERY_ERROR)
            return []

        numbered = sorted(
            (
                name
                for name in names
                if re.fullmatch(rf"{prefix}(?:0[1-9]|[1-9][0-9]+)", name)
            ),
            key=lambda name: int(name[len(prefix) :]),
        )
        # Start at both ends of the course, then bisect the gaps. Take one
        # document per number before returning for transcripts or revisions.
        order = list(dict.fromkeys((0, len(numbered) - 1))) if numbered else []
        intervals = [(0, len(numbered) - 1)]
        for left, right in intervals:
            if right - left > 1:
                middle = (left + right) // 2
                order.append(middle)
                intervals.extend(((left, middle), (middle, right)))
        groups = []
        for index in order:
            if not self.remaining:
                self.limitations.add(ProfileLimitation.DISCOVERY_LIMIT)
                break
            groups.append(self.documents(root, relative / numbered[index]))
        return [
            document
            for row in zip_longest(*groups)
            for document in row
            if document is not None
        ]


def _profile_status(
    samples: list[DocumentSample], coverage: ProfileCoverage
) -> tuple[ProfileStatus, str | None]:
    if samples:
        nonspace = sum(not char.isspace() for sample in samples for char in sample.text)
        if len(samples) >= MIN_DOCUMENTS and nonspace >= MIN_NONSPACE_CHARACTERS:
            return ProfileStatus.READY, None
        return ProfileStatus.SPARSE, "Too little text or too few distinct documents."
    if any(
        limit in coverage.limitations
        for limit in (
            ProfileLimitation.DISCOVERY_LIMIT,
            ProfileLimitation.INPUT_BYTE_LIMIT,
            ProfileLimitation.INSPECTION_LIMIT,
        )
    ):
        return (
            ProfileStatus.LIMITED,
            "Work limits prevented collecting usable evidence.",
        )
    if (
        ProfileLimitation.DISCOVERY_ERROR in coverage.limitations
        or ProfileLimitation.UNSAFE_ENTRY in coverage.limitations
        or dict(coverage.failures).keys()
        & {
            ExtractionStatus.UNAVAILABLE,
            ExtractionStatus.UNSAFE_PATH,
            ExtractionStatus.CHANGED,
        }
    ):
        return (
            ProfileStatus.INACCESSIBLE,
            "Some course materials could not be safely read.",
        )
    if coverage.eligible_documents:
        return (
            ProfileStatus.UNUSABLE,
            "No eligible document yielded usable evidence after exclusions.",
        )
    return ProfileStatus.EMPTY, "No eligible documents were discovered."


def _build_course(
    root: Path, quarter: str, course: str, exclude: str | None
) -> CourseProfile:
    try:
        with directory_fd(root):
            pass
    except FileNotFoundError:
        return CourseProfile(
            course,
            quarter,
            ProfileStatus.MISSING,
            explanation="The standardized course directory is missing.",
        )
    except OSError:
        return CourseProfile(
            course,
            quarter,
            ProfileStatus.INACCESSIBLE,
            explanation="The course directory could not be safely opened.",
        )

    groups = []
    limitations: set[ProfileLimitation] = set()
    for category, prefix in _LAYOUT:
        discovery = _Discovery(MAX_ENTRIES_PER_CATEGORY)
        groups.append(discovery.category(root, category, prefix))
        limitations.update(discovery.limitations)

    seen: set[str] = set()
    failures: Counter[ExtractionStatus] = Counter()
    samples: list[DocumentSample] = []
    inspected = duplicates = excluded = budgeted = redundant = 0
    lecture_topics: list[set[str]] = []
    ordered = (document for row in zip_longest(*groups) for document in row)
    for document in ordered:
        if document is None:
            continue
        if len(samples) >= MAX_SAMPLES_PER_COURSE:
            limitations.add(ProfileLimitation.SAMPLE_LIMIT)
            break
        if inspected >= MAX_DOCUMENTS_INSPECTED_PER_COURSE:
            limitations.add(ProfileLimitation.INSPECTION_LIMIT)
            break
        inspected += 1
        path = root / document.relative_path
        size = document.identity.size
        file_format = document_format(document.relative_path)
        assert file_format is not None
        if size > document_byte_limit(file_format):
            failures[ExtractionStatus.TOO_LARGE] += 1
            continue
        if budgeted + size > MAX_INPUT_BYTES_PER_COURSE:
            limitations.add(ProfileLimitation.INPUT_BYTE_LIMIT)
            continue
        # Charge input size once, covering up to two passes (hash and extract).
        # Failed and duplicate attempts also consume this budget.
        budgeted += size
        try:
            digest = hash_file(path, document.identity)
        except OSError:
            failures[ExtractionStatus.UNAVAILABLE] += 1
            continue
        if digest == exclude:
            excluded += 1
            continue
        if digest in seen:
            duplicates += 1
            continue
        result = extract_document(
            path,
            expected_identity=document.identity,
            max_characters=MAX_CHARACTERS_PER_SAMPLE,
        )
        if result.status is not ExtractionStatus.SUCCESS or result.file_format is None:
            failures[result.status] += 1
            continue
        seen.add(digest)
        if document.relative_path.parts[0] == LECTURES_DIRECTORY:
            topic = set(re.findall(r"[^\W\d_]{3,}", result.text.casefold()))
            if len(topic) >= 20 and any(
                len(topic & other) >= 0.9 * len(topic | other)
                for other in lecture_topics
            ):
                redundant += 1
                continue
            lecture_topics.append(topic)
        samples.append(
            DocumentSample(
                document.relative_path,
                digest,
                result.file_format,
                result.text,
                result.page_count,
                result.inspected_pages,
                result.truncated,
                result.incomplete,
            )
        )

    coverage = ProfileCoverage(
        eligible_documents=sum(map(len, groups)),
        inspected_documents=inspected,
        extracted_documents=len(samples),
        duplicates_excluded=duplicates,
        candidates_excluded=excluded,
        extracted_characters=sum(len(sample.text) for sample in samples),
        input_bytes_budgeted=budgeted,
        failures=tuple(sorted(failures.items())),
        limitations=tuple(sorted(limitations)),
        redundant_lectures_excluded=redundant,
    )
    status, explanation = _profile_status(samples, coverage)
    return CourseProfile(course, quarter, status, tuple(samples), coverage, explanation)


def build_course_profiles(
    config: Config, *, exclude_content_identity: str | None = None
) -> tuple[CourseProfile, ...]:
    """Sample organized courses in registration order using the active quarter.

    Use the exact standardized category directories and their immediate files
    (or immediate files of canonical numbered lecture, homework and exam
    directories). Visit categories round robin in layout order, with paths
    ordered lexically in each category. Inspect PDF, TXT and Markdown files
    only. Hidden entries, symlinks, hard-linked files and special files are
    excluded. Separate samples preserve the evidence from each document.

    Pass the candidate's full-file SHA-256 hex digest to exclude all exact
    copies inspected in any course. Duplicate samples are counted per course.
    Discovery, inspections, input bytes and output text are capped. PDF
    parsing runs in process and can use CPU and decoded memory beyond what
    the file-size and page-sampling caps imply.
    """
    quarter = validate_quarter(config.quarter)
    if exclude_content_identity is not None:
        if re.fullmatch(r"[0-9a-fA-F]{64}", exclude_content_identity) is None:
            raise ValueError("Expected a full SHA-256 hexadecimal content identity.")
        exclude_content_identity = exclude_content_identity.lower()
    root = config.configured_destination
    safe = (
        root.is_absolute()
        and ".." not in root.parts
        and "\0" not in str(root)
        and all(
            hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK")
        )
        and {os.open, os.stat} <= os.supports_dir_fd
        and os.stat in os.supports_follow_symlinks
        and os.scandir in os.supports_fd
    )
    profiles = []
    for index, course in enumerate(config.courses):
        if normalize_course(course) != course:
            raise ValueError("Expected canonical registered course codes.")
        if index >= MAX_COURSES_PER_BUILD:
            profiles.append(
                CourseProfile(
                    course,
                    quarter,
                    ProfileStatus.LIMITED,
                    coverage=ProfileCoverage(
                        limitations=(ProfileLimitation.COURSE_LIMIT,)
                    ),
                    explanation="The per-build course limit was reached.",
                )
            )
        elif not safe:
            profiles.append(
                CourseProfile(
                    course,
                    quarter,
                    ProfileStatus.INACCESSIBLE,
                    explanation="Safe academic destination access is unavailable.",
                )
            )
        else:
            profiles.append(
                _build_course(
                    root / quarter / course, quarter, course, exclude_content_identity
                )
            )
    return tuple(profiles)
