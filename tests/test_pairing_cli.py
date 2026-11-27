"""Lecture inventory filters and pairing in the CLI workflow."""

import json
from dataclasses import replace

import pytest
from typer.testing import CliRunner

from course_organizer.cli import app
from course_organizer.config import Config, save_config
from course_organizer.history import history_path
from course_organizer.organizer import MOVEMENT_SUPPORTED

runner = CliRunner()
FALL = "fall2026/DSC140A/Lectures"


@pytest.fixture
def workspace(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    config = Config(
        "fall2026",
        tmp_path / "Academic",
        quarters={"fall2026": ["DSC140A", "COGS109"], "winter2027": ["DSC140A"]},
    )
    save_config(config)
    return source, config.destination


def put(path, text="synthetic"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def invoke(*args, answer=None):
    return runner.invoke(
        app, list(map(str, args)), input=answer, env={"COLUMNS": "260"}
    )


def test_lecture_filters_and_summary(workspace, isolated_config):
    _, root = workspace
    config_before = isolated_config.read_bytes()
    put(root / FALL / "Lecture08/slides.pdf")
    put(root / FALL / "Lecture08/transcript.txt")
    put(root / FALL / "Lecture03/slides.pdf")
    put(root / "fall2026/COGS109/Lectures/Lecture08/transcript.md")
    put(root / "winter2027/DSC140A/Lectures/Lecture08/transcript.odt")
    put(root / FALL / "Lecture10/slides.exe")
    result = invoke("lectures")
    assert result.exit_code == 0, result.output
    assert "Lecture pairs · fall2026" in result.output
    assert "Lectures discovered: 4" in result.output
    assert (
        "Complete pairs: 1 | Incomplete pairs: 2 | Conflicts or errors: 1"
        in result.output
    )
    assert "Missing slides" in result.output
    assert "Missing transcript" in result.output
    assert "Review required" in result.output
    assert "transcript.odt" not in result.output
    filtered = invoke("lectures", "--course", "dsc 140a")
    assert filtered.exit_code == 0, filtered.output
    assert "Lectures discovered: 3" in filtered.output
    assert "COGS109" not in filtered.output
    winter = invoke("lectures", "--quarter", "winter2027", "--course", "DSC140A")
    assert winter.exit_code == 0, winter.output
    assert "Lecture pairs · winter2027" in winter.output
    assert "transcript.odt" in winter.output
    assert "Lectures discovered: 1" in winter.output
    assert isolated_config.read_bytes() == config_before
    assert "Lecture pairs · fall2026" in invoke("lectures").output
    assert not history_path().exists()


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--quarter", "autumn2026"], "Quarter must be"),
        (["--quarter", "spring2027"], "spring2027 is not registered"),
        (["--course", "DSC"], "Course code must contain"),
        (["--course", "DSC190"], "DSC190 is not registered for fall2026"),
        (
            ["--quarter", "winter2027", "--course", "COGS109"],
            "COGS109 is not registered for winter2027",
        ),
    ],
)
def test_lecture_invalid_filters(workspace, args, message):
    result = invoke("lectures", *args)
    assert result.exit_code != 0
    assert message in result.output


def test_missing_inventory_and_replaced_configured_root(workspace, tmp_path):
    _, root = workspace
    result = invoke("lectures")
    assert result.exit_code == 0
    assert "No relevant lecture materials found" in result.output
    assert not root.exists()
    elsewhere = tmp_path / "elsewhere"
    put(elsewhere / FALL / "Lecture08/slides.pdf")
    root.symlink_to(elsewhere, target_is_directory=True)
    result = invoke("lectures")
    assert result.exit_code == 0
    assert "Conflicts or errors: 1" in result.output
    assert "Lectures discovered: 0" in result.output


@pytest.mark.parametrize(
    ("command", "options"), [("scan", []), ("organize", ["--dry-run"])]
)
def test_interactive_pairing_dry_run_keeps_files_and_config(
    workspace, isolated_config, command, options
):
    source, root = workspace
    settings = isolated_config.read_bytes()
    slide = put(source / "A Lecture 8.pdf")
    transcript = put(source / "en-Lecture 8 - November 16th 2026 - DSC 140A.txt")
    args = ["--recursive", "--inspect-content", "--interactive", "--check-duplicates"]
    result = invoke(command, source, *args, *options, "--show-pairs", answer="1\n")
    assert result.exit_code == 0, result.output
    assert "Existing · No existing materials" in result.output
    assert "Projected · Paired" in result.output
    assert "Existing · Complete pairs: 0" in result.output
    assert "Projected · Complete pairs: 1" in result.output
    assert "Pairs that would become complete: 1" in result.output
    assert "Proposed · slides.pdf" in result.output
    assert "Proposed · transcript.txt" in result.output
    assert slide.read_text() == transcript.read_text() == "synthetic"
    assert isolated_config.read_bytes() == settings
    assert not root.exists()
    assert not history_path().exists()
    if command == "organize":
        assert "Dry run. 2 Ready, 0 excluded." in result.output


def test_organize_projects_final_plan_exclusions(workspace, monkeypatch):
    from course_organizer import organizer
    from course_organizer.scanner import ScanStatus

    source, root = workspace
    put(root / FALL / "Lecture08/slides.pdf")
    put(source / "DSC140A transcript lecture 8.txt")
    original = organizer.build_plan

    def exclude_unsnapshotted_result(scan, config):
        entries = tuple(replace(entry, source_identity=None) for entry in scan.entries)
        plan = original(replace(scan, entries=entries), config)
        assert plan.entries[0].status is ScanStatus.ERROR
        return plan

    monkeypatch.setattr(organizer, "build_plan", exclude_unsnapshotted_result)
    result = invoke("organize", source, "--show-pairs", "--dry-run")
    assert result.exit_code == 0, result.output
    assert "Excluded (Error)" in result.output
    assert "Projected · Review required" in result.output
    assert "Pairs that would become complete: 0" in result.output
    assert "Proposed · transcript.txt" not in result.output
    assert not history_path().exists()


def test_scan_with_duplicate_and_collision_evidence(workspace):
    source, root = workspace
    put(root / FALL / "Lecture08/slides.pdf", "matching slides")
    put(root / FALL / "Lecture09/slides.pdf")
    put(source / "DSC140A-Lecture8 (1).pdf", "matching slides")
    put(source / "DSC140A transcript lecture 8.txt")
    put(source / "DSC140A transcript lecture 9.txt", "original")
    put(source / "DSC140A transcript lecture 9 (1).txt", "revision")
    result = invoke("scan", source, "--check-duplicates", "--show-pairs")
    assert result.exit_code == 0, result.output
    assert "Identical content is already present at the destination" in result.output
    assert "Source contents differ" in result.output
    assert "Existing · slides.pdf" in result.output
    assert "Proposed · slides.pdf" not in result.output
    assert (
        "Projected · Complete pairs: 1 | Incomplete pairs: 0 | Conflicts or errors: 1"
        in result.output
    )
    assert "Pairs that would become complete: 1" in result.output


@pytest.mark.skipif(
    not MOVEMENT_SUPPORTED, reason="requires descriptor-relative movement"
)
@pytest.mark.parametrize("flag", [[], ["--show-pairs"]])
def test_organization_keeps_single_material_eligible_and_history_intact(
    workspace, monkeypatch, flag
):
    source, root = workspace
    slide = put(source / "DSC140A-Lecture8 (1).pdf")
    monkeypatch.setattr("course_organizer.cli._approval_terminal", lambda: True)
    result = invoke("organize", source, *flag, answer="y\n")
    assert result.exit_code == 0, result.output
    assert ("Lecture pairs" in result.output) == bool(flag)
    assert ("Projected · Missing transcript" in result.output) == bool(flag)
    assert "Moved: 1 | Unchanged: 0 | Failed: 0 | Uncertain: 0" in result.output
    assert not slide.exists()
    assert (root / FALL / "Lecture08/slides.pdf").read_text() == "synthetic"
    intent, outcome = [
        json.loads(line) for line in history_path().read_text().splitlines()
    ]
    assert intent["status"] == "intended"
    assert intent["version"] == outcome["version"] == 1
    assert intent["operation_id"] == outcome["operation_id"]
    assert outcome["status"] == "moved"
