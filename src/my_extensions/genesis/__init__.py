"""Genesis productivity system: Python CLI and library."""

from __future__ import annotations

# Set ``__version__`` BEFORE importing ``.cli`` because cli.py does
# ``from . import __version__`` to embed it in user-facing error
# messages. Importing cli first would hit a partially-initialized
# module and circular-import error.
__version__ = "0.1.0"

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
#                that pair with this subpackage. The CLI may render these
#                as a "pair with skill(s)" hint so the agent loads the
#                matching skill before invoking the subpackage's tools.
#   cli_command  the executable name on PATH — the public identifier of
#                this subpackage. The umbrella dispatch (the
#                ``my-extensions <cli_command> ...`` form), the
#                ``info`` display label, and the direct binary on PATH
#                all use this value. Set it to the shell command name,
#                not the Python module name (subpackages whose Python
#                name uses underscores while the CLI uses hyphens
#                expose the CLI form here).
METADATA: dict = {
    "description": "Productivity system (tasks, projects, journals, time logs, profile, life story, XP, stats).",
    "skills": ["genesis-productivity", "productivity-routines"],
    "cli_command": "genesis",
}


__all__ = ["METADATA", "cli_app", "__version__"]