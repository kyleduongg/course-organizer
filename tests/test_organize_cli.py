"""CLI approval, cancellation, and manual review integration."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from course_organizer.cli import app
from course_organizer.config import Config, save_config
from course_organizer.history import history_path
from course_organizer.organizer import MOVEMENT_SUPPORTED

runner = CliRunner()


@pytest.fixture
def workspace(tmp_path):
    source = tmp_path / "inbox"
    source.mkdir()
    config = Config("fall2026", tmp_path / "academic", ["DSC190"])
    save_config(config)
    return source, config


@pytest.fixture
def terminal(monkeypatch):
    # Typer's in-memory input is intentionally nonterminal by default.
    def is_terminal():
        return True

    from course_organizer import cli

    monkeypatch.setattr(cli, "_approval_terminal", is_terminal)


def add_file(
    source: Path,
    name: str = "DSC190 lecture 1.pdf",
    data: bytes = b"synthetic lecture data",
):
    path = source / name
    path.write_bytes(data)
    return path


@pytest.mark.parametrize("answer", ["n\n", "\n", "", "interrupt"])
def test_confirmation_cancellation(workspace, terminal, monkeypatch, answer):
    source, config = workspace
    original = add_file(source)
    if answer == "interrupt":

        def interrupted(*args, **kwargs):
            raise KeyboardInterrupt

        monkeypatch.setattr("typer.confirm", interrupted)
        answer = ""
    result = runner.invoke(app, ["organize", str(source)], input=answer)
    assert result.exit_code == 0, result.output
    assert "Organization cancelled" in result.output
    assert "Ready" in result.output
    assert original.read_bytes() == b"synthetic lecture data"
    assert not config.destination.exists()
    assert not history_path().exists()


def test_piped_yes_cannot_approve(workspace):
    source, config = workspace
    original = add_file(source)
    result = runner.invoke(app, ["organize", str(source)], input="yes\n")
    assert result.exit_code == 1
    assert "Approval requires a terminal" in result.output
    assert original.read_bytes() == b"synthetic lecture data"
    assert not config.destination.exists()
    assert not history_path().exists()


@pytest.mark.parametrize("answer", ["q\n", "", "interrupt"])
def test_stopping_interactive_review_cancels_ready_moves(
    workspace, terminal, monkeypatch, answer
):
    source, config = workspace
    original = add_file(source)
    unresolved = add_file(source, "mystery.pdf", b"mystery content")
    if answer == "interrupt":

        def interrupted(*args, **kwargs):
            raise KeyboardInterrupt

        monkeypatch.setattr("builtins.input", interrupted)
        answer = ""
    result = runner.invoke(
        app, ["organize", str(source), "--interactive"], input=answer
    )
    assert result.exit_code == 0, result.output
    assert "Interactive review stopped" in result.output
    assert "Organization cancelled" in result.output
    assert "Move these" not in result.output
    assert original.read_bytes() == b"synthetic lecture data"
    assert unresolved.read_bytes() == b"mystery content"
    assert not config.destination.exists()
    assert not history_path().exists()


@pytest.mark.skipif(
    not MOVEMENT_SUPPORTED, reason="requires descriptor-relative movement"
)
def test_interactive_approval_uses_review_and_leaves_skipped_files(workspace, terminal):
    source, config = workspace
    review = add_file(source, "a lecture 8.pdf", b"manual lecture eight")
    skip = add_file(source, "b lecture 9.pdf", b"skipped lecture nine")
    unsupported = add_file(source, "audio.mp3", b"unsupported bytes")
    result = runner.invoke(
        app,
        ["organize", str(source), "--recursive", "--inspect-content", "--interactive"],
        input="1\ns\ny\n",
    )
    assert result.exit_code == 0, result.output
    assert "Excluded (Needs review)" in result.output
    assert "Excluded (Unsupported)" in result.output
    assert "Moved: 1 | Unchanged: 2 | Failed: 0 | Uncertain: 0" in result.output
    assert result.output.index("Lecture08/slides.pdf") < result.output.index(
        "Move these"
    )
    assert not review.exists()
    assert skip.read_bytes() == b"skipped lecture nine"
    assert unsupported.read_bytes() == b"unsupported bytes"
    target = config.destination / "fall2026/DSC190/Lectures/Lecture08/slides.pdf"
    assert target.read_bytes() == b"manual lecture eight"
    intent = json.loads(history_path().read_text().splitlines()[0])
    assert intent["original_classification"]["course_code"] is None
    assert intent["classification"]["course_code"] == "DSC190"
    assert intent["detection_source"] == "Manual"
    assert intent["manual_fields"] == ["course"]


@pytest.mark.parametrize("command", [["organize", "--dry-run"], ["scan"]])
def test_previews_are_read_only(workspace, command):
    source, config = workspace
    original = add_file(source)
    result = runner.invoke(app, [*command, str(source)])
    assert result.exit_code == 0, result.output
    assert "Ready" in result.output
    assert "Move these" not in result.output
    assert original.read_bytes() == b"synthetic lecture data"
    assert not config.destination.exists()
    assert not history_path().exists()


def test_no_eligible_files_skips_approval(workspace, terminal):
    source, config = workspace
    original = add_file(source, "readme.txt", b"read-only source")
    result = runner.invoke(app, ["organize", str(source)])
    assert result.exit_code == 0, result.output
    assert "Nothing can be moved" in result.output
    assert "Move these" not in result.output
    assert original.read_bytes() == b"read-only source"
    assert not config.destination.exists()
    assert not history_path().exists()


def test_organize_has_no_approval_bypass(workspace):
    source, _ = workspace
    result = runner.invoke(app, ["organize", str(source), "--yes"])
    assert result.exit_code == 2
    assert "No such option" in result.output


@pytest.mark.skipif(
    not MOVEMENT_SUPPORTED, reason="requires descriptor-relative movement"
)
def test_sigint_during_outcome_preserves_confirmed_count(
    workspace, terminal, monkeypatch
):
    import signal

    from course_organizer.history import Journal

    source, config = workspace
    first = add_file(source)
    second = add_file(source, "DSC190 lecture 2.pdf", b"unchanged second lecture")
    finish = Journal.finish

    def interrupt_outcome(journal, intent, status, explanation):
        signal.raise_signal(signal.SIGINT)
        finish(journal, intent, status, explanation)

    monkeypatch.setattr(Journal, "finish", interrupt_outcome)
    result = runner.invoke(app, ["organize", str(source)], input="y\n")
    assert result.exit_code == 1, result.output
    assert "Execution interrupted" in result.output
    assert "Moved: 1 | Unchanged: 1 | Failed: 0 | Uncertain: 0" in result.output
    assert not first.exists()
    assert (
        config.destination / "fall2026/DSC190/Lectures/Lecture01/slides.pdf"
    ).read_bytes() == (b"synthetic lecture data")
    assert second.read_bytes() == b"unchanged second lecture"


@pytest.mark.skipif(
    not MOVEMENT_SUPPORTED, reason="requires descriptor-relative movement"
)
def test_final_counts_reflect_destination_created_at_approval(
    workspace, terminal, monkeypatch
):
    source, config = workspace
    first = add_file(source)
    second = add_file(source, "DSC190 lecture 2.pdf", b"approved second lecture")
    target = config.destination / "fall2026/DSC190/Lectures/Lecture01/slides.pdf"

    def confirm(*args, **kwargs):
        target.parent.mkdir(parents=True)
        target.write_bytes(b"late destination occupant")
        return True

    monkeypatch.setattr("typer.confirm", confirm)
    result = runner.invoke(app, ["organize", str(source)])
    assert result.exit_code == 1, result.output
    assert "Moved: 1 | Unchanged: 0 | Failed: 1 | Uncertain: 0" in result.output
    assert first.read_bytes() == b"synthetic lecture data"
    assert target.read_bytes() == b"late destination occupant"
    assert not second.exists()
    assert (
        target.parent.parent / "Lecture02/slides.pdf"
    ).read_bytes() == b"approved second lecture"
