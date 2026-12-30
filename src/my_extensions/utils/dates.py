"""Timezone-aware helpers for values that are presented to a human.

Wire formats, filenames, and audit records deliberately keep using UTC where
their contracts require an unambiguous, machine-comparable representation.
This module is for the *display boundary*: values are converted to the
process's local timezone before they are rendered.

The compact form is intentionally readable in terminal output::

    2026-09-10 13:49 ACST

``include_seconds=True`` retains second precision for status/debug output.  An
explicit ``tz`` is accepted by every formatter, which keeps callers easy to
test and allows a subpackage with a documented timezone override to keep
using that override without changing the underlying representation.
"""

from __future__ import annotations

import os
import warnings
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Where the host's system timezone can be discovered.  These are module
# constants (not inline literals) so tests can point them at temporary files
# and stay hermetic regardless of the machine the suite runs on.
_LOCALTIME_PATH = "/etc/localtime"
_TIMEZONE_PATH = "/etc/timezone"
_ZONEINFO_DIR_NAME = "zoneinfo"


def _zone_from_name(name: str) -> ZoneInfo | None:
    """Return a ``ZoneInfo`` for ``name``, or ``None`` if it is not usable."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        # ValueError: an empty or malformed key.
        return None


def _localtime_zone_name() -> str | None:
    """Return the IANA name encoded in the ``/etc/localtime`` symlink.

    Distributions point ``/etc/localtime`` at the zone database, e.g.
    ``/usr/share/zoneinfo/Australia/Adelaide``.  The trailing path after the
    ``zoneinfo`` component is the IANA name.  ``None`` is returned when
    ``/etc/localtime`` is a plain copy rather than a symlink (the zone name is
    then not recoverable from the file alone) or when the target is outside
    the zone database.
    """
    try:
        if not os.path.islink(_LOCALTIME_PATH):
            return None
        target = os.path.realpath(_LOCALTIME_PATH)
    except OSError:
        return None
    parts = target.split(os.sep)
    if _ZONEINFO_DIR_NAME not in parts:
        return None
    # Use the *last* ``zoneinfo`` component: ``/usr/share/zoneinfo/posix/X``
    # and ``/usr/share/zoneinfo/X`` both name the zone ``X``.
    index = len(parts) - 1 - parts[::-1].index(_ZONEINFO_DIR_NAME)
    tail = parts[index + 1:]
    if tail and tail[0] == "posix":
        tail = tail[1:]
    if not tail:
        return None
    return "/".join(tail)


def _timezone_file_zone_name() -> str | None:
    """Return the zone name stored in ``/etc/timezone`` (Debian-style file)."""
    try:
        text = Path(_TIMEZONE_PATH).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return text or None


def _system_timezone() -> ZoneInfo:
    """Resolve the host's system timezone as a real IANA zone.

    Resolution order:

    1. ``/etc/localtime`` symlink target — the authoritative zone used by
       the C library on both Debian-family and Red Hat-family systems.
    2. ``/etc/timezone`` file contents — the textual zone name, for systems
       where ``/etc/localtime`` is a copy rather than a symlink.

    If neither yields a zone the system is unidentifiable, so the resolver
    falls back to **UTC**.  It does *not* fall back to
    ``datetime.now().astimezone().tzinfo``: that object is a fixed-offset
    snapshot of the offset *right now*, with no DST rules attached, so every
    conversion of an instant that is not "now" would be off by the DST delta.
    UTC has no DST, so it is at least consistently correct.
    """
    for candidate in (_localtime_zone_name(), _timezone_file_zone_name()):
        if not candidate:
            continue
        zone = _zone_from_name(candidate)
        if zone is not None:
            return zone
    return _zone_from_name("UTC") or ZoneInfo("UTC")


def resolve_local_timezone() -> ZoneInfo:
    """Return the timezone configured for the current process.

    The system local timezone is the source of truth, with an optional POSIX
    ``TZ`` environment override taking priority.  The returned object is
    always a real IANA :class:`~zoneinfo.ZoneInfo`, so DST transitions are
    applied to the instants being converted, not just to "now".

    No cache is used here: a process can cross a DST transition, and tests
    may change ``TZ`` while the process is running.

    An invalid ``TZ`` (typo, or a POSIX spec such as ``AEST-10`` that
    :class:`ZoneInfo` cannot load) does not raise.  The problem is surfaced
    with a :class:`RuntimeWarning` and resolution falls back to the system
    timezone, which is more likely to be what the user meant than UTC.
    """
    configured = os.environ.get("TZ")
    if configured:
        zone = _zone_from_name(configured)
        if zone is not None:
            return zone
        warnings.warn(
            f"TZ={configured!r} is not a valid IANA timezone; "
            "falling back to the system timezone.",
            RuntimeWarning,
            stacklevel=2,
        )
    return _system_timezone()


def tz_display_name(dt: datetime) -> str:
    """Return a short human-readable timezone label (``ACST``, ``PDT``)."""
    return dt.tzname() or "UTC"


def _localize(dt: datetime, tz: tzinfo | None = None) -> datetime:
    """Attach ``tz`` to a naive datetime, then convert both kinds to local time."""
    target = tz if tz is not None else resolve_local_timezone()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=target)
    return dt.astimezone(target)


def format_for_display(
    dt: datetime,
    tz: tzinfo | None = None,
    *,
    include_seconds: bool = False,
) -> str:
    """Render ``dt`` in local time, including an explicit timezone label.

    A naive datetime is interpreted as a local-clock value.  A timezone-aware
    datetime is converted to the requested timezone (or the process local
    timezone).  The default minute precision matches the existing Genesis
    output contract; pass ``include_seconds=True`` for values where seconds
    matter.
    """
    local_dt = _localize(dt, tz)
    time_fmt = "%Y-%m-%d %H:%M:%S" if include_seconds else "%Y-%m-%d %H:%M"
    return f"{local_dt.strftime(time_fmt)} {tz_display_name(local_dt)}"


def format_iso_for_display(dt: datetime, tz: tzinfo | None = None) -> str:
    """Render an ISO-8601 local timestamp with an explicit timezone label.

    This is useful when consumers need a parseable timestamp rather than the
    compact terminal form.  The numeric offset in the ISO value is retained,
    so the output remains unambiguous even when an abbreviation such as
    ``CST`` is ambiguous.  Sub-second precision is truncated to milliseconds,
    matching the snapshot/wire display convention.
    """
    local_dt = _localize(dt, tz)
    timespec = "milliseconds" if local_dt.microsecond else "seconds"
    return f"{local_dt.isoformat(timespec=timespec)} {tz_display_name(local_dt)}"


def format_local_date(
    value: Any,
    tz: tzinfo | None = None,
) -> str:
    """Render a date or datetime as the local calendar date.

    Timezone-aware datetimes are converted first; date-only values have no
    timezone and are returned unchanged.  The small ``Any`` input surface is
    intentional so this helper can sit at display boundaries without making
    callers normalize their model fields first.
    """
    if isinstance(value, datetime):
        if value.tzinfo is not None or tz is not None:
            return _localize(value, tz).date().isoformat()
        # A naive date is already a local calendar date, not an instant.  A
        # naive datetime is also local clock; in either case changing its
        # calendar day would invent information that is not present.
        return value.date().isoformat()
    return value.isoformat()


__all__ = [
    "format_for_display",
    "format_iso_for_display",
    "format_local_date",
    "resolve_local_timezone",
    "tz_display_name",
]
