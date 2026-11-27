"""Resolve incomplete scan classifications in memory."""

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TypeVar

from course_organizer.classifier import (
    ACADEMIC_EXTENSIONS,
    MAX_MATERIAL_NUMBER,
    NUMBER_REQUIRED_TYPES,
    MaterialType,
    classification_reasons,
)
from course_organizer.config import Config
from course_organizer.file_classifier import DetectionSource
from course_organizer.filesystem import FileIdentity
from course_organizer.scanner import (
    ScanEntry,
    ScanResult,
    ScanStatus,
    finalize_scan,
    propose_destination,
    review_source_issue,
)


@dataclass(frozen=True)
class ManualDecision:
    course_code: str | None = None
    material_type: MaterialType | None = None
    material_number: int | None = None
    lecture_part: int | None = None


def apply_manual_decision(
    entry: ScanEntry, decision: ManualDecision, config: Config, source_directory: Path
) -> ScanEntry:
    """Validate a decision and use the usual scanner checks for its proposal."""
    original = entry.classification
    if entry.status is not ScanStatus.NEEDS_REVIEW or original is None:
        raise ValueError("Only files needing review can be manually classified.")
    if (
        original.extension not in ACADEMIC_EXTENSIONS
        or original.extension != entry.source_path.suffix.lower()
    ):
        raise ValueError("Unsupported academic file extension.")

    course = (
        original.course_code if decision.course_code is None else decision.course_code
    )
    if course not in config.courses:
        raise ValueError("Select a course registered for the active quarter.")
    kind = decision.material_type or original.material_type
    number = original.material_number if kind is original.material_type else None
    if decision.material_number is not None:
        number = decision.material_number
        if kind not in NUMBER_REQUIRED_TYPES and kind is not MaterialType.FLASHCARDS:
            raise ValueError("This category does not use a material number.")
        if type(number) is not int or not 1 <= number <= MAX_MATERIAL_NUMBER:
            raise ValueError(
                f"Material number must be between 1 and {MAX_MATERIAL_NUMBER}."
            )

    part = (
        original.lecture_part
        if kind is original.material_type and number == original.material_number
        else None
    )
    if decision.lecture_part is not None:
        if kind not in {MaterialType.LECTURE, MaterialType.TRANSCRIPT}:
            raise ValueError("Only lectures and transcripts use a lecture part.")
        if (
            type(decision.lecture_part) is not int
            or not 0 <= decision.lecture_part <= MAX_MATERIAL_NUMBER
        ):
            raise ValueError("Invalid lecture part.")
        part = decision.lecture_part or None
    reasons = classification_reasons(course, kind, number, original.extension)
    if reasons:
        raise ValueError(" ".join(reasons))
    fields = tuple(
        field
        for field, value in (
            ("course", decision.course_code),
            ("material type", decision.material_type),
            ("material number", decision.material_number),
            ("lecture part", decision.lecture_part),
        )
        if value is not None
    )
    if not fields:
        raise ValueError("At least one manual decision is required.")
    issue = review_source_issue(entry.source_path, source_directory, config)
    if issue:
        return replace(entry, status=ScanStatus.ERROR, explanation=issue)
    if entry.source_identity is not None:
        try:
            if (
                FileIdentity.from_stat(entry.source_path.lstat())
                != entry.source_identity
            ):
                raise OSError("Source changed since classification.")
        except OSError as exc:
            return replace(entry, status=ScanStatus.ERROR, explanation=str(exc))
    updated = replace(
        original,
        course_code=course,
        material_type=kind,
        material_number=number,
        lecture_part=part,
        complete=True,
        explanation=None,
    )
    return propose_destination(
        replace(
            entry,
            explanation="Manually supplied " + ", ".join(fields) + ".",
            detection_source=DetectionSource.MANUAL
            if decision.course_code
            else entry.detection_source,
            manual_fields=fields,
        ),
        updated,
        config,
    )


class _SkipFile(Exception):
    pass


class ReviewStopped(Exception):
    pass


Choice = TypeVar("Choice", str, MaterialType)
MATERIAL_TYPES = tuple(
    kind for kind in MaterialType if kind is not MaterialType.UNKNOWN
)


def parse_review_number(value: str, maximum: int) -> int | None:
    digits = value.lstrip("0")
    if re.fullmatch(r"[0-9]+", value) and 0 < len(digits) <= len(str(maximum)):
        number = int(digits)
        if number <= maximum:
            return number
    return None


def review_scan(
    result: ScanResult,
    config: Config,
    *,
    read: Callable[[str], str],
    write: Callable[[str], None],
    cancel_on_stop: bool = False,
    check_duplicates: bool = False,
    version_homework: bool = False,
    version_materials: bool = False,
) -> ScanResult:
    """Review pending entries and return the updated in-memory scan."""
    entries = list(result.entries)

    def ask(prompt: str) -> str:
        answer = read(prompt).strip().lower()
        if answer in {"s", "skip"}:
            raise _SkipFile
        if answer in {"q", "quit"}:
            raise ReviewStopped
        return answer

    def choose(label: str, choices: tuple[Choice, ...]) -> Choice:
        for index, choice in enumerate(choices, 1):
            write(
                f"  {index}. {choice.value if isinstance(choice, MaterialType) else choice}"
            )
        while True:
            selected = parse_review_number(
                ask(f"{label} [number, s to skip, q to stop]: "), len(choices)
            )
            if selected is not None:
                return choices[selected - 1]
            write(f"Enter a selection from 1 to {len(choices)}.")

    for index, entry in enumerate(entries):
        current = entry.classification
        if entry.status is not ScanStatus.NEEDS_REVIEW or current is None:
            continue
        relative = entry.source_path.relative_to(result.source_directory)
        write(f"Reviewing {relative.as_posix()!r}")
        number_label = (
            f" #{current.material_number}"
            if current.material_number is not None
            else ""
        )
        write(
            f"Current classification: {current.course_code or 'Unresolved course'} · {current.material_type.value}{number_label}"
        )
        write(entry.explanation)
        evidence = entry.automatic_evidence
        filename = evidence.filename_classification if evidence else None
        if filename:
            if filename.course_code:
                write(f"Filename course evidence: {filename.course_code}.")
            elif filename.explanation:
                write(f"Filename evidence: {filename.explanation}")
        if not config.courses:
            write(
                f"No courses registered for {config.active_quarter}. Run 'course-organizer course add COURSE' and scan again."
            )
            break
        try:
            course = None
            if current.course_code is None:
                course = choose("Select course", tuple(config.courses))
            kind = current.material_type
            if kind is MaterialType.UNKNOWN:
                kind = choose("Select material type", MATERIAL_TYPES)
            number = None
            has_number = (
                kind is current.material_type and current.material_number is not None
            )
            if not has_number and (
                kind in NUMBER_REQUIRED_TYPES or kind is MaterialType.FLASHCARDS
            ):
                optional = kind is MaterialType.FLASHCARDS
                options = ", Enter to keep the filename" if optional else ""
                while True:
                    answer = ask(
                        f"Material number [1–{MAX_MATERIAL_NUMBER}{options}, s to skip, q to stop]: "
                    )
                    if optional and not answer:
                        break
                    number = parse_review_number(answer, MAX_MATERIAL_NUMBER)
                    if number is not None:
                        break
                    write(f"Enter a positive integer from 1 to {MAX_MATERIAL_NUMBER}.")
            entries[index] = apply_manual_decision(
                entry,
                ManualDecision(
                    course, kind if kind is not current.material_type else None, number
                ),
                config,
                result.source_directory,
            )
        except _SkipFile:
            write("File skipped. Its classification still needs review.")
        except (ReviewStopped, EOFError, KeyboardInterrupt, OSError):
            write("Interactive review stopped.")
            if cancel_on_stop:
                raise ReviewStopped from None
            break

    updated = finalize_scan(
        result.source_directory,
        entries,
        result.summary.files_examined,
        duplicate_config=config
        if check_duplicates or result.check_duplicates or version_materials
        else None,
        version_config=config
        if version_homework or result.version_homework or version_materials
        else None,
        version_materials=version_materials or result.version_materials,
    )
    return replace(updated, root_identity=result.root_identity)
