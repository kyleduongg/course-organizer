# Course Organizer

A Python 3.11 CLI for configuring academic quarters and courses and classifying
academic files, with directory-wide previews, optional local PDF text detection,
smart local classification recommendations, and file organization and undo
after explicit approval.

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
uv run course-organizer history
uv run course-organizer undo --dry-run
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
`classify`, `preview`, `recommend`, `scan`, and `organize` all use the active quarter,
including during PDF inspection. Preview paths start with the active quarter below the destination.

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
Unknown. A complete classification is eligible for destination preview and
review before movement.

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

Use `scan` to check proposals against each other and the existing destination.
Equal destinations alone do not establish that files contain the same content.

## Directory scan

```bash
uv run course-organizer scan /path/to/source
uv run course-organizer scan /path/to/source --recursive
uv run course-organizer scan /path/to/source --inspect-content
uv run course-organizer scan /path/to/source --recursive --inspect-content
```

The scan lists source-relative paths in deterministic order and shows each
course, material type and number, detection source, and proposed destination
relative to the displayed destination root. It uses filename classification and
only examines files directly in the source directory by default. Use
`--recursive` to include nested directories and `--inspect-content` to inspect
local PDFs under the limits below. A failed PDF inspection can still leave a
complete filename classification with an explanation.

| Status | Meaning |
| --- | --- |
| Ready | Complete classification and a safe proposal with no known collision. |
| Needs review | Evidence is incomplete or ambiguous, such as a missing course or required number. |
| Unsupported | The file extension is outside the academic allowlist. |
| Collision | Another scanned file proposes the same destination, or an existing entry occupies it. |
| Skipped | The path is hidden, excluded, a symbolic link, or a non-regular file. |
| Error | A path is inaccessible or the proposed destination cannot be checked safely. |

The summary counts eligible regular files examined, including those with
unsupported extensions or read errors. Status counts also include excluded paths
and directory errors, so they can add up to more than the number of files examined.

Scans exclude hidden entries, symbolic links, non-regular files, the configured
destination tree, and application settings. When a configuration override is
inside a subdirectory of the source, that subdirectory containing the settings
file is excluded. When the settings file is directly in the source, the file
itself is excluded. Pick an accessible source directory outside the academic
destination and the internal `.course-organizer` directory. Source paths that
pass through symbolic links are rejected.

Collision checks compare destination components case-insensitively, including
existing entries below the configured destination root. A file, directory, or
symbolic link at the proposed filename is a collision. A non-directory or
symbolic-link parent makes the proposal unsafe. All files in a proposed collision
are flagged. A Ready row is a point-in-time preview for later approval. Scanning
creates no directories and leaves file contents and configuration intact.

### Interactive manual classification

```bash
uv run course-organizer scan /path/to/source --interactive
uv run course-organizer scan /path/to/source --inspect-content --interactive
uv run course-organizer scan /path/to/source --recursive --inspect-content --interactive
```

After the automatic scan, interactive review shows each **Needs review** file
with its relative path, current classification, and explanation. Use the
numbered menu to choose a course from the active quarter when course evidence is
missing, ambiguous, or conflicting. A single registered course still requires
an explicit choice. If the active quarter is empty, register a course with
`course-organizer course add COURSE` and run the scan again.

Review keeps detected course, category, and number values when they are usable.
Choose from the numbered material menu when the category is unknown. For a
missing required number, enter an integer from 1 to 999. When prompted for an
optional flashcard number, press Enter to retain a name based on the original
filename. At any prompt, type `s` to skip that file or `q` to stop review. A
skipped or partially answered file keeps its original **Needs review** status.
End-of-input and Ctrl+C during a prompt stop review and show the final preview
with any completed decisions. Redirected input can supply one answer per line.

The final preview identifies manual classifications and shows updated status
counts. Manual proposals use the same destination checks as automatic ones.
When a manual proposal shares a destination with another proposal, both rows
show **Collision**, including a row that was previously **Ready**. Existing
destination entries also cause collisions. Decisions live only in the current
scan result and are discarded when the command exits. All files and settings
remain untouched.

### Interactive scan verification

Run from the repository root in Bash. This example resolves a batch collision
and a missing homework number using temporary files and isolated settings.

```bash
(
  set -eu
  scratch=$(mktemp -d)
  trap 'rm -rf "$scratch"' EXIT
  export COURSE_ORGANIZER_CONFIG="$scratch/settings/config.json"
  co() { uv run course-organizer "$@"; }
  mkdir "$scratch/source"
  printf 'synthetic automatic slides\n' > "$scratch/source/DSC140A lecture 1.txt"
  printf 'synthetic unassigned slides\n' > "$scratch/source/lecture 1.txt"
  printf 'synthetic homework\n' > "$scratch/source/DSC140A homework.txt"
  co init --quarter fall2026 --destination "$scratch/Academic"
  co course add DSC140A
  cp "$COURSE_ORGANIZER_CONFIG" "$scratch/config-before.json"
  cp -R "$scratch/source" "$scratch/source-before"

  co scan "$scratch/source"
  printf '3\n1\n' | co scan "$scratch/source" --interactive
  co scan "$scratch/source"

  diff -r "$scratch/source-before" "$scratch/source"
  cmp "$scratch/config-before.json" "$COURSE_ORGANIZER_CONFIG"
  test ! -e "$scratch/Academic"
)
```

Both automatic previews report one Ready file and two Needs review files. In
the interactive preview, `3` supplies the homework number and `1` selects
DSC140A for the unassigned lecture. The final counts are one Ready file,
two Collisions, and zero Needs review files. To answer at the terminal, run the
interactive command without the `printf` pipe.

### Manual scan verification

Run from the repository root in Bash. This uses the synthetic PDF fixture
generator from the test suite and keeps all files and settings in a temporary
directory.

```bash
(
  set -e
  scratch=$(mktemp -d)
  trap 'rm -r -- "$scratch"' EXIT
  export COURSE_ORGANIZER_CONFIG="$scratch/settings/config.json"
  co() { uv run course-organizer "$@"; }
  mkdir -p "$scratch/source/nested"

  co init --quarter fall2026 --destination "$scratch/Academic"
  co course add DSC140A
  co course add COGS109
  printf '%s\n' 'synthetic slides' > "$scratch/source/DSC140A-Lecture8.md"
  printf '%s\n' 'synthetic alternate slides' > "$scratch/source/DSC140A-Lecture8 (1).md"
  printf '%s\n' 'unsupported extension' > "$scratch/source/photo.jpg"
  PYTHONPATH=tests uv run python - "$scratch/source/nested/lec22.pdf" <<'PYTHON'
import sys
from pathlib import Path

from test_content import make_pdf

make_pdf(Path(sys.argv[1]), ["COGS 109"])
PYTHON
  cp -R "$scratch/source" "$scratch/before"
  cp "$COURSE_ORGANIZER_CONFIG" "$scratch/config-before.json"

  co scan "$scratch/source"
  co scan "$scratch/source" --recursive
  co scan "$scratch/source" --inspect-content
  co scan "$scratch/source" --recursive --inspect-content

  diff -r "$scratch/before" "$scratch/source"
  cmp "$scratch/config-before.json" "$COURSE_ORGANIZER_CONFIG"
  test ! -e "$scratch/Academic"
)
```

The default scan examines three files and shows two Collision rows for
`fall2026/DSC140A/Lectures/Lecture08/slides.md` and one Unsupported row.
Recursion adds `nested/lec22.pdf`. With both flags and safe PDF opening
available, that row changes from Needs review to Ready with course `COGS109`
and detection source `PDF content`. The final checks verify unchanged source
paths, contents, and settings, and confirm the destination was never created.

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

## Duplicate checking

```bash
uv run course-organizer scan /path/to/source --recursive --check-duplicates
uv run course-organizer organize /path/to/source --recursive --check-duplicates --dry-run
```

`--check-duplicates` adds local SHA-256 comparisons to `scan` and `organize`.
The comparison uses the current proposals. With `--interactive`, it runs after
manual classification so that the reviewed destinations determine which files
compete for the same path. It can also report identical content for sources
whose proposed destination is still unresolved.

- **Duplicate** means an existing destination has verified identical content,
  or every source targeting the same path has verified identical content and
  the destination is either free or also verified identical.
- **Collision** means a proposed destination is occupied or shared and the
  requirements for Duplicate were not met. This includes different contents,
  ambiguous destination names, and occupants that cannot be safely read.
- **Identical content at different proposed destinations** is reported with
  matching source paths. Those files can still be **Ready** if their separate
  destinations and classifications are otherwise eligible.

Only Ready files are eligible for approval. Duplicate files are never
automatically deleted, and Duplicate and Collision entries are excluded from
movement.

The comparison filters by byte size first. It hashes a source only when
another candidate has the same size or its proposed destination has a
same-sized regular file. SHA-256 reads the full contents in chunks of at most
1 MiB, including for files larger than 1 MiB.

Duplicate checking requires descriptor-relative filesystem operations and
no-follow opens. Where safe verification is unavailable, affected entries are
excluded from movement. The comparison rechecks file identities and destination
paths, but it does not lock the filesystem or create an atomic snapshot.
Concurrent writes, renames, or replacements can invalidate a result. If a
previously observed destination conflict disappears and would otherwise make
the entry Ready, run a fresh scan after the paths stabilize.

### Synthetic duplicate verification

Run from the repository root in Bash. The example creates its own temporary
settings, source, and destination, and removes them on exit.

```bash
(
  set -eu
  scratch=$(mktemp -d)
  trap 'rm -rf -- "$scratch"' EXIT
  export COURSE_ORGANIZER_CONFIG="$scratch/config.json"
  co() { uv run course-organizer "$@"; }
  inbox="$scratch/inbox"
  academic="$scratch/Academic"
  lectures="$academic/fall2026/DSC190/Lectures"
  mkdir -p "$inbox/a" "$inbox/b" "$scratch/review" \
    "$lectures/Lecture03" "$lectures/Lecture04"
  co init --quarter fall2026 --destination "$academic"
  co course add DSC190

  printf 'shared bytes\n' > "$inbox/a/DSC190 lecture 1.md"
  cp "$inbox/a/DSC190 lecture 1.md" "$inbox/b/DSC190 lecture 1.md"
  printf 'identical across destinations\n' > "$inbox/DSC190 lecture 2.md"
  cp "$inbox/DSC190 lecture 2.md" "$inbox/DSC190 lecture 5.md"
  printf 'matching occupant\n' > "$lectures/Lecture03/slides.md"
  cp "$lectures/Lecture03/slides.md" "$inbox/DSC190 lecture 3.md"
  printf 'existing content\n' > "$lectures/Lecture04/slides.md"
  printf 'incoming content\n' > "$inbox/DSC190 lecture 4.md"

  co scan "$inbox" --recursive --check-duplicates
  co organize "$inbox" --recursive --check-duplicates --dry-run

  cp "$lectures/Lecture03/slides.md" "$scratch/review/lecture 3.md"
  co scan "$scratch/review" --interactive --check-duplicates  # Enter 1.
)
```

The first scan and dry run show three Duplicate entries (both Lecture 1
sources and Lecture 3), one Collision (Lecture 4), and two Ready entries
(Lectures 2 and 5) with matching-content notes. In the final scan, choosing
DSC190 during review lets the tool compare `lecture 3.md` to the existing
Lecture 3 file and mark it Duplicate.

## Organize files

```bash
uv run course-organizer organize /path/to/source
uv run course-organizer organize /path/to/source --recursive
uv run course-organizer organize /path/to/source --inspect-content
uv run course-organizer organize /path/to/source --interactive
uv run course-organizer organize /path/to/source --recursive --inspect-content --interactive
uv run course-organizer organize /path/to/source --dry-run
```

The command shows the active quarter, source directory, destination root, full
source-to-destination mappings, and reasons for exclusion. With `--interactive`,
it asks about incomplete classifications before showing the plan and uses those
decisions for movement. Use `s` to leave an individual file untouched. Use
`q`, end-of-input, or Ctrl+C to cancel the entire plan during review.

At the final prompt, enter `y` in a terminal to approve the displayed Ready files.
Press Enter to decline by default. A dry run can also use the scan and review
flags and performs no academic or history writes. A plan with zero Ready files
ends without an approval prompt. Approval requires terminal input. The final
counts cover moved, unchanged, failed, and uncertain entries.

### Movement and failure handling

- The scan captures the source device and inode, size, modification and change
  timestamps, mode, ownership, and link count. PDF inspection uses the same
  opened file as the identity check. The approved plan freezes the scan and
  configuration. Movement checks the source identity, eligibility,
  classification, active configuration, and exact destination again. Files
  added after the scan stay in the source.
- After approval, the command opens source and destination paths relative to
  directory descriptors without following symbolic links. It checks for
  case-insensitive conflicts below the destination root and creates the exact
  approved destination parents as needed. It creates the destination name with
  an atomic hard link that fails if any object occupies that exact name.
- Before removing the source name, the command verifies the new link against
  the source identity and SHA-256 digest and synchronizes the destination
  directory. The destination uses the original inode, preserving bytes, mode,
  ownership, modification time, and inode metadata such as extended attributes.
  Reading may update access time, and changing the link count changes inode
  change time. Empty source directories are retained.
- Movement requires descriptor-relative operations, no-follow opens, hard
  links, file and directory synchronization, and advisory journal locking.
  The implementation was verified on Linux. Unsupported platforms and
  filesystems refuse movement when a required operation is unavailable.
  For a cross-filesystem destination, choose a destination on the source
  filesystem. Cross-filesystem operations leave the source in place.
- The directory descriptors and exclusive link protect against accidental
  overwrite. Other processes with write access can still edit an open file,
  rename a containing directory, or change a name between verification and a
  filesystem call. Case-insensitive checks are separate from the atomic
  exact-name link on case-sensitive filesystems. Run organization while other
  tools are idle in the source, destination, and settings directories.
- A failed attempt may leave newly created destination directories. If the
  command cannot confirm what happened after linking, it stops the batch and
  preserves the available names. Check the source and destination paths and
  history before retrying. Ctrl+C during execution stops subsequent attempts.
  Earlier confirmed moves stay in place.

### Operation history

The default journal is `~/.course-organizer/.config.json.operations.jsonl`.
When `COURSE_ORGANIZER_CONFIG` points to another file, the journal is a hidden
sibling named `.<config-filename>.operations.jsonl`. Scans exclude it. The
settings directory must be owned by the current user with group and public
write access disabled. The journal must be a user-owned, private regular file
with one hard link. A malformed, unsafe, inaccessible, or locked journal stops
movement before any academic file is changed.

The journal appends a synchronized `intended` event before creating destination
directories or linking a file, followed by a synchronized `moved`, `failed`, or
`uncertain` outcome. Events use UTC timestamps and share a batch and operation ID.
The intent records both absolute file paths, the source and destination roots,
quarter, original and approved classifications, detection source, manual fields,
and the source identity and SHA-256 digest. Failed prechecks may have no digest
because the tool could not safely read the source.

An `intended` event without a matching outcome represents an interrupted or
unconfirmed operation. If an outcome write fails after the filesystem change,
the command reports the operation as uncertain and stops the batch. Inspect the
two paths and match their contents against the recorded digest before any manual
recovery. A torn journal record prevents new movement until the journal is
repaired. Keep the journal and both available file names when investigating an
uncertain outcome.

### Inspect history and undo moves

```bash
uv run course-organizer history
uv run course-organizer history --batch BATCH_ID
uv run course-organizer undo
uv run course-organizer undo --dry-run
uv run course-organizer undo --batch BATCH_ID
uv run course-organizer undo --batch BATCH_ID --dry-run
```

History lists batches and reports confirmed moves, failed, uncertain, and
pending operations, and restorations. A batch view shows both recorded paths
and the latest undo outcome for each operation. History uses only journal
evidence. Run an undo preview to check whether the files still exist and
match their recorded SHA-256 digests. History and undo previews work with the
journal associated with the current `COURSE_ORGANIZER_CONFIG` and leave a
missing journal and settings directory absent.

Batch references accept full IDs and unique prefixes. With no batch argument,
undo selects the newest batch in journal event order with confirmed moves
that have not been restored. If its paths are blocked or its undo is
unresolved, it stays selected. Use `--batch` to inspect or undo an earlier
batch. Historical paths come from the journal, so changing the active quarter
before preview does not affect which files an earlier batch can restore.

Undo shows each organized path and its exact original source path and
filename, including files classified manually, versioned homework, and
solutions. A dry run verifies and displays the plan without asking for
approval or writing any events. Actual undo requires interactive confirmation,
defaults to No, and offers partial restoration when only some files are Ready.
Occupied restorations, including case-insensitive matches, are excluded.
Pending and uncertain moves or undo attempts require manual investigation.
An unresolved operation can also block other operations with overlapping paths.

After confirmation, undo locks and revalidates the journal and checks the
configuration, directory identities, file identity, SHA-256 digest, and
original path again. Undo requires the original source directory and its
parent directories to still exist. It refuses symlinks, unsafe or ambiguous
paths, and cross-filesystem restorations. It establishes and verifies an
exclusive hard link at the original path and synchronizes it before removing
the organized name. The inode retains its contents, owner, mode, modification
time, and metadata such as extended attributes. Reads may update access time,
and link changes update inode change time. Empty academic directories remain
in place.

Earlier organization events remain byte-for-byte intact. Undo appends
version-2 `undo_intended` events and synchronized `undo_restored`,
`undo_failed`, or `undo_uncertain` outcomes. Each attempt has its own operation
and undo batch IDs and references the original organization operation and
batch. The command stops if an outcome becomes uncertain, including when it
cannot confirm that a restoration outcome was written durably. It preserves
the available paths for inspection. A confirmed failed attempt can be retried
after its paths pass verification again. There is no automatic recovery or
redo. Advisory locking coordinates course-organizer commands. Other processes
can still change files or directories between checks and filesystem calls.

#### Verify undo with synthetic files

Run this in an interactive Bash terminal from the repository root. Answer
**y** at the first organize prompt, press **Enter** to decline the first undo,
then answer **y** to restore that batch. Answer **y** for both versioned homework
prompts and for the final organize prompt. The two blocked undo commands finish
without a prompt. The subshell uses a new temporary directory for all files.

```bash
(
  set -eu
  scratch=$(mktemp -d)
  export COURSE_ORGANIZER_CONFIG="$scratch/config.json"
  co() { uv run course-organizer "$@"; }
  inbox="$scratch/inbox"
  academic="$scratch/Academic"
  hw="$academic/fall2026/DSC190/Homework/Homework03"
  journal="$scratch/.config.json.operations.jsonl"
  mkdir -p "$inbox" "$hw"
  co init --quarter fall2026 --destination "$academic"
  co course add DSC190

  original="$inbox/DSC190 lecture 1 (my download).pdf"
  organized="$academic/fall2026/DSC190/Lectures/Lecture01/slides.pdf"
  printf 'synthetic lecture\n' > "$scratch/expected"
  cp "$scratch/expected" "$original"
  printf 'preexisting academic file\n' > "$hw/homework.pdf"
  cp "$hw/homework.pdf" "$scratch/previous-homework"
  co organize "$inbox"
  batch=$(uv run python -c 'import json, sys; print(json.loads(open(sys.argv[1]).readline())["batch_id"])' "$journal")
  co history
  co history --batch "$batch"
  cp "$journal" "$scratch/before-undo"
  co undo --batch "$batch" --dry-run
  cmp "$scratch/before-undo" "$journal"
  co undo --batch "$batch"  # Press Enter to decline.
  cmp "$scratch/before-undo" "$journal"
  test ! -e "$original"
  cmp "$scratch/expected" "$organized"
  co undo --batch "$batch"  # Enter y.
  cmp "$scratch/expected" "$original"
  cmp "$scratch/previous-homework" "$hw/homework.pdf"
  test ! -e "$organized"
  test -d "$(dirname "$organized")"
  co history --batch "$batch"
  co undo --batch "$batch"  # Already restored.
  mv "$original" "$scratch/verified-original.pdf"

  revision="$inbox/DSC190 hw3 (revision 2).pdf"
  printf 'synthetic homework revision\n' > "$scratch/expected-revision"
  cp "$scratch/expected-revision" "$revision"
  co organize "$inbox" --version-homework
  cmp "$scratch/expected-revision" "$hw/homework_v2.pdf"
  co undo
  cmp "$scratch/expected-revision" "$revision"
  cmp "$scratch/previous-homework" "$hw/homework.pdf"
  test ! -e "$hw/homework_v2.pdf"
  mv "$revision" "$scratch/verified-revision.pdf"

  cp "$scratch/expected" "$original"
  co organize "$inbox"
  printf 'late occupant\n' > "$original"
  co undo  # Original path occupied.
  test "$(cat "$original")" = 'late occupant'
  cmp "$scratch/expected" "$organized"
  mv "$original" "$scratch/occupant.pdf"
  printf 'changed organized contents\n' > "$organized"
  co undo  # SHA-256 differs.
  test ! -e "$original"
  test "$(cat "$organized")" = 'changed organized contents'
  co history
  printf 'Synthetic verification files: %s\n' "$scratch"
)
```

### Manual organization verification

Run the following block from the repository root in an interactive Bash
terminal. Press **Enter** at the first prompt. Enter **y** at the second prompt.
For manual review, enter **1** to select DSC190 and then **y** to move the file.
The final collision check finishes without a prompt. The block verifies
contents and history and removes its temporary directory on exit.

```bash
(
  set -eu
  scratch=$(mktemp -d)
  trap 'rm -rf -- "$scratch"' EXIT
  export COURSE_ORGANIZER_CONFIG="$scratch/settings/config.json"
  co() { uv run course-organizer "$@"; }
  mkdir "$scratch/inbox"
  inbox="$scratch/inbox"
  journal="$scratch/settings/.config.json.operations.jsonl"
  lectures="$scratch/Academic/fall2026/DSC190/Lectures"
  auto="$inbox/DSC190 lecture 1.md"
  manual="$inbox/lecture 2.md"

  co init --quarter fall2026 --destination "$scratch/Academic"
  co course add DSC190
  printf 'Synthetic automatic lecture\n' > "$auto"
  cp "$auto" "$scratch/expected-auto"

  co organize "$inbox" --dry-run
  co organize "$inbox"  # Press Enter to cancel.
  cmp "$auto" "$scratch/expected-auto"
  test ! -e "$scratch/Academic"
  test ! -e "$journal"

  co organize "$inbox"  # Enter y to approve.
  cmp "$lectures/Lecture01/slides.md" "$scratch/expected-auto"
  test ! -e "$auto"

  printf 'Synthetic manually classified lecture\n' > "$manual"
  cp "$manual" "$scratch/expected-manual"
  co organize "$inbox" --interactive  # Enter 1, then y.
  cmp "$lectures/Lecture02/slides.md" "$scratch/expected-manual"
  test ! -e "$manual"

  printf 'Distinct colliding lecture\n' > "$auto"
  cp "$auto" "$scratch/expected-collision"
  co organize "$inbox"
  cmp "$auto" "$scratch/expected-collision"
  cmp "$lectures/Lecture01/slides.md" "$scratch/expected-auto"

  uv run python - "$journal" <<'PYTHON'
import hashlib
import json
import sys
from pathlib import Path

events = [json.loads(line) for line in Path(sys.argv[1]).read_text().splitlines()]
assert [event["status"] for event in events] == ["intended", "moved"] * 2
for intent, outcome in zip(events[::2], events[1::2]):
    assert intent["operation_id"] == outcome["operation_id"]
    destination = Path(intent["destination"])
    assert hashlib.sha256(destination.read_bytes()).hexdigest() == intent["sha256"]
    print(outcome["status"], destination, intent["manual_fields"])
assert events[2]["manual_fields"] == ["course"]
PYTHON
)
```

## Lecture and transcript pairing

```bash
uv run course-organizer lectures
uv run course-organizer lectures --course 'dsc 140a'
uv run course-organizer lectures --quarter fall2026
uv run course-organizer lectures --quarter fall2026 --course DSC140A
uv run course-organizer scan /path/to/source --show-pairs
uv run course-organizer organize /path/to/source --show-pairs --dry-run
uv run course-organizer scan /path/to/source --recursive --inspect-content --interactive --check-duplicates --show-pairs
```

`lectures` inventories the active quarter by default. An explicit quarter must
be registered and leaves the active quarter as it was. The course filter
normalizes the code and checks the selected quarter's registrations.

A lecture is identified by quarter, course, and lecture number. Its standardized
location is `QUARTER/COURSE/Lectures/LectureNN/`, with `slides` and `transcript`
basenames and any supported academic extension. The inventory checks filenames,
file types, and readability. It reads no file contents and makes no changes.
It skips hidden paths, empty lecture directories, and unrelated files and
folders. Missing lecture numbers produce no rows because the expected lecture
schedule is unknown.

- **Paired** means one slide file and one transcript are available.
- **Missing slides** means only the transcript is available.
- **Missing transcript** means only the slides are available.
- **Review required** covers multiple candidates, unsafe or inaccessible paths,
  unsupported files using a lecture role basename, and proposals with
  unresolved conflicts. Lecture paths use the canonical directory spelling.
  Directory case conflicts and other inventory errors without a known lecture
  number appear below the table and count toward the conflict or error total.

With `--show-pairs`, **Existing** describes the inventory, and **Projected**
shows what would be available if the Ready files were organized successfully.
Scan uses the results after any interactive review and duplicate checks.
Organize uses its final plan and reports the projection before approval or
movement. A Duplicate never supplies a proposed file. An independently verified
existing copy can still supply its role. Other excluded files cannot supply a
role either. Scan and organize continue to show the underlying duplicate and
collision evidence. A source with no reliable course or lecture number cannot
be assigned to a pairing row. Pairing does not change eligibility, require
both roles for a move, or record anything in operation history.

### Manual pairing verification

Run from the repository root. The commands use synthetic contents and temporary
settings and leave all incoming files in place.

```bash
(
  set -eu
  scratch=$(mktemp -d)
  trap 'rm -rf -- "$scratch"' EXIT
  export COURSE_ORGANIZER_CONFIG="$scratch/config.json"
  co() { uv run course-organizer "$@"; }

  academic="$scratch/Academic"
  co init --quarter fall2026 --destination "$academic"
  co course add DSC140A
  co course add COGS109
  co quarter new winter2027
  co course add DSC140A
  co quarter set fall2026

  material() {
    mkdir -p -- "$(dirname -- "$1")"
    printf '%s\n' "$2" > "$1"
  }
  fall="$academic/fall2026/DSC140A/Lectures"
  material "$fall/Lecture01/slides.pptx" 'synthetic slides'
  material "$fall/Lecture01/transcript.md" 'synthetic transcript'
  material "$fall/Lecture02/slides.pdf" 'matching slide bytes'
  material "$fall/Lecture03/transcript.txt" 'synthetic transcript'
  material "$academic/fall2026/COGS109/Lectures/Lecture01/transcript.txt" 'other course'
  material "$academic/winter2027/DSC140A/Lectures/Lecture01/transcript.txt" 'other quarter'

  co lectures
  co lectures --course 'dsc 140a'
  co lectures --quarter winter2027 --course DSC140A
  co quarter list

  inbox="$scratch/inbox"
  material "$inbox/DSC140A-Lecture8 (1).pdf" 'incoming lecture 8 slides'
  material "$inbox/en-Lecture 8 - November 16th 2026 - DSC 140A.txt" 'incoming lecture 8 transcript'
  material "$inbox/DSC140A transcript lecture 2.txt" 'incoming lecture 2 transcript'
  co scan "$inbox" --show-pairs
  co organize "$inbox" --show-pairs --dry-run

  material "$inbox/DSC140A lecture 2.pdf" 'matching slide bytes'
  material "$inbox/DSC140A lecture 3.pdf" 'slide version A'
  material "$inbox/DSC140A lecture 3 (1).pdf" 'slide version B'
  co organize "$inbox" --check-duplicates --show-pairs --dry-run
)
```

Fall DSC140A Lecture 1 is paired, Lecture 2 is missing its transcript, and
Lecture 3 is missing its slides. COGS109 Lecture 1 and Winter DSC140A Lecture 1
each have their own row in the corresponding inventory. `quarter list` still
marks Fall active after the Winter query. The first scan and dry run project
newly complete pairs for DSC140A Lectures 2 and 8. The final dry run excludes
the duplicate Lecture 2 slide while counting the existing copy. The two
different incoming Lecture 3 slide files collide, so Lecture 3 requires review.

## Academic material versions

Use `--version-materials` with `scan` or `organize` to preserve distinct
versions of lecture slides, transcripts, homework, homework solutions, exams,
practice exams, and exam solutions. `--smart` enables the same behavior.

```bash
uv run course-organizer scan /path/to/source --version-materials --show-pairs
uv run course-organizer organize /path/to/source --version-materials --dry-run
```

Each quarter, course, numbered material, category, and extension has its own
sequence. Explicit lecture parts also have separate sequences. For example,
Lecture 03 Part 1 starts at `Lectures/Lecture03/slides_part01.pdf` and a distinct
revision goes to `slides_part01_v2.pdf`. Lecture 03 Part 2 starts at
`slides_part02.pdf`. Pairing reports match slides and transcripts by lecture
and part, treating revisions in a single extension as one role.

An existing version with the same SHA-256 keeps matching incoming files in
the source directory. For identical incoming lecture or exam material with no
organized copy, the first eligible file in source-relative path order represents
the group and the remaining copies stay in place. Matches across different
destinations appear as evidence and each destination remains eligible.

### Homework compatibility

Use `--version-homework` with `scan` or `organize` to keep distinct revisions of
homework assignments and solutions. The flag automatically performs SHA-256
comparisons for homework. Add `--check-duplicates` to enable general duplicate
checking as well. Allocation uses the final classification after interactive
review.

```bash
uv run course-organizer scan /path/to/source --version-homework
uv run course-organizer organize /path/to/source --version-homework --dry-run
uv run course-organizer organize /path/to/source --recursive --inspect-content --interactive --check-duplicates --version-homework --show-pairs
```

- Each active quarter, registered course, assignment number, material type, and
  supported extension has its own version sequence. The first PDF assignment
  goes to `fall2026/DSC140A/Homework/Homework03/homework.pdf`. Later versions use
  `homework_v2.pdf`, `homework_v3.pdf`, and so on. Solutions use `solutions.pdf`
  and `solutions_v2.pdf` independently.
- Distinct incoming files are allocated in source-relative path order, ordered
  lexically and case-sensitively with `/` as the separator. Allocation starts
  above the highest existing recognized version. An inventory with versions 1,
  2, and 4 gets version 5 next. Numbers describe allocation order. Browser copy
  suffixes and modification times do not establish instructor chronology or
  identify the best revision.
- Every identical incoming copy stays in place, even if none is organized yet.
  A match to an existing version also stays in place, and the preview shows
  the matching version's path. Homework and solutions are compared separately,
  as are different extensions. `--version-homework` applies version allocation
  to homework assignments and solutions.
- Scan and dry run are read-only. Organization prints the exact destination
  and allocation explanation before terminal approval. The approved path stays
  fixed. If a destination becomes occupied or the relevant version inventory
  changes, the organizer refuses the affected move and preserves the source.
  Unsafe occupants, ambiguous directory names, and failed verification also
  require a fresh scan. Safe version verification requires descriptor-relative
  filesystem support. Movement still requires source and destination on the
  same filesystem.
- The journal records the original path and actual approved destination in its
  existing format. Undo can restore the original filename from that record.

### Verify with synthetic files

Run this from the project directory in a terminal and confirm both
`organize` prompts when the displayed paths match the example. All files,
including the configuration and journal, live under a new temporary directory.

```bash
(
  set -eu
  scratch=$(mktemp -d)
  trap 'rm -rf -- "$scratch"' EXIT
  export COURSE_ORGANIZER_CONFIG="$scratch/config.json"
  co() { uv run course-organizer "$@"; }

  inbox="$scratch/inbox"
  academic="$scratch/Academic"
  hw="$academic/fall2026/DSC140A/Homework/Homework03"
  mkdir -p "$inbox"
  co init --quarter fall2026 --destination "$academic"
  co course add DSC140A

  printf 'assignment A\n' > "$inbox/DSC140A hw3 (1).pdf"
  printf 'assignment B\n' > "$inbox/DSC140A hw3 (2).pdf"
  printf 'identical download\n' > "$inbox/DSC140A hw3 (3).pdf"
  cp "$inbox/DSC140A hw3 (3).pdf" "$inbox/DSC140A hw3 (4).pdf"
  printf 'solution A\n' > "$inbox/DSC140A hw3 solutions (1).pdf"
  printf 'solution B\n' > "$inbox/DSC140A hw3 solutions (2).pdf"
  printf 'lecture A\n' > "$inbox/DSC140A lecture8 (1).pdf"
  printf 'lecture B\n' > "$inbox/DSC140A lecture8 (2).pdf"

  co scan "$inbox" --version-homework --show-pairs
  co organize "$inbox" --version-homework --dry-run
  co organize "$inbox" --version-homework
  test "$(cat "$hw/homework.pdf")" = 'assignment A'
  test "$(cat "$hw/homework_v2.pdf")" = 'assignment B'
  test "$(cat "$hw/solutions.pdf")" = 'solution A'
  test "$(cat "$hw/solutions_v2.pdf")" = 'solution B'

  # Two earlier versions are present. The new bytes get version 3.
  printf 'assignment C\n' > "$inbox/DSC140A hw3 (5).pdf"
  cp "$hw/homework_v2.pdf" "$inbox/DSC140A hw3 (6).pdf"
  co scan "$inbox" --version-homework --check-duplicates
  co organize "$inbox" --version-homework
  test "$(cat "$hw/homework.pdf")" = 'assignment A'
  test "$(cat "$hw/homework_v2.pdf")" = 'assignment B'
  test "$(cat "$hw/homework_v3.pdf")" = 'assignment C'
  cmp "$hw/homework_v2.pdf" "$inbox/DSC140A hw3 (6).pdf"
  cmp "$inbox/DSC140A hw3 (3).pdf" "$inbox/DSC140A hw3 (4).pdf"
  test -f "$inbox/DSC140A lecture8 (1).pdf"
  test -f "$inbox/DSC140A lecture8 (2).pdf"
  grep -F 'homework_v3.pdf' "$scratch/.config.json.operations.jsonl"
)
```

## Smart classification (Phase 14.6.8A)

```bash
course-organizer recommend PATH
course-organizer scan DIRECTORY --smart
course-organizer scan DIRECTORY --smart --interactive
course-organizer organize DIRECTORY --smart --dry-run
course-organizer organize DIRECTORY --smart
```

Prefix these commands with `uv run` when running from the repository.
`recommend` analyzes one local file and shows the original classification,
recommended fields, provisional standardized destination, available similarity
rankings, and material evidence. It also reports open fields, conflicts, and
extraction limitations. It performs no review or writes.

`--smart` includes bounded content analysis, duplicate checks, and academic
material versioning. `--inspect-content` explicitly requests the legacy PDF pre-pass,
whose results smart analysis can reuse. `--recursive` and `--show-pairs` remain
independent. The individual options and legacy manual review keep their
behavior when `--smart` is omitted.

- `scan --smart` displays original and recommended classifications, material
  numbers, open fields, conflicts, and resource skips. The destination column
  labels provisional paths as approval pending. `scan --smart --interactive`
  adds in-memory recommendation review on a terminal. The classifications
  apply only to that preview.
- `organize --smart` offers recommendation review on a terminal by default,
  including with `--dry-run`. The `--interactive` flag is redundant here.
  Dry run prints the validated plan without a movement prompt, directory
  creation, configuration updates, or operation history writes.
- Without a terminal, neither command accepts recommendations. An actual
  organization run requires a terminal even if its plan includes Ready
  files from automatic classification. Each invocation has its own review.

Directory discovery and filename classification run first. Smart analysis
considers eligible PDF, TXT, and MD files with incomplete or ambiguous
classification first. Within each group it uses source-relative path order.
Simple `COURSE lecture NUMBER` text files retain their automatic fast path.
Simple PDF lecture names retain automatic classification when bounded analysis
agrees. Other allowlisted academic formats keep their normal classification.

Smart analysis takes up to 24 candidates and 160 MiB of combined candidate
input per invocation. The per-file limits are 50 MiB for PDFs and 20 MiB for
text and Markdown. The aggregate increase from 96 MiB accommodates three PDFs
at the new cap or five around 29 MiB. Each attempt counts its input size once.
A later smaller file can still fit after a large file is skipped. Explicit
legacy pre-inspection and duplicate and version hashing have separate workflows.

Explicit registered course evidence from the filename, sampled text, legacy
inspection, and metadata takes precedence over course similarity. Competing
explicit courses require review. For material, numbered title headings are strong
evidence. A reliable filename number can fill a gap for its own material type.
Different explicit numbers remain open. The classifier checks title lines and
PDF metadata, recognizes spelled-out and Roman numerals in material headings,
and checks later sampled page headings when the first pass is incomplete.
The bounded PDF sample includes early pages for title and publication details,
body pages, and back matter. Book
recognition uses multiple complementary signals such as publication information,
prefaces, contents, and chapter structure.

With no explicit course, similarity first compares the candidate with course
centroids. Up to 16 distinct sampled passages can add evidence based on both
centroid and individual reference document matches. A close result can be
resolved when at least two distinct passages decisively support the centroid
leader using distinctive vocabulary. A close leader can also be corroborated
by a unique textbook citation. Passages decisively supporting different
courses trigger abstention. Similarity scores are heuristic, and sparse profiles,
mixed topics, or missing text can leave the course open.

An engine reuses in-memory active-quarter profiles and allows three builds per
smart batch. Exact SHA-256 candidate copies are excluded. Edited copies, re-encoded
PDFs, and shared passages can still inflate similarity. If a needed replacement
build exceeds the batch allowance, the scan reports the similarity skip.
Extraction can miss evidence outside sampled pages. PDF parsing has no hard
decoded-memory or CPU bound. No OCR is performed.

At the review prompt, use `bulk` to accept complete, conflict-free
recommendations that still match their analyzed source. Use `inspect N` for
details, `accept N` for individual approval, or `edit N` to resolve a partial or
conflicting recommendation. Editing retains reliable fields. Use `skip N`,
`skip unresolved`, or `done` to leave files without an approved classification,
and `q` to cancel the whole review. Review ordinals follow the summary order.

The scanner validates accepted classifications, regenerates standardized paths,
checks collisions and duplicates, and allocates homework versions before
showing the Ready plan. Type `y` or `yes` at the separate movement prompt to
authorize the displayed destinations. Empty, invalid, or interrupted input
leaves the files in place. The organizer checks each approved source and its
content again before movement. Confirmed moves use the existing journal and
`undo` command. Processing stays local. Extracted text, profiles, similarity
models, and recommendation evidence are kept in memory for the invocation.

## Classification recommendations (Python API)

Pass an absolute candidate path and an in-memory `Config` to
`course_organizer.recommendation.recommend_file(path, config)`. For a group of
candidates, instantiate `RecommendationEngine(config)` and call
`engine.recommend(path)` for each one. Keep the engine scoped to a batch and
create a new instance after changes to the organized reference collection.

The result preserves the original filename classification alongside the
suggested course, material type, and number. It includes explicit course
matches by source, separate course and material rankings when available,
conflicts, unresolved fields, and extraction and profile coverage. Course
cosine scores and material evidence weights retain their original meanings.

- Registered course identifiers in the filename, legacy PDF inspection,
  sampled text, and PDF title, subject, or keywords have equal precedence.
  A disagreement leaves the course unresolved. Similarity runs only when no
  explicit course was identified and usable text can be analyzed.
- A material prediction can correct the original filename classification.
  With weak or absent material evidence, the original type can supply a
  fallback when the available material labels agree. A material number must
  have unique evidence for the selected type. An exam number mentioned in a
  flashcard title does not supply a lecture number.
- A conflict blocks a complete proposal while leaving independently
  supported fields visible. Naming uses the existing standardized layout.
  Academic extensions without extraction support may get a filename-only
  recommendation. A malformed or oversized file may still have a provisional
  filename-based proposal with extraction-failure status. An unsafe, unreadable,
  or changed candidate cannot receive a destination.
- A proposed path requires explicit user approval and the scan and organization
  pipeline's checks. The Python API makes read-only recommendations.

For supported documents, the engine hashes the full candidate with SHA-256
and verifies file identity across hashing, extraction, any legacy PDF
inspection, and recommendation generation. Candidate paths must support
descriptor-relative, no-follow inspection. The candidate digest is passed to
profile construction and similarity prediction to exclude exact copies.
Profiles sample only the active quarter and registered courses. A reusable
profile snapshot can be shared until a candidate matches a retained sample.
That candidate gets its own bounded build so the excluded sample can be
replaced when other references are available.

Candidate extraction and full hashing allow PDFs up to 50 MiB and text or
Markdown up to 20 MiB. Text extraction reads up to 1 MiB. Extraction returns
up to 200,000 characters. A long PDF sample uses the first five pages, five
distributed body pages, and the last two pages. Legacy PDF inspection retains
its separate 20 MiB and three-page limits. Reference builds inspect up to 12
courses and consider up to 256 entries per category and 36 documents per course.
The 96 MiB per-course input budget can accommodate multiple large PDFs. The
16-sample limit retains up to 192,000 characters per course, with room for a
mix of categories and lecture topics. Sampling rotates through categories,
spreads across lecture numbers before revisiting a number, and skips near-
redundant lecture text. The similarity model keeps a vocabulary of up to 16,000
terms. In-process PDF parsing can exceed the input bounds in decoded memory
and CPU time, and reads may update filesystem access times.
