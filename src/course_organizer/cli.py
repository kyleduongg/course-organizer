"""Command-line interface for course-organizer."""

import os
import signal
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from threading import current_thread, main_thread
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from course_organizer.config import (
    Config,
    ConfigError,
    config_path,
    load_config,
    normalize_course,
    quarter_sort_key,
    save_config,
    validate_quarter,
)
from course_organizer.duplicates import DuplicateEvidence, MatchKind
from course_organizer.pairing import (
    PairingReport,
    PairingStatus,
    inventory_lectures,
    project_lectures,
)
from course_organizer.terminal import safe_terminal_text

app = typer.Typer(
    help="Organize academic files by quarter, course, and material type.",
    add_completion=False,
)


def show_version(value: bool) -> None:
    """Print the installed package version and exit when requested."""
    if value:
        Console().print(f"course-organizer {version('course-organizer')}")
        raise typer.Exit()


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            help="Show the installed version and exit.",
            callback=show_version,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Display help when no subcommand is invoked."""
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())


course_app = typer.Typer(help="Manage courses.", no_args_is_help=True)
quarter_app = typer.Typer(help="Manage quarters.", no_args_is_help=True)
config_app = typer.Typer(help="Inspect configuration.", no_args_is_help=True)
app.add_typer(course_app, name="course")
app.add_typer(quarter_app, name="quarter")
app.add_typer(config_app, name="config")


def require_config() -> Config:
    try:
        return load_config()
    except ConfigError as exc:
        typer.echo(f"Error: {safe_terminal_text(str(exc))}", err=True)
        raise typer.Exit(1) from exc


def persist(config: Config) -> None:
    try:
        save_config(config)
    except ConfigError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc


def quarter_argument(value: str) -> str:
    try:
        return validate_quarter(value)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc


def course_argument(value: str) -> str:
    try:
        return normalize_course(value)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command()
def init(
    quarter: Annotated[str, typer.Option("--quarter", callback=quarter_argument)],
    destination: Annotated[Path, typer.Option("--destination")],
) -> None:
    """Save academic settings without moving files."""
    config = Config(quarter, destination)
    if config_path().exists():
        typer.confirm(
            "Configuration exists. Replace it and reset all quarters and courses?",
            abort=True,
        )
    persist(config)
    typer.echo("Configuration saved.")


@course_app.command("add")
def course_add(code: Annotated[str, typer.Argument(callback=course_argument)]) -> None:
    """Register a course."""
    config = require_config()
    if code in config.courses:
        typer.echo(f"{code} is already registered.")
        return
    config.courses.append(code)
    persist(config)
    typer.echo(f"Added {code}.")


@course_app.command("list")
def course_list() -> None:
    """List registered courses."""
    config = require_config()
    typer.echo(
        "\n".join(config.courses) if config.courses else "No courses registered."
    )


@course_app.command("remove")
def course_remove(
    code: Annotated[str, typer.Argument(callback=course_argument)],
) -> None:
    """Remove a registered course."""
    config = require_config()
    if code not in config.courses:
        typer.echo(f"{code} is not registered.")
        return
    config.courses.remove(code)
    persist(config)
    typer.echo(f"Removed {code}.")


@quarter_app.command("new")
def quarter_new(
    quarter: Annotated[str, typer.Argument(callback=quarter_argument)],
) -> None:
    """Create and activate a quarter with no registered courses."""
    config = require_config()
    if quarter in config.quarters:
        typer.echo(
            f"Error: {quarter} already exists. Use 'quarter set {quarter}'.", err=True
        )
        raise typer.Exit(1)
    config.quarters[quarter] = []
    config.active_quarter = quarter
    persist(config)
    typer.echo(f"Created and activated {quarter}.")


@quarter_app.command("list")
def quarter_list() -> None:
    """List quarters chronologically with course counts."""
    config = require_config()
    table = Table(title="Academic Quarters")
    table.add_column("Quarter")
    table.add_column("Courses", justify="right")
    table.add_column("Status")
    for quarter in sorted(config.quarters, key=quarter_sort_key):
        table.add_row(
            quarter,
            str(len(config.quarters[quarter])),
            "Active" if quarter == config.active_quarter else "",
        )
    Console().print(table)


@quarter_app.command("set")
def quarter_set(
    quarter: Annotated[str, typer.Argument(callback=quarter_argument)],
) -> None:
    """Switch to an existing quarter."""
    config = require_config()
    if quarter not in config.quarters:
        typer.echo(
            f"Error: {quarter} is not registered. Run 'course-organizer quarter new {quarter}'.",
            err=True,
        )
        raise typer.Exit(1)
    config.active_quarter = quarter
    persist(config)
    typer.echo(f"Active quarter set to {quarter}.")


@config_app.command("show")
def config_show() -> None:
    """Display saved academic settings."""
    config = require_config()
    table = Table(title="Course Organizer Configuration")
    table.add_column("Setting")
    table.add_column("Value", overflow="fold")
    table.add_row("Quarter", config.quarter)
    table.add_row("Destination", str(config.destination))
    table.add_row("Courses", ", ".join(config.courses) or "No courses registered")
    Console().print(table)


@app.command()
def classify(
    filename: Annotated[str, typer.Argument(help="Filename or path; need not exist.")],
    inspect_content: Annotated[
        bool,
        typer.Option("--inspect-content", help="Inspect up to three local PDF pages."),
    ] = False,
) -> None:
    """Classify a filename with optional local PDF inspection; never change files."""
    from course_organizer.file_classifier import classify_file

    detected = classify_file(
        filename, require_config().courses, inspect_content=inspect_content
    )
    result = detected.classification
    table = Table(title="Filename Classification")
    table.add_column("Field")
    table.add_column("Value", overflow="fold")
    for label, value in [
        ("Filename", result.original_filename),
        ("Course", result.course_code or "None"),
        ("Material type", result.material_type.value),
        (
            "Material number",
            str(result.material_number)
            if result.material_number is not None
            else "None",
        ),
        ("Extension", result.extension or "None"),
        ("Complete", "Yes" if result.complete else "No"),
        ("Detection source", detected.detection_source.value),
        ("Explanation", detected.explanation),
    ]:
        table.add_row(label, value)
    Console().print(table, markup=False)
    typer.echo("No files have been modified.")


@app.command()
def preview(
    filename: Annotated[str, typer.Argument(help="Filename or path; need not exist.")],
    inspect_content: Annotated[
        bool,
        typer.Option("--inspect-content", help="Inspect up to three local PDF pages."),
    ] = False,
) -> None:
    """Preview a standardized destination without modifying files."""
    from course_organizer.file_classifier import classify_file
    from course_organizer.naming import generate_destination

    config = require_config()
    detected = classify_file(filename, config.courses, inspect_content=inspect_content)
    classification = detected.classification
    result = generate_destination(classification, config)
    table = Table(title="Destination Preview")
    table.add_column("Field")
    table.add_column("Value", overflow="fold")
    for label, value in [
        ("Original filename", result.original_filename),
        ("Course", classification.course_code or "None"),
        ("Material type", classification.material_type.value),
        (
            "Material number",
            str(classification.material_number)
            if classification.material_number is not None
            else "None",
        ),
        ("Detection source", detected.detection_source.value),
        ("Detection explanation", detected.explanation),
        ("Standardized filename", result.standardized_filename or "Unavailable"),
        (
            "Relative destination",
            str(result.relative_destination) if result.generated else "Unavailable",
        ),
        (
            "Proposed destination",
            str(result.absolute_destination) if result.generated else "Unavailable",
        ),
        (
            "Explanation",
            result.explanation
            or "Destination proposed; collisions and revisions require later review.",
        ),
    ]:
        table.add_row(label, value)
    Console().print(table, markup=False)
    typer.echo("No files have been modified.")


@app.command()
def recommend(
    path: Annotated[Path, typer.Argument(help="Local document to analyze.")],
) -> None:
    """Show a read-only classification recommendation and supporting evidence."""
    from course_organizer.recommendation import recommend_file
    from course_organizer.recommendation_review import show_recommendation

    result = recommend_file(path.expanduser().absolute(), require_config())
    show_recommendation(result, Console())
    typer.echo("Recommendation only. No files have been modified.")


def _print_pairs(
    console: Console, report: PairingReport, *, projected: bool = False
) -> None:
    table = Table(title=f"Lecture pairs · {report.quarter}")
    table.add_column("Course", overflow="fold")
    table.add_column("Lecture", justify="right")
    table.add_column("Slides", overflow="fold")
    table.add_column("Transcript", overflow="fold")
    table.add_column("Pairing status", min_width=20)
    existing_counts: Counter[PairingStatus] = Counter()
    projected_counts: Counter[PairingStatus] = Counter()
    newly_complete = 0
    for lecture in report.lectures:
        existing = lecture.existing_status
        status = existing.value if existing is not None else "No existing materials"
        if existing is not None:
            existing_counts[existing] += 1
        if projected:
            projection = lecture.projected_status
            projected_counts[projection] += 1
            status = f"Existing · {status}\nProjected · {projection.value}"
            if (
                projection is PairingStatus.PAIRED
                and existing is not PairingStatus.PAIRED
            ):
                newly_complete += 1
        table.add_row(
            lecture.key.course,
            f"{lecture.key.number} · Part {lecture.key.part}"
            if lecture.key.part
            else str(lecture.key.number),
            Text(_pair_paths(lecture.existing_slides, lecture.proposed_slides)),
            Text(
                _pair_paths(lecture.existing_transcripts, lecture.proposed_transcripts)
            ),
            Text(status),
        )
    if report.lectures:
        console.print(table)
    else:
        console.print("No relevant lecture materials found.")
    for issue in report.issues:
        console.print(Text(safe_terminal_text(f"{issue.path}: {issue.explanation}")))
    for lecture in report.lectures:
        for issue in (*lecture.issues, *lecture.projection_issues):
            if issue not in report.issues:
                console.print(
                    Text(safe_terminal_text(f"{issue.path}: {issue.explanation}"))
                )

    def totals(counts: Counter[PairingStatus]) -> str:
        incomplete = (
            counts[PairingStatus.MISSING_SLIDES]
            + counts[PairingStatus.MISSING_TRANSCRIPT]
        )
        conflicts = counts[PairingStatus.REVIEW] + len(report.issues)
        return (
            f"Complete pairs: {counts[PairingStatus.PAIRED]} | "
            f"Incomplete pairs: {incomplete} | Conflicts or errors: {conflicts}"
        )

    console.print(f"Lectures discovered: {len(report.lectures)}")
    console.print(f"Existing · {totals(existing_counts)}")
    if projected:
        console.print(f"Projected · {totals(projected_counts)}")
        console.print(f"Pairs that would become complete: {newly_complete}")


def _pair_paths(existing: tuple[Path, ...], proposed: tuple[Path, ...]) -> str:
    return (
        "\n".join(
            [f"Existing · {safe_terminal_text(path.name)}" for path in existing]
            + [f"Proposed · {safe_terminal_text(path.name)}" for path in proposed]
        )
        or "—"
    )


@app.command()
def lectures(
    quarter: Annotated[
        str | None, typer.Option("--quarter", help="Registered quarter.")
    ] = None,
    course: Annotated[
        str | None, typer.Option("--course", help="Registered course.")
    ] = None,
) -> None:
    """Report existing lecture slide and transcript pairs."""
    config = require_config()
    try:
        report = inventory_lectures(config, quarter=quarter, course=course)
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    _print_pairs(Console(), report)


@app.command()
def scan(
    directory: Annotated[Path, typer.Argument(help="Source directory to scan.")],
    recursive: Annotated[
        bool, typer.Option("--recursive", help="Include nested directories.")
    ] = False,
    inspect_content: Annotated[
        bool,
        typer.Option("--inspect-content", help="Inspect up to three local PDF pages."),
    ] = False,
    check_duplicates: Annotated[
        bool,
        typer.Option("--check-duplicates", help="Compare file contents using SHA-256."),
    ] = False,
    version_materials: Annotated[
        bool,
        typer.Option(
            "--version-materials",
            help="Preserve distinct versions of numbered academic materials.",
        ),
    ] = False,
    version_homework: Annotated[
        bool,
        typer.Option(
            "--version-homework",
            help="Allocate distinct homework versions and automatically check homework duplicates.",
        ),
    ] = False,
    interactive: Annotated[
        bool,
        typer.Option(
            "--interactive",
            help="Review incomplete classifications, or review smart recommendations with --smart.",
        ),
    ] = False,
    smart: Annotated[
        bool,
        typer.Option(
            "--smart",
            help="Enable local content recommendations, PDF inspection, SHA-256 duplicate checks, and academic material versions.",
        ),
    ] = False,
    show_pairs: Annotated[
        bool,
        typer.Option("--show-pairs", help="Show existing and projected lecture pairs."),
    ] = False,
) -> None:
    """Preview organization. Smart recommendations are advisory unless --interactive is set."""
    from course_organizer.file_classifier import DetectionSource
    from course_organizer.manual import ReviewStopped
    from course_organizer.scanner import ScanError, scan_directory

    config = require_config()
    console = Console()
    try:
        result = scan_directory(
            directory,
            config,
            recursive=recursive,
            inspect_content=inspect_content,
            check_duplicates=check_duplicates and not (interactive or smart),
            version_homework=version_homework and not (interactive or smart),
            version_materials=version_materials and not (interactive or smart),
            snapshot_versions=smart,
        )
        if smart:
            from course_organizer.smart import smart_scan

            result = smart_scan(
                result,
                config,
                console=console,
                review=interactive,
                interactive=_approval_terminal(),
                read=input,
            )
    except ReviewStopped:
        typer.echo("Scan review cancelled. No files have been modified.")
        return
    except ScanError as exc:
        typer.echo(f"Error: {safe_terminal_text(str(exc)) if smart else exc}", err=True)
        raise typer.Exit(1) from exc

    if interactive and not smart:
        from course_organizer.manual import review_scan

        result = review_scan(
            result,
            config,
            read=input,
            write=typer.echo,
            check_duplicates=check_duplicates,
            version_homework=version_homework,
            version_materials=version_materials,
        )

    table = Table(title=f"Organization Preview · {config.active_quarter}")
    for heading in (
        "Source",
        "Course",
        "Material",
        "Detected by",
        "Destination",
        "Status",
    ):
        table.add_column(heading, overflow="fold")
    version_matches: list[tuple[str, str]] = []
    for entry in result.entries:
        classification = entry.classification
        material = ""
        if classification is not None:
            material = classification.material_type.value
            if classification.material_number is not None:
                material += f" #{classification.material_number}"
            if classification.lecture_part is not None:
                material += f" · Part {classification.lecture_part}"
        status_lines = [entry.status.value]
        if entry.explanation != "Classification complete.":
            status_lines.append(entry.explanation)
        evidence = entry.duplicate_evidence
        if entry.version_decision is not None:
            for detail in _duplicate_details(
                entry.version_decision.duplicate_evidence,
                result.source_directory,
                entry.explanation,
            ):
                relative = entry.source_path.relative_to(result.source_directory)
                version_matches.append((relative.as_posix(), detail))
            evidence = tuple(
                item
                for item in evidence
                if item not in entry.version_decision.duplicate_evidence
            )
        status_lines.extend(
            _duplicate_details(evidence, result.source_directory, entry.explanation)
        )
        detection = entry.detection_source.value if entry.detection_source else ""
        if entry.manual_fields:
            if entry.detection_source is DetectionSource.RECOMMENDATION:
                detection += " · Corrected " + ", ".join(entry.manual_fields)
            elif entry.detection_source is not DetectionSource.MANUAL:
                detection = f"{detection} + Manual" if detection else "Manual"
        destination = (
            entry.relative_destination.as_posix() if entry.relative_destination else ""
        )
        if smart and entry.provisional_destination is not None:
            destination = f"Proposed (approval pending)\n{entry.provisional_destination.as_posix()}"
        values = (
            entry.source_path.relative_to(result.source_directory).as_posix(),
            (classification.course_code or "") if classification else "",
            material,
            detection,
            destination,
        )
        table.add_row(
            *(Text(safe_terminal_text(value) if smart else value) for value in values),
            Text(
                "\n".join(
                    map(safe_terminal_text, status_lines) if smart else status_lines
                )
            ),
        )
    console.print(table)
    for filename, detail in version_matches:
        typer.echo(f"{filename!r} · {safe_terminal_text(detail) if smart else detail}")
    console.print(
        Text(f"Destination root: {safe_terminal_text(str(config.destination))}")
    )
    typer.echo(f"Files examined: {result.summary.files_examined}")
    typer.echo(
        " | ".join(
            f"{status.value}: {count}"
            for status, count in result.summary.counts.items()
        )
    )
    if show_pairs:
        _print_pairs(console, project_lectures(config, result.entries), projected=True)
    typer.echo("No files have been modified.")


def _duplicate_details(
    evidence: tuple[DuplicateEvidence, ...], source_directory: Path, explanation: str
) -> list[str]:
    details = []
    for item in evidence:
        paths = [
            repr(
                str(
                    path.relative_to(source_directory)
                    if item.kind is MatchKind.SOURCE
                    else path
                )
            )
            for path in item.matching_paths
        ]
        label = "Matching file" if item.explanation == explanation else item.explanation
        details.append(" ".join((label, *paths, *item.verification_errors)))
    return details


def _approval_terminal() -> bool:
    return sys.stdin.isatty()


@app.command()
def organize(
    directory: Annotated[Path, typer.Argument(help="Source directory to organize.")],
    recursive: Annotated[
        bool, typer.Option("--recursive", help="Include nested directories.")
    ] = False,
    inspect_content: Annotated[
        bool,
        typer.Option("--inspect-content", help="Inspect up to three local PDF pages."),
    ] = False,
    check_duplicates: Annotated[
        bool,
        typer.Option("--check-duplicates", help="Compare file contents using SHA-256."),
    ] = False,
    version_materials: Annotated[
        bool,
        typer.Option(
            "--version-materials",
            help="Preserve distinct versions of numbered academic materials.",
        ),
    ] = False,
    version_homework: Annotated[
        bool,
        typer.Option(
            "--version-homework",
            help="Allocate distinct homework versions and automatically check homework duplicates.",
        ),
    ] = False,
    interactive: Annotated[
        bool,
        typer.Option(
            "--interactive",
            help="Review incomplete classifications, or review smart recommendations with --smart.",
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Show the plan without confirmation or writes."),
    ] = False,
    smart: Annotated[
        bool,
        typer.Option(
            "--smart",
            help="Enable local content recommendations, PDF inspection, SHA-256 duplicate checks, and academic material versions.",
        ),
    ] = False,
    show_pairs: Annotated[
        bool,
        typer.Option("--show-pairs", help="Show existing and projected lecture pairs."),
    ] = False,
) -> None:
    """Preview a plan and move eligible files only after terminal approval.

    Smart recommendations are reviewed on a terminal, including during --dry-run.
    """
    from course_organizer.manual import ReviewStopped, review_scan
    from course_organizer.organizer import OperationStatus, build_plan, execute_plan
    from course_organizer.scanner import ScanError, ScanStatus, scan_directory

    config = require_config()
    console = Console()
    try:
        result = scan_directory(
            directory,
            config,
            recursive=recursive,
            inspect_content=inspect_content,
            check_duplicates=check_duplicates and not (interactive or smart),
            version_homework=version_homework and not (interactive or smart),
            version_materials=version_materials and not (interactive or smart),
            snapshot_versions=smart,
        )
        if smart:
            from course_organizer.smart import smart_scan

            result = smart_scan(
                result,
                config,
                console=console,
                review=True,
                interactive=_approval_terminal(),
                read=input,
            )
        elif interactive:
            result = review_scan(
                result,
                config,
                read=input,
                write=typer.echo,
                cancel_on_stop=True,
                check_duplicates=check_duplicates,
                version_homework=version_homework,
                version_materials=version_materials,
            )
        plan = build_plan(result, config)
        typer.echo(f"Organization plan · {plan.settings.quarter}")
        typer.echo(f"Source directory: {str(plan.source_directory)!r}")
        typer.echo(f"Destination root: {str(plan.settings.destination)!r}")
        ready = 0
        for entry in plan.entries:
            target = (
                f" -> {str(entry.absolute_destination)!r}"
                if entry.absolute_destination is not None
                else ""
            )
            if entry.status is ScanStatus.READY:
                ready += 1
                label = entry.status.value
            else:
                label = f"Excluded ({entry.status.value})"
            if entry.approved_content_digest is not None:
                label += " · Accepted recommendation"
                if entry.manual_fields:
                    label += " · Corrected " + ", ".join(entry.manual_fields)
            explanation = (
                safe_terminal_text(entry.explanation) if smart else entry.explanation
            )
            typer.echo(f"{label}: {str(entry.source_path)!r}{target} · {explanation}")
            for detail in _duplicate_details(
                entry.duplicate_evidence, plan.source_directory, entry.explanation
            ):
                typer.echo(f"  {safe_terminal_text(detail) if smart else detail}")
        if check_duplicates or version_homework or version_materials or smart:
            typer.echo(f"Duplicate: {result.summary.counts[ScanStatus.DUPLICATE]}")
        if show_pairs:
            _print_pairs(
                Console(), project_lectures(config, plan.entries), projected=True
            )
        if not ready:
            typer.echo("Nothing can be moved. No Ready files.")
            if not dry_run or not smart:
                return
        if dry_run:
            typer.echo(
                f"Dry run. {ready} Ready, {len(plan.entries) - ready} excluded. No files modified."
            )
            return
        if not _approval_terminal():
            typer.echo(
                "Organization cancelled. Approval requires a terminal.", err=True
            )
            raise typer.Exit(1)
        prompt = f"Move these {ready} Ready files?"
        approved = (
            input(f"{prompt} [y/N] ").strip().lower() in {"y", "yes"}
            if smart
            else typer.confirm(prompt, default=False)
        )
        if not approved:
            typer.echo("Organization cancelled. No files modified.")
            return
    except (ReviewStopped, EOFError, KeyboardInterrupt, typer.Abort):
        typer.echo("Organization cancelled. No files modified.")
        return
    except ScanError as exc:
        typer.echo(f"Error: {safe_terminal_text(str(exc)) if smart else exc}", err=True)
        raise typer.Exit(1) from exc

    with _interrupt_checkpoint() as cancelled:
        batch = execute_plan(plan, cancelled=cancelled)
    for operation in batch.operations:
        if operation.entry.status is ScanStatus.READY:
            explanation = (
                safe_terminal_text(operation.explanation)
                if smart
                else operation.explanation
            )
            typer.echo(
                f"{operation.status.value.capitalize()}: "
                f"{str(operation.entry.source_path)!r} · {explanation}"
            )
    counts = batch.counts()
    typer.echo(
        f"Moved: {counts[OperationStatus.MOVED]} | "
        f"Unchanged: {counts[OperationStatus.UNCHANGED]} | "
        f"Failed: {counts[OperationStatus.FAILED]} | "
        f"Uncertain: {counts[OperationStatus.UNCERTAIN]}"
    )
    if batch.stopped:
        typer.echo(
            f"Batch stopped: {safe_terminal_text(batch.stopped) if smart else batch.stopped}",
            err=True,
        )
    if (
        batch.stopped
        or counts[OperationStatus.FAILED]
        or counts[OperationStatus.UNCERTAIN]
    ):
        raise typer.Exit(1)


@contextmanager
def _interrupt_checkpoint() -> Iterator[Callable[[], bool]]:
    interrupted = False

    def request_stop(*_: object) -> None:
        nonlocal interrupted
        interrupted = True

    if current_thread() is not main_thread():
        yield lambda: False
        return
    # Keep confirmed outcomes available if SIGINT arrives during a journal write.
    previous_handler = signal.signal(signal.SIGINT, request_stop)
    try:
        yield lambda: interrupted
    finally:
        signal.signal(signal.SIGINT, previous_handler)


@app.command()
def history(
    batch: Annotated[
        str | None, typer.Option("--batch", help="Batch ID or unique prefix.")
    ] = None,
) -> None:
    """Inspect organization batches and their journal-reported undo status."""
    from course_organizer.history import (
        history_batches,
        history_path,
        read_history,
        select_batch,
    )
    from course_organizer.undo import journal_exclusion

    try:
        snapshot = read_history(history_path())
        batches = history_batches(snapshot.moves)
        if batch is not None:
            batches = (select_batch(batches, batch),)
    except OSError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    if not batches:
        typer.echo("No organization history.")
        return
    typer.echo(
        "Journal-reported eligibility only. File availability and contents have not been verified."
    )
    settings = Path(os.path.abspath(config_path()))
    for item in reversed(batches):
        first = item.first
        outcomes = Counter(move.status for move in item.moves)
        undos = Counter(move.undo_status for move in item.moves)
        reasons = tuple(
            journal_exclusion(move, item, snapshot, settings) for move in item.moves
        )
        typer.echo(
            f"Batch {item.batch_id} | {first.timestamp} | {first.quarter}\n"
            f"  Source directory: {str(first.source_directory)!r}\n"
            f"  Academic root: {str(first.destination_root)!r}\n"
            f"  Moved: {outcomes['moved']} | Failed: {outcomes['failed']} | "
            f"Uncertain: {outcomes['uncertain']} | Pending: {outcomes['pending']} | "
            f"Restored: {undos['restored']} | Potentially eligible: {reasons.count(None)}\n"
            f"  Undo attempts with latest status — Failed: {undos['failed']} | "
            f"Uncertain: {undos['uncertain']} | Pending: {undos['pending']}"
        )
        if batch is not None:
            for move, reason in zip(item.moves, reasons, strict=True):
                typer.echo(
                    f"  {str(move.source)!r} -> {str(move.destination)!r}\n"
                    f"    Operation {move.operation_id}: {move.status} | Undo: {move.undo_status}\n"
                    f"    {reason or 'Potentially eligible for undo.'}"
                )
                if move.explanation:
                    typer.echo(f"    Organization outcome: {move.explanation!r}")
                if move.undo_explanation:
                    typer.echo(f"    Undo outcome: {move.undo_explanation!r}")


@app.command()
def undo(
    batch: Annotated[
        str | None, typer.Option("--batch", help="Batch ID or unique prefix.")
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Show the plan without confirmation or writes."),
    ] = False,
) -> None:
    """Restore confirmed moves to their exact original paths."""
    from course_organizer.undo import UndoStatus, build_undo_plan, execute_undo

    try:
        plan = build_undo_plan(batch)
        if plan is None:
            typer.echo("No operations are available for undo.")
            return
        typer.echo(f"Undo plan for organization batch {plan.batch.batch_id}")
        for entry in plan.entries:
            move = entry.move
            typer.echo(
                f"{entry.status.value.capitalize()}: "
                f"{str(move.destination)!r} -> {str(move.source)!r} · {entry.explanation}"
            )
        ready = sum(entry.status is UndoStatus.READY for entry in plan.entries)
        excluded = len(plan.entries) - ready
        typer.echo(f"{ready} Ready | {excluded} excluded")
        if dry_run:
            typer.echo("Dry run. No files modified.")
            return
        if not ready:
            typer.echo("No operations are available for undo in this batch.")
            return
        if excluded:
            typer.echo("Partial undo. Approval applies only to the Ready files.")
        if not _approval_terminal():
            typer.echo("Undo cancelled. Approval requires a terminal.", err=True)
            raise typer.Exit(1)
        if not typer.confirm(f"Restore these {ready} Ready files?", default=False):
            typer.echo("Undo cancelled. No files modified.")
            return
    except (EOFError, KeyboardInterrupt, typer.Abort):
        typer.echo("Undo cancelled. No files modified.")
        return
    except OSError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc

    with _interrupt_checkpoint() as cancelled:
        result = execute_undo(plan, cancelled=cancelled)
    for entry in result.operations:
        typer.echo(
            f"{entry.status.value.capitalize()}: {str(entry.move.source)!r} · {entry.explanation}"
        )
    counts = Counter(entry.status for entry in result.operations)
    typer.echo(
        f"Restored: {counts[UndoStatus.RESTORED]} | Failed: {counts[UndoStatus.FAILED]} | "
        f"Uncertain: {counts[UndoStatus.UNCERTAIN]} | Unattempted: {ready - len(result.operations)}"
    )
    if result.stopped:
        typer.echo(f"Batch stopped: {result.stopped}", err=True)
    if result.stopped or counts[UndoStatus.FAILED] or counts[UndoStatus.UNCERTAIN]:
        raise typer.Exit(1)
