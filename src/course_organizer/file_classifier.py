"""Optional file inspection layered over the pure filename classifier."""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

from course_organizer.classifier import (
    ClassificationResult,
    classification_reasons,
    classify,
)
from course_organizer.content import ContentResult, detect_pdf_course


class DetectionSource(str, Enum):
    MANUAL = "Manual"
    RECOMMENDATION = "Accepted recommendation"
    FILENAME = "Filename"
    PDF_CONTENT = "PDF content"
    UNRESOLVED = "Unresolved"
    AMBIGUOUS = "Ambiguous"


@dataclass(frozen=True)
class FileClassificationResult:
    classification: ClassificationResult
    detection_source: DetectionSource
    explanation: str
    content: ContentResult | None = None
    filename_classification: ClassificationResult | None = None


def classify_file(
    path: str | Path,
    courses: Iterable[str],
    *,
    inspect_content: bool = False,
    source_fd: int | None = None,
) -> FileClassificationResult:
    """Propose a course conservatively; conflicts always require manual review."""
    registered = tuple(courses)
    base = classify(path, registered)
    ambiguous = bool(
        base.explanation
        and base.explanation.startswith("Ambiguous registered courses:")
    )
    source = (
        DetectionSource.AMBIGUOUS
        if ambiguous
        else DetectionSource.FILENAME
        if base.course_code
        else DetectionSource.UNRESOLVED
    )
    if not inspect_content:
        return FileClassificationResult(
            base, source, base.explanation or "Classification complete."
        )
    content = detect_pdf_course(Path(path), registered, source_fd=source_fd)
    conflict = bool(
        base.course_code and any(code != base.course_code for code in content.matches)
    )
    if ambiguous or content.ambiguous or conflict:
        reason = (
            "Manual review required: ambiguous filename or conflicting course evidence. "
            + content.explanation
        )
        result = replace(base, course_code=None, complete=False, explanation=reason)
        return FileClassificationResult(
            result, DetectionSource.AMBIGUOUS, reason, content, base
        )
    if base.course_code is None and content.course_code:
        reasons = classification_reasons(
            content.course_code,
            base.material_type,
            base.material_number,
            base.extension,
        )
        base = replace(
            base,
            course_code=content.course_code,
            complete=not reasons,
            explanation=" ".join(reasons) or None,
        )
        source = DetectionSource.PDF_CONTENT
    explanation = " ".join(filter(None, [base.explanation, content.explanation]))
    return FileClassificationResult(base, source, explanation, content)
