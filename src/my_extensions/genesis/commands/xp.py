"""Typer sub-app for ``genesis xp ...``.

Command surface:

    genesis xp list [--stat-id ...] [--kind ...] [--source-task-id ...]
                    [--source-session-id ...] [--since ...] [--until ...]
                    [--offset N] [--limit N] [--json]
    genesis xp show [--json]
    genesis xp create --reason ... | --task-id ... | --session-id ...
                    [--stat-id ...] [--delta N] [--idempotency-key ...]
                    [--occurred-at ...] [--json]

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
    _err,
    _parse_filter_dt,
    _print_or_json,
    _read_input,
    _resolve_client,
    _resolve_stat_id,
    _resolve_xp_kind,
)
from ..api.client import GenesisAPIError
from ..dates import format_for_display
from ..formatters import (
    pagination_footer,
    render_xp_show_markdown,
    xp_signed,
)


app = typer.Typer(help="XP event commands (life-gamification layer).")


# ---------------------------------------------------------------------------
# xp
# ---------------------------------------------------------------------------


# Default page size for ``xp list``. Higher than the usual 30 because the
# overview pulls a whole week / month of XP events in a single fetch —
# capping at 30 would silently truncate the rollup and hide the loss
# totals the user actually cares about. 500 fits a week comfortably and
# most months even for heavy users.
XP_DEFAULT_PAGE_SIZE: int = 500


@app.command("list")
def xp_list(
    stat_id: Optional[str] = typer.Option(
        None, "--stat-id",
        help="Filter to one stat (courage|discipline|charisma|knowledge|vitality).",
    ),
    kind: Optional[str] = typer.Option(
        None, "--kind", help="Filter to gain or loss.",
    ),
    source_task_id: Optional[str] = typer.Option(
        None, "--source-task-id",
        help="Filter to events fired by a specific task completion.",
    ),
    source_session_id: Optional[str] = typer.Option(
        None, "--source-session-id",
        help="Filter to events fired by a specific focus session stop.",
    ),
    since: Optional[str] = typer.Option(
        None, "--since",
        help="Date or ISO 8601 datetime. Inclusive lower bound on occurred_at. "
             "Accepts YYYY-MM-DD (start-of-day in local TZ), naive ISO "
             "datetime (assumed local TZ), or with explicit offset. The CLI "
             "converts to UTC for the wire.",
    ),
    until: Optional[str] = typer.Option(
        None, "--until",
        help="Date or ISO 8601 datetime. Exclusive upper bound on occurred_at. "
             "Same accepted forms as --since.",
    ),
    offset: int = typer.Option(0, "--offset", help="Pagination offset (default: 0)."),
    limit: int = typer.Option(
        XP_DEFAULT_PAGE_SIZE, "--limit",
        help=f"Page size (default: {XP_DEFAULT_PAGE_SIZE}).",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List XP events newest first.

    XP events fire automatically on task completion and session stop
    (the backend wires this in the facade). Use ``xp create --reason``
    for ad-hoc rewards and penalties that don't fit the auto-fire
    pattern.

    Date/datetime filters mirror ``tasks list``:

    - ``YYYY-MM-DD`` — start-of-day in local TZ for ``since``, end-of-day for ``until``.
    - ``YYYY-MM-DDTHH:MM:SS`` — naive ISO; assumed local TZ.
    - ``YYYY-MM-DDTHH:MM:SS+HH:MM`` / ``...Z`` — used as-is.

    The CLI converts to UTC ISO 8601 for the wire; the footer echoes
    the local-tz display value so the agent reads in local terms.
    """
    # Validate the wire-side enums at the CLI layer so the agent sees a
    # clean message instead of a 422 from the server.
    if stat_id is not None:
        _resolve_stat_id(stat_id)
    if kind is not None:
        _resolve_xp_kind(kind)

    since_p = _parse_filter_dt(since, end_of_day=False)
    until_p = _parse_filter_dt(until, end_of_day=True)

    client = _resolve_client(cwd, host)
    try:
        out = client.list_xp_events(
            stat_id=stat_id,
            kind=kind,
            source_task_id=source_task_id,
            source_session_id=source_session_id,
            since=since_p[0] if since_p else None,
            until=until_p[0] if until_p else None,
            offset=offset,
            limit=limit,
        )
    except GenesisAPIError as e:
        # A 403 here means the game layer is disabled. Surface a
        # actionable message (the user can flip ``game.enabled`` in
        # ``configs.yaml`` and retry) rather than the generic HTTP
        # envelope.
        if e.status == 403:
            _err(
                "Game layer is disabled in configs.yaml. "
                "Set `game.enabled: true` and retry."
            )
        _err(str(e))

    if as_json:
        _print_or_json(
            {
                "items": [e.model_dump(mode="json") for e in out.items],
                "total": out.total,
                "offset": out.offset,
                "limit": out.limit,
            },
            True,
        )
        return

    if not out.items:
        typer.echo("No XP events found.")
        return

    for e in out.items:
        # Source attribution is exactly one of the three sources. Pick
        # the most specific label available.
        if e.source_task_id:
            source = f"task: {e.source_task_id}"
        elif e.source_session_id:
            source = f"session: {e.source_session_id}"
        else:
            source = f"reason: {e.reason}"
        # ``occurred_at`` is a tz-aware datetime the wire sent in UTC;
        # format in local TZ with the TZ label, same convention as
        # every other datetime the CLI prints.
        when = format_for_display(e.occurred_at)
        typer.echo(
            f"[XP Event ID: {e.uid}] **{e.stat_id}** "
            f"{xp_signed(e.delta)} ({e.kind.value}) "
            f"{source} \u2014 {when}"
        )
    typer.echo(
        pagination_footer(
            len(out.items),
            out.total,
            out.offset,
            out.limit,
            filters={
                "stat_id": stat_id,
                "kind": kind,
                "source_task_id": source_task_id,
                "source_session_id": source_session_id,
                "since": since_p[1] if since_p else None,
                "until": until_p[1] if until_p else None,
            },
        )
    )


@app.command("show")
def xp_show(
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Show the current XP level per stat.

    Per-stat XP totals, levels, labels, and progress to the next level
    are computed server-side from all stored events — no event list
    fetch, no client-side summing. The level thresholds come from
    ``GET /game/curve`` (a server-side constant; nothing here is
    hardcoded). The trailing line states the next level's cumulative
    threshold so a reader can detect a level-up between runs without
    recomputing from events.

    ``--json`` dumps the full payload (per-stat progress + the curve).
    """
    client = _resolve_client(cwd, host)
    try:
        state = client.get_character()
        curve = client.get_curve()
    except GenesisAPIError as e:
        if e.status == 403:
            _err(
                "Game layer is disabled in configs.yaml. "
                "Set `game.enabled: true` and retry."
            )
        _err(str(e))

    if as_json:
        _print_or_json(
            {
                # ``by_alias`` so the stat identifier comes out as the
                # wire name ``stat_id``, matching every other xp
                # command's JSON shape.
                "progress": [
                    p.model_dump(mode="json", by_alias=True)
                    for p in state.progress
                ],
                "curve": [c.model_dump(mode="json") for c in curve],
            },
            True,
        )
        return

    typer.echo(render_xp_show_markdown(state, curve))


@app.command("create")
def xp_create(
    reason: Optional[str] = typer.Option(
        None, "--reason",
        help="Ad-hoc reason for the event (e.g. 'manual reward'). "
             "Mutually exclusive with --task-id and --session-id. "
             "Conflicts with --reason-file.",
    ),
    reason_file: Optional[Path] = typer.Option(
        None, "--reason-file",
        help="Path to a file holding the ad-hoc reason ('-' = stdin). "
             "Conflicts with --reason.",
    ),
    task_id: Optional[str] = typer.Option(
        None, "--task-id",
        help="Create a source-backed XP event for a specific task. "
             "The backend infers stat/delta from the task. "
             "Mutually exclusive with --reason and --session-id.",
    ),
    session_id: Optional[str] = typer.Option(
        None, "--session-id",
        help="Create a source-backed XP event for a specific focus session. "
             "The backend infers stat/delta from the session. "
             "Mutually exclusive with --reason and --task-id.",
    ),
    stat_id: Optional[str] = typer.Option(
        None, "--stat-id",
        help="Required with --reason (the stat to credit/debit). "
             "Optional with --task-id / --session-id (backend infers when omitted).",
    ),
    delta: Optional[int] = typer.Option(
        None, "--delta",
        help="Signed XP delta. Positive for gains, negative for losses. "
             "Required with --reason, optional with --task-id / --session-id.",
    ),
    idempotency_key: Optional[str] = typer.Option(
        None, "--idempotency-key",
        help="Required with --reason (no auto-derivation for ad-hoc). "
             "For --task-id, defaults to \"task:{uid}:completed\". "
             "For --session-id, defaults to \"session:{uid}:stopped\".",
    ),
    occurred_at: Optional[str] = typer.Option(
        None, "--occurred-at",
        help="Override the event timestamp. Date or ISO 8601 datetime; "
             "same accepted forms as --since / --until on `xp list`.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Create an XP event.

    Three mutually exclusive source modes:

    - ``--reason`` (ad-hoc reward / penalty) — requires ``--stat-id``,
      ``--delta``, and ``--idempotency-key``. Use for manual entries
      that don't fit the auto-fire pattern (e.g. ``−10 discipline for
      a missed deadline``).
    - ``--task-id <uid>`` — source-backed; backend infers
      ``stat_id``/``delta`` from the task when omitted. Idempotency
      key auto-derives as ``task:{uid}:completed`` unless supplied.
    - ``--session-id <uid>`` — source-backed; backend infers from the
      session. Idempotency key auto-derives as
      ``session:{uid}:stopped`` unless supplied.

    Exactly one of the three sources must be supplied.
    """
    # ----- source mutual exclusion -----
    # The reason is resolved first so the check below sees the value
    # that was actually read, not just the inline flag.
    reason = _read_input(
        reason, reason_file,
        flag_name="--reason", file_name="--reason-file",
    )
    sources = [s for s in (reason, task_id, session_id) if s is not None]
    if len(sources) == 0:
        _err(
            "Pass exactly one source: --reason (or --reason-file), --task-id, "
            "or --session-id."
        )
    if len(sources) > 1:
        _err(
            "Pass exactly one source: --reason (or --reason-file), --task-id, "
            "or --session-id. Got multiple."
        )

    # ----- per-source flag requirements -----
    if reason is not None:
        missing: list[str] = []
        if stat_id is None:
            missing.append("--stat-id")
        if delta is None:
            missing.append("--delta")
        if idempotency_key is None:
            missing.append("--idempotency-key")
        if missing:
            # Report every missing flag at once so the agent can fix
            # the whole invocation in a single retry, instead of
            # playing whack-a-mole with one error per missing field.
            _err(
                "With --reason, the following flags are required: "
                f"{', '.join(missing)}."
            )
    elif task_id is not None:
        if idempotency_key is None:
            idempotency_key = f"task:{task_id}:completed"
    elif session_id is not None:
        # session_id is the only remaining source.
        if idempotency_key is None:
            idempotency_key = f"session:{session_id}:stopped"

    if stat_id is not None:
        # The single --stat-id validation point. The --reason path needs
        # it (the stat to credit/debit is required there); the
        # source-backed paths validate only when the agent supplied a
        # --stat-id of its own (the backend infers it otherwise).
        _resolve_stat_id(stat_id)

    # ----- optional timestamp -----
    occurred_at_wire: Optional[str] = None
    if occurred_at is not None:
        # ``--occurred-at`` is a point-in-time; treat like a ``since``
        # filter (start-of-day for date-only inputs). The wire wants
        # the canonical UTC ISO with ``Z``.
        parsed = _parse_filter_dt(occurred_at, end_of_day=False)
        if parsed is not None:
            occurred_at_wire = parsed[0]

    client = _resolve_client(cwd, host)
    try:
        event = client.create_xp_event(
            reason=reason,
            task_id=task_id,
            session_id=session_id,
            stat_id=stat_id,
            delta=delta,
            idempotency_key=idempotency_key,
            occurred_at=occurred_at_wire,
        )
    except GenesisAPIError as e:
        if e.status == 403:
            _err(
                "Game layer is disabled in configs.yaml. "
                "Set `game.enabled: true` and retry."
            )
        _err(str(e))

    if as_json:
        _print_or_json(event.model_dump(mode="json"), True)
    else:
        typer.echo(
            f"Created XP event [{event.uid}]: "
            f"{event.stat_id} {xp_signed(event.delta)} "
            f"({event.kind.value})"
        )


