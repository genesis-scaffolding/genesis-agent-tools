"""Typer CLI for the pisess subpackage.

Command surface::

    pisess list  [--cwd DIR] [--since YYYY-MM-DD] [--limit N] [--json]
    pisess show  <id> [--full] [--since YYYY-MM-DD] [--output FILE] [--json]
    pisess find  QUERY [--cwd DIR] [--since YYYY-MM-DD] [--roles R1,R2]
                    [--limit N] [--json]

``<id>`` is a pi session id (``s-gqhuy``) or the path of a session
``.jsonl`` file. The session store lives under ``~/.pi/agent/sessions``;
``PI_SESSIONS_ROOT`` overrides that location.

Conventions:
- Times are shown in the machine's local timezone.
- ``--since`` on ``list`` and ``find`` filters on the *session start*
  date; on ``show`` it filters the *messages* kept in the transcript.
- Errors go to stderr as one line and exit non-zero.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

import typer

from my_extensions.utils.dates import resolve_local_timezone
from my_extensions.utils.render import pagination_footer

from .models import Message, Session
from .render import (
    format_local_iso,
    one_line,
    render_find_session,
    render_list_row,
    render_no_matches,
    render_transcript,
    truncate,
)
from .search import find_hits, parse_roles
from .store import SessionStore, resolve_cwd

#: Maximum hits shown per session by ``pisess find``.
MAX_HITS_PER_SESSION = 5

#: Default number of sessions listed / searched.
DEFAULT_LIMIT = 20

app = typer.Typer(
    help="List, find, and read pi agent sessions for a working directory.",
    no_args_is_help=True,
)


def _err(message: str) -> None:
    typer.echo(f"[pisess] error: {message}", err=True)
    raise typer.Exit(code=1)


def _parse_since(value: Optional[str]) -> Optional[date]:
    """Parse a ``--since`` date (YYYY-MM-DD)."""
    if value is None or not value.strip():
        return None
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError:
        _err(f"Invalid --since date '{value}'. Expected YYYY-MM-DD.")


def _date_of(dt: Optional[datetime]) -> Optional[date]:
    """Return the local calendar date of an aware datetime."""
    if dt is None:
        return None
    zone = resolve_local_timezone()
    return dt.astimezone(zone).date()


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------


@app.command("list")
def list_cmd(
    cwd: Optional[Path] = typer.Option(
        None, "--cwd", help="Working directory whose sessions to list (default: current directory)."
    ),
    since: Optional[str] = typer.Option(
        None, "--since", help="Only sessions started on or after this local date (YYYY-MM-DD)."
    ),
    limit: int = typer.Option(
        DEFAULT_LIMIT, "--limit", min=1, help=f"Maximum sessions to show (default {DEFAULT_LIMIT})."
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """List pi agent sessions for a working directory."""
    target = resolve_cwd(cwd)
    since_date = _parse_since(since)
    store = SessionStore()
    directory = store.cwd_dir(target)

    if not directory.is_dir():
        if as_json:
            typer.echo(json.dumps([], indent=2))
        else:
            typer.echo(f"No pi sessions for {target}.")
        return

    headers = store.sessions_for_cwd(target)
    summaries = []
    for path, header in headers:
        start = header.get("timestamp")
        summary = store.summary(path, header)
        if summary is None:
            continue
        if since_date is not None:
            start_date = _date_of(summary.start)
            if start_date is None or start_date < since_date:
                continue
        summaries.append(summary)

    epoch = datetime.min.replace(tzinfo=timezone.utc)
    summaries.sort(key=lambda s: (s.start is not None, s.start or epoch), reverse=True)
    total = len(summaries)
    shown = summaries[:limit]

    if as_json:
        payload = [
            {
                "id": s.id,
                "start": format_local_iso(s.start),
                "cwd": s.cwd,
                "messages": s.messages,
                "first_user_text": s.first_user_text,
            }
            for s in shown
        ]
        typer.echo(json.dumps(payload, indent=2))
        return

    if not shown:
        suffix = f" since {since}" if since else ""
        typer.echo(f"No pi sessions for {target}{suffix}.")
        return

    for summary in shown:
        typer.echo(render_list_row(summary))
    typer.echo(
        pagination_footer(
            shown=len(shown),
            total=total,
            limit=limit,
            offset=0,
            has_more=total > len(shown),
        )
    )


# ---------------------------------------------------------------------------
# show
# ---------------------------------------------------------------------------


def _resolve_session_file(store: SessionStore, session_id: str, cwd: Path) -> Optional[Path]:
    """Resolve a session id (or path) to a session file."""
    candidate = Path(session_id).expanduser()
    if candidate.suffix == ".jsonl" and candidate.is_file():
        return candidate
    return store.find_session_file(session_id, cwd)


def _message_json(message: Message, *, full: bool) -> Optional[dict]:
    if not full:
        if message.role not in ("user", "assistant"):
            return None
        return {
            "role": message.role,
            "ts": format_local_iso(message.ts),
            "text": message.text,
        }

    blocks: list[dict] = []
    for block in message.blocks:
        if block.type == "text":
            blocks.append({"type": "text", "text": block.text})
        elif block.type == "thinking":
            blocks.append({"type": "thinking", "thinking": block.text})
        elif block.type == "toolCall":
            blocks.append(
                {"type": "toolCall", "name": block.name, "arguments": block.arguments}
            )
        elif block.type == "image":
            blocks.append({"type": "image", "mimeType": block.mime_type})
        else:
            blocks.append({"type": block.type, "text": block.text})

    entry: dict = {
        "role": message.role,
        "ts": format_local_iso(message.ts),
        "blocks": blocks,
    }
    if message.model:
        entry["model"] = message.model
    if message.provider:
        entry["provider"] = message.provider
    if message.role == "toolResult":
        entry["toolName"] = message.tool_name
        entry["isError"] = message.is_error
    return entry


@app.command("show")
def show_cmd(
    session_id: str = typer.Argument(
        ..., help="Session id (e.g. s-gqhuy) or path of a session .jsonl file."
    ),
    full: bool = typer.Option(
        False, "--full", help="Show every message: thinking, tool calls, tool results."
    ),
    since: Optional[str] = typer.Option(
        None, "--since", help="Keep only messages at or after this local date (YYYY-MM-DD)."
    ),
    output: Optional[Path] = typer.Option(
        None, "--output", help="Write the rendered transcript to this file."
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Show one pi agent session transcript."""
    since_date = _parse_since(since)
    cwd = resolve_cwd(None)
    store = SessionStore()

    path = _resolve_session_file(store, session_id, cwd)
    if path is None:
        _err(f"No pi session '{session_id}' found under {store.root}.")

    session = store.parse(path)
    if session is None:
        _err(f"{path} is not a pi session file.")

    if session.cwd and session.cwd != str(cwd):
        typer.echo(
            f"[pisess] note: session {session.id} belongs to {session.cwd}, not {cwd}.",
            err=True,
        )

    messages = session.messages
    if since_date is not None:
        messages = [
            m for m in messages if _date_of(m.ts) is not None and _date_of(m.ts) >= since_date
        ]

    if as_json:
        payload = {
            "id": session.id,
            "cwd": session.cwd,
            "start": format_local_iso(session.start),
            "messages": [
                entry
                for entry in (_message_json(m, full=full) for m in messages)
                if entry is not None
            ],
        }
        body = json.dumps(payload, indent=2)
    else:
        body = render_transcript(session, messages, full=full)

    if output is not None:
        try:
            Path(output).expanduser().write_text(body, encoding="utf-8")
        except OSError as exc:
            _err(f"Failed to write {output}: {exc}")
        typer.echo(f"Wrote {len(messages)} message(s) to {output}.")
        return

    typer.echo(body.rstrip("\n"))


# ---------------------------------------------------------------------------
# find
# ---------------------------------------------------------------------------


@app.command("find")
def find_cmd(
    query: str = typer.Argument(..., help="Text to look for (case-insensitive substring)."),
    cwd: Optional[Path] = typer.Option(
        None, "--cwd", help="Working directory whose sessions to search (default: current directory)."
    ),
    since: Optional[str] = typer.Option(
        None, "--since", help="Only search sessions started on or after this local date (YYYY-MM-DD)."
    ),
    roles: Optional[str] = typer.Option(
        None, "--roles", help="Roles to search: user, assistant (default: both)."
    ),
    limit: int = typer.Option(
        DEFAULT_LIMIT, "--limit", min=1, help=f"Maximum sessions to search (default {DEFAULT_LIMIT})."
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Search pi agent sessions for text."""
    target = resolve_cwd(cwd)
    since_date = _parse_since(since)
    try:
        role_list = parse_roles(roles)
    except ValueError as exc:
        _err(str(exc))

    store = SessionStore()
    directory = store.cwd_dir(target)
    if not directory.is_dir():
        if as_json:
            typer.echo(json.dumps([], indent=2))
        else:
            typer.echo(render_no_matches())
        return

    headers = store.sessions_for_cwd(target)
    headers.sort(
        key=lambda item: (item[1].get("timestamp") or ""),
        reverse=True,
    )

    results: list[tuple[Session, list[dict], int]] = []
    searched = 0
    for path, header in headers:
        if searched >= limit:
            break
        searched += 1
        session = store.parse(path)
        if session is None:
            continue
        if since_date is not None:
            start_date = _date_of(session.start)
            if start_date is None or start_date < since_date:
                continue
        hits = find_hits(session.messages, query, role_list)
        if not hits:
            continue
        shown_hits = hits[:MAX_HITS_PER_SESSION]
        results.append((session, shown_hits, len(hits) - len(shown_hits)))

    if as_json:
        payload = [
            {
                "session_id": session.id,
                "hits": [
                    {
                        "role": hit["role"],
                        "ts": format_local_iso(hit["ts"]),
                        "excerpt": hit["excerpt"],
                    }
                    for hit in hits
                ],
            }
            for session, hits, _ in results
        ]
        typer.echo(json.dumps(payload, indent=2))
        return

    if not results:
        typer.echo(render_no_matches())
        return

    for session, hits, truncated in results:
        typer.echo(render_find_session(session, hits, truncated=truncated))
        typer.echo("")


def main() -> None:
    """Console-script entrypoint."""
    app()


if __name__ == "__main__":
    main()


__all__ = ["app", "main"]
