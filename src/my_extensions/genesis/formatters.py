"""Markdown rendering helpers for genesis CLI output.

Four responsibilities:

1. Detail rendering — single task / project / journal blocks.
2. Status sort priority and sort helpers — actionable before terminal.
3. Compact task list rendering and TL;DR counts.
4. Statistics and XP rollup rendering (``genesis stats`` and the
   ``<XP>`` overview block, ``genesis xp show``).

All functions are pure and easy to test.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Iterable, Mapping, Optional

from .dates import (
    format_assigned_date,
    format_for_display,
    format_local_date,
    format_period_label,
)
from .models import Status, TaskOut


# ---------------------------------------------------------------------------
# Status sort priority
# ---------------------------------------------------------------------------


# Lower number = higher priority (sorts first). Actionable before terminal.
STATUS_PRIORITY: dict[str, int] = {
    Status.IN_PROGRESS.value: 0,
    Status.NEEDS_ACTION.value: 1,
    Status.COMPLETED.value: 2,
    Status.CANCELED.value: 3,
}


def status_priority(status: str) -> int:
    return STATUS_PRIORITY.get(status, 99)


# ---------------------------------------------------------------------------
# Duration formatters
# ---------------------------------------------------------------------------


def format_duration(seconds: float) -> str:
    """Format a per-session duration for display.

    Rounds to the nearest unit so a 55m 32s session reads as ``55m`` and
    a 1h 7m 10s session reads as ``1h 7m``. Sessions under a minute
    keep the second-level precision since the rest of the unit would
    round to zero and lose information.

    Examples:
        >>> format_duration(47.0)
        '47s'
        >>> format_duration(1489.0)
        '24m'
        >>> format_duration(4030.0)
        '1h 7m'
    """
    if seconds < 0:
        seconds = 0.0
    total = int(round(seconds))
    if total < 60:
        return f"{total}s"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m"
    hours, mins = divmod(minutes, 60)
    return f"{hours}h {mins}m"


def format_total_seconds(seconds: float) -> str:
    """Format a KPI / aggregate duration — rounded to whole minutes.

    Sub-minute precision is dropped on aggregates; the user reads ``3h
    42m``, not ``3h 42m 10.4s``. Matches the verbal convention for
    describing weekly/monthly totals.
    """
    if seconds < 0:
        seconds = 0.0
    return _format_minutes(int(round(seconds / 60)))


def format_total_minutes(minutes: float) -> str:
    """Format a KPI / aggregate duration that's already in minutes.

    Same output shape as :func:`format_total_seconds` — we just skip
    the seconds-to-minutes conversion. Use this when the wire already
    gives you minutes (the KPI block after the server-side swap from
    seconds to minutes; the daily rollup which has always been in
    minutes).
    """
    if minutes < 0:
        minutes = 0.0
    return _format_minutes(int(round(minutes)))


def _format_minutes(total_minutes: int) -> str:
    """Render a whole-minute count as ``Xm`` or ``Xh Ym``. Shared."""
    if total_minutes < 60:
        return f"{total_minutes}m"
    hours, mins = divmod(total_minutes, 60)
    return f"{hours}h {mins}m"


# ---------------------------------------------------------------------------
# Sort helpers
# ---------------------------------------------------------------------------


def sort_tasks_by_priority(tasks: list[TaskOut]) -> list[TaskOut]:
    """Sort tasks: hard_deadline ASC → assigned_date ASC → status priority.

    Stable chained comparator (no packed composite key, to sidestep float
    precision issues with multiplied timestamps). Nulls sort last in each
    level.
    """
    return sorted(
        tasks,
        key=lambda t: (
            1 if t.hard_deadline is None else 0,
            t.hard_deadline or datetime.max.replace(tzinfo=timezone.utc),
            1 if t.assigned_date is None else 0,
            t.assigned_date or date.max,
            status_priority(t.status.value),
        ),
    )


def sort_tasks_by_field(
    tasks: list[TaskOut],
    field: str,
    order: str = "asc",
) -> list[TaskOut]:
    """Sort tasks by a single named field. Nulls always sort last, regardless of order."""
    if field == "status":
        non_null = sorted(tasks, key=lambda t: status_priority(t.status.value))
        null = [t for t in tasks if t not in non_null]
        out = non_null + null
        if order == "desc":
            out = list(reversed(non_null)) + null
        return out
    if field == "title":
        non_null = sorted(tasks, key=lambda t: t.title)
        null = []
    else:
        def key(t: TaskOut):
            v = getattr(t, field, None)
            if v is None:
                return None
            if isinstance(v, datetime):
                return v.isoformat()
            if isinstance(v, date):
                return v.isoformat()
            return str(v)

        non_null = sorted([t for t in tasks if key(t) is not None], key=key)
        null = [t for t in tasks if key(t) is None]

    if order == "desc":
        non_null = list(reversed(non_null))
    return non_null + null


# ---------------------------------------------------------------------------
# Overdue counting
# ---------------------------------------------------------------------------


def count_overdue(tasks: Iterable[TaskOut], today: date) -> int:
    """Count tasks with a hard_deadline in the past that are not closed."""
    count = 0
    for t in tasks:
        if t.hard_deadline is None:
            continue
        if t.status in (Status.COMPLETED, Status.CANCELED):
            continue
        deadline_date = t.hard_deadline.date()
        if deadline_date < today:
            count += 1
    return count


# ---------------------------------------------------------------------------
# Status counts (TL;DR)
# ---------------------------------------------------------------------------


def status_counts(tasks: Iterable[TaskOut]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for t in tasks:
        key = t.status.value
        counts[key] = counts.get(key, 0) + 1
    return counts


def format_status_counts(counts: dict[str, int]) -> str:
    """Render a status-counts dict as a human-readable TL;DR."""
    order = [
        Status.NEEDS_ACTION.value,
        Status.IN_PROGRESS.value,
        Status.COMPLETED.value,
        Status.CANCELED.value,
    ]
    parts: list[str] = []
    for s in order:
        if counts.get(s):
            parts.append(f"{counts[s]} {s}")
    # Any unknown statuses at the end.
    for s, n in counts.items():
        if s not in order:
            parts.append(f"{n} {s}")
    return ", ".join(parts) or "0 tasks"


# ---------------------------------------------------------------------------
# Compact task list rendering
# ---------------------------------------------------------------------------


def format_recurrence_rule(
    frequency: str | Any,
    interval: int,
) -> str:
    """Render a recurrence rule as ``<frequency> every <interval>``.

    ``frequency`` may be a string or a ``RecurrenceFrequency`` enum. The
    task and series renderers share this helper so the rule wording
    cannot drift between the occurrence view and the series view.
    """
    value = getattr(frequency, "value", frequency)
    return f"{value} every {interval}"


def format_recurrence_rule_compact(
    frequency: str | Any,
    interval: int,
) -> str:
    """Render a recurrence rule in the compact ``<frequency>/<interval>`` form."""
    value = getattr(frequency, "value", frequency)
    return f"{value}/{interval}"


def format_tag_suffix(tags: Optional[Iterable[str]]) -> str:
    """Render a tag list as a line suffix: `` [tags: a, b]``.

    An entity with no tags renders no suffix at all — the absence of
    tags is not a fact worth a line.
    """
    values = list(tags or [])
    if not values:
        return ""
    return f" [tags: {', '.join(values)}]"


def format_backlog_suffix(backlog: Any) -> str:
    """Render a backlog designation as a line suffix.

    `` [backlog: se · states: planned, pr-open]`` for a designation
    with states, `` [backlog: se]`` for one without. An entity with no
    designation renders no suffix at all.
    """
    if backlog is None:
        return ""
    states = list(getattr(backlog, "states", None) or [])
    kind = getattr(backlog, "type", "")
    if states:
        return f" [backlog: {kind} · states: {', '.join(states)}]"
    return f" [backlog: {kind}]"


def format_task_line(t: TaskOut) -> str:
    """Render one task as a single-line summary.

    The leading ``[Task ID: <uid>]`` label is intentional — agents
    parsing list output need to know what kind of object each ID
    refers to without inferring it from context (the surrounding
    command name can be ambiguous after the data flows into a
    follow-up turn). The label lives INSIDE the brackets so the
    bracketed token reads as a single unambiguous reference, not as
    something that resembles a markdown checkbox or a stray
    punctuation pattern.

    The tags ride at the end of the line: a task's backlog state is
    one of its tags (``state:planned``), and the line has to show it
    for a scan to find the stage.
    """
    flags: list[str] = []
    if t.assigned_date:
        flags.append(f"assigned: {format_assigned_date(t.assigned_date)}")
    if t.hard_deadline:
        flags.append(f"deadline: {format_for_display(t.hard_deadline)}")
    if t.scheduled_start:
        flags.append(f"scheduled: {format_for_display(t.scheduled_start)}")
    recurrence_suffix = ""
    if t.recurrence is not None:
        recurrence = t.recurrence
        recurrence_suffix = (
            f" [series {recurrence.series_uid} · "
            f"{recurrence.frequency.value} · {recurrence.role} · "
            f"N={recurrence.materialized_future_count}]"
        )
    project_suffix = f" [project:{t.project_id}]" if t.project_id else ""
    tag_suffix = format_tag_suffix(getattr(t, "tags", None))
    date_str = f"  — {' · '.join(flags)}" if flags else ""
    return (
        f"[Task ID: {t.uid}] **{t.status.value}** {t.title}"
        f"{date_str}{recurrence_suffix}{project_suffix}{tag_suffix}"
    )


def format_task_lines(tasks: Iterable[TaskOut]) -> str:
    return "\n".join(format_task_line(t) for t in tasks)


# ---------------------------------------------------------------------------
# Filter conditions (what was searched for)
# ---------------------------------------------------------------------------


#: The filter keys that describe *narrowing conditions* — the ones a
#: reader needs to see to understand why a result set looks the way it
#: does. Sort / order / offset / limit are page state, not conditions;
#: they stay in the pagination footer.
FILTER_CONDITION_KEYS: tuple[str, ...] = (
    "status",
    "project_id",
    "search_query",
    "include_completed",
    "assigned_date_start",
    "assigned_date_end",
    "hard_deadline_start",
    "hard_deadline_end",
    "scheduled_start_start",
    "scheduled_start_end",
    "completed_at_start",
    "completed_at_end",
    "query_logic",
    "tag",
    "has_project",
    "has_series",
    "is_backlog",
    "backlog_type",
)


#: The filter keys whose value is a tri-state boolean.
#:
#: The presence filters (``--has-project/--no-project``,
#: ``--has-series/--no-series``) and the backlog filter
#: (``--is-backlog/--no-is-backlog``) have three states: absent
#: (``None``), the positive one (``True``) and the negative one
#: (``False``). For these keys ``False`` is a narrowing value — "keep
#: the tasks that are NOT linked to a project" — so it must be stated
#: in the filter line, not dropped as if the filter were off.
TRISTATE_FILTER_KEYS: tuple[str, ...] = (
    "has_project",
    "has_series",
    "is_backlog",
)


def _is_active(key: str, value: Any) -> bool:
    """Whether one filter entry narrows anything.

    ``None`` and an empty string never do. A plain ``False`` does not
    either — a switch that is off narrows nothing. The tri-state
    filters are the exception: their ``False`` is the negative choice,
    and it narrows.
    """
    if value is None or value == "":
        return False
    if value is False and key not in TRISTATE_FILTER_KEYS:
        return False
    return True


def active_filters(filters: Mapping[str, Any]) -> dict[str, Any]:
    """The filters that are actually set.

    Entries whose value is ``None`` or an empty string are dropped —
    they narrow nothing, so echoing them would only add noise. A
    ``False`` is dropped too, except for the tri-state filters, where
    it is the negative choice and does narrow (see
    :data:`TRISTATE_FILTER_KEYS`). Insertion order is preserved.
    """
    return {k: v for k, v in filters.items() if _is_active(k, v)}


def active_filter_parts(filters: Mapping[str, Any]) -> list[str]:
    """The ``key=value`` parts of the filters that are actually set.

    Same skip rule as :func:`active_filters` — ``None`` and ``""`` are
    left out, and so is a ``False`` that is not one of the tri-state
    filters. The header line and the pagination footer share this
    helper so they can never disagree about which filters are active.
    """
    return [f"{k}={v}" for k, v in active_filters(filters).items()]


def filter_conditions(filters: Mapping[str, Any]) -> dict[str, Any]:
    """The narrowing conditions out of ``filters``.

    Drops the page / sort state (``sort_by``, ``order``, ``limit``,
    ``offset``) and the conditions that are not set, so the result
    states only *what was searched for*.
    """
    return {
        k: v
        for k, v in active_filters(filters).items()
        if k in FILTER_CONDITION_KEYS
    }


def filter_header(filters: Mapping[str, Any]) -> str:
    """Render the up-front "what was searched for" line.

    A list command that returns nothing is ambiguous on its own: the
    reader cannot tell "there is nothing" from "your filter hid
    everything". The header states the conditions that were actually
    applied, in the same ``key=value`` shape the pagination footer
    uses, so a parser written for the footer parses this too.

    Returns an empty string when no filter is set at all (nothing to
    state), so the caller can skip the line entirely.

    Example output::

        _Filters: status=needs-action, project_id=p-1, search_query=invoice._
    """
    parts = active_filter_parts(filters)
    if not parts:
        return ""
    return f"_Filters: {', '.join(parts)}._"


def _has_narrowing_condition(conditions: Mapping[str, Any]) -> bool:
    """Whether any of the given conditions actually narrows the result set.

    ``status=all`` is a sentinel that *disables* the status filter, so
    it does not count as a narrowing condition. The tri-state filters
    count even when their value is ``False``: the negative choice
    narrows too.
    """
    for k, v in conditions.items():
        if not _is_active(k, v):
            continue
        if k == "status" and v == "all":
            continue
        return True
    return False


def empty_result_message(
    kind: str,
    *,
    total: int,
    conditions: Mapping[str, Any],
) -> str:
    """The plain-English verdict for an empty result page.

    ``conditions`` is the narrowing-conditions mapping (status,
    project, search query, date bounds — the values that shape the
    result set), *not* the full footer filter mapping: a caller that
    passed sort/order/page state would get a false "the filters
    excluded everything" verdict.

    Three cases, because they are three different facts and only the
    first one is "your filter hid everything":

    - the filter excluded everything (``total == 0`` and something
      narrowed) — ``No <kind> matches these filter conditions.``;
    - the page is past the end (``total > 0`` but this page is empty) —
      the tasks exist, the reader just asked for the wrong window;
    - nothing narrowed at all (``total == 0``, no condition set) — the
      list itself is empty.

    The filter *values* are not repeated here: they are stated by the
    header line above and the pagination footer below.
    """
    if total > 0:
        return (
            f"No {kind}s on this page — {total} {kind}(s) match the filter "
            "conditions; retry with --offset 0."
        )
    if _has_narrowing_condition(conditions):
        return f"No {kind} matches these filter conditions."
    return f"No {kind} found — the {kind} list is empty."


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

    Agents need four things to know what to do next: how many items
    they got, how many exist in total, whether more pages are
    available, and what filter is currently applied. The format uses
    ``key=value`` pairs so a downstream parser can extract them
    without parsing prose.

    ``filters`` is an optional mapping from filter name to value.
    Entries whose value is ``None``, empty string, or ``False`` are
    skipped so the footer doesn't echo every parameter (only the ones
    actually narrowing the result set).

    The footer is rendered even when ``rendered == 0`` because the
    agent still needs to know *which* filter produced the empty
    result set. The caller is expected to emit its own empty-result
    marker before this footer (see :func:`empty_result_message`).

    Example output (populated)::

        \\n_Showing 20 of 401 total (limit=20, offset=0, has more=yes,
        status=needs-action, project_id=p-abc)._

    Example output (empty)::

        \\n_Showing 0 of 0 total (limit=20, offset=0, has more=no,
        status=in-progress, project_id=p-abc)._
    """
    has_more = "yes" if offset + limit < total else "no"
    parts: list[str] = [
        f"limit={limit}",
        f"offset={offset}",
        f"has more={has_more}",
    ]
    parts.extend(active_filter_parts(filters or {}))
    return f"\n_Showing {rendered} of {total} total ({', '.join(parts)})._"


# ---------------------------------------------------------------------------
# Single-line summaries for journal / project / time-log list output.
# Same shape as format_task_line: leading ``<Type> ID:`` label so agents
# never have to guess what kind of object a bracketed ID refers to.
# ---------------------------------------------------------------------------


def format_activity_event_line(e: Any) -> str:
    """Render one activity event as a single line.

    The kind comes first: a reader scans the log for what kind of
    record it is (``progress``, ``note``, ``created``,
    ``status_changed``) before the text. The timestamp follows, so
    two records of the same kind are still tellable apart.
    """
    kind = getattr(e, "kind", "")
    kind_value = getattr(kind, "value", kind)
    stamp = getattr(e, "occurred_at", None)
    when = f" · {format_for_display(stamp)}" if stamp is not None else ""
    text = getattr(e, "text", "")
    return f"**{kind_value}**{when} — {text}"


def format_journal_line(j) -> str:
    """Render one journal entry as a single-line summary.

    Same rationale as :func:`format_task_line`: the type label lives
    INSIDE the brackets so the bracketed token reads as a single
    unambiguous reference.

    For periodic entries, the period label (computed from
    ``reference_date``) replaces the bare ``date`` in the summary so the
    agent sees "Week of Jan 12 – Jan 18, 2026" rather than the
    creation-day date that may not match the period anchor.

    A linked entry carries a trailing ``[task: <uid>]`` marker (the
    same bracketed-suffix convention as ``format_task_line``'s
    ``[project:<uid>]``): without it a task journal in a list output is
    indistinguishable from any other journal.
    """
    title = j.title or f"({j.type.value} {j.date})"
    label = format_period_label(j.type.value, j.reference_date, fallback_date=j.date)
    task_suffix = f" [task: {j.task_id}]" if j.task_id else ""
    return f"[Journal ID: {j.uid}] **{j.type.value}** {label} — {title}{task_suffix}"


def format_project_line(p) -> str:
    """Render one project as a single-line summary.

    The backlog designation and the tags ride at the end of the line:
    a project's designation is what says which pipeline it belongs to.
    """
    dates = " · ".join(filter(None, [
        f"start {p.start_date}" if p.start_date else "",
        f"due {p.deadline}" if p.deadline else "",
    ]))
    meta = f"  _({dates})_" if dates else ""
    backlog = format_backlog_suffix(getattr(p, "backlog", None))
    tags = format_tag_suffix(getattr(p, "tags", None))
    return f"[Project ID: {p.uid}] **{p.status.value}** {p.name}{meta}{backlog}{tags}"


def format_contact_line(c) -> str:
    """Render one contact as a single-line summary.

    Dense enough to scan: uid, name, organization, first phone, first
    email. The uid is the follow-up handle for ``contacts read``.
    """
    parts: list[str] = []
    if c.organization:
        parts.append(c.organization)
    if c.phones:
        parts.append(c.phones[0])
    if c.emails:
        parts.append(c.emails[0])
    meta = f" — {' · '.join(parts)}" if parts else ""
    return f"[Contact ID: {c.uid}] {c.name}{meta}"


def format_time_log_line(entry) -> str:
    """Render one time-log entry as a single-line summary.

    Always appends the category badge (``· <category>``) — ``other``
    is shown too because it's the explicit tag for sessions the user
    chose not to classify, not a missing-data marker. Suppressing it
    would hide a deliberate choice.
    """
    return (
        f"[Time Log ID: {entry.uid}] **{entry.status.value}** "
        f"{entry.label} · {entry.category.value} ({entry.mode.value}) "
        f"— {format_for_display(entry.start)}"
    )


# ---------------------------------------------------------------------------
# Detail rendering (single task / project / journal)
# ---------------------------------------------------------------------------

#: The text rendered in place of a task's description when it has none.
#:
#: It lives here, in the formatter, and only here: the machine read
#: (``genesis tasks read <uid> --description``) prints the raw body and
#: never this phrase, so a read → update round-trip can never write the
#: sentinel into a task's description.
NO_DESCRIPTION_SENTINEL = "this task does not have a description"


def format_task_detail(
    t: TaskOut,
    journals: Optional[Iterable[Any]] = None,
    *,
    journals_error: Optional[str] = None,
    journals_total: Optional[int] = None,
    events: Optional[Iterable[Any]] = None,
    events_error: Optional[str] = None,
    events_total: Optional[int] = None,
) -> str:
    """Render a single task with all metadata.

    The description is rendered as a labelled ``**description:**`` block
    that sits between the title header and the metadata trailer, using
    the same ``**label:** value`` convention as the trailer. The body is
    printed verbatim (multi-paragraph bodies keep their blank lines).

    A task with no description renders the block explicitly, so the
    absence of a description is never ambiguous to a reader (or to an
    agent) parsing the block.

    ``journals`` is the list of journal entries linked to this task
    (the ``task``-type entries whose ``task_id`` points at it). When it
    is given, a ``## Linked journals`` section is rendered after the
    metadata trailer — one line per entry, reusing
    :func:`format_journal_line` so the journal ids are unambiguous. An
    empty list renders an explicit empty state (the absence of linked
    journals is data, not a missing feature). ``journals_total`` is the
    server's total count; when it exceeds the number of entries
    rendered, the section says so, so a truncated list is never read as
    a complete one.

    ``journals_error`` is set when the linked-journals fetch failed. The
    section then renders the failure inline and the task block is still
    printed — the task is the payload, the journals are an enrichment.

    The tags ride in the metadata trailer: the backlog state of a task
    is one of its tags (``state:planned``), so the trailer says which
    stage the task is in.

    ``events`` is the task's activity log (ADR-048): what happened to
    it, in order, newest first. When it is given, a ``## Activity``
    section is rendered after the metadata trailer — one line per
    event, with its kind and its timestamp. An empty list renders an
    explicit empty state, and ``events_total`` says so when the
    rendered page is shorter than the whole log.

    ``events_error`` is set when the activity fetch failed: the section
    renders the failure inline and the task block is still printed.

    Passing neither ``journals`` nor ``journals_error`` renders the
    block exactly as before (no section at all). The same holds for
    the events.
    """
    lines: list[str] = [f"# Task {t.uid}: {t.title}"]
    lines.append("")
    if t.description:
        lines.append(f"**description:** {t.description}")
    else:
        lines.append(f"**description:** {NO_DESCRIPTION_SENTINEL}")
    meta: list[str] = []
    meta.append(f"**status:** {t.status.value}")
    if t.recurrence is not None:
        recurrence = t.recurrence
        occurrence = (
            recurrence.occurrence_date.isoformat()
            if recurrence.occurrence_date is not None
            else "—"
        )
        index = (
            str(recurrence.recurrence_index)
            if recurrence.recurrence_index is not None
            else "—"
        )
        meta.append(
            f"**recurrence:** series {recurrence.series_uid} · "
            f"{format_recurrence_rule(recurrence.frequency, recurrence.interval)} · "
            f"anchor {recurrence.anchor.value} · role {recurrence.role} · "
            f"horizon {recurrence.materialized_future_count} · "
            f"occurrence {occurrence} (index {index}) · "
            f"series start {recurrence.start_date.isoformat()}"
        )
    if t.assigned_date:
        meta.append(f"**assigned:** {format_assigned_date(t.assigned_date)}")
    if t.hard_deadline:
        meta.append(f"**deadline:** {format_for_display(t.hard_deadline)}")
    if t.scheduled_start:
        meta.append(f"**scheduled:** {format_for_display(t.scheduled_start)}")
    if t.duration_minutes:
        meta.append(f"**duration:** {t.duration_minutes}min")
    if t.priority is not None:
        meta.append(f"**priority:** {t.priority}")
    if t.project_id:
        meta.append(f"**project:** {t.project_id}")
    tags = list(getattr(t, "tags", None) or [])
    if tags:
        meta.append(f"**tags:** {', '.join(tags)}")
    if t.completed_at:
        meta.append(f"**completed_at:** {format_for_display(t.completed_at)}")
    if meta:
        lines.append("")
        lines.append("  \n".join(meta))
    if journals is not None or journals_error is not None:
        lines.append("")
        lines.append("## Linked journals")
        lines.append("")
        if journals_error is not None:
            lines.append(f"_Linked journals unavailable: {journals_error}_")
        else:
            entries = list(journals or [])
            if not entries:
                lines.append("_No journals linked to this task._")
            else:
                for j in entries:
                    lines.append(f"- {format_journal_line(j)}")
                if journals_total is not None and journals_total > len(entries):
                    lines.append("")
                    lines.append(
                        f"_Showing {len(entries)} of {journals_total} linked journals._"
                    )
    if events is not None or events_error is not None:
        lines.append("")
        lines.append("## Activity")
        lines.append("")
        if events_error is not None:
            lines.append(f"_Activity unavailable: {events_error}_")
        else:
            entries = list(events or [])
            if not entries:
                lines.append("_No activity recorded on this task._")
            else:
                for e in entries:
                    lines.append(f"- {format_activity_event_line(e)}")
                if events_total is not None and events_total > len(entries):
                    lines.append("")
                    lines.append(
                        f"_Showing {len(entries)} of {events_total} activity events._"
                    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Statistics rendering (used by both `genesis stats` and the overview block)
# ---------------------------------------------------------------------------


def render_statistics_markdown(out) -> str:
    """Render the full statistics rollup as markdown.

    Used by ``genesis stats`` and embedded verbatim into the
    ``<STATISTICS>`` block of ``genesis overview``. Same shape in both
    contexts so the agent sees identical content regardless of which
    command it ran.

    The output is structured so the LLM can both scan the KPIs (top of
    block) and parse the per-session detail (bottom). A small footer
    line reminds the reader that the same content is available via the
    dedicated ``genesis stats`` command if they want to filter or
    re-fetch with different parameters.
    """
    from datetime import datetime as _dt

    lines: list[str] = []

    lines.append(f"# Statistics — {out.period.value}")
    lines.append("")

    # --- KPIs -----------------------------------------------------------
    lines.append("## KPIs")
    lines.append("")
    lines.append(f"- **Total focus time:** {format_total_minutes(out.kpis.total_minutes)}")
    lines.append(f"- **Sessions completed:** {out.kpis.session_count}")
    lines.append(
        f"- **Average per session:** {format_total_minutes(out.kpis.avg_minutes)}"
    )
    lines.append(f"- **Tasks touched:** {out.kpis.tasks_touched}")
    # Per-category breakdown. Skip categories with zero minutes — a
    # always-every-category list would just be noise for any period
    # where the user hasn't tagged sessions. ``other`` follows the same
    # rule; if it's the only non-zero bucket, it'll be the only entry
    # here, which is the honest signal.
    nonzero_cats = [
        (cat.value, mins)
        for cat, mins in sorted(
            out.kpis.minutes_by_category.items(), key=lambda kv: kv[0].value
        )
        if mins and mins > 0
    ]
    if nonzero_cats:
        parts = [f"{cat} {format_total_minutes(secs)}" for cat, secs in nonzero_cats]
        lines.append(f"- **By category:** {' · '.join(parts)}")
    lines.append("")

    # --- Daily activity ------------------------------------------------
    lines.append("## Daily activity")
    lines.append("")
    if not out.daily:
        lines.append("_No daily activity in this period._")
    else:
        lines.append("| Day | Minutes |")
        lines.append("| --- | ---: |")
        for p in out.daily:
            # ``DailyPoint.day`` is normally a floating calendar date, but
            # use the display helper as well for a defensive tz-aware value.
            day_str = format_local_date(p.day)
            # ``p.minutes`` is already in minutes (always has been).
            lines.append(f"| {day_str} | {format_total_minutes(p.minutes)} |")
            # Per-day breakdown. Skip entirely if the day's only
            # category is zero or ``other`` (no useful signal beyond
            # the row total) — the row already tells the LLM the total.
            nonzero_day = [
                (cat.value, format_total_minutes(mins))
                for cat, mins in sorted(
                    p.minutes_by_category.items(), key=lambda kv: kv[0].value
                )
                if mins and mins > 0
            ]
            # If every non-zero bucket is ``other``, the row total is
            # already the answer; skip the breakdown to avoid noise.
            if nonzero_day and any(cat != "other" for cat, _ in nonzero_day):
                lines.append(
                    f"  ↳ {' · '.join(f'{cat} {m}' for cat, m in nonzero_day)}"
                )
    lines.append("")

    # --- By task -------------------------------------------------------
    lines.append("## Top tasks by time")
    lines.append("")
    if not out.by_task:
        lines.append("_No task-tagged sessions in this period._")
    else:
        lines.append("| Task | Sessions | Total | Avg |")
        lines.append("| --- | ---: | ---: | ---: |")
        for bt in out.by_task:
            lines.append(
                f"| {bt.title} | {bt.count} | "
                f"{format_total_seconds(bt.total_seconds)} | "
                f"{format_total_seconds(bt.avg_seconds)} |"
            )
    lines.append("")

    # --- By category ---------------------------------------------------
    # Always emitted (per user: ``other`` is a real tag, not a missing
    # data marker). Zeros are shown too — the row gives a complete
    # picture of every category in one place.
    lines.append("## By category")
    lines.append("")
    if not out.by_category:
        lines.append("_No category data in this period._")
    else:
        lines.append("| Category | Sessions | Total |")
        lines.append("| --- | ---: | ---: |")
        # Server returns rows in insertion order; sort alphabetically
        # by category for stable display.
        for bc in sorted(out.by_category, key=lambda x: x.category.value):
            lines.append(
                f"| {bc.category.value} | {bc.count} | "
                f"{format_total_seconds(bc.total_seconds)} |"
            )
    lines.append("")

    # --- Recent sessions ----------------------------------------------
    # Note: the wire ``RecentSessionOut`` doesn't carry a category
    # field. We deliberately don't backfill from the daily/category
    # rollups because a recent session can land on a different day
    # than the latest by-category snapshot — backfilling would risk
    # showing the wrong category. If the user wants per-session
    # category they can ``time_log read <uid>`` which does carry it.
    lines.append("## Recent sessions")
    lines.append("")
    if not out.recent:
        lines.append("_No recent sessions in this period._")
    else:
        for r in out.recent:
            # ``start`` is a datetime; render in the user's local TZ for
            # readability. ``format_for_display`` already does the
            # right thing for tz-aware datetimes.
            when = format_for_display(r.start) if isinstance(r.start, _dt) else str(r.start)
            title = r.task_title or r.label
            line = (
                f"- {when} — **{title}** "
                f"({r.mode.value}, {format_duration(r.duration_seconds)}) "
                f"`[{r.uid}]`"
            )
            lines.append(line)
    lines.append("")

    lines.append(
        f"_Source: GET /productivity/statistics?period={out.period.value} — "
        "re-run via `genesis stats` for different parameters._"
    )

    return "\n".join(lines)

# ---------------------------------------------------------------------------
# XP block rendering (used by `genesis overview`)
# ---------------------------------------------------------------------------


# Unicode minus (U+2212) — matches the rest of the CLI's signed-number
# convention so the loss total inside the parenthetical reads
# ``(−5 loss, …)`` rather than the ambiguous ASCII hyphen-minus.
_UNICODE_MINUS = "\u2212"


def xp_signed(value: int) -> str:
    """Render a signed integer with ``+`` / ``−`` (U+2212) prefix.

    Zero is ``+0`` (net XP of zero is positive framing — the user did
    no damage). Negative values render as ``−N`` with the proper
    minus glyph.

    Public because the XP command module renders event deltas with the
    same convention — one renderer, one glyph.
    """
    if value >= 0:
        return f"+{value}"
    return f"{_UNICODE_MINUS}{abs(value)}"


def _xp_event_noun(task_count: int, session_count: int, total_count: int) -> str:
    """Pick the right singular / plural noun for a stat's event count.

    - All task-sourced → ``task`` / ``tasks``
    - All session-sourced → ``session`` / ``sessions``
    - Mixed / all reason-based → ``event`` / ``events``

    ``total_count`` is the sum of task + session + reason events for
    that stat; the function picks based on which dominates the
    distribution and falls back to ``events`` on a tie. Pure — easy
    to unit-test.
    """
    if total_count == 0:
        return "events"
    if task_count > session_count:
        return "task" if task_count == 1 else "tasks"
    if session_count > task_count:
        return "session" if session_count == 1 else "sessions"
    # Tie or all reason-source events (counts of task/session both 0).
    return "event" if total_count == 1 else "events"


def render_xp_block(
    *,
    period_label: str,
    stats_config: list,  # list[StatConfigOut] — typed loosely to avoid an import cycle
    by_stat: dict[str, dict[str, int]],
    note: Optional[str] = None,
) -> str:
    """Render the ``<XP>`` overview block.

    Lists every stat from ``stats_config`` (in config order, NOT event
    frequency) with its net XP, loss total, and event count. Stats
    with no events render as ``+0`` so the user can see "no
    movement" rather than missing data.

    ``by_stat`` maps stat id → ``{"gained", "lost", "events",
    "task_events", "session_events"}`` — the per-stat aggregate
    produced by :func:`my_extensions.genesis.overview.aggregate_xp_by_stat`.
    Defensive ``setdefault`` keeps stats absent from the dict (e.g. a
    brand-new stat the agent just unlocked) from raising.

    ``note`` (optional) replaces the body with a single italic line —
    used when ``list_xp_events`` failed but the game layer is enabled.
    The block wrapper still renders so the LLM knows the absence is
    data, not a missing feature.

    Example output::

        <XP period="Week of 2026-01-13 → 2026-01-19">
        - Discipline: +30 (−0 loss, 3 events)
        - Vitality: +12 (−0 loss, 2 sessions)
        - Knowledge: +10 (−0 loss, 1 task)
        - Charisma: +0
        - Courage: +0
        </XP>
    """
    lines: list[str] = []
    lines.append(f'<XP period="{period_label}">')

    if note is not None:
        # Failure-mode note. The game layer is enabled (otherwise the
        # caller would have skipped the block entirely) but the
        # ``list_xp_events`` fetch failed. Surface the reason inline
        # so the LLM knows it's a transient transport issue, not a
        # permanent feature gap.
        lines.append(f"_{note}")
    else:
        for stat in stats_config:
            bucket = by_stat.get(
                stat.id,
                {"gained": 0, "lost": 0, "events": 0,
                 "task_events": 0, "session_events": 0},
            )
            gained = bucket.get("gained", 0)
            lost = bucket.get("lost", 0)  # negative number or 0
            net = gained + lost  # signed
            loss_total = abs(lost)
            events = bucket.get("events", 0)
            task_events = bucket.get("task_events", 0)
            session_events = bucket.get("session_events", 0)
            # Net XP (gains minus losses) with ``+`` / ``−`` prefix.
            net_str = xp_signed(net)
            # Loss total always shown as ``(−X loss, M noun)`` even
            # when zero — the user wants to see "no damage" rather
            # than wonder whether loss tracking exists.
            loss_str = f"{_UNICODE_MINUS}{loss_total}"
            noun = _xp_event_noun(task_events, session_events, events)
            lines.append(
                f"- {stat.id}: {net_str} "
                f"({loss_str} loss, {events} {noun})"
            )

    lines.append("</XP>")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Stats-period XP window (``genesis stats``)
# ---------------------------------------------------------------------------


def render_stats_xp_section(
    *,
    period_label: str,
    window: dict[str, str],
    stats_config: list,  # list[StatConfigOut]
    by_stat: dict[str, dict[str, int]],
    note: Optional[str] = None,
) -> str:
    """Render the ``## XP`` section of ``genesis stats``.

    One line per stat (config order; a stat with no events in the
    period renders ``+0`` so "no movement" is visible, not missing):

    ``- <stat>: +30 net (−5 loss, 7 events)``

    ``by_stat`` is the per-stat aggregate produced by
    :func:`my_extensions.genesis.overview.aggregate_xp_by_stat`.

    ``note`` replaces the per-stat lines with a single italic line —
    used when the XP fetch failed while the game layer is enabled.
    The section wrapper (``## XP`` + the dig-in pointer) still renders
    so the reader knows the absence is data, not a missing feature.

    The pointer line names the exact ``genesis xp list`` command for
    the period: ``--since`` is the window's first day, ``--until`` is
    its last covered day (that flag applies end-of-day itself). The
    ``all-time`` period has no ``--since``.
    """
    lines: list[str] = []
    label = window.get("label") if window else None
    lines.append(f"## XP ({period_label}{(' — ' + label) if label else ''})")
    lines.append("")

    if note is not None:
        lines.append(f"_{note}_")
    else:
        for stat in stats_config:
            bucket = by_stat.get(
                stat.id,
                {"gained": 0, "lost": 0, "events": 0,
                 "task_events": 0, "session_events": 0},
            )
            gained = bucket.get("gained", 0)
            lost = bucket.get("lost", 0)
            net = gained + lost
            events = bucket.get("events", 0)
            lines.append(
                f"- {stat.id}: {xp_signed(net)} net "
                f"({_UNICODE_MINUS}{abs(lost)} loss, {events} events)"
            )
    lines.append("")

    last = window.get("last")
    if last is None:
        pointer = "Dig in: `genesis xp list` with the period's date bounds."
    elif window.get("start") is not None:
        pointer = (
            "Dig in: `genesis xp list --since "
            f"{window['start']} --until {last}` "
            "for the individual events of this period."
        )
    else:
        pointer = (
            f"Dig in: `genesis xp list --until {last}` "
            "for the individual events of this period."
        )
    lines.append(pointer)
    lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# XP level summary (``genesis xp show``)
# ---------------------------------------------------------------------------


def render_xp_show_markdown(
    state,  # CharacterStateOut
    curve,  # list[XpCurvePointOut]
) -> str:
    """Render the ``genesis xp show`` report.

    One line per stat (character order — the server's config order),
    then the total, then a one-line level threshold from the fetched
    curve so a reader can detect level-ups between runs without
    recomputing from events:

    ``# XP — current levels``
    ``- discipline: level 4 (Steady) — 150 XP, 100 to next``
    ``- vitality: level 10 (Unstoppable) — 1620 XP``
    ``Total: 1850 XP``
    ``Next level: Level 5 at 250 cumulative XP (level 6 at 390).``

    The curve is fetched from the server (``GET /game/curve``), never
    hardcoded. If the curve is missing or malformed, the report still
    renders: per-stat progress falls back to the server's
    ``xp_to_next`` and the threshold line says the curve is
    unavailable.
    """
    lines: list[str] = []
    lines.append("# XP — current levels")
    lines.append("")

    # Per-stat lines, in the order the server sent them.
    for p in state.progress:
        line = f"- {p.id}: level {p.level}"
        if p.label:
            line += f" ({p.label})"
        line += f" — {p.xp} XP"
        if p.xp_to_next is not None:
            line += f", {p.xp_to_next} to next"
        lines.append(line)

    total = sum(p.xp for p in state.progress)
    lines.append("")
    lines.append(f"Total: {total} XP")

    # Threshold line from the fetched curve.
    if curve:
        sorted_curve = sorted(curve, key=lambda c: c.level)
        if sorted_curve:
            first = sorted_curve[0]
            # Current level = the highest threshold the total reaches.
            reached_level = first.level
            for c in sorted_curve:
                if total >= c.cumulative_xp:
                    reached_level = c.level
            max_level = sorted_curve[-1].level
            if reached_level < max_level:
                next_point = None
                for c in sorted_curve:
                    if c.level == reached_level + 1:
                        next_point = c
                        break
                if next_point is not None:
                    after = None
                    for c in sorted_curve:
                        if c.level == reached_level + 2:
                            after = c
                            break
                    tail = (
                        f" (level {after.level} at {after.cumulative_xp})"
                        if after is not None
                        else ""
                    )
                    lines.append(
                        f"Next level: Level {next_point.level} at "
                        f"{next_point.cumulative_xp} cumulative XP{tail}."
                    )
            else:
                lines.append(
                    f"Max level ({max_level}) reached at "
                    f"{sorted_curve[-1].cumulative_xp} cumulative XP."
                )
    else:
        lines.append("_Level curve unavailable for this run._")

    return "\n".join(lines)
