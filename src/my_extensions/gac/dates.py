"""Date helpers for the ``gac`` CLI.

The GAC entity set is day-anchored: every journal entry belongs to one
calendar day, and the day is expressed as a plain ``YYYY-MM-DD`` string
on the wire. There are no time-of-day fields to convert, so this
module stays small — it exists to centralise the "today" convention and
to validate user-supplied dates before they reach the wire.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional


def today_local() -> date:
    """Return today's date in the machine's local timezone.

    The backend anchors entries on the calendar day the user means.
    Using the local date (not UTC) keeps "today" consistent with what
    the user sees on their wall clock.
    """
    return datetime.now().date()


def today_iso() -> str:
    """Return today's local date as ``YYYY-MM-DD``."""
    return today_local().isoformat()


def parse_date(value: str) -> date:
    """Parse a ``YYYY-MM-DD`` string into a :class:`datetime.date`.

    Raises :class:`ValueError` with a friendly message for anything
    that isn't a plain calendar date.
    """
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(
            f"Invalid date {value!r}: expected YYYY-MM-DD."
        ) from None


def normalise_date(value: Optional[str]) -> str:
    """Normalise a user-supplied date to the ``YYYY-MM-DD`` wire form.

    ``None`` means "today" (the default for every ``--date`` flag in
    the CLI).
    """
    if value is None:
        return today_iso()
    return parse_date(value).isoformat()


def format_for_display(value) -> str:
    """Render a timestamp for human display.

    Naive datetimes are assumed local; aware ones are converted to
    local time. The TZ label is appended so the agent (and the user)
    never has to guess the zone.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if value.tzinfo is None:
        stamp = value.replace(tzinfo=None)
        return stamp.strftime("%Y-%m-%d %H:%M")
    return value.astimezone().strftime("%Y-%m-%d %H:%M %Z")


__all__ = [
    "format_for_display",
    "normalise_date",
    "parse_date",
    "today_iso",
    "today_local",
]
