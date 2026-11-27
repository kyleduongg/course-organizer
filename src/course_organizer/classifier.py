"""Pure, conservative classification of academic basenames; never opens files."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from course_organizer.config import normalize_course


class MaterialType(str, Enum):
    """Stable human-readable material categories."""

    LECTURE = "Lecture slides"
    TRANSCRIPT = "Transcripts"
    HOMEWORK = "Homework and assignments"
    HOMEWORK_SOLUTIONS = "Homework solutions"
    PRACTICE_EXAM = "Practice exams"
    EXAM_SOLUTIONS = "Exam solutions"
    EXAM = "Exams"
    FLASHCARDS = "Flashcards"
    STUDY_GUIDE = "Study guides and cheat sheets"
    TEXTBOOK = "Textbooks"
    SYLLABUS = "Syllabi"
    PROJECT = "Projects"
    HANDOUT = "Handouts and lecture notes"
    UNKNOWN = "Unknown"


@dataclass(frozen=True)
class ClassificationResult:
    """A complete result has a course, category, extension and required number."""

    original_filename: str
    course_code: str | None
    material_type: MaterialType
    material_number: int | None
    extension: str
    complete: bool
    explanation: str | None
    lecture_part: int | None = None


NUMBER_REQUIRED_TYPES = frozenset(
    {
        MaterialType.LECTURE,
        MaterialType.TRANSCRIPT,
        MaterialType.HOMEWORK,
        MaterialType.HOMEWORK_SOLUTIONS,
        MaterialType.EXAM,
        MaterialType.EXAM_SOLUTIONS,
        MaterialType.PRACTICE_EXAM,
    }
)
MAX_MATERIAL_NUMBER = 999


# Conservative automatic-organization eligibility, not content validation.
ACADEMIC_EXTENSIONS = frozenset(
    {
        ".pdf",
        ".txt",
        ".md",
        ".doc",
        ".docx",
        ".ppt",
        ".pptx",
        ".odt",
        ".odp",
        ".rtf",
        ".tex",
        ".epub",
        ".ipynb",
        ".csv",
        ".xls",
        ".xlsx",
        ".ods",
    }
)

# Letters cannot continue a keyword; digits may immediately follow it.
LECTURE = r"(?:lecture|lec|slides?)"
HOMEWORK = r"(?:homework|hw|assignments?|problem\s+sets?|ps)"
EXAM = r"(?:exams?|midterms?|final)"


def _has(text: str, pattern: str) -> bool:
    return re.search(r"(?<![a-z0-9])(?:" + pattern + r")(?![a-z])", text) is not None


def _number(text: str, pattern: str) -> int | None:
    # Mask numeric dates before looking for a marker-associated number. Four-digit
    # years are also excluded by the conservative material-number range below.
    text = re.sub(
        r"(?<![0-9])(?:[0-9]{4}\s+[0-9]{1,2}\s+[0-9]{1,2}|"
        r"[0-9]{1,2}\s+[0-9]{1,2}\s+[0-9]{4})(?![0-9])",
        " ",
        text,
    )
    matches = re.finditer(r"(?<![a-z0-9])" + pattern + r"\s*([0-9]+)(?![a-z0-9])", text)
    numbers = {
        int(match[1]) for match in matches if 0 < int(match[1]) <= MAX_MATERIAL_NUMBER
    }
    return numbers.pop() if len(numbers) == 1 else None


def explicit_lecture_parts(text: str, number: int | None) -> set[int]:
    """Recognize a part marker attached to the selected lecture or transcript."""
    if number is None:
        return set()
    return {
        int(match[1])
        for match in re.finditer(
            rf"(?<![a-z0-9])(?:{LECTURE}|transcripts?)[ _:#-]*0*{number}"
            r"(?:[ _|,:(–—-]+)(?:part|pt)[ ._#-]*([0-9]{1,3})(?![a-z0-9]|[./-][0-9]|\s+[0-9])",
            text,
            re.IGNORECASE,
        )
        if int(match[1]) > 0
    }


def classify(filename: str | Path, courses: Iterable[str]) -> ClassificationResult:
    """Classify a name using registered courses, without inspecting any path.

    Course separators are optional. Compact course/material concatenations are
    accepted only before known material markers, preventing suffix-code matches.
    Numbers are attached to material markers, never inferred from trailing digits.
    """
    original = Path(str(filename).replace("\\", "/")).name
    path = Path(original)
    extension = path.suffix.lower()
    stem = path.stem.lower()
    detected: set[str] = set()
    spans: list[tuple[int, int]] = []
    markers = rf"{LECTURE}|{HOMEWORK}|{EXAM}|transcript|flashcards?"
    for registered in courses:
        code = normalize_course(registered)
        parts = re.fullmatch(r"([A-Z]+)([0-9]+)([A-Z]?)", code)
        assert parts is not None
        pattern = r"[\s_-]*".join(re.escape(part) for part in parts.groups() if part)
        for match in re.finditer(
            rf"(?<![a-z0-9]){pattern}(?=$|[^a-z0-9]|(?:{markers})(?![a-z]))",
            stem,
            re.IGNORECASE,
        ):
            detected.add(code)
            spans.append(match.span())
    # Remove matched codes so compact names gain a material token boundary.
    characters = list(stem)
    for start, end in spans:
        characters[start:end] = " " * (end - start)
    text = re.sub(r"[_-]+", " ", "".join(characters))
    lecture = _has(text, LECTURE)
    homework = _has(text, HOMEWORK)
    exam = _has(text, EXAM)
    practice = _has(text, r"practice|prac|sample")
    solution = _has(text, r"solutions?|answers?|answer\s+key")
    short_exam = _has(text, r"e[12](?![0-9])") and (practice or solution or exam)
    exam = exam or short_exam

    # Specific, contextual categories precede generic lecture/homework/exam rules.
    rules = [
        (_has(text, r"flashcards?|knowt"), MaterialType.FLASHCARDS),
        (_has(text, r"projects?|proposal|report"), MaterialType.PROJECT),
        (exam and solution, MaterialType.EXAM_SOLUTIONS),
        (homework and solution, MaterialType.HOMEWORK_SOLUTIONS),
        (exam and practice, MaterialType.PRACTICE_EXAM),
        (
            _has(text, r"transcripts?") or (_has(text, r"en") and lecture),
            MaterialType.TRANSCRIPT,
        ),
        (_has(text, r"study\s+guide|review|cheat\s*sheet"), MaterialType.STUDY_GUIDE),
        (_has(text, r"lecture\s+notes"), MaterialType.HANDOUT),
        (_has(text, r"textbooks?"), MaterialType.TEXTBOOK),
        (_has(text, r"syllabus|syllabi"), MaterialType.SYLLABUS),
        (homework, MaterialType.HOMEWORK),
        (exam, MaterialType.EXAM),
        (lecture, MaterialType.LECTURE),
    ]
    kind = next((kind for matches, kind in rules if matches), MaterialType.UNKNOWN)
    number_pattern = (
        EXAM + (r"|e" if short_exam else "")
        if exam
        else HOMEWORK
        if homework
        else LECTURE
    )
    number = (
        _number(text, "(?:" + number_pattern + ")")
        if (exam or homework or lecture)
        else None
    )
    course = next(iter(detected)) if len(detected) == 1 else None
    reasons = classification_reasons(course, kind, number, extension)
    lecture_parts = (
        explicit_lecture_parts("".join(characters), number)
        if kind in {MaterialType.LECTURE, MaterialType.TRANSCRIPT}
        else set()
    )
    if len(lecture_parts) > 1:
        reasons.append("Lecture part is ambiguous.")
    if len(detected) > 1:
        reasons[0] = (
            "Ambiguous registered courses: " + ", ".join(sorted(detected)) + "."
        )
    return ClassificationResult(
        original,
        course,
        kind,
        number,
        extension,
        not reasons,
        " ".join(reasons) or None,
        next(iter(lecture_parts)) if len(lecture_parts) == 1 else None,
    )


def classification_reasons(
    course: str | None, kind: MaterialType, number: int | None, extension: str
) -> list[str]:
    """Shared completeness requirements for filename and file-aware results."""
    reasons = [] if course else ["No registered course found."]
    if kind is MaterialType.UNKNOWN:
        reasons.append("No reliable material category found.")
    if kind in NUMBER_REQUIRED_TYPES and number is None:
        reasons.append("Material number is missing or ambiguous.")
    if not extension:
        reasons.append("File extension is missing.")
    elif extension not in ACADEMIC_EXTENSIONS:
        reasons.append(f"Unsupported academic file extension: {extension}.")
    return reasons
