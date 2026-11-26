"""Local, read-only PDF inspection. Extracted text never leaves this function."""

import logging
import os
import re
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader

from course_organizer.config import normalize_course

MAX_PDF_BYTES = (
    20 * 1024 * 1024
)  # Conservative input limit; not a decoded-memory limit.
MAX_PAGES = 3


@dataclass(frozen=True)
class ContentResult:
    course_code: str | None
    matches: tuple[str, ...]
    extraction_succeeded: bool
    ambiguous: bool
    explanation: str


def _open_pdf(path: Path) -> int:
    """Open read-only without following symlinks, including parent components.

    Fail closed on platforms without descriptor-relative, no-follow opens.
    """
    if not hasattr(os, "O_NOFOLLOW") or os.open not in os.supports_dir_fd:
        raise OSError("Safe no-follow opening is unavailable")
    absolute = Path(os.path.abspath(path))
    directory = os.open(absolute.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in absolute.parts[1:-1]:
            child = os.open(
                component,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=directory,
            )
            os.close(directory)
            directory = child
        return os.open(
            absolute.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
        )
    finally:
        os.close(directory)


def detect_pdf_course(path: Path, courses: Iterable[str]) -> ContentResult:
    """Inspect at most three pages of a regular PDF of at most 20 MiB.

    Encrypted documents are rejected even if an empty password would work.
    Partial extraction failures discard all matches. No text or parser exception
    details are returned or logged. Input size does not bound decompressed data.
    """

    def failure(reason: str) -> ContentResult:
        return ContentResult(None, (), False, False, reason)

    if path.suffix.lower() != ".pdf":
        return failure("Content inspection requires a PDF file.")
    patterns: dict[str, re.Pattern[str]] = {}
    for registered in courses:
        code = normalize_course(registered)
        parts = re.fullmatch(r"([A-Z]+)([0-9]+)([A-Z]?)", code)
        assert parts is not None
        pattern = r"[\s-]*".join(re.escape(p) for p in parts.groups() if p)
        # Also exclude a spaced suffix when matching an unsuffixed code.
        suffix_guard = r"(?![\s-]*[A-Z]\b)" if not parts[3] else ""
        patterns[code] = re.compile(
            rf"(?<!\w){pattern}(?!\w){suffix_guard}", re.IGNORECASE
        )

    # Parser diagnostics may include document data; suppress library logs locally.
    def suppress(record: logging.LogRecord) -> bool:
        return False

    loggers = [
        logging.getLogger(name)
        for name in list(logging.Logger.manager.loggerDict)
        if name == "pypdf" or name.startswith("pypdf.")
    ]
    for logger in loggers:
        logger.addFilter(suppress)
    try:
        with os.fdopen(_open_pdf(path), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                return failure(
                    "Source must be a regular file; symlinks are not inspected."
                )
            if info.st_size > MAX_PDF_BYTES:
                return failure("PDF exceeds the 20 MiB inspection limit.")
            reader = PdfReader(stream, strict=True)
            if reader.is_encrypted:
                return failure("Password-protected PDFs are not inspected.")
            if not reader.pages:
                return failure("PDF has no pages.")
            matches: set[str] = set()
            has_text = False
            for index in range(min(MAX_PAGES, len(reader.pages))):
                text = reader.pages[index].extract_text() or ""
                has_text |= bool(text.strip())
                matches.update(
                    code for code, pattern in patterns.items() if pattern.search(text)
                )
            del reader
        ordered = tuple(sorted(matches))
        ambiguous = len(ordered) > 1
        return ContentResult(
            ordered[0] if len(ordered) == 1 else None,
            ordered,
            True,
            ambiguous,
            "Multiple registered courses found: " + ", ".join(ordered) + "."
            if ambiguous
            else "Registered course detected in PDF content."
            if ordered
            else "PDF has no extractable text in the inspected pages."
            if not has_text
            else "No registered course found in the first three PDF pages.",
        )
    except Exception:  # noqa: BLE001 - untrusted PDF parsers can raise arbitrary errors
        # Malformed PDF object graphs can raise errors beyond PdfReadError.
        # Never report parser exception strings, which may expose document text.
        return failure(
            "PDF inspection failed: missing, inaccessible, symlinked, or invalid PDF."
        )
    finally:
        for logger in loggers:
            logger.removeFilter(suppress)
