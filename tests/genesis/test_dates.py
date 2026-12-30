"""Tests for my_extensions.genesis.dates."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from my_extensions.genesis.dates import (
    _add_months,
    date_window,
    detect_system_timezone,
    format_assigned_date,
    format_date_for_display,
    format_for_display,
    format_local_date,
    format_period_label,
    normalize_journal_date,
    parse_assigned_date,
    parse_project_date,
    parse_user_datetime,
    reset_timezone_cache,
    resolve_timezone,
    tz_display_name,
)


@pytest.fixture(autouse=True)
def _fixed_tz(monkeypatch):
    """Pin timezone resolution to America/Los_Angeles for deterministic tests."""
    monkeypatch.delenv("GENESIS_TIMEZONE", raising=False)
    reset_timezone_cache()
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    # datetime.now().astimezone() reads /etc/localtime or $TZ on POSIX. Setting
    # TZ alone isn't enough to force Python's resolution in all environments,
    # so we set GENESIS_TIMEZONE which is checked first.
    monkeypatch.setenv("GENESIS_TIMEZONE", "America/Los_Angeles")
    reset_timezone_cache()
    yield
    reset_timezone_cache()


# ---------------------------------------------------------------------------
# Timezone resolution
# ---------------------------------------------------------------------------


def test_resolve_timezone_uses_env_var(_fixed_tz):
    tz = resolve_timezone()
    assert isinstance(tz, ZoneInfo)
    assert str(tz) == "America/Los_Angeles"


def test_resolve_timezone_falls_back_to_local(monkeypatch):
    monkeypatch.delenv("GENESIS_TIMEZONE", raising=False)
    reset_timezone_cache()
    tz = resolve_timezone()
    assert tz is not None  # Some ZoneInfo, whatever the host uses.
    # A real IANA zone, never a fixed-offset snapshot: the offset must
    # follow DST transitions.
    assert isinstance(tz, ZoneInfo)


def test_resolve_timezone_ignores_invalid_env(monkeypatch):
    monkeypatch.setenv("GENESIS_TIMEZONE", "Not/A/Real/Zone")
    reset_timezone_cache()
    with pytest.warns(RuntimeWarning, match="GENESIS_TIMEZONE"):
        tz = resolve_timezone()
    assert tz is not None  # Falls back to system.


def test_resolve_timezone_carries_dst_rules(monkeypatch):
    """Regression: the resolved zone must not freeze the current offset."""
    monkeypatch.setenv("GENESIS_TIMEZONE", "Australia/Adelaide")
    reset_timezone_cache()
    tz = resolve_timezone()
    september = datetime(2026, 9, 10, 5, 19, tzinfo=timezone.utc).astimezone(tz)
    february = datetime(2026, 2, 10, 4, 19, tzinfo=timezone.utc).astimezone(tz)
    assert september.utcoffset() == timedelta(hours=9, minutes=30)
    assert february.utcoffset() == timedelta(hours=10, minutes=30)


def test_tz_display_name_for_winter(_fixed_tz):
    dt = datetime(2026, 1, 15, 12, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
    assert tz_display_name(dt) == "PST"


def test_tz_display_name_for_summer(_fixed_tz):
    dt = datetime(2026, 7, 15, 12, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
    assert tz_display_name(dt) == "PDT"


# ---------------------------------------------------------------------------
# parse_user_datetime
# ---------------------------------------------------------------------------


def test_parse_user_datetime_date_only_end_of_day(_fixed_tz):
    # 2026-01-15 end-of-day in Los Angeles = 2026-01-16 07:59:59 UTC.
    dt = parse_user_datetime("2026-01-15", end_of_day=True)
    assert dt == datetime(2026, 1, 16, 7, 59, 59, tzinfo=timezone.utc)


def test_parse_user_datetime_date_only_start_of_day(_fixed_tz):
    # 2026-01-15 start-of-day in Los Angeles = 2026-01-15 08:00:00 UTC (PST = UTC-8).
    dt = parse_user_datetime("2026-01-15", end_of_day=False)
    assert dt == datetime(2026, 1, 15, 8, 0, 0, tzinfo=timezone.utc)


def test_parse_user_datetime_naive_iso_assumes_local(_fixed_tz):
    # 17:00 local (PST = UTC-8) = 01:00 next day UTC.
    dt = parse_user_datetime("2026-01-15T17:00:00")
    assert dt == datetime(2026, 1, 16, 1, 0, 0, tzinfo=timezone.utc)


def test_parse_user_datetime_explicit_offset_honored(_fixed_tz):
    # 17:00 in UTC+5 = 12:00 UTC.
    dt = parse_user_datetime("2026-01-15T17:00:00+05:00")
    assert dt == datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc)


def test_parse_user_datetime_z_suffix_honored(_fixed_tz):
    dt = parse_user_datetime("2026-01-15T17:00:00Z")
    assert dt == datetime(2026, 1, 15, 17, 0, 0, tzinfo=timezone.utc)


def test_parse_user_datetime_invalid_raises():
    with pytest.raises(ValueError):
        parse_user_datetime("not a date")
    with pytest.raises(ValueError):
        parse_user_datetime("")
    with pytest.raises(ValueError):
        parse_user_datetime("2026-13-01")  # Invalid month.


# ---------------------------------------------------------------------------
# parse_assigned_date / parse_project_date
# ---------------------------------------------------------------------------


def test_parse_assigned_date_valid():
    assert parse_assigned_date("2026-01-15") == date(2026, 1, 15)


def test_parse_assigned_date_invalid_raises():
    with pytest.raises(ValueError):
        parse_assigned_date("01/15/2026")
    with pytest.raises(ValueError):
        parse_assigned_date("not a date")


def test_parse_project_date_delegates():
    assert parse_project_date("2026-01-15") == date(2026, 1, 15)


# ---------------------------------------------------------------------------
# Display formatters
# ---------------------------------------------------------------------------


def test_format_for_display_uses_local_tz_with_label(_fixed_tz):
    dt = datetime(2026, 1, 16, 1, 0, 0, tzinfo=timezone.utc)  # = 17:00 PST prev day.
    assert format_for_display(dt) == "2026-01-15 17:00 PST"


def test_format_for_display_respects_dst(_fixed_tz):
    # 2026-07-16 01:00 UTC = 2026-07-15 18:00 PDT (UTC-7).
    dt = datetime(2026, 7, 16, 1, 0, 0, tzinfo=timezone.utc)
    assert format_for_display(dt) == "2026-07-15 18:00 PDT"


def test_format_date_for_display():
    assert format_date_for_display(date(2026, 1, 15)) == "2026-01-15"


def test_format_assigned_date_handles_none():
    assert format_assigned_date(None) == ""
    assert format_assigned_date(date(2026, 1, 15)) == "2026-01-15"


# ---------------------------------------------------------------------------
# Journal date normalization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "entry_type,raw,expected",
    [
        ("daily", "2026-01-15", "2026-01-15"),
        ("misc", "2026-01-15", "2026-01-15"),
        ("project", "2026-01-15", "2026-01-15"),
        # A task journal is a record attached to a task, not a periodic
        # container: it has no period anchor, so the date is as-is.
        ("task", "2026-01-15", "2026-01-15"),
        # 2026-01-15 is a Thursday. Monday of that week = 2026-01-12.
        ("weekly", "2026-01-15", "2026-01-12"),
        # Weekly on a Sunday (2026-01-18) → Monday 2026-01-12 (start of same ISO week).
        ("weekly", "2026-01-18", "2026-01-12"),
        # Monthly always snaps to day 1.
        ("monthly", "2026-01-31", "2026-01-01"),
        ("monthly", "2026-02-15", "2026-02-01"),
        # Yearly always snaps to Jan 1.
        ("yearly", "2026-12-31", "2026-01-01"),
    ],
)
def test_normalize_journal_date(entry_type, raw, expected):
    assert normalize_journal_date(entry_type, raw) == expected


def test_normalize_journal_date_invalid_raises():
    with pytest.raises(ValueError):
        normalize_journal_date("bogus", "2026-01-15")


# ---------------------------------------------------------------------------
# date_window
# ---------------------------------------------------------------------------


def test_date_window_day_offset_0():
    w = date_window("day", offset=0, reference_date=None, today="2026-01-15")
    assert w == {
        "start": "2026-01-15",
        "end": "2026-01-15",
        "label": "Day of 2026-01-15",
        "direction": "plan",
    }


def test_date_window_day_offset_minus_1():
    w = date_window("day", offset=-1, reference_date=None, today="2026-01-15")
    assert w["start"] == "2026-01-14"
    assert w["end"] == "2026-01-14"
    assert w["direction"] == "review"


def test_date_window_day_offset_plus_1():
    w = date_window("day", offset=1, reference_date=None, today="2026-01-15")
    assert w["start"] == "2026-01-16"
    assert w["direction"] == "plan"


def test_date_window_week_anchors_to_monday():
    # 2026-01-15 is Thursday; Monday of that week is 2026-01-12.
    w = date_window("week", offset=0, reference_date=None, today="2026-01-15")
    assert w["start"] == "2026-01-12"
    assert w["end"] == "2026-01-18"
    assert w["direction"] == "plan"


def test_date_window_month_offset_0():
    w = date_window("month", offset=0, reference_date=None, today="2026-01-15")
    assert w["start"] == "2026-01-01"
    assert w["end"] == "2026-01-31"
    assert w["direction"] == "plan"


def test_date_window_month_offset_minus_1():
    w = date_window("month", offset=-1, reference_date=None, today="2026-01-15")
    assert w["start"] == "2025-12-01"
    assert w["end"] == "2025-12-31"
    assert w["direction"] == "review"


def test_date_window_year_offset_0():
    w = date_window("year", offset=0, reference_date=None, today="2026-06-15")
    assert w["start"] == "2026-01-01"
    assert w["end"] == "2026-12-31"
    assert w["direction"] == "plan"


def test_date_window_year_offset_plus_1():
    w = date_window("year", offset=1, reference_date=None, today="2026-06-15")
    assert w["start"] == "2027-01-01"
    assert w["end"] == "2027-12-31"
    assert w["direction"] == "plan"


def test_date_window_reference_date_overrides_offset():
    w = date_window(
        "month", offset=99, reference_date="2026-08-15", today="2026-01-15"
    )
    assert w["start"] == "2026-08-01"
    assert w["end"] == "2026-08-31"
    assert w["direction"] == "plan"


def test_date_window_review_when_past():
    w = date_window("week", offset=-1, reference_date=None, today="2026-01-15")
    assert w["direction"] == "review"


def test_date_window_future_is_plan():
    w = date_window("week", offset=+1, reference_date=None, today="2026-01-15")
    assert w["direction"] == "plan"


def test_date_window_invalid_period_raises():
    with pytest.raises(ValueError):
        date_window("bogus", offset=0, reference_date=None, today="2026-01-15")


# ---------------------------------------------------------------------------
# _add_months helper
# ---------------------------------------------------------------------------


def test_add_months_basic():
    assert _add_months(date(2026, 1, 15), 1) == date(2026, 2, 15)


def test_add_months_negative():
    assert _add_months(date(2026, 3, 15), -1) == date(2026, 2, 15)


def test_add_months_year_rollover():
    assert _add_months(date(2026, 12, 15), 1) == date(2027, 1, 15)
    assert _add_months(date(2026, 1, 15), -1) == date(2025, 12, 15)


def test_add_months_clamps_day():
    # Jan 31 + 1 month → Feb 28 (2026 is not a leap year).
    assert _add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)


# ---------------------------------------------------------------------------
# format_local_date / detect_system_timezone
# ---------------------------------------------------------------------------


def test_format_local_date_default(_fixed_tz):
    out = format_local_date()
    assert isinstance(out, str)
    assert len(out) == 10  # YYYY-MM-DD


def test_format_local_date_with_utc_input_converts(_fixed_tz):
    dt = datetime(2026, 1, 16, 1, 0, 0, tzinfo=timezone.utc)
    # 01:00 UTC on the 16th = 17:00 PST on the 15th.
    assert format_local_date(dt) == "2026-01-15"


def test_format_local_date_preserves_date_only_values(_fixed_tz):
    assert format_local_date(date(2026, 1, 15)) == "2026-01-15"


def test_detect_system_timezone_returns_str(_fixed_tz):
    assert isinstance(detect_system_timezone(), str)
    assert detect_system_timezone() == "America/Los_Angeles"


# ---------------------------------------------------------------------------
# format_period_label — surfaces reference_date in journal renderers
# ---------------------------------------------------------------------------


def test_format_period_label_weekly_within_one_month():
    assert format_period_label("weekly", date(2026, 1, 12)) == "Week of Jan 12 – Jan 18, 2026"


def test_format_period_label_weekly_crosses_month_boundary():
    """Dec 29 (Mon) – Jan 4 (Sun) spans two months and years go in the
    closing date so the agent sees a stable end-of-period timestamp."""
    assert format_period_label("weekly", date(2025, 12, 29)) == (
        "Week of Dec 29, 2025 – Jan 4, 2026"
    )


def test_format_period_label_monthly():
    assert format_period_label("monthly", date(2026, 1, 1)) == "January 2026"
    assert format_period_label("monthly", date(2026, 12, 1)) == "December 2026"


def test_format_period_label_yearly():
    assert format_period_label("yearly", date(2026, 1, 1)) == "2026"


def test_format_period_label_daily_falls_back_to_date():
    date(2026, 1, 15)
    # For daily, no reference_date — must surface the bare date.
    assert format_period_label("daily", None, fallback_date=date(2026, 1, 15)) == "2026-01-15"


def test_format_period_label_project_misc_no_reference_date():
    """Project / misc have no period anchor; the label is the bare
    creation date (or empty if neither is supplied)."""
    assert format_period_label("project", None, fallback_date=date(2026, 1, 15)) == "2026-01-15"
    assert format_period_label("misc", None, fallback_date=date(2026, 1, 15)) == "2026-01-15"


def test_format_period_label_uses_reference_date_when_present_for_daily():
    """If a daily entry somehow carries a reference_date (future
    backend quirk), the helper still surfaces it as the bare ISO."""
    assert format_period_label("daily", date(2026, 1, 15), fallback_date=date(2026, 1, 15)) == "2026-01-15"


def test_format_period_label_no_dates_returns_empty():
    assert format_period_label("daily", None) == ""
