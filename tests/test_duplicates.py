import hashlib
from collections.abc import Callable
from pathlib import Path

import pytest

from course_organizer import duplicates, scanner
from course_organizer.config import Config
from course_organizer.duplicates import MatchKind
from course_organizer.filesystem import FileIdentity
from course_organizer.scanner import ScanStatus, scan_directory


@pytest.fixture
def inbox(tmp_path: Path) -> tuple[Path, Config]:
    source = tmp_path / "inbox"
    source.mkdir()
    return source, Config("fall2026", tmp_path / "academic", ["DSC190"])


def add_file(source: Path, folder: str, number: int, data: bytes) -> Path:
    path = source / folder / f"DSC190 lecture {number}.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.mark.parametrize(
    ("contents", "status", "reason"),
    [
        ([b"same", b"same"], ScanStatus.DUPLICATE, "identical verified content"),
        ([b"same", b"diff"], ScanStatus.COLLISION, "contents differ"),
        ([b"same", b"same", b"diff"], ScanStatus.COLLISION, "contents differ"),
    ],
)
def test_shared_destination(inbox, contents, status, reason):
    source, config = inbox
    paths = [
        add_file(source, str(index), 1, data) for index, data in enumerate(contents)
    ]
    scan = scan_directory(source, config, recursive=True, check_duplicates=True)
    assert [entry.status for entry in scan.entries] == [status] * len(paths)
    assert scan.summary.counts[status] == len(paths)
    assert all(reason in entry.explanation for entry in scan.entries)
    assert [path.read_bytes() for path in paths] == contents
    assert not config.destination.exists()
    if contents[0] == contents[1]:
        (evidence,) = scan.entries[0].duplicate_evidence
        assert evidence.kind is MatchKind.SOURCE
        assert evidence.source_path == paths[0]
        assert evidence.matching_paths == (paths[1],)
        assert evidence.size == 4
        assert evidence.digest is not None
    else:
        assert not any(entry.duplicate_evidence for entry in scan.entries)
    assert not scan_directory(source, config, check_duplicates=True).entries


def test_different_destinations_remain_ready_and_rescan_is_fresh(inbox):
    source, config = inbox
    first = add_file(source, "", 1, b"same")
    second = add_file(source, "", 2, b"same")
    add_file(source, ".hidden", 2, b"same")
    scan = scan_directory(source, config, recursive=True, check_duplicates=True)
    ready = [entry for entry in scan.entries if entry.status is ScanStatus.READY]
    assert len(ready) == 2
    assert ready[0].source_path == first
    assert ready[0].duplicate_evidence[0].matching_paths == (second,)
    second.write_bytes(b"diff")
    assert not any(
        entry.duplicate_evidence
        for entry in scan_directory(source, config, check_duplicates=True).entries
    )


@pytest.mark.parametrize(
    "occupant", ["same", "different", "directory", "dangling", "ambiguous"]
)
def test_existing_case_insensitive_destination(inbox, occupant):
    source, config = inbox
    add_file(source, "", 1, b"same")
    (initial,) = scan_directory(source, config).entries
    target = initial.absolute_destination
    assert target is not None
    variant = target.with_name(target.name.upper())
    variant.parent.mkdir(parents=True)
    if occupant == "directory":
        variant.mkdir()
    elif occupant == "dangling":
        variant.symlink_to(variant.parent / "missing")
    else:
        variant.write_bytes(b"same" if occupant != "different" else b"diff")
        if occupant == "ambiguous":
            target.write_bytes(b"same")
    (entry,) = scan_directory(source, config, check_duplicates=True).entries
    if occupant == "same":
        assert entry.status is ScanStatus.DUPLICATE
        (evidence,) = entry.duplicate_evidence
        assert evidence.kind is MatchKind.DESTINATION
        assert evidence.matching_paths == (variant,)
    else:
        assert entry.status is ScanStatus.COLLISION
        assert all(not item.matching_paths for item in entry.duplicate_evidence)
        if occupant == "different":
            assert "contents differ" in entry.explanation


@pytest.mark.parametrize("parent_kind", ["link", "ambiguous"])
def test_unsafe_destination_parent(inbox, parent_kind):
    source, config = inbox
    add_file(source, "", 1, b"same")
    config.destination.mkdir()
    parent = config.destination / config.active_quarter
    variant = parent.with_name(parent.name.upper())
    if parent_kind == "link":
        external = source.parent / "external"
        external.mkdir()
        parent.symlink_to(external, target_is_directory=True)
    else:
        variant.mkdir()
        parent.mkdir()
    (entry,) = scan_directory(source, config, check_duplicates=True).entries
    assert entry.status is ScanStatus.ERROR
    assert not entry.duplicate_evidence


def test_changed_peer_does_not_resolve_collision(inbox, monkeypatch):
    source, config = inbox
    first = add_file(source, "a", 1, b"same")
    second = add_file(source, "b", 1, b"same")
    original: Callable[[Path, FileIdentity], str] = duplicates.hash_file

    def hash_then_change_peer(path, expected):
        digest = original(path, expected)
        if path == second:
            first.write_bytes(b"diff")
        return digest

    monkeypatch.setattr(duplicates, "hash_file", hash_then_change_peer)
    failed, peer = scan_directory(
        source, config, recursive=True, check_duplicates=True
    ).entries
    assert failed.status is ScanStatus.ERROR
    assert (
        "changed during comparison"
        in failed.duplicate_evidence[0].verification_errors[0]
    )
    assert peer.status is ScanStatus.COLLISION
    assert not peer.duplicate_evidence


def test_different_sizes_skip_hashing(inbox, monkeypatch):
    source, config = inbox
    add_file(source, "a", 1, b"a")
    add_file(source, "b", 1, b"bb")

    def unexpected_hash(*_):
        pytest.fail("Different-sized sources should never need hashing.")

    monkeypatch.setattr(duplicates, "hash_file", unexpected_hash)
    scan = scan_directory(source, config, recursive=True, check_duplicates=True)
    assert all(entry.status is ScanStatus.COLLISION for entry in scan.entries)
    assert all("contents differ" in entry.explanation for entry in scan.entries)


def test_unreadable_destination_keeps_collision(inbox, monkeypatch):
    source, config = inbox
    add_file(source, "", 1, b"same")
    target = scan_directory(source, config).entries[0].absolute_destination
    assert target is not None
    target.parent.mkdir(parents=True)
    target.write_bytes(b"same")
    original = duplicates.hash_file

    def deny_destination(path, expected):
        if path == target:
            raise PermissionError("Permission denied")
        return original(path, expected)

    monkeypatch.setattr(duplicates, "hash_file", deny_destination)
    (entry,) = scan_directory(source, config, check_duplicates=True).entries
    assert entry.status is ScanStatus.COLLISION
    (evidence,) = entry.duplicate_evidence
    assert evidence.kind is MatchKind.DESTINATION
    assert not evidence.matching_paths
    assert "Permission denied" in evidence.verification_errors[0]


@pytest.mark.parametrize("when", ["before comparison", "during comparison"])
def test_removed_destination_requires_fresh_scan(inbox, monkeypatch, when):
    source, config = inbox
    add_file(source, "", 1, b"same")
    target = scan_directory(source, config).entries[0].absolute_destination
    assert target is not None
    target.parent.mkdir(parents=True)
    target.write_bytes(b"same")

    with monkeypatch.context() as patch:
        if when == "before comparison":
            apply_checks = scanner._apply_duplicate_checks

            def remove_then_compare(entries, config):
                assert entries[0].status is ScanStatus.COLLISION
                target.unlink()
                return apply_checks(entries, config)

            patch.setattr(scanner, "_apply_duplicate_checks", remove_then_compare)
        else:
            compare = scanner.compare_duplicates

            def compare_then_remove(candidates):
                results = compare(candidates)
                target.unlink()
                return results

            patch.setattr(scanner, "compare_duplicates", compare_then_remove)

        (entry,) = scan_directory(source, config, check_duplicates=True).entries
    assert entry.status is ScanStatus.ERROR
    assert "Scan again" in entry.explanation
    assert not entry.duplicate_evidence
    (fresh,) = scan_directory(source, config, check_duplicates=True).entries
    assert fresh.status is ScanStatus.READY


def test_removed_destination_cannot_promote_previously_verified_duplicate(inbox):
    source, config = inbox
    add_file(source, "", 1, b"same")
    target = scan_directory(source, config).entries[0].absolute_destination
    assert target is not None
    target.parent.mkdir(parents=True)
    target.write_bytes(b"same")
    (duplicate,) = scan_directory(source, config, check_duplicates=True).entries
    assert duplicate.status is ScanStatus.DUPLICATE
    target.unlink()

    (entry,) = scanner.finalize_scan(
        source, [duplicate], 1, duplicate_config=config
    ).entries
    assert entry.status is ScanStatus.ERROR
    assert "Scan again" in entry.explanation
    assert not entry.duplicate_evidence


def test_empty_files_are_verified_duplicates(inbox):
    source, config = inbox
    left = add_file(source, "a", 1, b"")
    right = add_file(source, "b", 1, b"")
    first, second = scan_directory(
        source, config, recursive=True, check_duplicates=True
    ).entries
    for entry, peer in ((first, right), (second, left)):
        assert entry.status is ScanStatus.DUPLICATE
        (evidence,) = entry.duplicate_evidence
        assert evidence.matching_paths == (peer,)
        assert evidence.size == 0
        assert evidence.digest == hashlib.sha256(b"").hexdigest()
