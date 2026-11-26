"""Command-line interface for course-organizer."""

from importlib.metadata import version
from typing import Annotated

import typer
from rich.console import Console

app = typer.Typer(
    help="Organize academic files by quarter, course, and material type.",
    add_completion=False,
)


def show_version(value: bool) -> None:
    """Print the installed package version and exit when requested."""
    if value:
        Console().print(f"course-organizer {version('course-organizer')}")
        raise typer.Exit()


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            help="Show the installed version and exit.",
            callback=show_version,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Display help until file organization commands are available."""
    typer.echo(ctx.get_help())
