"""Review recommendations in memory before scanner validation and move approval."""

import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.text import Text

from course_organizer._compat import StrEnum
from course_organizer.classifier import (
    MAX_MATERIAL_NUMBER,
    NUMBER_REQUIRED_TYPES,
    ClassificationResult,
    MaterialType,
    classification_reasons,
)
from course_organizer.config import Config
from course_organizer.content import (
    ExtractionStatus,
    document_byte_limit,
    document_format,
)
from course_organizer.filesystem import FileIdentity
from course_organizer.hashing import hash_file
from course_organizer.manual import (
    MATERIAL_TYPES,
    ManualDecision,
    ReviewStopped,
    parse_review_number,
)
from course_organizer.naming import generate_destination
from course_organizer.recommendation import (
    RecommendationField as Field,
)
from course_organizer.recommendation import (
    RecommendationResult,
)
from course_organizer.recommendation import (
    RecommendationStatus as Status,
)
from course_organizer.terminal import safe_terminal_text
from course_organizer.versioning import (
    VersionInventory,
    material_family,
    snapshot_inventory,
)


class ReviewStatus(StrEnum):
    ACCEPTED = "accepted"
    EDITED = "edited"
    SKIPPED = "skipped"
    UNRESOLVED = "unresolved"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class AcceptedClassification:
    """Classification approval bound to the analyzed source, for scanner validation."""

    source_path: Path
    source_identity: FileIdentity
    classification: ClassificationResult
    corrections: ManualDecision
    sha256: str
    approved_destination: Path | None = None
    destination_inventory: VersionInventory | None = None


@dataclass(frozen=True)
class ReviewDecision:
    source_path: Path | None
    original_classification: ClassificationResult
    recommendation_status: Status
    status: ReviewStatus = ReviewStatus.UNRESOLVED
    accepted: AcceptedClassification | None = None
    explanation: str | None = None


@dataclass(frozen=True)
class ReviewResult:
    decisions: tuple[ReviewDecision, ...]
    cancelled: bool = False


_EDITABLE = frozenset({Status.COMPLETE, Status.PARTIAL, Status.CONFLICTING_EVIDENCE})
_EVIDENCE_LIMIT = 5


def _brief(value: str) -> str:
    return value if len(value) <= 160 else value[:157] + "..."


def _label(
    course: str | None,
    kind: MaterialType | None,
    number: int | None,
    part: int | None = None,
) -> str:
    category = kind.value if kind and kind is not MaterialType.UNKNOWN else "—"
    return (
        f"{course or '—'} · {category}"
        + (f" #{number}" if number is not None else "")
        + (f" · Part {part}" if part is not None else "")
    )


def _issues(result: RecommendationResult) -> str:
    parts = [
        f"{conflict.field.value}: {_brief(', '.join(map(str, conflict.values)))}"
        for conflict in result.conflicts[:_EVIDENCE_LIMIT]
    ]
    if result.profile_build_limited:
        parts.append("Course similarity skipped: batch profile build limit reached.")
    if result.unresolved_fields:
        parts.append(
            "Open: " + ", ".join(field.value for field in result.unresolved_fields)
        )
    return " | ".join(parts)


def _snapshot_issue(result: RecommendationResult) -> str | None:
    if result.status not in _EDITABLE:
        return None
    if (
        result.candidate_path is not None
        and result.candidate_identity is not None
        and result.candidate_content_identity is not None
    ):
        return None
    if result.material_prediction.extraction.status is ExtractionStatus.UNSUPPORTED:
        return "Content format unsupported for recommendation review."
    return "Candidate snapshot unavailable. Run fresh analysis."


def show_recommendation_summary(
    results: Sequence[RecommendationResult], console: Console
) -> None:
    table = Table(title="Classification recommendations")
    table.add_column("#", justify="right")
    table.add_column("File", overflow="fold", max_width=32)
    table.add_column("Recommendation", overflow="fold")
    for index, result in enumerate(results, 1):
        original = result.original_classification
        course = result.recommended_course
        kind = result.recommended_material_type
        number = result.recommended_material_number
        sources = {item.source.value for item in result.explicit_courses}
        if result.course_prediction is not None:
            sources.add("course profiles")
        sources.update(
            evidence.source.value
            for candidate in result.material_prediction.candidates
            for evidence in candidate.evidence
        )
        sources.update(
            item.source.value for item in result.material_prediction.number_evidence
        )
        if original.material_type is kind and kind is not MaterialType.UNKNOWN:
            sources.add("filename")
        corrections = []
        if original.course_code and course and original.course_code != course:
            corrections.append("course")
        if kind and original.material_type not in {kind, MaterialType.UNKNOWN}:
            corrections.append("type")
        if (
            original.material_number is not None
            and original.material_number != number
            and (number is not None or "type" in corrections)
        ):
            corrections.append("number")
        issues = " | ".join(filter(None, (_issues(result), _snapshot_issue(result))))
        target = result.proposed_relative_destination
        status = result.status.value.replace("_", " ")
        if corrections:
            status += " | Changes original " + ", ".join(corrections)
        if issues:
            status += " | " + issues
        lines = [
            "Original: "
            + _label(
                original.course_code,
                original.material_type,
                original.material_number,
                original.lecture_part,
            ),
            "Recommended: "
            + _label(course, kind, number, result.material_prediction.lecture_part),
        ]
        if target is not None:
            lines.append(f"Provisional destination: {target}")
        if sources:
            lines.append("Evidence: " + ", ".join(sorted(sources)))
        lines.append(status)
        table.add_row(
            str(index),
            Text(safe_terminal_text(original.original_filename)),
            Text("\n".join(map(safe_terminal_text, lines))),
        )
    console.print(table)


def _inspect(result: RecommendationResult, write: Callable[[str], None]) -> None:
    write(_issues(result) or "No reported conflicts or open fields.")
    for item in result.explicit_courses[:_EVIDENCE_LIMIT]:
        write(f"{item.source.value}: {', '.join(item.courses)}")
    prediction = result.course_prediction
    if prediction is not None:
        write("Course similarity rankings (up to five)")
        for rank in prediction.ranked_similarities[:_EVIDENCE_LIMIT]:
            write(f"  {rank.course_code}  {rank.similarity:.3f}")
        write(_brief(prediction.explanation))
    else:
        write("Course similarity rankings unavailable for this recommendation.")
    material = result.material_prediction
    write("Material evidence")
    write(_brief(material.explanation))
    for candidate in material.candidates[:_EVIDENCE_LIMIT]:
        write(f"  {candidate.material_type.value} (score {candidate.score})")
        for evidence in candidate.evidence[:_EVIDENCE_LIMIT]:
            write(
                f"    {evidence.source.value} (+{evidence.weight}) · {_brief(evidence.description)}"
            )
    for evidence_number in material.number_evidence[:_EVIDENCE_LIMIT]:
        write(
            f"  {evidence_number.source.value} · {evidence_number.material_type.value} #{evidence_number.number}"
        )
    for conflict in result.conflicts[:_EVIDENCE_LIMIT]:
        write(_brief(conflict.explanation))
    write(f"Extraction: {material.extraction.status or 'unavailable'}")
    for limitation in material.extraction.limitations[:_EVIDENCE_LIMIT]:
        write(_brief(limitation))
    for profile in result.profile_coverage[:_EVIDENCE_LIMIT]:
        details = ", ".join(item.value for item in profile.coverage.limitations)
        write(
            _brief(
                f"Reference {profile.course_code}: {profile.status.value} · {details or profile.explanation or 'no reported limitations'}"
            )
        )
    for explanation in result.explanations[:_EVIDENCE_LIMIT]:
        write(_brief(explanation))


def show_recommendation(result: RecommendationResult, console: Console) -> None:
    """Print a provisional classification and bounded evidence for one file."""

    def write(message: str) -> None:
        console.print(Text(safe_terminal_text(message)), soft_wrap=True)

    original = result.original_classification
    write(f"File: {original.original_filename}")
    write(
        f"Original classification: {_label(original.course_code, original.material_type, original.material_number, original.lecture_part)}"
    )
    write(f"Recommended course: {result.recommended_course or 'Unresolved'}")
    kind = result.recommended_material_type
    write(f"Recommended material type: {kind.value if kind else 'Unresolved'}")
    number = result.recommended_material_number
    if number is not None or (kind and _uses_number(kind)):
        write(
            f"Recommended material number: {number if number is not None else 'None'}"
        )
    write(
        f"Provisional standardized destination: {result.proposed_absolute_destination or 'Unavailable'}"
    )
    write(f"Recommendation status: {result.status.value.replace('_', ' ')}")
    _inspect(result, write)


def _uses_number(kind: MaterialType) -> bool:
    return kind in NUMBER_REQUIRED_TYPES or kind is MaterialType.FLASHCARDS


def _validate(classification: ClassificationResult, config: Config) -> tuple[str, ...]:
    course = classification.course_code
    kind = classification.material_type
    number = classification.material_number
    reasons = classification_reasons(course, kind, number, classification.extension)
    if course is not None and course not in config.courses:
        reasons.append("Select a course registered for the active quarter.")
    if kind not in MATERIAL_TYPES and kind is not MaterialType.UNKNOWN:
        reasons.append("Select a supported material category.")
    if number is not None:
        if not _uses_number(kind):
            reasons.append("This category does not use a material number.")
        elif type(number) is not int or not 1 <= number <= MAX_MATERIAL_NUMBER:
            reasons.append(f"Enter a material number from 1 to {MAX_MATERIAL_NUMBER}.")
    return tuple(reasons)


def _eligible(result: RecommendationResult, config: Config) -> bool:
    proposed = result.proposed_classification
    return (
        result.status is Status.COMPLETE
        and not result.conflicts
        and not result.unresolved_fields
        and _snapshot_issue(result) is None
        and proposed is not None
        and proposed.complete
        and result.destination is not None
        and result.destination.generated
        and not _validate(proposed, config)
    )


def _record(
    decision: ReviewDecision,
    result: RecommendationResult,
    classification: ClassificationResult,
    corrections: ManualDecision,
    config: Config,
) -> ReviewDecision:
    path, snapshot = result.candidate_path, result.candidate_identity
    digest = result.candidate_content_identity
    file_format = document_format(path) if path is not None else None
    try:
        if (
            path is None
            or snapshot is None
            or digest is None
            or snapshot.links != 1
            or file_format is None
            or snapshot.size > document_byte_limit(file_format)
            or hash_file(path, snapshot) != digest
        ):
            raise OSError("Candidate identity could not be verified.")
    except (OSError, ValueError):
        return replace(
            decision,
            recommendation_status=Status.CANDIDATE_CHANGED,
            explanation="Candidate could not be verified. Run fresh analysis.",
        )
    proposal = generate_destination(classification, config, resolve_symlinks=False)
    family = material_family(classification, config, proposal)
    try:
        inventory = snapshot_inventory(family, config) if family else None
    except OSError as exc:
        return replace(
            decision,
            explanation=f"Destination could not be verified. Scan again. {exc}",
        )
    return replace(
        decision,
        status=ReviewStatus.EDITED
        if corrections != ManualDecision()
        else ReviewStatus.ACCEPTED,
        accepted=AcceptedClassification(
            path,
            snapshot,
            classification,
            corrections,
            digest,
            proposal.absolute_destination,
            inventory,
        ),
    )


def _edit(
    result: RecommendationResult,
    config: Config,
    ask: Callable[[str], str],
    write: Callable[[str], None],
) -> tuple[ClassificationResult, ManualDecision] | None:
    conflicts = {item.field for item in result.conflicts}
    course = result.recommended_course
    kind = result.recommended_material_type
    number = result.recommended_material_number
    current = replace(
        result.original_classification,
        course_code=course
        if Field.COURSE not in conflicts and course in config.courses
        else None,
        material_type=(kind or MaterialType.UNKNOWN)
        if Field.MATERIAL_TYPE not in conflicts
        else MaterialType.UNKNOWN,
        material_number=number
        if not conflicts.intersection({Field.MATERIAL_TYPE, Field.MATERIAL_NUMBER})
        else None,
        complete=False,
        explanation=None,
        lecture_part=result.material_prediction.lecture_part
        if not conflicts.intersection({Field.MATERIAL_TYPE, Field.MATERIAL_NUMBER})
        else None,
    )
    corrections = ManualDecision()
    courses = tuple(config.courses)
    write(
        "Courses · "
        + " | ".join(f"{i}. {course}" for i, course in enumerate(courses, 1))
    )
    write(
        "Types · "
        + " | ".join(f"{i}. {kind.value}" for i, kind in enumerate(MATERIAL_TYPES, 1))
    )
    while True:
        write(
            _label(
                current.course_code,
                current.material_type,
                current.material_number,
                current.lecture_part,
            )
        )
        reasons = _validate(current, config)
        if (
            Field.MATERIAL_NUMBER in conflicts
            and current.material_type is result.recommended_material_type
            and _uses_number(current.material_type)
            and current.material_number is None
        ):
            reasons += ("Resolve the conflicting material number.",)
        if (
            Field.LECTURE_PART in conflicts
            and current.material_type in {MaterialType.LECTURE, MaterialType.TRANSCRIPT}
            and current.lecture_part is None
            and corrections.lecture_part is None
        ):
            reasons += ("Resolve the conflicting lecture part.",)
        if reasons:
            write(" ".join(reasons))
        command, _, value = ask(
            "Edit [course N, type N, number N, part N, save, Enter to go back, q to cancel review] "
        ).partition(" ")
        value = value.strip()
        if not command:
            return None
        if command == "save" and not value:
            if not reasons and corrections != ManualDecision():
                return replace(current, complete=True), corrections
            write("Resolve the open fields and supply a correction before saving.")
        elif command == "course":
            selection = parse_review_number(value, len(courses))
            if selection is None:
                write("Select a course from the active-quarter list.")
                continue
            course = courses[selection - 1]
            current = replace(current, course_code=course)
            corrections = replace(corrections, course_code=course)
        elif command == "type":
            selection = parse_review_number(value, len(MATERIAL_TYPES))
            if selection is None:
                write("Select a material type from the list.")
                continue
            kind = MATERIAL_TYPES[selection - 1]
            if kind is not current.material_type:
                current = replace(
                    current, material_type=kind, material_number=None, lecture_part=None
                )
                corrections = replace(
                    corrections, material_number=None, lecture_part=None
                )
            corrections = replace(corrections, material_type=kind)
        elif command == "number":
            if not _uses_number(current.material_type):
                write("Select a material type that uses a number first.")
                continue
            number = parse_review_number(value, MAX_MATERIAL_NUMBER)
            if number is None:
                write(f"Enter a positive integer from 1 to {MAX_MATERIAL_NUMBER}.")
                continue
            current = replace(current, material_number=number, lecture_part=None)
            corrections = replace(
                corrections, material_number=number, lecture_part=None
            )
        elif command == "part":
            if current.material_type not in {
                MaterialType.LECTURE,
                MaterialType.TRANSCRIPT,
            }:
                write("Select a lecture or transcript first.")
                continue
            part = (
                0 if value == "0" else parse_review_number(value, MAX_MATERIAL_NUMBER)
            )
            if part is None:
                write(
                    f"Enter a part from 1 to {MAX_MATERIAL_NUMBER}, or 0 for no part."
                )
                continue
            current = replace(current, lecture_part=part or None)
            corrections = replace(corrections, lecture_part=part)
        else:
            write("Enter a listed edit command.")


def review_recommendations(
    results: Sequence[RecommendationResult],
    config: Config,
    *,
    console: Console | None = None,
    read: Callable[[str], str] = input,
    interactive: bool | None = None,
) -> ReviewResult:
    """Review a batch in input order. Cancel discards approvals from this review.

    Inject a console and reader for embedding. The default terminal gate uses stdin.
    The returned classifications still require the scanner and movement workflow.
    """
    results = tuple(results)
    console = console if console is not None else Console()
    decisions = [
        ReviewDecision(
            result.candidate_path,
            result.original_classification,
            result.status,
            explanation=_snapshot_issue(result),
        )
        for result in results
    ]

    def write(message: str) -> None:
        console.print(Text(safe_terminal_text(message)))

    def ask(prompt: str) -> str:
        answer = read(prompt).strip().lower()
        if answer in {"q", "quit", "cancel"}:
            raise ReviewStopped
        return answer

    def pending(index: int) -> bool:
        decision = decisions[index]
        return decision.status is ReviewStatus.UNRESOLVED

    def eligible(index: int) -> bool:
        return decisions[index].recommendation_status is Status.COMPLETE and _eligible(
            results[index], config
        )

    def accept(
        index: int, classification: ClassificationResult, corrections: ManualDecision
    ) -> None:
        decision = _record(
            decisions[index], results[index], classification, corrections, config
        )
        decisions[index] = decision
        write(f"#{index + 1} · {decision.explanation or decision.status.value}")

    if not results:
        return ReviewResult(())
    try:
        show_recommendation_summary(results, console)
        if interactive is None:
            interactive = sys.stdin.isatty()
        if not interactive:
            write("Classification approval requires an interactive terminal.")
            return ReviewResult(tuple(decisions))
        write(
            "Classification approval only. File movement requires separate authorization."
        )
        write(
            "Commands · bulk, inspect N, accept N, edit N, skip N, skip unresolved, done, q"
        )
        while True:
            answer = ask("Review [Enter to finish] ")
            if answer in {"", "done"}:
                return ReviewResult(tuple(decisions))
            if answer == "bulk":
                accepted = False
                for index, result in enumerate(results):
                    proposed = result.proposed_classification
                    if pending(index) and eligible(index) and proposed is not None:
                        accept(index, proposed, ManualDecision())
                        accepted |= decisions[index].status is ReviewStatus.ACCEPTED
                if not accepted:
                    write("No eligible complete recommendations accepted.")
                continue
            if answer == "skip unresolved":
                for index, decision in enumerate(decisions):
                    if pending(index) and not eligible(index):
                        decisions[index] = replace(
                            decision, status=ReviewStatus.SKIPPED
                        )
                write("Unresolved recommendations skipped.")
                continue
            command, _, value = answer.partition(" ")
            selection = parse_review_number(value.strip(), len(results))
            if (
                command not in {"inspect", "accept", "edit", "skip"}
                or selection is None
            ):
                write("Enter a listed command and a valid file number where required.")
                continue
            index = selection - 1
            result = results[index]
            decision = decisions[index]
            if command == "inspect":
                write(result.original_classification.original_filename)
                _inspect(result, write)
                write(decision.explanation or decision.status.value)
            elif not pending(index):
                write("This file already has a review decision.")
            elif command == "skip":
                decisions[index] = replace(decision, status=ReviewStatus.SKIPPED)
                write(f"#{selection} · skipped")
            elif command == "accept":
                proposed = result.proposed_classification
                if eligible(index) and proposed is not None:
                    accept(index, proposed, ManualDecision())
                else:
                    write(
                        decision.explanation
                        or "Only complete, unconflicted recommendations can be accepted directly."
                    )
            elif (
                decision.recommendation_status not in _EDITABLE or decision.explanation
            ):
                write(
                    decision.explanation
                    or "This recommendation is unavailable for editing."
                )
            else:
                edited = _edit(result, config, ask, write)
                if edited is not None:
                    accept(index, *edited)
    except (ReviewStopped, EOFError, KeyboardInterrupt, OSError):
        write("Interactive recommendation review cancelled.")
        return ReviewResult(
            tuple(
                replace(item, status=ReviewStatus.CANCELLED, accepted=None)
                for item in decisions
            ),
            cancelled=True,
        )
