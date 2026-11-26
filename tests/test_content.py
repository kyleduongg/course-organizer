"""Synthetic PDFs only: genuine extraction plus controlled failure cases."""

from pathlib import Path
from unittest.mock import patch

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from typer.testing import CliRunner

from course_organizer.classifier import classify
from course_organizer.cli import app
from course_organizer.config import Config
from course_organizer.content import MAX_PDF_BYTES, detect_pdf_course
from course_organizer.file_classifier import DetectionSource, classify_file
from course_organizer.naming import generate_destination

COURSES = ["COGS109", "DSC140A", "PSY111"]


def make_pdf(path: Path, texts: list[str], *, password: str | None = None) -> Path:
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
    if password:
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
