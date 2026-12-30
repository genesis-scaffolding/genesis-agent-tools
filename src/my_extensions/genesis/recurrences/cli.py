"""Typer sub-app for ``genesis recurrences ...``.

Command surface:

    genesis recurrences list [--all]
    genesis recurrences read <series-uid>
    genesis recurrences update <series-uid>
    genesis recurrences cancel <series-uid>

A recurrence series is the schedule owner for a set of materialized
task occurrences. These commands are the series-side editing surface;
ordinary task edits remain the occurrence-side surface.

All subcommands share ``--cwd``, ``--host`` and ``--json``. Errors exit
non-zero with one line on stderr and never expose a traceback for an
ordinary API or input error.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Optional

import typer

from .._cli_helpers import _err, _read_input, _resolve_client
from .formatters import (
    format_series_cancel_result,
    format_series_detail,
    format_series_line,
    format_series_update_result,
)
from ..api.client import GenesisAPIError
from ..models import (
    RecurrenceAnchor,
    RecurrenceFrequency,
    RecurrenceSeriesUpdateIn,
)


app = typer.Typer(
    help=(
        "Inspect and edit recurrence series. The series owns the schedule; "
        "its materialized occurrences own content and lifecycle."
    ),
    no_args_is_help=True,
)


#: Statuses shown by ``recurrences list`` unless ``--all`` is supplied.
DEFAULT_VISIBLE_STATUSES: tuple[str, ...] = ("active", "finished")


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _resolve_frequency(value: str) -> RecurrenceFrequency:
    try:
        return RecurrenceFrequency(value.lower())
    except ValueError:
        valid = ", ".join(item.value for item in RecurrenceFrequency)
        _err(f"Invalid recurrence frequency {value!r}. Valid: {valid}.")


def _resolve_anchor(value: str) -> RecurrenceAnchor:
    try:
        return RecurrenceAnchor(value.lower())
    except ValueError:
        valid = ", ".join(item.value for item in RecurrenceAnchor)
        _err(f"Invalid recurrence anchor {value!r}. Valid: {valid}.")


def _parse_date(value: str, *, flag_name: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        _err(f"Invalid date {value!r} for {flag_name}; expected YYYY-MM-DD.")


def _error_detail(error: GenesisAPIError) -> str:
    body = error.body
    if isinstance(body, dict):
        detail = body.get("detail")
        if isinstance(detail, str):
            return detail
        if detail is not None:
            return str(detail)
    return str(error)


def _fail_series_error(
    error: GenesisAPIError,
    series_uid: str,
    *,
    cancelled_is_final: bool = False,
) -> None:
    """Render one recurrence API error using the CLI's clean-error rules."""
    detail = _error_detail(error)
    if error.status == 409 and cancelled_is_final:
        _err(
            f"Series {series_uid} is cancelled and cannot be changed — "
            "a cancelled series is final; create a new series instead."
        )
    if error.status == 422:
        _err(detail)
    if error.status in (404, 405):
        lowered = detail.lower()
        if "recurrence series" in lowered and (
            "not found" in lowered or "does not exist" in lowered
        ):
            _err(f"Recurrence series {series_uid} not found.")
        _err(
            "This genesis server does not expose the recurrence endpoints "
            f"(HTTP {error.status}) — the backend needs the ADR-033 release."
        )
    _err(str(error))


def _print_json(value: object) -> None:
    typer.echo(json.dumps(value, indent=2, ensure_ascii=False, default=str))


# ---------------------------------------------------------------------------
# genesis recurrences list
# ---------------------------------------------------------------------------


@app.command("list")
def recurrences_list(
    show_all: bool = typer.Option(
        False,
        "--all",
        help="Also show cancelled and inactive series. The default shows "
             "active and finished series only.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List recurrence series with their rule, horizon, and current state."""
    client = _resolve_client(cwd, host)
    try:
        out = client.list_recurrence_series()
    except GenesisAPIError as error:
        _fail_series_error(error, "<series>")

    if show_all:
        items = list(out.items)
    else:
        items = [
            item
            for item in out.items
            if item.status.lower() in DEFAULT_VISIBLE_STATUSES
        ]

    if as_json:
        _print_json(
            {
                "items": [item.model_dump(mode="json") for item in items],
                "total": len(items),
            }
        )
        return

    if not items:
        typer.echo("No recurrence series found.")
        return


    for item in items:
        typer.echo(format_series_line(item))


# ---------------------------------------------------------------------------
# genesis recurrences read
# ---------------------------------------------------------------------------


@app.command("read")
def recurrences_read(
    series_uid: str = typer.Argument(..., help="Recurrence series UID (r-...)."),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Inspect one recurrence series, its template, and future occurrences."""
    client = _resolve_client(cwd, host)
    try:
        series = client.read_recurrence_series(series_uid)
    except GenesisAPIError as error:
        _fail_series_error(error, series_uid)
    if series is None:
        _err(f"Recurrence series {series_uid} not found.")

    if as_json:
        _print_json(series.model_dump(mode="json"))
        return


    typer.echo(format_series_detail(series))


# ---------------------------------------------------------------------------
# genesis recurrences update
# ---------------------------------------------------------------------------


@app.command("update")
def recurrences_update(
    series_uid: str = typer.Argument(..., help="Recurrence series UID (r-...)."),
    recurrence_frequency: Optional[str] = typer.Option(
        None,
        "--recurrence-frequency",
        help="New frequency: daily, weekly, monthly, or yearly.",
    ),
    recurrence_interval: Optional[int] = typer.Option(
        None,
        "--recurrence-interval",
        help="Repeat every N frequency units (N >= 1).",
    ),
    recurrence_anchor: Optional[str] = typer.Option(
        None,
        "--recurrence-anchor",
        help="New anchor field: assigned_date, hard_deadline, or scheduled_start.",
    ),
    start_date: Optional[str] = typer.Option(
        None,
        "--start-date",
        help="New series start date (YYYY-MM-DD).",
    ),
    recurrence_end_date: Optional[str] = typer.Option(
        None,
        "--recurrence-end-date",
        help="New last allowed occurrence date (YYYY-MM-DD).",
    ),
    clear_end_date: bool = typer.Option(
        False,
        "--clear-end-date",
        help="Remove the series end date (open-ended series).",
    ),
    title: Optional[str] = typer.Option(
        None,
        "--title",
        help="New template title. Conflicts with --title-file.",
    ),
    title_file: Optional[Path] = typer.Option(
        None,
        "--title-file",
        help="File holding the new template title ('-' = stdin). "
             "Conflicts with --title.",
    ),
    description: Optional[str] = typer.Option(
        None,
        "--description",
        help="New template description. Conflicts with --description-file.",
    ),
    description_file: Optional[Path] = typer.Option(
        None,
        "--description-file",
        help="File holding the new template description ('-' = stdin). "
             "Conflicts with --description.",
    ),
    project_id: Optional[str] = typer.Option(
        None, "--project-id", help="New project UID for the template."
    ),
    priority: Optional[int] = typer.Option(
        None, "--priority", help="New template priority."
    ),
    duration_minutes: Optional[int] = typer.Option(
        None, "--duration-minutes", help="New template duration in minutes."
    ),
    recurrence_count: Optional[int] = typer.Option(
        None,
        "--recurrence-count",
        "--materialized-future-count",
        help="Materialized horizon: open future occurrences to keep (1..100).",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Edit a recurrence series and apply the change to its open occurrences."""
    if recurrence_end_date is not None and clear_end_date:
        _err(
            "Pass either --recurrence-end-date or --clear-end-date, not both."
        )

    payload: dict = {}
    if recurrence_frequency is not None:
        payload["frequency"] = _resolve_frequency(recurrence_frequency)
    if recurrence_interval is not None:
        if recurrence_interval < 1:
            _err("--recurrence-interval must be at least 1.")
        payload["interval"] = recurrence_interval
    if recurrence_anchor is not None:
        payload["anchor"] = _resolve_anchor(recurrence_anchor)
    if start_date is not None:
        payload["start_date"] = _parse_date(
            start_date, flag_name="--start-date"
        )
    if recurrence_end_date is not None:
        payload["end_date"] = _parse_date(
            recurrence_end_date, flag_name="--recurrence-end-date"
        )
    elif clear_end_date:
        # A deliberate clear is an explicit null on the field: the API's
        # patch convention makes a null clear the field.
        payload["end_date"] = None
    resolved_title = _read_input(
        title,
        title_file,
        flag_name="--title",
        file_name="--title-file",
    )
    if resolved_title is not None:
        payload["title"] = resolved_title
    resolved_description = _read_input(
        description,
        description_file,
        flag_name="--description",
        file_name="--description-file",
    )
    if resolved_description is not None:
        payload["description"] = resolved_description
    if project_id is not None:
        payload["project_id"] = project_id
    if priority is not None:
        payload["priority"] = priority
    if duration_minutes is not None:
        if duration_minutes < 0:
            _err("--duration-minutes must be at least 0.")
        payload["duration_minutes"] = duration_minutes
    if recurrence_count is not None:
        if not 1 <= recurrence_count <= 100:
            _err("--recurrence-count must be between 1 and 100.")
        payload["materialized_future_count"] = recurrence_count

    body = RecurrenceSeriesUpdateIn(**payload)
    client = _resolve_client(cwd, host)
    try:
        result = client.update_recurrence_series(series_uid, body)
    except GenesisAPIError as error:
        _fail_series_error(error, series_uid, cancelled_is_final=True)

    if as_json:
        _print_json(result.model_dump(mode="json"))
        return


    typer.echo(format_series_update_result(result))


# ---------------------------------------------------------------------------
# genesis recurrences cancel
# ---------------------------------------------------------------------------


@app.command("cancel")
def recurrences_cancel(
    series_uid: str = typer.Argument(..., help="Recurrence series UID (r-...)."),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Cancel a recurrence series; completed history and the current occurrence remain."""
    client = _resolve_client(cwd, host)
    try:
        result = client.cancel_recurrence_series(series_uid)
    except GenesisAPIError as error:
        _fail_series_error(error, series_uid)

    if as_json:
        _print_json(result.model_dump(mode="json"))
        return


    typer.echo(format_series_cancel_result(result))


__all__ = ["app", "DEFAULT_VISIBLE_STATUSES"]
