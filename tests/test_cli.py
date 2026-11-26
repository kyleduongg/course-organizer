"""Tests for the initial command-line interface."""

from importlib.metadata import version

from typer.testing import CliRunner

from course_organizer.cli import app

runner = CliRunner()


def test_help() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "Organize academic files" in result.output
    assert "--help" in result.output
    assert "--version" in result.output


def test_version() -> None:
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.output.strip() == f"course-organizer {version('course-organizer')}"


def test_no_arguments_shows_help() -> None:
    result = runner.invoke(app, [])

    assert result.exit_code == 0
    assert "Usage:" in result.output
    assert "--help" in result.output


def test_unknown_option_is_rejected() -> None:
    result = runner.invoke(app, ["--unknown"])

    assert result.exit_code == 2
    assert "No such option" in result.output
