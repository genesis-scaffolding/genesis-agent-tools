"""Query builders for the ``status_overview`` composite command.

The overview fetches a small, fixed set of journal and task queries for
the requested period, then the caller does parallel HTTP requests,
de-duplicates, and renders a markdown report. The shape of the queries
depends on the period (``day`` / ``week`` / ``month`` / ``year``) and
direction (``review`` vs ``plan``).

The functions here are pure: they return list-of-dicts ready to hand to
the API client, plus structured ``Slot`` lists that name the entries the
overview expects to exist so the report can call out missing ones. No
I/O, no model construction — easy to test.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Iterable


# ---------------------------------------------------------------------------
# Public types
# ---------------------------------------------------------------------------


class Period:
    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    YEAR = "year"


class Direction:
    REVIEW = "review"
    PLAN = "plan"


#: Horizon (in days) of the day overview's "upcoming deadlines" and
#: "upcoming appointments" buckets. Shared with the renderer so the
#: bucket queries and the rendered bucket headers can't drift apart.
UPCOMING_HORIZON_DAYS = 14


@dataclass(frozen=True)
class Slot:
    """An expected periodic entry the overview looks up.

    ``type`` is one of ``daily``/``weekly``/``monthly``/``yearly``.
    ``date_start``/``date_end`` are inclusive on both ends. ``label``
    is a human-readable identifier used in the rendered markdown for
    both filled and missing slots so the LLM can scan them uniformly.

    The slot is "filled" when any journal in the overview's de-duplicated
    response set has matching type AND a ``date`` field that falls within
    ``[date_start, date_end]``. Anything else is reported as missing.
    """

    type: str
    date_start: date
    date_end: date
    label: str


# ---------------------------------------------------------------------------
# Tiny date helpers (kept local — only needed by overview math)
# ---------------------------------------------------------------------------


def _shift_day(d: date, delta: int) -> date:
    return d + timedelta(days=delta)


def _shift_week(d: date, delta_weeks: int) -> tuple[date, date]:
    """Return Monday..Sunday of the week offset by ``delta_weeks`` from ``d``."""
    monday = d - timedelta(days=d.isoweekday() - 1)
    monday = monday + timedelta(weeks=delta_weeks)
    sunday = monday + timedelta(days=6)
    return monday, sunday


def _shift_month(d: date, delta: int) -> tuple[date, date]:
    """Return first/last day of the month offset by ``delta`` from ``d``."""
    month_index = d.month - 1 + delta
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    first = date(year, month, 1)
    if month == 12:
        next_first = date(year + 1, 1, 1)
    else:
        next_first = date(year, month + 1, 1)
    last = next_first - timedelta(days=1)
    return first, last


def _shift_year(d: date, delta: int) -> tuple[date, date]:
    year = d.year + delta
    return date(year, 1, 1), date(year, 12, 31)


def _week_containing(d: date) -> tuple[date, date]:
    return _shift_week(d, 0)


def _month_containing(d: date) -> tuple[date, date]:
    return _shift_month(d, 0)


def _year_containing(d: date) -> tuple[date, date]:
    return _shift_year(d, 0)


# ---------------------------------------------------------------------------
# Journal queries per period
# ---------------------------------------------------------------------------


def overview_journal_queries(
    period: str,
    window: tuple[date, date],
    reference_date: date,
) -> list[dict]:
    """Return the journal queries needed for ``status_overview``.

    Each period has its own logic (per the old TS design feedback doc).
    The output is a list of dicts suitable for ``GET /productivity/journals``.
    """
    start, end = window
    queries: list[dict] = []

    if period == Period.DAY:
        # Today's briefing (autonomous morning output — long-to-short
        # horizon summary + DM theme/challenges). Pulled first so the
        # ``<BRIEFING_JOURNAL>`` block renders above the daily entries.
        queries.append({"type": "briefing", "date_start": reference_date.isoformat(), "date_end": reference_date.isoformat()})
        # Today, yesterday, and the day before — three dailies give
        # the agent enough continuity for the start-of-day briefing
        # without pulling the whole month. Day-before is fetched for
        # context only (not in expected_slots) — its absence is not
        # surfaced as a missing-slot signal.
        queries.append({"type": "daily", "date_start": reference_date.isoformat(), "date_end": reference_date.isoformat()})
        yesterday = _shift_day(reference_date, -1)
        queries.append({"type": "daily", "date_start": yesterday.isoformat(), "date_end": yesterday.isoformat()})
        day_before = _shift_day(reference_date, -2)
        queries.append({"type": "daily", "date_start": day_before.isoformat(), "date_end": day_before.isoformat()})
        mstart, mend = _month_containing(reference_date)
        queries.append({"type": "monthly", "date_start": mstart.isoformat(), "date_end": mend.isoformat()})
        ystart, yend = _year_containing(reference_date)
        queries.append({"type": "yearly", "date_start": ystart.isoformat(), "date_end": yend.isoformat()})
    elif period == Period.WEEK:
        # 7 dailies of the window, plus the covering monthly + yearly
        # for long-horizon context. Weeklies are not part of the
        # current workflow (the daily + monthly journals are the
        # load-bearing planning primitives) so we don't fetch them.
        queries.append({"type": "daily", "date_start": start.isoformat(), "date_end": end.isoformat()})
        mstart, mend = _month_containing(reference_date)
        queries.append({"type": "monthly", "date_start": mstart.isoformat(), "date_end": mend.isoformat()})
        ystart, yend = _year_containing(reference_date)
        queries.append({"type": "yearly", "date_start": ystart.isoformat(), "date_end": yend.isoformat()})
    elif period == Period.MONTH:
        # Closing + previous monthlies, plus the current yearly for
        # long-horizon context. Day-level narrative isn't surfaced in
        # the month overview — the monthly journal is the synthesis
        # point, and the user has been writing themes + focus areas
        # there during the month.
        prev_start, prev_end = _shift_month(start, -1)
        queries.append({"type": "monthly", "date_start": prev_start.isoformat(), "date_end": prev_end.isoformat()})
        queries.append({"type": "monthly", "date_start": start.isoformat(), "date_end": end.isoformat()})
        ystart, yend = _year_containing(reference_date)
        queries.append({"type": "yearly", "date_start": ystart.isoformat(), "date_end": yend.isoformat()})
    elif period == Period.YEAR:
        queries.append({"type": "monthly", "date_start": start.isoformat(), "date_end": end.isoformat()})
        prev_start, prev_end = _shift_year(start, -1)
        queries.append({"type": "yearly", "date_start": prev_start.isoformat(), "date_end": prev_end.isoformat()})
        queries.append({"type": "yearly", "date_start": start.isoformat(), "date_end": end.isoformat()})

    return queries


# ---------------------------------------------------------------------------
# Task queries per period
# ---------------------------------------------------------------------------


def _window_to_completed_at_bounds(
    start: date,
    end: date,
) -> tuple[str, str]:
    """Convert a ``(start_date, end_date)`` window into wire-side
    ``completed_at_start`` / ``completed_at_end`` ISO 8601 UTC strings.

    Bounds are ``[start_local_00:00, (end_local + 1day)_00:00)`` in the
    user's local timezone, then serialised as UTC ISO 8601 with the
    trailing ``Z``. Using local-TZ day boundaries (not raw UTC) means a
    user in PST (UTC-8) reviewing "what did I complete today" sees
    tasks completed during their *local* day, even when the completion
    timestamp happens to land in the next UTC day.

    The end is exclusive, matching the RFC 4791 half-open convention
    used by the backend (``--completed-at-end`` rejects a task whose
    ``completed_at`` equals the bound).
    """
    from .dates import resolve_timezone

    tz = resolve_timezone()
    start_local = datetime(start.year, start.month, start.day, 0, 0, 0, tzinfo=tz)
    end_exclusive_local = datetime(
        end.year, end.month, end.day, 0, 0, 0, tzinfo=tz
    ) + timedelta(days=1)
    start_utc = start_local.astimezone(timezone.utc)
    end_utc = end_exclusive_local.astimezone(timezone.utc)
    return (
        start_utc.isoformat().replace("+00:00", "Z"),
        end_utc.isoformat().replace("+00:00", "Z"),
    )


def _local_day_bounds_to_utc(
    start: date,
    end: date,
) -> tuple[str, str]:
    """Convert local-calendar-day bounds into wire-side UTC ISO 8601.

    ``start`` maps to start-of-day in the user's local timezone;
    ``end`` maps to end-of-day (23:59:59.999999) in the local timezone.
    Both are serialised as UTC ISO 8601 with the trailing ``Z``.

    This matters for forward-looking filters like ``scheduled_start``:
    the server compares against the UTC instant, so a date-only bound sent
    raw is interpreted as UTC 00:00. In a timezone east of UTC (e.g.
    ACDT, UTC+10:30) that silently drops anything scheduled in the local
    morning before 10:30, because those instants fall on the previous UTC
    day. Anchoring the bounds to the local day keeps the whole local day
    in range, matching the CLI's ``tasks list`` convention.
    """
    from .dates import resolve_timezone

    tz = resolve_timezone()
    start_local = datetime(start.year, start.month, start.day, 0, 0, 0, tzinfo=tz)
    end_local = datetime(end.year, end.month, end.day, 23, 59, 59, 999_999, tzinfo=tz)
    start_utc = start_local.astimezone(timezone.utc)
    end_utc = end_local.astimezone(timezone.utc)
    return (
        start_utc.isoformat().replace("+00:00", "Z"),
        end_utc.isoformat().replace("+00:00", "Z"),
    )


def overview_task_queries(
    period: str,
    window: tuple[date, date],
    today: date,
    direction: str,
) -> list[dict]:
    """Return the task queries needed for ``status_overview``.

    Pure function — easy to test. The caller passes the result list to
    parallel HTTP calls and stitches results together.

    Every non-future window adds a ``completed-in-period`` query so the
    ``<COMPLETED_IN_PERIOD>`` block in the markdown has data to render.
    The query filters on ``completed_at`` (server-set when status
    transitions to ``completed``), and is skipped when the window lies
    entirely in the future — nothing can have been completed there yet.

    The year horizon returns only the completed-in-period query: the
    regular task list is omitted at year horizon (too noisy), but
    "what got done this year" is the most valuable year-level task
    summary, so it's surfaced even when the rest is not.

    The day horizon returns FOUR task queries — one per rendered bucket:
    past deadlines (deadline before today), upcoming deadlines (today
    .. today+14), upcoming appointments (scheduled today .. today+14)
    and assigned (assigned today or earlier). Each bucket is fetched
    with its own query so a flat, globally-capped task list cannot hide
    one of them.
    """
    start, end = window
    queries: list[dict] = []

    if period == Period.YEAR:
        # Year horizon: skip the overdue / due-this-month / assigned
        # scans (too noisy for 12 months of data). The completed-in-period
        # query alone is enough — the user wants to see what got done.
        completed_start, completed_end = _window_to_completed_at_bounds(start, end)
        queries.append({
            "status": "completed",
            "completed_at_start": completed_start,
            "completed_at_end": completed_end,
        })
        return queries

    is_future = direction == Direction.PLAN and start > today
    include_completed = direction == Direction.REVIEW

    if not is_future:
        # Overdue: deadline strictly before today (or window start if past).
        # No lower bound — omit ``hard_deadline_start`` so the API treats
        # the request as "any deadline up to <end>". A literal sentinel
        # like ``"0000-01-01"`` is out of range for both ``datetime.date``
        # and ``datetime.datetime`` and trips Pydantic's 422 validation
        # before the route handler runs.
        #
        # The day horizon emits its own "Past deadlines" bucket query
        # (same shape, see the DAY branch below) so the day report can
        # render the bucket on its own — the standalone overdue query is
        # skipped there to avoid fetching (and counting) the same set
        # twice. Week/month keep the standalone overdue query.
        if period != Period.DAY:
            queries.append({
                "include_completed": include_completed or None,
                "hard_deadline_end": _shift_day(today, -1).isoformat(),
            })
        # Completed-in-period: tasks finished during the window (any
        # direction). Uses the new ``completed_at_*`` server filter so
        # we don't have to paginate over every completed task ever.
        completed_start, completed_end = _window_to_completed_at_bounds(start, end)
        queries.append({
            "status": "completed",
            "completed_at_start": completed_start,
            "completed_at_end": completed_end,
        })

    if period == Period.DAY:
        # Day horizon: FOUR task buckets, each with its own query so the
        # report can render them independently (a single flat task list
        # capped globally loses whichever bucket overflows the cap).
        #
        # All four are anchored on the real ``today`` (not the review
        # window) so an agent reviewing yesterday still sees what's
        # overdue and what's coming up. The datetime-field buckets use
        # UTC wire bounds (local-day anchored) so a local morning isn't
        # dropped by a UTC date-only bound.
        #
        # 1. Past deadlines — hard_deadline strictly before today. No
        #    lower bound (omit ``hard_deadline_start`` — see the note on
        #    the overdue query above). ``include_completed`` is carried
        #    over from the review-direction guard.
        queries.append({
            "include_completed": include_completed or None,
            "hard_deadline_end": _shift_day(today, -1).isoformat(),
        })
        # 2. Upcoming deadlines — hard_deadline today .. today+14.
        deadline_start, deadline_end = _local_day_bounds_to_utc(
            today, _shift_day(today, UPCOMING_HORIZON_DAYS)
        )
        queries.append({
            "hard_deadline_start": deadline_start,
            "hard_deadline_end": deadline_end,
        })
        # 3. Upcoming appointments — scheduled_start today .. today+14.
        appt_start, appt_end = _local_day_bounds_to_utc(
            today, _shift_day(today, UPCOMING_HORIZON_DAYS)
        )
        queries.append({
            "scheduled_start_start": appt_start,
            "scheduled_start_end": appt_end,
        })
        # 4. Assigned — assigned_date on or before the window end.
        queries.append({
            "assigned_date_end": end.isoformat(),
        })
    elif period == Period.WEEK:
        mstart, mend = _month_containing(today)
        if not is_future:
            queries.append({
                "include_completed": include_completed or None,
                "hard_deadline_start": mstart.isoformat(),
                "hard_deadline_end": mend.isoformat(),
            })
        queries.append({
            "include_completed": include_completed or None,
            "assigned_date_start": start.isoformat(),
            "assigned_date_end": end.isoformat(),
        })
        # Appointments within the week window (UTC wire bounds).
        appt_start, appt_end = _local_day_bounds_to_utc(start, end)
        queries.append({
            "scheduled_start_start": appt_start,
            "scheduled_start_end": appt_end,
        })
    elif period == Period.MONTH:
        mstart, mend = _month_containing(today)
        nmstart, nmend = _shift_month(mstart, 1)
        if not is_future:
            queries.append({
                "include_completed": include_completed or None,
                "hard_deadline_start": mstart.isoformat(),
                "hard_deadline_end": nmend.isoformat(),
            })
        queries.append({
            "include_completed": include_completed or None,
            "assigned_date_start": start.isoformat(),
            "assigned_date_end": end.isoformat(),
        })
        # Appointments within the month window (UTC wire bounds).
        appt_start, appt_end = _local_day_bounds_to_utc(start, end)
        queries.append({
            "scheduled_start_start": appt_start,
            "scheduled_start_end": appt_end,
        })

    return queries


# ---------------------------------------------------------------------------
# Expected slots
# ---------------------------------------------------------------------------


def _months_in_year(year: int) -> Iterable[tuple[date, date]]:
    """Yield ``(first, last)`` for each calendar month of ``year``."""
    for month in range(1, 13):
        first = date(year, month, 1)
        if month == 12:
            last = date(year, 12, 31)
        else:
            last = date(year, month + 1, 1) - timedelta(days=1)
        yield (first, last)


def expected_slots(
    period: str,
    window: tuple[date, date],
    reference_date: date,
) -> list[Slot]:
    """Return the periodic entries the overview expects to find.

    Pure function. Pair with ``missing_slots(slots, journals)`` in the
    overview module to compute which slots are absent from the response.

    Slot coverage by period (matching what the report should call out
    when missing):

    - ``day``: today's briefing + today + previous-day dailies, plus
      the current monthly and yearly. The day-before daily is fetched
      for context but is not surfaced as a missing slot — its absence
      is just data.
    - ``week``: one daily slot per day of the window (Mon–Sun), plus
      the current monthly and yearly. Weeklies are not part of the
      current workflow.
    - ``month``: the previous and current monthly, plus the current
      yearly. Day-level narrative is captured in the monthly journal;
      daily fetches are out of scope at month horizon.
    - ``year``: one monthly slot per calendar month of the year, the
      previous and current yearly.
    """
    start, end = window
    slots: list[Slot] = []

    if period == Period.DAY:
        slots.append(Slot(
            "briefing", reference_date, reference_date,
            f"Briefing for {reference_date.isoformat()}",
        ))
        slots.append(Slot(
            "daily", reference_date, reference_date,
            f"Daily for {reference_date.isoformat()}",
        ))
        previous_day = reference_date - timedelta(days=1)
        slots.append(Slot(
            "daily", previous_day, previous_day,
            f"Daily for {previous_day.isoformat()}",
        ))
        mstart, mend = _month_containing(reference_date)
        slots.append(Slot(
            "monthly", mstart, mend,
            f"Monthly for {mstart.strftime('%B %Y')}",
        ))
        ystart, yend = _year_containing(reference_date)
        slots.append(Slot(
            "yearly", ystart, yend,
            f"Yearly for {ystart.year}",
        ))

    elif period == Period.WEEK:
        # 7 daily slots, one per day in the window, plus the covering
        # monthly + yearly for long-horizon context.
        d = start
        while d <= end:
            slots.append(Slot("daily", d, d, f"Daily for {d.isoformat()}"))
            d += timedelta(days=1)
        mstart, mend = _month_containing(reference_date)
        slots.append(Slot(
            "monthly", mstart, mend,
            f"Monthly for {mstart.strftime('%B %Y')}",
        ))
        ystart, yend = _year_containing(reference_date)
        slots.append(Slot(
            "yearly", ystart, yend,
            f"Yearly for {ystart.year}",
        ))

    elif period == Period.MONTH:
        prev_start, prev_end = _shift_month(start, -1)
        slots.append(Slot(
            "monthly", prev_start, prev_end,
            f"Monthly for {prev_start.strftime('%B %Y')}",
        ))
        slots.append(Slot(
            "monthly", start, end,
            f"Monthly for {start.strftime('%B %Y')}",
        ))
        ystart, yend = _year_containing(reference_date)
        slots.append(Slot(
            "yearly", ystart, yend,
            f"Yearly for {ystart.year}",
        ))

    elif period == Period.YEAR:
        for mstart, mend in _months_in_year(start.year):
            slots.append(Slot(
                "monthly", mstart, mend,
                f"Monthly for {mstart.strftime('%B %Y')}",
            ))
        prev_ystart, prev_yend = _shift_year(start, -1)
        slots.append(Slot(
            "yearly", prev_ystart, prev_yend,
            f"Yearly for {prev_ystart.year}",
        ))
        slots.append(Slot(
            "yearly", start, end,
            f"Yearly for {start.year}",
        ))

    return slots