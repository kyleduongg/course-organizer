"""Validated, persistent user configuration."""

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile


class ConfigError(ValueError):
    """Configuration is missing, unreadable, or invalid."""


def validate_quarter(value: str) -> str:
    """Require a lowercase season followed by a four-digit year."""
    if re.fullmatch(r"(?:fall|winter|spring|summer)[0-9]{4}", value) is None:
        raise ValueError(
            "Quarter must be fall, winter, spring, or summer plus a four-digit year (e.g. fall2026)."
        )
    return value


def normalize_course(value: str) -> str:
    """Normalize a department, course number, and optional letter suffix."""
    code = "".join(value.split()).upper()
    if re.fullmatch(r"[A-Z]+[0-9]+[A-Z]?", code) is None:
        raise ValueError(
            "Course code must contain department letters, a number, and an optional letter suffix (e.g. DSC140A)."
        )
    return code


@dataclass
class Config:
    """Settings for the active academic quarter."""

    quarter: str
    destination: Path
    courses: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.quarter = validate_quarter(self.quarter)
        self.destination = self.destination.expanduser().resolve()
        self.courses = list(
            dict.fromkeys(normalize_course(code) for code in self.courses)
        )


def config_path() -> Path:
    """Resolve the override at call time so each invocation uses current settings."""
    return Path(
        os.environ.get("COURSE_ORGANIZER_CONFIG", "~/.course-organizer/config.json")
    ).expanduser()


def load_config() -> Config:
    """Load settings, reporting actionable errors without resetting user data."""
    path = config_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise TypeError("Expected a JSON object.")
        quarter = data.get("quarter")
        destination = data.get("destination")
        courses = data.get("courses")
        if (
            not isinstance(quarter, str)
            or not isinstance(destination, str)
            or not destination.strip()
        ):
            raise ValueError("Expected quarter and destination strings.")
        if not isinstance(courses, list) or not all(
            isinstance(code, str) for code in courses
        ):
            raise ValueError("Expected a list of course codes.")
        return Config(quarter, Path(destination), courses)
    except FileNotFoundError as exc:
        raise ConfigError(
            "No configuration found. Run 'course-organizer init' first."
        ) from exc
    except (OSError, ValueError, TypeError) as exc:
        raise ConfigError(f"Cannot load configuration at {path}: {exc}") from exc


def save_config(config: Config) -> None:
    """Persist settings using an atomic replacement to avoid partial JSON writes."""
    path = config_path()
    # A unique sibling temporary file keeps replacement on the same filesystem.
    temporary: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            json.dump(
                {
                    "quarter": config.quarter,
                    "destination": str(config.destination),
                    "courses": config.courses,
                },
                stream,
                indent=2,
            )
            stream.write("\n")
        temporary.replace(path)
    except OSError as exc:
        raise ConfigError(f"Cannot save configuration at {path}: {exc}") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
