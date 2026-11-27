"""Tests for the initial command-line interface."""

import json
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
    assert runner.invoke(app, ["quarter", "new", "winter2027"]).exit_code == 0
    assert load_config().quarter == "winter2027"
    assert load_config().courses == []
    assert runner.invoke(app, ["course", "add", "DSC180B"]).exit_code == 0
    assert runner.invoke(app, ["quarter", "set", "fall2026"]).exit_code == 0
    assert load_config().courses == before.courses
    result = runner.invoke(app, ["quarter", "set", "winter2027"])
    assert result.exit_code == 0
    after = load_config()
    assert after.quarter == "winter2027"
    assert after.destination == before.destination
    assert after.courses == ["DSC180B"]
    result = runner.invoke(app, ["config", "show"], terminal_width=200)
    assert result.exit_code == 0
    for value in ["winter2027", str(before.destination), "DSC180B"]:
        assert value in result.output
    assert "DSC140A" not in result.output
    assert "Usage:" not in result.output


def test_quarter_rejections(isolated_config: Path) -> None:
    initialize()
    assert runner.invoke(app, ["course", "add", "DSC140A"]).exit_code == 0
    original = isolated_config.read_bytes()
    for command, quarter, expected in [
        ("new", "fall2026", "already exists"),
        ("set", "winter2027", "quarter new winter2027"),
    ]:
        result = runner.invoke(app, ["quarter", command, quarter])
        assert result.exit_code == 1
        assert expected in result.output
        assert isolated_config.read_bytes() == original


def test_quarter_list() -> None:
    initialize()
    assert runner.invoke(app, ["course", "add", "DSC140A"]).exit_code == 0
    for quarter in ["fall2027", "summer2027", "winter2027", "spring2027"]:
        assert runner.invoke(app, ["quarter", "new", quarter]).exit_code == 0
    result = runner.invoke(app, ["quarter", "list"])
    assert result.exit_code == 0
    rows = [
        [cell.strip() for cell in line.strip("│").split("│")]
        for line in result.output.splitlines()
        if line.startswith("│") and "202" in line
    ]
    assert rows == [
        ["fall2026", "1", ""],
        ["winter2027", "0", ""],
        ["spring2027", "0", "Active"],
        ["summer2027", "0", ""],
        ["fall2027", "0", ""],
    ]


def test_legacy_persisted_after_course_add(
    isolated_config: Path, tmp_path: Path
) -> None:
    isolated_config.parent.mkdir()
    original = json.dumps(
        {"quarter": "fall2026", "destination": str(tmp_path), "courses": ["DSC140A"]}
    ).encode()
    isolated_config.write_bytes(original)
    for args in [["config", "show"], ["quarter", "list"], ["course", "add", "DSC140A"]]:
        assert runner.invoke(app, args).exit_code == 0
        assert isolated_config.read_bytes() == original
    assert runner.invoke(app, ["course", "add", "COGS109"]).exit_code == 0
    assert json.loads(isolated_config.read_bytes()) == {
        "schema_version": 2,
        "active_quarter": "fall2026",
        "destination": str(tmp_path),
        "quarters": {"fall2026": {"courses": ["DSC140A", "COGS109"]}},
    }


def test_course_changes_are_local_to_active_quarter() -> None:
    initialize()
    for args in [
        ["course", "add", "DSC140A"],
        ["quarter", "new", "winter2027"],
        ["course", "add", "DSC140A"],
        ["course", "add", "DSC180B"],
    ]:
        assert runner.invoke(app, args).exit_code == 0
    assert load_config().quarters == {
        "fall2026": ["DSC140A"],
        "winter2027": ["DSC140A", "DSC180B"],
    }
    assert runner.invoke(app, ["course", "remove", "DSC140A"]).exit_code == 0
    assert runner.invoke(app, ["course", "list"]).output.splitlines() == ["DSC180B"]
    assert runner.invoke(app, ["quarter", "set", "fall2026"]).exit_code == 0
    assert runner.invoke(app, ["course", "list"]).output.splitlines() == ["DSC140A"]


def test_active_quarter_filename_classification_and_preview() -> None:
    initialize()
    for args in [
        ["course", "add", "DSC140A"],
        ["quarter", "new", "winter2027"],
        ["course", "add", "DSC180B"],
    ]:
        assert runner.invoke(app, args).exit_code == 0
    for quarter, active, inactive in [
        ("winter2027", "DSC180B", "DSC140A"),
        ("fall2026", "DSC140A", "DSC180B"),
    ]:
        assert runner.invoke(app, ["quarter", "set", quarter]).exit_code == 0
        result = runner.invoke(app, ["classify", f"{active}-{inactive}-Lecture1.pdf"])
        assert result.exit_code == 0
        assert any(
            row.split("│")[2].strip() == active
            for row in result.output.splitlines()
            if "│ Course " in row
        )
        result = runner.invoke(
            app, ["preview", f"{active}-Lecture1.pdf"], terminal_width=200
        )
        assert result.exit_code == 0
        assert f"{quarter}/{active}/Lectures/Lecture01/slides.pdf" in result.output
        result = runner.invoke(app, ["preview", f"{inactive}-Lecture1.pdf"])
        assert result.exit_code == 0
        assert "Unavailable" in result.output


@pytest.mark.parametrize(
    "args",
    [
        ["course", "list"],
        ["course", "add", "DSC140A"],
        ["course", "remove", "DSC140A"],
        ["quarter", "set", "winter2027"],
        ["quarter", "new", "winter2027"],
        ["quarter", "list"],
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
        ["quarter", "new", "fall26"],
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


def test_interactive_scan_is_read_only(tmp_path: Path, isolated_config: Path) -> None:
    destination = tmp_path / "Academic"
    assert (
        runner.invoke(
            app, ["init", "--quarter", "fall2026", "--destination", str(destination)]
        ).exit_code
        == 0
    )
    assert runner.invoke(app, ["course", "add", "DSC140A"]).exit_code == 0
    source = tmp_path / "source"
    nested = source / "nested"
    nested.mkdir(parents=True)
    path = nested / "lecture 5.txt"
    path.write_bytes(b"synthetic slides")
    config_before = isolated_config.read_bytes()
    args = ["scan", str(source), "--recursive", "--inspect-content"]

    automatic = runner.invoke(app, args)
    assert automatic.exit_code == 0
    assert "Needs review: 1" in automatic.output
    assert "Select course" not in automatic.output
    reviewed = runner.invoke(
        app, [*args, "--interactive"], input="1\n", terminal_width=140
    )
    assert reviewed.exit_code == 0, reviewed.output
    assert "Reviewing 'nested/lecture 5.txt'" in reviewed.output
    assert "Ready: 1" in reviewed.output
    assert "Needs review: 0" in reviewed.output
    assert "Manual" in reviewed.output
    assert "No files have been modified." in reviewed.output
    assert runner.invoke(app, args).output == automatic.output

    ended = runner.invoke(app, [*args, "--interactive"], input="")
    assert ended.exit_code == 0
    assert "Interactive review stopped." in ended.output
    assert "Needs review: 1" in ended.output
    assert isolated_config.read_bytes() == config_before
    assert list(source.rglob("*")) == [nested, path]
    assert path.read_bytes() == b"synthetic slides"
    assert not destination.exists()
