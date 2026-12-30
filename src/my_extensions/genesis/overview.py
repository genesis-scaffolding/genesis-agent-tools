"""``genesis overview`` composer.

Implements the periodic report by:

1. Computing a date window from ``period`` + ``offset``/``reference_date``.
2. Building journal and task query sets for the period (via
   :mod:`my_extensions.genesis.queries`).
3. Fetching all in parallel via the API client.
4. De-duplicating across queries and rendering a markdown report with a
   ``<JOURNALS>`` slot index (one labelled line per expected journal, no
   inline content) and ``<TASKS>`` buckets.

Direction (``review`` vs ``plan``) is auto-detected from whether the
window is past, present, or future.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date as _date
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional

from . import queries
from .api.client import GenesisAPIError, GenesisClient
from .dates import date_window, format_local_date, format_for_display, resolve_timezone
from .formatters import (
    format_status_counts,
    format_task_lines,
    render_statistics_markdown,
    render_xp_block,
    sort_tasks_by_priority,
    status_counts,
)
from .models import (
    EntryType,
    JournalEntryOut,
    StatConfigOut,
    StatisticsOut,
    TaskOut,
    XpEventOut,
)
from .queries import Slot


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


TRUNCATION_DEFAULTS = {
    queries.Period.DAY: 30,
    queries.Period.WEEK: 50,
    queries.Period.MONTH: 75,
    queries.Period.YEAR: 0,
}

# Completed-in-period block truncation. Same shape as ``TRUNCATION_DEFAULTS``
# (smaller → show all, larger → cap and footer) but with its own year cap
# because the regular task list is omitted at year horizon while completed
# tasks are the most valuable year-level signal we have. 100 keeps a
# worst-case year-level report under the agent's context-window budget.
TRUNCATION_COMPLETED_DEFAULTS = {
    queries.Period.DAY: 30,
    queries.Period.WEEK: 50,
    queries.Period.MONTH: 75,
    queries.Period.YEAR: 100,
}

#: Page size for the overview's list fetches. The API's collection
#: endpoints default to a page size of 50, so a fetch without an
#: explicit limit would silently truncate the report. Every page is
#: fetched explicitly; the display truncation below is a separate
#: concern (the report is capped for the agent's context budget, not
#: for the fetch).
OVERVIEW_PAGE_SIZE = 200

#: Cap on the number of pages ONE list query may fetch. The "overdue"
#: task query has no lower bound, so a heavy workspace would otherwise
#: cost one request per page, forever. At ``OVERVIEW_PAGE_SIZE`` items
#: a page the cap covers 4000 items per query; a query that hits the
#: cap is reported as truncated (the report says so) rather than
#: silently under-counting.
OVERVIEW_MAX_PAGES = 20

#: Cap for the "Assigned" bucket of the day overview. The bucket is the
#: longest tail (everything assigned today or in the past accumulates),
#: so it is capped; the number of hidden tasks is surfaced in the
#: rendered report as "+N more not shown".
ASSIGNED_BUCKET_CAP = 10


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass
class OverviewResult:
    window: dict[str, str]
    period: str
    journals: list[JournalEntryOut]
    tasks: list[TaskOut]
    total_tasks_returned: int
    statistics: Optional[StatisticsOut] = None
    statistics_error: Optional[str] = None
    markdown: str = ""
    # Periodic entries the overview expected to find (per
    # ``queries.expected_slots``) but didn't. Rendered inside
    # ``<JOURNALS>`` as index lines (``- <slot label>: [missing — no
    # entry created]``) so the LLM can spot gaps without a separate
    # section. Empty list → no missing lines.
    missing_slots: list[Slot] = field(default_factory=list)
    # Tasks whose ``completed_at`` falls inside the overview window —
    # the "what got done in this period" view. Rendered as a separate
    # ``<COMPLETED_IN_PERIOD>`` block after ``<TASKS>``. Empty list →
    # the block renders with a "no completions" note so the agent
    # knows the period was empty, not missing.
    completed_tasks: list[TaskOut] = field(default_factory=list)
    total_completed_tasks_returned: int = 0
    # Tasks with a ``scheduled_start`` in the near future (the
    # forward-looking appointments view) — rendered as a dedicated
    # ``<APPOINTMENTS>`` block after ``<TASKS>`` so meetings and
    # appointments are unmissable in a quick scan. Empty list → the
    # block renders a "none" note so the agent knows the absence is
    # data, not a missing feature.
    appointments: list[TaskOut] = field(default_factory=list)
    # Day-horizon task buckets. Populated for the ``day`` period only
    # (the week/month/year horizons keep the flat task list). Each
    # bucket is fed by its own query, sorted, deduped within itself,
    # and free of completed/canceled tasks. A task may appear in more
    # than one bucket (e.g. both a deadline and an assignment).
    past_deadlines: list[TaskOut] = field(default_factory=list)
    upcoming_deadlines: list[TaskOut] = field(default_factory=list)
    upcoming_appointments: list[TaskOut] = field(default_factory=list)
    assigned: list[TaskOut] = field(default_factory=list)
    # How many assigned tasks did not fit under ``ASSIGNED_BUCKET_CAP``
    # and are therefore not rendered.
    assigned_overflow: int = 0
    # Game layer (life-gamification) block. ``stats_config`` is the
    # list of StatConfigOut from ``GET /game/character`` in config
    # order. When ``stats_config`` is empty AND ``xp_error`` is None,
    # the game layer is disabled (``game.enabled = false``) and the
    # ``<XP>`` block is skipped entirely. When ``xp_error`` is set,
    # ``stats_config`` is populated but the per-event fetch failed —
    # the block renders a one-line note instead of the full table.
    # ``xp_by_stat`` is the per-stat aggregate (gained, lost, events,
    # task_events, session_events) for the active overview window.
    stats_config: list[StatConfigOut] = field(default_factory=list)
    xp_by_stat: dict[str, dict[str, int]] = field(default_factory=dict)
    xp_error: Optional[str] = None
    # The list queries whose fetch hit the page cap (``OVERVIEW_MAX_PAGES``).
    # Non-empty means the report's counts are truncated — the report says so.
    truncated_queries: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# De-duplication helpers
# ---------------------------------------------------------------------------


def _filter_journals_by_window(
    items: Iterable[dict],
    date_start: Optional[str],
    date_end: Optional[str],
) -> list[JournalEntryOut]:
    """Parse API response dicts into models, filtering by date window.

    Returns ``JournalEntryOut`` instances.
    """
    start_ts = _parse_date(date_start) if date_start else float("-inf")
    end_ts = _parse_date(date_end) if date_end else float("inf")
    out: list[JournalEntryOut] = []
    for raw in items:
        ref = raw.get("reference_date") or raw.get("date")
        if not ref:
            continue
        ts = _parse_date(ref)
        if ts is None:
            continue
        if ts < start_ts or ts > end_ts:
            continue
        # The wire uses ``type`` for the new API, ``entry_type`` for the old.
        if "type" in raw:
            raw = {**raw, "type": raw["type"]}
        out.append(JournalEntryOut.model_validate(raw))
    return out


def _fetch_all_pages(
    fetch_page: Callable[[int, int], Any],
    page_size: int = OVERVIEW_PAGE_SIZE,
    max_pages: int = OVERVIEW_MAX_PAGES,
) -> tuple[list, bool]:
    """Collect every page of a list endpoint.

    ``fetch_page(offset, limit)`` returns a page object with ``items``
    and ``total``. The API's collection endpoints default to a page
    size of 50, so a single fetch would silently truncate the report;
    every page is fetched explicitly instead.

    The loop stops when the page is empty, when the accumulated count
    reaches ``total``, or when the page cap is reached. A short page is
    only an end signal when the response carries no ``total`` at all:
    a server that clamps ``limit`` below the requested page size
    answers with a short page that is NOT the end of the set, so
    breaking on it would silently drop the rest.

    Returns the items and a flag saying whether the page cap truncated
    the set.
    """
    items: list = []
    offset = 0
    pages = 0
    truncated = False
    while True:
        if pages >= max_pages:
            # The cap: we cannot tell whether more items exist, so the
            # set is reported as truncated rather than silently short.
            truncated = True
            break
        page = fetch_page(offset=offset, limit=page_size)
        page_items = list(page.items)
        items.extend(page_items)
        offset += len(page_items)
        pages += 1
        if not page_items:
            break
        total = getattr(page, "total", None)
        if total is not None:
            if offset >= total:
                break
        elif len(page_items) < page_size:
            # No total to compare against: a short page is the only
            # end signal available.
            break
    return items, truncated


def _query_label(query: dict, kind: str) -> str:
    """A short, human-readable name for one overview list query.

    Used to name the queries whose fetch was truncated by the page cap,
    so the report can say *what* is truncated.
    """
    detail = query.get("type") or query.get("status")
    return f"{kind} ({detail})" if detail else kind


def _parse_date(s: str) -> Optional[float]:
    from datetime import datetime

    if not s:
        return None
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


def _dedupe_journals(
    queries_with_results: list[tuple[dict, list[JournalEntryOut]]],
) -> list[JournalEntryOut]:
    seen: set[str] = set()
    out: list[JournalEntryOut] = []
    for _, journals in queries_with_results:
        for j in journals:
            if j.uid in seen:
                continue
            seen.add(j.uid)
            out.append(j)
    return out


def _dedupe_tasks(
    queries_with_results: list[tuple[dict, list[TaskOut]]],
    include_completed: bool,
) -> tuple[list[TaskOut], int]:
    seen: set[int] = set()
    out: list[TaskOut] = []
    total_returned = 0
    for _, tasks in queries_with_results:
        for t in tasks:
            total_returned += 1
            if t.uid in seen:
                continue
            seen.add(t.uid)
            if not include_completed:
                if t.status.value in ("completed", "canceled"):
                    continue
            out.append(t)
    return out, total_returned


# ---------------------------------------------------------------------------
# Day task buckets
# ---------------------------------------------------------------------------
#
# The day horizon renders the open task list as four labelled buckets,
# each fed by its own query (see ``queries.overview_task_queries``):
#
# - past deadlines      — hard_deadline before today
# - upcoming deadlines  — hard_deadline today .. today+14
# - upcoming appointments — scheduled_start today .. today+14
# - assigned            — assigned_date today or earlier
#
# A task may land in more than one bucket (a task with both a deadline
# and an assignment shows up twice — once per bucket, which is the
# point: each bucket answers a different question). Within a bucket
# the tasks are deduped and completed/canceled tasks are excluded.


def _datetime_sort_key(dt: Optional[datetime]) -> tuple[int, datetime]:
    """Sort key for a datetime field: ascending, nulls last.

    Naive datetimes are read as UTC and aware ones are converted to UTC
    so mixed-offset values never raise on comparison.
    """
    if dt is None:
        return (1, datetime.max.replace(tzinfo=timezone.utc))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (0, dt.astimezone(timezone.utc))


def _sort_assigned_desc(tasks: list[TaskOut]) -> list[TaskOut]:
    """Sort by ``assigned_date`` descending (most recent first).

    Tasks without an assignment sort last (a stable tail), not first —
    a plain ``reverse=True`` sort would push the null group to the top.
    """
    dated = [t for t in tasks if t.assigned_date is not None]
    undated = [t for t in tasks if t.assigned_date is None]
    dated.sort(key=lambda t: t.assigned_date, reverse=True)
    return dated + undated


def _collect_bucket(
    parsed_tasks: list[tuple[dict, list[TaskOut]]],
    matches: Callable[[dict], bool],
    all_tasks: list[TaskOut],
    predicate: Callable[[TaskOut], bool],
) -> list[TaskOut]:
    """Collect the tasks of one day bucket.

    Primary path: the bucket's own query (identified by its shape) is
    matched among the parsed task queries and its results are used
    verbatim — the server already applied the bucket's date filter.

    Fallback path: when the shape matches zero or more than one query
    (query drift, an ambiguous shape), the full open task set is
    filtered by the bucket's date predicate instead. The queries return
    the full open set, so the predicate is exact.

    Completed and canceled tasks are excluded in both paths.
    """
    matched = [tasks for q, tasks in parsed_tasks if matches(q)]
    if len(matched) == 1:
        source = matched[0]
        apply_predicate = False
    else:
        source = all_tasks
        apply_predicate = True
    out: list[TaskOut] = []
    seen: set[str] = set()
    for t in source:
        if t.uid in seen:
            continue
        seen.add(t.uid)
        if t.status.value in ("completed", "canceled"):
            continue
        if apply_predicate and not predicate(t):
            continue
        out.append(t)
    return out


def build_day_task_buckets(
    parsed_tasks: list[tuple[dict, list[TaskOut]]],
    all_tasks: list[TaskOut],
    today: _date,
    window_end: _date,
) -> dict[str, Any]:
    """Build the four day-horizon task buckets.

    Pure function — no I/O. ``parsed_tasks`` is the list of
    ``(query_dict, tasks)`` pairs produced by the task fetches;
    ``all_tasks`` is the de-duplicated open task set (used as the
    fallback source when a bucket's query shape cannot be matched
    unambiguously).

    Returns a dict with the four bucket lists (each sorted) plus the
    ``assigned_overflow`` count (how many assigned tasks did not fit
    under :data:`ASSIGNED_BUCKET_CAP`).
    """
    tz = resolve_timezone()
    horizon_end = today + timedelta(days=queries.UPCOMING_HORIZON_DAYS)
    past_deadline_end = (today - timedelta(days=1)).isoformat()

    def _local_date(dt: Optional[datetime]) -> Optional[_date]:
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(tz).date()

    def _before_today(dt: Optional[datetime]) -> bool:
        d = _local_date(dt)
        return d is not None and d < today

    def _in_horizon(dt: Optional[datetime]) -> bool:
        d = _local_date(dt)
        return d is not None and today <= d <= horizon_end

    past_deadlines = _collect_bucket(
        parsed_tasks,
        lambda q: (
            q.get("hard_deadline_end") == past_deadline_end
            and "hard_deadline_start" not in q
        ),
        all_tasks,
        lambda t: _before_today(t.hard_deadline),
    )
    past_deadlines.sort(key=lambda t: _datetime_sort_key(t.hard_deadline))

    upcoming_deadlines = _collect_bucket(
        parsed_tasks,
        lambda q: "hard_deadline_start" in q and "hard_deadline_end" in q,
        all_tasks,
        lambda t: _in_horizon(t.hard_deadline),
    )
    upcoming_deadlines.sort(key=lambda t: _datetime_sort_key(t.hard_deadline))

    upcoming_appointments = _collect_bucket(
        parsed_tasks,
        lambda q: "scheduled_start_start" in q,
        all_tasks,
        lambda t: _in_horizon(t.scheduled_start),
    )
    upcoming_appointments.sort(key=lambda t: _datetime_sort_key(t.scheduled_start))

    assigned = _collect_bucket(
        parsed_tasks,
        lambda q: "assigned_date_end" in q,
        all_tasks,
        lambda t: t.assigned_date is not None and t.assigned_date <= window_end,
    )
    assigned = _sort_assigned_desc(assigned)
    assigned_overflow = max(0, len(assigned) - ASSIGNED_BUCKET_CAP)
    assigned = assigned[:ASSIGNED_BUCKET_CAP]

    return {
        "past_deadlines": past_deadlines,
        "upcoming_deadlines": upcoming_deadlines,
        "upcoming_appointments": upcoming_appointments,
        "assigned": assigned,
        "assigned_overflow": assigned_overflow,
    }


# ---------------------------------------------------------------------------
# Missing-slot detection
# ---------------------------------------------------------------------------


def aggregate_xp_by_stat(
    events: Iterable[XpEventOut],
    stats_config: list[StatConfigOut],
) -> dict[str, dict[str, int]]:
    """Aggregate XP events into a per-stat rollup.

    Pure function — no I/O, easy to unit-test. Returns a dict keyed by
    stat id with five counters per stat:

    - ``gained``: sum of positive ``delta`` values (always ≥ 0).
    - ``lost``: sum of negative ``delta`` values (always ≤ 0 — the
      caller subtracts ``abs(lost)`` for display).
    - ``events``: total event count.
    - ``task_events``: events with ``source_task_id`` set.
    - ``session_events``: events with ``source_session_id`` set.

    Every stat in ``stats_config`` gets a bucket even if it has zero
    events, so the renderer can iterate the config in order without
    missing-key checks. Events for an unknown stat (not in
    ``stats_config`` — defensive against config drift) are added via
    ``setdefault`` so they appear in the output rather than being
    silently dropped.

    The renderer (``render_xp_block``) handles the noun choice
    ("task"/"tasks", "session"/"sessions", "event"/"events") based on
    which source dominates; aggregation just records the counts.
    """
    by_stat: dict[str, dict[str, int]] = {
        s.id: {
            "gained": 0,
            "lost": 0,
            "events": 0,
            "task_events": 0,
            "session_events": 0,
        }
        for s in stats_config
    }
    for ev in events:
        bucket = by_stat.setdefault(
            ev.stat_id,
            {
                "gained": 0,
                "lost": 0,
                "events": 0,
                "task_events": 0,
                "session_events": 0,
            },
        )
        if ev.kind.value == "gain":
            bucket["gained"] += ev.delta
        else:
            # ``delta`` is negative for losses; summing preserves sign.
            bucket["lost"] += ev.delta
        bucket["events"] += 1
        if ev.source_task_id:
            bucket["task_events"] += 1
        elif ev.source_session_id:
            bucket["session_events"] += 1
        # Reason-source events contribute to ``events`` but neither
        # ``task_events`` nor ``session_events`` — they fall through
        # to the "events" noun in the renderer.
    return by_stat


# ---------------------------------------------------------------------------


def find_missing_slots(
    slots: Iterable[Slot],
    journals: Iterable[JournalEntryOut],
) -> list[Slot]:
    """Return the expected slots that are not filled by any journal.

    A slot is filled by a journal when the journal's type matches the
    slot's type AND the journal's ``date`` falls within the slot's
    ``[date_start, date_end]`` range (inclusive on both ends). Pure
    function — no I/O, easy to unit-test.

    The input slots are assumed unique by ``(type, date_start, date_end)``,
    which is what ``expected_slots`` produces.
    """
    journals_by_type: dict[str, list[date]] = {}
    for j in journals:
        journals_by_type.setdefault(j.type.value, []).append(j.date)

    def _slot_is_filled(s: Slot) -> bool:
        candidates = journals_by_type.get(s.type, [])
        if s.date_start == s.date_end:
            return s.date_start in candidates
        return any(s.date_start <= d <= s.date_end for d in candidates)

    return [s for s in slots if not _slot_is_filled(s)]


# ---------------------------------------------------------------------------
# Markdown rendering
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Journal slot index
# ---------------------------------------------------------------------------
#
# The <JOURNALS> section is a *slot index*, not a content dump: one
# labelled line per expected periodic entry, ``[uid] (N KB)`` when it
# exists and ``[missing — no entry created]`` when it does not. Journal
# content never appears in the overview; the agent reads a journal with
# ``journal_read <uid>`` when it needs the text. This keeps the overview
# small and keeps point-in-time prose (e.g. a morning briefing's task
# list) from sitting next to the live task buckets as if it were
# current.


def _slot_label(slot: Slot, reference_date: _date) -> str:
    """Plain-words label for a slot's index line
    ("Today's journal: [j-r0uq2u]")."""
    y = reference_date.year
    if slot.type == "yearly":
        return f"Yearly journal for {slot.date_start.year}"
    if slot.type == "monthly":
        if slot.date_start.year == y and slot.date_start == reference_date.replace(day=1):
            return f"This month's journal ({slot.date_start.strftime('%B')})"
        return f"Journal for {slot.date_start.strftime('%B %Y')}"
    if slot.type == "briefing":
        return "Today's briefing"
    # daily
    if slot.date_start == reference_date:
        return "Today's journal"
    if slot.date_start == reference_date - timedelta(days=1):
        return "Yesterday's journal"
    return f"Daily journal for {slot.date_start.strftime('%a %Y-%m-%d')}"


def match_journals_to_slots(
    journals: list[JournalEntryOut],
    slots: list[Slot],
) -> tuple[list[tuple[Slot, JournalEntryOut]], list[JournalEntryOut]]:
    """Pair each journal with the slot it fills.

    A journal fills a slot when the types match and the journal's date
    falls in the slot's ``[date_start, date_end]`` (the same rule as
    :func:`find_missing_slots`). Within a type, the newest journal wins
    a slot; journals left over (wrong type, e.g. task journals, or more
    than one journal in a multi-day range) are returned separately for
    the "other entries" section.
    """
    by_type: dict[str, list[JournalEntryOut]] = {}
    for j in journals:
        by_type.setdefault(j.type.value, []).append(j)
    for lst in by_type.values():
        lst.sort(key=lambda e: (e.date, e.uid), reverse=True)
    matched: list[tuple[Slot, JournalEntryOut]] = []
    taken: set[str] = set()
    for s in slots:
        for j in by_type.get(s.type, []):
            if j.uid in taken:
                continue
            if s.date_start <= j.date <= s.date_end:
                matched.append((s, j))
                taken.add(j.uid)
                break
    extra = [j for j in journals if j.uid not in taken]
    extra.sort(key=lambda e: (e.date, e.uid), reverse=True)
    return matched, extra


def _render_journal_index(
    journals: list[JournalEntryOut],
    slots: list[Slot],
    reference_date: _date,
    period: str = queries.Period.DAY,
) -> list[str]:
    """Render the <JOURNALS> slot index as markdown lines."""
    matched, extra = match_journals_to_slots(journals, slots)

    def _line_for(s: Slot) -> str:
        for slot, j in matched:
            if slot is s:
                return f"- {_slot_label(s, reference_date)}: [{j.uid}] ({len(j.content) / 1024:.1f} KB)"
        return f"- {_slot_label(s, reference_date)}: [missing — no entry created]"

    scope_rank = {"yearly": 0, "monthly": 1, "briefing": 2, "daily": 3}
    ordered = sorted(
        slots,
        key=lambda s: (scope_rank.get(s.type, 9), -s.date_start.toordinal()),
    )
    lines = [_line_for(s) for s in ordered]

    # Day horizon: the day-before daily is fetched for context. When it
    # exists it renders as its own labelled line; its absence is not a
    # gap, so no line is shown when it is missing.
    if period == queries.Period.DAY:
        day_before = reference_date - timedelta(days=2)
        for i, j in enumerate(extra):
            if j.type.value == "daily" and j.date == day_before:
                extra.pop(i)
                y_idx = next(
                    (i for i, s in enumerate(ordered)
                     if s.type == "daily" and s.date_start == reference_date - timedelta(days=1)),
                    len(lines),
                )
                lines.insert(
                    y_idx + 1,
                    f"- Day-before-yesterday's journal: [{j.uid}] ({len(j.content) / 1024:.1f} KB)",
                )
                break

    if extra:
        lines.append("")
        lines.append("_Other entries in the response (not expected slots):_")
        for j in extra:
            task = f" task {j.task_id}," if getattr(j, "task_id", None) else ""
            lines.append(
                f"- {j.type.value} entry{task} {j.title or j.date.isoformat()}: [{j.uid}]"
                f" ({len(j.content) / 1024:.1f} KB)"
            )
    return lines


def _compile_report(
    period: str,
    window: dict[str, str],
    journals: list[JournalEntryOut],
    all_tasks: list[TaskOut],
    display_tasks: list[TaskOut],
    total_returned: int,
    today: _date,
    statistics: Optional[StatisticsOut] = None,
    statistics_error: Optional[str] = None,
    missing_slots: Optional[list[Slot]] = None,
    slots: Optional[list[Slot]] = None,
    completed_tasks: Optional[list[TaskOut]] = None,
    total_completed_returned: int = 0,
    appointments: Optional[list[TaskOut]] = None,
    past_deadlines: Optional[list[TaskOut]] = None,
    upcoming_deadlines: Optional[list[TaskOut]] = None,
    upcoming_appointments: Optional[list[TaskOut]] = None,
    assigned: Optional[list[TaskOut]] = None,
    assigned_overflow: int = 0,
    stats_config: Optional[list[StatConfigOut]] = None,
    xp_by_stat: Optional[dict[str, dict[str, int]]] = None,
    xp_error: Optional[str] = None,
    truncated_queries: Optional[list[str]] = None,
) -> str:
    lines: list[str] = []

    lines.append(f"# Status overview: {window['label']}")
    lines.append("")
    lines.append(
        f"_Window: {window['start']} → {window['end']} · "
        f"Direction: {window['direction']} · Today: {today.isoformat()}_"
    )
    if truncated_queries:
        # A truncated fetch is never silent: the counts below are a lower
        # bound, not the whole set.
        lines.append("")
        lines.append(
            "_Truncated: some list queries hit the page cap "
            f"({OVERVIEW_MAX_PAGES} pages) — the counts below are "
            f"truncated. Affected: {', '.join(sorted(set(truncated_queries)))}._"
        )
    lines.append("")

    lines.append("<JOURNALS>")
    if slots is None:
        slots = []
    if not journals and not slots:
        lines.append("_No journals in this window._")
    else:
        lines.extend(_render_journal_index(journals, slots, today, period))
    lines.append("</JOURNALS>")
    lines.append("")

    lines.append("<TASKS>")
    if period == queries.Period.DAY:
        # Day horizon: four labelled buckets, each fed by its own query.
        # A flat, globally-capped task list loses whichever bucket
        # overflows the cap — the buckets are the whole point.
        # The header count is the size of the bucket (the assigned bucket
        # is capped for display, so its count includes the tasks that did
        # not fit — the overflow note below spells that out).
        buckets: list[tuple[str, str, int, list[TaskOut], str]] = [
            ("Past deadlines", "", len(past_deadlines or []), past_deadlines or [], ""),
            (
                "Upcoming deadlines",
                f"today to +{queries.UPCOMING_HORIZON_DAYS}d",
                len(upcoming_deadlines or []),
                upcoming_deadlines or [],
                "",
            ),
            (
                "Upcoming appointments",
                f"today to +{queries.UPCOMING_HORIZON_DAYS}d",
                len(upcoming_appointments or []),
                upcoming_appointments or [],
                "",
            ),
            (
                "Assigned",
                "today or past",
                len(assigned or []) + assigned_overflow,
                assigned or [],
                (
                    f"_+{assigned_overflow} more not shown_"
                    if assigned_overflow > 0 else ""
                ),
            ),
        ]
        for index, (label, scope, count, items, note) in enumerate(buckets):
            if index:
                lines.append("")
            scope_part = f"{scope}, " if scope else ""
            lines.append(f"### {label} ({scope_part}{count})")
            if note:
                lines.append(note)
            if items:
                lines.append(format_task_lines(items))
            else:
                lines.append("_None._")
    elif period == queries.Period.YEAR:
        lines.append("_Task list omitted at the year horizon — too much._")
    elif not all_tasks:
        lines.append("_No tasks match this window._")
    else:
        counts = status_counts(all_tasks)
        lines.append(
            f"_Counts: {format_status_counts(counts)} · "
            f"{len(all_tasks)} total in window._"
        )
        lines.append("")
        lines.append(format_task_lines(display_tasks))
    lines.append("</TASKS>")

    # Appointments block. Always present (no opt-in) so a quick scan of
    # the system always surfaces meetings and appointments with a
    # ``scheduled_start`` in the near future — the gap that let a
    # same-morning meeting slip by unnoticed. Tasks that are ALSO in
    # the ``<TASKS>`` list are deduplicated out of this block (the main
    # list already carries them); only the appointment-only extras land
    # here, sorted by ``scheduled_start``.
    #
    # The day horizon is the exception: its "Upcoming appointments"
    # bucket already carries the same set, so the standalone block
    # would only duplicate it.
    if period != queries.Period.DAY:
        if appointments is None:
            appointments = []
        lines.append("")
        lines.append("<APPOINTMENTS>")
        if not appointments:
            lines.append("_No appointments (scheduled tasks) in the coming days._")
        else:
            lines.append(f"_Tasks with a scheduled start in the near future ({len(appointments)})._")
            lines.append("")
            lines.append(format_task_lines(appointments))
        lines.append("</APPOINTMENTS>")
        lines.append("")

    # Truncation footer. The day horizon renders per-bucket lists with
    # their own cap (the assigned bucket reports its own overflow), so
    # the global cap footer does not apply there.
    if period not in (queries.Period.YEAR, queries.Period.DAY):
        if display_tasks and len(display_tasks) < len(all_tasks):
            lines.append(
                f"_Showing {len(display_tasks)} of {total_returned} tasks. "
                "Use task_search to see the rest._"
            )
        elif total_returned > len(display_tasks):
            lines.append(
                f"_Showing {len(display_tasks)} distinct of {total_returned} returned. "
                "Use task_search to see the rest._"
            )

    # Statistics block. Always present (no opt-in). The stats period
    # is decoupled from the overview period — ``this-week`` by default,
    # configurable via ``--stats-period`` — so a day- or month-overview
    # still shows "what's been happening this week" in focus sessions.
    # A stats-endpoint failure must not kill the report; render an
    # explicit "unavailable" note so the LLM knows the gap is real.
    lines.append("")
    stats_period_label = statistics.period.value if statistics else "this-week"
    lines.append(f"<STATISTICS period=\"{stats_period_label}\">")
    if statistics is not None:
        lines.append(render_statistics_markdown(statistics))
    elif statistics_error is not None:
        lines.append(f"_Stats unavailable for this run: {statistics_error}_")
    else:
        # Defensive: should not happen because we always attempt the
        # fetch, but the LLM should never see a silently empty block.
        lines.append("_Stats unavailable for this run._")
    lines.append("</STATISTICS>")

    # XP (life-gamification) block. Rendered between STATISTICS and
    # COMPLETED_IN_PERIOD so the reading order matches the rationale
    # "summary metrics → gamification metrics → task details". Skipped
    # entirely when the game layer is disabled (``stats_config`` is
    # empty AND there is no error to surface). When the game layer is
    # enabled but ``list_xp_events`` failed, render a one-line note so
    # the LLM knows the absence is a transient transport issue, not a
    # permanent feature gap.
    lines.append("")
    if stats_config:
        lines.append(
            render_xp_block(
                period_label=window["label"],
                stats_config=stats_config,
                by_stat=xp_by_stat or {},
                note=(
                    f"XP unavailable for this run: {xp_error}"
                    if xp_error is not None
                    else None
                ),
            )
        )

    # Completed-in-period block. Renders regardless of period (year
    # included) so the agent always has a "what got done" view of the
    # window. When the window is entirely in the future, the fetch was
    # skipped and this list will be empty — the empty-state note keeps
    # the block present rather than silently absent, so the LLM knows
    # the absence is data, not a missing feature.
    if completed_tasks is None:
        completed_tasks = []
    lines.append("")
    lines.append("<COMPLETED_IN_PERIOD>")
    if not completed_tasks:
        lines.append("_No tasks were completed in this window._")
    else:
        completed_limit = TRUNCATION_COMPLETED_DEFAULTS.get(period, 0)
        display_completed = (
            completed_tasks[:completed_limit] if completed_limit > 0 else completed_tasks
        )
        lines.append(
            f"_Showing {len(display_completed)} of "
            f"{total_completed_returned} completed task(s) in window._"
        )
        lines.append("")
        lines.append(format_task_lines(display_completed))
        if completed_limit > 0 and total_completed_returned > len(display_completed):
            lines.append(
                f"_Showing {len(display_completed)} of "
                f"{total_completed_returned} completed. Use "
                f"`genesis tasks list --status completed "
                f"--completed-at-start <iso> --completed-at-end <iso>` "
                f"(with the window bounds, as ISO 8601 UTC datetimes) "
                f"to see the full list._"
            )
    lines.append("</COMPLETED_IN_PERIOD>")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Default stats-period mapping
# ---------------------------------------------------------------------------


# When ``--stats-period`` is omitted on ``genesis overview``, derive a
# sensible default from the overview period. Rationale:
#
# - day / week → this-week. A day-overview ("what did I do today") and a
#   week-overview ("what's on my plate this week") both want a
#   focus-session rollup for *the current week*, since day-level stats
#   are too thin to be meaningful on their own and week-aligned stats
#   matches the user's "this week so far" mental model.
# - month → this-month. Aligns the stats window with the calendar
#   window the user is reviewing.
# - year → all-time. Year-aligned stats would be the same as all-time
#   for most users (rare to have multiple years of data) and any
#   narrower window loses information at the year horizon.
#
# If the user wants anything else (e.g. ``last-30-days`` inside a
# month-overview), they pass ``--stats-period`` explicitly and it wins.
DEFAULT_STATS_PERIOD: dict[str, str] = {
    queries.Period.DAY: "this-week",
    queries.Period.WEEK: "this-week",
    queries.Period.MONTH: "this-month",
    queries.Period.YEAR: "all-time",
}


def derive_default_stats_period(period: str) -> str:
    """Return the default ``stats_period`` for a given overview period.

    Falls back to ``this-week`` for any unrecognized period — matches
    the server-side default and the legacy behavior so a future period
    added in the wrong place doesn't silently produce unexpected output.
    """
    return DEFAULT_STATS_PERIOD.get(period, "this-week")


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def build_overview(
    client: GenesisClient,
    period: str,
    offset: int = 0,
    reference_date: Optional[str] = None,
    today: Optional[str] = None,
    *,
    stats_period: Optional[str] = None,
    stats_top_n: Optional[int] = None,
    stats_recent_limit: Optional[int] = None,
) -> OverviewResult:
    """Build the composite overview by fetching from the API.

    The statistics block is always included (no opt-in). Its period is
    independent of the overview period: if ``stats_period`` is omitted,
    it's derived from the overview period (``day``/``week`` →
    ``this-week``, ``month`` → ``this-month``, ``year`` →
    ``all-time``) via :func:`derive_default_stats_period`. Pass
    ``stats_period`` explicitly to override.

    A stats fetch failure is recorded on the result but does not raise
    — the journal/task report still renders.

    Raises :class:`GenesisAPIError` on transport errors for journals or
    tasks only (statistics failures are swallowed, see above).
    """
    if reference_date is not None and offset != 0:
        raise ValueError("Provide either 'offset' or 'reference_date', not both.")

    if today is None:
        today = format_local_date()
    today_date = _date.fromisoformat(today)
    window = date_window(period, offset, reference_date, today)

    # Derive the stats period up-front so a single canonical value
    # flows through to the client call, the rendered block tag, and
    # any error message.
    if stats_period is None:
        stats_period = derive_default_stats_period(period)
    include_completed = window["direction"] == queries.Direction.REVIEW

    # Task-type journals are deliberately NOT part of the overview. A
    # task journal is anchored to a task, not to a period: it has no
    # period anchor, and sweeping them into <JOURNALS> would flood the
    # report with per-task notes. The agent finds them through
    # `genesis tasks read <uid>` (the "Linked journals" section) or
    # `genesis journals list --task-id <uid>`. The overview's journal
    # queries are type-filtered, so a task entry never reaches the
    # JournalEntryOut decoding below.
    j_queries = queries.overview_journal_queries(
        period,
        (_date.fromisoformat(window["start"]), _date.fromisoformat(window["end"])),
        today_date,
    )
    t_queries = queries.overview_task_queries(
        period,
        (_date.fromisoformat(window["start"]), _date.fromisoformat(window["end"])),
        today_date,
        window["direction"],
    )

    # Fetch journals, tasks, the stats rollup, and the game-layer gate in
    # ONE parallel batch. These are all independent API calls; running them
    # sequentially meant ~13 round-trips stacked end-to-end (the dominant
    # cost of a day overview). The backend's Radicale is threaded and
    # handles concurrent requests, so fanning them out collapses the wall
    # time to roughly the slowest single call. Results are collected in
    # submission order, so the downstream dedupe/sort logic is unchanged.
    # Per-call failures are tolerated (each returns a sentinel) so one bad
    # query doesn't kill the whole report.

    def _fetch_journal(q: dict) -> tuple[list[dict], bool]:
        page_size = q.get("limit") or OVERVIEW_PAGE_SIZE

        def fetch_page(offset: int, limit: int):
            return client.list_journals(
                type=q.get("type"),
                project_id=q.get("project_id"),
                date_start=q.get("date_start"),
                date_end=q.get("date_end"),
                offset=offset,
                limit=limit,
            )

        try:
            items, truncated = _fetch_all_pages(fetch_page, page_size)
        except GenesisAPIError:
            return [], False
        return [j.model_dump(mode="json") for j in items], truncated

    def _fetch_tasks(q: dict) -> tuple[list[dict], bool]:
        page_size = q.get("limit") or OVERVIEW_PAGE_SIZE

        def fetch_page(offset: int, limit: int):
            return client.list_tasks(
                status=q.get("status"),
                project_id=q.get("project_id"),
                assigned_date_start=q.get("assigned_date_start"),
                assigned_date_end=q.get("assigned_date_end"),
                hard_deadline_start=q.get("hard_deadline_start"),
                hard_deadline_end=q.get("hard_deadline_end"),
                scheduled_start_start=q.get("scheduled_start_start"),
                scheduled_start_end=q.get("scheduled_start_end"),
                completed_at_start=q.get("completed_at_start"),
                completed_at_end=q.get("completed_at_end"),
                include_completed=q.get("include_completed"),
                offset=offset,
                limit=limit,
            )

        try:
            items, truncated = _fetch_all_pages(fetch_page, page_size)
        except GenesisAPIError:
            return [], False
        return [t.model_dump(mode="json") for t in items], truncated

    def _fetch_statistics() -> tuple[Optional[StatisticsOut], Optional[str]]:
        try:
            return client.get_statistics(
                period=stats_period,
                top_n=stats_top_n,
                recent_limit=stats_recent_limit,
            ), None
        except GenesisAPIError as e:
            return None, str(e)

    def _fetch_stats_config() -> list[StatConfigOut]:
        # The game-layer gate: a 403 / any error means the layer is
        # disabled (or transiently down) — return [] so the renderer skips
        # the <XP> block rather than failing the overview.
        try:
            return client.list_stats()
        except GenesisAPIError:
            return []

    n_queries = len(j_queries) + len(t_queries)
    # 10 covers the largest realistic day/week/month query set + the two
    # singleton calls without over-allocating threads.
    with ThreadPoolExecutor(max_workers=max(4, min(10, n_queries + 2))) as _pool:
        _journal_futures = [_pool.submit(_fetch_journal, q) for q in j_queries]
        _task_futures = [_pool.submit(_fetch_tasks, q) for q in t_queries]
        _stats_future = _pool.submit(_fetch_statistics)
        _stats_config_future = _pool.submit(_fetch_stats_config)

    journal_query_results: list[tuple[dict, list[dict]]] = []
    task_query_results: list[tuple[dict, list[dict]]] = []
    # Queries whose fetch hit the page cap: the report says so, so a
    # truncated count is never mistaken for a complete one.
    truncated_queries: list[str] = []
    for q, f in zip(j_queries, _journal_futures):
        items, truncated = f.result()
        journal_query_results.append((q, items))
        if truncated:
            truncated_queries.append(_query_label(q, "journals"))
    for q, f in zip(t_queries, _task_futures):
        items, truncated = f.result()
        task_query_results.append((q, items))
        if truncated:
            truncated_queries.append(_query_label(q, "tasks"))
    statistics, statistics_error = _stats_future.result()
    stats_config: list[StatConfigOut] = _stats_config_future.result()

    # Filter and de-dupe journals.
    filtered_journals = [
        (q, _filter_journals_by_window(items, q.get("date_start"), q.get("date_end")))
        for q, items in journal_query_results
    ]
    all_journals = _dedupe_journals(filtered_journals)
    all_journals.sort(key=lambda j: (j.date, j.created or _date.min), reverse=True)

    # Filter and de-dupe tasks. The API should honor the filters now, but
    # we double-check the inclusion of completed tasks per direction.
    parsed_tasks: list[tuple[dict, list[TaskOut]]] = []
    for q, items in task_query_results:
        try:
            parsed_tasks.append((q, [TaskOut.model_validate(t) for t in items]))
        except Exception:
            parsed_tasks.append((q, []))
    all_tasks, total_returned = _dedupe_tasks(parsed_tasks, include_completed)
    sorted_tasks = sort_tasks_by_priority(all_tasks)

    # The completed-in-period query was already included in
    # ``task_query_results`` (queries.py adds it alongside overdue for
    # every non-future window, and as the sole query for the year
    # horizon). Split it out for the dedicated block, dedupe against
    # the main task list, and sort by ``completed_at`` descending so
    # the most recent completions appear first.
    parsed_completed: list[tuple[dict, list[TaskOut]]] = []
    for q, items in task_query_results:
        if q.get("status") == "completed" and "completed_at_start" in q:
            try:
                parsed_completed.append(
                    (q, [TaskOut.model_validate(t) for t in items])
                )
            except Exception:
                parsed_completed.append((q, []))
    # include_completed=True so the dedup keeps only completed tasks
    # (the query already filters, but be defensive against API drift).
    completed_tasks, total_completed_returned = _dedupe_tasks(
        parsed_completed, True
    )
    completed_tasks.sort(
        key=lambda t: t.completed_at or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )

    # Appointments: the forward-looking view of tasks with a
    # ``scheduled_start`` in the near future. Built from the scheduled-start
    # query's results, deduped *among themselves* (the same appointment can
    # be returned by more than one query at week/month horizon), completed/
    # canceled filtered out, and sorted by ``scheduled_start`` ascending so
    # the nearest appointment is on top. A task that is ALSO due/assigned
    # (and therefore in ``<TASKS>``) still appears here — the appointments
    # block is the dedicated "what's coming up" view, not a residual of the
    # main list.
    parsed_appointments: list[tuple[dict, list[TaskOut]]] = []
    for q, items in task_query_results:
        if q.get("scheduled_start_start"):
            try:
                parsed_appointments.append(
                    (q, [TaskOut.model_validate(t) for t in items])
                )
            except Exception:
                parsed_appointments.append((q, []))
    appointments: list[TaskOut] = []
    seen_appt_uids: set[int] = set()
    done_statuses = ("completed", "canceled")
    for _, appts in parsed_appointments:
        for t in appts:
            if t.uid in seen_appt_uids:
                continue
            seen_appt_uids.add(t.uid)
            if t.status.value in done_statuses:
                continue
            appointments.append(t)
    appointments.sort(
        key=lambda t: (
            t.scheduled_start is None,
            t.scheduled_start
            or datetime.max.replace(tzinfo=timezone.utc),
        )
    )

    # Apply truncation.
    limit = TRUNCATION_DEFAULTS.get(period, 0)
    display_tasks = sorted_tasks[:limit] if limit > 0 else []

    # Day horizon: the task list is rendered as four labelled buckets,
    # each sourced from its own query (past deadlines, upcoming
    # deadlines, upcoming appointments, assigned). Other horizons keep
    # the flat, globally-capped task list and leave the buckets empty.
    past_deadlines: list[TaskOut] = []
    upcoming_deadlines: list[TaskOut] = []
    upcoming_appointments: list[TaskOut] = []
    assigned: list[TaskOut] = []
    assigned_overflow = 0
    if period == queries.Period.DAY:
        buckets = build_day_task_buckets(
            parsed_tasks,
            all_tasks,
            today_date,
            _date.fromisoformat(window["end"]),
        )
        past_deadlines = buckets["past_deadlines"]
        upcoming_deadlines = buckets["upcoming_deadlines"]
        upcoming_appointments = buckets["upcoming_appointments"]
        assigned = buckets["assigned"]
        assigned_overflow = buckets["assigned_overflow"]

    # Statistics + game-layer gate were already fetched in the parallel
    # batch above (``statistics`` / ``statistics_error`` / ``stats_config``).
    # Now fire the XP-events fetch (it depends on ``stats_config`` being
    # non-empty, so it can't join the batch). The wire-format ``since`` /
    # ``until`` are computed from the window's local-tz dates (date-only,
    # no time component) so the agent never has to think about UTC offsets —
    # the CLI converts at the boundary, same convention as ``tasks list``.
    xp_by_stat: dict[str, dict[str, int]] = {}
    xp_error: Optional[str] = None
    xp_events: list = []

    if stats_config:
        # ``since`` is inclusive start-of-day in the window's start
        # date (local TZ), ``until`` is exclusive end-of-day in the
        # window's end date. Converting to UTC ISO 8601 with ``Z``
        # matches the rest of the CLI's wire-format convention. We
        # inline the conversion here (rather than importing
        # ``cli._utc_iso``) to avoid a circular import — ``overview``
        # is imported by ``cli``.
        try:
            from datetime import timezone as _tz
            from .dates import resolve_timezone
            local_tz = resolve_timezone()
            since_dt = datetime.fromisoformat(window["start"]).replace(
                hour=0, minute=0, second=0, microsecond=0, tzinfo=local_tz,
            )
            until_dt = datetime.fromisoformat(window["end"]).replace(
                hour=23, minute=59, second=59, microsecond=999_999, tzinfo=local_tz,
            )
            since_wire = since_dt.astimezone(_tz.utc).isoformat().replace("+00:00", "Z")
            until_wire = until_dt.astimezone(_tz.utc).isoformat().replace("+00:00", "Z")
            xp_events_out = client.list_xp_events(
                since=since_wire,
                until=until_wire,
                limit=500,
            )
            xp_events = xp_events_out.items
        except GenesisAPIError as e:
            xp_error = str(e)
            xp_events = []
        xp_by_stat = aggregate_xp_by_stat(xp_events, stats_config)

    # Expected slots → missing slots. Computed *after* dedup so a journal
    # returned by multiple queries (e.g. today's daily also caught by the
    # "previous day" query) still counts as one fill.
    slots = queries.expected_slots(
        period,
        (_date.fromisoformat(window["start"]), _date.fromisoformat(window["end"])),
        today_date,
    )
    missing_slots = find_missing_slots(slots, all_journals)

    text = _compile_report(
        period, window, all_journals, sorted_tasks, display_tasks, total_returned, today_date,
        statistics=statistics, statistics_error=statistics_error,
        missing_slots=missing_slots,
        slots=slots,
        completed_tasks=completed_tasks,
        total_completed_returned=total_completed_returned,
        appointments=appointments,
        past_deadlines=past_deadlines,
        upcoming_deadlines=upcoming_deadlines,
        upcoming_appointments=upcoming_appointments,
        assigned=assigned,
        assigned_overflow=assigned_overflow,
        stats_config=stats_config,
        xp_by_stat=xp_by_stat,
        xp_error=xp_error,
        truncated_queries=truncated_queries,
    )

    return OverviewResult(
        window=window,
        period=period,
        journals=all_journals,
        tasks=sorted_tasks,
        total_tasks_returned=total_returned,
        statistics=statistics,
        statistics_error=statistics_error,
        markdown=text,
        missing_slots=missing_slots,
        completed_tasks=completed_tasks,
        total_completed_tasks_returned=total_completed_returned,
        appointments=appointments,
        past_deadlines=past_deadlines,
        upcoming_deadlines=upcoming_deadlines,
        upcoming_appointments=upcoming_appointments,
        assigned=assigned,
        assigned_overflow=assigned_overflow,
        stats_config=stats_config,
        xp_by_stat=xp_by_stat,
        xp_error=xp_error,
        truncated_queries=truncated_queries,
    )
