"""Command modules for the ``genesis`` CLI.

One module per command group. Each module owns a ``typer.Typer`` app
that :mod:`my_extensions.genesis.cli` grafts onto the root app with
``app.add_typer(<module>.app, name="<group>")`` — the same shape the
``genesis.profile`` and ``genesis.recurrences`` sub-packages already
use.

Why a ``commands/`` package rather than one sub-package per domain
(``genesis/tasks/cli.py`` and so on): three of the natural names are
already taken by library modules — ``genesis/auth.py`` (the auth
*library*), ``genesis/overview.py`` (the overview *builder*) and
``genesis/links.py`` (the deep-link table). A ``commands/`` package
removes every collision and keeps the whole command surface visible in
one directory.

Shared helpers live in :mod:`my_extensions.genesis._cli_helpers` — never
in a command module, so no two command modules define the same helper
twice.
"""

from __future__ import annotations

__all__ = [
    "activity",
    "auth",
    "config",
    "contacts",
    "journals",
    "overview",
    "projects",
    "task_bodies",
    "tasks",
    "time_log",
    "url",
    "xp",
]
