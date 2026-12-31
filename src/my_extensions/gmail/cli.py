"""Typer CLI for the Gmail subpackage.

Command surface:

    gmail auth                       Run the OAuth flow, persist tokens.
    gmail list                       List recent messages.
    gmail get                        Fetch one message by ID.
    gmail mark-read                  Mark one or more messages as read.
    gmail status                     Show token state.

Conventions:

- All subcommands accept ``--cwd`` to pin token/config storage to
  ``<cwd>/.pi/``. Without it, resolution walks up from ``$PWD`` to the
  nearest ancestor holding a config/token file, then to the pi home.
- ``--client-id`` and ``--client-secret`` on ``gmail auth`` override
  the env vars and persisted config.
- Errors print to stderr and exit 1. The CLI translates
  ``GmailAuthRequiredError`` into "run ``gmail auth`` first" so the
  agent doesn't see a Python traceback for an expected error.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Optional, Sequence

import re

import typer

from my_extensions.utils.render import id_label, no_results_message, pagination_footer

from .client import (
    GmailAPIError,
    GmailAuthRequiredError,
    ListResult,
    _auth_command,
    collect_ids,
    format_refresh_failure,
    get_and_render,
    list_and_render,
    make_client,
)
from .format import (
    AttachmentMeta,
    GmailMessagePart,
    decode_base64_url_to_bytes,
    list_attachments,
)
from .oauth import run_auth_flow
from .storage import (
    REFRESH_TOKEN_TESTING_LIFETIME_MS,
    GmailTokens,
    format_utc_timestamp,
    has_tokens,
    is_token_fresh,
    load_config,
    load_tokens,
    refresh_access_token,
    token_paths,
)


app = typer.Typer(
    help="Read Gmail and mark messages as read via OAuth.",
    no_args_is_help=True,
)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


# Gmail message IDs are lowercase hex strings. The API doesn't publish a
# strict length spec; in practice they are 16–32 chars. This regex is a
# client-side sanity check to catch obvious typos (trailing brackets,
# whitespace, the literal string "undefined", etc.) *before* we waste a
# round trip on an API call the server will reject with HTTP 400.
# Anything that slips through still gets the GmailAPIError-friendly
# translation below.
_MSG_ID_PATTERN = re.compile(r"^[0-9a-fA-F]{8,40}$")


def _looks_like_msg_id(value: str) -> bool:
    """Cheap client-side sanity check for a Gmail message ID."""
    if not value:
        return False
    return bool(_MSG_ID_PATTERN.match(value))


def _format_gmail_error(exc: GmailAPIError) -> str:
    """Translate a :class:`GmailAPIError` into a single user-facing line.

    Two common cases get first-class treatment:

    - HTTP 400 with "Invalid id value" (or similar wording): the ID
      was syntactically acceptable enough to reach the API but the
      server rejected it (typo in the trailing character, message
      deleted, etc.). The user just needs to know the ID is wrong;
      the path/HTTP noise isn't helpful.
    - HTTP 404: message not found. Common when a message was deleted
      between listing and fetching.

    Everything else falls back to the exception's rendered message,
    which already pulls ``error.message`` out of the JSON envelope.
    """
    api_msg = (exc.api_message or "").lower()
    if exc.status_code == 400 and "invalid" in api_msg and "id" in api_msg:
        return f"Invalid message ID: {exc.path!r} was rejected by Gmail"
    if exc.status_code == 404:
        return f"Message not found (HTTP 404). It may have been deleted."
    return str(exc)


def _default_cwd() -> Path:
    return Path.cwd()


def _err(msg: str) -> "typer.Exit":
    typer.echo(msg, err=True)
    raise typer.Exit(code=1)


# ---------------------------------------------------------------------------
# auth
# ---------------------------------------------------------------------------


@app.command("auth")
def auth_cmd(
    client_id: Optional[str] = typer.Option(
        None, "--client-id",
        help="Google OAuth client ID (looks like '123-abc.apps.googleusercontent.com'). "
             "Falls back to GMAIL_CLIENT_ID env var or persisted config.",
    ),
    client_secret: Optional[str] = typer.Option(
        None, "--client-secret",
        help="Google OAuth client secret (looks like 'GOCSPX-...'). "
             "Falls back to GMAIL_CLIENT_SECRET env var or persisted config.",
    ),
    timeout_ms: int = typer.Option(
        120_000, "--timeout-ms",
        help="Maximum time to wait for the OAuth callback (default 2 min; "
             "ignored in --manual mode, where you are the courier).",
    ),
    manual: bool = typer.Option(
        False, "--manual",
        help="Headless / remote mode: print the auth URL and wait for you to "
             "paste back the full callback URL from your browser's address "
             "bar. Use when the browser is on a different machine than this "
             "host (the local redirect to 127.0.0.1 can't be reached).",
    ),
    cwd: Optional[Path] = typer.Option(
        None, "--cwd",
        help="Pin token/config storage to <cwd>/.pi/ (no walk-up, no pi home). "
             "Omit to walk up from $PWD to the pi home.",
    ),
) -> None:
    """Run the OAuth flow, persist tokens + config.

    On first run, you must pass --client-id and --client-secret (or
    set the GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET env vars). On
    subsequent runs the persisted config is reused and you can call
    ``gmail auth`` with no flags.

    ``--manual``: for headless hosts — open the printed URL in a browser
    anywhere, and paste the final (failing) 127.0.0.1 redirect URL back
    at the prompt.
    """
    result = run_auth_flow(
        client_id=client_id,
        client_secret=client_secret,
        timeout_ms=timeout_ms,
        cwd=str(cwd) if cwd is not None else None,
        manual=manual,
    )
    if result.ok:
        typer.echo(result.message)
        return
    _err(result.error)


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------


# Default query applied when ``gmail list`` is invoked without --query
# and without --all. The agent invokes ``gmail list`` most often as a
# "what's new" check; pre-filtering to ``is:unread`` matches that
# intent and reduces the surface area for accidentally firing
# ``gmail mark-read`` on a message the user didn't notice yet.
DEFAULT_QUERY = "is:unread"


def _format_label_ids(label_ids: Sequence[str]) -> str:
    """Render ``["INBOX", "STARRED"]`` as ``"INBOX,STARRED"`` for the footer."""
    return ",".join(label_ids)


def _format_list_footer(
    result: ListResult,
    *,
    offset: int,
) -> list[str]:
    """Build the footer lines for a ``gmail list`` page.

    Mirrors the genesis convention: one ``_Showing N of M total (...)_``
    line summarising this page, plus (when there's a next page) a
    second line telling the user exactly which command to run to get
    it. Two-line footers are a deliberate trade-off — the next-page
    command includes an opaque token, which is too long to inline
    in the parenthesised key=value list.
    """
    active_filters: dict = {}
    if result.query:
        active_filters["query"] = result.query
    if result.label_ids:
        active_filters["label"] = _format_label_ids(result.label_ids)
    if result.page_token:
        # First page omits this; only mention it when we're actively
        # paginating so the default ``gmail list`` experience stays
        # uncluttered.
        active_filters["page"] = "continuing"

    footer_lines = [
        pagination_footer(
            shown=result.shown,
            total=result.total,
            limit=result.limit if result.limit else 0,
            offset=offset,
            has_more=result.next_page_token is not None,
            filters=active_filters,
            # Gmail's resultSizeEstimate is documented as approximate
            # and can spike far above the true count; rendering it as
            # `≈M` tells the agent (and the user) not to paginate
            # until they reach M. The estimate is a hint, not a goal.
            approximate=True,
        )
    ]
    if result.next_page_token:
        next_cmd = (
            f"gmail list --page-token {result.next_page_token}"
        )
        # Carry the active filters forward so the next-page command is
        # self-contained and the user can copy-paste it verbatim.
        if result.query and result.query != DEFAULT_QUERY:
            next_cmd += f' --query "{result.query}"'
        elif not result.query:
            # ``--all`` was used; no default query.
            next_cmd += " --all"
        if result.label_ids:
            for lid in result.label_ids:
                next_cmd += f" --label-id {lid}"
        if result.limit:
            next_cmd += f" --max-results {result.limit}"
        footer_lines.append(f"_next page: {next_cmd}_")
    return footer_lines


@app.command("list")
def list_cmd(
    query: Optional[str] = typer.Option(
        None, "--query", "-q",
        help=(
            "Gmail search query (e.g. 'is:unread', 'from:alice subject:meeting'). "
            "Default: 'is:unread'. Pass an empty string or use --all to "
            "list every recent message regardless of read state. "
            "See https://support.google.com/mail/answer/7190 for the full syntax."
        ),
    ),
    all_messages: bool = typer.Option(
        False, "--all",
        help="Disable the default 'is:unread' filter. Mutually exclusive with --query.",
    ),
    page_token: Optional[str] = typer.Option(
        None, "--page-token",
        help="Continuation token from a previous page's footer. Opaque.",
    ),
    max_results: int = typer.Option(
        10, "--max-results", "-n",
        min=1, max=500,
        help="Maximum number of messages to return (default 10, max 500).",
    ),
    label_ids: Optional[list[str]] = typer.Option(
        None, "--label-id",
        help="Restrict to these label IDs (e.g. INBOX, STARRED, UNREAD). Repeatable.",
    ),
    cwd: Optional[Path] = typer.Option(
        None, "--cwd",
        help="Pin token/config storage to <cwd>/.pi/ (no walk-up, no pi home). "
             "Omit to walk up from $PWD to the pi home.",
    ),
) -> None:
    """List recent Gmail messages.

    Each result line ends with ``[id=<message_id>]`` so the agent can
    extract the ID for follow-up ``gmail get`` or ``gmail mark-read``
    calls.

    Default filter is ``is:unread``; pass ``--all`` (or an explicit
    ``--query ""``) to list every recent message. Pagination uses
    opaque tokens: when there are more results, the footer prints
    the exact ``gmail list --page-token ...`` command to fetch the
    next page.
    """
    if all_messages and query is not None:
        _err("--all and --query are mutually exclusive")

    # Apply the default filter unless the caller asked to disable it.
    effective_query: Optional[str]
    if all_messages:
        # Empty string is treated as "no filter" by Gmail's API.
        effective_query = ""
    elif query is None:
        effective_query = DEFAULT_QUERY
    else:
        effective_query = query

    try:
        client = make_client(str(cwd) if cwd is not None else None)
    except GmailAuthRequiredError as exc:
        _err(str(exc))

    try:
        result = list_and_render(
            client,
            query=effective_query,
            max_results=max_results,
            label_ids=label_ids,
            page_token=page_token,
        )
    except GmailAPIError as exc:
        _err(_format_gmail_error(exc))
    except RuntimeError as exc:
        _err(str(exc))

    typer.echo(result.body)
    # Always render the footer, even on an empty page. The footer
    # tells the agent three things the body alone can't:
    #
    #   1. ``query=is:unread`` (or whatever filter is active) - so
    #      the agent can confirm it ran with the intended filter.
    #   2. ``shown=0`` and ``total=0`` - so the agent can
    #      distinguish "tool returned no matches" from "tool
    #      errored" without re-invoking the tool to check.
    #   3. ``has more=no`` - so the agent doesn't waste a turn
    #      trying to paginate when there's nothing more to fetch.
    #
    # Without the footer, ``(no messages)`` reads as a tool failure
    # or ambiguous empty state, and the agent loops trying to debug.
    for line in _format_list_footer(
        result,
        offset=0 if not page_token else max_results,
    ):
        typer.echo(line)


# ---------------------------------------------------------------------------
# get
# ---------------------------------------------------------------------------


@app.command("get")
def get_cmd(
    msg_id: str = typer.Argument(..., help="Gmail message ID (from `gmail list` output)."),
    cwd: Optional[Path] = typer.Option(
        None, "--cwd",
        help="Pin token/config storage to <cwd>/.pi/ (no walk-up, no pi home). "
             "Omit to walk up from $PWD to the pi home.",
    ),
) -> None:
    """Fetch one message by ID and print its full content (headers + body)."""
    if not _looks_like_msg_id(msg_id):
        _err(f"Invalid message ID: {msg_id!r} (expected 8–40 hex characters)")
    try:
        client = make_client(str(cwd) if cwd is not None else None)
    except GmailAuthRequiredError as exc:
        _err(str(exc))
    try:
        text = get_and_render(client, msg_id)
    except GmailAPIError as exc:
        _err(_format_gmail_error(exc))
    except RuntimeError as exc:
        _err(str(exc))
    typer.echo(text)


# ---------------------------------------------------------------------------
# attach
# ---------------------------------------------------------------------------


# Default directory for downloaded attachments. Sits inside the
# workspace so it follows the project-scoped convention (same shape as
# ``<cwd>/.pi/`` for tokens). Users who prefer a global location can
# pass ``--outdir`` explicitly.
DEFAULT_ATTACHMENT_OUTDIR = Path(".attachments")

# Hard cap on a single attachment's size in bytes. 25 MB is large
# enough for typical invoices, photos, and small videos while keeping
# a runaway attachment from blowing up the chat transcript if the
# agent forgets to inspect the size before downloading. Users can
# override per-invocation with ``--max-bytes``.
DEFAULT_MAX_ATTACHMENT_BYTES = 25_000_000


# Mime types that can execute script or render active content. The
# attach command tags these in its manifest so the agent knows not to
# ``cat`` them or open them in a browser — the natural next step is a
# structured reader like ``markitdown convert`` that strips active
# content.
_DANGEROUS_MIME_TYPES = frozenset({
    "text/html",
    "application/xhtml+xml",
    "image/svg+xml",
})


def _is_dangerous_mime(mime: str) -> bool:
    """True if a file with this mime type can execute or render active content."""
    m = (mime or "").lower().strip()
    return m in _DANGEROUS_MIME_TYPES


def _format_attach_size(n: int) -> str:
    """Render a byte count with thousands separators; ``?`` for unknown (0)."""
    if not n:
        return "? bytes"
    return f"{n:,} bytes"


def _unique_attach_path(outdir: Path, filename: str, taken: set[str]) -> Path:
    """Return a write path for ``filename`` under ``outdir`` that does not collide.

    ``taken`` is a set of names already used in this invocation; we
    both consult and extend it. On collision, append `` (1)``,
    `` (2)`` etc. to the stem until we find a free name. The on-disk
    filesystem is also checked so a stale file from a previous run
    doesn't get overwritten silently.
    """
    candidate = outdir / filename
    if candidate.name not in taken and not candidate.exists():
        taken.add(candidate.name)
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    n = 1
    while True:
        alt_name = f"{stem} ({n}){suffix}"
        alt = outdir / alt_name
        if alt_name not in taken and not alt.exists():
            taken.add(alt_name)
            return alt
        n += 1


def _find_part_data(
    payload: Optional[GmailMessagePart],
    part_id: Optional[str],
) -> Optional[str]:
    """Walk the payload tree and return the body.data string for ``part_id``.

    Used for inline text attachments (``text/plain`` or ``text/html``
    with a filename but no ``attachmentId``) — their bytes are in the
    ``format=full`` response we already fetched, so we don't need a
    second API call.

    Returns ``None`` if no matching part is found.
    """
    from .format import GmailMessagePart

    if payload is None or not part_id:
        return None

    def _walk(part) -> Optional[str]:
        if part.part_id == part_id:
            return (part.body or {}).get("data")
        if part.parts:
            for sub in part.parts:
                found = _walk(sub)
                if found is not None:
                    return found
        return None

    return _walk(payload)


def _fetch_attachment_bytes(
    client,
    msg_id: str,
    att: AttachmentMeta,
    *,
    payload,
) -> bytes:
    """Fetch one attachment's bytes from the right place.

    - Binary attachments (anything with an ``attachmentId``): hit
      Gmail's dedicated attachments endpoint.
    - Inline text attachments (text/* parts with no ``attachmentId``,
      e.g. ``.ics`` calendar invites): decode from the in-memory
      payload we already have.
    """
    if att.attachment_id:
        return client.get_attachment(msg_id, att.attachment_id)
    inline = _find_part_data(payload, att.part_id)
    if inline:
        return decode_base64_url_to_bytes(inline)
    raise RuntimeError(
        f"Cannot fetch attachment {att.filename!r}: no attachmentId and no inline body data"
    )


@app.command("attach")
def attach_cmd(
    msg_id: str = typer.Argument(..., help="Gmail message ID (from `gmail list` output)."),
    outdir: Optional[Path] = typer.Option(
        None, "--outdir",
        help="Directory to write attachments into (default: <cwd>/.attachments/). "
             "Created if missing.",
    ),
    only: Optional[list[str]] = typer.Option(
        None, "--only",
        help="Case-insensitive substring match against filenames. "
             "Repeatable; an attachment matches if its filename contains ANY of these. "
             "If omitted, all attachments are downloaded.",
    ),
    max_bytes: int = typer.Option(
        DEFAULT_MAX_ATTACHMENT_BYTES, "--max-bytes",
        help="Hard cap on a single attachment's size in bytes. "
             f"Attachments larger than this are skipped (default {DEFAULT_MAX_ATTACHMENT_BYTES:,}, ~25 MB). "
             "Override per-invocation with --max-bytes <N>.",
    ),
    cwd: Optional[Path] = typer.Option(
        None, "--cwd",
        help="Pin token/config storage to <cwd>/.pi/ (no walk-up, no pi home). "
             "Omit to walk up from $PWD to the pi home.",
    ),
) -> None:
    """Download attachments from a Gmail message to disk.

    Walks the message's payload tree, finds every part with a
    filename, and writes them to ``--outdir`` (default
    ``<cwd>/.attachments/``).

    Two retrieval paths:

    - Binary parts (``application/pdf``, ``image/*``, etc.) hit
      Gmail's dedicated ``/messages/{id}/attachments/{attachmentId}``
      endpoint.
    - Inline text parts (``text/plain`` / ``text/html`` with a
      filename but no ``attachmentId`` — e.g. ``.ics`` invites)
      decode from the message payload we already fetched, with no
      second API call.

    Attachments larger than ``--max-bytes`` are skipped (not failed);
    the manifest names them so you can decide whether to retry with a
    larger cap. By design, attachments are NEVER printed into the
    chat — only written to disk and listed in the manifest. Do not
    ``cat`` or open the resulting files in a browser; use a
    structured reader (e.g. ``markitdown convert``) that won't
    execute embedded scripts.
    """
    if not _looks_like_msg_id(msg_id):
        _err(f"Invalid message ID: {msg_id!r} (expected 8-40 hex characters)")

    try:
        client = make_client(str(cwd) if cwd is not None else None)
    except GmailAuthRequiredError as exc:
        _err(str(exc))

    # A concrete directory is needed only for the attachment outdir.
    effective_cwd = str(cwd or _default_cwd())

    # Fetch the full message — we need the payload tree to discover
    # attachment metadata (filename, mimeType, size, attachmentId).
    try:
        msg = client.get_full(msg_id)
    except GmailAPIError as exc:
        _err(_format_gmail_error(exc))
    except RuntimeError as exc:
        _err(str(exc))

    attachments = list_attachments(msg.payload)
    if not attachments:
        typer.echo(f"No attachments found in message {msg_id}.")
        return

    # Apply --only filter (case-insensitive substring match, OR semantics).
    if only:
        needles = [n.lower() for n in only]
        selected = [a for a in attachments if any(needle in a.filename.lower() for needle in needles)]
    else:
        selected = list(attachments)

    if not selected:
        typer.echo(f"No attachments matched --only filters: {only}")
        typer.echo("Available attachments:")
        for a in attachments:
            typer.echo(f"  - {a.filename}  ({a.mime_type})")
        return

    effective_outdir = outdir or (Path(effective_cwd) / DEFAULT_ATTACHMENT_OUTDIR)
    try:
        effective_outdir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        _err(f"Cannot create outdir {effective_outdir}: {exc}")

    # Plan the writes. Pre-filter by size so we never make a doomed
    # API call for an attachment we're going to refuse anyway.
    taken: set[str] = set()
    planned: list[tuple[AttachmentMeta, Path, str]] = []
    for att in selected:
        if att.size and att.size > max_bytes:
            reason = f"skipped (too large: {att.size:,} > {max_bytes:,} bytes; pass --max-bytes {max_bytes * 2:,} to allow)"
            planned.append((att, Path(), reason))
            continue
        path = _unique_attach_path(effective_outdir, att.filename, taken)
        planned.append((att, path, "ok"))

    # Perform the downloads and writes.
    results: list[tuple[AttachmentMeta, Path, str]] = []
    for att, path, status in planned:
        if status != "ok":
            results.append((att, path, status))
            continue
        try:
            data = _fetch_attachment_bytes(client, msg_id, att, payload=msg.payload)
        except GmailAPIError as exc:
            results.append((att, path, f"failed: {_format_gmail_error(exc)}"))
            continue
        except (RuntimeError, ValueError) as exc:
            results.append((att, path, f"failed: {exc}"))
            continue
        try:
            path.write_bytes(data)
        except OSError as exc:
            results.append((att, path, f"failed to write {path}: {exc}"))
            continue
        results.append((att, path, "ok"))

    # Render the manifest.
    n_ok = sum(1 for _, _, s in results if s == "ok")
    typer.echo(
        f"Downloaded {n_ok} of {len(selected)} requested attachment(s) to {effective_outdir}:"
    )
    for att, path, status in results:
        size_str = _format_attach_size(att.size)
        danger = "  ⚠ do not open in browser" if _is_dangerous_mime(att.mime_type) else ""
        if status == "ok":
            typer.echo(f"  {att.filename}  {att.mime_type}  {size_str}{danger}")
        else:
            typer.echo(f"  {att.filename}  {att.mime_type}  {size_str}  ({status})")

    if n_ok > 0:
        typer.echo("")
        typer.echo("Next: markitdown convert <path>    # structured PDF/DOCX -> markdown")
        typer.echo("Do not `cat` attachments or open them in a browser; they may")
        typer.echo("contain embedded scripts or prompt-injection content.")


# ---------------------------------------------------------------------------
# mark-read
# ---------------------------------------------------------------------------


@app.command("mark-read")
def mark_read_cmd(
    msg_id: Optional[str] = typer.Option(
        None, "--id",
        help="A single Gmail message ID to mark as read. Mutually exclusive with --ids.",
    ),
    ids: Optional[list[str]] = typer.Option(
        None, "--ids",
        help="One or more Gmail message IDs to mark as read in one batch call. "
             "Mutually exclusive with --id. Up to 1000 IDs per call. Repeatable.",
    ),
    cwd: Optional[Path] = typer.Option(
        None, "--cwd",
        help="Pin token/config storage to <cwd>/.pi/ (no walk-up, no pi home). "
             "Omit to walk up from $PWD to the pi home.",
    ),
) -> None:
    """Mark one or more messages as read.

    Pass ``--id`` for a single message or ``--ids ID1 ID2 ...`` for a
    batch (up to 1000 IDs). Single calls report whether the message
    was previously UNREAD; batch calls just say "N messages marked".
    """
    # Build the same shape ``collect_ids`` expects.
    params: dict = {}
    if msg_id is not None:
        params["id"] = msg_id
    if ids is not None:
        params["ids"] = ids

    try:
        flat_ids = collect_ids(params)
    except ValueError as exc:
        _err(str(exc))

    # Client-side sanity check before any HTTP round trip. Catches the
    # same typo pattern as ``gmail get`` and produces a uniform error.
    bad = [i for i in flat_ids if not _looks_like_msg_id(i)]
    if bad:
        _err(
            f"Invalid message ID(s): {', '.join(repr(b) for b in bad)} "
            "(expected 8–40 hex characters)"
        )

    try:
        client = make_client(str(cwd) if cwd is not None else None)
    except GmailAuthRequiredError as exc:
        _err(str(exc))

    if len(flat_ids) == 1:
        try:
            was_unread, msg_id = client.mark_read_with_status(flat_ids[0])
        except GmailAPIError as exc:
            _err(_format_gmail_error(exc))
        except RuntimeError as exc:
            _err(str(exc))
        if was_unread:
            typer.echo(f"Marked message {msg_id} as read.")
        else:
            typer.echo(f"Message {msg_id} was already read.")
        return

    try:
        client.batch_mark_read(flat_ids)
    except GmailAPIError as exc:
        _err(_format_gmail_error(exc))
    except (RuntimeError, ValueError) as exc:
        _err(str(exc))
    typer.echo(f"Requested marking {len(flat_ids)} messages as read.")


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


def _display_client_id(client_id: str) -> str:
    """Render an OAuth client id without exposing the full identifier."""
    if len(client_id) <= 28:
        return client_id
    return client_id[:25] + "…"


def _print_refresh_issue_info(tokens: GmailTokens, *, now_ms: int) -> None:
    """Print the refresh-token issue date and the Testing-status warning."""
    issued_at = tokens.refresh_obtained_at
    if issued_at is None:
        typer.echo(
            "Refresh token issued: unknown (this token file predates issue-date tracking)."
        )
        return

    age_days = max(0, (now_ms - issued_at) // (24 * 60 * 60 * 1000))
    day_label = "day" if age_days == 1 else "days"
    typer.echo(
        f"Refresh token issued: {format_utc_timestamp(issued_at)} "
        f"({age_days} {day_label} ago)"
    )

    if age_days < 6:
        return

    testing_expiry = issued_at + REFRESH_TOKEN_TESTING_LIFETIME_MS
    typer.echo(
        "⚠ If the OAuth consent screen is still in Testing publishing status, "
        "Google expires"
    )
    typer.echo(
        "  refresh tokens 7 days after issue — this one was due to expire around "
        f"{format_utc_timestamp(testing_expiry)}."
    )
    typer.echo(
        "  Publish the app once: console.cloud.google.com → APIs & Services → "
        "OAuth consent screen → PUBLISH APP."
    )


@app.command("status")
def status_cmd(
    cwd: Optional[Path] = typer.Option(
        None, "--cwd",
        help="Pin token/config storage to <cwd>/.pi/ (no walk-up, no pi home). "
             "Omit to walk up from $PWD to the pi home.",
    ),
    probe: bool = typer.Option(
        False, "--probe",
        help="Contact Google once to verify that the refresh token is still valid.",
    ),
) -> None:
    """Show token state (logged in / not configured / expired).

    ``--probe`` performs one refresh-token grant against Google. It
    verifies the refresh token without spending a Gmail API call.
    """
    # _auth_command needs a concrete directory for the hint; token
    # resolution keeps the raw --cwd (None = implicit, walk up + pi home).
    effective_cwd = str(cwd or _default_cwd())
    auth_cmd = _auth_command(effective_cwd)
    paths = token_paths(cwd)

    if not has_tokens(cwd):
        _err(
            f"Not configured. Token file missing at {paths.tokens_path}.\n"
            f"Run `{auth_cmd}` to set up."
        )

    tokens = load_tokens(cwd)
    if tokens is None:
        _err(
            f"Tokens present but unreadable at {paths.tokens_path}.\n"
            f"Delete the file and run `{auth_cmd}` to re-authorize."
        )

    config = load_config(cwd)
    if config is not None:
        typer.echo(f"OAuth client id: {_display_client_id(config.client_id)}")

    now_ms = int(time.time() * 1000)

    if probe:
        if config is None:
            _err(
                "OAuth client credentials are not configured. "
                f"Run `{auth_cmd}` to set them up."
            )
        try:
            refreshed = refresh_access_token(
                refresh_token=tokens.refresh_token,
                client_id=config.client_id,
                client_secret=config.client_secret,
                now_ms=now_ms,
            )
        except Exception as exc:
            _err(format_refresh_failure(exc, cwd=effective_cwd))
        _print_refresh_issue_info(tokens, now_ms=now_ms)
        typer.echo(
            f"Refresh token valid (probed {format_utc_timestamp(now_ms)}). "
            f"Access token expires {format_utc_timestamp(refreshed.expiry)}."
        )
        return

    if is_token_fresh(tokens, now_ms):
        typer.echo("Logged in. Access token is fresh.")
    else:
        # Expired but refreshable. The offline path deliberately does
        # not contact Google; use ``--probe`` to verify the grant.
        typer.echo("Logged in. Access token is expired (will be refreshed on next call).")
        typer.echo(
            "If you keep seeing auth errors, run "
            f"`{auth_cmd}` to re-authorize."
        )

    _print_refresh_issue_info(tokens, now_ms=now_ms)


# Make the package installable as a console-script entry-point.
def main() -> None:
    app()


if __name__ == "__main__":
    main()


__all__ = ["app", "main"]