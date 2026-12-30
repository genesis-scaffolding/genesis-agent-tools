"""Rendering helpers for CLI output.

Centralises:

- Pagination footers (``_Showing 5 of 23 total (limit=10, offset=20,
  has more=yes, status=needs-action).``)
- ID-prefixed output (``[Task ID: t-xxx]``, ``[Project ID: p-xxx]``)
- Empty-result messages (``No tasks found.``)

Why a module: every subpackage needed essentially the same
"paginated list with footer" shape. The exact wording matters — agents
read the footer to know whether to paginate.
"""
from __future__ import annotations

from typing import Iterable, Optional, Sequence


def pagination_footer(
    *,
    shown: int,
    total: int,
    limit: int,
    offset: int,
    has_more: bool,
    filters: Optional[dict] = None,
    approximate: bool = False,
) -> str:
    """Build the standard ``_Showing N of M total (...).`` footer.

    The footer is a single line prefixed with ``_`` so it visually
    separates from the rendered items above it.

    Args:
        shown: how many items the current page actually rendered
            (may be less than ``limit`` if this is the last page).
        total: total count across all pages (or ``None`` if unknown).
        limit: page size used.
        offset: starting offset of the page.
        has_more: True if the next page would have any items.
        filters: optional dict of active filters to mention in the
            footer, e.g. ``{"status": "needs-action"}``. Empty values
            and None are omitted.
        approximate: when True, prefix the total with ``≈`` to signal
            that it's an estimate rather than an exact count (e.g.
            Gmail's ``resultSizeEstimate``). Has no effect when
            ``total`` is None — the unknown marker stays ``?``.
    """
    parts = [f"limit={limit}", f"offset={offset}", f"has more={'yes' if has_more else 'no'}"]
    if filters:
        active = {k: v for k, v in filters.items() if v not in (None, "", [], "all")}
        for k in sorted(active):
            parts.append(f"{k}={active[k]}")
    if total is None:
        total_str = "?"
    elif approximate:
        total_str = f"≈{total}"
    else:
        total_str = str(total)
    return f"_Showing {shown} of {total_str} total ({', '.join(parts)})._"


def no_results_message(kind: str) -> str:
    """Standard empty-state message: ``No <kind> found.``."""
    return f"No {kind} found."


def id_label(kind: str, id_: str) -> str:
    """Wrap an ID in the standard ``[<Kind> ID: <id>]`` prefix.

    Example::

        id_label("Task", "t-abc")
        # => "[Task ID: t-abc]"
    """
    return f"[{kind} ID: {id_}]"
