"""Typer CLI for the genesis productivity system.

This module is the **assembler**: it owns the root ``app``, grafts the
per-group sub-apps onto it, and holds the ``version`` root command and
the ``main()`` entry point. Every command lives in a module under
:mod:`my_extensions.genesis.commands` (one per group), and the shared
helpers live in :mod:`my_extensions.genesis._cli_helpers`.

Conventions (shared by every command group):

- All subcommands accept ``--json`` for machine-readable output.
- Date-only inputs (``YYYY-MM-DD``) for time fields are interpreted in
  the resolved local timezone; end-of-day for deadlines, start-of-day for
  appointments. Naive datetimes are also assumed local. Explicit offsets
  are honored as-is.
- The output for task-returning calls is plain markdown; pass
  ``--json`` for the raw machine-readable payload.
- ``--batch`` reads a JSON array from a file or ``-`` for stdin.
"""

from __future__ import annotations

import typer
from typer.models import TyperInfo

from . import __version__ as _genesis_version
from ._cli_helpers import close_clients
from .commands import auth as _auth
from .commands import config as _config
from .commands import contacts as _contacts
from .commands import journals as _journals
from .commands import overview as _overview
from .commands import projects as _projects
from .commands import tasks as _tasks
from .commands import time_log as _time_log
from .commands import url as _url
from .commands import xp as _xp
from .profile.cli import app as profile_app
from .recurrences.cli import app as recurrences_app


app = typer.Typer(help="CLI for the Genesis productivity system.")


app.add_typer(_auth.app, name="auth")
app.add_typer(_config.app, name="config")
app.add_typer(_projects.app, name="projects")
app.add_typer(_tasks.app, name="tasks")
app.add_typer(_contacts.app, name="contacts")
app.add_typer(_journals.app, name="journals")
app.add_typer(_time_log.app, name="time-log")
app.add_typer(_xp.app, name="xp")
app.add_typer(profile_app, name="profile")
app.add_typer(recurrences_app, name="recurrences")


class _SortableTyperInfo(TyperInfo):
    """A group descriptor that can be sorted by its public name.

    Typer's descriptors are intentionally lightweight and have no
    ordering, but CLI introspection naturally sorts the registered
    groups. Give this app's descriptors that small convenience without
    changing Typer globally.
    """

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, TyperInfo):
            return NotImplemented
        return (self.name or "") < (other.name or "")

    def __repr__(self) -> str:
        return f"TyperInfo(name={self.name!r})"


# The descriptors are created by ``add_typer``. Rebind only this app's
# instances to the sortable subclass; the registered group objects and
# their command trees remain unchanged.
for _group_info in app.registered_groups:
    _group_info.__class__ = _SortableTyperInfo


# ---------------------------------------------------------------------------
# Version
# ---------------------------------------------------------------------------


# Root-level commands (not groups). The registration order is the order
# typer renders them in ``genesis --help``.
app.command("url")(_url.url_command)
app.command("overview")(_overview.overview)
app.command("stats")(_overview.stats)


@app.command("version")
def version() -> None:
    """Print the genesis CLI version."""
    typer.echo(f"genesis {_genesis_version}")


def main() -> None:
    try:
        app()
    finally:
        # The client keeps one keep-alive HTTP connection; close it
        # when the command is done.
        close_clients()


if __name__ == "__main__":
    main()