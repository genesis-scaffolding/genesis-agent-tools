"""Subagent: spawn and manage pi subagents from the CLI."""

from __future__ import annotations

__version__ = "0.1.0"

from .cli import app as cli_app, main as _main  # noqa: E402


METADATA: dict = {
    "description": "Spawn and manage pi subagents (background jobs, live events, model catalog).",
    "skills": ["subagent"],
    "cli_command": "subagent",
}


__all__ = ["METADATA", "cli_app", "__version__"]
