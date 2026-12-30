"""Pi sessions: list, find, and read pi coding-agent conversations."""

from __future__ import annotations

__version__ = "0.1.0"

from .cli import app as cli_app  # noqa: E402


# Discovery metadata. The top-level ``my-extensions info`` command reads
# this to populate its discovery output, and the bootstrap TS extension
# embeds that output in the agent's system prompt.
#
# Keys:
#   description  one-line plain-text summary.
#   skills       list of skill directory names under ``~/.agents/skills/``
#                that pair with this subpackage.
#   cli_command  the executable name on PATH — the public identifier of
#                this subpackage.
METADATA: dict = {
    "description": "List, find, and read pi agent session transcripts for a working directory.",
    "skills": ["pisess"],
    "cli_command": "pisess",
}


__all__ = ["METADATA", "cli_app", "__version__"]
