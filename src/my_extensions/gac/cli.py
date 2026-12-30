"""Typer CLI for the GAC (genesis-agent-context) backend.

Command surface (the frozen design in ``docs/plans/gac-cli.md``)::

    gac auth       login | status | logout
    gac config     show | set-ui-host
    gac url        <kind> [<id>]
    gac persona    read | write | edit | history | restore
    gac protocol   read | write | edit | history | restore
    gac memory     append | read | list | search | edit | overwrite | delete
    gac synthesis  read | write | edit | delete
    gac handover   append | read | list | search | edit | overwrite | delete

Conventions (copied from the sibling ``genesis`` CLI):

- All subcommands accept ``--json`` for machine-readable output.
- Markdown is the default rendering; ``--json`` prints the raw payload
  with no headers and no pagination footer.
- List commands end with a pagination footer:
  ``_Showing N of M total (limit=L, offset=O, has more=yes|no, ...)._``
- ``--date`` is ``YYYY-MM-DD`` in local time and defaults to today.
- Content reads (``persona``, ``protocol``, ``memory``, ``synthesis``)
  are served from a per-workspace cache under ``<cwd>/.pi/gac-cache/``
  for 24 hours, bound to the host in the token file; ``--fresh`` bypasses
  it. Every mutating command drops the entry it changed. ``list`` /
  ``search`` and the whole ``handover`` group are never cached — the
  former are live queries (``memory list`` is the assistant extension's
  reachability probe), the latter is never read by that extension. See
  :mod:`my_extensions._context_cache`.
- Errors exit non-zero with a one-line friendly message on stderr.
  A missing document comes with a one-line recovery hint.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer

from . import __version__ as _gac_version
from ._cli_helpers import (
    _cached_read,
    _err,
    _invalidate_cache,
    _resolve_api_host,
    _resolve_client,
    _resolve_ui_host,
)
from .api.client import GacAPIError, GacClient
from .auth import AuthClient, TokenStore, token_paths
from .dates import format_for_display, normalise_date
from .formatters import (
    day_entry_template,
    format_entry_line,
    format_search_line,
    pagination_footer,
)
from .links import LINKS, link_for, normalize_uid
from .models import (
    JournalEntryCreateIn,
    JournalEntryOut,
    JournalEntryUpdateIn,
    JournalType,
    ProfileContentOut,
    ProfileEditIn,
    ProfileRestoreIn,
    ProfileWriteIn,
)
from my_extensions.utils.files import (
    resolve_required_text_input,
    resolve_text_input,
)
from my_extensions.utils.urls import InvalidBaseUrl, join_url, normalize_base


app = typer.Typer(
    help="CLI for the Genesis Agent Context backend (persona, protocol, memory, synthesis, handover)."
)

auth_app = typer.Typer(help="Authentication commands.")
config_app = typer.Typer(help="Workspace configuration commands.")
synthesis_app = typer.Typer(help="Daily synthesis commands.", no_args_is_help=True)

app.add_typer(auth_app, name="auth")
app.add_typer(config_app, name="config")
app.add_typer(synthesis_app, name="synthesis")
# ``memory`` and ``handover`` are mounted further down, once their
# shared factory (and the journal-type constants it needs) exist.


# Default page size for the list commands. Keeps output readable in the
# agent's context window and predictable across endpoints.
DEFAULT_PAGE_SIZE: int = 30


# ``--fresh`` help text, shared by every cached read command.
FRESH_HELP: str = (
    "Bypass the local context cache and re-fetch from the server. "
    "The cache is updated when the fetch succeeds; a failed fetch fails "
    "the command (stale content is never served in its place)."
)


#: The pinned journal type behind each command group. The CLI never
#: exposes a ``--type`` flag: the type belongs to the group.
MEMORY_TYPE = JournalType.MEMORY.value
SYNTHESIS_TYPE = JournalType.MEMORY_SYNTHESIS.value
HANDOVER_TYPE = JournalType.DAILY_HANDOVER.value


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _print_json(obj: object) -> None:
    """Print a JSON payload (no formatting beyond indentation)."""
    typer.echo(json.dumps(obj, indent=2, default=str))


def _api_error(e: GacAPIError) -> None:
    """Translate an API error into a friendly one-line CLI error.

    401 collapses to the canonical "not authenticated" message so the
    agent always sees the same recovery instruction regardless of
    whether the tokens were missing, expired, or rejected.
    """
    if e.status == 401:
        _err("Not authenticated. Run `gac auth login --host <URL>` to set up.")
    _err(str(e))


def _maybe_prompt_password(host: str, username: str) -> str:
    """Prompt for the password on stdin (no echo)."""
    import getpass

    typer.echo(f"Logging in to {host} as {username}...", err=True)
    return getpass.getpass("Password: ")


def _maybe_prompt_username() -> str:
    """Prompt for the username on stdin."""
    return typer.prompt("Username")


def _read_input(
    flag_value: Optional[str],
    file_value: Optional[Path],
    *,
    flag_name: str,
    file_name: str,
) -> Optional[str]:
    """Resolve a text flag against its file counterpart.

    Thin wrapper over :func:`my_extensions.utils.files.resolve_text_input`
    that turns the shared failure into the gac CLI's one-line error
    convention (message on stderr, exit 1). Returns ``None`` when
    neither side was given; required-ness is the caller's job.
    """
    return resolve_text_input(
        flag_value, file_value,
        flag_name=flag_name, file_name=file_name,
        on_error=_err,
    )


def _read_required(
    flag_value: Optional[str],
    file_value: Optional[Path],
    *,
    flag_name: str,
    file_name: str,
) -> str:
    """Resolve a text flag against its file counterpart; one is required."""
    return resolve_required_text_input(
        flag_value, file_value,
        flag_name=flag_name, file_name=file_name,
        on_error=_err,
    )


def _day(date: Optional[str]) -> str:
    """Normalise a ``--date`` flag to the ``YYYY-MM-DD`` wire form."""
    try:
        return normalise_date(date)
    except ValueError as e:
        _err(str(e))


def _find_or_err(
    client: GacClient,
    type_: str,
    day: str,
    *,
    group: str,
    missing_hint: str,
) -> JournalEntryOut:
    """Return the (type, day) entry or exit with a recovery hint."""
    try:
        entry = client.find_day_entry(type_, day)
    except GacAPIError as e:
        _api_error(e)
    if entry is None:
        _err(f"No {group} entry for {day}. {missing_hint}")
    return entry


def _ensure_day_entry(
    client: GacClient,
    type_: str,
    day: str,
    *,
    group: str,
    kind: str,
) -> JournalEntryOut:
    """Return the (type, day) entry, creating it when missing.

    The auto-create half of the append fast path: the day may not have
    started yet, and the append must still work.

    A missing entry is created with the day's template (an H1 with the
    day's name and date, plus one line describing the entry) rather
    than empty content. The backend's append endpoint inserts a
    ``\\n\\n---\\n\\n`` separator before every block; on an empty entry
    that separator would dangle at the head of the document with the
    first block under an empty section.

    A duplicate-create rejection (the server enforces one entry per
    type per day) means someone else created the entry in between the
    lookup and the create. When the entry is discoverable we adopt it
    and carry on; otherwise the duplicate error is surfaced with the
    existing UID.
    """
    try:
        return client.ensure_day_entry(
            type_, day, content=day_entry_template(day, kind=kind)
        )
    except GacAPIError as e:
        if e.status in (400, 409) and "already exists" in str(e):
            try:
                existing = client.find_day_entry(type_, day)
            except GacAPIError:
                existing = None
            if existing is not None:
                return existing
            _err(
                f"{e}. A {group} entry already owns {day}. "
                f"Find it with `gac {group} list` and edit it instead."
            )
        _api_error(e)


def _unique_replace(content: str, old: str, new: str, *, what: str) -> str:
    """Replace ``old`` with ``new``, requiring exactly one occurrence."""
    if old == "":
        _err("--old is empty; nothing to replace")
    occurrences = content.count(old)
    if occurrences == 0:
        _err(f"--old not found in {what}.")
    if occurrences > 1:
        _err(
            f"--old appears {occurrences} times in {what}; it must be "
            f"unique. Refine --old, or use `overwrite` to replace the "
            f"whole entry."
        )
    return content.replace(old, new, 1)


def _print_entry(entry: JournalEntryOut, *, kind: str, as_json: bool) -> None:
    """Render one journal entry (markdown default, raw JSON on demand)."""
    if as_json:
        _print_json(entry.model_dump(mode="json"))
        return
    day = entry.reference_date or entry.date
    body = f"# {kind} {day} (uid {entry.uid})\n\n{entry.content}"
    typer.echo(body)


def _print_list_page(
    items: list,
    total: int,
    offset: int,
    limit: int,
    *,
    filters: dict,
    empty_message: str,
    render,
) -> None:
    """Render a paginated list plus the pagination footer."""
    if not items:
        typer.echo(empty_message)
    else:
        for item in items:
            typer.echo(render(item))
    typer.echo(pagination_footer(len(items), total, offset, limit, filters=filters))


def _drop_day_cache(
    cwd: Optional[Path], cache_prefix: Optional[str], day: str,
) -> None:
    """Invalidate ``<cache_prefix>-<day>`` after a successful mutation.

    A no-op for uncached groups (``handover``), so the shared day-group
    factory can call it unconditionally.
    """
    if cache_prefix is None:
        return
    _invalidate_cache(cwd, f"{cache_prefix}-{day}")


# ---------------------------------------------------------------------------
# auth
# ---------------------------------------------------------------------------


@auth_app.command("login")
def auth_login(
    api_host: Optional[str] = typer.Option(
        None, "--api-host", "--host",
        help="GAC API host (e.g. http://localhost:8765). Prompts if not given.",
    ),
    ui_host: Optional[str] = typer.Option(
        None, "--ui-host",
        help="GAC UI host (e.g. http://localhost:3001) — the browser "
             "GUI base. Prompts if not given.",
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
        help="Workspace root for token storage (defaults to $PWD).",
    ),
) -> None:
    """Log in via OAuth2 password grant and persist tokens.

    The API host and the UI host are persisted inside the tokens file at
    ``<cwd>/.pi/gac-tokens.json`` (chmod 600), so subsequent commands
    don't have to be told them again. To switch servers (or workspaces),
    run ``gac auth logout`` first, then ``gac auth login`` with the
    new --api-host.
    """
    final_host = _resolve_api_host(cwd=cwd, flag_host=api_host, prompt=True)
    final_ui_host = _resolve_ui_host(
        cwd=cwd, flag_ui_host=ui_host, prompt=True,
    )
    final_user = username or _maybe_prompt_username()
    if password is None:
        password = _maybe_prompt_password(final_host, final_user)
    store = TokenStore(token_paths(cwd or Path.cwd()).tokens_path)
    auth = AuthClient(final_host, store=store)
    try:
        auth.login(final_user, password, ui_host=final_ui_host)
    except Exception as e:
        _err(f"Login failed: {e}")
    typer.echo(f"Logged in to {final_host} as {final_user}.")
    typer.echo(f"UI host: {final_ui_host}")
    typer.echo(f"Tokens stored at {store.path}")


@auth_app.command("status")
def auth_status(
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Show current auth state (both hosts + the token expiry)."""
    final_host = _resolve_api_host(cwd=cwd, flag_host=host, prompt=False)
    store = TokenStore(token_paths(cwd or Path.cwd()).tokens_path)
    auth = AuthClient(final_host, store=store)
    tok = auth.current()
    if tok is None:
        typer.echo("Not authenticated. Run `gac auth login`.")
        raise typer.Exit(code=1)
    from datetime import datetime, timezone

    expires_at = datetime.fromtimestamp(tok.expires_at, tz=timezone.utc)
    typer.echo(f"API host: {final_host}")
    typer.echo(f"UI host: {tok.ui_host or '(not set)'}")
    typer.echo(f"Access token expires: {format_for_display(expires_at)}")


@auth_app.command("logout")
def auth_logout(
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Clear stored tokens."""
    final_host = _resolve_api_host(cwd=cwd, flag_host=host, prompt=False)
    store = TokenStore(token_paths(cwd or Path.cwd()).tokens_path)
    AuthClient(final_host, store=store).logout()
    typer.echo("Logged out (tokens cleared).")


# ---------------------------------------------------------------------------
# config (the two hosts live in the token file)
# ---------------------------------------------------------------------------


@config_app.command("show")
def config_show(
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Show the workspace configuration (both hosts + the config file path)."""
    store = TokenStore(token_paths(cwd or Path.cwd()).tokens_path)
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


@config_app.command("set-ui-host")
def config_set_ui_host(
    url: str = typer.Argument(
        ...,
        help="The UI base URL (e.g. http://localhost:3001).",
    ),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Set the GUI base URL for this workspace (no re-authentication).

    The UI host is only an address the browser opens — it is not bound
    to the tokens, so it can be changed without logging in again. The
    API host has no setter: a token minted by one API is meaningless to
    another, so changing it means ``gac auth login``.
    """
    store = TokenStore(token_paths(cwd or Path.cwd()).tokens_path)
    saved = store.load()
    if saved is None:
        _err(
            "Not authenticated. Run `gac auth login --host <URL>` to set up."
        )
    try:
        normalized = normalize_base(url)
    except InvalidBaseUrl as e:
        _err(f"Invalid UI host: {e}")
    saved.ui_host = normalized
    store.save(saved)
    typer.echo(f"UI host set to {normalized}")


# ---------------------------------------------------------------------------
# url (GUI deep links)
# ---------------------------------------------------------------------------


@app.command("url")
def url_command(
    kind: str = typer.Argument(
        ...,
        help="What to link to: memory, handover, synthesis, persona, "
             "protocol, settings.",
    ),
    entity_id: Optional[str] = typer.Argument(
        None,
        help="The entry id (optional — without it the link opens the page).",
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
    """Print the GUI deep link for an entry (no network call).

    The link is the configured UI host plus the UI's path convention
    for the kind — e.g. `gac url handover j-2kwz1e` prints
    `http://p3:3001/memory?uid=j-2kwz1e`. Use it when you hand the user
    a link to something they should see in the GUI; the chat summary
    stays orientation, the link is the document.

    Pass the full uid (the `j-<tail>` form, as in `gac memory list` / the
    append/overwrote confirmations). A bare tail is accepted and its
    prefix is restored, but the full form is the one to copy.

    `--json` adds the machine-readable shape (kind, id, url, ui_host,
    note). The note flags the cases where the page hosts several entity
    types (memory, synthesis and handover all live on the Memory page).
    """
    if kind not in LINKS:
        _err(f"Unknown kind {kind!r}. Valid kinds: {', '.join(sorted(LINKS))}")
    path, query, note = link_for(kind, entity_id)
    base = _resolve_ui_host(cwd=cwd, flag_ui_host=ui_host)
    url = join_url(base, path, query)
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


# ---------------------------------------------------------------------------
# persona + protocol (the profile store)
# ---------------------------------------------------------------------------


def _make_document_group(
    target: str,
    *,
    group: str,
    label: str,
    help_text: str,
    cache_key: str,
) -> typer.Typer:
    """Build the persona / protocol command group.

    Both groups are the same facade with a pinned target:
    ``persona`` operates on ``profile.md``, ``protocol`` on
    ``protocol.md``. The verbs and flags are identical, so they share
    one implementation and differ only in the target, the help text, and
    the local-cache key.

    The document is cached under ``<cwd>/.pi/gac-cache/<cache_key>.json``
    (see :mod:`my_extensions._context_cache`): ``read`` serves from it
    while it is fresh, and every mutating verb drops it.
    """
    sub = typer.Typer(help=help_text, no_args_is_help=True)

    @sub.command("read")
    def read_cmd(
        as_json: bool = typer.Option(False, "--json"),
        cwd: Optional[Path] = typer.Option(None, "--cwd"),
        host: Optional[str] = typer.Option(None, "--host"),
        fresh: bool = typer.Option(False, "--fresh", help=FRESH_HELP),
    ) -> None:
        """Read the current document (served from the local cache)."""
        client = _resolve_client(cwd, host)

        def fetch() -> Optional[str]:
            try:
                out = client.read_target(target)
            except GacAPIError as e:
                _api_error(e)
            if out is None:
                return None
            # The whole response body is cached, not just the text, so a
            # warm read renders exactly like a cold one (same `path`).
            return out.model_dump_json()

        out = _cached_read(
            cwd, host, cache_key, fetch, model=ProfileContentOut, fresh=fresh
        )
        if out is None:
            _err(
                f"No {label} on the server yet. Create it with "
                f"`gac {group} write --content \"...\"`."
            )
        if as_json:
            _print_json(
                {
                    "target": out.target.value,
                    "path": out.path,
                    "content": out.content,
                }
            )
            return
        # Raw body only: byte-for-byte the canonical document, no header.
        # nl=False so a trailing newline already in the content is the only
        # one (a second would not round-trip through ``edit --old-file``).
        typer.echo(out.content, nl=False)

    @sub.command("write")
    def write_cmd(
        content: Optional[str] = typer.Option(
            None, "--content",
            help="New document contents (verbatim). Conflicts with --content-file.",
        ),
        content_file: Optional[Path] = typer.Option(
            None, "--content-file",
            help="Path to a file whose contents are written verbatim ('-' = stdin). "
                 "Conflicts with --content.",
        ),
        note: Optional[str] = typer.Option(
            None, "--note",
            help="Optional audit note recorded alongside the snapshot. "
                 "Conflicts with --note-file.",
        ),
        note_file: Optional[Path] = typer.Option(
            None, "--note-file",
            help="Path to a file holding the audit note ('-' = stdin). "
                 "Conflicts with --note.",
        ),
        as_json: bool = typer.Option(False, "--json"),
        cwd: Optional[Path] = typer.Option(None, "--cwd"),
        host: Optional[str] = typer.Option(None, "--host"),
    ) -> None:
        """Overwrite the document (creates a snapshot)."""
        note = _read_input(
            note, note_file,
            flag_name="--note", file_name="--note-file",
        )
        body = _read_required(
            content, content_file,
            flag_name="--content", file_name="--content-file",
        )
        client = _resolve_client(cwd, host)
        try:
            out = client.write_target(target, ProfileWriteIn(content=body, note=note))
        except GacAPIError as e:
            _api_error(e)
        _invalidate_cache(cwd, cache_key)
        if as_json:
            _print_json(out.model_dump(mode="json"))
            return
        lines = [f"Wrote {out.bytes_written} bytes to {out.target.value} on the server"]
        lines.append(f"server-path: {out.path}")
        if out.snapshot:
            lines.append(f"snapshot: {out.snapshot}")
        if note:
            lines.append(f"note: {note}")
        typer.echo("\n".join(lines))

    @sub.command("edit")
    def edit_cmd(
        old: Optional[str] = typer.Option(
            None, "--old",
            help="Text to find. Must be non-empty and match exactly once "
                 "unless --global-replace is given. Conflicts with --old-file.",
        ),
        old_file: Optional[Path] = typer.Option(
            None, "--old-file",
            help="Path to a file holding the text to find ('-' = stdin). "
                 "Conflicts with --old.",
        ),
        new: Optional[str] = typer.Option(
            None, "--new",
            help="Replacement text. May be empty (deletion). Conflicts with --new-file.",
        ),
        new_file: Optional[Path] = typer.Option(
            None, "--new-file",
            help="Path to a file holding the replacement text ('-' = stdin). "
                 "Conflicts with --new.",
        ),
        global_replace: bool = typer.Option(
            False, "--global-replace/--no-global-replace",
            help="Replace every occurrence of --old (default: first only).",
        ),
        note: Optional[str] = typer.Option(
            None, "--note",
            help="Optional audit note recorded alongside the snapshot. "
                 "Conflicts with --note-file.",
        ),
        note_file: Optional[Path] = typer.Option(
            None, "--note-file",
            help="Path to a file holding the audit note ('-' = stdin). "
                 "Conflicts with --note.",
        ),
        as_json: bool = typer.Option(False, "--json"),
        cwd: Optional[Path] = typer.Option(None, "--cwd"),
        host: Optional[str] = typer.Option(None, "--host"),
    ) -> None:
        """Replace --old with --new in the document."""
        note = _read_input(
            note, note_file,
            flag_name="--note", file_name="--note-file",
        )
        old_text = _read_required(
            old, old_file, flag_name="--old", file_name="--old-file",
        )
        new_text = _read_required(
            new, new_file, flag_name="--new", file_name="--new-file",
        )
        if old_text == "":
            _err("--old is empty; nothing to replace")
        client = _resolve_client(cwd, host)
        try:
            out = client.edit_target(
                target,
                ProfileEditIn(
                    old_text=old_text,
                    new_text=new_text,
                    global_replace=global_replace,
                    note=note,
                ),
            )
        except GacAPIError as e:
            _api_error(e)
        _invalidate_cache(cwd, cache_key)
        if as_json:
            _print_json(out.model_dump(mode="json"))
            return
        plural = "" if out.replacements == 1 else "s"
        lines = [
            f"Wrote {out.bytes_written} bytes to {out.target.value} on the server"
            + (f" (replaced {out.replacements} occurrence{plural})"
               if out.replacements else "")
        ]
        lines.append(f"server-path: {out.path}")
        if out.snapshot:
            lines.append(f"snapshot: {out.snapshot}")
        if note:
            lines.append(f"note: {note}")
        typer.echo("\n".join(lines))

    @sub.command("history")
    def history_cmd(
        limit: Optional[int] = typer.Option(
            None, "--limit",
            help="At most N snapshots (newest first). Default: no cap.",
        ),
        as_json: bool = typer.Option(False, "--json"),
        cwd: Optional[Path] = typer.Option(None, "--cwd"),
        host: Optional[str] = typer.Option(None, "--host"),
    ) -> None:
        """List snapshots of the document (newest first)."""
        client = _resolve_client(cwd, host)
        try:
            out = client.target_history(target, limit=limit)
        except GacAPIError as e:
            _api_error(e)
        if as_json:
            _print_json(out.model_dump(mode="json"))
            return
        if not out.rows:
            typer.echo(f"No versions found for {label}.")
            typer.echo(
                pagination_footer(0, out.total, 0, limit or out.total)
            )
            return
        lines = [f"Versions of {label} (newest first):", ""]
        for row in out.rows:
            note = f"  note={row.note!r}" if row.note else ""
            sha = (row.sha or "")[:12]
            lines.append(
                f"  {row.ts}  size={row.size:>6}  sha={sha}  "
                f"cmd={row.command}{note}"
            )
        typer.echo("\n".join(lines))
        typer.echo(
            pagination_footer(len(out.rows), out.total, 0, limit or out.total)
        )

    @sub.command("restore")
    def restore_cmd(
        version: str = typer.Option(
            ..., "--version",
            help=(
                "Snapshot ts to restore. Accepts the raw UTC form "
                "(YYYY-MM-DDTHHMMSSfffZ), a unique prefix of it, or the "
                "bare .md filename. Errors on ambiguous prefix."
            ),
        ),
        note: Optional[str] = typer.Option(
            None, "--note",
            help="Optional audit note recorded on the pre-restore snapshot. "
                 "Conflicts with --note-file.",
        ),
        note_file: Optional[Path] = typer.Option(
            None, "--note-file",
            help="Path to a file holding the audit note ('-' = stdin). "
                 "Conflicts with --note.",
        ),
        as_json: bool = typer.Option(False, "--json"),
        cwd: Optional[Path] = typer.Option(None, "--cwd"),
        host: Optional[str] = typer.Option(None, "--host"),
    ) -> None:
        """Restore the document from a snapshot."""
        note = _read_input(
            note, note_file,
            flag_name="--note", file_name="--note-file",
        )
        client = _resolve_client(cwd, host)
        try:
            out = client.restore_target(
                target, ProfileRestoreIn(version=version, note=note)
            )
        except GacAPIError as e:
            _api_error(e)
        _invalidate_cache(cwd, cache_key)
        if as_json:
            _print_json(out.model_dump(mode="json"))
            return
        lines = [
            f"Restored {out.target.value} from snapshot {out.applied_filename}",
            f"applied size: {out.applied_size} bytes",
        ]
        if out.pre_restore_snapshot:
            lines.append(f"pre-restore snapshot: {out.pre_restore_snapshot}")
        typer.echo("\n".join(lines))

    return sub


persona_app = _make_document_group(
    "profile",
    group="persona",
    label="persona",
    help_text="Persona (profile.md) commands.",
    cache_key="persona",
)
protocol_app = _make_document_group(
    "protocol",
    group="protocol",
    label="protocol",
    help_text="Operating protocol (protocol.md) commands.",
    cache_key="protocol",
)
app.add_typer(persona_app, name="persona")
app.add_typer(protocol_app, name="protocol")


# ---------------------------------------------------------------------------
# memory + handover (the day groups)
# ---------------------------------------------------------------------------


def _make_day_group(
    *,
    type_const: str,
    group: str,
    label: str,
    kind: str,
    help_text: str,
    cache_prefix: Optional[str] = None,
) -> typer.Typer:
    """Build a day-anchored command group (``memory`` / ``handover``).

    Both groups are the same facade over a day-anchored journal type:
    ``memory`` pins the ``memory`` journal type, ``handover`` pins
    ``daily-handover``. The verbs and flags are identical — one entry
    per day, append / read / list / search / edit / overwrite / delete
    — so they share one implementation and differ only in the pinned
    type and the strings that mention it.

    This mirrors :func:`_make_document_group` (persona / protocol):
    parity between the two groups is structural, not conventional. A
    verb added to one group is added to both by construction, so the
    two surfaces cannot drift apart.

    The closure supplies the entity-specific bits:

    - ``type_const`` — the pinned journal type for every call.
    - ``group`` — the command-group name, used in the recovery hints
      (``gac <group> append --date <day> "..."``) and the messages.
    - ``label`` — the noun used in the error hints (``memory entry``
      vs ``handover entry``) and the entry heading.
    - ``kind`` — the day-entry template / list-preview key.
    - ``cache_prefix`` — when set, ``read`` serves from
      ``<cwd>/.pi/gac-cache/<cache_prefix>-<day>.json`` and every
      mutating verb drops that file. ``memory`` is read by the assistant
      extension on every session start and is cached; ``handover`` is
      never read there, so it stays a straight network call (``None``).
    """
    sub = typer.Typer(help=help_text, no_args_is_help=True)
    entry_kind = label.title()

    @sub.command("append")
    def append_cmd(
        text: Optional[str] = typer.Argument(
            None,
            help="The block to append, verbatim. No timestamp is added. "
                 "Conflicts with --content-file.",
        ),
        content_file: Optional[Path] = typer.Option(
            None, "--content-file",
            help="Path to a file whose contents are appended verbatim "
                 "('-' = stdin). Conflicts with the TEXT argument.",
        ),
        legacy_text_file: Optional[Path] = typer.Option(
            None, "--text-file", hidden=True,
            help="Deprecated alias for --content-file.",
        ),
        date: Optional[str] = typer.Option(
            None, "--date",
            help="Day to append to (YYYY-MM-DD). Defaults to today.",
        ),
        as_json: bool = typer.Option(False, "--json"),
        cwd: Optional[Path] = typer.Option(None, "--cwd"),
        host: Optional[str] = typer.Option(None, "--host"),
    ) -> None:
        """Append one block to the day's entry.

        The fast path: one verbatim block, no full-file edit. The
        day's entry is created automatically when it doesn't exist yet,
        so this never fails just because the day hasn't started. An
        auto-created entry starts with the day's header template, so
        the separator before the first block doesn't dangle at the top.
        """
        # ``--text-file`` is the pre-rename name of ``--content-file``.
        # It stays as a hidden alias so existing callers keep working;
        # ``--help`` only advertises the documented flag.
        if content_file is not None and legacy_text_file is not None:
            _err("Pass either --content-file or --text-file, not both.")
        source_file = content_file if content_file is not None else legacy_text_file
        block = _read_required(
            text, source_file, flag_name="TEXT", file_name="--content-file",
        )
        day = _day(date)
        client = _resolve_client(cwd, host)
        entry = _ensure_day_entry(
            client, type_const, day, group=group, kind=kind
        )
        try:
            updated = client.append_journal(entry.uid, block)
        except GacAPIError as e:
            _api_error(e)
        _drop_day_cache(cwd, cache_prefix, day)
        if as_json:
            _print_json(updated.model_dump(mode="json"))
            return
        typer.echo(f"Appended to {group} {day} [{updated.uid}].")

    @sub.command("read", help=f"Read the day's raw {label} entry.")
    def read_cmd(
        date: Optional[str] = typer.Option(
            None, "--date",
            help="Day to read (YYYY-MM-DD). Defaults to today.",
        ),
        as_json: bool = typer.Option(False, "--json"),
        cwd: Optional[Path] = typer.Option(None, "--cwd"),
        host: Optional[str] = typer.Option(None, "--host"),
        fresh: bool = typer.Option(False, "--fresh", help=FRESH_HELP),
    ) -> None:
        """Read the day's raw entry."""
        day = _day(date)
        client = _resolve_client(cwd, host)

        def fetch() -> str:
            entry = _find_or_err(
                client,
                type_const,
                day,
                group=group,
                missing_hint=(
                    f'Start one with `gac {group} append --date {day} "..."`.'
                ),
            )
            # The whole entry is cached (uid and dates included) so a warm
            # read renders exactly like a cold one.
            return entry.model_dump_json()

        if cache_prefix is None:
            # ``handover`` is never cached (the extension never reads it),
            # so this branch never touches the filesystem.
            entry = JournalEntryOut.model_validate_json(fetch())
        else:
            entry = _cached_read(
                cwd,
                host,
                f"{cache_prefix}-{day}",
                fetch,
                model=JournalEntryOut,
                fresh=fresh,
            )
        _print_entry(entry, kind=entry_kind, as_json=as_json)

    @sub.command(
        "list", help=f"List {label} days with a first-line preview of each."
    )
    def list_cmd(
        date_start: Optional[str] = typer.Option(
            None, "--date-start", help="Earliest day to include (YYYY-MM-DD)."
        ),
        date_end: Optional[str] = typer.Option(
            None, "--date-end", help="Latest day to include (YYYY-MM-DD)."
        ),
        limit: int = typer.Option(
            DEFAULT_PAGE_SIZE, "--limit",
            help=f"Page size (default: {DEFAULT_PAGE_SIZE}).",
        ),
        offset: int = typer.Option(0, "--offset", help="Pagination offset (default: 0)."),
        as_json: bool = typer.Option(False, "--json"),
        cwd: Optional[Path] = typer.Option(None, "--cwd"),
        host: Optional[str] = typer.Option(None, "--host"),
    ) -> None:
        """List the days that have an entry, newest first, paginated."""
        client = _resolve_client(cwd, host)
        try:
            out = client.list_journals(
                type=type_const,
                date_start=date_start,
                date_end=date_end,
                offset=offset,
                limit=limit,
            )
        except GacAPIError as e:
            _api_error(e)
        if as_json:
            _print_json(
                {
                    "items": [j.model_dump(mode="json") for j in out.items],
                    "total": out.total,
                    "offset": out.offset,
                    "limit": out.limit,
                }
            )
            return
        _print_list_page(
            out.items,
            out.total,
            out.offset,
            out.limit,
            filters={
                "type": type_const,
                "date_start": date_start,
                "date_end": date_end,
            },
            empty_message=f"No {group} entries found.",
            render=lambda j: format_entry_line(j, kind=kind),
        )

    @sub.command(
        "search",
        help=f"Search {label} entries by content (token-scored, best match first).",
    )
    def search_cmd(
        query: str = typer.Argument(..., help="Search query (space-separated tokens)."),
        date_start: Optional[str] = typer.Option(
            None, "--date-start", help="Earliest day to include (YYYY-MM-DD)."
        ),
        date_end: Optional[str] = typer.Option(
            None, "--date-end", help="Latest day to include (YYYY-MM-DD)."
        ),
        limit: int = typer.Option(
            DEFAULT_PAGE_SIZE, "--limit",
            help=f"Max hits (default: {DEFAULT_PAGE_SIZE}).",
        ),
        as_json: bool = typer.Option(False, "--json"),
        cwd: Optional[Path] = typer.Option(None, "--cwd"),
        host: Optional[str] = typer.Option(None, "--host"),
    ) -> None:
        """Search the entries of one kind by content, token-scored."""
        client = _resolve_client(cwd, host)
        try:
            out = client.search_journals(
                query,
                type=type_const,
                date_from=date_start,
                date_to=date_end,
                limit=limit,
            )
        except GacAPIError as e:
            _api_error(e)
        if as_json:
            _print_json(
                {
                    "items": [i.model_dump(mode="json") for i in out.items],
                    "total": out.total,
                    "query": out.query,
                }
            )
            return
        if not out.items:
            typer.echo(f"No {group} entries match {query!r}.")
        else:
            for item in out.items:
                typer.echo(format_search_line(item))
        typer.echo(
            pagination_footer(
                len(out.items), out.total, 0, limit,
                filters={"type": type_const, "query": query},
            )
        )

    @sub.command("edit")
    def edit_cmd(
        old: Optional[str] = typer.Option(
            None, "--old",
            help="Text to replace. Must appear exactly once. Conflicts with --old-file.",
        ),
        old_file: Optional[Path] = typer.Option(
            None, "--old-file",
            help="Path to a file holding the text to replace ('-' = stdin). "
                 "Conflicts with --old.",
        ),
        new: Optional[str] = typer.Option(
            None, "--new",
            help="Replacement text. May be empty (deletion). Conflicts with --new-file.",
        ),
        new_file: Optional[Path] = typer.Option(
            None, "--new-file",
            help="Path to a file holding the replacement text ('-' = stdin). "
                 "Conflicts with --new.",
        ),
        date: Optional[str] = typer.Option(
            None, "--date", help="Day to edit (YYYY-MM-DD). Defaults to today."
        ),
        as_json: bool = typer.Option(False, "--json"),
        cwd: Optional[Path] = typer.Option(None, "--cwd"),
        host: Optional[str] = typer.Option(None, "--host"),
    ) -> None:
        """Surgically replace one occurrence of --old with --new."""
        old_text = _read_required(
            old, old_file, flag_name="--old", file_name="--old-file",
        )
        new_text = _read_required(
            new, new_file, flag_name="--new", file_name="--new-file",
        )
        day = _day(date)
        client = _resolve_client(cwd, host)
        entry = _find_or_err(
            client,
            type_const,
            day,
            group=group,
            missing_hint=(
                f'Start one with `gac {group} append --date {day} "..."`.'
            ),
        )
        new_content = _unique_replace(
            entry.content, old_text, new_text, what=f"{group} {day}"
        )
        try:
            updated = client.update_journal(
                entry.uid, JournalEntryUpdateIn(content=new_content)
            )
        except GacAPIError as e:
            _api_error(e)
        _drop_day_cache(cwd, cache_prefix, day)
        if as_json:
            _print_json(updated.model_dump(mode="json"))
            return
        typer.echo(f"Edited {group} {day} [{updated.uid}].")

    @sub.command(
        "overwrite", help=f"Replace the day's {label} entry with new content."
    )
    def overwrite_cmd(
        content: Optional[str] = typer.Option(
            None, "--content", help="New content (verbatim). Conflicts with --content-file."
        ),
        content_file: Optional[Path] = typer.Option(
            None, "--content-file",
            help="Path to a file whose contents are written verbatim ('-' = stdin). "
                 "Conflicts with --content.",
        ),
        date: Optional[str] = typer.Option(
            None, "--date", help="Day to overwrite (YYYY-MM-DD). Defaults to today."
        ),
        as_json: bool = typer.Option(False, "--json"),
        cwd: Optional[Path] = typer.Option(None, "--cwd"),
        host: Optional[str] = typer.Option(None, "--host"),
    ) -> None:
        """Replace the day's entry content wholesale."""
        body = _read_required(
            content, content_file,
            flag_name="--content", file_name="--content-file",
        )
        day = _day(date)
        client = _resolve_client(cwd, host)
        entry = _find_or_err(
            client,
            type_const,
            day,
            group=group,
            missing_hint=(
                f'Start one with `gac {group} append --date {day} "..."`.'
            ),
        )
        try:
            updated = client.update_journal(
                entry.uid, JournalEntryUpdateIn(content=body)
            )
        except GacAPIError as e:
            _api_error(e)
        _drop_day_cache(cwd, cache_prefix, day)
        if as_json:
            _print_json(updated.model_dump(mode="json"))
            return
        typer.echo(f"Overwrote {group} {day} [{updated.uid}].")

    @sub.command("delete", help=f"Delete the day's {label} entry.")
    def delete_cmd(
        date: Optional[str] = typer.Option(
            None, "--date", help="Day to delete (YYYY-MM-DD). Defaults to today."
        ),
        as_json: bool = typer.Option(False, "--json"),
        cwd: Optional[Path] = typer.Option(None, "--cwd"),
        host: Optional[str] = typer.Option(None, "--host"),
    ) -> None:
        """Delete the day's entry."""
        day = _day(date)
        client = _resolve_client(cwd, host)
        entry = _find_or_err(
            client,
            type_const,
            day,
            group=group,
            missing_hint="There is nothing to delete for that day.",
        )
        try:
            ok = client.delete_journal(entry.uid)
        except GacAPIError as e:
            _api_error(e)
        if not ok:
            _err(f"No {group} entry for {day} (nothing to delete).")
        _drop_day_cache(cwd, cache_prefix, day)
        if as_json:
            _print_json({"uid": entry.uid, "date": day, "deleted": True})
            return
        typer.echo(f"Deleted {group} {day} [{entry.uid}].")

    return sub


memory_app = _make_day_group(
    type_const=MEMORY_TYPE,
    group="memory",
    label="memory",
    kind="memory",
    help_text="Daily memory commands.",
    cache_prefix="memory",
)
handover_app = _make_day_group(
    type_const=HANDOVER_TYPE,
    group="handover",
    label="handover",
    kind="handover",
    help_text="Daily handover commands.",
)
app.add_typer(memory_app, name="memory")
app.add_typer(handover_app, name="handover")


# ---------------------------------------------------------------------------
# synthesis
# ---------------------------------------------------------------------------


#: Cache key prefix for the day-anchored synthesis entries.
SYNTHESIS_CACHE_PREFIX = "synthesis"


@synthesis_app.command("read")
def synthesis_read(
    date: Optional[str] = typer.Option(
        None, "--date", help="Day to read (YYYY-MM-DD). Defaults to today."
    ),
    as_json: bool = typer.Option(False, "--json"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    host: Optional[str] = typer.Option(None, "--host"),
    fresh: bool = typer.Option(False, "--fresh", help=FRESH_HELP),
) -> None:
    """Read the day's synthesis entry (served from the local cache)."""
    day = _day(date)
    client = _resolve_client(cwd, host)

    def fetch() -> str:
        entry = _find_or_err(
            client,
            SYNTHESIS_TYPE,
            day,
            group="synthesis",
            missing_hint=(
                f"Write one with `gac synthesis write --date {day} --content \"...\"`."
            ),
        )
        return entry.model_dump_json()

    entry = _cached_read(
        cwd,
        host,
        f"{SYNTHESIS_CACHE_PREFIX}-{day}",
        fetch,
        model=JournalEntryOut,
        fresh=fresh,
    )
    _print_entry(entry, kind="Synthesis", as_json=as_json)


@synthesis_app.command("write")
def synthesis_write(
    content: Optional[str] = typer.Option(
        None, "--content", help="New content (verbatim). Conflicts with --content-file."
    ),
    content_file: Optional[Path] = typer.Option(
        None, "--content-file",
        help="Path to a file whose contents are written verbatim ('-' = stdin). "
             "Conflicts with --content.",
    ),
    date: Optional[str] = typer.Option(
        None, "--date", help="Day to write (YYYY-MM-DD). Defaults to today."
    ),
    as_json: bool = typer.Option(False, "--json"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    host: Optional[str] = typer.Option(None, "--host"),
) -> None:
    """Write the day's synthesis (upserts: replaces any existing synthesis).

    The server deletes the previous synthesis entry for the day and
    stores the new one under a fresh UID, so re-synthesising is
    idempotent in content but not in identity.
    """
    body = _read_required(
        content, content_file,
        flag_name="--content", file_name="--content-file",
    )
    day = _day(date)
    client = _resolve_client(cwd, host)
    try:
        previous = client.find_day_entry(SYNTHESIS_TYPE, day)
    except GacAPIError as e:
        _api_error(e)
    try:
        entry = client.create_journal(
            JournalEntryCreateIn(
                type=SYNTHESIS_TYPE,
                date=day,
                content=body,
            )
        )
    except GacAPIError as e:
        _api_error(e)
    _invalidate_cache(cwd, f"{SYNTHESIS_CACHE_PREFIX}-{day}")
    if as_json:
        _print_json(entry.model_dump(mode="json"))
        return
    if previous is not None and previous.uid != entry.uid:
        typer.echo(
            f"Wrote synthesis {day} [{entry.uid}] "
            f"(replaced synthesis [{previous.uid}])."
        )
    else:
        typer.echo(f"Wrote synthesis {day} [{entry.uid}].")


@synthesis_app.command("edit")
def synthesis_edit(
    old: Optional[str] = typer.Option(
        None, "--old",
        help="Text to replace. Must appear exactly once. Conflicts with --old-file.",
    ),
    old_file: Optional[Path] = typer.Option(
        None, "--old-file",
        help="Path to a file holding the text to replace ('-' = stdin). "
             "Conflicts with --old.",
    ),
    new: Optional[str] = typer.Option(
        None, "--new",
        help="Replacement text. May be empty (deletion). Conflicts with --new-file.",
    ),
    new_file: Optional[Path] = typer.Option(
        None, "--new-file",
        help="Path to a file holding the replacement text ('-' = stdin). "
             "Conflicts with --new.",
    ),
    date: Optional[str] = typer.Option(
        None, "--date", help="Day to edit (YYYY-MM-DD). Defaults to today."
    ),
    as_json: bool = typer.Option(False, "--json"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    host: Optional[str] = typer.Option(None, "--host"),
) -> None:
    """Surgically replace one occurrence of --old with --new."""
    old_text = _read_required(
        old, old_file, flag_name="--old", file_name="--old-file",
    )
    new_text = _read_required(
        new, new_file, flag_name="--new", file_name="--new-file",
    )
    day = _day(date)
    client = _resolve_client(cwd, host)
    entry = _find_or_err(
        client,
        SYNTHESIS_TYPE,
        day,
        group="synthesis",
        missing_hint=(
            f"Write one with `gac synthesis write --date {day} --content \"...\"`."
        ),
    )
    new_content = _unique_replace(
        entry.content, old_text, new_text, what=f"synthesis {day}"
    )
    try:
        updated = client.update_journal(
            entry.uid, JournalEntryUpdateIn(content=new_content)
        )
    except GacAPIError as e:
        _api_error(e)
    _invalidate_cache(cwd, f"{SYNTHESIS_CACHE_PREFIX}-{day}")
    if as_json:
        _print_json(updated.model_dump(mode="json"))
        return
    typer.echo(f"Edited synthesis {day} [{updated.uid}].")


@synthesis_app.command("list")
def synthesis_list(
    date_start: Optional[str] = typer.Option(
        None, "--date-start", help="Earliest day to include (YYYY-MM-DD)."
    ),
    date_end: Optional[str] = typer.Option(
        None, "--date-end", help="Latest day to include (YYYY-MM-DD)."
    ),
    limit: int = typer.Option(
        DEFAULT_PAGE_SIZE, "--limit",
        help=f"Page size (default: {DEFAULT_PAGE_SIZE}).",
    ),
    offset: int = typer.Option(0, "--offset", help="Pagination offset (default: 0)."),
    as_json: bool = typer.Option(False, "--json"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    host: Optional[str] = typer.Option(None, "--host"),
) -> None:
    """List synthesis days with a first-line preview of each."""
    client = _resolve_client(cwd, host)
    try:
        out = client.list_journals(
            type=SYNTHESIS_TYPE,
            date_start=date_start,
            date_end=date_end,
            offset=offset,
            limit=limit,
        )
    except GacAPIError as e:
        _api_error(e)
    if as_json:
        _print_json(
            {
                "items": [j.model_dump(mode="json") for j in out.items],
                "total": out.total,
                "offset": out.offset,
                "limit": out.limit,
            }
        )
        return
    _print_list_page(
        out.items,
        out.total,
        out.offset,
        out.limit,
        filters={
            "type": SYNTHESIS_TYPE,
            "date_start": date_start,
            "date_end": date_end,
        },
        empty_message="No synthesis entries found.",
        render=lambda j: format_entry_line(j, kind="synthesis"),
    )


@synthesis_app.command("delete")
def synthesis_delete(
    date: Optional[str] = typer.Option(
        None, "--date", help="Day to delete (YYYY-MM-DD). Defaults to today."
    ),
    as_json: bool = typer.Option(False, "--json"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    host: Optional[str] = typer.Option(None, "--host"),
) -> None:
    """Delete the day's synthesis entry."""
    day = _day(date)
    client = _resolve_client(cwd, host)
    entry = _find_or_err(
        client,
        SYNTHESIS_TYPE,
        day,
        group="synthesis",
        missing_hint="There is nothing to delete for that day.",
    )
    try:
        ok = client.delete_journal(entry.uid)
    except GacAPIError as e:
        _api_error(e)
    if not ok:
        _err(f"No synthesis entry for {day} (nothing to delete).")
    _invalidate_cache(cwd, f"{SYNTHESIS_CACHE_PREFIX}-{day}")
    if as_json:
        _print_json({"uid": entry.uid, "date": day, "deleted": True})
        return
    typer.echo(f"Deleted synthesis {day} [{entry.uid}].")


# ---------------------------------------------------------------------------
# Version
# ---------------------------------------------------------------------------


@app.command("version")
def version() -> None:
    """Print the gac CLI version."""
    typer.echo(f"gac {_gac_version}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
