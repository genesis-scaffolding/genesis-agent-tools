"""Typer CLI for the YouTube transcript subpackage.

Command surface:

    youtube-transcript fetch --url <URL> [--include-metadata/--no-include-metadata]
    youtube-transcript version

The CLI is a thin wrapper: parse args → call :func:`fetch_transcript` →
print the rendered block. Errors are printed to stderr and exit with
status 1 (typer's standard error pattern); tracebacks are reserved for
genuine bugs, not expected failures like "invalid URL" or "no
transcript".

The ``fetch`` command's one-line docstring is what ``my-extensions
info`` surfaces in the discovery snapshot, so it must stay short and
honest about what the command does.

Why a ``version`` command exists even though there's only one
real subcommand: Typer auto-elevates a single-command app so that
``youtube-transcript --url ...`` works but ``youtube-transcript fetch
--url ...`` does not. Adding any second command (even a tiny
``version`` stub) disables that behaviour and matches the
multi-command convention used by every other subpackage — so the
invocation shape is uniform across the CLI surface.
"""

from __future__ import annotations

import typer

from . import __version__
from .transcript import (
    InvalidURLError,
    TranscriptError,
    fetch_transcript,
    render_result,
)


app = typer.Typer(
    help="Fetch transcripts from YouTube videos.",
    no_args_is_help=True,
)


def _err(msg: str) -> "typer.Exit":
    """Print ``msg`` to stderr and exit with status 1.

    Used for expected user-facing failures (invalid URL, no transcript
    available). Never echoes a traceback — those are reserved for
    genuine bugs the user can't fix.
    """
    typer.echo(msg, err=True)
    raise typer.Exit(code=1)


@app.command("version")
def version_cmd() -> None:
    """Print the youtube-transcript subpackage version and exit."""
    typer.echo(__version__)


@app.command("fetch")
def fetch_cmd(
    url: str = typer.Argument(
        ...,
        help="YouTube video URL (e.g., https://www.youtube.com/watch?v=...)",
    ),
    include_metadata: bool = typer.Option(
        True,
        "--include-metadata/--no-include-metadata",
        help="Include video title and metadata (default: true).",
    ),
) -> None:
    """Fetch transcript from a YouTube video.

    Outputs the transcript as ``[MM:SS] text`` lines prefixed with a
    header (title when available, otherwise just the video ID) and a
    ``---`` separator. Exits non-zero if the URL is invalid or the
    video has no captions.
    """
    try:
        result = fetch_transcript(url, include_metadata=include_metadata)
    except InvalidURLError as exc:
        _err(f"Error: {exc}")
    except TranscriptError as exc:
        msg = f"Error: {exc}"
        # If yt-dlp is missing and we couldn't get a transcript, hint
        # at the install command — same helpful nudge the TS tool had.
        from .metadata import is_yt_dlp_available

        if not is_yt_dlp_available():
            msg += (
                "\n\nNote: yt-dlp is not installed on your system. Installing "
                "yt-dlp might improve reliability. Install with:\n"
                "  - macOS: brew install yt-dlp\n"
                "  - Linux: sudo apt install yt-dlp (or pip install yt-dlp)\n"
                "  - Windows: choco install yt-dlp (or pip install yt-dlp)"
            )
        _err(msg)

    typer.echo(render_result(result))


def main() -> None:
    """Console-script entry point (``youtube-transcript`` on PATH)."""
    app()


if __name__ == "__main__":
    main()


__all__ = ["app", "main"]
