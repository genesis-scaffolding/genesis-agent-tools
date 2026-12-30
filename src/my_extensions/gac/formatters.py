"""Markdown rendering helpers for the ``gac`` CLI.

Copied in spirit from the sibling ``genesis`` subpackage's
:mod:`genesis.formatters`: markdown by default and ``key=value`` filter
echoes in the pagination footer.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from .dates import parse_date


# ---------------------------------------------------------------------------
# Auto-created day entry template
# ---------------------------------------------------------------------------

#: English weekday names indexed by :meth:`datetime.date.weekday`.
#:
#: Spelled out rather than taken from ``strftime("%A")`` so the heading
#: doesn't change with the machine's locale.
WEEKDAY_NAMES: tuple[str, ...] = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)

#: The one-line paragraph under the H1 of an auto-created day entry,
#: keyed by the entry kind.
DAY_ENTRY_TEMPLATES: dict[str, str] = {
    "memory": "Raw observations for the day. Appended as they happen.",
    "handover": "Log of agent passes and inbound items for the day.",
}


def day_entry_template(day: str, *, kind: str) -> str:
    """Return the starter content for an auto-created day entry.

    The backend's append endpoint inserts a ``\\n\\n---\\n\\n``
    separator before every appended block. On an empty entry that
    leaves the separator dangling at the head of the document, with the
    first block sitting under an empty section. Creating the entry
    with a small header instead puts the separator under a real
    heading.

    The template is an H1 with the day's name and date, plus one plain
    sentence describing what the entry holds — no other markdown
    decoration.

    Example (``kind="memory"``, ``day="2026-10-22"``)::

        # Thursday, 2026/10/22

        Raw observations for the day. Appended as they happen.
    """
    try:
        paragraph = DAY_ENTRY_TEMPLATES[kind]
    except KeyError:
        raise ValueError(
            f"No day-entry template for kind {kind!r}; "
            f"expected one of {sorted(DAY_ENTRY_TEMPLATES)}."
        ) from None
    parsed = parse_date(day)
    weekday = WEEKDAY_NAMES[parsed.weekday()]
    heading = (
        f"{weekday}, {parsed.year:04d}/{parsed.month:02d}/{parsed.day:02d}"
    )
    return f"# {heading}\n\n{paragraph}"


# ---------------------------------------------------------------------------
# Pagination footer
# ---------------------------------------------------------------------------


def pagination_footer(
    rendered: int,
    total: int,
    offset: int,
    limit: int,
    filters: Optional[Mapping[str, Any]] = None,
) -> str:
    """Render the trailing count line for paginated list output.

    Same shape as the genesis CLI's footer — the agent needs to know
    how many items it got, how many exist in total, whether more pages
    are available, and which filter produced the set.

    Example output (populated)::

        \\n_Showing 20 of 401 total (limit=20, offset=0, has more=yes,
        type=memory)._
    """
    has_more = "yes" if offset + limit < total else "no"
    parts: list[str] = [
        f"limit={limit}",
        f"offset={offset}",
        f"has more={has_more}",
    ]
    if filters:
        for k, v in filters.items():
            if v is None or v == "" or v is False:
                continue
            parts.append(f"{k}={v}")
    return f"\n_Showing {rendered} of {total} total ({', '.join(parts)})._"


# ---------------------------------------------------------------------------
# Entry summaries
# ---------------------------------------------------------------------------


def first_line(content: str, *, limit: int = 80) -> str:
    """Return the first non-empty line of ``content``, trimmed.

    Used for the list previews: the agent gets one line of context per
    day without pulling the whole document into its context window.
    """
    for line in (content or "").splitlines():
        stripped = line.strip()
        if stripped:
            if len(stripped) > limit:
                return stripped[: limit - 1] + "…"
            return stripped
    return ""


def format_entry_line(entry, *, kind: str) -> str:
    """Render one journal entry as a single-line summary.

    The ``[Memory ID: ...]`` label lives inside the brackets so a
    downstream parser always knows what kind of object the identifier
    refers to, even after the entry flows into a later turn.
    """
    preview = first_line(entry.content)
    label = f"[{kind.title()} ID: {entry.uid}]"
    day = entry.reference_date or entry.date
    head = f"{label} **{entry.type.value}** {day}"
    return f"{head} — {preview}" if preview else head


def format_search_line(item) -> str:
    """Render one search hit as a single-line summary."""
    head = (
        f"[{item.type.value if item.type else 'entry'} ID: {item.uid}] "
        f"score={item.score} {item.date}"
    )
    snippet = (item.snippet or "").strip()
    return f"{head} — {snippet}" if snippet else head


__all__ = [
    "DAY_ENTRY_TEMPLATES",
    "WEEKDAY_NAMES",
    "day_entry_template",
    "first_line",
    "format_entry_line",
    "format_search_line",
    "pagination_footer",
]
