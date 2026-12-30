"""Date, time, and timezone utilities for the genesis productivity API.

The backend stores datetimes as UTC ISO 8601 strings. The CLI front-end
treats naive user input as the user's local timezone (or the override in
the ``GENESIS_TIMEZONE`` env var) and converts to UTC before sending.
Output formatting converts the server's UTC back to the local timezone
and labels the result with the timezone abbreviation so the user/agent
never sees an ambiguous timestamp.

Three time fields are distinguished by precision:

- ``assigned_date``: floating ``YYYY-MM-DD``. No timezone. Calendar date.
- ``hard_deadline``: UTC datetime. Accepts date-only as end-of-day in local TZ.
- ``scheduled_start``: UTC datetime. Accepts date-only as start-of-day in local TZ.
"""

from __future__ import annotations

import os
import re
import warnings
from datetime import date as _date
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..utils.dates import (
    format_for_display as _format_for_display,
    resolve_local_timezone,
    tz_display_name as _tz_display_name,
)

# ---------------------------------------------------------------------------
# Timezone resolution
# ---------------------------------------------------------------------------


def resolve_timezone() -> ZoneInfo:
    """Return the timezone to use for naive input.

    Order of precedence:

    1. ``GENESIS_TIMEZONE`` env var if set and a valid IANA name.
    2. The shared resolver in :mod:`my_extensions.utils.dates`: the ``TZ``
       env var, then the host's system timezone (resolved to a real IANA
       zone so DST rules apply), then UTC.

    The result is always a :class:`ZoneInfo`, never a fixed-offset snapshot:
    a fixed offset has no DST rules, so day-boundary maths around a
    transition would attribute events to the wrong local day.

    Nothing is cached: the resolution is cheap, and a cached zone would
    freeze the process's view of the timezone across a DST transition.
    """
    tz_name = os.environ.get("GENESIS_TIMEZONE")
    if tz_name:
        try:
            return ZoneInfo(tz_name)
        except ZoneInfoNotFoundError:
            warnings.warn(
                f"GENESIS_TIMEZONE={tz_name!r} is not a valid IANA timezone; "
                "falling back to the system timezone.",
                RuntimeWarning,
                stacklevel=2,
            )
    return resolve_local_timezone()


def reset_timezone_cache() -> None:
    """No-op kept for backwards compatibility.

    The timezone resolution is no longer cached (the resolution is cheap and
    a cached zone would freeze the DST offset for the process lifetime), so
    there is nothing to clear.  Existing callers — including the CLI and the
    test suite — can keep calling this.
    """
    return None


def tz_display_name(dt: datetime) -> str:
    """Return a short display name for the datetime's timezone (e.g. ``PST``)."""
    return _tz_display_name(dt)


# ---------------------------------------------------------------------------
# Input parsing (user-facing → UTC)
# ---------------------------------------------------------------------------

_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_user_datetime(
    s: str,
    *,
    end_of_day: bool = True,
) -> datetime:
    """Parse a user-provided datetime string into a UTC ``datetime``.

    Accepted forms:

    - ``YYYY-MM-DD`` (date only) — treated as end-of-day (or start-of-day if
      ``end_of_day=False``) in the resolved local timezone.
    - ``YYYY-MM-DDTHH:MM:SS`` (naive ISO) — assumed to be in the local timezone.
    - ``YYYY-MM-DDTHH:MM:SS+HH:MM`` or ``...Z`` (TZ-aware) — used as-is.

    Raises ``ValueError`` on unparseable input.
    """
    if not isinstance(s, str) or not s:
        raise ValueError(f"Cannot parse datetime: {s!r}")

    if _DATE_ONLY.match(s):
        try:
            d = _date.fromisoformat(s)
        except ValueError as e:
            raise ValueError(f"Invalid date: {s!r}") from e
        tz = resolve_timezone()
        if end_of_day:
            dt = datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=tz)
        else:
            dt = datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=tz)
        return dt.astimezone(timezone.utc)

    # Try ISO 8601 (fromisoformat handles both naive and aware in 3.11+).
    try:
        dt = datetime.fromisoformat(s)
    except ValueError as e:
        raise ValueError(
            f"Cannot parse datetime {s!r}. Expected YYYY-MM-DD or ISO 8601."
        ) from e

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=resolve_timezone())

    return dt.astimezone(timezone.utc)


def parse_assigned_date(s: str) -> _date:
    """Parse a floating ``YYYY-MM-DD`` date. No timezone conversion."""
    try:
        return _date.fromisoformat(s)
    except ValueError as e:
        raise ValueError(f"Invalid date {s!r}: expected YYYY-MM-DD") from e


def parse_project_date(s: str) -> _date:
    """Parse a project-level floating date (``start_date`` / ``deadline``)."""
    return parse_assigned_date(s)


# ---------------------------------------------------------------------------
# Output formatting (UTC → user-facing)
# ---------------------------------------------------------------------------


def format_for_display(dt: datetime, tz: ZoneInfo | None = None) -> str:
    """Format a UTC datetime for display in the local timezone with TZ label.

    Example output: ``2026-01-15 17:00 PST``.
    """
    if tz is None:
        tz = resolve_timezone()
    return _format_for_display(dt, tz)


def format_date_for_display(d: _date) -> str:
    """Format a date for display (no TZ, calendar date)."""
    return d.isoformat()


def format_assigned_date(d: _date | None) -> str:
    """Format an assigned_date for display. None → empty string."""
    return d.isoformat() if d is not None else ""


# ---------------------------------------------------------------------------
# Journal date normalization
# ---------------------------------------------------------------------------


def normalize_journal_date(entry_type: str, reference_date: str) -> str:
    """Normalize a journal ``reference_date`` based on ``entry_type``.

    - ``daily``, ``briefing``, ``misc``, ``project``, ``task`` → as-is.
    - ``weekly`` → Monday of that ISO week.
    - ``monthly`` → 1st of the month.
    - ``yearly`` → January 1.

    A ``task`` entry is normalised as-is, exactly like ``misc`` and
    ``project``: a task journal is a record attached to a task, not a
    periodic container, so it has no period anchor. Snapping it to a
    Monday / the 1st / Jan 1 would invent a period the entry does not
    have and would make ``--date`` mean something different per type.
    (The server treats ``task`` as non-periodic too, so it stores no
    anchor for it; the CLI never sends ``reference_date`` at all.)

    Periodic types reject duplicates at the normalized date — the create
    command checks for an existing journal of the same type at the
    normalized date and errors out so the agent can switch to update mode.
    """
    d = _date.fromisoformat(reference_date)

    if entry_type in ("daily", "briefing", "misc", "project", "task"):
        return d.isoformat()
    if entry_type == "weekly":
        # ISO weekday: Monday = 1, Sunday = 7.
        monday = d - timedelta(days=d.isoweekday() - 1)
        return monday.isoformat()
    if entry_type == "monthly":
        return d.replace(day=1).isoformat()
    if entry_type == "yearly":
        return d.replace(month=1, day=1).isoformat()
    raise ValueError(f"Unknown entry_type: {entry_type!r}")


# ---------------------------------------------------------------------------
# Period label rendering
# ---------------------------------------------------------------------------
#
# After ADR-017, the backend stores a journal's ``reference_date`` (the
# period anchor) separately from the user-typed ``date`` (creation day).
# When rendering, the agent and user want to see the *period*, not the
# creation day. ``format_period_label`` renders the human-friendly range
# for the entry's type + reference_date pair. Falls back to the bare
# date for daily/project/task/misc types and for entries that pre-date
# the reference_date field.


_MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def format_period_label(
    entry_type: str,
    reference_date: _date | None,
    fallback_date: _date | None = None,
) -> str:
    """Render a journal's period as a human-friendly string.

    | Type      | Label                                    |
    |-----------|------------------------------------------|
    | ``weekly`` | ``Week of Jan 12 – Jan 18, 2026``         |
    | ``monthly``| ``January 2026``                          |
    | ``yearly`` | ``2026``                                 |
    | ``task``  | ``reference_date.isoformat()`` or         |
    |            | ``fallback_date.isoformat()`` (bare date) |
    | other      | ``reference_date.isoformat()`` or         |
    |            | ``fallback_date.isoformat()``            |

    The function is pure and accepts ``None`` for either date so the
    caller can pass the field as it came back from the server.
    """
    if reference_date is None:
        return fallback_date.isoformat() if fallback_date else ""
    if entry_type == "weekly":
        sunday = reference_date + timedelta(days=6)
        if reference_date.year == sunday.year:
            if reference_date.month == sunday.month:
                return (
                    f"Week of {reference_date.strftime('%b %-d')} – "
                    f"{sunday.strftime('%b %-d, %Y')}"
                )
            return (
                f"Week of {reference_date.strftime('%b %-d')} – "
                f"{sunday.strftime('%b %-d, %Y')}"
            )
        return (
            f"Week of {reference_date.strftime('%b %-d, %Y')} – "
            f"{sunday.strftime('%b %-d, %Y')}"
        )
    if entry_type == "monthly":
        return f"{_MONTH_NAMES[reference_date.month - 1]} {reference_date.year}"
    if entry_type == "yearly":
        return str(reference_date.year)
    return reference_date.isoformat()


# ---------------------------------------------------------------------------
# Date windows for status_overview
# ---------------------------------------------------------------------------


def _add_months(d: _date, months: int) -> _date:
    """Add (possibly negative) months to a date, clamping to month-end if needed."""
    month_index = d.month - 1 + months
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    # First of the target month.
    first = _date(year, month, 1)
    # Last day of target month.
    if month == 12:
        next_first = _date(year + 1, 1, 1)
    else:
        next_first = _date(year, month + 1, 1)
    last = next_first - timedelta(days=1)
    return _date(year, month, min(d.day, last.day))


def _add_weeks(d: _date, weeks: int) -> _date:
    return d + timedelta(weeks=weeks)


Period = Literal["day", "week", "month", "year"]


def date_window(
    period: Period,
    offset: int,
    reference_date: str | None,
    today: str,
) -> dict[str, str]:
    """Compute a date window for ``status_overview``.

    Args:
        period: Window size.
        offset: Position relative to current period (0 = current,
            -1 = previous, +1 = next). Ignored if ``reference_date`` is set.
        reference_date: Anchor date (``YYYY-MM-DD``). Mutually exclusive
            with non-zero ``offset``.
        today: Current date in ``YYYY-MM-DD``. Used for direction detection.

    Returns:
        ``{"start", "end", "label", "direction"}`` where ``direction`` is
        ``"review"`` if the window is entirely in the past, ``"plan"``
        if it contains today or lies in the future.
    """
    today_date = _date.fromisoformat(today)

    if reference_date is not None:
        ref = _date.fromisoformat(reference_date)
        if period == "day":
            anchor = ref
        elif period == "week":
            anchor = ref - timedelta(days=ref.isoweekday() - 1)
        elif period == "month":
            anchor = ref.replace(day=1)
        elif period == "year":
            anchor = ref.replace(month=1, day=1)
        else:
            raise ValueError(f"Unknown period: {period!r}")
    else:
        if period == "day":
            anchor = today_date + timedelta(days=offset)
        elif period == "week":
            this_monday = today_date - timedelta(days=today_date.isoweekday() - 1)
            anchor = _add_weeks(this_monday, offset)
        elif period == "month":
            this_first = today_date.replace(day=1)
            anchor = _add_months(this_first, offset)
        elif period == "year":
            anchor = _date(today_date.year + offset, 1, 1)
        else:
            raise ValueError(f"Unknown period: {period!r}")

    if period == "day":
        start = end = anchor
    elif period == "week":
        start = anchor
        end = start + timedelta(days=6)
    elif period == "month":
        start = anchor
        end = _add_months(start, 1) - timedelta(days=1)
    elif period == "year":
        start = anchor
        end = _date(anchor.year, 12, 31)
    else:
        raise ValueError(f"Unknown period: {period!r}")

    if end < today_date:
        direction = "review"
    elif start > today_date:
        direction = "plan"
    else:
        direction = "plan"  # Window contains today → plan mode.

    label = f"{period.capitalize()} of {start.isoformat()}"
    if period != "day":
        label = f"{label} → {end.isoformat()}"

    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "label": label,
        "direction": direction,
    }


def stats_period_window(
    period: str,
    today: Optional[str] = None,
    tz: Optional[ZoneInfo] = None,
) -> dict[str, str]:
    """Compute the local-date window a named stats period covers.

    Mirrors the server's ``genesis.stats`` period definitions (the
    server's windows are partial and current-anchored; they do not
    run through the end of the week or month): the CLI reproduces
    those bounds locally so an agent can compute the matching
    ``--since`` / ``--until`` for ``genesis xp list`` without UTC
    arithmetic.

    - ``this-week``     Monday of the current week  -> today
    - ``this-month``    1st of the current month   -> today
    - ``last-30-days``  29 days ago               -> today
    - ``all-time``      (none)                   -> today

    Returns ``{start, last, until, label}``:

    - ``start``  — the first covered day (``None`` for ``all-time``).
    - ``last``   — the last covered day (the day to pass to
      ``xp list --until``; that flag applies end-of-day itself).
    - ``until``  — the exclusive upper bound for API wire calls
      (``last + 1``; pair with
      :func:`date_range_to_wire`'s start-of-day conversion).
    - ``label``  — a human form of the covered days.

    Raises :class:`ValueError` for an unknown period.
    """
    from my_extensions.genesis.models import StatisticsPeriod

    StatisticsPeriod(period)
    if today is None:
        today = format_local_date(tz=tz)
    today_date = _date.fromisoformat(today)

    if period == StatisticsPeriod.THIS_WEEK.value:
        start = today_date - timedelta(days=today_date.isoweekday() - 1)
        label = f"{start.isoformat()} → {today_date.isoformat()}"
    elif period == StatisticsPeriod.THIS_MONTH.value:
        start = today_date.replace(day=1)
        label = f"{start.isoformat()} → {today_date.isoformat()}"
    elif period == StatisticsPeriod.LAST_30_DAYS.value:
        start = today_date - timedelta(days=29)
        label = f"{start.isoformat()} → {today_date.isoformat()}"
    else:  # ALL_TIME
        start = None
        label = f"all-time → {today_date.isoformat()}"

    until = (today_date + timedelta(days=1)).isoformat()
    return {
        "start": start.isoformat() if start is not None else None,
        "last": today_date.isoformat(),
        "until": until,
        "label": label,
    }


def date_range_to_wire(
    start: Optional[str],
    until: str,
    until_start_of_day: bool = False,
    tz: Optional[ZoneInfo] = None,
) -> tuple[Optional[str], str]:
    """Convert date-only local bounds to a UTC ISO wire pair.

    ``start`` becomes start-of-day in the local TZ (inclusive). For
    ``until``: when ``until_start_of_day`` is False (the default),
    the date becomes end-of-day (23:59:59.999999) — the caller
    passes a date that is the last day to cover, the same contract
    as ``xp list --until``. When True, the date becomes start-of-day
    — for an exclusive upper bound (the ``until`` marker from
    :func:`stats_period_window``).

    Both values are returned as UTC ISO 8601 with a ``Z`` suffix,
    the wire-format convention the rest of the CLI uses. ``start``
    may be ``None`` (unbounded lower bound, e.g. ``all-time``); it
    then passes through unchanged.

    Used by ``genesis stats``'s XP section, which calls the API
    client directly (no CLI-layer datetime conversion) and must
    therefore do the local→UTC conversion itself.
    """
    if tz is None:
        tz = resolve_timezone()

    start_wire: Optional[str] = None
    if start is not None:
        start_dt = datetime.fromisoformat(start).replace(
            hour=0, minute=0, second=0, microsecond=0, tzinfo=tz,
        )
        start_wire = start_dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if until_start_of_day:
        until_dt = datetime.fromisoformat(until).replace(
            hour=0, minute=0, second=0, microsecond=0, tzinfo=tz,
        )
    else:
        until_dt = datetime.fromisoformat(until).replace(
            hour=23, minute=59, second=59, microsecond=999_999, tzinfo=tz,
        )
    until_wire = until_dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return start_wire, until_wire


def detect_system_timezone() -> str:
    """Return the IANA name of the system timezone, or ``UTC`` as fallback.

    Mirrors the old TS helper used to pick a default timezone when none was
    configured. Currently a thin wrapper over :func:`resolve_timezone`.
    """
    tz = resolve_timezone()
    return str(tz)


def format_local_date(dt: datetime | _date | None = None, tz: ZoneInfo | None = None) -> str:
    """Return ``YYYY-MM-DD`` for ``dt`` (default: now) in the local timezone.

    Date-only values have no timezone and are returned unchanged.
    """
    if isinstance(dt, _date) and not isinstance(dt, datetime):
        return dt.isoformat()
    if tz is None:
        tz = resolve_timezone()
    if dt is None:
        dt = datetime.now(tz)
    elif dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(tz).strftime("%Y-%m-%d")
