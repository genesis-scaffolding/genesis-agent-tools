"""Tests for the shared local-time display helpers."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import my_extensions.utils.dates as dates_module
from my_extensions.utils.dates import (
    format_for_display,
    format_iso_for_display,
    format_local_date,
    resolve_local_timezone,
    tz_display_name,
)


LA = ZoneInfo("America/Los_Angeles")
ADELAIDE = ZoneInfo("Australia/Adelaide")


def _fake_system_zone(tmp_path: Path, name: str) -> Path:
    """Point the resolver at a fake ``/etc/localtime`` symlink for ``name``.

    Returns the path of the symlink.  The zone database itself is not
    needed: the resolver only reads the *name* out of the symlink target.
    """
    target = tmp_path / "zoneinfo" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("fake zone data")
    link = tmp_path / "localtime"
    link.symlink_to(target)
    return link


def test_format_for_display_converts_utc_and_labels_dst() -> None:
    winter = datetime(2026, 1, 16, 1, 0, tzinfo=timezone.utc)
    summer = datetime(2026, 7, 16, 1, 0, tzinfo=timezone.utc)
    assert format_for_display(winter, LA) == "2026-01-15 17:00 PST"
    assert format_for_display(summer, LA) == "2026-07-15 18:00 PDT"


def test_format_for_display_interprets_naive_as_local() -> None:
    assert format_for_display(datetime(2026, 1, 15, 13, 30), LA) == "2026-01-15 13:30 PST"


def test_format_for_display_can_retain_seconds() -> None:
    assert format_for_display(
        datetime(2026, 1, 15, 13, 30, 45, tzinfo=timezone.utc), LA,
        include_seconds=True,
    ) == "2026-01-15 05:30:45 PST"


def test_format_iso_for_display_has_numeric_offset_and_label() -> None:
    value = format_iso_for_display(datetime(2026, 1, 15, 13, 30, tzinfo=timezone.utc), LA)
    assert value == "2026-01-15T05:30:00-08:00 PST"


def test_format_iso_for_display_handles_naive_and_millisecond_precision() -> None:
    assert format_iso_for_display(datetime(2026, 1, 15, 13, 30), LA) == (
        "2026-01-15T13:30:00-08:00 PST"
    )
    assert format_iso_for_display(
        datetime(2026, 1, 15, 13, 30, 0, 1_500, tzinfo=timezone.utc), LA
    ) == "2026-01-15T05:30:00.001-08:00 PST"


def test_format_local_date_converts_aware_but_not_date_only() -> None:
    assert format_local_date(datetime(2026, 1, 16, 1, tzinfo=timezone.utc), LA) == "2026-01-15"
    assert format_local_date(datetime(2026, 1, 15, 23, 0), LA) == "2026-01-15"
    assert format_local_date(date(2026, 1, 15), LA) == "2026-01-15"


def test_tz_display_name_and_resolver_are_safe(monkeypatch) -> None:
    assert tz_display_name(datetime(2026, 1, 15, tzinfo=LA)) == "PST"
    monkeypatch.setenv("TZ", "Australia/South")
    assert str(resolve_local_timezone()) == "Australia/South"


# ---------------------------------------------------------------------------
# Timezone resolution
# ---------------------------------------------------------------------------


def test_resolve_local_timezone_prefers_tz_env(monkeypatch) -> None:
    monkeypatch.setenv("TZ", "Australia/Adelaide")
    tz = resolve_local_timezone()
    assert isinstance(tz, ZoneInfo)
    assert str(tz) == "Australia/Adelaide"


def test_resolve_local_timezone_uses_system_zone_from_localtime(monkeypatch, tmp_path) -> None:
    """No ``TZ`` set: the system zone must come from ``/etc/localtime``."""
    link = _fake_system_zone(tmp_path, "Australia/Adelaide")
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(dates_module, "_LOCALTIME_PATH", str(link))
    monkeypatch.setattr(dates_module, "_TIMEZONE_PATH", str(tmp_path / "missing-timezone"))

    tz = resolve_local_timezone()
    assert isinstance(tz, ZoneInfo)
    assert str(tz) == "Australia/Adelaide"


def test_resolve_local_timezone_falls_back_to_timezone_file(monkeypatch, tmp_path) -> None:
    """``/etc/localtime`` is a plain copy: fall back to the ``/etc/timezone`` name."""
    localtime = tmp_path / "localtime"
    localtime.write_text("not a symlink")
    timezone_file = tmp_path / "timezone"
    timezone_file.write_text("Europe/Berlin\n")
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(dates_module, "_LOCALTIME_PATH", str(localtime))
    monkeypatch.setattr(dates_module, "_TIMEZONE_PATH", str(timezone_file))

    tz = resolve_local_timezone()
    assert isinstance(tz, ZoneInfo)
    assert str(tz) == "Europe/Berlin"


def test_resolve_local_timezone_falls_back_to_utc(monkeypatch, tmp_path) -> None:
    """An unidentifiable system zone resolves to UTC, not to a fixed offset."""
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(dates_module, "_LOCALTIME_PATH", str(tmp_path / "no-localtime"))
    monkeypatch.setattr(dates_module, "_TIMEZONE_PATH", str(tmp_path / "no-timezone"))

    tz = resolve_local_timezone()
    assert isinstance(tz, ZoneInfo)
    assert str(tz) == "UTC"
    # UTC has no DST, so the offset is stable year-round.
    assert tz.utcoffset(datetime(2026, 1, 15)) == timedelta(0)
    assert tz.utcoffset(datetime(2026, 7, 15)) == timedelta(0)


def test_invalid_tz_warns_and_falls_back_to_system_zone(monkeypatch, tmp_path) -> None:
    """An invalid ``TZ`` must not crash and must not silently win."""
    link = _fake_system_zone(tmp_path, "Australia/Adelaide")
    monkeypatch.setenv("TZ", "Not/A/Real/Zone")
    monkeypatch.setattr(dates_module, "_LOCALTIME_PATH", str(link))
    monkeypatch.setattr(dates_module, "_TIMEZONE_PATH", str(tmp_path / "missing-timezone"))

    with pytest.warns(RuntimeWarning, match="TZ"):
        tz = resolve_local_timezone()
    assert str(tz) == "Australia/Adelaide"


def test_resolved_zone_applies_dst_rules_across_transition(monkeypatch, tmp_path) -> None:
    """Regression: the resolved zone must carry DST rules, not a fixed offset.

    A fixed-offset snapshot of "now" would render both instants with the
    same offset and be wrong by an hour for one of them.
    """
    link = _fake_system_zone(tmp_path, "Australia/Adelaide")
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(dates_module, "_LOCALTIME_PATH", str(link))
    monkeypatch.setattr(dates_module, "_TIMEZONE_PATH", str(tmp_path / "missing-timezone"))

    tz = resolve_local_timezone()

    # September is standard time in Adelaide (ACST, +09:30).
    september = datetime(2026, 9, 10, 5, 19, tzinfo=timezone.utc).astimezone(tz)
    assert september.utcoffset() == timedelta(hours=9, minutes=30)
    assert september.strftime("%H:%M") == "14:49"
    assert september.tzname() == "ACST"

    # February is daylight time in Adelaide (ACDT, +10:30).
    february = datetime(2026, 2, 10, 4, 19, tzinfo=timezone.utc).astimezone(tz)
    assert february.utcoffset() == timedelta(hours=10, minutes=30)
    assert february.strftime("%H:%M") == "14:49"
    assert february.tzname() == "ACDT"
