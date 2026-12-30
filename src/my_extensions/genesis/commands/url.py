"""The ``genesis url`` root command (GUI deep links).

Command surface:

    genesis url <kind> [<id>] [--ui-host ...] [--cwd ...] [--json]

Prints the GUI deep link for an entity. It is a pure function of the
configured UI host — no network call, no API client.

The command is a root-level command (not a group), so
:mod:`my_extensions.genesis.cli` registers it with
``app.command("url")(url_command)``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer

from .._cli_helpers import _err, _resolve_ui_host
from ..links import LINKS, link_for, normalize_uid
from my_extensions.utils.urls import join_url


# ---------------------------------------------------------------------------
# url (GUI deep links)
# ---------------------------------------------------------------------------




def url_command(
    kind: str = typer.Argument(
        ...,
        help="What to link to: journal, task, project, contact, profile, "
             "life_story, character, dashboard, focus, calendar, "
             "statistics, settings.",
    ),
    entity_id: Optional[str] = typer.Argument(
        None,
        help="The entity id (optional — without it the link opens the page).",
    ),
    ui_host: Optional[str] = typer.Option(
        None, "--ui-host",
        help="Override the configured UI host for this call.",
    ),
    cwd: Optional[Path] = typer.Option(
        None, "--cwd",
        help="Workspace root for the config lookup (defaults to $PWD).",
    ),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Print the GUI deep link for an entity (no network call).

    The link is the configured UI host plus the UI's path convention
    for the kind — e.g. `genesis url task t-7js6hw` prints
    `http://p3:3000/tasks/t-7js6hw`. Use it when you hand the
    user a link to something they should see in the GUI; the chat
    summary stays orientation, the link is the document.

    `--json` adds the machine-readable shape (kind, id, url, ui_host,
    note). The note flags the cases where a page cannot carry the id or
    hosts several entity types.
    """
    if kind not in LINKS:
        _err(f"Unknown kind {kind!r}. Valid kinds: {', '.join(sorted(LINKS))}")
    path, note = link_for(kind, entity_id)
    base = _resolve_ui_host(cwd=cwd, flag_ui_host=ui_host)
    url = join_url(base, path)
    if as_json:
        # Report the id the URL carries (a bare tail is echoed back with
        # its prefix restored), not the raw argument, so the field
        # matches the link.
        resolved_id = normalize_uid(entity_id, LINKS[kind].uid_prefix)
        typer.echo(json.dumps({
            "kind": kind,
            "id": resolved_id,
            "url": url,
            "ui_host": base,
            "note": note,
        }, indent=2))
        return
    typer.echo(url)


