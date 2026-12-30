"""Typer CLI for the markitdown subpackage.

Single real command:

    markitdown convert FILE_OR_URL [--output-path FILE] [--disable-extensions ext1,ext2]

A thin wrapper around :func:`my_extensions.markitdown.convert`.

The ``version`` command exists for the same reason as on
``youtube-transcript``: Typer auto-elevates a single-command app so
that ``markitdown <input>`` works but ``markitdown convert <input>``
does not. Adding any second command disables that behaviour.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer

from my_extensions.markitdown.convert import convert


# Hardcoded version to avoid a circular import: importing
# ``my_extensions`` here would re-trigger the package's __init__,
# which itself imports every subpackage (including this one). The
# string is mirrored in pyproject.toml so they stay in sync — a
# single source of truth is impossible without a different packaging
# layout (e.g. a separate ``my_extensions._version`` module that
# doesn't transitively import subpackages).
_VERSION = "0.1.0"


app = typer.Typer(
    help="CLI for the markitdown subpackage (convert documents/URLs to markdown).",
    no_args_is_help=True,
)


@app.command("version")
def version_cmd() -> None:
    """Print the markitdown subpackage version and exit."""
    typer.echo(_VERSION)


@app.command("convert")
def convert_cmd(
    input: str = typer.Argument(
        ...,
        help=(
            "What to convert. Either a local file path "
            "(e.g., '/tmp/report.pdf', '~/Documents/spec.docx') "
            "or an http(s) URL. Auto-detected by prefix."
        ),
    ),
    output_path: Optional[Path] = typer.Option(
        None,
        "--output-path",
        help=(
            "Write the markdown to this file instead of returning it inline. "
            "Recommended for large outputs. Relative paths resolve against "
            "the current working directory."
        ),
    ),
    disable_extensions: Optional[list[str]] = typer.Option(
        None,
        "--disable-extensions",
        help=(
            "markitdown extensions to skip, e.g., 'pptx' or 'pptx,xlsx'. "
            "Speeds up conversion when the input doesn't need certain parsers."
        ),
    ),
) -> None:
    """Convert a document or URL to markdown via Microsoft markitdown (uvx)."""
    result = convert(
        input=input,
        output_path=str(output_path) if output_path is not None else None,
        disable_extensions=disable_extensions,
    )
    if not result.ok:
        typer.echo(result.text, err=True)
        raise typer.Exit(code=1)
    typer.echo(result.text)


def main() -> None:
    """Console entrypoint so ``pyproject.toml`` can wire ``markitdown`` here."""
    app()


if __name__ == "__main__":
    main()