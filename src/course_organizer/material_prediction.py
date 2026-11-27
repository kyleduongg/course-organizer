"""Explainable material recommendations over a basename and optional extraction.

Weights are heuristic points. Require seven points and a three-point lead.
Clear filename labels and independently strong document evidence must agree.
Repeated instances of a feature contribute once; missing features carry no
penalty, including when extraction only covers a sample of the document.
"""

import itertools
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from course_organizer.classifier import (
    MAX_MATERIAL_NUMBER,
    NUMBER_REQUIRED_TYPES,
    MaterialType,
)
from course_organizer.content import (
    MAX_EXTRACTED_CHARACTERS,
    MAX_METADATA_CHARACTERS,
    DocumentFormat,
    ExtractionResult,
    ExtractionStatus,
)

MIN_SCORE = 7
MIN_MARGIN = 3
MAX_FILENAME_CHARACTERS = 512
MAX_LINE_CHARACTERS = 512
MAX_TITLE_LINES = 16
MAX_INTRODUCTORY_PAGES = 5


class MaterialPredictionStatus(StrEnum):
    RECOMMENDED = "recommended"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    WEAK_EVIDENCE = "weak_evidence"
    AMBIGUOUS = "ambiguous"
    CONFLICTING_EVIDENCE = "conflicting_evidence"


class EvidenceSource(StrEnum):
    FILENAME = "filename"
    HEADING = "heading"
    STRUCTURE = "structure"
    METADATA = "metadata"


@dataclass(frozen=True)
class MaterialEvidence:
    source: EvidenceSource
    description: str
    weight: int


@dataclass(frozen=True)
class MaterialCandidate:
    material_type: MaterialType
    score: int
    evidence: tuple[MaterialEvidence, ...]


@dataclass(frozen=True)
class MaterialNumberEvidence:
    material_type: MaterialType
    number: int
    source: EvidenceSource


@dataclass(frozen=True)
class MaterialConflict:
    description: str
    material_types: tuple[MaterialType, ...]
    numbers: tuple[int, ...] = ()


@dataclass(frozen=True)
class ExtractionCoverage:
    status: ExtractionStatus | None
    page_count: int | None
    inspected_pages: tuple[int, ...]
    limitations: tuple[str, ...]


@dataclass(frozen=True)
class MaterialPrediction:
    status: MaterialPredictionStatus
    material_type: MaterialType | None
    material_number: int | None
    candidates: tuple[MaterialCandidate, ...]
    number_evidence: tuple[MaterialNumberEvidence, ...]
    conflicts: tuple[MaterialConflict, ...]
    extraction: ExtractionCoverage
    explanation: str
    filename_number_ambiguous: bool = False


# Longest compounds are consumed first. Compact names must be fully tokenizable
# after an optional course-shaped prefix; there is no substring fallback.
_LABELS = {
    "lecture": (MaterialType.LECTURE, ("lecture", "lec", "slides", "slide")),
    "homework": (
        MaterialType.HOMEWORK,
        ("homework", "hw", "assignments", "assignment", "problemset", "ps"),
    ),
    "exam": (MaterialType.EXAM, ("exams", "exam", "midterms", "midterm", "final")),
    "transcript": (MaterialType.TRANSCRIPT, ("transcripts", "transcript")),
    "flashcards": (MaterialType.FLASHCARDS, ("flashcards", "flashcard")),
    "guide": (
        MaterialType.STUDY_GUIDE,
        ("studyguide", "cheatsheet", "examprep", "exampreparation", "revisionguide"),
    ),
    "textbook": (MaterialType.TEXTBOOK, ("textbooks", "textbook")),
    "syllabus": (MaterialType.SYLLABUS, ("syllabus", "syllabi")),
    "project": (
        MaterialType.PROJECT,
        ("projectproposal", "projectreport", "capstone", "project"),
    ),
}
_ALIASES = {
    alias: label for label, (_, aliases) in _LABELS.items() for alias in aliases
}
_ALIASES.update(
    dict.fromkeys(
        ("solutions", "solution", "answerkey", "workedsolutions"), "solutions"
    )
)
_ALIASES.update(dict.fromkeys(("practice", "sample", "mock"), "practice"))
_ALIASES.update(
    dict.fromkeys(("review", "prep", "preparation", "revision", "study"), "prep")
)
_SUFFIXES = frozenset(("merged", "combined", "copy", "draft", "revised", "version"))
_WORDS = sorted(_ALIASES.keys() | _SUFFIXES, key=lambda word: (-len(word), word))
_COMPACT = re.compile("|".join(_WORDS) + r"|[0-9]+")
_COURSE_PREFIX = re.compile(r"[a-z]{2,8}[0-9]{2,4}[a-z]?")
_DATE = re.compile(
    r"(?<![0-9])(?:[0-9]{4}[ ._/-][0-9]{1,2}[ ._/-][0-9]{1,2}|"
    r"[0-9]{1,2}[ ._/-][0-9]{1,2}[ ._/-][0-9]{2,4})(?![0-9])"
)
_COMPOUNDS = re.compile(
    r"\b(study[ _-]+guide|cheat[ _-]+sheet|problem[ _-]+set|answer[ _-]+key|"
    r"worked[ _-]+solutions|project[ _-]+(?:proposal|report)|revision[ _-]+guide|"
    r"flash[ _-]+cards?)\b"
)
_TITLE_PREFIX = re.compile(
    r"^(?:course (?=syllabus\b)|((?:solutions|answer key) )(?:to|for) )"
)
_SUBTITLE = re.compile(r":(?!\s*#?[0-9])|\s+[–—-]\s+(?!\s*[0-9])")
_NUMBER_JOINER = re.compile(r"(?<=[0-9])[ _-]+(?:and|or|to)[ _-]+(?=[0-9])")


def _compact_tokens(value: str) -> list[str]:
    parts = _COMPACT.findall(value)
    return parts if "".join(parts) == value else []


def _filename_tokens(stem: str) -> tuple[str, ...]:
    stem = _DATE.sub(" maskeddate ", stem.lower())
    stem = re.sub(
        r"(?:\s*\([0-9]{1,3}\)|"
        r"(?:[-_ ]+|(?<=[0-9]))(?:v(?:er(?:sion)?)?|rev(?:ision)?|part|pt)[ ._-]*[0-9]{1,3}|"
        r"(?<=[0-9])-[0-9]{1,2})+$",
        "",
        stem,
    )
    stem = _NUMBER_JOINER.sub(" ", stem)
    stem = _COMPOUNDS.sub(lambda match: re.sub(r"[ _-]", "", match[0]), stem)
    tokens: list[str] = []
    for index, word in enumerate(re.findall(r"[^\W_]+", stem)):
        parts = _compact_tokens(word)
        if not parts and index == 0:
            prefix = _COURSE_PREFIX.match(word)
            if prefix:
                # Try the numeric boundary as well as the optional letter.
                for end in (prefix.end(), prefix.end() - 1):
                    if _COURSE_PREFIX.fullmatch(word[:end]):
                        parts = _compact_tokens(word[end:])
                        if parts and parts[0] in _ALIASES:
                            break
                        parts = []
        # Preserve unknown tokens as number boundaries.
        tokens.extend(parts if parts else [word])
    return tuple(tokens)


def _heading_tokens(value: str, *, exact: bool = False) -> tuple[str, ...]:
    value = _DATE.sub(" ", value.lower()).strip().lstrip("#* ").rstrip("* ")
    value = _NUMBER_JOINER.sub(" ", value)
    course_prefix = re.match(
        r"^([a-z]{2,8})[ \t_-]*[0-9]{2,4}[a-z]?(?:[ \t]*:[ \t]*|[ \t]+)",
        value,
    )
    if course_prefix and course_prefix[1] not in _ALIASES:
        value = value[course_prefix.end() :]
    value = re.sub(r"(?<=\d)\s*\|\s*", ": ", value)
    value = re.sub(
        r"(?<=\d)(?:\s+|\s*[(/,–—-]\s*)(?:part|pt)\.?\s*(?:\d+|[ivxlcdm]+)\b.*$",
        "",
        value,
    )
    value = re.sub(r"\b(?:midterm|final)\s+exam\b", "exam", value)
    value = re.sub(r"\bno\.?\s+(?=#?\d)", "", value)
    value = _TITLE_PREFIX.sub(r"\1", value)
    value = _COMPOUNDS.sub(lambda match: re.sub(r"[ _-]", "", match[0]), value)
    # A title may have a delimited subtitle. Preserve an explicit number
    # following a colon, including when the colon introduces that number.
    titles = _SUBTITLE.split(value, maxsplit=1)
    parts = tuple(re.findall(r"[^\W_]+", titles[0]))
    if parts and _COURSE_PREFIX.fullmatch(parts[0]):
        parts = parts[1:]
    if not parts or parts[0] not in _ALIASES:
        return ()
    if len(titles) == 2:
        qualifier = titles[1].strip(" *")
        if _ALIASES.get(qualifier) in {
            "solutions",
            "practice",
            "prep",
            "flashcards",
            "guide",
            "transcript",
        }:
            parts += (qualifier,)
    if all(part in _ALIASES or part.isascii() and part.isdecimal() for part in parts):
        return parts
    if exact:
        return ()
    # Numbered headers often continue with a descriptive title.
    for index, part in enumerate(parts):
        if part not in _ALIASES and not (part.isascii() and part.isdecimal()):
            prefix = parts[:index]
            if part in {"for", "on"} and any(
                _ALIASES.get(token) in {"guide", "flashcards", "transcript"}
                for token in prefix
            ):
                return prefix
            return prefix if prefix[-1].isascii() and prefix[-1].isdecimal() else ()
    return ()


@dataclass(frozen=True)
class _Label:
    material_type: MaterialType
    number: int | None
    strong_filename: bool


def _labels(tokens: tuple[str, ...]) -> tuple[_Label, ...]:
    markers = tuple(_ALIASES.get(token, token) for token in tokens)
    roles = set(markers)
    main = roles & _LABELS.keys()
    # These are explicit document purposes. An exam or lecture marker within
    # such a label supplies context for the purpose, never a rival purpose.
    explicit = main & {
        "flashcards",
        "guide",
        "syllabus",
        "textbook",
        "project",
        "transcript",
    }
    if "exam" in main and "prep" in roles:
        explicit.add("guide")
    selected = explicit or main
    labels: list[_Label] = []
    for marker in sorted(selected):
        kind = _LABELS[marker][0]
        number_markers = {marker} if kind in NUMBER_REQUIRED_TYPES else set()
        strong = marker in {"flashcards", "guide", "syllabus", "textbook", "transcript"}
        if marker in {"homework", "exam"} and "solutions" in roles:
            kind = (
                MaterialType.HOMEWORK_SOLUTIONS
                if marker == "homework"
                else MaterialType.EXAM_SOLUTIONS
            )
            strong = True
        elif marker == "exam" and "practice" in roles:
            kind = MaterialType.PRACTICE_EXAM
            strong = True
        elif (
            marker == "transcript"
            and "lecture" in main
            or marker == "flashcards"
            and main & {"lecture", "exam", "homework"} == {"lecture"}
        ):
            number_markers.add("lecture")
        elif marker == "project":
            strong = bool({"projectproposal", "projectreport"} & set(tokens))
        numbers = set()
        if number_markers:
            for index, (current, following) in enumerate(zip(markers, tokens[1:])):
                # Avoid section references such as "lecture 4.2" and ranges
                # represented as adjacent numbers after tokenization.
                if (
                    current in number_markers
                    and tokens[index] not in {"slide", "slides"}
                    and re.fullmatch(r"[0-9]{1,3}", following)
                    and 0 < int(following) <= MAX_MATERIAL_NUMBER
                    and (index + 2 == len(tokens) or not tokens[index + 2].isdecimal())
                ):
                    numbers.add(int(following))
        labels.extend(_Label(kind, number, True) for number in sorted(numbers))
        if not numbers:
            labels.append(_Label(kind, None, strong))
    return tuple(labels)


def _add_labels(
    labels: tuple[_Label, ...],
    source: EvidenceSource,
    evidence: dict[MaterialType, list[MaterialEvidence]],
    numbers: set[MaterialNumberEvidence],
) -> None:
    for kind in sorted(
        {label.material_type for label in labels}, key=lambda kind: kind.name
    ):
        strong = any(
            label.material_type is kind and label.strong_filename for label in labels
        )
        authoritative = source is EvidenceSource.HEADING and any(
            label.material_type is kind and label.number is not None for label in labels
        )
        weight = (
            MIN_SCORE
            if authoritative or (source is EvidenceSource.FILENAME and strong)
            else 4
        )
        if source is EvidenceSource.METADATA and evidence[kind]:
            weight = 2  # PDF titles often duplicate the heading.
        evidence[kind].append(
            MaterialEvidence(source, "Explicit material label", weight)
        )
    for label in labels:
        if label.number is not None:
            numbers.add(
                MaterialNumberEvidence(label.material_type, label.number, source)
            )


_CHAPTER = re.compile(
    r"^chapter\s+([0-9]{1,3}|[ivxlcdm]{1,8})(?:[.:\s–—-]|$)", re.IGNORECASE
)
_QUESTION = re.compile(
    r"^(?:q(?:uestion)?\s*\d*\s*[:.)]|(?:problem|exercise)\s+\d+\b)", re.IGNORECASE
)
_NUMBERED_ITEM = re.compile(r"^\d{1,3}[.)]\s+\S")
_SLIDE = re.compile(r"^slide\s+([0-9]+)\b", re.IGNORECASE)
_ANSWER = re.compile(r"^(?:a(?:nswer)?|solution)\s*\d*\s*[:.)]\s*\S", re.IGNORECASE)
_TIMESTAMP = re.compile(
    r"^(?:\[?\d{1,2}:\d{2}(?::\d{2})?\]?)(?:\s|$)|"
    r"^\d{2}:\d{2}:\d{2}[.,]\d{3}\s+-->"
)
_SPEAKER = re.compile(
    r"^(?:(?i:speaker\s+\d+|instructor|lecturer|student)|[A-Z][a-z]+ [A-Z][a-z]+):\s+\S"
)


def _structure(
    lines: list[str],
    extraction: ExtractionResult,
    evidence: dict[MaterialType, list[MaterialEvidence]],
) -> None:
    def add(kind: MaterialType, weight: int, description: str) -> None:
        evidence[kind].append(
            MaterialEvidence(EvidenceSource.STRUCTURE, description, weight)
        )

    def groups(*patterns: str) -> int:
        return sum(
            any(re.search(pattern, line, re.IGNORECASE) for line in lines)
            for pattern in patterns
        )

    def labeled(kind: MaterialType) -> bool:
        return any(
            item.source in {EvidenceSource.HEADING, EvidenceSource.METADATA}
            for item in evidence.get(kind, ())
        )

    chapters = {match[1].lower() for line in lines if (match := _CHAPTER.match(line))}
    contents = groups(r"^(?:table of )?contents\s*[:.]?$") > 0 or any(
        front.casefold() == "table of" and back.casefold() == "contents"
        for front, back in itertools.pairwise(lines)
    )
    isbn = groups(
        r"\bisbn(?:[- ]1[03])?\s*[: ]\s*"
        r"(?:(?:[0-9][ -]*){12}[0-9]|(?:[0-9][ -]*){9}[0-9x])\b(?![ -]*\d)"
    )
    imprint = groups(
        r"\ball rights reserved\b|\bcopyright\s*(?:©\s*)?(?:19|20)\d{2}\b",
        r"\b(?:published by|university press)\b",
        r"\b(?:\w+|\d+)\s+edition\b",
    )
    sections = {
        match[1]
        for line in lines
        if (match := re.match(r"^(\d{1,2})\.\d{1,2}\s+[A-Z]", line))
    }
    preface = groups(r"^(?:preface|foreword)\b")
    back_matter = groups(r"^(?:bibliography|references|index)\s*[:.]?$")
    credited = groups(r"^(?:authors?\s*:|by\s+[A-Z])\s*\S") > 0
    book_features = (
        (len(chapters) >= 2, 4, "Multiple distinct chapter headings or entries"),
        (contents, 3, "Table of contents heading"),
        (len(sections) >= 2, 2, "Numbered sections from multiple chapters"),
        (isbn or imprint >= 2, 4, "ISBN or multiple publishing details"),
        (preface, 2, "Preface or foreword heading"),
        (back_matter, min(back_matter, 2), "Bibliography or index heading"),
    )
    # Require complementary structure. Length and title/author metadata can
    # corroborate a book, but also commonly occur in reports and course packs.
    if sum(bool(found) for found, _, _ in book_features) >= 2 and (
        len(chapters) >= 2 or contents or isbn or imprint >= 2
    ):
        for found, weight, description in book_features:
            if found:
                add(MaterialType.TEXTBOOK, weight, description)
        if extraction.metadata.author or credited:
            add(MaterialType.TEXTBOOK, 1, "Authorship credit alongside book structure")
        title = extraction.metadata.title or ""
        if len(lines) >= 2 and (
            ":" in title
            or any(
                re.match(
                    r"^(?:an? introduction|a guide|principles)\b", line, re.IGNORECASE
                )
                for line in lines[1:5]
            )
        ):
            add(MaterialType.TEXTBOOK, 1, "Title and subtitle alongside book structure")
        if (extraction.page_count or 0) >= 80 and extraction.pages_inspected >= 2:
            add(MaterialType.TEXTBOOK, 1, "Long document with book structure")

    timestamps = sum(bool(_TIMESTAMP.match(line)) for line in lines)
    speakers = sum(
        bool(_SPEAKER.match(_TIMESTAMP.sub("", line).strip())) for line in lines
    )
    if timestamps >= 3:
        add(MaterialType.TRANSCRIPT, 4, "Repeated timestamped entries")
    if speakers >= 3:
        add(MaterialType.TRANSCRIPT, 4, "Repeated speaker turns")
    if timestamps >= 3 and groups(r"^webvtt\b|\s-->\s"):
        add(MaterialType.TRANSCRIPT, 4, "Caption file structure")

    syllabus_sections = groups(
        r"^(?:course description|course objectives|learning outcomes)\b",
        r"^(?:grading policy|grading breakdown|assessment breakdown|grading)\b",
        r"^(?:office hours|instructor|contact information)\s*:",
        r"^(?:course schedule|weekly schedule|course calendar)\b",
        r"^(?:attendance policy|required materials|prerequisites)\b",
    )
    if syllabus_sections >= 2:
        add(
            MaterialType.SYLLABUS,
            min(8, syllabus_sections * 2),
            "Course administration and policy sections",
        )

    project_sections = groups(
        r"^(?:project scope|project objectives|project proposal|project overview)\b",
        r"^(?:deliverables|final deliverable)\b",
        r"^(?:milestones|project timeline)\b",
        r"^(?:team roles|team members|evaluation rubric)\b",
    )
    if project_sections >= 2:
        add(
            MaterialType.PROJECT,
            min(8, project_sections * 3),
            "Project scope, deliverables, timeline or team sections",
        )

    review_sections = groups(
        r"^(?:key concepts|topics to review|review topics|exam topics)\b",
        r"^(?:formula sheet|key formulas|reference formulas)\b",
        r"^(?:study checklist|study tips|review checklist|what to know)\b",
        r"^(?:common mistakes|review questions|practice questions)\b",
    )
    if review_sections >= 2:
        add(
            MaterialType.STUDY_GUIDE,
            min(8, review_sections * 3),
            "Multiple review, reference or study checklist sections",
        )

    questions = sum(
        bool(_QUESTION.match(line) or _NUMBERED_ITEM.match(line)) for line in lines
    )
    pairs = sum(
        bool((_QUESTION.match(front) or front.endswith("?")) and _ANSWER.match(back))
        for front, back in itertools.pairwise(lines)
    )
    tab_rows = [line.split("\t") for line in lines if "\t" in line]
    fronts = {
        cells[0].strip().lower()
        for cells in tab_rows
        if len(cells) == 2 and all(cell.strip() for cell in cells)
    }
    if (
        len(fronts) >= 3
        and len(tab_rows) >= len(lines) * 0.75
        and not all(re.fullmatch(r"[\d.]+", front) for front in fronts)
    ):
        add(MaterialType.FLASHCARDS, 7, "Repeated two-field tab-separated cards")
    if pairs >= 3 and not any(
        labeled(kind)
        for kind in (MaterialType.HOMEWORK_SOLUTIONS, MaterialType.EXAM_SOLUTIONS)
    ):
        add(MaterialType.FLASHCARDS, 7, "Repeated adjacent question and answer pairs")

    slides = groups(r"^(?:slide\s+[0-9]+|slides?\s*[:.]?$)")
    lecture_sections = groups(
        r"^(?:learning objectives|today.s agenda|lecture outline)\b",
        r"^(?:lecture summary|key takeaways|recap)\b",
    )
    if len({match[1] for line in lines if (match := _SLIDE.match(line))}) >= 2:
        add(MaterialType.LECTURE, 7, "Multiple slide headings")
    elif slides or lecture_sections:
        add(MaterialType.LECTURE, 3, "Slide or lecture outline structure")
    if lecture_sections >= 2:
        add(MaterialType.LECTURE, 2, "Both lecture objectives and recap sections")

    exam_conditions = groups(
        r"\b(?:time limit\b|duration\s*:|minutes allowed\b|time allowed\b|closed.book\b|no notes\b)",
        r"\b(?:total points\b|show (?:all )?your work\b|student name\s*:|write your name\b)",
    )
    submission = groups(
        r"\b(?:due date\b|due\s*:)",
        r"\b(?:submission instructions\b|submit (?:your|by|on)\b)",
    )
    academic_tasks = (
        submission + groups(r"^(?:problem|exercise)\s+\d+\b")
        if submission or labeled(MaterialType.HOMEWORK)
        else 0
    )
    answers = sum(bool(_ANSWER.match(line)) for line in lines)
    solution_structure = answers >= 2 or groups(
        r"^(?:answer key|worked solutions)\s*[:.]?$"
    )
    for plain, related, markers in (
        (MaterialType.HOMEWORK, (MaterialType.HOMEWORK_SOLUTIONS,), academic_tasks),
        (
            MaterialType.EXAM,
            (MaterialType.PRACTICE_EXAM, MaterialType.EXAM_SOLUTIONS),
            exam_conditions,
        ),
    ):
        focused = tuple(kind for kind in related if labeled(kind))
        if questions >= 2 and markers and not focused:
            add(
                plain,
                3 + min(markers * 2, 4),
                "Multiple tasks with category-specific instructions",
            )
        for kind in focused:
            if kind is MaterialType.PRACTICE_EXAM and questions >= 2:
                add(kind, 4, "Multiple practice questions")
            elif kind is not MaterialType.PRACTICE_EXAM and solution_structure:
                add(kind, 4, "Answer key or repeated worked answers")


def _coverage(extraction: ExtractionResult | None) -> ExtractionCoverage:
    if extraction is None:
        return ExtractionCoverage(None, None, (), ("No document extraction supplied.",))
    limitations = []
    if extraction.status is not ExtractionStatus.SUCCESS:
        limitations.append(f"Extraction status is {extraction.status.value}.")
    if extraction.incomplete:
        limitations.append("Extraction is incomplete.")
    if extraction.truncated or len(extraction.text) > MAX_EXTRACTED_CHARACTERS:
        limitations.append("Document text, pages or metadata were bounded.")
    if (
        extraction.page_count is not None
        and extraction.pages_inspected < extraction.page_count
    ):
        limitations.append("PDF page coverage is incomplete.")
    return ExtractionCoverage(
        extraction.status,
        extraction.page_count,
        extraction.inspected_pages,
        tuple(limitations),
    )


def _rank(
    evidence: dict[MaterialType, list[MaterialEvidence]],
) -> tuple[MaterialCandidate, ...]:
    candidates = (
        MaterialCandidate(kind, sum(item.weight for item in items), tuple(items))
        for kind, items in evidence.items()
        if items
    )
    return tuple(
        sorted(
            candidates,
            key=lambda candidate: (-candidate.score, candidate.material_type.name),
        )
    )


def predict_material(
    filename: str | Path, extraction: ExtractionResult | None = None
) -> MaterialPrediction:
    """Recommend a type and optional number without accessing the filesystem.

    Pass an existing extraction or obtain one with content.extract_document.
    Evidence descriptions are fixed labels and contain no document excerpts.
    """
    stem = Path(str(filename).replace("\\", "/")).stem
    tokens = _filename_tokens(stem) if len(stem) <= MAX_FILENAME_CHARACTERS else ()
    filename_labels = _labels(tokens)
    filename_number_ambiguous = any(
        _ALIASES.get(marker) in {"lecture", "homework", "exam", "transcript"}
        and (
            following == "maskeddate"
            or following.isdecimal()
            and index + 2 < len(tokens)
            and tokens[index + 2].isdecimal()
        )
        for index, (marker, following) in enumerate(itertools.pairwise(tokens))
    )
    evidence: dict[MaterialType, list[MaterialEvidence]] = defaultdict(list)
    numbers: set[MaterialNumberEvidence] = set()
    conflicts: list[MaterialConflict] = []
    coverage = _coverage(extraction)
    if len(stem) > MAX_FILENAME_CHARACTERS:
        coverage = ExtractionCoverage(
            coverage.status,
            coverage.page_count,
            coverage.inspected_pages,
            (*coverage.limitations, "Filename exceeded the analysis bound."),
        )

    heading_types: set[MaterialType] = set()
    numbered_document_types: set[MaterialType] = set()
    if extraction and extraction.status in {
        ExtractionStatus.SUCCESS,
        ExtractionStatus.NO_TEXT,
    }:
        text = extraction.text[:MAX_EXTRACTED_CHARACTERS]

        def clean_lines(section: str, *, headings: bool = False) -> list[str]:
            return [
                unicodedata.normalize("NFKC", line[:MAX_LINE_CHARACTERS])
                .lstrip("# ")
                .strip()
                for raw in section.splitlines()
                if (line := raw.strip())
                and (not headings or len(line) <= MAX_LINE_CHARACTERS)
            ]

        lines = clean_lines(text)
        starts = extraction.page_starts or (0,)
        ends = (*starts[1:], len(text))
        heading_tokens: list[tuple[str, ...]] = []
        title_lines = (
            MAX_TITLE_LINES if extraction.file_format is DocumentFormat.PDF else 4
        )
        for start, end in itertools.islice(
            zip(starts, ends, strict=True), MAX_INTRODUCTORY_PAGES
        ):
            page_lines = clean_lines(text[start:end], headings=True)[:title_lines]
            for index, (line, following) in enumerate(
                itertools.pairwise([*page_lines, ""])
            ):
                if _SLIDE.match(line):
                    continue
                tokens = _heading_tokens(line, exact=True)
                if not tokens and not heading_tokens:
                    descriptive = _heading_tokens(line)
                    if not any(
                        label.number is not None for label in _labels(descriptive)
                    ) or re.search(r"(?<!\w)\d{1,3}\s+[A-Z][^.!?]*$", line):
                        tokens = descriptive
                if re.match(r"^#?\d{1,3}\b", following) and any(
                    label.material_type in NUMBER_REQUIRED_TYPES
                    and label.number is None
                    for label in _labels(tokens)
                ):
                    tokens = (
                        _heading_tokens(f"{line} {following}", exact=True) or tokens
                    )
                if tokens:
                    heading_tokens.append(tokens)
                    if start and index == 0:
                        numbered_document_types.update(
                            label.material_type
                            for label in _labels(tokens)
                            if label.number is not None
                        )

        primary = heading_tokens[0] if heading_tokens else ()
        if (
            len(heading_tokens) > 1
            and len(heading_tokens[1]) == 1
            and _ALIASES.get(heading_tokens[1][0])
            in {"solutions", "practice", "prep", "flashcards", "guide", "transcript"}
        ):
            primary += heading_tokens[1]
        heading_labels = _labels(primary)
        heading_types = {label.material_type for label in heading_labels}
        if heading_types & (NUMBER_REQUIRED_TYPES | {MaterialType.FLASHCARDS}):
            heading_tokens.extend(
                _heading_tokens(line, exact=True)
                for line in clean_lines(text, headings=True)
                if any(character.isdecimal() for character in line)
                and not _SLIDE.match(line)
            )
        for tokens in heading_tokens:
            for label in _labels(tokens):
                if label.material_type in heading_types and label.number is not None:
                    numbers.add(
                        MaterialNumberEvidence(
                            label.material_type, label.number, EvidenceSource.HEADING
                        )
                    )
        _add_labels(heading_labels, EvidenceSource.HEADING, evidence, numbers)
        metadata_labels = _labels(
            _heading_tokens((extraction.metadata.title or "")[:MAX_METADATA_CHARACTERS])
            or _heading_tokens(
                (extraction.metadata.subject or "")[:MAX_METADATA_CHARACTERS]
            )
        )
        numbered_document_types.update(
            label.material_type
            for label in (*heading_labels, *metadata_labels)
            if label.number is not None
        )
        _add_labels(metadata_labels, EvidenceSource.METADATA, evidence, numbers)
        _structure(lines, extraction, evidence)

    document = _rank(evidence)
    document_types = {
        candidate.material_type
        for candidate in document
        if candidate.score >= MIN_SCORE
    }
    _add_labels(filename_labels, EvidenceSource.FILENAME, evidence, numbers)
    filename_types = {label.material_type for label in filename_labels}
    document_claims = (document_types or heading_types) | numbered_document_types
    if len(numbered_document_types) > 1:
        conflicts.append(
            MaterialConflict(
                "Explicit document titles identify different material types.",
                tuple(sorted(numbered_document_types, key=lambda kind: kind.name)),
            )
        )
    if filename_types and document_claims - filename_types:
        conflicts.append(
            MaterialConflict(
                "Filename and document evidence identify different material types.",
                tuple(
                    sorted(filename_types | document_claims, key=lambda kind: kind.name)
                ),
            )
        )

    candidates = _rank(evidence)
    ranked_numbers = tuple(
        sorted(
            numbers,
            key=lambda item: (item.material_type.name, item.number, item.source.value),
        )
    )
    number_conflicts = {
        kind: tuple(
            sorted(
                {item.number for item in ranked_numbers if item.material_type is kind}
            )
        )
        for kind in {item.material_type for item in ranked_numbers}
    }
    type_conflict = bool(conflicts)
    for kind, values in sorted(number_conflicts.items(), key=lambda item: item[0].name):
        if len(values) > 1:
            conflicts.append(
                MaterialConflict("Multiple explicit material numbers.", (kind,), values)
            )

    def result(
        status: MaterialPredictionStatus,
        explanation: str,
        kind: MaterialType | None = None,
        number: int | None = None,
    ) -> MaterialPrediction:
        return MaterialPrediction(
            status,
            kind,
            number,
            candidates,
            ranked_numbers,
            tuple(conflicts),
            coverage,
            explanation,
            filename_number_ambiguous,
        )

    if type_conflict:
        return result(
            MaterialPredictionStatus.CONFLICTING_EVIDENCE, conflicts[0].description
        )
    if not candidates:
        return result(
            MaterialPredictionStatus.INSUFFICIENT_EVIDENCE,
            "No reliable material indicators were found.",
        )
    top = candidates[0]
    if top.score < MIN_SCORE:
        return result(
            MaterialPredictionStatus.WEAK_EVIDENCE,
            "No candidate reached the minimum evidence score.",
        )
    if len(candidates) > 1 and top.score - candidates[1].score < MIN_MARGIN:
        return result(
            MaterialPredictionStatus.AMBIGUOUS,
            "The leading candidates are within the evidence margin.",
        )

    values = number_conflicts.get(top.material_type, ())
    explanation = "The leading candidate meets the minimum evidence score and margin."
    if len(values) > 1:
        explanation += " Multiple explicit numbers prevent a number recommendation."
    elif not values and top.material_type in NUMBER_REQUIRED_TYPES:
        explanation += " No reliable number was found for this material type."
    return result(
        MaterialPredictionStatus.RECOMMENDED,
        explanation,
        top.material_type,
        values[0] if len(values) == 1 else None,
    )
