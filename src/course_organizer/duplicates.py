"""Compare scanned sources and their proposed destination occupants."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from course_organizer.filesystem import FileIdentity
from course_organizer.hashing import hash_file, regular_identity


class MatchKind(str, Enum):
    SOURCE = "source"
    DESTINATION = "destination"


@dataclass(frozen=True)
class DuplicateEvidence:
    source_path: Path
    matching_paths: tuple[Path, ...]
    size: int
    digest: str | None
    kind: MatchKind
    explanation: str
    verification_errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class Candidate:
    path: Path
    identity: FileIdentity
    target: str | None
    occupant: Path | None = None


@dataclass(frozen=True)
class DuplicateComparison:
    evidence: tuple[DuplicateEvidence, ...]
    source_digest: str | None
    source_error: str | None
    destination_matches: bool
    destination_differs: bool


def compare_duplicates(
    candidates: list[Candidate],
) -> dict[Path, DuplicateComparison]:
    """Use size buckets to avoid reading files with no potential content match."""
    sizes = Counter(candidate.identity.size for candidate in candidates)
    identities = {candidate.path: candidate.identity for candidate in candidates}
    to_hash: dict[Path, FileIdentity] = {}
    errors: dict[Path, str] = {}
    for candidate in candidates:
        size = candidate.identity.size
        if sizes[size] > 1:
            to_hash[candidate.path] = candidate.identity
        occupant = candidate.occupant
        if occupant is None:
            continue
        if occupant not in identities and occupant not in errors:
            try:
                identities[occupant] = regular_identity(occupant)
            except OSError as exc:
                errors[occupant] = str(exc)
        if occupant in identities and identities[occupant].size == size:
            to_hash[candidate.path] = candidate.identity
            to_hash[occupant] = identities[occupant]

    digests: dict[Path, str] = {}
    for path, identity in to_hash.items():
        try:
            digests[path] = hash_file(path, identity)
        except OSError as exc:
            errors[path] = str(exc)

    # An early file may have changed while a later one was being read.
    for path, identity in identities.items():
        if path in errors:
            continue
        try:
            if regular_identity(path) != identity:
                raise OSError("File changed during comparison. Scan again.")
        except OSError as exc:
            errors[path] = str(exc)
            digests.pop(path, None)

    matches: dict[tuple[int, str], list[Candidate]] = defaultdict(list)
    for candidate in candidates:
        if candidate.path in digests:
            matches[candidate.identity.size, digests[candidate.path]].append(candidate)

    results = {}
    for candidate in candidates:
        path, size = candidate.path, candidate.identity.size
        digest = digests.get(path)
        evidence = []
        source_error = errors.get(path)
        if source_error is not None:
            evidence.append(
                DuplicateEvidence(
                    path,
                    (),
                    size,
                    None,
                    MatchKind.SOURCE,
                    "Source verification failed. Check the file and permissions, then scan again.",
                    (source_error,),
                )
            )
        if digest is not None:
            peers = matches[size, digest]
            same = tuple(
                peer.path
                for peer in peers
                if peer.path != path
                and candidate.target is not None
                and peer.target == candidate.target
            )
            different = tuple(
                peer.path
                for peer in peers
                if candidate.target is not None
                and peer.target is not None
                and peer.target != candidate.target
            )
            unresolved = tuple(
                peer.path
                for peer in peers
                if peer.path != path
                and (candidate.target is None or peer.target is None)
            )
            for paths, explanation in (
                (same, "Identical content targeting the same destination."),
                (different, "Identical content at different proposed destinations."),
                (
                    unresolved,
                    "Identical content with an unresolved proposed destination.",
                ),
            ):
                if paths:
                    evidence.append(
                        DuplicateEvidence(
                            path, paths, size, digest, MatchKind.SOURCE, explanation
                        )
                    )

        occupant = candidate.occupant
        destination_matches = False
        destination_differs = False
        if occupant is not None:
            if occupant in errors:
                evidence.append(
                    DuplicateEvidence(
                        path,
                        (),
                        size,
                        digest,
                        MatchKind.DESTINATION,
                        "Destination comparison failed. Check the destination and permissions, then scan again.",
                        (f"{occupant}: {errors[occupant]}",),
                    )
                )
            elif source_error is None:
                destination_matches = digest is not None and digest == digests.get(
                    occupant
                )
                destination_differs = size != identities[occupant].size or (
                    digest is not None and digest != digests.get(occupant)
                )
                if destination_matches:
                    evidence.append(
                        DuplicateEvidence(
                            path,
                            (occupant,),
                            size,
                            digest,
                            MatchKind.DESTINATION,
                            "Identical content is already present at the destination.",
                        )
                    )
        results[path] = DuplicateComparison(
            tuple(evidence),
            digest,
            source_error,
            destination_matches,
            destination_differs,
        )
    return results
