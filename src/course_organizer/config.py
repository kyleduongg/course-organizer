"""Validated, persistent user configuration."""

import json
import os
import re
from collections.abc import Mapping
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


SCHEMA_VERSION = 2


def quarter_sort_key(quarter: str) -> tuple[str, int]:
    """Order quarters by calendar year and then season."""
    return quarter[-4:], ("winter", "spring", "summer", "fall").index(quarter[:-4])


@dataclass(init=False)
class Config:
    """One academic destination with separate course registrations per quarter."""

    active_quarter: str
    destination: Path
    configured_destination: Path = field(compare=False, repr=False)
    quarters: dict[str, list[str]]

    def __init__(
        self,
        quarter: str,
        destination: Path,
        courses: list[str] | None = None,
        *,
        quarters: Mapping[str, object] | None = None,
    ) -> None:
        self.active_quarter = validate_quarter(quarter)
        # The lecture inventory checks configured components before following any links.
        self.configured_destination = destination.expanduser().absolute()
        self.destination = self.configured_destination.resolve()
        if quarters is None:
            quarters = {quarter: [] if courses is None else courses}
        elif courses is not None:
            raise ValueError("Supply either courses or quarters.")
        if quarter not in quarters:
            raise ValueError("Active quarter must be registered.")
        self.quarters = {}
        for name, codes in quarters.items():
            validate_quarter(name)
            if not isinstance(codes, list) or not all(
                isinstance(code, str) for code in codes
            ):
                raise ValueError(f"Expected a list of course codes for {name}.")
            self.quarters[name] = list(
                dict.fromkeys(normalize_course(code) for code in codes)
            )

    @property
    def quarter(self) -> str:
        """Return the active quarter."""
        return self.active_quarter

    @property
    def courses(self) -> list[str]:
        """Return the active quarter's course list."""
        return self.quarters[self.active_quarter]


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    data: dict[str, object] = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f"Duplicate configuration key: {key!r}.")
        data[key] = value
    return data


def config_path() -> Path:
    """Resolve the override at call time so each invocation uses current settings."""
    return Path(
        os.environ.get("COURSE_ORGANIZER_CONFIG", "~/.course-organizer/config.json")
    ).expanduser()


def load_config() -> Config:
    """Load settings, reporting actionable errors without resetting user data."""
    path = config_path()
    try:
        data = json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object
        )
        if not isinstance(data, dict):
            raise TypeError("Expected a JSON object.")
        destination = data.get("destination")
        quarters: dict[str, object] = {}
        if "schema_version" in data:
            version = data["schema_version"]
            if type(version) is not int or version != SCHEMA_VERSION:
                raise ValueError(f"Unsupported schema version: {version!r}.")
            if data.keys() != {
                "schema_version",
                "active_quarter",
                "destination",
                "quarters",
            }:
                raise ValueError(
                    "Expected schema_version, active_quarter, destination, and quarters."
                )
            quarter = data["active_quarter"]
            registrations = data["quarters"]
            if not isinstance(registrations, dict):
                raise ValueError("Expected a quarters object.")
            for name, registration in registrations.items():
                if not isinstance(registration, dict) or registration.keys() != {
                    "courses"
                }:
                    raise ValueError(f"Expected a courses field for quarter {name!r}.")
                quarters[name] = registration["courses"]
        else:
            if data.keys() != {"quarter", "destination", "courses"}:
                raise ValueError(
                    "Expected legacy quarter, destination, and courses fields."
                )
            quarter = data["quarter"]
            if not isinstance(quarter, str):
                raise ValueError("Expected a quarter string.")
            quarters[quarter] = data["courses"]
        if (
            not isinstance(quarter, str)
            or not isinstance(destination, str)
            or not destination.strip()
            or "\0" in destination
        ):
            raise ValueError("Expected quarter and destination strings.")
        return Config(quarter, Path(destination), quarters=quarters)
    except FileNotFoundError as exc:
        raise ConfigError(
            "No configuration found. Run 'course-organizer init' first."
        ) from exc
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        raise ConfigError(f"Cannot load configuration at {path}: {exc}") from exc


def save_config(config: Config) -> None:
    """Persist settings using an atomic replacement to avoid partial JSON writes."""
    path = config_path()
    # A unique sibling temporary file keeps replacement on the same filesystem.
    temporary: Path | None = None
    try:
        validated = Config(
            config.active_quarter, config.destination, quarters=config.quarters
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            json.dump(
                {
                    "schema_version": SCHEMA_VERSION,
                    "active_quarter": validated.active_quarter,
                    "destination": str(validated.destination),
                    "quarters": {
                        quarter: {"courses": courses}
                        for quarter, courses in validated.quarters.items()
                    },
                },
                stream,
                indent=2,
            )
            stream.write("\n")
        temporary.replace(path)
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        raise ConfigError(f"Cannot save configuration at {path}: {exc}") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
