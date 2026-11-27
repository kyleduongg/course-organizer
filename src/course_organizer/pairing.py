"""Read-only lecture inventory and organization projections."""

import os
import re
import stat
from collections import defaultdict
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

from course_organizer.classifier import ACADEMIC_EXTENSIONS, MaterialType
from course_organizer.config import (
    Config,
    ConfigError,
    normalize_course,
    validate_quarter,
)
from course_organizer.filesystem import directory_fd, open_regular_candidate
from course_organizer.naming import (
    LECTURE_PREFIX,
    LECTURE_ROLE_STEMS,
    LECTURES_DIRECTORY,
    generate_destination,
    lecture_directory_name,
)
from course_organizer.scanner import (
    ScanEntry,
    ScanError,
    ScanStatus,
    _children,
    _is_link,
    _source_directory,
)
from course_organizer.versioning import VersionStatus, material_family


class PairingStatus(str, Enum):
    PAIRED = "Paired"
    MISSING_SLIDES = "Missing slides"
    MISSING_TRANSCRIPT = "Missing transcript"
    REVIEW = "Review required"


@dataclass(frozen=True, order=True)
class LectureKey:
    quarter: str
    course: str
    number: int
    part: int = 0


@dataclass(frozen=True)
class InventoryIssue:
    path: Path
    explanation: str
    course: str | None = None


@dataclass(frozen=True)
class LecturePair:
    key: LectureKey
    existing_slides: tuple[Path, ...] = ()
    existing_transcripts: tuple[Path, ...] = ()
    proposed_slides: tuple[Path, ...] = ()
    proposed_transcripts: tuple[Path, ...] = ()
    issues: tuple[InventoryIssue, ...] = ()
    excluded: tuple[ScanEntry, ...] = ()
    projection_issues: tuple[InventoryIssue, ...] = ()

    @staticmethod
    def _status(slides: int, transcripts: int, review: bool) -> PairingStatus:
        if review or slides > 1 or transcripts > 1 or slides == transcripts == 0:
            return PairingStatus.REVIEW
        if not slides:
            return PairingStatus.MISSING_SLIDES
        if not transcripts:
            return PairingStatus.MISSING_TRANSCRIPT
        return PairingStatus.PAIRED

    @property
    def existing_status(self) -> PairingStatus | None:
        if self.existing_slides or self.existing_transcripts or self.issues:
            return self._status(
                len({path.suffix.casefold() for path in self.existing_slides}),
                len({path.suffix.casefold() for path in self.existing_transcripts}),
                bool(self.issues),
            )
        return None

    @property
    def projected_status(self) -> PairingStatus:
        return self._status(
            len(
                {
                    path.suffix.casefold()
                    for path in (*self.existing_slides, *self.proposed_slides)
                }
            ),
            len(
                {
                    path.suffix.casefold()
                    for path in (*self.existing_transcripts, *self.proposed_transcripts)
                }
            ),
            bool(self.issues or self.projection_issues)
            or any(entry.status is not ScanStatus.DUPLICATE for entry in self.excluded),
        )


@dataclass(frozen=True)
class PairingReport:
    quarter: str
    lectures: tuple[LecturePair, ...]
    issues: tuple[InventoryIssue, ...] = ()


def _directory_issue(path: Path, reason: str) -> OSError:
    return OSError(f"{reason}: {path}")


def _visible(info: os.stat_result) -> bool:
    return not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN


def _checked_children(path: Path) -> list[Path]:
    info = path.lstat()
    if _is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise _directory_issue(path, "Unsafe lecture inventory directory")
    if not _visible(info):
        return []
    return sorted(child for child in _children(path) if not child.name.startswith("."))


def _canonical_directory(children: list[Path], name: str) -> Path | None:
    matches = [child for child in children if child.name.casefold() == name.casefold()]
    if len(matches) > 1:
        raise _directory_issue(
            matches[0].with_name(name), "Case-insensitive directory ambiguity"
        )
    if matches and matches[0].name != name:
        raise _directory_issue(matches[0], "Nonstandard directory casing")
    return matches[0] if matches else None


def _check_file(path: Path, info: os.stat_result) -> None:
    if _is_link(info) or not stat.S_ISREG(info.st_mode):
        raise OSError("Expected a regular file without symbolic links.")
    if path.suffix.lower() not in ACADEMIC_EXTENSIONS:
        raise OSError("Unsupported academic file extension.")
    if hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd:
        with directory_fd(path.parent) as parent:
            descriptor = open_regular_candidate(parent, path.name)
            try:
                if not os.path.samestat(info, os.fstat(descriptor)):
                    raise OSError("File changed during verification.")
            finally:
                os.close(descriptor)
    elif not os.access(path, os.R_OK):
        raise OSError("File is not readable.")


def _inventory_lecture(key: LectureKey, folders: list[Path]) -> tuple[LecturePair, ...]:
    canonical = lecture_directory_name(key.number)
    folder = folders[0]
    issues: list[InventoryIssue] = []
    if len(folders) > 1:
        issues.extend(
            InventoryIssue(path, "Case-insensitive lecture directory ambiguity.")
            for path in folders
        )
    elif folder.name != canonical:
        issues.append(InventoryIssue(folder, "Nonstandard lecture directory casing."))
    if issues:
        return (LecturePair(key, issues=tuple(issues)),)

    roles: dict[int, dict[str, list[Path]]] = defaultdict(lambda: defaultdict(list))
    part_issues: dict[int, list[InventoryIssue]] = defaultdict(list)
    try:
        children = _checked_children(folder)
    except (OSError, ScanError) as exc:
        return (LecturePair(key, issues=(InventoryIssue(folder, str(exc)),)),)
    for path in children:
        match = re.fullmatch(
            r"(slides|transcript)(?:_part(0[1-9]|[1-9][0-9]{1,2}))?(?:_v([2-9]|[1-9][0-9]+))?",
            path.stem.casefold(),
        )
        if match is None:
            continue
        role, part_text, _ = match.groups()
        part = int(part_text or 0)
        try:
            info = path.lstat()
            if not _visible(info):
                continue
            _check_file(path, info)
        except OSError as exc:
            part_issues[part].append(InventoryIssue(path, str(exc)))
            continue
        roles[part][role].append(path)
    pairs = []
    for part in sorted(roles.keys() | part_issues.keys()):
        slides = roles[part]["slides"]
        transcripts = roles[part]["transcript"]
        for paths, role in ((slides, "slide"), (transcripts, "transcript")):
            if len({path.suffix.casefold() for path in paths}) > 1 or len(
                {path.name.casefold() for path in paths}
            ) < len(paths):
                part_issues[part].append(
                    InventoryIssue(folder, f"Multiple {role} candidates.")
                )
        pairs.append(
            LecturePair(
                replace(key, part=part),
                tuple(slides),
                tuple(transcripts),
                issues=tuple(part_issues[part]),
            )
        )
    return tuple(pairs)


def inventory_lectures(
    config: Config, *, quarter: str | None = None, course: str | None = None
) -> PairingReport:
    """Inventory only the selected quarter and its registered lecture directories."""
    quarter = config.quarter if quarter is None else validate_quarter(quarter)
    if quarter not in config.quarters:
        raise ConfigError(f"{quarter} is not registered.")
    courses = config.quarters[quarter]
    if course is not None:
        course = normalize_course(course)
        if course not in courses:
            raise ConfigError(f"{course} is not registered for {quarter}.")
        courses = [course]
    if not courses:
        return PairingReport(quarter, ())

    root = config.configured_destination
    try:
        _source_directory(root)
        quarter_path = _canonical_directory(_checked_children(root), quarter)
        if quarter_path is None:
            return PairingReport(quarter, ())
        quarter_children = _checked_children(quarter_path)
    except FileNotFoundError:
        return PairingReport(quarter, ())
    except (OSError, ScanError) as exc:
        return PairingReport(quarter, (), (InventoryIssue(root / quarter, str(exc)),))

    lectures: list[LecturePair] = []
    issues: list[InventoryIssue] = []
    for code in sorted(courses):
        try:
            course_path = _canonical_directory(quarter_children, code)
            if course_path is None:
                continue
            lectures_path = _canonical_directory(
                _checked_children(course_path), LECTURES_DIRECTORY
            )
            if lectures_path is None:
                continue
            children = _checked_children(lectures_path)
        except (OSError, ScanError) as exc:
            issues.append(InventoryIssue(quarter_path / code, str(exc), code))
            continue
        folders: dict[int, list[Path]] = defaultdict(list)
        for child in children:
            match = re.fullmatch(
                rf"{LECTURE_PREFIX}([0-9]+)", child.name, re.IGNORECASE
            )
            if (
                match
                and (number := int(match[1])) > 0
                and (child.name.casefold() == lecture_directory_name(number).casefold())
            ):
                folders[number].append(child)
        for number, matches in sorted(folders.items()):
            lectures.extend(
                _inventory_lecture(LectureKey(quarter, code, number), matches)
            )
    return PairingReport(quarter, tuple(lectures), tuple(issues))


def project_lectures(config: Config, entries: tuple[ScanEntry, ...]) -> PairingReport:
    """Overlay the active quarter's final reviewed scan or plan onto its inventory."""
    report = inventory_lectures(config)
    lectures = {lecture.key: lecture for lecture in report.lectures}
    for entry in entries:
        result = entry.classification
        if (
            result is None
            or result.material_type not in LECTURE_ROLE_STEMS
            or result.course_code not in config.courses
            or result.material_number is None
            or result.material_number <= 0
            or (
                entry.relative_destination is not None
                and entry.relative_destination.parts[:1] != (report.quarter,)
            )
        ):
            continue
        assert result.course_code is not None
        key = LectureKey(
            report.quarter,
            result.course_code,
            result.material_number,
            result.lecture_part or 0,
        )
        lecture = lectures.get(key)
        if lecture is None:
            scope_issues = tuple(
                issue for issue in report.issues if issue.course in (None, key.course)
            )
            lecture = LecturePair(key, projection_issues=scope_issues)
        if entry.status is not ScanStatus.READY:
            lecture = replace(lecture, excluded=(*lecture.excluded, entry))
        else:
            expected = generate_destination(result, config, resolve_symlinks=False)
            target = entry.absolute_destination
            approved = expected.absolute_destination
            decision = entry.version_decision
            if decision is not None:
                family = material_family(result, config, expected)
                approved = (
                    family.destination_for(decision.version)
                    if family is not None
                    and family == decision.family
                    and decision.status is VersionStatus.ALLOCATED
                    and decision.version is not None
                    and decision.source.path == entry.source_path
                    and decision.source.identity == entry.source_identity
                    and decision.destination == target
                    else None
                )
            if (
                target is None
                or target != approved
                or entry.relative_destination != target.relative_to(config.destination)
            ):
                issue = InventoryIssue(
                    entry.source_path, "Cannot verify the proposed lecture destination."
                )
                lecture = replace(
                    lecture, projection_issues=(*lecture.projection_issues, issue)
                )
            elif result.material_type is MaterialType.LECTURE:
                lecture = replace(
                    lecture, proposed_slides=(*lecture.proposed_slides, target)
                )
            else:
                lecture = replace(
                    lecture,
                    proposed_transcripts=(*lecture.proposed_transcripts, target),
                )
        lectures[key] = lecture
    return replace(report, lectures=tuple(lectures[key] for key in sorted(lectures)))
