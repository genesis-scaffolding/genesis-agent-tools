"""Typer sub-app for ``genesis time-log ...``.

Command surface:

    genesis time-log list [--task-id ...] [--status ...] [--active-only]
                          [--sort-by ...] [--order ...] [--offset N] [--limit N]
                          [--json]
    genesis time-log read <uid> [--json]
    genesis time-log start --label TEXT [--mode countup|countdown]
                           [--duration-minutes N] [--category ...] [--task-id ...]
                           [--description ... | --description-file ...] [--json]
    genesis time-log stop <uid> [--completed-at ...] [--category ...] [--json]
    genesis time-log lodge --label TEXT --start DATETIME --duration-minutes N
                           [--category ...] [--task-id ...]
                           [--description ... | --description-file ...] [--json]
    genesis time-log discard <uid>

All subcommands share ``--cwd`` and ``--host``. Errors exit non-zero with
one line on stderr and never expose a traceback for an ordinary API or
input error.

The sub-app is grafted onto the root app by
:mod:`my_extensions.genesis.cli`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer

from .._cli_helpers import (
    DEFAULT_PAGE_SIZE,
    _err,
    _parse_dt_to_wire,
    _print_or_json,
    _read_input,
    _resolve_client,
)
from ..api.client import GenesisAPIError
from ..formatters import format_time_log_line, pagination_footer
from ..dates import format_for_display


app = typer.Typer(help="Time log commands.")


# ---------------------------------------------------------------------------
# time-log
# ---------------------------------------------------------------------------


@app.command("list")
def time_log_list(
    task_id: Optional[str] = typer.Option(None, "--task-id"),
    status: Optional[str] = typer.Option(None, "--status"),
    active_only: bool = typer.Option(False, "--active-only"),
    sort_by: Optional[str] = typer.Option(None, "--sort-by"),
    order: Optional[str] = typer.Option(None, "--order"),
    offset: int = typer.Option(0, "--offset", help="Pagination offset (default: 0)."),
    limit: int = typer.Option(DEFAULT_PAGE_SIZE, "--limit", help=f"Page size (default: {DEFAULT_PAGE_SIZE})."),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List time-log entries.

    With no filter flags, lists ALL entries (completed and in-progress),
    newest first. --active-only restricts to in-progress (running) sessions.
    --status <s> exact-matches one status value
    (needs-action|in-progress|completed|canceled).
    """
    if active_only and status:
        _err("--active-only and --status are mutually exclusive; use one or the other.")
    client = _resolve_client(cwd, host)
    try:
        out = client.list_time_log(
            task_id=task_id, status=status, active_only=active_only,
            sort_by=sort_by, order=order,
            offset=offset, limit=limit,
        )
    except GenesisAPIError as e:
        _err(str(e))

    if as_json:
        _print_or_json(
            {
                "items": [t.model_dump(mode="json") for t in out.items],
                "total": out.total,
                "offset": out.offset,
                "limit": out.limit,
            },
            True,
        )
        return

    if not out.items:
        # Explicit empty-result marker so an agent doesn't mistake a
        # legitimately-empty list for a CLI failure.
        typer.echo("No time-log entries found.")
        return

    for entry in out.items:
        typer.echo(format_time_log_line(entry))
    typer.echo(
        pagination_footer(
            len(out.items),
            out.total,
            out.offset,
            out.limit,
            filters={
                "task_id": task_id,
                "status": status,
                "active_only": active_only,
                "sort_by": sort_by,
                "order": order,
            },
        )
    )


@app.command("read")
def time_log_read(
    uid: str = typer.Argument(...),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Read one time-log entry."""
    client = _resolve_client(cwd, host)
    try:
        entry = client.read_time_log(uid)
    except GenesisAPIError as e:
        _err(str(e))
    if entry is None:
        _err(f"Time log {uid} not found.")
    _print_time_log_entry(entry, as_json)


def _print_time_log_entry(entry, as_json: bool) -> None:
    """Render one time-log entry (shared by read / start / stop / lodge).

    The uid in the header is what the agent needs for ``stop`` /
    ``discard`` later, so it stays prominent. ``--json`` dumps the raw
    :class:`TimeLogEntryOut` for programmatic use.
    """
    if as_json:
        _print_or_json(entry.model_dump(mode="json"), True)
        return
    typer.echo(f"# Time log {entry.uid}: {entry.label}")
    typer.echo(f"**status:** {entry.status.value}  ")
    typer.echo(f"**mode:** {entry.mode.value}  ")
    # Category is always shown, including ``other``, since it's an
    # explicit user choice rather than a missing-data marker. Sessions
    # the user didn't bother to classify still deserve an honest tag.
    typer.echo(f"**category:** {entry.category.value}  ")
    # Use the local-TZ helper (same one the stats "Recent sessions"
    # block uses) so timestamps are consistent across all CLI
    # surfaces. ``.isoformat()`` would emit ``+00:00`` because the
    # wire sends UTC ISO strings.
    typer.echo(f"**start:** {format_for_display(entry.start)}  ")
    if entry.due:
        typer.echo(f"**due:** {format_for_display(entry.due)}  ")
    if entry.completed_at:
        typer.echo(f"**completed_at:** {format_for_display(entry.completed_at)}  ")
    if entry.task_id:
        typer.echo(f"**task_id:** {entry.task_id}  ")
    if entry.description:
        typer.echo(f"\n{entry.description}")


@app.command("start")
def time_log_start(
    label: str = typer.Option(..., "--label", help="Session label."),
    mode: str = typer.Option(
        "countup", "--mode",
        help="countup (unbounded, default) or countdown (bounded).",
    ),
    duration_minutes: Optional[int] = typer.Option(
        None, "--duration-minutes", min=1,
        help="Countdown length in minutes. Required for countdown; ignored for countup.",
    ),
    category: Optional[str] = typer.Option(
        None, "--category",
        help="work | learning | workout | family | personal | housework | break | sleep | play | other.",
    ),
    task_id: Optional[str] = typer.Option(
        None, "--task-id",
        help="Aligned task uid. Omit for task-less sessions (gym, errands).",
    ),
    description: Optional[str] = typer.Option(
        None, "--description",
        help="What the session covered (free text). Conflicts with --description-file.",
    ),
    description_file: Optional[Path] = typer.Option(
        None, "--description-file",
        help="Path to a file holding the session description ('-' = stdin). "
             "Conflicts with --description.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Start a new focus session (countup by default).

    Countdown sessions auto-stop server-side when the due time passes.
    An aligned task is flipped to IN_PROGRESS.
    """
    if mode not in ("countup", "countdown"):
        _err(f"Invalid mode {mode!r}: expected countup or countdown.")
    if mode == "countdown" and duration_minutes is None:
        _err(
            "--duration-minutes is required for countdown mode "
            "(or drop --mode for an unbounded countup session)."
        )
    description = _read_input(
        description, description_file,
        flag_name="--description", file_name="--description-file",
    )
    client = _resolve_client(cwd, host)
    try:
        entry = client.start_session(
            label=label,
            mode=mode,
            duration_minutes=duration_minutes,
            category=category,
            task_id=task_id,
            description=description,
        )
    except (ValueError, GenesisAPIError) as e:
        _err(str(e))
    suffix = f", {duration_minutes}m" if mode == "countdown" else ""
    typer.echo(f"Started session {entry.uid} ({mode}{suffix})\n")
    _print_time_log_entry(entry, as_json)


@app.command("stop")
def time_log_stop(
    uid: str = typer.Argument(...),
    completed_at: Optional[str] = typer.Option(
        None, "--completed-at",
        help="Stop time. Defaults to now. ISO datetime; naive = local TZ.",
    ),
    category: Optional[str] = typer.Option(
        None, "--category",
        help="Override the session category (work | learning | workout | family | personal | housework | break | sleep | play | other).",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Stop a running focus session and fire its XP event.

    Bare ``stop <uid>`` is the normal form — the server stamps
    ``completed_at`` with now. Use ``--completed-at`` only for
    retrospective stopping; ``--category`` to re-tag at stop time.
    """
    wire_completed_at = (
        _parse_dt_to_wire(completed_at, end_of_day=False)
        if completed_at is not None
        else None
    )
    client = _resolve_client(cwd, host)
    try:
        entry = client.stop_session(
            uid,
            completed_at=wire_completed_at,
            category=category,
        )
    except GenesisAPIError as e:
        _err(str(e))
    typer.echo(f"Stopped session {entry.uid}\n")
    _print_time_log_entry(entry, as_json)


@app.command("lodge")
def time_log_lodge(
    label: str = typer.Option(..., "--label", help="Session label."),
    start: str = typer.Option(
        ..., "--start",
        help="Session start. ISO datetime; naive = local TZ. Date-only = start-of-day.",
    ),
    duration_minutes: int = typer.Option(
        ..., "--duration-minutes", min=1,
        help="Session length in minutes.",
    ),
    category: Optional[str] = typer.Option(
        None, "--category",
        help="work | learning | workout | family | personal | housework | break | sleep | play | other.",
    ),
    task_id: Optional[str] = typer.Option(
        None, "--task-id",
        help="Aligned task uid. Omit for task-less sessions.",
    ),
    description: Optional[str] = typer.Option(
        None, "--description",
        help="What the session covered (free text). Conflicts with --description-file.",
    ),
    description_file: Optional[Path] = typer.Option(
        None, "--description-file",
        help="Path to a file holding the session description ('-' = stdin). "
             "Conflicts with --description.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Lodge a completed focus session (retrospective logging).

    Records a session that already finished, e.g. backfilling time the
    user did not track live during daily review. Fires the XP event for
    the session duration.
    """
    wire_start = _parse_dt_to_wire(start, end_of_day=False)
    description = _read_input(
        description, description_file,
        flag_name="--description", file_name="--description-file",
    )
    client = _resolve_client(cwd, host)
    try:
        entry = client.lodge_completed_session(
            label=label,
            start=wire_start,
            duration_minutes=duration_minutes,
            category=category,
            task_id=task_id,
            description=description,
        )
    except GenesisAPIError as e:
        _err(str(e))
    typer.echo(f"Lodged session {entry.uid} ({duration_minutes}m)\n")
    _print_time_log_entry(entry, as_json)


@app.command("discard")
def time_log_discard(
    uid: str = typer.Argument(...),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Delete a running focus session without recording it.

    Use when a session was started in error and should not count toward
    stats or XP.
    """
    client = _resolve_client(cwd, host)
    try:
        client.discard_session(uid)
    except GenesisAPIError as e:
        _err(str(e))
    typer.echo(f"Discarded session {uid}.")


