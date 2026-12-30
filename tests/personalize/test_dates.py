"""Tests for personalize/dates.py — UTC ISO timestamp round-trip."""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import pytest

from my_extensions.personalize.dates import (
    now_iso_utc_millis,
    parse_iso_filename,
    to_human_ts,
    to_human_ts_local,
)


# ---------------------------------------------------------------------------
# now_iso_utc_millis
# ---------------------------------------------------------------------------


def test_now_iso_millis_format_matches_spec():
    """Filename form: YYYY-MM-DDTHHMMSSfffZ (no colons, no period)."""
    # 2025-01-15T14:30:22.123 UTC
    s = now_iso_utc_millis(datetime(2025, 1, 15, 14, 30, 22, 123_000, tzinfo=timezone.utc))
    assert s == "2025-01-15T143022123Z"
    assert len(s) == 21  # 4+1+2+1+2 + "T" + 2+2+2 + 3 + "Z"
    assert s.endswith("Z")
    # Colons forbidden (filesystem-safe).
    assert ":" not in s
    # Period forbidden (preserves lex-sort continuity).
    assert "." not in s.rstrip("Z")


def test_now_iso_millis_zero_pads_milliseconds():
    """Single-digit milliseconds are zero-padded to 3 digits."""
    s = now_iso_utc_millis(datetime(2025, 1, 15, 0, 0, 0, 5_000, tzinfo=timezone.utc))
    assert s == "2025-01-15T000000005Z"


def test_now_iso_millis_handles_naive_datetime_as_utc():
    """A datetime without tzinfo is treated as UTC (matches spec)."""
    s = now_iso_utc_millis(datetime(2025, 1, 15, 14, 30, 22, 123_000))
    assert s == "2025-01-15T143022123Z"


def test_now_iso_millis_normalises_offset_timezone_to_utc():
    """A non-UTC datetime is converted to UTC before formatting."""
    # 14:30:22.123 in UTC+02:00 → 12:30:22.123 UTC
    s = now_iso_utc_millis(datetime(
        2025, 1, 15, 14, 30, 22, 123_000,
        tzinfo=timezone(timedelta(hours=2)),
    ))
    assert s == "2025-01-15T123022123Z"


def test_now_iso_millis_round_trip_through_parse():
    """Round-trip datetime → string → datetime recovers the same instant."""
    original = datetime(2025, 1, 15, 14, 30, 22, 123_000, tzinfo=timezone.utc)
    s = now_iso_utc_millis(original)
    parsed = parse_iso_filename(s)
    assert parsed == original


# ---------------------------------------------------------------------------
# parse_iso_filename
# ---------------------------------------------------------------------------


def test_parse_iso_filename_accepts_filename_form():
    dt = parse_iso_filename("2025-01-15T143022123Z")
    assert dt == datetime(2025, 1, 15, 14, 30, 22, 123_000, tzinfo=timezone.utc)


def test_parse_iso_filename_accepts_human_form():
    dt = parse_iso_filename("2025-01-15T14:30:22.123Z")
    assert dt == datetime(2025, 1, 15, 14, 30, 22, 123_000, tzinfo=timezone.utc)


def test_parse_iso_filename_accepts_human_form_with_colons_no_seconds_milli():
    dt = parse_iso_filename("2025-01-15T14:30:22.123Z")
    assert dt.microsecond == 123_000


def test_parse_iso_filename_accepts_md_suffix():
    """Passing the full .md filename still parses."""
    dt = parse_iso_filename("2025-01-15T143022123Z.md")
    assert dt == datetime(2025, 1, 15, 14, 30, 22, 123_000, tzinfo=timezone.utc)


def test_parse_iso_filename_accepts_meta_json_suffix():
    dt = parse_iso_filename("2025-01-15T143022123Z.meta.json")
    assert dt == datetime(2025, 1, 15, 14, 30, 22, 123_000, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "2025-01-15T143022123",   # no Z
        "2025-01-15",              # date only
        "not a timestamp",
        "2025-01-15T143022123+00:00",  # wrong tz designator
    ],
)
def test_parse_iso_filename_rejects_malformed(bad):
    with pytest.raises(ValueError):
        parse_iso_filename(bad)


# ---------------------------------------------------------------------------
# to_human_ts
# ---------------------------------------------------------------------------


def test_to_human_ts_renders_friendly_form():
    """Both filename and human forms render the same friendly output."""
    s = to_human_ts("2025-01-15T143022123Z")
    assert s == "2025-01-15T14:30:22.123Z"


def test_to_human_ts_local_renders_local_timezone() -> None:
    """Human-facing snapshot timestamps are converted from their UTC wire value."""
    tz = ZoneInfo("Australia/Adelaide")
    assert to_human_ts_local("2025-01-15T143022123Z", tz) == (
        "2025-01-16T01:00:22.123+10:30 ACDT"
    )


def test_to_human_ts_round_trips():
    """datetime → filename → human → parse → same datetime."""
    original = datetime(2025, 1, 15, 14, 30, 22, 123_000, tzinfo=timezone.utc)
    fn = now_iso_utc_millis(original)
    human = to_human_ts(fn)
    assert human == "2025-01-15T14:30:22.123Z"
    assert parse_iso_filename(human) == original
