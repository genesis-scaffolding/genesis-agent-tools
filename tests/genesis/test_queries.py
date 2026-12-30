"""Tests for my_extensions.genesis.queries."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from my_extensions.genesis.queries import (
    Direction,
    Period,
    Slot,
    _months_in_year,
    _window_to_completed_at_bounds,
    expected_slots,
    overview_journal_queries,
    overview_task_queries,
)


# ---------------------------------------------------------------------------
# overview_journal_queries
# ---------------------------------------------------------------------------


def test_day_journal_queries_include_three_dailies_and_horizons():
    # 2026-01-15 is Thursday.
    ref = date(2026, 1, 15)
    qs = overview_journal_queries(Period.DAY, (ref, ref), ref)
    # Today's briefing (autonomous morning output) + three dailies
    # (today, yesterday, day-before) for continuity, plus monthly +
    # yearly. No weekly — it's not part of the current workflow.
    assert len(qs) == 6
    assert qs[0]["type"] == "briefing"
    assert qs[0]["date_start"] == "2026-01-15"
    assert qs[1]["type"] == "daily"
    assert qs[1]["date_start"] == "2026-01-15"
    assert qs[2]["type"] == "daily"
    assert qs[2]["date_start"] == "2026-01-14"
    assert qs[3]["type"] == "daily"
    assert qs[3]["date_start"] == "2026-01-13"
    assert qs[4]["type"] == "monthly"
    assert qs[4]["date_start"] == "2026-01-01"
    assert qs[5]["type"] == "yearly"
    assert qs[5]["date_start"] == "2026-01-01"


def test_day_journal_queries_pull_todays_briefing_first():
    """Day period always pulls today's briefing first so it renders
    above the daily entries in the markdown output."""
    ref = date(2026, 1, 15)
    qs = overview_journal_queries(Period.DAY, (ref, ref), ref)
    # Briefing is the very first query — its content (## Briefing +
    ## DM Objectives) precedes the daily entries when rendered.
    assert qs[0]["type"] == "briefing"
    assert qs[0]["date_start"] == ref.isoformat()
    assert qs[0]["date_end"] == ref.isoformat()


def test_week_journal_queries_include_dailies_and_horizons():
    # Window is Mon..Sun of the week containing 2026-01-15.
    start = date(2026, 1, 12)
    end = date(2026, 1, 18)
    qs = overview_journal_queries(Period.WEEK, (start, end), date(2026, 1, 15))
    # 7 dailies + monthly + yearly. No weeklies.
    assert len(qs) == 3
    assert qs[0]["type"] == "daily"
    assert qs[0]["date_start"] == "2026-01-12"
    assert qs[0]["date_end"] == "2026-01-18"
    assert qs[1]["type"] == "monthly"
    assert qs[1]["date_start"] == "2026-01-01"
    assert qs[2]["type"] == "yearly"
    assert qs[2]["date_start"] == "2026-01-01"


def test_month_journal_queries():
    start = date(2026, 1, 1)
    end = date(2026, 1, 31)
    qs = overview_journal_queries(Period.MONTH, (start, end), date(2026, 1, 15))
    # Prev monthly + current monthly + current yearly. No weeklies,
    # no daily fetches at month horizon.
    assert len(qs) == 3
    assert qs[0]["type"] == "monthly"
    assert qs[0]["date_start"] == "2025-12-01"  # Prev month
    assert qs[1]["type"] == "monthly"
    assert qs[1]["date_start"] == "2026-01-01"  # Current month
    assert qs[2]["type"] == "yearly"


def test_year_journal_queries():
    start = date(2026, 1, 1)
    end = date(2026, 12, 31)
    qs = overview_journal_queries(Period.YEAR, (start, end), date(2026, 6, 15))
    # monthlies for the year, prev yearly, current yearly.
    assert len(qs) == 3
    assert qs[0]["type"] == "monthly"
    assert qs[1]["type"] == "yearly"
    assert qs[1]["date_start"] == "2025-01-01"
    assert qs[2]["type"] == "yearly"
    assert qs[2]["date_start"] == "2026-01-01"


# ---------------------------------------------------------------------------
# overview_task_queries
# ---------------------------------------------------------------------------


def test_year_task_queries_empty():
    qs = overview_task_queries(
        Period.YEAR, (date(2026, 1, 1), date(2026, 12, 31)), date(2026, 6, 15), Direction.PLAN
    )
    # Year horizon: the regular task list is omitted, but the
    # completed-in-period query is still emitted so the agent can see
    # what got done in the year.
    assert len(qs) == 1
    assert qs[0]["status"] == "completed"
    assert "completed_at_start" in qs[0]
    assert "completed_at_end" in qs[0]


def test_day_plan_queries(monkeypatch):
    _pin_utc(monkeypatch)
    today = date(2026, 1, 15)
    qs = overview_task_queries(
        Period.DAY, (today, today), today, Direction.PLAN
    )
    # Completed-in-period + the FOUR day buckets (past deadlines,
    # upcoming deadlines, upcoming appointments, assigned).
    assert len(qs) == 5
    # Completed in window (first query).
    assert qs[0]["status"] == "completed"
    assert "completed_at_start" in qs[0]
    assert "completed_at_end" in qs[0]
    # Past deadlines: deadline strictly before today, no lower bound.
    assert qs[1]["hard_deadline_end"] == "2026-01-14"
    assert "hard_deadline_start" not in qs[1]
    # Upcoming deadlines: today .. today+14, in UTC wire format
    # (local-day anchored; UTC-pinned so identity here).
    assert qs[2]["hard_deadline_start"] == "2026-01-15T00:00:00Z"
    assert qs[2]["hard_deadline_end"] == "2026-01-29T23:59:59.999999Z"
    # Upcoming appointments: today .. today+14, same wire format.
    assert qs[3]["scheduled_start_start"] == "2026-01-15T00:00:00Z"
    assert qs[3]["scheduled_start_end"] == "2026-01-29T23:59:59.999999Z"
    # Assigned on or before the window end.
    assert qs[4]["assigned_date_end"] == "2026-01-15"


def test_day_queries_have_no_standalone_overdue_query(monkeypatch):
    """The day horizon renders "Past deadlines" as its own bucket, so
    the standalone overdue query (week/month) is not emitted — one
    query per bucket, no duplicates."""
    _pin_utc(monkeypatch)
    today = date(2026, 1, 15)
    for direction in (Direction.PLAN, Direction.REVIEW):
        qs = overview_task_queries(
            Period.DAY, (today, today), today, direction
        )
        overdue_shaped = [
            q for q in qs
            if "hard_deadline_end" in q and "hard_deadline_start" not in q
        ]
        assert len(overdue_shaped) == 1, (
            "Expected exactly one 'deadline before today' query on the day "
            f"horizon, got {len(overdue_shaped)}"
        )


def test_day_queries_drop_the_due_this_month_scan(monkeypatch):
    """The old "due this month" scan is gone — the upcoming-deadline
    bucket covers today..today+14 only."""
    _pin_utc(monkeypatch)
    today = date(2026, 1, 15)
    qs = overview_task_queries(
        Period.DAY, (today, today), today, Direction.PLAN
    )
    month_scans = [
        q for q in qs
        if "hard_deadline_start" in q and q["hard_deadline_start"].endswith("2026-01-01")
    ]
    assert month_scans == []


def test_day_future_window_keeps_today_anchored_buckets(monkeypatch):
    """Plan mode with a future window: the completed query is skipped
    (nothing can have been completed in the future), but the four
    buckets stay anchored on *today* — they describe the user's current
    state, not the future window."""
    _pin_utc(monkeypatch)
    today = date(2026, 1, 15)
    future = date(2026, 1, 20)
    qs = overview_task_queries(
        Period.DAY, (future, future), today, Direction.PLAN
    )
    assert len(qs) == 4
    assert not any(q.get("status") == "completed" for q in qs)
    # Past deadlines — anchored on today, not the future window.
    assert qs[0]["hard_deadline_end"] == "2026-01-14"
    # Upcoming deadlines / appointments — today .. today+14.
    assert qs[1]["hard_deadline_start"] == "2026-01-15T00:00:00Z"
    assert qs[1]["hard_deadline_end"] == "2026-01-29T23:59:59.999999Z"
    assert qs[2]["scheduled_start_start"] == "2026-01-15T00:00:00Z"
    assert qs[2]["scheduled_start_end"] == "2026-01-29T23:59:59.999999Z"
    # Assigned on or before the window end.
    assert qs[3]["assigned_date_end"] == "2026-01-20"


def test_week_plan_queries_include_appointments_in_window(monkeypatch):
    _pin_utc(monkeypatch)
    today = date(2026, 1, 15)
    start = date(2026, 1, 12)
    end = date(2026, 1, 18)
    qs = overview_task_queries(Period.WEEK, (start, end), today, Direction.PLAN)
    appts = [q for q in qs if "scheduled_start_start" in q]
    assert len(appts) == 1
    assert appts[0]["scheduled_start_start"] == "2026-01-12T00:00:00Z"
    assert appts[0]["scheduled_start_end"] == "2026-01-18T23:59:59.999999Z"


def test_day_appointments_bounds_are_local_tz_anchored(monkeypatch):
    """Regression: in a timezone east of UTC, a local morning (before the
    UTC offset hour) must NOT be dropped by a UTC date-only start bound.

    ACDT is UTC+10:30. Local 2026-01-15 00:00 is 2026-01-14T13:30:00Z,
    so the wire start bound must be *earlier* than the naive UTC date
    ``2026-01-15T00:00:00Z`` — otherwise an appointment at local 10:15
    (00:15Z, on the 15th) would be excluded.
    """
    from my_extensions.genesis.dates import reset_timezone_cache
    monkeypatch.setenv("GENESIS_TIMEZONE", "Australia/Adelaide")
    reset_timezone_cache()
    today = date(2026, 1, 15)
    qs = overview_task_queries(Period.DAY, (today, today), today, Direction.PLAN)
    appts = next(q for q in qs if "scheduled_start_start" in q)
    # Local 2026-01-15 00:00 ACDT == 2026-01-14T13:30:00Z.
    assert appts["scheduled_start_start"] == "2026-01-14T13:30:00Z"
    # Local 2026-01-29 23:59:59.999999 ACDT == 2026-01-29T13:29:59.999999Z.
    assert appts["scheduled_start_end"] == "2026-01-29T13:29:59.999999Z"
    # The start bound is strictly before the naive UTC date it would
    # otherwise be — the whole local day is in range.
    assert appts["scheduled_start_start"] < "2026-01-15T00:00:00Z"


def test_day_plan_queries_appointments_anchor_to_today_not_window(monkeypatch):
    # A past-day review (window = 2026-01-10, today = 2026-01-15) must
    # still surface the *coming* days, not the reviewed past day.
    _pin_utc(monkeypatch)
    today = date(2026, 1, 15)
    past = date(2026, 1, 10)
    qs = overview_task_queries(Period.DAY, (past, past), today, Direction.REVIEW)
    appts = [q for q in qs if "scheduled_start_start" in q]
    assert len(appts) == 1
    assert appts[0]["scheduled_start_start"] == "2026-01-15T00:00:00Z"
    assert appts[0]["scheduled_start_end"] == "2026-01-29T23:59:59.999999Z"


def test_week_review_queries_include_completed():
    today = date(2026, 1, 15)
    start = date(2026, 1, 12)
    end = date(2026, 1, 18)
    qs = overview_task_queries(Period.WEEK, (start, end), today, Direction.REVIEW)
    assert qs[0]["include_completed"] is True


def test_week_plan_queries_exclude_completed():
    today = date(2026, 1, 15)
    start = date(2026, 1, 12)
    end = date(2026, 1, 18)
    qs = overview_task_queries(Period.WEEK, (start, end), today, Direction.PLAN)
    # Plan mode includes incomplete only.
    for q in qs:
        assert q.get("include_completed") in (None, False)


def test_month_review_queries(monkeypatch):
    _pin_utc(monkeypatch)
    today = date(2026, 1, 15)
    start = date(2026, 1, 1)
    end = date(2026, 1, 31)
    qs = overview_task_queries(Period.MONTH, (start, end), today, Direction.REVIEW)
    # Overdue + completed-in-period + due this month or next + assigned within month + appointments.
    assert len(qs) == 5
    # Completed-in-period is the new (second) query
    assert qs[1]["status"] == "completed"
    assert qs[2]["hard_deadline_end"] == "2026-02-28"  # Next month end
    # Appointments within the month window (UTC wire bounds)
    assert qs[4]["scheduled_start_start"] == "2026-01-01T00:00:00Z"
    assert qs[4]["scheduled_start_end"] == "2026-01-31T23:59:59.999999Z"


def test_month_past_review_includes_completed():
    today = date(2026, 1, 15)
    # A past month window.
    start = date(2025, 12, 1)
    end = date(2025, 12, 31)
    qs = overview_task_queries(Period.MONTH, (start, end), today, Direction.REVIEW)
    assert qs[0]["include_completed"] is True


# ---------------------------------------------------------------------------
# No-year-zero regression
# ---------------------------------------------------------------------------
#
# ``"0000-01-01"`` is out of range for both ``datetime.date`` and
# ``datetime.datetime`` and trips Pydantic's 422 validation on the
# productivity router before the route handler runs. The overview must
# express "no lower bound" by *omitting* the param entirely so the
# client strips it from the wire request — never by sending a
# literal sentinel that doesn't parse as a calendar date.
def _all_task_queries():
    """Exhaustively enumerate the overview's task-query matrix."""
    today = date(2026, 1, 15)
    yield ("year", Period.YEAR, (date(2026, 1, 1), date(2026, 12, 31)), today, Direction.REVIEW)
    yield ("year", Period.YEAR, (date(2026, 1, 1), date(2026, 12, 31)), today, Direction.PLAN)
    # Past, present, future windows across the non-year periods.
    windows = {
        "day_past": (date(2025, 12, 20), date(2025, 12, 20)),
        "day_present": (date(2026, 1, 15), date(2026, 1, 15)),
        "day_future": (date(2026, 2, 5), date(2026, 2, 5)),
        "week_past": (date(2025, 12, 8), date(2025, 12, 14)),
        "week_present": (date(2026, 1, 12), date(2026, 1, 18)),
        "week_future": (date(2026, 2, 9), date(2026, 2, 15)),
        "month_past": (date(2025, 12, 1), date(2025, 12, 31)),
        "month_present": (date(2026, 1, 1), date(2026, 1, 31)),
        "month_future": (date(2026, 3, 1), date(2026, 3, 31)),
    }
    for label, (start, end) in windows.items():
        period = label.split("_", 1)[0].upper()
        for direction in (Direction.REVIEW, Direction.PLAN):
            yield (label, period, (start, end), today, direction)


def test_no_year_zero_sentinels_in_task_queries():
    """No overview-task query should ever use ``0000-01-01`` (or any
    other out-of-range year) as a sentinel — that string is rejected
    by the API with 422 Unprocessable Entity."""
    for label, period, window, today, direction in _all_task_queries():
        qs = overview_task_queries(period, window, today, direction)
        for q in qs:
            for key, value in q.items():
                if not isinstance(value, str):
                    continue
                # ISO date or datetime that doesn't parse ⇒ bug.
                if value.startswith("0000"):
                    raise AssertionError(
                        f"{label} {direction}: query key {key!r} sent year-zero "
                        f"sentinel {value!r}; the API rejects this with 422. "
                        "Omit the param instead."
                    )


def test_no_lower_bound_means_param_omitted_not_sentinel():
    """When the overview means 'no lower bound', the key must be
    absent from the query dict so the client strips it from the wire
    request — not set to a magic-string sentinel."""
    today = date(2026, 1, 15)

    # Overdue scan (review mode, present window): no hard_deadline_start.
    qs = overview_task_queries(
        Period.DAY, (today, today), today, Direction.REVIEW
    )
    overdue = next(q for q in qs if "hard_deadline_end" in q)
    assert "hard_deadline_start" not in overdue, (
        "Overdue scan should omit hard_deadline_start (no lower bound), "
        "not send a sentinel — the API rejects the sentinel with 422."
    )

    # Day-window assigned-date scan (plan mode, present window): no
    # assigned_date_start.
    qs = overview_task_queries(
        Period.DAY, (today, today), today, Direction.PLAN
    )
    assigned = next(q for q in qs if "assigned_date_end" in q)
    assert "assigned_date_start" not in assigned, (
        "Day-window assigned-date scan should omit assigned_date_start "
        "(no lower bound), not send a sentinel — the API rejects the "
        "sentinel with 422."
    )


# ---------------------------------------------------------------------------
# Slot iteration helpers
# ---------------------------------------------------------------------------


def test_months_in_year_yields_twelve_calendar_months():
    out = list(_months_in_year(2026))
    assert len(out) == 12
    assert out[0] == (date(2026, 1, 1), date(2026, 1, 31))
    assert out[1] == (date(2026, 2, 1), date(2026, 2, 28))
    assert out[3] == (date(2026, 4, 1), date(2026, 4, 30))
    assert out[11] == (date(2026, 12, 1), date(2026, 12, 31))


def test_months_in_year_handles_leap_february():
    out = list(_months_in_year(2024))
    feb = next((a, b) for a, b in out if a.month == 2)
    assert feb == (date(2024, 2, 1), date(2024, 2, 29))


# ---------------------------------------------------------------------------
# expected_slots
# ---------------------------------------------------------------------------


def test_expected_slots_day_has_five_anchors():
    ref = date(2026, 1, 15)
    slots = expected_slots(Period.DAY, (ref, ref), ref)
    types = [s.type for s in slots]
    # Today's briefing + today + yesterday dailies + current monthly
    # + current yearly. The day-before daily is fetched for context
    # but not surfaced as a missing slot — its absence is just data.
    assert types == ["briefing", "daily", "daily", "monthly", "yearly"]
    labels = [s.label for s in slots]
    assert labels[0] == "Briefing for 2026-01-15"
    assert labels[1] == "Daily for 2026-01-15"
    assert labels[2] == "Daily for 2026-01-14"
    assert labels[3] == "Monthly for January 2026"
    assert labels[4] == "Yearly for 2026"


def test_expected_slots_day_includes_briefing_label():
    """Briefing slot label format is pinned so the agent can grep for it."""
    ref = date(2026, 1, 15)
    slots = expected_slots(Period.DAY, (ref, ref), ref)
    briefing_slot = next(s for s in slots if s.type == "briefing")
    assert briefing_slot.label == f"Briefing for {ref.isoformat()}"
    assert briefing_slot.date_start == ref
    assert briefing_slot.date_end == ref


def test_expected_slots_week_includes_seven_daily_slots():
    start = date(2026, 1, 12)  # Monday
    end = date(2026, 1, 18)    # Sunday
    ref = date(2026, 1, 15)
    slots = expected_slots(Period.WEEK, (start, end), ref)
    types = [s.type for s in slots]
    # 7 dailies + 1 monthly + 1 yearly. No weeklies.
    assert types == ["daily"] * 7 + ["monthly", "yearly"]
    daily_dates = [s.date_start for s in slots if s.type == "daily"]
    assert daily_dates == [start + timedelta(days=i) for i in range(7)]


def test_expected_slots_month_has_three_anchors():
    start = date(2026, 1, 1)
    end = date(2026, 1, 31)
    slots = expected_slots(Period.MONTH, (start, end), date(2026, 1, 15))
    # Prev + current monthly + current yearly. No weeklies.
    monthly_slots = [s for s in slots if s.type == "monthly"]
    yearly_slots = [s for s in slots if s.type == "yearly"]
    assert len(monthly_slots) == 2
    assert len(yearly_slots) == 1
    assert monthly_slots[0].label == "Monthly for December 2025"
    assert monthly_slots[1].label == "Monthly for January 2026"
    assert yearly_slots[0].label == "Yearly for 2026"


def test_expected_slots_year_has_twelve_monthlies_plus_two_yearlies():
    start = date(2026, 1, 1)
    end = date(2026, 12, 31)
    slots = expected_slots(Period.YEAR, (start, end), date(2026, 6, 15))
    monthly_slots = [s for s in slots if s.type == "monthly"]
    yearly_slots = [s for s in slots if s.type == "yearly"]
    assert len(monthly_slots) == 12
    assert len(yearly_slots) == 2
    assert monthly_slots[0].label == "Monthly for January 2026"
    assert monthly_slots[11].label == "Monthly for December 2026"
    assert yearly_slots[0].label == "Yearly for 2025"
    assert yearly_slots[1].label == "Yearly for 2026"


def test_slot_is_frozen_with_all_fields():
    """Slots are immutable so they can be hashed / used as dict keys
    later if anyone needs that. Mostly a guard against accidental
    mutation creeping in."""
    s = Slot("weekly", date(2026, 1, 12), date(2026, 1, 18), "Weekly for 2026-01-12–2026-01-18")
    with pytest.raises(Exception):
        s.label = "tampered"  # type: ignore[misc]


def test_expected_slots_returns_slots_with_distinct_date_ranges_for_per_day_dailies():
    """A week overview's 7 daily slots must have unique date_start
    values, otherwise the missing-slot detection collapses them."""
    start = date(2026, 1, 12)
    end = date(2026, 1, 18)
    slots = expected_slots(Period.WEEK, (start, end), date(2026, 1, 15))
    daily_slots = [s for s in slots if s.type == "daily"]
    dates = [s.date_start for s in daily_slots]
    assert len(set(dates)) == 7





# ---------------------------------------------------------------------------
# Completed-in-period query (added for completed_at filter support)
# ---------------------------------------------------------------------------
#
# The overview always adds a ``status=completed`` query scoped to the
# window by ``completed_at_start`` / ``completed_at_end``, so the
# ``<COMPLETED_IN_PERIOD>`` block in the markdown has data to render.
# The window uses local-TZ day boundaries (not raw UTC), and the
# query is skipped entirely when the window is in the future.
#
# These tests pin the local TZ to UTC so the wire UTC calendar dates
# match the local calendar dates — the CLI does the local-to-UTC
# conversion internally (so the agent only ever thinks in local TZ),
# but the assertions below want to be deterministic.


def _pin_utc(monkeypatch):
    """Pin GENESIS_TIMEZONE=UTC for the duration of a test.

    The CLI converts local datetimes to UTC before sending to the
    wire (so the agent doesn't have to do TZ math). With the local
    TZ pinned to UTC, ``2026-01-15 local 00:00`` is exactly
    ``2026-01-15T00:00:00Z`` on the wire — which keeps the date-bound
    assertions deterministic across test runners.
    """
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()


def _parse_utc_date(iso: str) -> tuple[date, str]:
    """Parse a wire ISO 8601 UTC datetime into ``(calendar_date, time_str)``.

    Tests use this to assert on the *calendar date* in the wire's UTC
    representation, so they don't depend on the test runner's TZ.
    """
    from datetime import datetime as _dt

    normalized = iso.replace("Z", "+00:00") if iso.endswith("Z") else iso
    dt = _dt.fromisoformat(normalized)
    return dt.date(), dt.strftime("%H:%M:%S")


def test_window_to_completed_at_bounds_serializes_with_z_suffix(monkeypatch):
    """Wire string ends in ``Z`` (UTC marker), not ``+00:00``."""
    _pin_utc(monkeypatch)
    start_iso, end_iso = _window_to_completed_at_bounds(
        date(2026, 1, 15), date(2026, 1, 15)
    )
    assert start_iso.endswith("Z")
    assert end_iso.endswith("Z")


def test_window_to_completed_at_bounds_day_pair_is_one_day_apart(monkeypatch):
    """Day window: bounds are exactly 1 day apart at midnight."""
    _pin_utc(monkeypatch)
    start_iso, end_iso = _window_to_completed_at_bounds(
        date(2026, 1, 15), date(2026, 1, 15)
    )
    start_date, start_time = _parse_utc_date(start_iso)
    end_date, end_time = _parse_utc_date(end_iso)
    assert end_date - start_date == timedelta(days=1)
    assert start_time == end_time == "00:00:00"


def test_window_to_completed_at_bounds_week_end_is_next_monday(monkeypatch):
    """Week Mon..Sun: bounds are ``[Mon_00:00, next_Mon_00:00)``."""
    _pin_utc(monkeypatch)
    start_iso, end_iso = _window_to_completed_at_bounds(
        date(2026, 1, 12), date(2026, 1, 18)
    )
    start_date, _ = _parse_utc_date(start_iso)
    end_date, _ = _parse_utc_date(end_iso)
    assert start_date == date(2026, 1, 12)
    assert end_date == date(2026, 1, 19)


def test_window_to_completed_at_bounds_year_spans_full_year(monkeypatch):
    """Year Jan..Dec: bounds are ``[Jan1, next_Jan1)`` — exactly 1 year."""
    _pin_utc(monkeypatch)
    start_iso, end_iso = _window_to_completed_at_bounds(
        date(2026, 1, 1), date(2026, 12, 31)
    )
    start_date, _ = _parse_utc_date(start_iso)
    end_date, _ = _parse_utc_date(end_iso)
    assert start_date == date(2026, 1, 1)
    assert end_date == date(2027, 1, 1)


def test_window_to_completed_at_bounds_anchors_on_local_day_not_utc(monkeypatch):
    """The bounds are anchored on the *local* day, not the UTC day.

    A PST (UTC-8) user constructing a Jan 15 local-day window gets
    ``[2026-01-15T08:00:00Z, 2026-01-16T08:00:00Z)`` — not the raw
    UTC ``[00:00, 24:00)`` pair. This is what makes "completed today"
    correct for the user regardless of their offset, and it's the
    whole point of doing the TZ conversion in the CLI rather than
    forcing the agent to compute it.
    """
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "America/Los_Angeles")
    reset_timezone_cache()
    try:
        start_iso, end_iso = _window_to_completed_at_bounds(
            date(2026, 1, 15), date(2026, 1, 15)
        )
        # PST is UTC-8 → local 00:00 on Jan 15 = 08:00 UTC Jan 15.
        assert start_iso == "2026-01-15T08:00:00Z"
        # Exclusive end: next-day local 00:00 = 08:00 UTC Jan 16.
        assert end_iso == "2026-01-16T08:00:00Z"
    finally:
        reset_timezone_cache()


def test_overview_task_queries_day_includes_completed_at_query(monkeypatch):
    """Day overview (non-future) adds a ``status=completed`` query with
    completed_at bounds matching the day window."""
    _pin_utc(monkeypatch)
    today = date(2026, 1, 15)
    qs = overview_task_queries(
        Period.DAY, (today, today), today, Direction.PLAN
    )
    completed_q = next(q for q in qs if q.get("status") == "completed")
    assert "completed_at_start" in completed_q
    assert "completed_at_end" in completed_q
    assert completed_q["completed_at_start"] == "2026-01-15T00:00:00Z"
    assert completed_q["completed_at_end"] == "2026-01-16T00:00:00Z"


def test_overview_task_queries_week_completed_at_bounds(monkeypatch):
    """Week overview bounds span the entire week ``[Mon, next_Mon)``."""
    _pin_utc(monkeypatch)
    today = date(2026, 1, 15)  # Thursday
    qs = overview_task_queries(
        Period.WEEK, (date(2026, 1, 12), date(2026, 1, 18)), today, Direction.PLAN
    )
    completed_q = next(q for q in qs if q.get("status") == "completed")
    assert completed_q["completed_at_start"] == "2026-01-12T00:00:00Z"
    assert completed_q["completed_at_end"] == "2026-01-19T00:00:00Z"


def test_overview_task_queries_month_completed_at_bounds(monkeypatch):
    """Month overview bounds span the entire month ``[1st, next_1st)``."""
    _pin_utc(monkeypatch)
    today = date(2026, 1, 15)
    qs = overview_task_queries(
        Period.MONTH, (date(2026, 1, 1), date(2026, 1, 31)), today, Direction.REVIEW
    )
    completed_q = next(q for q in qs if q.get("status") == "completed")
    assert completed_q["completed_at_start"] == "2026-01-01T00:00:00Z"
    assert completed_q["completed_at_end"] == "2026-02-01T00:00:00Z"


def test_overview_task_queries_year_completed_at_bounds(monkeypatch):
    """Year horizon (no other task queries) emits the completed query."""
    _pin_utc(monkeypatch)
    today = date(2026, 6, 15)
    qs = overview_task_queries(
        Period.YEAR,
        (date(2026, 1, 1), date(2026, 12, 31)),
        today,
        Direction.PLAN,
    )
    assert len(qs) == 1
    assert qs[0]["status"] == "completed"
    assert qs[0]["completed_at_start"] == "2026-01-01T00:00:00Z"
    assert qs[0]["completed_at_end"] == "2027-01-01T00:00:00Z"


def test_overview_task_queries_skips_completed_at_for_future_window():
    """Future day window (``start > today``) skips the completed-at query.

    Nothing can have been completed in the future; skip the API call.
    """
    today = date(2026, 1, 15)
    future = date(2026, 1, 20)
    qs = overview_task_queries(
        Period.DAY, (future, future), today, Direction.PLAN
    )
    assert not any(q.get("status") == "completed" for q in qs)
    # The four day buckets are still emitted (they are anchored on
    # today, not on the future window).
    assert len(qs) == 4
    assert "assigned_date_end" in qs[3]
    assert "scheduled_start_start" in qs[2]


def test_overview_task_queries_future_week_skips_completed_at():
    today = date(2026, 1, 15)
    qs = overview_task_queries(
        Period.WEEK,
        (date(2026, 1, 19), date(2026, 1, 25)),
        today,
        Direction.PLAN,
    )
    assert not any(q.get("status") == "completed" for q in qs)


def test_overview_task_queries_completed_at_uses_completed_at_bounds():
    """The completed-in-period query is distinct from the overdue query:
    it carries ``status="completed"`` and uses ``completed_at_*``
    bounds, not ``hard_deadline_*``."""
    today = date(2026, 1, 15)
    qs = overview_task_queries(
        Period.DAY, (today, today), today, Direction.PLAN
    )
    completed_q = next(q for q in qs if q.get("status") == "completed")
    assert "hard_deadline_start" not in completed_q
    assert "hard_deadline_end" not in completed_q
    assert "assigned_date_start" not in completed_q
    assert "assigned_date_end" not in completed_q
