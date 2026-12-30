"""UTC ISO timestamps for the personalize subpackage.

Two on-disk representations of the same instant:

- Filename: ``YYYY-MM-DDTHHMMSSfffZ.md`` (no colons — safe across
  filesystems, sortable lexicographically).
- Meta sidecar ``ts`` field: ``YYYY-MM-DDTHHMMSS.fffZ`` (with a
  period before milliseconds — conventional human-readable form).

Both round-trip to the same :class:`datetime` and back without
information loss. ``parse_iso_filename`` accepts either form so a
hand-edited meta.json is still listable / restorable. Human-facing displays
use ``to_human_ts_local``; the UTC ``to_human_ts`` form is retained for
lossless compatibility with the wire representation.
"""

from __future__ import annotations

from datetime import datetime, timezone, tzinfo

from ..utils.dates import format_iso_for_display


def now_iso_utc_millis(now: datetime | None = None) -> str:
    """Return the current UTC instant as ``YYYY-MM-DDTHHMMSSfffZ`` (filename form).

    Pure when given an explicit ``now``; defaults to :func:`datetime.now`
    so callers don't have to thread clocks.

    Used as both the snapshot filename component and the meta.json
    ``ts`` field. We use the **filename form** (no colon between
    hours and minutes, period replaced) to keep one format on disk —
    the friendly form (with colons) is reconstructed from the parsed
    datetime whenever humans see it.
    """
    if now is None:
        now = datetime.now(tz=timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)
    return now.strftime("%Y-%m-%dT%H%M%S") + f"{now.microsecond // 1000:03d}Z"


def parse_iso_filename(s: str) -> datetime:
    """Parse either form back to a tz-aware :class:`datetime`.

    Accepts:

    - ``YYYY-MM-DDTHHMMSSfffZ`` (filename form, no colons, no period)
    - ``YYYY-MM-DDTHHMMSS.fffZ`` (meta sidecar form, with period)

    Raises :class:`ValueError` on anything else. The result is always
    tz-aware (UTC).
    """
    if not isinstance(s, str) or not s:
        raise ValueError(f"Invalid ISO timestamp: {s!r}")
    # Trim a trailing ".meta.json" or ".md" if present, so callers can
    # pass either the bare timestamp, the bare filename, or the
    # full meta.json sidecar name.
    for suffix in (".meta.json", ".md"):
        if s.endswith(suffix):
            s = s[: -len(suffix)]
            break
    if not s.endswith("Z"):
        raise ValueError(f"Timestamp is not UTC (no Z suffix): {s!r}")
    body = s[:-1]
    for fmt in ("%Y-%m-%dT%H%M%S%f", "%Y-%m-%dT%H%M%S.%f", "%Y-%m-%dT%H:%M:%S.%f"):
        try:
            dt = datetime.strptime(body, fmt)
        except ValueError:
            continue
        return dt.replace(tzinfo=timezone.utc)
    raise ValueError(f"Invalid ISO timestamp: {s!r}")


def to_human_ts(s: str) -> str:
    """Render ``s`` as the UTC meta sidecar form.

    This compatibility formatter keeps the historical ``...Z`` output and
    remains the representation used for lossless filename/sidecar round
    trips.  New user-facing display code should use
    :func:`to_human_ts_local` so an instant is not presented as UTC when it
    was rendered on a different machine.
    """
    dt = parse_iso_filename(s)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def to_human_ts_local(s: str, tz: tzinfo | None = None) -> str:
    """Render a snapshot timestamp in the local timezone.

    The raw snapshot string is always UTC.  This formatter is for the
    display boundary; it retains the ISO offset in addition to the timezone
    abbreviation so the rendered value is unambiguous.
    """
    return format_iso_for_display(parse_iso_filename(s), tz)


__all__ = [
    "now_iso_utc_millis",
    "parse_iso_filename",
    "to_human_ts",
    "to_human_ts_local",
]
