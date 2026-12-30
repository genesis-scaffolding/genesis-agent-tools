"""GAC (genesis-agent-context) client: Python CLI and library.

The agent's whole interface to the Genesis Agent Context backend:
persona, protocol, daily memory, daily synthesis, and daily handover.

Transport is REST only — there is no local store. Auth mirrors the
sibling ``genesis`` subpackage: OAuth2 password grant, tokens in
``<cwd>/.pi/gac-tokens.json`` (chmod 600), silent refresh while the
access token is valid.
"""

from __future__ import annotations

# Set ``__version__`` BEFORE importing ``.cli`` because cli.py does
# ``from . import __version__`` to embed it in user-facing output.
__version__ = "0.1.0"

from .cli import app as cli_app  # noqa: E402


# Discovery metadata. The top-level ``my-extensions info`` command reads
# this to populate its discovery output. Keep it minimal: just enough
# for a stranger (human or LLM) to decide whether and how to use this
# subpackage.
#
# Keys:
#   description  one-line plain-text summary.
#   skills       list of skill directory names under ``~/.agents/skills/``
#                that pair with this subpackage.
#   cli_command  the executable name on PATH — the public identifier of
#                this subpackage.
METADATA: dict = {
    "description": "Agent context backend (persona, protocol, memory, synthesis, handover).",
    "skills": ["gac"],
    "cli_command": "gac",
}


__all__ = ["METADATA", "cli_app", "__version__"]
