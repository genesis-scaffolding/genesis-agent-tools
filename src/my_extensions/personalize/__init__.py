"""personalize: read/write/edit persona and info_hierarchy files.

Stores two local personalisation files in the workspace:

- persona.md / PERSONA.md (agent's own persona)
- info_hierarchy.md / INFO_HIERARCHY.md (user's lookup routing rules)

``profile`` and ``life_story`` were retired from this CLI — they now
live on the genesis server (see ``genesis profile ...``) and the
assistant extension injects them on every turn rather than reading
local files.

No skill pairing — the subpackage is invoked directly by the agent
when it needs to read or modify the personalisation layer.
"""

from .cli import app as cli_app

METADATA: dict = {
    "description": "Read/write/edit persona and info_hierarchy files in the workspace, with version snapshots for persona. Use `genesis profile ...` for the user's profile and life story.",
    "skills": [],
    "cli_command": "personalize",
}

__all__ = ["METADATA", "cli_app"]
