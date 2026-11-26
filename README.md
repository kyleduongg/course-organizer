# Course Organizer

A Python 3.11 CLI for configuring academic quarters and courses and classifying
academic filenames. Academic files are never opened or changed; file movement is
not implemented.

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
uv run course-organizer quarter set winter2027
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
Changing quarters preserves the destination and courses. Running `init` again
requires confirmation and resets the course list. Missing or invalid configuration
produces an error; invalid files are preserved until explicitly replaced with
`init`.

For an isolated manual check, run this in a subshell:

```bash
(
  scratch=$(mktemp -d)
  export COURSE_ORGANIZER_CONFIG="$scratch/config.json"
  uv run course-organizer init --quarter fall2026 --destination "$scratch/Academic"
  uv run course-organizer course add 'dsc 140a'
  uv run course-organizer course list
  uv run course-organizer quarter set winter2027
  uv run course-organizer config show
  uv run course-organizer course remove DSC140A
)
```

## Filename classification

```bash
uv run course-organizer classify "DSC140A-Lecture8 (1).pdf"
uv run course-organizer classify "dsc140ahw3(2).pdf"
uv run course-organizer classify "DSC140A_e2_practice_problems.pdf"
uv run course-organizer classify "lec22.pdf"
uv run course-organizer classify "IMG_1234.jpg"
```

The command accepts a filename or path even when it does not exist. It reads only
configuration and uses the basename, never academic contents. A Rich table shows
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
and a number for lectures, transcripts, homework, or exams (including practice
and solutions). Other categories can be complete without numbers. Unknown
extensions are retained without validating contents. Missing or conflicting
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
