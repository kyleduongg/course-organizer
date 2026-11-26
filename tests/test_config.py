"""Configuration validation and storage tests."""

import json
from pathlib import Path

import pytest

from course_organizer.config import (
    Config,
    ConfigError,
    config_path,
    load_config,
    normalize_course,
    save_config,
    validate_quarter,
)


def test_creation_and_persistence(tmp_path: Path, isolated_config: Path) -> None:
    config = Config("fall2026", tmp_path / "Academic", ["dsc 140a", "COGS109"])
    save_config(config)
    assert isolated_config.is_file()
    assert load_config() == config
    assert json.loads(isolated_config.read_text())["courses"] == ["DSC140A", "COGS109"]
    assert not config.destination.exists()


def test_load_existing(isolated_config: Path, tmp_path: Path) -> None:
    isolated_config.parent.mkdir()
    isolated_config.write_text(
        json.dumps(
            {
                "quarter": "winter2027",
                "destination": str(tmp_path),
                "courses": ["MATH18"],
            }
        )
    )
    assert load_config() == Config("winter2027", tmp_path, ["MATH18"])


def test_missing() -> None:
    with pytest.raises(ConfigError, match="init"):
        load_config()


@pytest.mark.parametrize(
    "contents",
    [
        "not json",
        "[]",
        "null",
        "{}",
        '{"quarter": 2}',
        '{"quarter":"fall2026","destination":"/tmp","courses":"DSC140A"}',
        '{"quarter":"autumn2026","destination":"/tmp","courses":[]}',
        '{"quarter":"fall2026","destination":"/tmp","courses":[4]}',
        '{"quarter":"fall2026","destination":"","courses":[]}',
    ],
)
def test_malformed(contents: str, isolated_config: Path) -> None:
    isolated_config.parent.mkdir()
    isolated_config.write_text(contents)
    with pytest.raises(ConfigError, match="Cannot load"):
        load_config()
    assert isolated_config.read_text() == contents


@pytest.mark.parametrize(
    "quarter", ["fall2026", "winter2027", "spring2027", "summer2027"]
)
def test_valid_quarters(quarter: str) -> None:
    assert validate_quarter(quarter) == quarter


@pytest.mark.parametrize(
    "quarter",
    [
        "Fall2026",
        "autumn2026",
        "fall26",
        "fall20266",
        "fall 2026",
        "winter２０２７",
        "fall2026\n",
        "",
    ],
)
def test_invalid_quarters(quarter: str) -> None:
    with pytest.raises(ValueError):
        validate_quarter(quarter)


@pytest.mark.parametrize("code", ["DSC140A", "COGS109", "PSY111", "MATH18"])
def test_valid_courses(code: str) -> None:
    assert normalize_course(code.lower()) == code


@pytest.mark.parametrize(
    "code", ["", "DSC", "140A", "DSC-140", "DSC140AB", "DSC140!", "DŚC140"]
)
def test_invalid_courses(code: str) -> None:
    with pytest.raises(ValueError):
        normalize_course(code)


def test_paths_expand_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("COURSE_ORGANIZER_CONFIG")
    assert config_path() == tmp_path / ".course-organizer" / "config.json"
    assert Config("fall2026", Path("~/Academic")).destination == tmp_path / "Academic"
    monkeypatch.setenv("COURSE_ORGANIZER_CONFIG", "~/custom.json")
    assert config_path() == tmp_path / "custom.json"


def test_io_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COURSE_ORGANIZER_CONFIG", str(tmp_path))
    with pytest.raises(ConfigError, match="Cannot load"):
        load_config()
    with pytest.raises(ConfigError, match="Cannot save"):
        save_config(Config("fall2026", tmp_path))
