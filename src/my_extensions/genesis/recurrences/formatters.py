"""Pure markdown renderers for the ``genesis recurrences`` commands.

No I/O lives here. The CLI handlers fetch wire models and pass them to
these functions; unit tests can therefore exercise the human-readable
output without a server or a Typer context.
"""

from __future__ import annotations

from typing import Iterable, Optional

from ..formatters import format_recurrence_rule, format_recurrence_rule_compact
from ..models import (
    CancelSeriesOut,
    RecurrenceSeriesOut,
    RecurrenceSeriesSummaryOut,
    RecurrenceSeriesUpdateOut,
)


def _date_or_dash(value) -> str:
    return value.isoformat() if value is not None else "—"


def _offset_or_dash(value: Optional[int]) -> str:
    return f"{value} days" if value is not None else "—"


def _uid_list(uids: Iterable[str]) -> str:
    values = list(uids)
    return ", ".join(values) if values else "(none)"


def format_series_line(summary: RecurrenceSeriesSummaryOut) -> str:
    """Render one recurrence-series summary as a single line."""
    rule = format_recurrence_rule_compact(summary.frequency, summary.interval)
    end = (
        f", until {summary.end_date.isoformat()}"
        if summary.end_date is not None
        else ""
    )
    current = summary.current_task_uid or "—"
    next_date = _date_or_dash(summary.next_occurrence_date)
    project = f" [project:{summary.project_id}]" if summary.project_id else ""
    return (
        f"[Series ID: {summary.uid}] **{summary.status}** {summary.title} — "
        f"{rule}, anchor {summary.anchor.value}, "
        f"from {summary.start_date.isoformat()}{end}, "
        f"horizon {summary.materialized_future_count}, "
        f"current {current}, next {next_date} "
        f"(open {summary.open_occurrence_count}, history {summary.history_count})"
        f"{project}"
    )


def _series_state(series: RecurrenceSeriesOut) -> str:
    if series.active:
        return "active"
    if series.stop_reason == "cancelled":
        return "cancelled"
    if series.stop_reason == "finished":
        return "finished"
    return "inactive"


def format_series_detail(series: RecurrenceSeriesOut) -> str:
    """Render the full inspection state of one recurrence series."""
    template = series.template
    lines = [
        f"# Series {series.uid}: {template.title}",
        f"**rule:** {format_recurrence_rule(series.frequency, series.interval)} "
        f"(anchor {series.anchor.value})",
        f"**status:** {_series_state(series)}",
        f"**stop reason:** {series.stop_reason or '—'}",
        f"**start date:** {series.start_date.isoformat()}",
        (
            f"**end date:** {series.end_date.isoformat()}"
            if series.end_date is not None
            else "**end date:** — (open-ended)"
        ),
        f"**horizon:** {series.materialized_future_count} future occurrences materialized",
        f"**current occurrence:** {series.current_task_uid or '—'}",
        f"**next occurrence:** {_date_or_dash(series.next_occurrence_date)}",
        "",
        "## Template",
        "",
        f"  **title:** {template.title}",
        f"  **description:** {template.description if template.description is not None else '—'}",
        f"  **project:** {template.project_id or '—'}",
        f"  **priority:** {template.priority if template.priority is not None else '—'}",
        f"  **duration:** {f'{template.scheduled_duration}min' if template.scheduled_duration is not None else '—'}",
        f"  **deadline local time:** {template.deadline_local_time or '—'}",
        f"  **scheduled local time:** {template.scheduled_local_time or '—'}",
        f"  **assigned offset:** {_offset_or_dash(template.assigned_offset_days)}",
        f"  **deadline offset:** {_offset_or_dash(template.deadline_offset_days)}",
        f"  **scheduled offset:** {_offset_or_dash(template.scheduled_offset_days)}",
        "",
        "## Future occurrences",
        "",
    ]
    if series.future_occurrences:
        for occurrence in series.future_occurrences:
            lines.append(
                f"  - [{occurrence.index}] {occurrence.uid} — "
                f"{_date_or_dash(occurrence.occurrence_date)}"
            )
    else:
        lines.append("  _No future occurrences materialized._")
    return "\n".join(lines)


def format_series_update_result(result: RecurrenceSeriesUpdateOut) -> str:
    """Render the affected occurrence UIDs and effective state of an edit."""
    current = result.current_task_uid or "—"
    next_date = _date_or_dash(result.next_occurrence_date)
    return "\n".join(
        [
            f"Updated series {result.series_uid}.",
            f"  created:  {_uid_list(result.created_task_uids)}",
            f"  updated:  {_uid_list(result.updated_task_uids)}",
            f"  canceled: {_uid_list(result.canceled_task_uids)}",
            (
                f"Effective: horizon {result.materialized_future_count}, "
                f"current {current}, next {next_date}."
            ),
        ]
    )


def format_series_cancel_result(result: CancelSeriesOut) -> str:
    """Render the canceled occurrence UIDs and resulting series state."""
    state = "active" if result.active else "inactive"
    stop_reason = "" if result.active else " (stop reason: cancelled)"
    return "\n".join(
        [
            f"Cancelled series {result.series_uid}.",
            f"  canceled: {_uid_list(result.canceled_uids)}",
            f"  state: {state}{stop_reason}",
        ]
    )


__all__ = [
    "format_series_cancel_result",
    "format_series_detail",
    "format_series_line",
    "format_series_update_result",
]
