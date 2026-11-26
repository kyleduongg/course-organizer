# Course Organizer

A Python 3.11 CLI for configuring academic quarters and courses. File classification
and file movement are not implemented yet; these commands only update settings.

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

## Development

```bash
uv run pytest
uv run mypy src
uv run ruff check .
uv run ruff format --check .
```

Tests override the configuration path with a temporary file and do not change
home-directory configuration. No dependencies beyond the existing project tools
are required for configuration management.
