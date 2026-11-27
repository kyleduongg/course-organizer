# Course Organizer

Course Organizer is a command-line tool that sorts academic files by quarter,
course, and material type. It uses filenames and local document contents to
suggest where files belong, then lets you review the plan before moving them.

[Course Organizer website](https://kyleduongg.github.io/course-organizer/)

## Motivation

A Downloads folder can fill up with slides, transcripts, and assignments whose
names vary by instructor or download source. Browser suffixes like `(1)` make
copies hard to distinguish from revised assignments, and lectures split into
parts are easy to mix up. Course Organizer reduces the time spent identifying,
renaming, and moving those files by proposing consistent names and grouping
related materials together.

## Key features

- Register courses in multiple academic quarters and switch between them.
- Classify by filename or use local PDF, text, and Markdown analysis to
  recommend a course, material type, and number. Review uncertain files
  individually or accept eligible recommendations in bulk.
- Scan one directory or include its subdirectories. Preview standardized paths
  before authorizing any moves.
- Compare file contents with SHA-256, preserve distinct revisions of numbered
  materials, and report slide and transcript pairs by lecture and part.
- Inspect durable operation history and undo eligible moves.

## Installation

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and have
Git available. Course Organizer requires Python 3.11 or newer.

Run these commands inside a uv-managed Python project:

```bash
uv add "git+https://github.com/kyleduongg/course-organizer.git"
uv run course-organizer --help
```

Prefix the examples below with `uv run` when using a uv-managed project.

To install Course Organizer as a standalone command:

```bash
uv tool install "git+https://github.com/kyleduongg/course-organizer.git"
course-organizer --help
```

If you already have a local checkout, run `uv sync` in its root and prefix the
examples below with `uv run`, as in `uv run course-organizer --help`.

## Quick start

Choose a destination on the same filesystem as the files you plan to organize.
The examples use `~/Academic` as the destination, `~/Downloads` as the source,
and fictional course codes.

```bash
course-organizer init --quarter fall2026 --destination ~/Academic
course-organizer course add EXM101
course-organizer course add EXM202
course-organizer config show
```

`init` saves settings in `~/.course-organizer/config.json`. You can set
`COURSE_ORGANIZER_CONFIG` to use a different settings file. All quarters share
one destination, and each quarter has its own course list. Re-running `init`
with existing settings asks for confirmation before resetting all quarters and
courses.

## Usage

### Select a quarter

```bash
course-organizer quarter new winter2027
course-organizer course add EXM203
course-organizer quarter list
course-organizer quarter set fall2026
course-organizer course list
```

`quarter new` creates and activates an empty quarter. Switch back with
`quarter set` to use the courses registered for that quarter. Classification
and organization use the active quarter.

### Scan and inspect

```bash
course-organizer scan ~/Downloads
course-organizer recommend ~/Downloads/lecture03.pdf
course-organizer scan ~/Downloads --smart
```

A plain scan previews filename-based classification. Use `recommend` on an
existing local file to see suggested fields, supporting evidence, and a
provisional destination. Use `scan --smart` for recommendations across a
directory, along with duplicate checks and academic material versioning.
Scans are nonrecursive by default. Add `--recursive` to include subdirectories
on a scan or organization run.

### Review and organize

```bash
course-organizer organize ~/Downloads --smart --dry-run
course-organizer organize ~/Downloads --smart
```

Start with the dry run. On a terminal, both commands offer recommendation
review. At the review prompt:

1. Type `bulk` to accept eligible complete, conflict-free recommendations.
2. Use `inspect N` to see the evidence for row `N`, `accept N` to accept an
   eligible recommendation individually, or `edit N` to fill in or correct
   fields manually. Use `skip N` for a file you want to leave in place.
3. Type `skip unresolved` to skip pending recommendations that are ineligible
   for acceptance. Type `done` to finish review, or `q` to cancel.

The dry run displays the resulting plan without moving files or recording
operations. Each invocation starts a new review. In the actual run, check the
**Ready** paths and type `y` at the separate movement prompt to authorize those
moves. A terminal is required for classification approval and actual movement.

### Use individual options

For a preview with recommendation review or a report on lecture pairs, run:

```bash
course-organizer scan ~/Downloads --smart --interactive --show-pairs
course-organizer lectures --quarter fall2026 --course EXM101
```

`scan --smart --interactive` keeps review decisions for that preview only.
`--show-pairs` reports existing and projected lecture pairs during a scan or
organization run. `lectures` reports pairs already in the organized library.

When running `scan` or `organize` without `--smart`, you can select individual
checks:

- `--inspect-content` inspects up to three PDF pages for course evidence.
- `--check-duplicates` compares file contents using SHA-256.
- `--version-materials` preserves distinct revisions of numbered lectures,
  transcripts, homework, exams, and the supported practice and solution
  categories. `--version-homework` limits versioning to homework and its
  solutions and checks their duplicates.
- `--interactive` offers manual classification for incomplete results.

### Inspect history and undo

```bash
course-organizer history
course-organizer undo --dry-run
course-organizer undo
```

History lists recorded batches. Undo defaults to the newest batch with
confirmed moves that have yet to be restored. The dry run checks which files
can return to their original paths. Actual undo asks for confirmation before
restoring the eligible files. To select a particular batch, pass
`--batch BATCH_ID` to `history` or `undo`, using the full ID or a unique prefix
from the history listing.

## Example organized directory structure

```text
Academic/
└── fall2026/
    └── EXM101/
        ├── Lectures/
        │   └── Lecture03/
        │       ├── slides_part01.pdf
        │       ├── slides_part01_v2.pdf
        │       └── transcript_part01.txt
        ├── Homework/
        │   └── Homework02/
        │       ├── homework.pdf
        │       └── homework_v2.pdf
        └── Exams/
            └── Exam01/
                └── practice.pdf
```

The slides and transcript pair by lecture number and part. Distinct revisions
of supported numbered materials get suffixes such as `_v2`. Version numbers
reflect the order in which destinations are assigned. A duplicate that matches
an existing version stays in the source directory.

## Intelligent classification

1. The organizer reads the filename for signals such as a registered course
   code, `lecture03`, or `part 1`.
2. For supported documents, it extracts a bounded sample of local text and
   checks available PDF metadata.
3. It looks for explicit course codes and material labels. Conflicting
   evidence can leave a field open for review.
4. It uses document structure, such as numbered headings or chapter and
   publication cues, to infer material type and number when possible.
5. When explicit course evidence is missing, it builds course knowledge
   profiles from samples of documents already organized for the active
   quarter. TF-IDF gives more weight to distinctive terms, and cosine
   similarity compares the resulting term vectors locally. These similarity
   scores are heuristic rankings. The workflow uses no external AI service.
6. It proposes classifications and provisional destinations with supporting
   evidence where available.
7. If the evidence still leaves required fields unresolved, you can complete
   them manually during review or leave the file in place.

## Safety and privacy

- Classification approval and movement authorization are separate. Dry runs
  preview the plan without moving files. The organizer uses exclusive
  destination creation to avoid overwriting existing files. Duplicate
  detection leaves copies for you to review and never deletes them
  automatically.
- Undo checks the organized file's SHA-256 digest against history. Changed
  files, occupied original paths, and missing original parent directories can
  block restoration. Interrupted or uncertain operations may require manual
  inspection of both paths and the journal.
- Processing stays local. Extracted text and course profiles are kept in
  memory for the invocation. The journal records paths, classifications,
  digests, and outcomes locally. By default it is stored at
  `~/.course-organizer/.config.json.operations.jsonl`. A custom configuration
  uses a hidden sibling named `.<config-filename>.operations.jsonl`.
- Movement uses a private, user-owned journal in a user-owned settings
  directory with group and public write access disabled. An unsafe, malformed,
  inaccessible, or locked journal can prevent movement.

## Supported files and limitations

- Smart content analysis in directory workflows covers PDF, plain text
  (`.txt`), and Markdown (`.md`). Other supported extensions are `.doc`,
  `.docx`, `.ppt`, `.pptx`, `.odt`, `.odp`, `.rtf`, `.tex`, `.epub`,
  `.ipynb`, `.csv`, `.xls`, `.xlsx`, and `.ods`. These use filename
  classification and can be reviewed manually when needed.
- Smart PDF extraction samples up to 12 pages and skips PDFs over 50 MiB.
  Text and Markdown inputs over 20 MiB are skipped for content analysis.
  Smart directory analysis caps candidate inspection at 24 files and 160 MiB
  of combined input per run. Evidence outside the sample can be missed.
  Image-only PDFs receive no OCR. Input and sampling limits do not impose a
  hard cap on decoded PDF memory or parsing time.
- Course similarity depends on having readable, representative materials
  already organized for that quarter. Sparse reference sets, similar courses,
  and documents that mix topics can leave a recommendation unresolved.
- File movement and undo were verified on Linux. They require same-filesystem
  hard links, descriptor-relative operations with no-follow opens, file and
  directory synchronization, and advisory journal locking. Unsupported
  platform or filesystem operations can prevent moves. Native Windows lacks
  the required movement operations. Movement and undo reject symlinked paths.
  Other processes can still change files or directories during an operation.

## Development and testing

From the repository root:

```bash
uv sync
uv run pytest
uv run mypy src
uv run ruff check .
uv run ruff format --check .
uv lock --check
```
