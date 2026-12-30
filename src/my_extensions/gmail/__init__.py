"""Gmail: read and mark Gmail messages as read via OAuth 2.0."""

from __future__ import annotations

from .cli import app as cli_app


# Discovery metadata. The top-level ``my-extensions info`` command reads
# this to populate its discovery output, and the bootstrap TS extension
# embeds that output in the agent's system prompt. Keep it minimal:
# just enough for a stranger (human or LLM) to decide whether and how
# to use this subpackage.
#
# Keys:
#   name         short identifier; matches the typer group name and the
#                on-PATH CLI command.
#   description  one-line plain-text summary.
#   skills       list of skill directory names under ``~/.agents/skills/``
#                that pair with this subpackage.
#   cli_command  the executable name on PATH.
METADATA: dict = {
    "description": "Read Gmail messages, list inbox, mark as read, and download attachments via OAuth 2.0.",
    "skills": ["gmail"],
    "cli_command": "gmail",
}


__all__ = ["METADATA", "cli_app"]