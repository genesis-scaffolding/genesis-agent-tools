"""piext subpackage: pin-install pi extensions from pi-extensions.yaml.

Pairs with the ``pi-extensions.yaml`` file at the repo root. The catalog
declares the pi packages a machine should run, each with a hard version
pin enforced by :mod:`.loader`. ``install.sh`` runs ``piext install``
once per install (best effort) so every fresh machine gets the same
extensions at the same versions.
"""

from .cli import app as cli_app

METADATA: dict = {
    "description": (
        "Pin-install pi extensions declared in pi-extensions.yaml "
        "(npm/git sources with enforced version pins)."
    ),
    "skills": [],
    "cli_command": "piext",
}

__all__ = ["METADATA", "cli_app"]
