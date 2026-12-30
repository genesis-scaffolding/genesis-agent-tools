"""Tests for my_extensions.genesis.formatters."""

from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from my_extensions.genesis.dates import (
    reset_timezone_cache,
)
from my_extensions.genesis.formatters import (
    NO_DESCRIPTION_SENTINEL,
    active_filter_parts,
    active_filters,
    empty_result_message,
    filter_conditions,
    filter_header,
    format_journal_line,
    format_project_line,
    format_recurrence_rule,
    format_status_counts,
    format_task_detail,
    format_task_line,
    format_task_lines,
    format_time_log_line,
    pagination_footer,
    sort_tasks_by_field,
    sort_tasks_by_priority,
    status_counts,
    status_priority,
)
from my_extensions.genesis.models import Status, TaskOut


@pytest.fixture(autouse=True)
def _fixed_tz(monkeypatch):
    monkeypatch.setenv("GENESIS_TIMEZONE", "America/Los_Angeles")
    reset_timezone_cache()
    yield
    reset_timezone_cache()


def _make_task(
    uid: str = "t1",
    title: str = "Sample",
    *,
    assigned_date: date | None = None,
    hard_deadline: datetime | None = None,
    scheduled_start: datetime | None = None,
    status: Status = Status.NEEDS_ACTION,
    project_id: str | None = None,
    description: str | None = None,
    duration_minutes: int | None = None,
    priority: int | None = None,
    completed_at: datetime | None = None,
) -> TaskOut:
    return TaskOut(
        uid=uid,
        title=title,
        description=description,
        status=status,
        assigned_date=assigned_date,
        hard_deadline=hard_deadline,
        scheduled_start=scheduled_start,
        duration_minutes=duration_minutes,
        priority=priority,
        project_id=project_id,
        completed_at=completed_at,
    )


# ---------------------------------------------------------------------------
# Status priority
# ---------------------------------------------------------------------------


def test_status_priority_actionable_before_terminal():
    assert status_priority(Status.IN_PROGRESS.value) < status_priority(Status.NEEDS_ACTION.value)
    assert status_priority(Status.NEEDS_ACTION.value) < status_priority(Status.COMPLETED.value)
    assert status_priority(Status.COMPLETED.value) < status_priority(Status.CANCELED.value)


def test_status_priority_unknown_status_high_number():
    assert status_priority("bogus") == 99


# ---------------------------------------------------------------------------
# Sort
# ---------------------------------------------------------------------------


def test_sort_tasks_by_priority_deadline_first():
    a = _make_task("a", hard_deadline=datetime(2026, 1, 20, tzinfo=timezone.utc))
    b = _make_task("b", hard_deadline=datetime(2026, 1, 15, tzinfo=timezone.utc))
    c = _make_task("c", hard_deadline=datetime(2026, 1, 25, tzinfo=timezone.utc))
    out = sort_tasks_by_priority([a, b, c])
    assert [t.uid for t in out] == ["b", "a", "c"]


def test_sort_tasks_by_priority_null_deadline_last():
    a = _make_task("a", hard_deadline=None, assigned_date=date(2026, 1, 10))
    b = _make_task("b", hard_deadline=datetime(2026, 1, 15, tzinfo=timezone.utc))
    out = sort_tasks_by_priority([a, b])
    assert [t.uid for t in out] == ["b", "a"]


def test_sort_tasks_by_priority_breaks_on_status():
    # Same deadline + assigned_date, in_progress sorts before needs-action.
    a = _make_task("a", status=Status.NEEDS_ACTION)
    b = _make_task("b", status=Status.IN_PROGRESS)
    out = sort_tasks_by_priority([a, b])
    assert [t.uid for t in out] == ["b", "a"]


def test_sort_tasks_by_field_title_asc():
    a = _make_task("a", title="zebra")
    b = _make_task("b", title="alpha")
    out = sort_tasks_by_field([a, b], "title", "asc")
    assert [t.title for t in out] == ["alpha", "zebra"]


def test_sort_tasks_by_field_nulls_last_regardless_of_order():
    a = _make_task("a", hard_deadline=datetime(2026, 1, 20, tzinfo=timezone.utc))
    b = _make_task("b", hard_deadline=None)
    # Both directions: nulls still last.
    asc = sort_tasks_by_field([a, b], "hard_deadline", "asc")
    desc = sort_tasks_by_field([a, b], "hard_deadline", "desc")
    assert [t.uid for t in asc] == ["a", "b"]
    assert [t.uid for t in desc] == ["a", "b"]


# ---------------------------------------------------------------------------
# Status counts
# ---------------------------------------------------------------------------


def test_status_counts_basic():
    tasks = [
        _make_task("a", status=Status.NEEDS_ACTION),
        _make_task("b", status=Status.NEEDS_ACTION),
        _make_task("c", status=Status.IN_PROGRESS),
    ]
    counts = status_counts(tasks)
    assert counts == {"needs-action": 2, "in-progress": 1}


def test_format_status_counts_orders_actionable_first():
    out = format_status_counts(
        {"completed": 3, "needs-action": 5, "in-progress": 1, "canceled": 2}
    )
    # needs-action, in-progress, completed, canceled — the canonical order.
    assert out == "5 needs-action, 1 in-progress, 3 completed, 2 canceled"


def test_format_status_counts_empty():
    assert format_status_counts({}) == "0 tasks"


# ---------------------------------------------------------------------------
# format_task_line / format_task_lines / format_task_detail
# ---------------------------------------------------------------------------


def test_format_task_line_minimal():
    t = _make_task(uid="abc", title="Write", status=Status.NEEDS_ACTION)
    assert format_task_line(t) == "[Task ID: abc] **needs-action** Write"


def test_format_task_line_includes_task_id_label():
    """The leading ``[Task ID: <uid>]`` label is required so agents parsing
    list output know what kind of object each ID belongs to. The label
    lives INSIDE the brackets so the bracketed token reads as a single
    unambiguous reference, not as a markdown-checkbox-looking pattern."""
    t = _make_task(uid="abc", title="Write")
    line = format_task_line(t)
    assert line.startswith("[Task ID: abc]")
    # The brackets must contain the label, not be a bare-id wrapper.
    assert "Task ID: abc" in line
    assert "[abc]" not in line  # bare bracket would be ambiguous


def test_format_task_line_with_assigned_date():
    t = _make_task(uid="abc", title="Write", assigned_date=date(2026, 1, 15))
    assert "assigned: 2026-01-15" in format_task_line(t)


def test_format_task_line_with_deadline_uses_local_tz_label():
    # 2026-01-20 23:59 UTC = 2026-01-20 15:59 PST (UTC-8 in winter).
    t = _make_task(
        uid="abc",
        title="Write",
        hard_deadline=datetime(2026, 1, 20, 23, 59, 0, tzinfo=timezone.utc),
    )
    line = format_task_line(t)
    assert "deadline: 2026-01-20 15:59 PST" in line


def test_format_task_line_with_project():
    t = _make_task(uid="abc", title="Write", project_id="proj-1")
    assert "[project:proj-1]" in format_task_line(t)


def test_format_task_lines_joins_with_newline():
    tasks = [_make_task("a"), _make_task("b")]
    out = format_task_lines(tasks)
    assert "\n".join(line for line in out.split("\n") if line).count("\n") == 1


def test_format_recurrence_rule_is_shared_by_task_and_series_renderers():
    assert format_recurrence_rule("monthly", 1) == "monthly every 1"
    assert format_recurrence_rule("weekly", 2) == "weekly every 2"


def test_format_task_line_marks_a_recurrence_occurrence():
    from my_extensions.genesis.models import TaskRecurrenceOut

    t = _make_task(uid="abc", title="Pay rent")
    t.recurrence = TaskRecurrenceOut(
        series_uid="r-abc",
        frequency="monthly",
        interval=1,
        anchor="assigned_date",
        start_date=date(2026, 11, 21),
        end_date=None,
        occurrence_date=date(2026, 11, 21),
        recurrence_index=0,
        materialized_future_count=4,
        active=True,
        role="current",
    )
    line = format_task_line(t)
    assert "[series r-abc · monthly · current · N=4]" in line


def test_format_task_detail_includes_the_recurrence_trailer():
    from my_extensions.genesis.models import TaskRecurrenceOut

    t = _make_task(uid="abc", title="Pay rent")
    t.recurrence = TaskRecurrenceOut(
        series_uid="r-abc",
        frequency="monthly",
        interval=1,
        anchor="assigned_date",
        start_date=date(2026, 11, 21),
        end_date=None,
        occurrence_date=date(2026, 11, 21),
        recurrence_index=0,
        materialized_future_count=4,
        active=True,
        role="current",
    )
    detail = format_task_detail(t)
    assert (
        "**recurrence:** series r-abc · monthly every 1 · "
        "anchor assigned_date · role current · horizon 4 · "
        "occurrence 2026-11-21 (index 0) · series start 2026-11-21"
    ) in detail


# ---------------------------------------------------------------------------
# Journal / project / time-log single-line formatters
# ---------------------------------------------------------------------------


def test_format_journal_line_uses_journal_id_label():
    """Same rationale as format_task_line: agents need to know what kind
    of object each bracketed ID refers to without inferring from context."""
    from my_extensions.genesis.models import JournalEntryOut, EntryType

    j = JournalEntryOut(
        uid="j-abc",
        type=EntryType.DAILY,
        date="2026-09-05",
        title="Weight Lifting Session",
        content="Did stuff.",
    )
    line = format_journal_line(j)
    assert line.startswith("[Journal ID: j-abc]")
    assert "**daily**" in line
    assert "Weight Lifting Session" in line


def test_format_journal_line_marks_a_linked_task():
    """A linked journal carries a trailing ``[task: <uid>]`` marker — the
    same bracketed-suffix convention as the task line's ``[project:…]``.
    Without it a task journal in a list is indistinguishable from any
    other journal."""
    from my_extensions.genesis.models import JournalEntryOut, EntryType

    j = JournalEntryOut(
        uid="j-abc",
        type=EntryType.TASK,
        date="2026-11-10",
        title="Shipped the CLI patch",
        content="Worked on the thing.",
        task_id="t-abc",
    )
    line = format_journal_line(j)
    assert line.startswith("[Journal ID: j-abc]")
    assert "**task**" in line
    assert "Shipped the CLI patch" in line
    assert line.endswith(" [task: t-abc]")


def test_format_journal_line_omits_the_marker_when_unlinked():
    """An unlinked entry gets no task marker."""
    from my_extensions.genesis.models import JournalEntryOut, EntryType

    j = JournalEntryOut(
        uid="j-abc",
        type=EntryType.DAILY,
        date="2026-09-05",
        title="Weight Lifting Session",
        content="Did stuff.",
    )
    line = format_journal_line(j)
    assert "[task:" not in line


def test_format_project_line_uses_project_id_label():
    from my_extensions.genesis.models import ProjectOut, Status

    p = ProjectOut(
        uid="proj-1",
        name="House photos",
        status=Status.NEEDS_ACTION,
    )
    line = format_project_line(p)
    assert line.startswith("[Project ID: proj-1]")
    assert "**needs-action**" in line
    assert "House photos" in line


def test_format_project_line_includes_dates_when_present():
    from my_extensions.genesis.models import ProjectOut, Status

    p = ProjectOut(
        uid="proj-1",
        name="House photos",
        status=Status.NEEDS_ACTION,
        start_date="2026-01-01",
        deadline="2026-12-31",
    )
    line = format_project_line(p)
    assert "start 2026-01-01" in line
    assert "due 2026-12-31" in line


def test_format_time_log_line_uses_time_log_id_label():
    from datetime import datetime, timezone
    from my_extensions.genesis.models import Status, TimeLogEntryOut, TimeLogMode

    e = TimeLogEntryOut(
        uid="tl-1",
        label="Writing",
        mode=TimeLogMode.COUNTDOWN,
        status=Status.IN_PROGRESS,
        start=datetime(2026, 9, 8, 16, 0, tzinfo=timezone.utc),
    )
    line = format_time_log_line(e)
    assert line.startswith("[Time Log ID: tl-1]")
    assert "**in-progress**" in line
    assert "Writing" in line
    assert "(countdown)" in line
    # The wire value is 16:00 UTC; the pinned local timezone is PDT in
    # September.
    assert "— 2026-09-08 09:00 PDT" in line
    assert "2026-09-08T16:00:00+00:00" not in line


# ---------------------------------------------------------------------------
# Filter conditions (the header line) and the empty-result verdict
# ---------------------------------------------------------------------------


def test_active_filter_parts_skips_unset_values():
    """Only the filters that are actually set become ``key=value`` parts.

    ``None``, ``""`` and ``False`` narrow nothing, so they are dropped
    — the header must not echo every parameter.
    """
    parts = active_filter_parts(
        {
            "status": "needs-action",
            "project_id": "p-1",
            "search_query": None,
            "include_completed": False,
            "sort_by": "",
        }
    )
    assert parts == ["status=needs-action", "project_id=p-1"]


def test_active_filters_drops_the_unset_entries():
    filters = active_filters({"status": "all", "project_id": None, "order": ""})
    assert filters == {"status": "all"}


def test_active_filters_keeps_the_negative_tri_state_choice():
    """``--no-project`` narrows; the filter line must say so.

    The tri-state filters have three states: absent (``None``), the
    positive one (``True``) and the negative one (``False``). For them
    ``False`` is a narrowing value, not "the filter is off".
    """
    filters = active_filters(
        {"has_project": False, "has_series": False, "is_backlog": False}
    )
    assert filters == {
        "has_project": False,
        "has_series": False,
        "is_backlog": False,
    }


def test_active_filters_drops_an_absent_tri_state_filter():
    """Absent is absent: only the explicit negative survives."""
    filters = active_filters({"has_project": None, "has_series": True})
    assert filters == {"has_series": True}


def test_filter_header_states_the_negative_tri_state_choice():
    """The header line says what was searched for, narrowing value and all."""
    line = filter_header({"status": "open", "has_project": False})
    assert line == "_Filters: status=open, has_project=False._"


def test_filter_header_states_the_negative_backlog_choice():
    line = filter_header({"status": "all", "is_backlog": False})
    assert "is_backlog=False" in line


def test_filter_conditions_keeps_the_negative_tri_state_choice():
    """The JSON ``filters`` object carries the narrowing value too."""
    conditions = filter_conditions({"status": "open", "has_series": False})
    assert conditions == {"status": "open", "has_series": False}


def test_empty_result_message_counts_the_negative_choice_as_a_narrowing_condition():
    """``--no-project`` hid the tasks: the verdict says the filters did."""
    message = empty_result_message(
        "task",
        total=0,
        conditions={"status": "open", "has_project": False},
    )
    assert message == "No task matches these filter conditions."


def test_filter_conditions_drops_the_page_and_sort_state():
    """The header states narrowing conditions only — sort / order / page
    state belong to the pagination footer."""
    conditions = filter_conditions(
        {
            "status": "needs-action",
            "sort_by": "hard_deadline",
            "order": "asc",
            "project_id": None,
        }
    )
    assert conditions == {"status": "needs-action"}


def test_filter_header_renders_key_value_pairs():
    """The header uses the same ``key=value`` shape as the footer, so a
    parser written for the footer parses it too."""
    line = filter_header({"status": "needs-action", "project_id": "p-1"})
    assert line == "_Filters: status=needs-action, project_id=p-1._"


def test_filter_header_is_empty_when_no_filter_is_set():
    """Nothing to state → no line at all."""
    assert filter_header({}) == ""
    assert filter_header({"status": None, "project_id": ""}) == ""


def test_empty_result_message_says_no_task_matches_when_the_filter_excludes_everything():
    """Case A — the filters hid everything. This is the headline wording."""
    msg = empty_result_message(
        "task", total=0, conditions={"status": "needs-action"}
    )
    assert msg == "No task matches these filter conditions."


def test_empty_result_message_says_the_page_is_past_the_end():
    """Case B — the tasks exist, this page is just empty. It must NOT
    claim that no task matches."""
    msg = empty_result_message(
        "task", total=3, conditions={"status": "needs-action"}
    )
    assert "No task matches" not in msg
    assert "No tasks on this page" in msg
    assert "3 task(s)" in msg
    assert "retry with --offset 0" in msg


def test_empty_result_message_says_the_list_is_empty_when_nothing_narrowed():
    """Case C — ``status=all`` and nothing else: no filter was applied,
    so the list itself is empty."""
    msg = empty_result_message("task", total=0, conditions={"status": "all"})
    assert msg == "No task found — the task list is empty."


# ---------------------------------------------------------------------------
# Pagination footer
# ---------------------------------------------------------------------------


def test_pagination_footer_shows_limit_offset_total_and_has_more():
    line = pagination_footer(rendered=20, total=140, offset=40, limit=20)
    # Structured key=value so a downstream parser can extract them.
    assert "limit=20" in line
    assert "offset=40" in line
    assert "of 140 total" in line
    assert "has more=yes" in line


def test_pagination_footer_marks_has_more_no_when_complete():
    line = pagination_footer(rendered=20, total=20, offset=0, limit=20)
    assert "has more=no" in line


def test_pagination_footer_handles_partial_last_page():
    # 50 items, offset 30, limit 30 → 20 returned, 0 more
    line = pagination_footer(rendered=20, total=50, offset=30, limit=30)
    assert "of 50 total" in line
    assert "limit=30" in line
    assert "offset=30" in line
    assert "has more=no" in line


def test_pagination_footer_shows_active_filters():
    """Filters passed via the ``filters`` kwarg are rendered as
    ``key=value`` pairs after the pagination block. ``None``,
    empty-string, and ``False`` entries are skipped so the footer
    doesn't echo every parameter."""
    line = pagination_footer(
        rendered=20, total=140, offset=0, limit=30,
        filters={
            "status": "needs-action",
            "project_id": "p-abc",
            "search_query": None,        # skipped
            "include_completed": False,  # skipped
            "sort_by": "hard_deadline",
        },
    )
    assert "status=needs-action" in line
    assert "project_id=p-abc" in line
    assert "sort_by=hard_deadline" in line
    assert "search_query" not in line
    assert "include_completed" not in line


def test_pagination_footer_renders_even_when_no_items():
    """When the result set is empty, the agent still needs to know
    which filter produced the empty set. The caller is expected to
    emit its own empty-result marker (see ``empty_result_message``);
    this footer just adds the pagination + filter context."""
    line = pagination_footer(
        rendered=0, total=0, offset=0, limit=30,
        filters={"status": "in-progress", "project_id": "p-abc"},
    )
    assert "Showing 0 of 0 total" in line
    assert "has more=no" in line
    assert "status=in-progress" in line
    assert "project_id=p-abc" in line


def test_format_task_detail_includes_all_metadata():
    t = _make_task(
        uid="abc",
        title="Write",
        status=Status.IN_PROGRESS,
        assigned_date=date(2026, 1, 15),
        hard_deadline=datetime(2026, 1, 20, 23, 59, tzinfo=timezone.utc),
        project_id="proj-1",
        duration_minutes=60,
        priority=5,
    )
    detail = format_task_detail(t)
    assert "# Task abc: Write" in detail
    assert "**status:** in-progress" in detail
    assert "**assigned:** 2026-01-15" in detail
    assert "**deadline:**" in detail
    assert "**duration:** 60min" in detail
    assert "**priority:** 5" in detail
    assert "**project:** proj-1" in detail


def test_format_task_detail_with_description():
    t = _make_task(uid="abc", title="Write", description="A long body of markdown.")
    detail = format_task_detail(t)
    assert "A long body of markdown." in detail


def test_format_task_detail_labels_the_description():
    """The description sits in a labelled ``**description:**`` block.

    An unlabelled paragraph was ambiguous: an empty description and a
    missing description looked identical.
    """
    t = _make_task(uid="abc", title="Write", description="A long body of markdown.")
    detail = format_task_detail(t)
    assert "**description:** A long body of markdown." in detail


def test_format_task_detail_without_a_description_says_so():
    """An absent description renders explicitly, not as a missing block."""
    t = _make_task(uid="abc", title="Write")
    detail = format_task_detail(t)
    assert f"**description:** {NO_DESCRIPTION_SENTINEL}" in detail


def test_format_task_detail_keeps_a_multi_paragraph_description_verbatim():
    """The body is printed verbatim — blank lines and all."""
    t = _make_task(
        uid="abc",
        title="Write",
        description="First line.\n\nSecond paragraph.",
    )
    detail = format_task_detail(t)
    assert "**description:** First line.\n\nSecond paragraph." in detail


# ---------------------------------------------------------------------------
# Task detail: the linked-journals section
# ---------------------------------------------------------------------------


def _make_journal(
    uid: str = "j-abc",
    *,
    title: str = "Shipped the CLI patch",
    task_id: str | None = "t-abc",
):
    from my_extensions.genesis.models import EntryType, JournalEntryOut

    return JournalEntryOut(
        uid=uid,
        type=EntryType.TASK,
        date=date(2026, 11, 10),
        title=title,
        content="Worked on the thing.",
        task_id=task_id,
    )


def test_format_task_detail_renders_the_linked_journals_section():
    """The section lists the linked entries, one per line, with the
    journal id unambiguous."""
    t = _make_task(uid="t-abc", title="Ship it")
    detail = format_task_detail(t, journals=[_make_journal()])
    assert "## Linked journals" in detail
    assert "- [Journal ID: j-abc] **task**" in detail
    assert "Shipped the CLI patch" in detail


def test_format_task_detail_linked_journals_empty_state():
    """An empty list renders an explicit empty state — the absence of
    linked journals is data, not a missing feature."""
    t = _make_task(uid="t-abc", title="Ship it")
    detail = format_task_detail(t, journals=[])
    assert "## Linked journals" in detail
    assert "_No journals linked to this task._" in detail


def test_format_task_detail_without_the_journals_argument_is_unchanged():
    """No ``journals`` argument → no section at all (the pre-existing
    output shape)."""
    t = _make_task(uid="abc", title="Write")
    detail = format_task_detail(t)
    assert "## Linked journals" not in detail
    assert detail == format_task_detail(t, journals=None)


def test_format_task_detail_linked_journals_reports_a_truncated_list():
    """A truncated list says so — a partial list must never read as a
    complete one."""
    t = _make_task(uid="t-abc", title="Ship it")
    detail = format_task_detail(
        t, journals=[_make_journal()], journals_total=42
    )
    assert "_Showing 1 of 42 linked journals._" in detail


def test_format_task_detail_linked_journals_error_is_inline():
    """A failed journals fetch degrades the section, not the block."""
    t = _make_task(uid="t-abc", title="Ship it")
    detail = format_task_detail(t, journals_error="connection refused")
    assert "## Linked journals" in detail
    assert "_Linked journals unavailable: connection refused_" in detail
    assert "# Task t-abc: Ship it" in detail