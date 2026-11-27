"""Read-only allocation of verified, distinct academic material versions."""

import os
import re
import stat
from collections import defaultdict
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from course_organizer.classifier import (
    NUMBER_REQUIRED_TYPES,
    ClassificationResult,
    MaterialType,
)
from course_organizer.config import Config
from course_organizer.duplicates import DuplicateEvidence, MatchKind
from course_organizer.filesystem import FileIdentity, directory_fd, directory_identity
from course_organizer.hashing import hash_file, regular_identity
from course_organizer.naming import NamingResult

HOMEWORK_TYPES = frozenset({MaterialType.HOMEWORK, MaterialType.HOMEWORK_SOLUTIONS})


@dataclass(frozen=True)
class MaterialFamily:
    quarter: str
    course: str
    number: int
    material_type: MaterialType
    extension: str
    original_destination: Path

    @property
    def label(self) -> str:
        return "homework" if self.material_type in HOMEWORK_TYPES else "material"

    def destination_for(self, version: int) -> Path:
        original = self.original_destination
        if version == 1:
            return original
        return original.with_name(f"{original.stem}_v{version}{self.extension}")


def material_family(
    classification: ClassificationResult, config: Config, proposal: NamingResult
) -> MaterialFamily | None:
    kind = classification.material_type
    if (
        kind not in NUMBER_REQUIRED_TYPES
        or classification.course_code is None
        or classification.material_number is None
        or proposal.absolute_destination is None
    ):
        return None
    return MaterialFamily(
        config.active_quarter,
        classification.course_code,
        classification.material_number,
        kind,
        classification.extension,
        proposal.absolute_destination,
    )


@dataclass(frozen=True)
class ExistingVersion:
    number: int
    path: Path
    identity: FileIdentity
    sha256: str


@dataclass(frozen=True)
class VersionInventory:
    directory_identity: tuple[int, int] | None = None
    versions: tuple[ExistingVersion, ...] = ()


class VersionStatus(Enum):
    ALLOCATED = "allocated"
    DUPLICATE = "duplicate"
    CONFLICT = "conflict"
    ERROR = "error"


@dataclass(frozen=True)
class VersionSource:
    path: Path
    identity: FileIdentity
    original_occupied: bool
    scanned_inventory: VersionInventory | None = None


@dataclass(frozen=True)
class VersionDecision:
    family: MaterialFamily
    source: VersionSource
    status: VersionStatus
    explanation: str
    inventory: VersionInventory
    sha256: str | None = None
    version: int | None = None
    destination: Path | None = None
    duplicate_evidence: tuple[DuplicateEvidence, ...] = ()
    verification_errors: tuple[str, ...] = ()


@contextmanager
def _inventory_directory(
    family: MaterialFamily, config: Config
) -> Iterator[int | None]:
    directory = family.original_destination.parent
    if (
        not directory.is_absolute()
        or ".." in directory.parts
        or not directory.is_relative_to(config.destination)
        or config.configured_destination != config.destination
    ):
        raise OSError(f"Unsafe configured {family.label} directory.")
    if not (
        all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK"))
        and {os.open, os.stat} <= os.supports_dir_fd
        and os.listdir in os.supports_fd
        and os.stat in os.supports_follow_symlinks
    ):
        raise OSError(
            f"Safe {family.label} version verification is unavailable on this platform."
        )
    with directory_fd(Path(directory.anchor)) as anchor:
        parent = anchor
        try:
            for part in directory.parts[1:]:
                matches = {
                    name
                    for name in os.listdir(parent)
                    if name.casefold() == part.casefold()
                }
                if not matches:
                    yield None
                    return
                if matches != {part}:
                    raise OSError(f"Case-insensitive homework parent conflict: {part}")
                child = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
                )
                if parent != anchor:
                    os.close(parent)
                parent = child
            yield parent
        finally:
            if parent != anchor:
                os.close(parent)


def _version_identities(
    family: MaterialFamily, parent: int
) -> dict[int, tuple[Path, FileIdentity]]:
    original = family.original_destination
    pattern = re.compile(
        rf"{re.escape(original.stem)}(?:_v([1-9][0-9]*))?{re.escape(family.extension)}",
    )
    before = FileIdentity.from_stat(os.fstat(parent))
    versions = {}
    for name in sorted(os.listdir(parent)):
        match = pattern.fullmatch(name.casefold())
        if match is None or match[1] == "1":
            continue
        number = int(match[1]) if match[1] else 1
        path = original.with_name(name)
        if number in versions:
            raise OSError(f"Case-insensitive {family.label} version conflict: {path}")
        identity = FileIdentity.from_stat(
            os.stat(name, dir_fd=parent, follow_symlinks=False)
        )
        if not stat.S_ISREG(identity.mode):
            raise OSError(f"Unsafe {family.label} version occupant: {path}")
        versions[number] = (path, identity)
    if FileIdentity.from_stat(os.fstat(parent)) != before:
        raise OSError(
            f"{family.label.capitalize()} directory changed while checking its entries."
        )
    return versions


def verify_inventory(
    family: MaterialFamily,
    config: Config,
    inventory: VersionInventory,
    *,
    parent: int | None = None,
) -> None:
    """Recheck the names and identities that support an allocation."""
    expected = {item.number: (item.path, item.identity) for item in inventory.versions}
    try:
        with _inventory_directory(family, config) as current:
            if current is None:
                if (
                    inventory.directory_identity is None
                    and parent is None
                    and not expected
                ):
                    return
            elif (
                (
                    parent is None
                    or directory_identity(current) == directory_identity(parent)
                )
                and (
                    inventory.directory_identity is None
                    or directory_identity(current) == inventory.directory_identity
                )
                and _version_identities(family, current) == expected
            ):
                return
    except OSError as exc:
        raise OSError(
            f"{family.label.capitalize()} version inventory could not be verified. Scan again. {exc}"
        ) from exc
    raise OSError(f"{family.label.capitalize()} version inventory changed. Scan again.")


def snapshot_inventory(
    family: MaterialFamily, config: Config, *, hash_contents: bool = False
) -> VersionInventory:
    with _inventory_directory(family, config) as parent:
        if parent is None:
            return VersionInventory()
        existing = _version_identities(family, parent)
        return VersionInventory(
            directory_identity(parent),
            tuple(
                ExistingVersion(
                    number,
                    path,
                    identity,
                    hash_file(path, identity) if hash_contents else "",
                )
                for number, (path, identity) in sorted(existing.items())
            ),
        )


def plan_family(
    family: MaterialFamily,
    sources: list[VersionSource],
    config: Config,
    source_root: Path,
    reserved: set[str],
    prior_errors: Mapping[Path, tuple[str, ...]],
) -> tuple[VersionDecision, ...]:
    """Plan in source-relative POSIX path order and reserve allocated destinations."""
    ordered = sorted(
        sources, key=lambda source: source.path.relative_to(source_root).as_posix()
    )
    inventory = VersionInventory()
    errors = [
        error for source in ordered for error in prior_errors.get(source.path, ())
    ]
    if not errors:
        try:
            for source in ordered:
                if source.scanned_inventory is not None:
                    verify_inventory(family, config, source.scanned_inventory)
            inventory = snapshot_inventory(family, config, hash_contents=True)
            for source in ordered:
                snapshot = source.scanned_inventory
                if snapshot is not None and (
                    snapshot.directory_identity != inventory.directory_identity
                    and snapshot.directory_identity is not None
                    or tuple((item.path, item.identity) for item in snapshot.versions)
                    != tuple((item.path, item.identity) for item in inventory.versions)
                ):
                    raise OSError(
                        "Version inventory changed since scanning. Scan again."
                    )
            if any(source.original_occupied for source in ordered) and not any(
                item.number == 1 for item in inventory.versions
            ):
                raise OSError(
                    f"The previously observed {family.label} version 1 disappeared."
                )
        except OSError as exc:
            errors.append(str(exc))

    digests: dict[str, list[VersionSource]] = defaultdict(list)
    if not errors:
        for source in ordered:
            try:
                digests[hash_file(source.path, source.identity)].append(source)
            except OSError as exc:
                errors.append(f"{source.path}: {exc}")
    if not errors:
        try:
            for source in ordered:
                if regular_identity(source.path) != source.identity:
                    raise OSError(f"Source changed during comparison: {source.path}")
            verify_inventory(family, config, inventory)
        except OSError as exc:
            errors.append(str(exc))
    if errors:
        return tuple(
            VersionDecision(
                family,
                source,
                VersionStatus.ERROR,
                f"Cannot verify {family.label} versions. Scan again. {' '.join(errors)}",
                inventory,
                verification_errors=tuple(errors),
            )
            for source in ordered
        )

    existing_digests: dict[str, list[Path]] = defaultdict(list)
    for item in inventory.versions:
        existing_digests[item.sha256].append(item.path)
    next_version = max((item.number for item in inventory.versions), default=0) + 1
    existing_numbers = ", ".join(str(item.number) for item in inventory.versions)
    decisions = []
    # Dict insertion order preserves the order of the first source for each digest.
    for digest, peers in digests.items():
        for source in peers:
            evidence = []
            for kind, paths, explanation in (
                (
                    MatchKind.DESTINATION,
                    tuple(existing_digests.get(digest, ())),
                    f"Identical content already present in an organized {family.label} version.",
                ),
                (
                    MatchKind.SOURCE,
                    tuple(peer.path for peer in peers if peer != source),
                    f"Identical incoming {family.label} content.",
                ),
            ):
                if paths:
                    evidence.append(
                        DuplicateEvidence(
                            source.path,
                            paths,
                            source.identity.size,
                            digest,
                            kind,
                            explanation,
                        )
                    )
            if evidence and (
                digest in existing_digests
                or source != peers[0]
                or family.material_type in HOMEWORK_TYPES
            ):
                decisions.append(
                    VersionDecision(
                        family,
                        source,
                        VersionStatus.DUPLICATE,
                        evidence[0].explanation,
                        inventory,
                        digest,
                        duplicate_evidence=tuple(evidence),
                    )
                )
                continue
            destination = family.destination_for(next_version)
            key = str(destination).casefold()
            if key in reserved:
                decisions.append(
                    VersionDecision(
                        family,
                        source,
                        VersionStatus.CONFLICT,
                        f"{family.label.capitalize()} version destination conflicts with another proposal: {destination}",
                        inventory,
                        digest,
                    )
                )
                continue
            if next_version == 1:
                explanation = f"Distinct {family.label} content; using the standardized first version."
            elif existing_numbers:
                explanation = f"Distinct {family.label} revision; existing versions {existing_numbers}; allocated version {next_version}."
            else:
                explanation = f"Distinct {family.label} revision; allocated version {next_version}."
            decisions.append(
                VersionDecision(
                    family,
                    source,
                    VersionStatus.ALLOCATED,
                    explanation,
                    inventory,
                    digest,
                    next_version,
                    destination,
                    duplicate_evidence=tuple(evidence),
                )
            )
            reserved.add(key)
            next_version += 1
    return tuple(decisions)
