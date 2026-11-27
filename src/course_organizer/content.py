"""Local, read-only document extraction and legacy PDF course inspection."""

import codecs
import errno
import logging
import os
import re
import stat
import sys
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from io import BytesIO
from pathlib import Path
from threading import get_ident

from pypdf import PdfReader

from course_organizer._compat import StrEnum
from course_organizer.config import normalize_course
from course_organizer.filesystem import (
    FileIdentity,
    directory_fd,
    identity_at,
    open_directory_no_follow,
    open_regular_candidate,
)

MAX_PDF_BYTES = (
    20 * 1024 * 1024
)  # Conservative input limit; not a decoded-memory limit.
MAX_PAGES = 3

MAX_DOCUMENT_BYTES = 50 * 1024 * 1024
MAX_NON_PDF_BYTES = 20 * 1024 * 1024
MAX_TEXT_READ_BYTES = 1024 * 1024
MAX_SAMPLED_PAGES = 12
MAX_EXTRACTED_CHARACTERS = 200_000
MAX_METADATA_CHARACTERS = 1024  # Per PDF metadata field.


class DocumentFormat(StrEnum):
    PDF = "pdf"
    TEXT = "txt"
    MARKDOWN = "md"


class ExtractionStatus(StrEnum):
    SUCCESS = "success"
    NO_TEXT = "no_text"
    UNSUPPORTED = "unsupported"
    TOO_LARGE = "too_large"
    UNSAFE_PATH = "unsafe_path"
    UNAVAILABLE = "unavailable"
    CHANGED = "changed"
    INVALID_ENCODING = "invalid_encoding"
    ENCRYPTED = "encrypted"
    INVALID_PDF = "invalid_pdf"


@dataclass(frozen=True)
class DocumentMetadata:
    title: str | None = None
    author: str | None = None
    subject: str | None = None
    keywords: str | None = None


@dataclass(frozen=True)
class ExtractionResult:
    """In-memory content. Page numbers are one-based and in document order.

    Truncation indicates omitted input, pages, or output characters. Incomplete
    also covers failed extraction and parser warnings. NO_TEXT can be complete
    when all available pages or bytes were inspected. PDF page offsets index
    the sampled pages in the combined text.
    """

    status: ExtractionStatus
    file_format: DocumentFormat | None
    text: str = field(default="", repr=False)
    metadata: DocumentMetadata = field(default_factory=DocumentMetadata, repr=False)
    page_count: int | None = None
    inspected_pages: tuple[int, ...] = ()
    truncated: bool = False
    incomplete: bool = False
    explanation: str | None = None
    page_starts: tuple[int, ...] = ()

    @property
    def pages_inspected(self) -> int:
        return len(self.inspected_pages)


def normalize_document_text(text: str) -> str:
    """Normalize canonical Unicode and line endings while preserving layout."""
    return unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))


def _extract_text(
    data: bytes, result: ExtractionResult, max_characters: int
) -> ExtractionResult:
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    try:
        text = decoder.decode(data, final=not result.truncated)
    except UnicodeDecodeError:
        return replace(
            result,
            status=ExtractionStatus.INVALID_ENCODING,
            incomplete=True,
            explanation="Text is not valid UTF-8 in the inspected bytes.",
        )
    text = normalize_document_text(text)
    truncated = result.truncated or len(text) > max_characters
    return _with_text(result, text[:max_characters], truncated)


def _with_text(
    result: ExtractionResult, text: str, truncated: bool
) -> ExtractionResult:
    has_text = bool(text.strip())
    return replace(
        result,
        status=ExtractionStatus.SUCCESS if has_text else ExtractionStatus.NO_TEXT,
        text=text if has_text else "",
        page_starts=result.page_starts if has_text else (),
        truncated=truncated,
        incomplete=truncated or result.incomplete,
        explanation=result.explanation
        or (None if has_text else "No extractable text found."),
    )


def _sample_pdf_pages(count: int) -> tuple[int, ...]:
    if count <= MAX_SAMPLED_PAGES:
        return tuple(range(count))
    # Preserve front matter and back matter while sampling through the body.
    front = 5
    distributed = MAX_SAMPLED_PAGES - front - 2
    return (
        *range(front),
        *(
            front + slot * (count - front - 2) // distributed
            for slot in range(distributed)
        ),
        count - 2,
        count - 1,
    )


def _extract_pdf(
    data: bytes, result: ExtractionResult, max_characters: int
) -> ExtractionResult:
    warned = False
    thread = get_ident()

    def suppress(record: logging.LogRecord) -> bool:
        nonlocal warned
        if get_ident() != thread:
            return True
        warned |= record.levelno >= logging.WARNING
        return False

    # pypdf passes module names as logger sources. Register filters before
    # parsing, including on imported modules whose loggers are created lazily.
    logger_names = set(sys.modules.copy()) | set(
        logging.Logger.manager.loggerDict.copy()
    )
    loggers = [
        logging.getLogger(name)
        for name in logger_names
        if name == "pypdf" or name.startswith("pypdf.")
    ]
    for logger in loggers:
        logger.addFilter(suppress)
    inspected: list[int] = []
    try:
        reader = PdfReader(BytesIO(data), strict=True)
        if reader.is_encrypted:
            return replace(
                result,
                status=ExtractionStatus.ENCRYPTED,
                incomplete=True,
                explanation="Encrypted PDFs are not inspected.",
            )
        count = len(reader.pages)
        result = replace(result, page_count=count)
        info = reader.metadata
        fields = DocumentMetadata()
        metadata = {}
        truncated = count > MAX_SAMPLED_PAGES
        if info is not None:
            for name in ("title", "author", "subject", "keywords"):
                value = getattr(info, name)
                if isinstance(value, str):
                    value = normalize_document_text(value).strip()
                    truncated |= len(value) > MAX_METADATA_CHARACTERS
                    metadata[name] = value[:MAX_METADATA_CHARACTERS] or None
            fields = DocumentMetadata(**metadata)
        result = replace(result, metadata=fields)

        indices = _sample_pdf_pages(count)
        separator = "\n\n"
        # Reserve space for every sampled page so a large introductory page
        # cannot consume the budget for the rest of the document.
        budget = max_characters - len(separator) * max(0, len(indices) - 1)
        budget //= max(1, len(indices))
        pages: list[str] = []
        page_starts = []
        offset = 0
        for index in indices:
            text = normalize_document_text(reader.pages[index].extract_text() or "")
            inspected.append(index + 1)
            truncated |= len(text) > budget
            page_starts.append(offset)
            pages.append(text[:budget].strip("\n"))
            offset += len(pages[-1]) + len(separator)
        result = replace(
            result,
            inspected_pages=tuple(inspected),
            page_starts=tuple(page_starts),
            incomplete=warned,
            explanation="PDF parser reported warnings." if warned else None,
        )
        return _with_text(result, separator.join(pages), truncated)
    except Exception:  # noqa: BLE001 - malformed PDFs can raise arbitrary parser errors
        return replace(
            result,
            status=ExtractionStatus.INVALID_PDF,
            inspected_pages=tuple(inspected),
            incomplete=True,
            explanation="PDF could not be parsed or its text could not be extracted.",
        )
    finally:
        for logger in loggers:
            logger.removeFilter(suppress)


_DOCUMENT_EXTENSIONS = {
    ".pdf": DocumentFormat.PDF,
    ".txt": DocumentFormat.TEXT,
    ".md": DocumentFormat.MARKDOWN,
    ".markdown": DocumentFormat.MARKDOWN,
}


def document_format(path: Path) -> DocumentFormat | None:
    """Return the supported format for a filename extension."""
    return _DOCUMENT_EXTENSIONS.get(path.suffix.lower())


def document_byte_limit(file_format: DocumentFormat) -> int:
    return (
        MAX_DOCUMENT_BYTES if file_format is DocumentFormat.PDF else MAX_NON_PDF_BYTES
    )


def extract_document(
    path: str | Path,
    *,
    expected_identity: FileIdentity | None = None,
    max_characters: int = MAX_EXTRACTED_CHARACTERS,
) -> ExtractionResult:
    """Extract PDF, UTF-8 TXT, or UTF-8 Markdown by case-insensitive extension.

    When supplied, require the file to match the caller's identity snapshot.
    Reject PDFs above 50 MiB and other files above 20 MiB. Read at most 1 MiB
    from text files and inspect at most 12 PDF pages. The character cap may be lowered to 24 or more.
    Return up to 200,000 text characters plus four PDF
    metadata fields of at most 1,024 characters each. PDF parsing runs in
    process: these limits do not bound pypdf's decoded memory, page tree
    traversal, or CPU time. Reads may update filesystem access times.
    """
    if not 2 * MAX_SAMPLED_PAGES <= max_characters <= MAX_EXTRACTED_CHARACTERS:
        raise ValueError("Character limit is outside the supported extraction range.")
    path = Path(path)
    file_format = document_format(path)

    def failure(status: ExtractionStatus, reason: str) -> ExtractionResult:
        return ExtractionResult(
            status, file_format, incomplete=True, explanation=reason
        )

    if file_format is None:
        return failure(
            ExtractionStatus.UNSUPPORTED, "Document extension is unsupported."
        )
    if (
        ".." in path.parts
        or "\0" in str(path)
        or not all(
            hasattr(os, flag) for flag in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK")
        )
        or not {os.open, os.stat} <= os.supports_dir_fd
        or os.stat not in os.supports_follow_symlinks
    ):
        return failure(
            ExtractionStatus.UNSAFE_PATH, "Safe opening is unavailable for this path."
        )

    try:
        path = path.absolute()
        with directory_fd(path.parent) as parent:
            before = identity_at(parent, path.name)
            if not stat.S_ISREG(before.mode):
                return failure(
                    ExtractionStatus.UNSAFE_PATH, "Source must be a regular file."
                )
            changed = failure(
                ExtractionStatus.CHANGED, "Source changed during extraction."
            )
            if expected_identity is not None and before != expected_identity:
                return changed
            byte_limit = document_byte_limit(file_format)
            if before.size > byte_limit:
                return failure(
                    ExtractionStatus.TOO_LARGE,
                    f"Source exceeds the {byte_limit // (1024 * 1024)} MiB file limit.",
                )
            with os.fdopen(
                open_regular_candidate(parent, path.name), "rb", buffering=0
            ) as stream:
                if FileIdentity.from_stat(os.fstat(stream.fileno())) != before:
                    return changed
                is_pdf = file_format is DocumentFormat.PDF
                read_size = (
                    before.size if is_pdf else min(before.size, MAX_TEXT_READ_BYTES)
                )
                data = stream.read(read_size) or b""
                if len(data) != read_size:
                    return changed
                initial = ExtractionResult(
                    ExtractionStatus.SUCCESS,
                    file_format,
                    truncated=len(data) < before.size,
                )
                result = (
                    _extract_pdf(data, initial, max_characters)
                    if is_pdf
                    else _extract_text(data, initial, max_characters)
                )
                if FileIdentity.from_stat(os.fstat(stream.fileno())) != before:
                    return changed
                try:
                    with directory_fd(path.parent) as current_parent:
                        if identity_at(current_parent, path.name) != before:
                            return changed
                except OSError:
                    return changed
                return result
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            return failure(
                ExtractionStatus.UNSAFE_PATH,
                "Source path contains an unsafe component.",
            )
        return failure(
            ExtractionStatus.UNAVAILABLE, "Source is missing or inaccessible."
        )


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
    directory = open_directory_no_follow(absolute.parent)
    try:
        return os.open(
            absolute.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
        )
    finally:
        os.close(directory)


def detect_pdf_course(
    path: Path, courses: Iterable[str], *, source_fd: int | None = None
) -> ContentResult:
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
        with os.fdopen(
            _open_pdf(path) if source_fd is None else os.dup(source_fd), "rb"
        ) as stream:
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
