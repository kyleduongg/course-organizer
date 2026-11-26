# Course Organizer

A Python 3.11 CLI for configuring academic quarters and courses and classifying
academic filenames, with optional local PDF text detection. Academic files are
never changed; file movement is not implemented.

## Usage

Install dependencies with `uv sync`, then run:

```bash
uv run course-organizer --help
uv run course-organizer --version
uv run course-organizer init --quarter fall2026 --destination ~/Academic
uv run course-organizer course add DSC140A
uv run course-organizer course add 'cogs 109'
uv run course-organizer course list
uv run course-organizer course remove DSC140A
uv run course-organizer quarter new winter2027
uv run course-organizer course add DSC180B
uv run course-organizer quarter list
uv run course-organizer quarter set fall2026
uv run course-organizer config show
```

Quarters use a lowercase season (`fall`, `winter`, `spring`, or `summer`) followed
by exactly four digits. Course codes contain department letters, a course number,
and an optional letter suffix, such as `DSC140A`, `COGS109`, `PSY111`, or `MATH18`.
Course codes are converted to uppercase with whitespace removed. Repeated course
registrations and removal of unregistered courses leave settings unchanged.

Settings are stored in `~/.course-organizer/config.json`. Set
`COURSE_ORGANIZER_CONFIG` to use a different JSON file. Destination paths expand
`~` and are saved as absolute paths; the destination directory is not created.
Each quarter has its own course list, and all quarters share one destination.
`quarter new` creates and activates an empty quarter. It rejects a duplicate
quarter name. `quarter list` shows quarters in calendar order with course counts
and marks the active one. `quarter set` now switches between existing quarters
and restores their registrations. To start a quarter, use `quarter new`.
Courses may be registered in multiple quarters. Course commands, `config show`,
`classify`, and `preview` all use the active quarter, including during PDF
inspection. Preview paths start with the active quarter below the destination.

Existing single-quarter settings are loaded as one registered quarter with
the same destination and courses. Read-only commands leave the original file
byte-for-byte intact. The next configuration change that saves writes schema
version 2, with an active quarter and a course list for each registered quarter.
Malformed settings and unsupported versions produce an error and are preserved.
Running `init` again requires confirmation and replaces all quarters and courses.

### Manual multi-quarter verification

Run from the repository root. This subshell seeds a legacy file in a temporary
directory and checks that reading it preserves its bytes.

```bash
(
  set -e
  scratch=$(mktemp -d)
  trap 'rm -rf -- "$scratch"' EXIT
  export COURSE_ORGANIZER_CONFIG="$scratch/config.json"
  co() { uv run course-organizer "$@"; }
  printf '{"quarter":"fall2026","destination":"%s/Academic","courses":["DSC140A"]}\n' \
    "$scratch" > "$COURSE_ORGANIZER_CONFIG"
  cp "$COURSE_ORGANIZER_CONFIG" "$scratch/legacy.json"
  co config show
  cmp "$scratch/legacy.json" "$COURSE_ORGANIZER_CONFIG"

  co quarter new winter2027
  co course list
  co course add DSC180B
  co quarter list
  co preview DSC180B-Lecture1.pdf
  co quarter set fall2026
  co course list
  co preview DSC140A-Lecture1.pdf
  cat "$COURSE_ORGANIZER_CONFIG"
  test ! -e "$scratch/Academic"
)
```

The new Winter quarter starts empty. After adding DSC180B, the quarter table
shows Fall and Winter in that order, each with one course, and marks Winter
active. Preview proposes `winter2027/DSC180B/Lectures/Lecture01/slides.pdf`.
Switching back restores DSC140A and preview proposes
`fall2026/DSC140A/Lectures/Lecture01/slides.pdf`. The final JSON shows schema
version 2, both quarters, and Fall active.

## Filename classification

```bash
uv run course-organizer classify "DSC140A-Lecture8 (1).pdf"
uv run course-organizer classify "dsc140ahw3(2).pdf"
uv run course-organizer classify "DSC140A_e2_practice_problems.pdf"
uv run course-organizer classify "lec22.pdf"
uv run course-organizer classify "IMG_1234.jpg"
```

The command accepts a filename or path even when it does not exist. It reads only
configuration and uses the basename by default. With `--inspect-content`, it also
reads PDF text as described below. A Rich table shows
the original filename, registered course, material category, number, lowercase
extension, completeness, and an explanation when incomplete. It does not scan,
move, rename, delete, or modify academic files.

Course matching ignores case and accepts spaces, hyphens, underscores, and compact
names such as `dsc140ahw3.pdf`. Multiple distinct registered courses are ambiguous.
Absent or unregistered courses remain unidentified even with one registered course.
Partial codes such as DSC190A do not match DSC190.

Categories include lecture slides, transcripts, homework, homework solutions,
practice exams, exam solutions, exams, flashcards, study guides/cheat sheets,
textbooks, syllabi, projects, and Unknown. Flashcards precede lectures, projects
precede final exams, and contextual solutions precede ordinary homework/exams.
Bare e1/e2 require practice, solution, or exam context; bare solutions are Unknown.
Numbers must follow a material marker; copy and revision suffixes are not used.

Completeness requires exactly one course, a recognized category, an extension,
an allowlisted academic extension,
and a number for lectures, transcripts, homework, or exams (including practice
and solutions). Other categories can be complete without numbers. Unsupported
extensions remain inspectable but make the classification incomplete. No contents
are validated. Missing or conflicting
numbers require review. Unusual abbreviations and naming conventions may remain
Unknown. Completeness is only eligibility for future organization; this command
performs no organization.

## Development

```bash
uv run pytest
uv run mypy src
uv run ruff check .
uv run ruff format --check .
git diff --check
```

Tests override the configuration path with a temporary file and do not change
home-directory configuration. No dependencies beyond the existing project tools
are required for configuration management.

## Read-only destination preview

```bash
uv run course-organizer preview "DSC140A-Lecture8 (1).pdf"
uv run course-organizer preview "DSC190_Final_Project.md"
```

Preview reads configuration and classifies the supplied basename; the file need
not exist. It shows the standardized filename and relative and absolute proposed
destinations. It creates no directories and never moves, renames, deletes, or
opens academic files unless `--inspect-content` is supplied. The multi-quarter verification above previews a lecture in each quarter.

All destinations start with `<destination>/<quarter>/<course>/`. Numbers have at
least two digits, and original extensions are lowercase. Conventions are:

| Material | Path below quarter/course |
| --- | --- |
| Lecture slides | `Lectures/Lecture08/slides.pdf` |
| Lecture transcript | `Lectures/Lecture08/transcript.txt` |
| Homework | `Homework/Homework03/homework.pdf` |
| Homework solutions | `Homework/Homework03/solutions.pdf` |
| Practice exam | `Exams/Exam02/practice.pdf` |
| Exam solutions | `Exams/Exam02/solutions.pdf` |
| Numbered exam | `Exams/Exam02/exam.pdf` |
| Lecture flashcards | `Flashcards/Lecture22.md` |
| Other flashcards | `Flashcards/<meaningful-name>.<extension>` |
| Project | `Projects/Final_Project.md` |
| Textbook | `Textbooks/<meaningful-name>.<extension>` |
| Study guide / cheat sheet | `StudyGuides/<meaningful-name>.<extension>` |
| Syllabus | `Syllabus/syllabus.pdf` |

Named materials retain their original stem, including revision/copy suffixes,
with a leading course code removed. Whitespace becomes underscores; Windows
reserved characters and control characters become underscores. Edge spaces,
dots, and underscores are trimmed, empty names become `material`, and reserved
Windows device names are prefixed with an underscore. Input paths support both
Windows and Linux separators. Generated paths are checked for containment,
including existing symlinks, without creating directories.

The conservative extension allowlist is `.pdf`, `.txt`, `.md`, `.doc`, `.docx`,
`.ppt`, `.pptx`, `.odt`, `.odp`, `.rtf`, `.tex`, `.epub`, `.ipynb`, `.csv`, `.xls`,
`.xlsx`, and `.ods`. Archives, executables, scripts, images, and other extensions
require review. Extension eligibility does not validate file contents.

Incomplete, unknown, or ambiguous classifications receive no destination. Missing
course codes and required numbers are never invented. Unnumbered named materials
retain meaningful names instead of sharing a generic filename. The naming result
retains the full original classification, including revision information.

Collisions and revision handling belong to a later phase. Multiple files can
propose the same destination; this does not imply duplicates or authorize an
overwrite. Scanning, movement, duplicate detection, collision resolution, homework
version management, and undo are not implemented.

## Local PDF content detection (Phase 6)

```bash
uv run course-organizer classify /tmp/demo/lec22.pdf --inspect-content
uv run course-organizer preview /tmp/demo/lec22.pdf --inspect-content
```

Inspection is explicitly opt-in. Without the flag, filename-only behavior remains
unchanged and paths need not exist. With it, pypdf extracts text from at most the
first three pages, matching only registered courses, case-insensitively. Formats
include `COGS109`, `COGS 109`, `COGS-109`, `DSC140A`, `DSC 140A`, `DSC 140 A`,
and `PSY 111`. Conservative boundaries reject partial codes. Repeated mentions of
one course count once. Multiple registered courses, ambiguous filenames, and
filename/content conflicts require manual review and produce no destination.
A filename course remains usable if PDF extraction fails; failures never supply
a guessed course. Material category, number, original name, and extension still
come from the filename. All existing completeness requirements still apply.

Tables show detection source (`Filename`, `PDF content`, `Unresolved`, or
`Ambiguous`) and explanations, including unsuccessful inspection. Both commands
are read-only and state that no files have been modified.

All processing stays local: no AI APIs, network services, or OCR. Extracted text
is transient, is not returned or saved, and parser diagnostics are suppressed
during inspection to avoid leaking document text. No academic files or settings
are changed. Missing, inaccessible, corrupted, empty, encrypted, or textless PDFs
are handled without assigning a course from failed extraction. Scanned/image-only
PDFs need an existing text layer; there is no OCR fallback.

A conservative **20 MiB** input-size limit is checked on the opened regular file
before parsing. Symlinks in the source or its parent components are rejected using
descriptor-relative no-follow opens. Platforms without these facilities fail
closed for content inspection; filename-only operation remains available.
The size and page limits do not bound decompressed memory or parser runtime.
Only the first three pages are considered, so later course references are missed.
A course mention is evidence for a proposal, not proof of document ownership.
Directory scanning, interactive classification, duplicate/version management,
movement, and undo remain deferred.

### Reproducible synthetic verification

From the repository root, this subshell uses only temporary configuration and a
synthetic PDF. It leaves its temporary directory available for inspection.

```bash
(
  scratch=$(mktemp -d)
  export COURSE_ORGANIZER_CONFIG="$scratch/config.json"
  uv run course-organizer init --quarter fall2026 --destination "$scratch/Academic"
  uv run course-organizer course add COGS109
  uv run python - "$scratch/lec22.pdf" <<'PYTHON'
import sys
from pathlib import Path
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

writer = PdfWriter()
page = writer.add_blank_page(width=612, height=792)
font = DictionaryObject({
    NameObject('/Type'): NameObject('/Font'),
    NameObject('/Subtype'): NameObject('/Type1'),
    NameObject('/BaseFont'): NameObject('/Helvetica'),
})
page[NameObject('/Resources')] = DictionaryObject({
    NameObject('/Font'): DictionaryObject({NameObject('/F1'): writer._add_object(font)})
})
stream = DecodedStreamObject()
stream.set_data(b'BT /F1 12 Tf 50 700 Td (COGS 109) Tj ET')
page[NameObject('/Contents')] = writer._add_object(stream)
writer.write(Path(sys.argv[1]))
PYTHON
  uv run course-organizer classify "$scratch/lec22.pdf"
  uv run course-organizer classify "$scratch/lec22.pdf" --inspect-content
  uv run course-organizer preview "$scratch/lec22.pdf" --inspect-content
  test ! -e "$scratch/Academic"
)
```

The first classification has an unresolved course. Inspection shows course
`COGS109`, material type `Lecture slides`, number `22`, and source `PDF content`.
Preview proposes `fall2026/COGS109/Lectures/Lecture22/slides.pdf` without creating it.
For installation directly from GitHub, use
`uv tool install git+https://github.com/<owner>/course-organizer.git` with the
repository's actual owner; pypdf is a declared runtime dependency in the package.
