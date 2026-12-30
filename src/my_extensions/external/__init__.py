"""External subpackage: declarative catalog for third-party CLIs.

Pairs with the ``external-clis.yaml`` file at the repo root. The
catalog declares install commands, per-workspace configs, and the
subcommand surface for each entry. ``install.sh`` consumes the same
catalog to install binaries and (when ``wrap: true``) generate
``~/.local/bin/my-<name>`` wrappers. The Python side reads the
catalog at ``my-extensions info`` time so the agent discovers every
declared CLI in one snapshot — same shape it sees for our own
Python subpackages.
"""

from .cli import app as cli_app

METADATA: dict = {
    "description": (
        "Manage per-workspace configuration for third-party CLIs declared in "
        "external-clis.yaml (install + wrapper generation handled by install.sh)."
    ),
    "skills": [],
    "cli_command": "external",
}

__all__ = ["METADATA", "cli_app"]
