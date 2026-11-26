"""Tests for the initial command-line interface."""

from importlib.metadata import version
from pathlib import Path

import pytest
from typer.testing import CliRunner

from course_organizer.cli import app
from course_organizer.config import load_config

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


def initialize() -> None:
    result = runner.invoke(
        app, ["init", "--quarter", "fall2026", "--destination", "~/Academic"]
    )
    assert result.exit_code == 0, result.output
    assert "Usage:" not in result.output


def test_init(
    isolated_config: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    initialize()
    assert isolated_config.exists()
    assert load_config().quarter == "fall2026"
    assert load_config().destination == tmp_path / "Academic"
    assert not (tmp_path / "Academic").exists()


def test_overwrite_requires_approval(isolated_config: Path) -> None:
    initialize()
    assert runner.invoke(app, ["course", "add", "DSC140A"]).exit_code == 0
    original = isolated_config.read_bytes()
    args = ["init", "--quarter", "winter2027", "--destination", "~/Other"]
    for answer in ["n\n", "", "\n"]:
        assert runner.invoke(app, args, input=answer).exit_code != 0
        assert isolated_config.read_bytes() == original
    assert runner.invoke(app, args, input="y\n").exit_code == 0
    assert load_config().quarter == "winter2027"
    assert load_config().courses == []


def test_course_lifecycle() -> None:
    initialize()
    assert "No courses" in runner.invoke(app, ["course", "list"]).output
    result = runner.invoke(app, ["course", "add", " dsc 140 a "])
    assert result.exit_code == 0
    assert "Added DSC140A" in result.output
    for code in ["COGS109", "PSY111", "MATH18"]:
        assert runner.invoke(app, ["course", "add", code]).exit_code == 0
    assert (
        "already registered" in runner.invoke(app, ["course", "add", "DSC140A"]).output
    )
    assert load_config().courses == ["DSC140A", "COGS109", "PSY111", "MATH18"]
    result = runner.invoke(app, ["course", "list"])
    assert result.exit_code == 0
    assert result.output.splitlines() == load_config().courses
    assert runner.invoke(app, ["course", "remove", "dsc 140a"]).exit_code == 0
    assert "DSC140A" not in load_config().courses
    assert (
        "not registered" in runner.invoke(app, ["course", "remove", "DSC140A"]).output
    )


def test_change_quarter_and_display() -> None:
    initialize()
    runner.invoke(app, ["course", "add", "DSC140A"])
    before = load_config()
    result = runner.invoke(app, ["quarter", "set", "winter2027"])
    assert result.exit_code == 0
    after = load_config()
    assert after.quarter == "winter2027"
    assert after.destination == before.destination
    assert after.courses == before.courses
    result = runner.invoke(app, ["config", "show"], terminal_width=200)
    assert result.exit_code == 0
    for value in ["winter2027", str(before.destination), "DSC140A"]:
        assert value in result.output
    assert "Usage:" not in result.output


@pytest.mark.parametrize(
    "args",
    [
        ["course", "list"],
        ["course", "add", "DSC140A"],
        ["course", "remove", "DSC140A"],
        ["quarter", "set", "winter2027"],
        ["config", "show"],
    ],
)
def test_missing_configuration(args: list[str]) -> None:
    result = runner.invoke(app, args)
    assert result.exit_code == 1
    assert "init" in result.output


def test_malformed_configuration(isolated_config: Path) -> None:
    isolated_config.parent.mkdir()
    isolated_config.write_text("broken")
    result = runner.invoke(app, ["config", "show"])
    assert result.exit_code == 1
    assert "Cannot load" in result.output
    assert isolated_config.read_text() == "broken"


@pytest.mark.parametrize(
    "args",
    [
        ["init", "--quarter", "autumn2026", "--destination", "~/Academic"],
        ["quarter", "set", "fall26"],
        ["course", "add", "DSC"],
        ["course", "remove", "140A"],
    ],
)
def test_invalid_arguments_preserve_config(
    args: list[str], isolated_config: Path
) -> None:
    initialize()
    original = isolated_config.read_bytes()
    result = runner.invoke(app, args)
    assert result.exit_code == 2
    assert "Invalid value" in result.output
    assert isolated_config.read_bytes() == original


@pytest.mark.parametrize(
    "filename,expected",
    [
        ("DSC140A-Lecture8 (1).pdf", "Lecture slides"),
        ("/nonexistent/DSC140A_e2_solutions.pdf", "Exam solutions"),
        ("YSK (1)(2).md", "Unknown"),
    ],
)
def test_classify_read_only(
    filename: str, expected: str, isolated_config: Path, tmp_path: Path
) -> None:
    initialize()
    runner.invoke(app, ["course", "add", "DSC140A"])
    original = isolated_config.read_bytes()
    academic = tmp_path / "DSC140A-Lecture8 (1).pdf"
    academic.write_bytes(b"synthetic academic content")
    before = academic.read_bytes()
    result = runner.invoke(app, ["classify", filename], terminal_width=200)
    assert result.exit_code == 0, result.output
    assert expected in result.output
    assert "Complete" in result.output
    assert isolated_config.read_bytes() == original
    assert academic.read_bytes() == before


def test_classify_missing_configuration() -> None:
    result = runner.invoke(app, ["classify", "hw3.pdf"])
    assert result.exit_code == 1
    assert "init" in result.output


def test_classify_invalid_configuration(isolated_config: Path) -> None:
    isolated_config.parent.mkdir()
    isolated_config.write_text("broken")
    result = runner.invoke(app, ["classify", "hw3.pdf"])
    assert result.exit_code == 1
    assert "Cannot load" in result.output
    assert isolated_config.read_text() == "broken"
