"""Typer sub-app for ``genesis config ...``.

Command surface:

    genesis config show [--cwd ...] [--json]
    genesis config set-ui-host URL [--cwd ...]

Both hosts live inside the resolved tokens file (``<cwd>/.pi/
genesis-tokens.json`` when ``--cwd`` is given, otherwise the nearest
ancestor's tokens file, or the pi home's). Errors exit non-zero with one line on
stderr and never expose a traceback for an ordinary API or input error.

The sub-app is grafted onto the root app by
:mod:`my_extensions.genesis.cli`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer

from .._cli_helpers import _err, _token_store
from my_extensions.utils.urls import InvalidBaseUrl, normalize_base


app = typer.Typer(help="Workspace configuration commands.")


# ---------------------------------------------------------------------------
# config (the two hosts live in the token file)
# ---------------------------------------------------------------------------




@app.command("show")
def config_show(
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Show the workspace configuration (both hosts + the config file path)."""
    store = _token_store(cwd)
    saved = store.load()
    payload = {
        "api_host": saved.api_host if saved else None,
        "ui_host": saved.ui_host if saved else None,
        "path": str(store.path),
    }
    if as_json:
        typer.echo(json.dumps(payload, indent=2))
        return
    typer.echo(f"API host: {payload['api_host'] or '(not set)'}")
    typer.echo(f"UI host: {payload['ui_host'] or '(not set)'}")
    typer.echo(f"Config file: {payload['path']}")


@app.command("set-ui-host")
def config_set_ui_host(
    url: str = typer.Argument(
        ...,
        help="The UI base URL (e.g. http://localhost:3000).",
    ),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Set the GUI base URL for this workspace (no re-authentication).

    The UI host is only an address the browser opens — it is not bound
    to the tokens, so it can be changed without logging in again. The
    API host has no setter: a token minted by one API is meaningless to
    another, so changing it means ``genesis auth login``.
    """
    store = _token_store(cwd)
    saved = store.load()
    if saved is None:
        _err(
            "Not authenticated. Run `genesis auth login --host <URL>` "
            "to set up."
        )
    try:
        normalized = normalize_base(url)
    except InvalidBaseUrl as e:
        _err(f"Invalid UI host: {e}")
    saved.ui_host = normalized
    store.save(saved)
    typer.echo(f"UI host set to {normalized}")


