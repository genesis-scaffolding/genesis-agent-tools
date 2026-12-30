"""Tests for my_extensions.genesis.models."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
from pydantic import ValidationError

from my_extensions.genesis.models import (
    ActivityEvent,
    ActivityEventAppendKind,
    ActivityEventKind,
    ActivityEventListOut,
    BacklogSpec,
    ByCategory,
    ContactUpdateIn,
    EntryType,
    JournalEntryCreateIn,
    JournalEntryOut,
    JournalEntryUpdateIn,
    ProjectCreateIn,
    ProjectOut,
    ProjectUpdateIn,
    RecurrenceAnchor,
    RecurrenceFrequency,
    RecurrenceIn,
    RecurrenceSeriesListOut,
    RecurrenceSeriesOut,
    RecurrenceSeriesUpdateIn,
    StatisticsOut,
    StatisticsPeriod,
    Status,
    TaskCreateIn,
    TaskListOut,
    TaskOut,
    TaskUpdateIn,
    TimeLogCategory,
    TimeLogEntryOut,
    TimeLogMode,
    TokenOut,
)


def test_status_enum_has_four_values():
    assert {s.value for s in Status} == {
        "needs-action",
        "in-progress",
        "completed",
        "canceled",
    }


def test_entry_type_enum_includes_misc_not_general():
    assert EntryType.MISC.value == "misc"
    assert "general" not in {e.value for e in EntryType}


def test_entry_type_enum_includes_task():
    """The wire has a ``task`` entry type (a journal entry attached to a
    task). Without it, every task-type entry from the server raises a
    pydantic ValidationError in the CLI."""
    assert EntryType.TASK.value == "task"
    assert "task" in {e.value for e in EntryType}


def test_entry_type_task_sits_between_project_and_misc():
    """The enum order mirrors the wire order (…, project, task, misc)."""
    values = [e.value for e in EntryType]
    assert values.index("project") < values.index("task") < values.index("misc")


def test_time_log_mode_enum():
    assert {m.value for m in TimeLogMode} == {"countdown", "countup"}


def test_task_create_in_minimal():
    body = TaskCreateIn(title="Write report")
    assert body.title == "Write report"
    assert body.status == Status.NEEDS_ACTION  # Default.


def test_task_create_in_rejects_extra_fields_via_parent():
    # _TaskFields does not forbid extras; only UpdateIn models do.
    body = TaskCreateIn(title="x", priority=5)
    assert body.priority == 5


def test_task_update_in_partial():
    upd = TaskUpdateIn(status=Status.IN_PROGRESS)
    assert upd.status == Status.IN_PROGRESS
    assert upd.title is None
    # No field the user did not supply is set: under the API's patch
    # convention a null in the body clears the field.
    assert upd.model_fields_set == {"status"}


def test_task_update_in_forbids_unknown_fields():
    with pytest.raises(ValidationError):
        TaskUpdateIn(unknown_field="x")  # type: ignore[call-arg]


def test_task_update_in_carries_a_deliberate_clear_as_an_explicit_null():
    """A clear is an explicit null on the field — not a ``clear_*`` flag."""
    upd = TaskUpdateIn(assigned_date=None)
    assert upd.model_fields_set == {"assigned_date"}
    assert upd.model_dump(mode="json", exclude_unset=True) == {
        "assigned_date": None
    }


def test_task_update_in_has_no_clear_flags():
    """The ``clear_*`` request fields are gone from the API."""
    with pytest.raises(ValidationError):
        TaskUpdateIn(clear_assigned_date=True)  # type: ignore[call-arg]


def test_task_out_parses_full_payload():
    payload = {
        "uid": "abc-123",
        "title": "Write report",
        "description": "long markdown body",
        "status": "needs-action",
        "assigned_date": "2026-01-15",
        "hard_deadline": "2026-01-20T23:59:59Z",
        "scheduled_start": None,
        "duration_minutes": 60,
        "priority": 5,
        "project_id": "proj-1",
        "completed_at": None,
        "created": "2026-01-10T12:00:00Z",
        "modified": "2026-01-12T13:00:00Z",
    }
    task = TaskOut(**payload)
    assert task.uid == "abc-123"
    assert task.status == Status.NEEDS_ACTION
    assert task.assigned_date == date(2026, 1, 15)
    assert task.hard_deadline == datetime(2026, 1, 20, 23, 59, 59, tzinfo=timezone.utc)


def test_task_list_out_parses_paginated_response():
    payload = {
        "items": [
            {
                "uid": "a",
                "title": "t1",
                "description": None,
                "status": "needs-action",
                "assigned_date": None,
                "hard_deadline": None,
                "scheduled_start": None,
                "duration_minutes": None,
                "priority": None,
                "project_id": None,
                "completed_at": None,
                "created": None,
                "modified": None,
            },
        ],
        "total": 1,
        "offset": 0,
        "limit": 50,
    }
    out = TaskListOut(**payload)
    assert len(out.items) == 1
    assert out.total == 1


# ---------------------------------------------------------------------------
# Recurrence models
# ---------------------------------------------------------------------------


def test_recurrence_in_validates_its_bounds():
    body = RecurrenceIn(
        frequency=RecurrenceFrequency.MONTHLY,
        anchor=RecurrenceAnchor.ASSIGNED_DATE,
        materialized_future_count=4,
    )
    assert body.interval == 1
    assert body.end_date is None
    with pytest.raises(ValidationError):
        RecurrenceIn(
            frequency="monthly",
            anchor="assigned_date",
            interval=0,
        )
    with pytest.raises(ValidationError):
        RecurrenceIn(
            frequency="monthly",
            anchor="assigned_date",
            materialized_future_count=101,
        )


def test_task_out_without_recurrence_still_parses():
    task = TaskOut(
        uid="t-1",
        title="Ordinary task",
        status=Status.NEEDS_ACTION,
    )
    assert task.recurrence is None


def test_task_out_parses_the_occurrence_recurrence_block():
    task = TaskOut(
        uid="t-1",
        title="Pay rent",
        status=Status.NEEDS_ACTION,
        recurrence={
            "series_uid": "r-abc",
            "frequency": "monthly",
            "interval": 2,
            "anchor": "assigned_date",
            "start_date": "2026-11-21",
            "end_date": None,
            "occurrence_date": "2026-11-21",
            "recurrence_index": 0,
            "materialized_future_count": 4,
            "active": True,
            "role": "current",
        },
    )
    assert task.recurrence is not None
    assert task.recurrence.series_uid == "r-abc"
    assert task.recurrence.frequency == RecurrenceFrequency.MONTHLY
    assert task.recurrence.role == "current"


def test_recurrence_series_list_out_parses_summary_rows():
    payload = {
        "items": [
            {
                "uid": "r-abc",
                "title": "Pay rent",
                "project_id": None,
                "frequency": "monthly",
                "interval": 1,
                "anchor": "assigned_date",
                "start_date": "2026-11-21",
                "end_date": None,
                "materialized_future_count": 4,
                "active": True,
                "stop_reason": None,
                "status": "Active",
                "current_task_uid": "t-current",
                "current_occurrence_date": "2026-11-21",
                "next_occurrence_date": "2026-12-21",
                "open_occurrence_count": 5,
                "history_count": 0,
                "created": "2026-11-01T00:00:00Z",
                "modified": "2026-11-01T00:00:00Z",
            }
        ],
        "total": 1,
    }
    out = RecurrenceSeriesListOut(**payload)
    assert out.total == 1
    assert out.items[0].status == "Active"


def test_recurrence_series_out_parses_inspection_state():
    payload = {
        "uid": "r-abc",
        "frequency": "weekly",
        "interval": 2,
        "anchor": "scheduled_start",
        "start_date": "2026-11-21",
        "end_date": None,
        "materialized_future_count": 4,
        "active": True,
        "stop_reason": None,
        "current_task_uid": "t-current",
        "next_occurrence_date": "2026-12-05",
        "future_occurrences": [
            {"uid": "t-future", "index": 1, "occurrence_date": "2026-12-05"}
        ],
        "template": {
            "title": "Appointment",
            "description": None,
            "project_id": "p-1",
            "priority": 2,
            "scheduled_duration": 30,
            "deadline_local_time": None,
            "scheduled_local_time": "09:00:00",
            "assigned_offset_days": None,
            "deadline_offset_days": None,
            "scheduled_offset_days": 0,
        },
    }
    out = RecurrenceSeriesOut(**payload)
    assert out.frequency == RecurrenceFrequency.WEEKLY
    assert out.anchor == RecurrenceAnchor.SCHEDULED_START
    assert out.future_occurrences[0].occurrence_date == date(2026, 12, 5)
    assert out.template.scheduled_duration == 30


def test_recurrence_series_update_in_preserves_unset_fields():
    body = RecurrenceSeriesUpdateIn(interval=2)
    payload = body.model_dump(mode="json", exclude_unset=True)
    assert payload == {"interval": 2}
    assert "end_date" not in payload
    assert "clear_end_date" not in payload


def test_project_create_in_defaults():
    body = ProjectCreateIn(name="Q4 launch")
    assert body.status == Status.NEEDS_ACTION
    assert body.deadline is None


def test_project_update_in_forbids_unknown_fields():
    with pytest.raises(ValidationError):
        ProjectUpdateIn(unknown="x")  # type: ignore[call-arg]


def test_journal_create_in_requires_content():
    body = JournalEntryCreateIn(
        type=EntryType.DAILY,
        date=date(2026, 1, 15),
        content="Today I shipped the report.",
    )
    assert body.type == EntryType.DAILY
    assert body.title is None


def test_journal_update_in_forbids_unknown_fields():
    with pytest.raises(ValidationError):
        JournalEntryUpdateIn(bogus=True)  # type: ignore[call-arg]


def test_contact_update_in_forbids_unknown_fields():
    """A patch body with an unknown field is a 422, not a silent no-op.

    The contact update model forbids extras, like the other update
    models: an unknown field on a patch body means the caller meant
    something the server does not know, and it must not be swallowed.
    """
    with pytest.raises(ValidationError):
        ContactUpdateIn(unknown="x")  # type: ignore[call-arg]


def test_contact_update_in_carries_a_deliberate_clear_as_an_explicit_null():
    upd = ContactUpdateIn(note=None)
    assert upd.model_fields_set == {"note"}
    assert upd.model_dump(mode="json", exclude_unset=True) == {"note": None}


def test_journal_create_in_accepts_a_task_id():
    """The create model must carry the task link — without the field the
    CLI literally cannot send one (the model forbids extra fields)."""
    body = JournalEntryCreateIn(
        type=EntryType.TASK,
        date=date(2026, 1, 15),
        content="Worked on the thing.",
        task_id="t-abc",
    )
    assert body.task_id == "t-abc"


def test_journal_create_in_task_id_defaults_to_none():
    body = JournalEntryCreateIn(
        type=EntryType.DAILY,
        date=date(2026, 1, 15),
        content="Today I shipped the report.",
    )
    assert body.task_id is None


def test_journal_update_in_carries_a_clear_as_an_explicit_null():
    """``task_id``/``project_id`` are cleared by an explicit null."""
    upd = JournalEntryUpdateIn(title="x")
    assert upd.task_id is None
    assert "task_id" not in upd.model_fields_set
    upd = JournalEntryUpdateIn(task_id="t-abc")
    assert upd.task_id == "t-abc"
    assert upd.model_fields_set == {"task_id"}
    upd = JournalEntryUpdateIn(task_id=None)
    assert upd.model_fields_set == {"task_id"}
    assert upd.model_dump(mode="json", exclude_unset=True) == {"task_id": None}


def test_journal_update_in_has_no_clear_flags():
    """The ``clear_*`` request fields are gone from the API."""
    with pytest.raises(ValidationError):
        JournalEntryUpdateIn(clear_task_id=True)  # type: ignore[call-arg]


def test_journal_update_in_rejects_date_field():
    """The backend's PATCH endpoint no longer accepts ``date`` (or
    ``reference_date``) — both are creation-time only. The model must
    not silently let an agent believe it can move an entry to a
    different period via this command."""
    with pytest.raises(ValidationError):
        JournalEntryUpdateIn(date=date(2026, 1, 15))  # type: ignore[call-arg]


def test_journal_out_parses_reference_date():
    """The backend returns ``reference_date`` on every periodic entry;
    the CLI must surface it so the renderers can show the period label
    instead of the bare creation date."""
    body = JournalEntryOut(
        uid="abc",
        type=EntryType.WEEKLY,
        date=date(2026, 1, 15),  # user typed Jan 15 (Thursday)
        reference_date=date(2026, 1, 12),  # server-derived Monday
        content="Big launch week.",
    )
    assert body.reference_date == date(2026, 1, 12)


def test_journal_out_reference_date_defaults_to_none():
    """Pre-ADR-017 entries (and project / misc entries) carry no
    ``reference_date``; the field must default cleanly to None rather
    than raising."""
    body = JournalEntryOut(
        uid="abc",
        type=EntryType.MISC,
        date=date(2026, 1, 15),
        content="loose note",
    )
    assert body.reference_date is None


def test_journal_out_parses_a_task_type_entry():
    """Regression for the crash that motivated the task-linked-journal
    work: the server returns ``type: "task"`` entries, and the CLI's
    ``EntryType`` enum must decode them (with the task link)."""
    body = JournalEntryOut.model_validate({
        "uid": "j-abc",
        "type": "task",
        "date": "2026-11-10",
        "reference_date": None,
        "title": "Shipped the CLI patch",
        "content": "Worked on the thing.",
        "project_id": None,
        "task_id": "t-abc",
        "created": "2026-11-10T10:00:00Z",
        "modified": "2026-11-10T10:00:00Z",
    })
    assert body.type == EntryType.TASK
    assert body.task_id == "t-abc"


def test_journal_out_task_id_defaults_to_none():
    body = JournalEntryOut(
        uid="abc",
        type=EntryType.DAILY,
        date=date(2026, 1, 15),
        content="Today I shipped the report.",
    )
    assert body.task_id is None


def test_token_out_defaults_bearer():
    tok = TokenOut(access_token="a", refresh_token="r", expires_in=3600)
    assert tok.token_type == "bearer"


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------


def _categories_full(work: float = 0.0, learning: float = 0.0,
                    workout: float = 0.0, family: float = 0.0,
                    personal: float = 0.0, housework: float = 0.0,
                    break_: float = 0.0, sleep: float = 0.0,
                    play: float = 0.0, other: float = 0.0) -> dict:
    return {
        "work": work,
        "learning": learning,
        "workout": workout,
        "family": family,
        "personal": personal,
        "housework": housework,
        "break": break_,
        "sleep": sleep,
        "play": play,
        "other": other,
    }


def _statistics_payload() -> dict:
    return {
        "period": "this-week",
        "kpis": {
            "total_minutes": 222.2,
            "session_count": 4,
            "avg_minutes": 55.5,
            "tasks_touched": 0,
            "minutes_by_category": _categories_full(other=222.2),
        },
        "daily": [
            {"day": "2026-09-07", "minutes": 0.0,
             "minutes_by_category": _categories_full()},
            {"day": "2026-09-08", "minutes": 0.0,
             "minutes_by_category": _categories_full()},
            {"day": "2026-09-09", "minutes": 128.1,
             "minutes_by_category": _categories_full(other=128.1)},
            {"day": "2026-09-10", "minutes": 94.1,
             "minutes_by_category": _categories_full(other=94.1)},
        ],
        "by_task": [
            {
                "title": "Write report",
                "count": 3,
                "total_seconds": 9000.0,
                "avg_seconds": 3000.0,
            },
        ],
        "by_category": [
            {"category": "other", "count": 4, "total_seconds": 13330.0},
            {"category": "work", "count": 0, "total_seconds": 0.0},
            {"category": "learning", "count": 0, "total_seconds": 0.0},
            {"category": "play", "count": 0, "total_seconds": 0.0},
            {"category": "workout", "count": 0, "total_seconds": 0.0},
            {"category": "family", "count": 0, "total_seconds": 0.0},
            {"category": "personal", "count": 0, "total_seconds": 0.0},
            {"category": "housework", "count": 0, "total_seconds": 0.0},
            {"category": "break", "count": 0, "total_seconds": 0.0},
            {"category": "sleep", "count": 0, "total_seconds": 0.0},
        ],
        "recent": [
            {
                "uid": "l-7pqu0b",
                "start": "2026-09-09T21:55:04.000Z",
                "label": "Cooking",
                "task_title": "",
                "mode": "countup",
                "duration_seconds": 5647.0,
            },
        ],
    }


def test_statistics_period_enum_values():
    assert {p.value for p in StatisticsPeriod} == {
        "this-week",
        "this-month",
        "last-30-days",
        "all-time",
    }


def test_statistics_out_parses_full_payload():
    out = StatisticsOut.model_validate(_statistics_payload())
    assert out.period == StatisticsPeriod.THIS_WEEK
    assert out.kpis.session_count == 4
    assert out.kpis.tasks_touched == 0
    assert out.kpis.total_minutes == pytest.approx(222.2)
    assert out.kpis.avg_minutes == pytest.approx(55.5)
    assert out.kpis.minutes_by_category[TimeLogCategory.OTHER] == pytest.approx(222.2)
    assert len(out.daily) == 4
    assert out.daily[2].day == date(2026, 9, 9)
    assert out.daily[2].minutes == 128.1
    assert out.daily[2].minutes_by_category[TimeLogCategory.OTHER] == 128.1
    assert out.by_task[0].title == "Write report"
    assert len(out.by_category) == 10
    assert out.by_category[0].category == TimeLogCategory.OTHER
    assert out.recent[0].uid == "l-7pqu0b"
    assert out.recent[0].mode == TimeLogMode.COUNTUP


def test_statistics_out_rejects_unknown_period():
    payload = _statistics_payload()
    payload["period"] = "next-week"
    with pytest.raises(ValidationError):
        StatisticsOut.model_validate(payload)


def test_statistics_out_handles_empty_lists():
    payload = _statistics_payload()
    payload["daily"] = []
    payload["by_task"] = []
    payload["by_category"] = []
    payload["recent"] = []
    out = StatisticsOut.model_validate(payload)
    assert out.daily == []
    assert out.by_task == []
    assert out.by_category == []
    assert out.recent == []


def test_statistics_out_requires_by_category():
    """``by_category`` is required on the wire — missing field raises."""
    payload = _statistics_payload()
    del payload["by_category"]
    with pytest.raises(ValidationError):
        StatisticsOut.model_validate(payload)


def test_kpis_accepts_partial_category_dict():
    """Server may return a sparse dict; the model just preserves what's there.

    The wire always returns all five keys today, but the client should
    tolerate a subset so a server-side change (new category, or one
    dropped temporarily) doesn't break parsing.
    """
    payload = _statistics_payload()
    payload["kpis"]["minutes_by_category"] = {"work": 60.0, "other": 30.0}
    out = StatisticsOut.model_validate(payload)
    assert out.kpis.minutes_by_category[TimeLogCategory.WORK] == 60.0
    assert out.kpis.minutes_by_category[TimeLogCategory.OTHER] == 30.0
    # Missing keys are simply absent — no default factory fills them in.
    assert TimeLogCategory.PLAY not in out.kpis.minutes_by_category


def test_kpis_rejects_old_seconds_field_names():
    """The pre-swap server returned ``total_seconds`` / ``avg_seconds`` /
    ``seconds_by_category``. Those names are gone; the model must reject
    a payload that still uses them, otherwise we'd silently misinterpret
    the unit (a 13330-minute total would render as 222h).
    """
    payload = _statistics_payload()
    payload["kpis"] = {
        "total_seconds": 13330.0,
        "session_count": 4,
        "avg_seconds": 3332.5,
        "tasks_touched": 0,
        "seconds_by_category": {"other": 13330.0},
    }
    with pytest.raises(ValidationError):
        StatisticsOut.model_validate(payload)


def test_daily_point_accepts_partial_category_dict():
    payload = _statistics_payload()
    payload["daily"][2]["minutes_by_category"] = {"work": 30.0}
    out = StatisticsOut.model_validate(payload)
    assert out.daily[2].minutes_by_category == {TimeLogCategory.WORK: 30.0}


# ---------------------------------------------------------------------------
# TimeLogCategory
# ---------------------------------------------------------------------------


def test_time_log_category_enum_values():
    assert {c.value for c in TimeLogCategory} == {
        "work",
        "learning",
        "workout",
        "family",
        "personal",
        "housework",
        "break",
        "sleep",
        "play",
        "other",
    }


def test_time_log_entry_default_category_is_other():
    """Missing ``category`` on the wire defaults to ``other`` (matches server default)."""
    entry = TimeLogEntryOut(
        uid="l1",
        label="Focus",
        start=datetime(2026, 1, 1, tzinfo=timezone.utc),
        due=None,
        completed_at=None,
        status=Status.IN_PROGRESS,
        mode=TimeLogMode.COUNTUP,
        task_id=None,
        description=None,
        created=None,
        modified=None,
    )
    assert entry.category == TimeLogCategory.OTHER


def test_time_log_entry_accepts_explicit_category():
    entry = TimeLogEntryOut(
        uid="l1",
        label="Gym",
        start=datetime(2026, 1, 1, tzinfo=timezone.utc),
        due=None,
        completed_at=None,
        status=Status.COMPLETED,
        mode=TimeLogMode.COUNTUP,
        task_id=None,
        description=None,
        created=None,
        modified=None,
        category=TimeLogCategory.WORKOUT,
    )
    assert entry.category == TimeLogCategory.WORKOUT


def test_by_category_parses():
    bc = ByCategory.model_validate({"category": "work", "count": 5, "total_seconds": 7200.0})
    assert bc.category == TimeLogCategory.WORK
    assert bc.count == 5
    assert bc.total_seconds == 7200.0

# ---------------------------------------------------------------------------
# Tags, backlog and activity events (ADR-048)
# ---------------------------------------------------------------------------


def test_task_out_carries_the_tags():
    task = TaskOut(uid="t1", title="Ship it", tags=["se", "state:planned"])
    assert task.tags == ["se", "state:planned"]


def test_task_out_defaults_to_no_tags():
    """A wire payload without ``tags`` still parses."""
    task = TaskOut(uid="t1", title="Ship it")
    assert task.tags == []


def test_task_update_in_keeps_tags_unset_until_they_are_given():
    """``exclude_unset`` keeps "not sent" distinct from "sent as null"."""
    body = TaskUpdateIn(title="Ship it")
    assert "tags" not in body.model_dump(exclude_unset=True)


def test_task_update_in_carries_the_whole_tag_list():
    body = TaskUpdateIn(tags=["se"])
    assert body.model_dump(exclude_unset=True)["tags"] == ["se"]


def test_task_create_in_carries_the_tags():
    body = TaskCreateIn(title="Ship it", tags=["se"])
    assert body.tags == ["se"]


def test_backlog_spec_holds_the_kind_and_the_states():
    backlog = BacklogSpec(type="se", states=["planned", "pr-open"])
    assert backlog.type == "se"
    assert backlog.states == ["planned", "pr-open"]


def test_backlog_spec_defaults_to_no_states():
    assert BacklogSpec(type="se").states == []


def test_project_out_carries_the_tags_and_the_backlog():
    project = ProjectOut(
        uid="p1",
        name="SE backlog",
        tags=["se"],
        backlog=BacklogSpec(type="se", states=["planned"]),
    )
    assert project.tags == ["se"]
    assert project.backlog is not None
    assert project.backlog.type == "se"


def test_project_out_defaults_to_no_backlog():
    assert ProjectOut(uid="p1", name="Plain").backlog is None


def test_project_update_in_carries_the_backlog():
    body = ProjectUpdateIn(backlog=BacklogSpec(type="se", states=["planned"]))
    assert body.model_dump(exclude_unset=True)["backlog"] == {
        "type": "se",
        "states": ["planned"],
    }


def test_project_update_in_clears_the_backlog_with_an_explicit_null():
    body = ProjectUpdateIn(backlog=None)
    assert body.model_dump(exclude_unset=True)["backlog"] is None


def test_activity_event_parses_the_wire_shape():
    event = ActivityEvent.model_validate(
        {
            "uid": "e1",
            "kind": "progress",
            "text": "stage landed",
            "task_id": "t1",
            "project_id": None,
            "occurred_at": "2026-12-19T10:00:00Z",
            "created": "2026-12-19T10:00:00Z",
        }
    )
    assert event.uid == "e1"
    assert event.kind == ActivityEventKind.PROGRESS
    assert event.text == "stage landed"
    assert event.task_id == "t1"
    assert event.project_id is None


def test_activity_event_list_out_carries_the_envelope():
    out = ActivityEventListOut(items=[], total=0, offset=0, limit=30)
    assert out.items == []
    assert out.total == 0


def test_activity_event_kinds_cover_the_four_records():
    assert {k.value for k in ActivityEventKind} == {
        "created",
        "status_changed",
        "progress",
        "note",
    }


def test_activity_event_append_kinds_are_the_two_a_caller_writes():
    assert {k.value for k in ActivityEventAppendKind} == {"progress", "note"}
