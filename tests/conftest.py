"""Keep every test away from real user configuration."""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "settings" / "config.json"
    monkeypatch.setenv("COURSE_ORGANIZER_CONFIG", str(path))
    return path
