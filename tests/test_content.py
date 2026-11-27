"""Synthetic document fixtures for extraction and PDF course inspection."""

import logging
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from typer.testing import CliRunner

from course_organizer import content
from course_organizer.classifier import classify
from course_organizer.cli import app
from course_organizer.config import Config
from course_organizer.content import (
    MAX_DOCUMENT_BYTES,
    MAX_EXTRACTED_CHARACTERS,
    MAX_METADATA_CHARACTERS,
    MAX_PDF_BYTES,
    MAX_SAMPLED_PAGES,
    MAX_TEXT_READ_BYTES,
    DocumentFormat,
    DocumentMetadata,
    ExtractionStatus,
    detect_pdf_course,
    extract_document,
    normalize_document_text,
)
from course_organizer.file_classifier import DetectionSource, classify_file
from course_organizer.naming import generate_destination

COURSES = ["COGS109", "DSC140A", "PSY111"]


def make_pdf(
    path: Path,
    texts: list[str],
    *,
    password: str | None = None,
    metadata: dict[str, str] | None = None,
    attachment_size: int = 0,
) -> Path:
    writer = PdfWriter()
    for text in texts:
        page = writer.add_blank_page(width=612, height=792)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject(
                    {NameObject("/F1"): writer._add_object(font)}
                )
            }
        )
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 50 700 Td ({text}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    if metadata:
        writer.add_metadata(metadata)
    if attachment_size:
        writer.add_attachment("synthetic-padding.bin", bytes(attachment_size))
    if password is not None:
        writer.encrypt(password)
    writer.write(path)
    return path


@pytest.mark.parametrize(
    "text,expected",
    [
        ("COGS109", "COGS109"),
        ("cogs 109", "COGS109"),
        ("COGS-109", "COGS109"),
        ("DSC140A", "DSC140A"),
        ("dsc 140a", "DSC140A"),
        ("DSC 140 A", "DSC140A"),
        ("PSY 111", "PSY111"),
        ("COGS109 COGS 109", "COGS109"),
        ("MATH18", None),
        ("XCOGS109 COGS1090 COGS109A", None),
        ("COGS 109 A", None),
        ("DSC140AB DSC140", None),
    ],
)
def test_genuine_extraction(tmp_path: Path, text: str, expected: str | None) -> None:
    path = make_pdf(tmp_path / "lec22.pdf", [text])
    original = path.read_bytes()
    result = detect_pdf_course(path, COURSES)
    assert result.extraction_succeeded
    assert result.course_code == expected
    assert path.read_bytes() == original


def test_multiple_and_page_limit(tmp_path: Path) -> None:
    path = make_pdf(tmp_path / "lec22.pdf", ["COGS109", "COGS109", "COGS109", "PSY111"])
    assert detect_pdf_course(path, COURSES).matches == ("COGS109",)
    make_pdf(path, ["COGS109", "PSY111"])
    result = detect_pdf_course(path, COURSES)
    assert result.ambiguous and result.course_code is None
    assert result.matches == ("COGS109", "PSY111")


@pytest.mark.parametrize(
    "mode", ["missing", "malformed", "encrypted", "empty", "blank", "nonpdf"]
)
def test_unusable(tmp_path: Path, mode: str) -> None:
    path = tmp_path / "lec22.pdf"
    if mode == "malformed":
        path.write_bytes(b"%PDF-1.7\ninvalid")
    elif mode == "encrypted":
        make_pdf(path, ["COGS109"], password="secret")
    elif mode == "empty":
        make_pdf(path, [])
    elif mode == "blank":
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.write(path)
    elif mode == "nonpdf":
        path = make_pdf(tmp_path / "lec22.txt", ["COGS109"])
    result = detect_pdf_course(path, COURSES)
    assert result.course_code is None
    assert result.explanation
    assert result.extraction_succeeded == (mode == "blank")


def test_size_and_symlinks(tmp_path: Path) -> None:
    path = make_pdf(tmp_path / "lec22.pdf", ["COGS109"])
    link = tmp_path / "link.pdf"
    link.symlink_to(path)
    parent = tmp_path / "alias"
    parent.symlink_to(tmp_path, target_is_directory=True)
    for source in [link, parent / path.name]:
        assert not detect_pdf_course(source, COURSES).extraction_succeeded
    with path.open("ab") as stream:
        stream.truncate(MAX_PDF_BYTES + 1)
    with patch("course_organizer.content.PdfReader") as reader:
        assert "20 MiB" in detect_pdf_course(path, COURSES).explanation
        reader.assert_not_called()


@pytest.mark.parametrize("error", [PermissionError, ValueError, RuntimeError])
def test_failures(tmp_path: Path, error: type[Exception]) -> None:
    path = make_pdf(tmp_path / "lec22.pdf", ["COGS109"])
    with patch("course_organizer.content.PdfReader", side_effect=error("private text")):
        result = detect_pdf_course(path, COURSES)
    assert not result.extraction_succeeded and result.matches == ()
    assert "private text" not in result.explanation


def test_partial_extraction_failure_discards_matches(tmp_path: Path) -> None:
    path = make_pdf(tmp_path / "lec22.pdf", ["COGS109", "PSY111"])
    with patch(
        "pypdf._page.PageObject.extract_text",
        side_effect=["COGS109", ValueError("invalid")],
    ):
        assert detect_pdf_course(path, COURSES).matches == ()


@pytest.mark.parametrize(
    "name,complete",
    [
        ("lec22.pdf", True),
        ("Homework 8.pdf", True),
        ("Lecture5.pdf", True),
        ("lecture.pdf", False),
        ("unknown.pdf", False),
        ("lec22.exe", False),
    ],
)
def test_completeness(tmp_path: Path, name: str, complete: bool) -> None:
    path = make_pdf(tmp_path / name, ["COGS109"])
    base = classify(path, COURSES)
    result = classify_file(path, COURSES, inspect_content=True).classification
    assert result.complete == complete
    assert (
        result.material_type,
        result.material_number,
        result.extension,
        result.original_filename,
    ) == (
        base.material_type,
        base.material_number,
        base.extension,
        base.original_filename,
    )
    assert classify_file(path, COURSES).classification == base


@pytest.mark.parametrize(
    "name,text",
    [
        ("COGS109_lec22.pdf", "PSY111"),
        ("COGS109_PSY111_lec22.pdf", "COGS109"),
        ("lec22.pdf", "COGS109 PSY111"),
    ],
)
def test_conflicts(tmp_path: Path, name: str, text: str) -> None:
    result = classify_file(
        make_pdf(tmp_path / name, [text]), COURSES, inspect_content=True
    )
    assert result.detection_source is DetectionSource.AMBIGUOUS
    assert not result.classification.complete
    assert result.classification.course_code is None


@pytest.mark.parametrize("command", ["classify", "preview"])
def test_cli_content(tmp_path: Path, isolated_config: Path, command: str) -> None:
    runner = CliRunner()
    assert (
        runner.invoke(
            app,
            ["init", "--quarter", "fall2026", "--destination", str(tmp_path / "out")],
        ).exit_code
        == 0
    )
    assert runner.invoke(app, ["course", "add", "COGS109"]).exit_code == 0
    path = make_pdf(tmp_path / "lec22.pdf", ["COGS 109"])
    original, settings = path.read_bytes(), isolated_config.read_bytes()
    plain = runner.invoke(app, [command, str(path)], terminal_width=220)
    assert "Unresolved" in plain.output
    result = runner.invoke(
        app, [command, str(path), "--inspect-content"], terminal_width=220
    )
    assert result.exit_code == 0, result.output
    for value in [
        "COGS109",
        "Lecture slides",
        "22",
        "PDF content",
        "No files have been modified.",
    ]:
        assert value in result.output
    if command == "preview":
        assert "fall2026/COGS109/Lectures/Lecture22/slides.pdf" in result.output
    classification = classify_file(path, COURSES, inspect_content=True).classification
    proposal = generate_destination(
        classification, Config("fall2026", tmp_path / "out", COURSES)
    )
    assert (
        str(proposal.relative_destination)
        == "fall2026/COGS109/Lectures/Lecture22/slides.pdf"
    )
    assert path.read_bytes() == original and isolated_config.read_bytes() == settings
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("command", ["classify", "preview"])
def test_pdf_detection_uses_active_quarter(tmp_path: Path, command: str) -> None:
    runner = CliRunner()
    path = make_pdf(tmp_path / "lec01.pdf", ["COGS 109 and DSC 180B"])
    for args in [
        ["init", "--quarter", "fall2026", "--destination", str(tmp_path / "out")],
        ["course", "add", "COGS109"],
        ["quarter", "new", "winter2027"],
    ]:
        assert runner.invoke(app, args).exit_code == 0
    args = [command, str(path), "--inspect-content"]
    empty = runner.invoke(app, args, terminal_width=220)
    assert empty.exit_code == 0
    assert "Unresolved" in empty.output
    assert runner.invoke(app, ["course", "add", "DSC180B"]).exit_code == 0
    for quarter, active, inactive in [
        ("winter2027", "DSC180B", "COGS109"),
        ("fall2026", "COGS109", "DSC180B"),
    ]:
        assert runner.invoke(app, ["quarter", "set", quarter]).exit_code == 0
        result = runner.invoke(app, args, terminal_width=220)
        assert result.exit_code == 0
        assert "PDF content" in result.output
        assert active in result.output
        assert inactive not in result.output
        if command == "preview":
            assert f"{quarter}/{active}/Lectures/Lecture01/slides.pdf" in result.output


def test_image_only_pdf(tmp_path: Path) -> None:
    from pypdf.generic import NumberObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=100, height=100)
    image = DecodedStreamObject()
    image.set_data(b"\x00\x00\x00")
    image.update(
        {
            NameObject("/Type"): NameObject("/XObject"),
            NameObject("/Subtype"): NameObject("/Image"),
            NameObject("/Width"): NumberObject(1),
            NameObject("/Height"): NumberObject(1),
            NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
            NameObject("/BitsPerComponent"): NumberObject(8),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/XObject"): DictionaryObject(
                {NameObject("/Im0"): writer._add_object(image)}
            )
        }
    )
    stream = DecodedStreamObject()
    stream.set_data(b"q 100 0 0 100 0 0 cm /Im0 Do Q")
    page[NameObject("/Contents")] = writer._add_object(stream)
    path = tmp_path / "lec22.pdf"
    writer.write(path)
    result = detect_pdf_course(path, COURSES)
    assert result.extraction_succeeded
    assert result.course_code is None
    assert "no extractable text" in result.explanation
    extracted = extract_document(path)
    assert extracted.status is ExtractionStatus.NO_TEXT
    assert extracted.page_count == extracted.pages_inspected == 1
    assert not extracted.incomplete


def test_open_permission_error(tmp_path: Path) -> None:
    with patch("course_organizer.content.os.open", side_effect=PermissionError):
        result = detect_pdf_course(tmp_path / "lec22.pdf", COURSES)
    assert not result.extraction_succeeded


def test_filename_retained_on_extraction_failure(tmp_path: Path) -> None:
    path = tmp_path / "COGS109_lec22.pdf"
    result = classify_file(path, COURSES, inspect_content=True)
    assert result.classification == classify(path, COURSES)
    assert result.detection_source is DetectionSource.FILENAME
    assert "failed" in result.explanation


def test_inspection_disabled_never_opens(tmp_path: Path) -> None:
    with patch("course_organizer.file_classifier.detect_pdf_course") as detector:
        classify_file(tmp_path / "lec22.pdf", COURSES)
        detector.assert_not_called()


@pytest.mark.parametrize("command", ["classify", "preview"])
def test_cli_missing_pdf(tmp_path: Path, command: str) -> None:
    runner = CliRunner()
    runner.invoke(
        app, ["init", "--quarter", "fall2026", "--destination", str(tmp_path / "out")]
    )
    result = runner.invoke(
        app,
        [command, str(tmp_path / "lec22.pdf"), "--inspect-content"],
        terminal_width=220,
    )
    assert result.exit_code == 0
    assert "failed" in result.output
    assert "Unresolved" in result.output


@pytest.mark.parametrize(
    "extension,file_format",
    [
        (".TXT", DocumentFormat.TEXT),
        (".md", DocumentFormat.MARKDOWN),
        (".markdown", DocumentFormat.MARKDOWN),
    ],
)
def test_extract_text_preserves_structure(
    tmp_path: Path, extension: str, file_format: DocumentFormat
) -> None:
    path = tmp_path / ("notes" + extension)
    raw = "\ufeff# Chapter 2 — SYN123\r\n\r\nQ: 1. What is a cafe\u0301?  \rA: See x² ≥ 10.\r\n\t- Detail\r\n"
    original = raw.encode("utf-8")
    path.write_bytes(original)
    before = path.stat()
    result = extract_document(str(path))
    assert result.status is ExtractionStatus.SUCCESS
    assert result.file_format is file_format
    assert (
        result.text
        == "# Chapter 2 — SYN123\n\nQ: 1. What is a café?  \nA: See x² ≥ 10.\n\t- Detail\n"
    )
    assert normalize_document_text(result.text) == result.text
    assert extract_document(path) == result
    assert result.metadata == DocumentMetadata()
    assert result.page_count is None and result.pages_inspected == 0
    assert not result.truncated and not result.incomplete
    assert path.read_bytes() == original
    assert path.stat().st_mtime_ns == before.st_mtime_ns
    assert path.stat().st_ctime_ns == before.st_ctime_ns
    assert list(tmp_path.iterdir()) == [path]


def test_extract_pdf_metadata_and_text(tmp_path: Path) -> None:
    path = make_pdf(
        tmp_path / "handout.PDF",
        ["Chapter 3: Synthetic Methods", "Q: How many? A: 42."],
        metadata={
            "/Title": "  Synthetic Cafe\u0301  ",
            "/Author": "Example Author",
            "/Subject": "Example subject",
            "/Keywords": "methods, examples",
        },
    )
    original = path.read_bytes()
    result = extract_document(path)
    assert result.status is ExtractionStatus.SUCCESS
    assert result.file_format is DocumentFormat.PDF
    assert result.text == "Chapter 3: Synthetic Methods\n\nQ: How many? A: 42."
    assert result.metadata == DocumentMetadata(
        "Synthetic Café", "Example Author", "Example subject", "methods, examples"
    )
    assert result.page_count == 2 and result.inspected_pages == (1, 2)
    assert result.pages_inspected == 2
    assert not result.incomplete and not result.truncated
    assert extract_document(path) == result
    assert "Synthetic" not in repr(result)
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def test_extract_long_pdf(tmp_path: Path) -> None:
    path = make_pdf(tmp_path / "long.pdf", [f"Page marker {n}" for n in range(1, 51)])
    result = extract_document(path)
    assert result.status is ExtractionStatus.SUCCESS
    assert result.page_count == 50 and result.pages_inspected == MAX_SAMPLED_PAGES
    assert result.inspected_pages == (1, 2, 3, 4, 5, 6, 14, 23, 31, 40, 49, 50)
    assert result.text.split("\n\n") == [
        f"Page marker {n}" for n in result.inspected_pages
    ]
    assert result.incomplete and result.truncated
    assert extract_document(path) == result


def test_pdf_sampling_does_not_expand_classifier_inspection(tmp_path: Path) -> None:
    path = make_pdf(tmp_path / "lecture12.pdf", ["Introduction"] * 3 + ["SYN123"])
    assert "SYN123" in extract_document(path).text
    assert detect_pdf_course(path, ["SYN123"]).matches == ()
    assert classify_file(
        path, ["SYN123"], inspect_content=True
    ).classification == classify(path, ["SYN123"])


def test_extract_pdf_character_limits(tmp_path: Path) -> None:
    path = make_pdf(
        tmp_path / "large.pdf",
        ["First", "Last"],
        metadata={"/Title": "T" * (MAX_METADATA_CHARACTERS + 1)},
    )
    with patch(
        "pypdf._page.PageObject.extract_text",
        side_effect=["a" * MAX_EXTRACTED_CHARACTERS, "Last"],
    ):
        result = extract_document(path)
    assert result.truncated and result.incomplete
    assert len(result.text) <= MAX_EXTRACTED_CHARACTERS
    assert result.text.endswith("\n\nLast")
    assert result.metadata.title == "T" * MAX_METADATA_CHARACTERS
    assert result.inspected_pages == (1, 2)


def test_extract_text_character_limit(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_bytes(b"x" * MAX_EXTRACTED_CHARACTERS)
    assert not extract_document(path).truncated
    with path.open("ab") as stream:
        stream.write(b"y")
    result = extract_document(path)
    assert result.text == "x" * MAX_EXTRACTED_CHARACTERS
    assert result.truncated and result.incomplete


def test_extract_text_byte_limit_handles_split_utf8(tmp_path: Path) -> None:
    path = tmp_path / "notes.md"
    # Put the first byte of a multibyte character at the read boundary.
    prefix = b"Heading\r\n" + b"\r" * (MAX_TEXT_READ_BYTES - 10)
    path.write_bytes(prefix + "é".encode() + b"\xff")
    with patch.object(content, "_extract_text", wraps=content._extract_text) as reader:
        result = extract_document(path)
    data = reader.call_args.args[0]
    assert len(data) == MAX_TEXT_READ_BYTES
    assert data.endswith(b"\xc3")
    assert result.status is ExtractionStatus.SUCCESS
    assert result.truncated and result.incomplete
    path.write_bytes(prefix + b"\xc3")
    assert extract_document(path).status is ExtractionStatus.INVALID_ENCODING


@pytest.mark.parametrize("extension", [".txt", ".pdf"])
def test_extract_rejects_oversized_files(tmp_path: Path, extension: str) -> None:
    path = tmp_path / ("oversized" + extension)
    with path.open("wb") as stream:
        stream.truncate(MAX_DOCUMENT_BYTES + 1)
    with patch.object(content, "open_regular_candidate") as open_candidate:
        result = extract_document(path)
    open_candidate.assert_not_called()
    assert result.status is ExtractionStatus.TOO_LARGE
    assert result.incomplete and not result.text


@pytest.mark.parametrize(
    "name,data,status",
    [
        ("unsupported.bin", b"text", ExtractionStatus.UNSUPPORTED),
        ("invalid.md", b"valid prefix\n\xff", ExtractionStatus.INVALID_ENCODING),
        ("empty.txt", b"", ExtractionStatus.NO_TEXT),
        ("blank.md", b"\xef\xbb\xbf \r\n\t", ExtractionStatus.NO_TEXT),
        ("broken.pdf", b"%PDF-1.7\ninvalid", ExtractionStatus.INVALID_PDF),
    ],
)
def test_extract_unsuitable_documents(
    tmp_path: Path, name: str, data: bytes, status: ExtractionStatus
) -> None:
    path = tmp_path / name
    path.write_bytes(data)
    result = extract_document(path)
    assert result.status is status
    assert result.explanation
    assert not result.text
    assert result.incomplete == (status is not ExtractionStatus.NO_TEXT)
    assert (result.file_format is None) == (status is ExtractionStatus.UNSUPPORTED)


def test_extract_zero_page_pdf(tmp_path: Path) -> None:
    result = extract_document(make_pdf(tmp_path / "empty.pdf", []))
    assert result.status is ExtractionStatus.NO_TEXT
    assert result.page_count == result.pages_inspected == 0
    assert not result.incomplete


@pytest.mark.parametrize("password", ["secret", ""])
def test_extract_encrypted_pdf(tmp_path: Path, password: str) -> None:
    path = make_pdf(tmp_path / "encrypted.pdf", ["Private"], password=password)
    result = extract_document(path)
    assert result.status is ExtractionStatus.ENCRYPTED
    assert result.incomplete and not result.text
    assert result.page_count is None and result.pages_inspected == 0


def test_extract_pdf_warning_is_sanitized(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = make_pdf(tmp_path / "warning.pdf", ["Example"])

    def warn() -> str:
        logging.getLogger("pypdf._reader").warning("private parser message")
        return "Example"

    with patch("pypdf._page.PageObject.extract_text", side_effect=warn):
        result = extract_document(path)
    assert result.status is ExtractionStatus.SUCCESS and result.text == "Example"
    assert result.incomplete and not result.truncated
    assert result.explanation == "PDF parser reported warnings."
    assert "private parser message" not in caplog.text
    logging.getLogger("pypdf._reader").warning("outside extraction")
    assert "outside extraction" in caplog.text


def test_extract_pdf_page_failure_discards_partial_text(tmp_path: Path) -> None:
    path = make_pdf(tmp_path / "broken.pdf", ["First", "Second"])
    with patch(
        "pypdf._page.PageObject.extract_text",
        side_effect=["First", ValueError("private parser message")],
    ):
        result = extract_document(path)
    assert result.status is ExtractionStatus.INVALID_PDF
    assert result.page_count == 2 and result.inspected_pages == (1,)
    assert result.incomplete and not result.text
    assert "private" not in (result.explanation or "")


def test_extract_missing_or_inaccessible(tmp_path: Path) -> None:
    path = tmp_path / "missing.txt"
    assert extract_document(path).status is ExtractionStatus.UNAVAILABLE
    path.write_text("Example", encoding="utf-8")
    with patch.object(content, "open_regular_candidate", side_effect=PermissionError):
        assert extract_document(path).status is ExtractionStatus.UNAVAILABLE


def test_extract_rejects_unsafe_paths(tmp_path: Path) -> None:
    path = tmp_path / "sample.txt"
    path.write_text("Example", encoding="utf-8")
    link = tmp_path / "link.txt"
    link.symlink_to(path)
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    folder = tmp_path / "folder.txt"
    folder.mkdir()
    fifo = tmp_path / "pipe.txt"
    os.mkfifo(fifo)
    for source in (
        link,
        alias / path.name,
        folder,
        fifo,
        folder / ".." / path.name,
        tmp_path / "invalid\0.txt",
    ):
        result = extract_document(source)
        assert result.status is ExtractionStatus.UNSAFE_PATH
        assert not result.text


def test_extract_rejects_file_replaced_at_open(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_text("Original", encoding="utf-8")
    open_candidate = content.open_regular_candidate

    def replace_at_open(parent: int, name: str) -> int:
        replacement = tmp_path / "replacement"
        replacement.write_text("Replaced", encoding="utf-8")
        replacement.replace(path)
        return open_candidate(parent, name)

    with (
        patch.object(content, "open_regular_candidate", side_effect=replace_at_open),
        patch.object(content, "_extract_text") as parser,
    ):
        result = extract_document(path)
    assert result.status is ExtractionStatus.CHANGED
    parser.assert_not_called()


@pytest.mark.parametrize("change", ["edit", "replace", "unlink", "parent"])
def test_extract_discards_results_when_source_changes(
    tmp_path: Path, change: str
) -> None:
    parent = tmp_path / "source"
    parent.mkdir()
    path = parent / "notes.txt"
    path.write_text("Original", encoding="utf-8")
    extract_text = content._extract_text

    def change_source(
        data: bytes, initial: content.ExtractionResult, max_characters: int
    ) -> content.ExtractionResult:
        if change == "edit":
            path.write_text("Modified", encoding="utf-8")
        elif change == "replace":
            replacement = parent / "replacement"
            replacement.write_bytes(data)
            replacement.replace(path)
        elif change == "unlink":
            path.unlink()
        else:
            parent.rename(tmp_path / "moved")
        return extract_text(data, initial, max_characters)

    with patch.object(content, "_extract_text", side_effect=change_source):
        result = extract_document(path)
    assert result.status is ExtractionStatus.CHANGED
    assert result.incomplete and not result.text
