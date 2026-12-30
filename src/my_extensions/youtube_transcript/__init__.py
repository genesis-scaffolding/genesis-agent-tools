"""YouTube transcript extraction: Python CLI and library.

The single CLI command (``fetch``) wraps :func:`fetch_transcript` in
:mod:`my_extensions.youtube_transcript.transcript` and renders the
result as a markdown-friendly block with ``[MM:SS]`` timestamps.
"""

from __future__ import annotations


__version__ = "0.1.0"


# Re-export the typer app under a non-circular name. Imported *after*
# __version__ is defined so the cli module can import __version__
# without re-entering this module mid-init.
from .cli import app as cli_app  # noqa: E402


# Discovery metadata. The top-level ``my-extensions info`` command reads
# this to populate its discovery output, and the bootstrap TS extension
# embeds that output in the agent's system prompt. Keep it minimal:
# just enough for a stranger (human or LLM) to decide whether and how
# to use this subpackage.
#
# Keys:
#   description  one-line plain-text summary.
#   skills       list of skill directory names under ``~/.agents/skills/``
#                that pair with this subpackage.
#   cli_command  the executable name on PATH (``youtube-transcript``,
#                hyphenated shell form) — the public identifier of this
#                subpackage. The umbrella dispatch and the ``info``
#                display label both use this; the Python module name
#                (``youtube_transcript``, underscore) is internal only.
METADATA: dict = {
    "description": "Fetch transcripts from YouTube videos (with timestamps).",
    "skills": [],
    "cli_command": "youtube-transcript",
}


__all__ = ["METADATA", "cli_app", "__version__"]
