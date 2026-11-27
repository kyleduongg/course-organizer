"""Bounded smart analysis and review of an existing scanner snapshot."""

import re
from collections.abc import Callable
from dataclasses import replace

from rich.console import Console

from course_organizer.classifier import MaterialType
from course_organizer.config import Config
from course_organizer.content import (
    DocumentFormat,
    document_byte_limit,
    document_format,
)
from course_organizer.manual import ReviewStopped
from course_organizer.recommendation import (
    RecommendationEngine,
    RecommendationResult,
    RecommendationStatus,
)
from course_organizer.recommendation_review import (
    review_recommendations,
    show_recommendation_summary,
)
from course_organizer.scanner import (
    ScanEntry,
    ScanResult,
    ScanStatus,
    apply_accepted_classification,
    finalize_scan,
    propose_destination,
)

MAX_BATCH_CANDIDATES = 24
MAX_BATCH_INPUT_BYTES = 160 * 1024 * 1024
MAX_BATCH_PROFILE_BUILDS = 3

_ELIGIBLE = frozenset({ScanStatus.READY, ScanStatus.COLLISION, ScanStatus.NEEDS_REVIEW})


def _straightforward(entry: ScanEntry) -> bool:
    classification = entry.classification
    return bool(
        classification
        and classification.complete
        and classification.course_code
        and classification.material_type is MaterialType.LECTURE
        and re.fullmatch(
            re.escape(classification.course_code) + r"[ _-]+lecture[ _-]*[0-9]{1,3}",
            entry.source_path.stem,
            re.IGNORECASE | re.ASCII,
        )
    )


def _hold(
    entry: ScanEntry, explanation: str, *, status: ScanStatus = ScanStatus.NEEDS_REVIEW
) -> ScanEntry:
    return replace(
        entry,
        status=status,
        explanation=explanation,
        relative_destination=None,
        absolute_destination=None,
        destination_occupied=False,
    )


def smart_scan(
    scan: ScanResult,
    config: Config,
    *,
    console: Console,
    review: bool,
    interactive: bool,
    read: Callable[[str], str],
) -> ScanResult:
    """Analyze selected documents, then finalize only approved or automatic proposals."""
    engine = RecommendationEngine(config, max_profile_builds=MAX_BATCH_PROFILE_BUILDS)
    entries = list(scan.entries)
    candidates: dict[int, RecommendationResult] = {}
    input_bytes = analyzed = 0
    ordered_indices = sorted(
        range(len(entries)),
        key=lambda index: entries[index].status is not ScanStatus.NEEDS_REVIEW,
    )
    for index in ordered_indices:
        entry = entries[index]
        if entry.status not in _ELIGIBLE:
            continue
        identity = entry.source_identity
        if identity is None or identity.links != 1:
            entries[index] = _hold(
                entry,
                "Smart organization requires a verified single-link source.",
                status=ScanStatus.ERROR,
            )
            continue
        # PDFs must fit the analysis budget even when the filename is complete.
        file_format = document_format(entry.source_path)
        if file_format is None or (
            file_format is not DocumentFormat.PDF and _straightforward(entry)
        ):
            evidence = entry.automatic_evidence
            if evidence and evidence.classification.complete:
                # Refresh provisional collisions before checking the final set of targets.
                entries[index] = propose_destination(
                    replace(entry, explanation=evidence.explanation),
                    evidence.classification,
                    config,
                )
            elif file_format is None:
                entries[index] = _hold(
                    entry,
                    "Smart content extraction is unavailable for this extension. "
                    + entry.explanation,
                )
            continue
        if identity.size > document_byte_limit(file_format):
            entries[index] = _hold(
                entry,
                "Smart analysis skipped: document exceeds the per-file byte limit.",
            )
            continue
        if (
            analyzed >= MAX_BATCH_CANDIDATES
            or input_bytes + identity.size > MAX_BATCH_INPUT_BYTES
        ):
            entries[index] = _hold(
                entry,
                "Smart analysis skipped: batch candidate or input-byte limit reached.",
            )
            continue
        input_bytes += identity.size
        analyzed += 1
        result = engine.recommend(
            entry.source_path,
            expected_identity=identity,
            scanned_pdf=entry.automatic_evidence.content
            if entry.automatic_evidence
            else None,
        )

        if (
            _straightforward(entry)
            and result.status is RecommendationStatus.COMPLETE
            and result.proposed_classification == entry.classification
        ):
            continue
        candidates[index] = result

    if candidates and review:
        reviewed = review_recommendations(
            tuple(candidates.values()),
            config,
            console=console,
            interactive=interactive,
            read=read,
        )
        if reviewed.cancelled:
            raise ReviewStopped
        for index, decision in zip(candidates, reviewed.decisions, strict=True):
            entry = entries[index]
            if decision.accepted is not None:
                entries[index] = apply_accepted_classification(
                    entry, decision.accepted, config, scan.source_directory
                )
            else:
                result = candidates[index]
                reason = decision.explanation or (
                    f"Recommendation {decision.status.value} ({result.status.value.replace('_', ' ')})."
                )
                entries[index] = _hold(entry, reason)
    elif candidates:
        show_recommendation_summary(tuple(candidates.values()), console)
        for index, result in candidates.items():
            entries[index] = replace(
                _hold(
                    entries[index],
                    f"Recommendation {result.status.value.replace('_', ' ')}.\nClassification approval pending",
                ),
                provisional_destination=(
                    result.proposed_relative_destination
                    if result.status is RecommendationStatus.COMPLETE
                    else None
                ),
            )
    finalized = finalize_scan(
        scan.source_directory,
        entries,
        scan.summary.files_examined,
        duplicate_config=config,
        version_config=config,
    )
    return replace(finalized, root_identity=scan.root_identity)
