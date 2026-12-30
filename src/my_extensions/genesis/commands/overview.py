"""The ``genesis overview`` and ``genesis stats`` root commands.

Command surface:

    genesis overview --period day|week|month|year [--offset N]
                     [--reference-date ...] [--stats-period ...]
                     [--stats-top-n N] [--stats-recent-limit N] [--json]
    genesis stats [--period this-week|this-month|last-30-days|all-time]
                  [--top-n N] [--recent-limit N] [--json]

``overview`` is the composite day/week/month/year status view (journals,
tasks and the always-on statistics block). ``stats`` is the focus-session
productivity rollup on its own.

Both are root-level commands (not groups), so
:mod:`my_extensions.genesis.cli` registers them with
``app.command("overview")(overview)`` and ``app.command("stats")(stats)``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer

from .._cli_helpers import (
    _err,
    _print_or_json,
    _resolve_client,
    _resolve_statistics_period,
)
from ..api.client import GenesisAPIError
from ..dates import date_range_to_wire, stats_period_window
from ..formatters import render_statistics_markdown, render_stats_xp_section
from ..overview import aggregate_xp_by_stat, build_overview
from .xp import XP_DEFAULT_PAGE_SIZE


# ---------------------------------------------------------------------------
# overview
# ---------------------------------------------------------------------------




def overview(
    period: str = typer.Option(..., "--period", help="day|week|month|year"),
    offset: int = typer.Option(0, "--offset"),
    reference_date: Optional[str] = typer.Option(None, "--reference-date"),
    stats_period: Optional[str] = typer.Option(
        None, "--stats-period",
        help="this-week|this-month|last-30-days|all-time. "
             "Period for the always-on <STATISTICS> block. "
             "If omitted, derived from --period: day/week -> this-week, "
             "month -> this-month, year -> all-time. Pass explicitly to override.",
    ),
    stats_top_n: Optional[int] = typer.Option(
        None, "--stats-top-n",
        help="Cap for the Top-tasks table in the stats block (1-100). Default: 10.",
    ),
    stats_recent_limit: Optional[int] = typer.Option(
        None, "--stats-recent-limit",
        help="Cap for the Recent-sessions list in the stats block (1-200). Default: 20.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Composite day/week/month/year status overview.

    Always includes a ``<STATISTICS>`` block with the focus-session
    rollup. The stats period is independent of the overview window
    (default ``this-week``) so a day-level overview still shows "what
    sessions ran this week so far".

    The stats block is rendered with full detail (KPIs, daily activity,
    by-task, recent sessions). For a fresh fetch with custom filters,
    use ``genesis stats`` directly.
    """
    # Validate stats_period eagerly so the user gets a clean error before
    # we hit the network.
    stats_period_value: Optional[str] = None
    if stats_period is not None:
        stats_period_value = _resolve_statistics_period(stats_period).value

    client = _resolve_client(cwd, host)
    try:
        result = build_overview(
            client,
            period,
            offset=offset,
            reference_date=reference_date,
            stats_period=stats_period_value,
            stats_top_n=stats_top_n,
            stats_recent_limit=stats_recent_limit,
        )
    except (GenesisAPIError, ValueError) as e:
        _err(str(e))

    if as_json:
        _print_or_json(
            {
                "window": result.window,
                "period": result.period,
                "journals": [j.model_dump(mode="json") for j in result.journals],
                "tasks": [t.model_dump(mode="json") for t in result.tasks],
                "total_tasks_returned": result.total_tasks_returned,
                "completed_tasks": [
                    t.model_dump(mode="json") for t in result.completed_tasks
                ],
                "total_completed_tasks_returned": result.total_completed_tasks_returned,
                "statistics": (
                    result.statistics.model_dump(mode="json")
                    if result.statistics is not None
                    else None
                ),
                "statistics_error": result.statistics_error,
                "stats_config": [
                    s.model_dump(mode="json") for s in result.stats_config
                ],
                "xp_by_stat": result.xp_by_stat,
                "xp_error": result.xp_error,
                "missing_slots": [
                    {
                        "type": s.type,
                        "date_start": s.date_start.isoformat(),
                        "date_end": s.date_end.isoformat(),
                        "label": s.label,
                    }
                    for s in result.missing_slots
                ],
            },
            True,
        )
        return

    typer.echo(result.markdown)


def stats(
    period: Optional[str] = typer.Option(
        None, "--period",
        help="this-week|this-month|last-30-days|all-time. Default: this-week.",
    ),
    top_n: Optional[int] = typer.Option(
        None, "--top-n",
        help="Top-N tasks cap (1-100). Default: 10.",
    ),
    recent_limit: Optional[int] = typer.Option(
        None, "--recent-limit",
        help="Recent-sessions cap (1-200). Default: 20.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Focus-session productivity rollup (KPIs + daily activity + by task + recent).

    Pre-aggregated on the server: KPIs (total time, session count, avg
    per session, tasks touched), per-day focus minutes, top-N tasks by
    time, and the most recent completed sessions.

    The default period is ``this-week``; pass ``--period`` to widen the
    window. Same data is embedded in ``genesis overview`` regardless of
    the overview period — use this command when you want the full
    rollup with custom parameters or without the rest of the overview.

    When the game layer is active, the output carries a ``## XP``
    section: the per-stat XP delta (net, loss, event count) for the
    stats period's window, plus a pointer to the exact
    ``genesis xp list --since/--until`` command for the individual
    events. The window mirrors the server's stats period bounds
    (partial, current-anchored; see the section's label). A XP fetch
    failure renders a one-line note in the section and never fails the
    stats output.
    """
    # Validate period eagerly; default is the server-side default.
    period_value: Optional[str] = None
    if period is not None:
        period_value = _resolve_statistics_period(period).value

    client = _resolve_client(cwd, host)
    try:
        out = client.get_statistics(
            period=period_value,
            top_n=top_n,
            recent_limit=recent_limit,
        )
    except GenesisAPIError as e:
        _err(str(e))

    # Best-effort XP section. The game gate (``list_stats``) 403 means
    # the layer is disabled: skip silently (the user opted out). Any
    # other failure renders a note in the section; the stats output
    # itself is never failed by it.
    xp_stats_config: list = []
    xp_by_stat: Optional[dict[str, dict[str, int]]] = None
    xp_window: Optional[dict[str, str]] = None
    xp_note: Optional[str] = None
    try:
        xp_stats_config = client.list_stats()
        if xp_stats_config:
            xp_window = stats_period_window(out.period.value)
            # The API client expects UTC wire datetimes; the window is
            # date-only local bounds, so convert at the boundary (the
            # same convention the overview's XP fetch uses). The
            # fetch's upper bound is the window's exclusive marker;
            # the dig-in pointer uses the last covered day (xp list
            # applies end-of-day itself).
            since_wire, until_wire = date_range_to_wire(
                xp_window["start"], xp_window["until"], until_start_of_day=True
            )
            events_out = client.list_xp_events(
                since=since_wire,
                until=until_wire,
                limit=XP_DEFAULT_PAGE_SIZE,
            )
            xp_by_stat = aggregate_xp_by_stat(events_out.items, xp_stats_config)
    except Exception as e:
        # Best-effort block: any failure never fails the stats output.
        # A 403 from the game gate means the layer is disabled — skip
        # silently (leave everything None). Any other failure (a
        # transport error, an API error) renders as a note in the
        # section so the reader knows the absence is a real gap.
        if not (isinstance(e, GenesisAPIError) and e.status == 403):
            xp_note = str(e)

    if as_json:
        payload = out.model_dump(mode="json")
        payload["xp"] = (
            {
                "period": out.period.value,
                "window": xp_window,
                "by_stat": xp_by_stat,
                "note": xp_note,
            }
            if xp_by_stat is not None or xp_note is not None
            else None
        )
        _print_or_json(payload, True)
        return

    text = render_statistics_markdown(out)
    if xp_note is not None or xp_by_stat is not None:
        text = text + "\n\n" + render_stats_xp_section(
            period_label=out.period.value,
            window=xp_window or {},
            stats_config=xp_stats_config,
            by_stat=xp_by_stat or {},
            note=xp_note,
        )
    typer.echo(text)


