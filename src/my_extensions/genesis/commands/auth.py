"""Typer sub-app for ``genesis auth ...``.

Command surface:

    genesis auth login [--api-host ... | --host ...] [--ui-host ...]
                       [--user ...] [--password ...] [--cwd ...]
    genesis auth status [--host ...] [--cwd ...]
    genesis auth logout [--host ...] [--cwd ...]

The hosts live inside the tokens file (``<cwd>/.pi/genesis-tokens.json``
when ``--cwd`` is given, otherwise the nearest ancestor's tokens file, or
the pi home's) — there is no separate config file. Errors exit non-zero with one line on
stderr and never expose a traceback for an ordinary API or input error.

The sub-app is grafted onto the root app by
:mod:`my_extensions.genesis.cli`.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import typer

from .._cli_helpers import (
    _err,
    _resolve_api_host,
    _resolve_ui_host,
    _token_store,
)
from ..api_paths import strip_api_prefix
from ..auth import AuthClient
from ..dates import format_for_display, reset_timezone_cache


app = typer.Typer(help="Authentication commands.")


# ---------------------------------------------------------------------------
# auth
# ---------------------------------------------------------------------------


def _maybe_prompt_password(host: str, username: str) -> str:
    """Prompt for the password on stdin (no echo)."""
    import getpass

    typer.echo(f"Logging in to {host} as {username}...", err=True)
    return getpass.getpass("Password: ")


def _maybe_prompt_username() -> str:
    """Prompt for the username on stdin."""
    return typer.prompt("Username")




@app.command("login")
def auth_login(
    api_host: Optional[str] = typer.Option(
        None, "--api-host", "--host",
        help="Genesis API host (e.g. https://genesis.example.com). "
             "Prompts if not given.",
    ),
    ui_host: Optional[str] = typer.Option(
        None, "--ui-host",
        help="Genesis UI host (e.g. http://localhost:3000) — the "
             "browser GUI base. Prompts if not given.",
    ),
    username: Optional[str] = typer.Option(
        None, "--user", "-u",
        help="Username (prompts if not given).",
    ),
    password: Optional[str] = typer.Option(
        None, "--password", "-p",
        help="Password (prompted if not given). Use only in scripts; "
             "the prompt path never echoes the password.",
        hide_input=True,
    ),
    cwd: Optional[Path] = typer.Option(
        None, "--cwd",
        help="Pin token storage to <cwd>/.pi/ (no walk-up, no pi home). "
             "Omit to walk up from $PWD to the pi home.",
    ),
) -> None:
    """Log in via OAuth2 password grant and persist tokens.

    Required inputs (in order of precedence):
      - api host: --api-host (alias --host) flag > interactive prompt
      - ui host:  --ui-host flag > interactive prompt
      - username: --user flag > interactive prompt
      - password: --password flag > interactive prompt (no echo)

    Both hosts are persisted inside the resolved tokens file
    (``<cwd>/.pi/genesis-tokens.json`` when ``--cwd`` is given,
    otherwise the nearest ancestor's tokens file, or the pi home's),
    so subsequent commands don't have to be told them again. To switch servers (or workspaces),
    run ``genesis auth logout`` first, then ``genesis auth login``
    with the new --api-host.
    """
    reset_timezone_cache()
    final_host = _resolve_api_host(
        cwd=cwd, flag_host=api_host, prompt=True,
    )
    # The prefix is applied per request, not stored in the host: echo the
    # stripped host, so the message matches what the token file holds.
    final_host = strip_api_prefix(final_host)
    final_ui_host = _resolve_ui_host(
        cwd=cwd, flag_ui_host=ui_host, prompt=True,
    )
    final_user = username or _maybe_prompt_username()
    if password is None:
        password = _maybe_prompt_password(final_host, final_user)
    store = _token_store(cwd)
    auth = AuthClient(final_host, store=store)
    try:
        tokens = auth.login(final_user, password, ui_host=final_ui_host)
    except Exception as e:
        _err(f"Login failed: {e}")
    typer.echo(f"Logged in to {final_host} as {final_user}.")
    typer.echo(f"UI host: {final_ui_host}")
    typer.echo(f"Tokens stored at {store.path}")


@app.command("status")
def auth_status(
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Show current auth state (both hosts + the token expiry)."""
    final_host = _resolve_api_host(
        cwd=cwd, flag_host=host, prompt=False,
    )
    store = _token_store(cwd)
    auth = AuthClient(final_host, store=store)
    tok = auth.current()
    if tok is None:
        typer.echo("Not authenticated. Run `genesis auth login`.")
        raise typer.Exit(code=1)
    expires_at = datetime.fromtimestamp(tok.expires_at, tz=timezone.utc)
    typer.echo(f"API host: {final_host}")
    typer.echo(f"UI host: {tok.ui_host or '(not set)'}")
    typer.echo(f"Access token expires: {format_for_display(expires_at)}")


@app.command("logout")
def auth_logout(
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Clear stored tokens."""
    final_host = _resolve_api_host(
        cwd=cwd, flag_host=host, prompt=False,
    )
    store = _token_store(cwd)
    AuthClient(final_host, store=store).logout()
    typer.echo("Logged out (tokens cleared).")


