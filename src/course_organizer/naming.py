"""Read-only destination proposals shared by preview and scanning.

The full classification (including original revision/copy suffixes) is retained.
Equal destinations do not imply duplicate content or permission to overwrite.
"""

import re
from dataclasses import dataclass
from pathlib import Path

from course_organizer.classifier import (
    ACADEMIC_EXTENSIONS,
    ClassificationResult,
    MaterialType,
)
from course_organizer.config import Config, normalize_course, validate_quarter

LECTURES_DIRECTORY = "Lectures"
LECTURE_PREFIX = "Lecture"
LECTURE_ROLE_STEMS = {
    MaterialType.LECTURE: "slides",
    MaterialType.TRANSCRIPT: "transcript",
}


def lecture_directory_name(number: int) -> str:
    return f"{LECTURE_PREFIX}{number:02d}"


@dataclass(frozen=True)
class NamingResult:
    """A proposal, never an instruction to modify the filesystem."""

    classification: ClassificationResult
    original_filename: str
    standardized_filename: str | None
    relative_destination: Path | None
    absolute_destination: Path | None
    generated: bool
    explanation: str | None


def _safe_stem(value: str) -> str:
    """Replace portable filename hazards, retaining meaningful words and revisions."""
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", value)
    value = re.sub(r"\s+", "_", value).strip(" ._")
    if not value:
        value = "material"
    if re.fullmatch(
        r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", value.split(".")[0], re.IGNORECASE
    ):
        value = "_" + value
    return value


def generate_destination(
    result: ClassificationResult, config: Config, *, resolve_symlinks: bool = True
) -> NamingResult:
    """Generate a deterministic contained path without creating or opening files.

    Named categories retain the original stem minus its registered course prefix.
    Unnumbered flashcards retain their name; numbered lecture flashcards use the
    lecture number. The scanner requests lexical paths so it can inspect
    destination entries themselves, including dangling links.
    """

    def unavailable(reason: str) -> NamingResult:
        return NamingResult(
            result, result.original_filename, None, None, None, False, reason
        )

    if not result.complete:
        return unavailable(result.explanation or "Classification is incomplete.")
    course = result.course_code
    try:
        quarter = validate_quarter(config.quarter)
        if (
            course is None
            or normalize_course(course) != course
            or course not in config.courses
        ):
            return unavailable("A registered, canonical course is required.")
    except ValueError:
        return unavailable("Unsafe quarter or course component.")
    extension = result.extension.lower()
    if extension not in ACADEMIC_EXTENSIONS:
        return unavailable("Unsupported academic file extension.")
    kind = result.material_type
    numbered = {
        MaterialType.HOMEWORK: ("Homework", "Homework", "homework"),
        MaterialType.HOMEWORK_SOLUTIONS: ("Homework", "Homework", "solutions"),
        MaterialType.PRACTICE_EXAM: ("Exams", "Exam", "practice"),
        MaterialType.EXAM_SOLUTIONS: ("Exams", "Exam", "solutions"),
        MaterialType.EXAM: ("Exams", "Exam", "exam"),
    }
    number = result.material_number
    part = result.lecture_part
    if part is not None and (
        kind not in LECTURE_ROLE_STEMS or type(part) is not int or not 1 <= part <= 999
    ):
        return unavailable("Invalid lecture part.")
    if kind in LECTURE_ROLE_STEMS:
        if number is None or number <= 0:
            return unavailable("A reliable positive material number is required.")
        tail = Path(
            LECTURES_DIRECTORY,
            lecture_directory_name(number),
            LECTURE_ROLE_STEMS[kind] + (f"_part{part:02d}" if part else "") + extension,
        )
    elif kind in numbered:
        if number is None or number <= 0:
            return unavailable("A reliable positive material number is required.")
        directory, prefix, stem = numbered[kind]
        tail = Path(directory, f"{prefix}{number:02d}", stem + extension)
    elif kind is MaterialType.SYLLABUS:
        tail = Path("Syllabus", "syllabus" + extension)
    else:
        directories = {
            MaterialType.FLASHCARDS: "Flashcards",
            MaterialType.PROJECT: "Projects",
            MaterialType.HANDOUT: "Handouts",
            MaterialType.TEXTBOOK: "Textbooks",
            MaterialType.STUDY_GUIDE: "StudyGuides",
        }
        if kind not in directories:
            return unavailable("No supported material category.")
        original = Path(result.original_filename.replace("\\", "/")).stem
        # Strip only a leading course code, with the same optional separators.
        pattern = r"[\s_-]*".join(re.escape(char) for char in course)
        original = re.sub(
            r"^" + pattern + r"(?=$|[^a-z0-9])", "", original, flags=re.IGNORECASE
        )
        stem = _safe_stem(original)
        if kind is MaterialType.FLASHCARDS and number is not None:
            if number <= 0:
                return unavailable("A reliable positive material number is required.")
            stem = f"Lecture{number:02d}"
        tail = Path(directories[kind], stem + extension)
    relative = Path(quarter, course) / tail
    try:
        root = config.destination
        absolute = root / relative
        if resolve_symlinks:
            root = root.resolve()
            absolute = absolute.resolve()
        if not absolute.is_relative_to(root):
            return unavailable("Destination escapes the configured directory.")
    except (OSError, RuntimeError, ValueError):
        return unavailable("Destination path cannot be safely resolved.")
    return NamingResult(
        result, result.original_filename, tail.name, relative, absolute, True, None
    )
