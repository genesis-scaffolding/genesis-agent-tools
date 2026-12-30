"""Tests for my_extensions.genesis.overview."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import httpx
import pytest

from my_extensions.genesis.api.client import GenesisClient
from my_extensions.genesis.api_paths import API_PREFIX
from my_extensions.genesis.auth import AuthClient, TokenStore
from my_extensions.genesis.overview import (
    build_day_task_buckets,
    build_overview,
    derive_default_stats_period,
    find_missing_slots,
)
from my_extensions.genesis.queries import Slot, expected_slots


# ---------------------------------------------------------------------------
# Mock router (same shape as in test_api_client)
# ---------------------------------------------------------------------------


class _MockRouter:
    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.handlers: list[tuple[str, "callable"]] = []

    def add_json(self, method: str, path: str, body, status: int = 200) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.calls.append(request)
            return httpx.Response(status, json=body, request=request)
        self.handlers.append((f"{method.upper()} {path}", handler))

    def add_pattern(self, method: str, path_pattern: str, body, status: int = 200) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.calls.append(request)
            return httpx.Response(status, json=body, request=request)
        self.handlers.append((f"{method.upper()} {path_pattern}", handler))

    def handler(self, request: httpx.Request) -> httpx.Response:
        # The router only serves the versioned API: a request whose path
        # does not carry the prefix is a client bug, not a routing miss,
        # so it is failed loudly. Every route registration therefore
        # enforces the prefix.
        path = request.url.path
        if path != API_PREFIX and not path.startswith(API_PREFIX + "/"):
            return httpx.Response(
                500,
                json={"detail": f"missing API prefix: {path}"},
                request=request,
            )
        # The API version prefix is stripped before matching: the
        # registered patterns describe the route, not the version.
        target = f"{request.method.upper()} {_strip_prefix(path)}"
        for pattern, h in self.handlers:
            if _matches(pattern, target):
                return h(request)
        return httpx.Response(404, json={"detail": f"unmocked: {target}"}, request=request)


def _strip_prefix(path: str) -> str:
    """Drop the API version prefix from a request path."""
    if path == API_PREFIX:
        return "/"
    if path.startswith(API_PREFIX + "/"):
        return path[len(API_PREFIX):]
    return path


def _matches(pattern: str, target: str) -> bool:
    p_parts = pattern.split(" ")
    t_parts = target.split(" ", 1)
    if len(p_parts) != len(t_parts):
        return False
    if p_parts[0] != t_parts[0]:
        return False
    p_path = p_parts[1].split("/")
    t_path = t_parts[1].split("/")
    if len(p_path) != len(t_path):
        return False
    for p, t in zip(p_path, t_path):
        if p.startswith("{") and p.endswith("}"):
            continue
        if p != t:
            return False
    return True


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def base_url() -> str:
    return "http://genesis.test"


@pytest.fixture
def stored_token(tmp_path: Path) -> Path:
    p = tmp_path / "tokens.json"
    p.write_text(json.dumps({
        "access_token": "test",
        "refresh_token": "test-r",
        "token_type": "bearer",
        "expires_at": 9_999_999_999.0,
    }))
    return p


@pytest.fixture
def router() -> _MockRouter:
    return _MockRouter()


@pytest.fixture
def client(stored_token: Path, base_url: str, router: _MockRouter) -> GenesisClient:
    auth = AuthClient(base_url, store=TokenStore(stored_token))
    http_client = httpx.Client(transport=httpx.MockTransport(router.handler))
    return GenesisClient(base_url, auth, client=http_client, username="alice")


def _task_d(uid: str, **overrides) -> dict:
    base = {
        "uid": uid,
        "title": f"Task {uid}",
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
    }
    base.update(overrides)
    return base


def _journal_d(uid: str, **overrides) -> dict:
    base = {
        "uid": uid,
        "type": "daily",
        "date": "2026-01-15",
        "title": None,
        "content": "Today was a good day.",
        "project_id": None,
        "created": None,
        "modified": None,
    }
    base.update(overrides)
    return base


def _bucket_section(md: str, header_prefix: str) -> str:
    """Return the body of a day-overview ``### <header_prefix>`` bucket.

    The section runs from the bucket header up to the next bucket header
    (or the end of the ``<TASKS>`` block).
    """
    start = md.index(header_prefix)
    rest = md[start:]
    end = len(rest)
    for marker in ("\n### ", "\n</TASKS>"):
        idx = rest.find(marker)
        if idx != -1:
            end = min(end, idx)
    return rest[:end]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_build_overview_day(client, router):
    """Day overview should call the day-shaped query set."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json(
        "GET", "/productivity/tasks",
        {"items": [_task_d("t1")], "total": 1, "offset": 0, "limit": 50},
    )

    result = build_overview(client, "day", today="2026-01-15")
    assert result.period == "day"
    assert result.window["direction"] == "plan"
    assert result.window["start"] == "2026-01-15"
    assert result.window["end"] == "2026-01-15"
    # At least one journal query and at least one task query were issued.
    journal_calls = [c for c in router.calls if "/journals" in str(c.url)]
    task_calls = [c for c in router.calls if "/tasks" in str(c.url)]
    assert len(journal_calls) >= 1
    assert len(task_calls) >= 1


def test_build_overview_year_omits_tasks(client, router):
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})

    result = build_overview(client, "year", today="2026-06-15")
    assert result.period == "year"
    # No task calls for the year horizon.
    task_calls = [c for c in router.calls if "/tasks" in str(c.url)]
    assert task_calls == []


def test_build_overview_review_direction_includes_completed(client, router):
    """Past windows should include completed tasks (review direction)."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json(
        "GET", "/productivity/tasks",
        {"items": [_task_d("done", status="completed")], "total": 1, "offset": 0, "limit": 50},
    )

    # Window entirely in the past (last month from today=2026-06-15).
    result = build_overview(client, "month", offset=-1, today="2026-06-15")
    assert result.window["direction"] == "review"
    # include_completed should be true on the query.
    task_calls = [c for c in router.calls if "/tasks" in str(c.url)]
    assert any("include_completed=true" in str(c.url) for c in task_calls)


def test_build_overview_dedupes_journals_across_queries(client, router):
    """Same journal returned by two queries should appear once."""
    j = _journal_d("dup-uid", date="2026-01-15")
    router.add_json("GET", "/productivity/journals", {"items": [j], "total": 1, "offset": 0, "limit": 30})

    result = build_overview(client, "day", today="2026-01-15")
    # All the journal queries hit the same mocked endpoint, so any
    # single journal ends up in every response — must be deduped to 1.
    assert len(result.journals) == 1
    assert result.journals[0].uid == "dup-uid"


def test_build_overview_filters_journals_by_window(client, router):
    """Journals outside the date window are excluded even if returned."""
    j_in = _journal_d("in", date="2026-01-15")
    j_out = _journal_d("out", date="2025-12-01")
    # The day window for 2026-01-15 is just 2026-01-15.
    router.add_json("GET", "/productivity/journals", {"items": [j_in, j_out], "total": 2, "offset": 0, "limit": 30})

    result = build_overview(client, "day", today="2026-01-15")
    assert [j.uid for j in result.journals] == ["in"]


def test_build_overview_dedupes_tasks(client, router):
    t1 = _task_d("t1")
    t2 = _task_d("t2")
    router.add_json(
        "GET", "/productivity/tasks",
        {"items": [t1, t2], "total": 2, "offset": 0, "limit": 50},
    )

    result = build_overview(client, "day", today="2026-01-15")
    assert {t.uid for t in result.tasks} == {"t1", "t2"}


def test_build_overview_day_surfaces_appointments_in_markdown(client, router):
    """A task with a scheduled_start in the coming days appears in the
    day overview's "Upcoming appointments" bucket, so a quick scan of the
    system surfaces meetings that would otherwise be invisible."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    # Param-aware handler for /tasks ONLY (no add_json, so this is the
    # authoritative matcher): the appointment task is returned only by the
    # scheduled-start query, so it lands in the appointments bucket and
    # NOT in the deadline/assigned buckets.
    def tasks_handler(request: httpx.Request) -> httpx.Response:
        router.calls.append(request)
        if "scheduled_start_start" in request.url.params:
            body = {"items": [_task_d("t-appt", scheduled_start="2026-01-15T09:00:00+10:30")], "total": 1, "offset": 0, "limit": 50}
        else:
            body = {"items": [], "total": 0, "offset": 0, "limit": 50}
        return httpx.Response(200, json=body, request=request)
    router.handlers.append(("GET /productivity/tasks", tasks_handler))
    result = build_overview(client, "day", today="2026-01-15")
    # The day horizon has no standalone <APPOINTMENTS> block — the
    # bucket carries the same set without duplicating it.
    assert "<APPOINTMENTS>" not in result.markdown
    assert "### Upcoming appointments (today to +14d, 1)" in result.markdown
    assert "t-appt" in result.markdown
    # The scheduled query feeds all_tasks, so the appointment is in
    # result.tasks AND in the dedicated result.appointments list.
    assert any(t.uid == "t-appt" for t in result.tasks)
    assert any(a.uid == "t-appt" for a in result.appointments)
    # ... and in the day bucket list.
    assert [a.uid for a in result.upcoming_appointments] == ["t-appt"]


def test_build_overview_day_appointment_in_both_views_not_repeated_in_block(client, router):
    """A task that is BOTH due and scheduled appears in the deadlines
    bucket AND in the appointments bucket — but it appears exactly once
    inside the appointments bucket even though the flat mock returns it
    for every task query."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json(
        "GET", "/productivity/tasks",
        {
            "items": [
                _task_d(
                    "t-both",
                    hard_deadline="2026-01-20T12:00:00+10:30",
                    scheduled_start="2026-01-15T09:00:00+10:30",
                )
            ],
            "total": 1,
            "offset": 0,
            "limit": 50,
        },
    )
    result = build_overview(client, "day", today="2026-01-15")
    # In the main task list (due this month) ...
    assert any(t.uid == "t-both" for t in result.tasks)
    # ... AND in the appointments list, exactly once (self-deduped across
    # the scheduled-start query results).
    assert [a.uid for a in result.appointments] == ["t-both"]
    appts_block = _bucket_section(result.markdown, "### Upcoming appointments")
    # Count task ID tokens, not the bare uid (which also appears in the title).
    assert appts_block.count("[Task ID: t-both]") == 1


def test_build_overview_day_appointments_filter_completed(client, router):
    """A completed appointment is not surfaced as a forward-looking item."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json(
        "GET", "/productivity/tasks",
        {
            "items": [
                _task_d(
                    "t-done-appt",
                    status="completed",
                    scheduled_start="2026-01-15T09:00:00+10:30",
                    completed_at="2026-01-15T10:00:00Z",
                )
            ],
            "total": 1,
            "offset": 0,
            "limit": 50,
        },
    )
    result = build_overview(client, "day", today="2026-01-15")
    assert result.appointments == []


def test_build_overview_day_no_appointments_renders_note(client, router):
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})
    result = build_overview(client, "day", today="2026-01-15")
    # The day horizon folds the appointments into a bucket; the bucket
    # renders an explicit empty-state note.
    assert "<APPOINTMENTS>" not in result.markdown
    assert "### Upcoming appointments (today to +14d, 0)" in result.markdown
    assert "_None._" in result.markdown


def test_build_overview_markdown_contains_sections(client, router):
    j = _journal_d("j1", date="2026-01-15", content="hello")
    t = _task_d("t1")
    router.add_json("GET", "/productivity/journals", {"items": [j], "total": 1, "offset": 0, "limit": 30})
    router.add_json(
        "GET", "/productivity/tasks",
        {"items": [t], "total": 1, "offset": 0, "limit": 50},
    )

    result = build_overview(client, "day", today="2026-01-15")
    md = result.markdown
    assert "# Status overview" in md
    assert "<JOURNALS>" in md
    assert "<TASKS>" in md
    assert "Direction: plan" in md


def test_build_overview_offset_and_reference_mutually_exclusive(client, router):
    with pytest.raises(ValueError, match="either"):
        build_overview(client, "day", offset=-1, reference_date="2026-01-15")


# ---------------------------------------------------------------------------
# Day task buckets
# ---------------------------------------------------------------------------
#
# The day horizon renders the open task list as FOUR labelled buckets,
# each fed by its own query so a flat, globally-capped task list cannot
# hide one of them:
#
#   - Past deadlines        — hard_deadline before today (oldest first)
#   - Upcoming deadlines    — hard_deadline today..today+14 (nearest first)
#   - Upcoming appointments — scheduled_start today..today+14 (nearest first)
#   - Assigned              — assigned_date today or earlier (newest first,
#                             capped at 10 with the overflow reported)


def _bucket_tasks_handler(router: _MockRouter) -> None:
    """Register a param-aware ``/productivity/tasks`` handler.

    Each day-bucket query gets its own task set (deliberately unsorted,
    so the renderer has to do the sorting) and the completed-in-period
    query gets nothing.
    """
    def handler(request: httpx.Request) -> httpx.Response:
        router.calls.append(request)
        params = request.url.params
        items: list[dict] = []
        if "hard_deadline_end" in params and "hard_deadline_start" not in params:
            # Past deadlines.
            items = [
                _task_d("t-past-late", hard_deadline="2026-01-10T09:00:00Z"),
                _task_d("t-past-early", hard_deadline="2026-01-05T09:00:00Z"),
            ]
        elif "hard_deadline_start" in params:
            # Upcoming deadlines (today..today+14).
            items = [
                _task_d("t-due-later", hard_deadline="2026-01-25T09:00:00Z"),
                _task_d("t-due-sooner", hard_deadline="2026-01-18T09:00:00Z"),
            ]
        elif "scheduled_start_start" in params:
            # Upcoming appointments (today..today+14).
            items = [
                _task_d("t-appt-later", scheduled_start="2026-01-22T09:00:00Z"),
                _task_d("t-appt-sooner", scheduled_start="2026-01-16T09:00:00Z"),
            ]
        elif "assigned_date_end" in params:
            # Assigned (today or earlier) — 12 tasks, so the bucket cap
            # and the overflow note kick in.
            items = [
                _task_d(f"t-assigned-{day:02d}", assigned_date=f"2026-01-{day:02d}")
                for day in range(1, 13)
            ]
        body = {"items": items, "total": len(items), "offset": 0, "limit": 50}
        return httpx.Response(200, json=body, request=request)

    router.handlers.append(("GET /productivity/tasks", handler))


def test_build_overview_day_renders_four_task_buckets(client, router, monkeypatch):
    """The day overview renders four labelled, sorted buckets."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        _bucket_tasks_handler(router)

        result = build_overview(client, "day", today="2026-01-15")
        md = result.markdown
        # The four headers, with their counts.
        assert "### Past deadlines (2)" in md
        assert "### Upcoming deadlines (today to +14d, 2)" in md
        assert "### Upcoming appointments (today to +14d, 2)" in md
        assert "### Assigned (today or past, 12)" in md
        # The day horizon folds the appointments into a bucket — the
        # standalone block would only duplicate it.
        assert "<APPOINTMENTS>" not in md
        # The old flat-list header is gone.
        assert "_Counts:" not in md
    finally:
        reset_timezone_cache()


def test_build_overview_day_buckets_are_sorted(client, router, monkeypatch):
    """Each bucket is sorted by its own key: deadlines ascending
    (most overdue first for the past bucket), appointments ascending,
    assigned descending (most recent first)."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        _bucket_tasks_handler(router)

        result = build_overview(client, "day", today="2026-01-15")
        md = result.markdown

        past = _bucket_section(md, "### Past deadlines")
        assert past.index("t-past-early") < past.index("t-past-late")

        due = _bucket_section(md, "### Upcoming deadlines")
        assert due.index("t-due-sooner") < due.index("t-due-later")

        appt = _bucket_section(md, "### Upcoming appointments")
        assert appt.index("t-appt-sooner") < appt.index("t-appt-later")

        assigned = _bucket_section(md, "### Assigned")
        assert assigned.index("t-assigned-12") < assigned.index("t-assigned-03")

        # The same order is exposed on the result object.
        assert [t.uid for t in result.past_deadlines] == ["t-past-early", "t-past-late"]
        assert [t.uid for t in result.upcoming_deadlines] == ["t-due-sooner", "t-due-later"]
        assert [t.uid for t in result.upcoming_appointments] == ["t-appt-sooner", "t-appt-later"]
        assert [t.uid for t in result.assigned][:2] == ["t-assigned-12", "t-assigned-11"]
    finally:
        reset_timezone_cache()


def test_build_overview_day_assigned_bucket_is_capped(client, router, monkeypatch):
    """The assigned bucket is capped at 10; the overflow is reported."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        _bucket_tasks_handler(router)

        result = build_overview(client, "day", today="2026-01-15")
        md = result.markdown
        assigned = _bucket_section(md, "### Assigned")
        assert len(result.assigned) == 10
        assert result.assigned_overflow == 2
        # The two oldest assignments are the ones not shown.
        assert "t-assigned-02" not in assigned
        assert "t-assigned-01" not in assigned
        # ... and the agent is told about the overflow.
        assert "_+2 more not shown_" in md
    finally:
        reset_timezone_cache()


def test_build_overview_day_buckets_exclude_completed(client, router):
    """Completed tasks never land in a bucket (a finished task is not
    part of the open agenda)."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json(
        "GET", "/productivity/tasks",
        {
            "items": [
                _task_d("t-done", status="completed", hard_deadline="2026-01-10T09:00:00Z"),
            ],
            "total": 1,
            "offset": 0,
            "limit": 50,
        },
    )
    result = build_overview(client, "day", today="2026-01-15")
    assert result.past_deadlines == []
    assert result.upcoming_deadlines == []
    assert result.upcoming_appointments == []
    assert result.assigned == []


def test_build_overview_week_has_no_task_buckets(client, router):
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json(
        "GET", "/productivity/tasks",
        {"items": [_task_d("w1")], "total": 1, "offset": 0, "limit": 50},
    )
    result = build_overview(client, "week", today="2026-01-15")
    assert result.past_deadlines == []
    assert result.upcoming_deadlines == []
    assert result.upcoming_appointments == []
    assert result.assigned == []
    assert result.assigned_overflow == 0
    md = result.markdown
    assert "_Counts:" in md
    assert "<APPOINTMENTS>" in md
    assert "### Past deadlines" not in md


def _task_out(uid: str, **overrides):
    """Build a TaskOut model directly (for bucket-builder unit tests)."""
    from my_extensions.genesis.models import TaskOut as M
    return M(uid=uid, title=f"Task {uid}", **overrides)


def test_build_day_task_buckets_uses_each_query_shape(monkeypatch):
    """Each bucket is sourced from its own query, matched by shape."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        past = _task_out("past", hard_deadline="2026-01-05T09:00:00Z")
        due = _task_out("due", hard_deadline="2026-01-18T09:00:00Z")
        appt = _task_out("appt", scheduled_start="2026-01-16T09:00:00Z")
        assigned = _task_out("assigned", assigned_date="2026-01-10")

        parsed = [
            ({"hard_deadline_end": "2026-01-14"}, [past]),
            (
                {
                    "hard_deadline_start": "2026-01-15T00:00:00Z",
                    "hard_deadline_end": "2026-01-29T23:59:59.999999Z",
                },
                [due],
            ),
            (
                {
                    "scheduled_start_start": "2026-01-15T00:00:00Z",
                    "scheduled_start_end": "2026-01-29T23:59:59.999999Z",
                },
                [appt],
            ),
            ({"assigned_date_end": "2026-01-15"}, [assigned]),
        ]
        buckets = build_day_task_buckets(
            parsed, [past, due, appt, assigned], date(2026, 1, 15), date(2026, 1, 15)
        )
        assert [t.uid for t in buckets["past_deadlines"]] == ["past"]
        assert [t.uid for t in buckets["upcoming_deadlines"]] == ["due"]
        assert [t.uid for t in buckets["upcoming_appointments"]] == ["appt"]
        assert [t.uid for t in buckets["assigned"]] == ["assigned"]
        assert buckets["assigned_overflow"] == 0
    finally:
        reset_timezone_cache()


def test_build_day_task_buckets_falls_back_to_the_date_predicate(monkeypatch):
    """When a bucket's query shape cannot be matched (query drift), the
    bucket is rebuilt from the full open task set by its date
    predicate."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        past = _task_out("past", hard_deadline="2026-01-05T09:00:00Z")
        due = _task_out("due", hard_deadline="2026-01-18T09:00:00Z")
        appt = _task_out("appt", scheduled_start="2026-01-16T09:00:00Z")
        assigned = _task_out("assigned", assigned_date="2026-01-10")
        far = _task_out("far", hard_deadline="2026-03-01T09:00:00Z")

        tasks = [past, due, appt, assigned, far]
        # No query carries a recognisable shape → every bucket falls back
        # to its date predicate over the full task set.
        buckets = build_day_task_buckets(
            [({"unrelated": True}, tasks)],
            tasks,
            date(2026, 1, 15),
            date(2026, 1, 15),
        )
        assert [t.uid for t in buckets["past_deadlines"]] == ["past"]
        assert [t.uid for t in buckets["upcoming_deadlines"]] == ["due"]
        assert [t.uid for t in buckets["upcoming_appointments"]] == ["appt"]
        assert [t.uid for t in buckets["assigned"]] == ["assigned"]
    finally:
        reset_timezone_cache()


def test_build_day_task_buckets_excludes_completed_and_capped(monkeypatch):
    """Completed/canceled tasks never enter a bucket, and the assigned
    bucket is capped with the overflow counted."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        done = _task_out(
            "done",
            status="completed",
            hard_deadline="2026-01-05T09:00:00Z",
            completed_at="2026-01-06T09:00:00Z",
        )
        assigned = [
            _task_out(f"a{i:02d}", assigned_date=f"2026-01-{i:02d}")
            for i in range(1, 13)
        ]
        tasks = [done] + assigned
        parsed = [
            ({"hard_deadline_end": "2026-01-14"}, [done]),
            ({"assigned_date_end": "2026-01-15"}, assigned),
        ]
        buckets = build_day_task_buckets(
            parsed, tasks, date(2026, 1, 15), date(2026, 1, 15)
        )
        assert buckets["past_deadlines"] == []
        assert len(buckets["assigned"]) == 10
        assert buckets["assigned_overflow"] == 2
        # Newest assignment first.
        assert buckets["assigned"][0].uid == "a12"
    finally:
        reset_timezone_cache()


def test_build_overview_year_omits_tasks_in_markdown(client, router):
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    result = build_overview(client, "year", today="2026-06-15")
    assert "Task list omitted at the year horizon" in result.markdown


# ---------------------------------------------------------------------------
# Statistics block (always-on in overview)
# ---------------------------------------------------------------------------


def _statistics_payload(period: str = "this-week") -> dict:
    return {
        "period": period,
        "kpis": {
            "total_minutes": 222.2,
            "session_count": 4,
            "avg_minutes": 55.5,
            "tasks_touched": 0,
            "minutes_by_category": {
                "work": 60.0,         # 1h — non-zero, non-other
                "play": 0.0,
                "workout": 0.0,
                "personal": 0.0,
                "other": 162.2,
            },
        },
        "daily": [
            {"day": "2026-09-07", "minutes": 0.0,
             "minutes_by_category": {
                 "work": 0.0, "play": 0.0, "workout": 0.0,
                 "personal": 0.0, "other": 0.0,
             }},
            {"day": "2026-09-09", "minutes": 128.1,
             "minutes_by_category": {
                 "work": 60.0, "play": 0.0, "workout": 0.0,
                 "personal": 0.0, "other": 68.1,
             }},
        ],
        "by_task": [],
        "by_category": [
            {"category": "other", "count": 3, "total_seconds": 9730.0},
            {"category": "work", "count": 1, "total_seconds": 3600.0},
            {"category": "play", "count": 0, "total_seconds": 0.0},
            {"category": "workout", "count": 0, "total_seconds": 0.0},
            {"category": "personal", "count": 0, "total_seconds": 0.0},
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


def test_build_overview_always_fetches_statistics(client, router):
    """Stats is always-on — no opt-in flag required."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/statistics", _statistics_payload())

    result = build_overview(client, "day", today="2026-01-15")
    stats_calls = [c for c in router.calls if "/statistics" in str(c.url)]
    assert len(stats_calls) == 1
    assert result.statistics is not None
    assert result.statistics.period.value == "this-week"


def test_build_overview_stats_block_in_markdown(client, router):
    """Stats block is rendered with full content in the markdown."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/statistics", _statistics_payload())

    result = build_overview(client, "day", today="2026-01-15")
    md = result.markdown
    assert '<STATISTICS period="this-week">' in md
    assert "</STATISTICS>" in md
    assert "Statistics — this-week" in md
    assert "Recent sessions" in md
    # Recent session UIDs are surfaced so the LLM can fetch detail via time-log read.
    assert "l-7pqu0b" in md


def test_build_overview_stats_period_passes_through_to_endpoint(client, router):
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/statistics", _statistics_payload("this-month"))

    build_overview(client, "day", today="2026-01-15", stats_period="this-month")
    stats_calls = [c for c in router.calls if "/statistics" in str(c.url)]
    assert len(stats_calls) == 1
    assert "period=this-month" in str(stats_calls[0].url)


def test_build_overview_stats_top_n_and_recent_limit_pass_through(client, router):
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/statistics", _statistics_payload())

    build_overview(
        client,
        "day",
        today="2026-01-15",
        stats_top_n=5,
        stats_recent_limit=15,
    )
    stats_calls = [c for c in router.calls if "/statistics" in str(c.url)]
    url = str(stats_calls[0].url)
    assert "top_n=5" in url
    assert "recent_limit=15" in url


def test_build_overview_stats_failure_does_not_kill_report(client, router):
    """A stats-endpoint failure is captured on the result, not raised."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/statistics", {}, status=500)

    result = build_overview(client, "day", today="2026-01-15")
    assert result.statistics is None
    assert result.statistics_error is not None
    assert "500" in result.statistics_error
    # The block is still emitted — with an "unavailable" note — so the
    # LLM sees the gap explicitly.
    assert "Stats unavailable" in result.markdown
    assert "</STATISTICS>" in result.markdown
    # The journals+tasks report still rendered normally.
    assert "# Status overview" in result.markdown
    assert "<JOURNALS>" in result.markdown


def test_build_overview_year_includes_stats_block(client, router):
    """Year horizon still gets the stats block (it's a fixed-size rollup)."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/statistics", _statistics_payload())

    result = build_overview(client, "year", today="2026-06-15")
    assert "<STATISTICS" in result.markdown
    assert result.statistics is not None


# ---------------------------------------------------------------------------
# Stats-period default derivation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "period,expected",
    [
        ("day", "this-week"),
        ("week", "this-week"),
        ("month", "this-month"),
        ("year", "all-time"),
    ],
)
def test_derive_default_stats_period(period, expected):
    assert derive_default_stats_period(period) == expected


def test_derive_default_stats_period_unknown_falls_back_to_this_week():
    """An unrecognized period still gets a sensible default rather than raising."""
    assert derive_default_stats_period("decade") == "this-week"


def _stats_period_in_url(url: str) -> str | None:
    """Extract ``period=...`` from a URL's query string, or None if absent."""
    from urllib.parse import parse_qs, urlparse
    qs = parse_qs(urlparse(url).query)
    vals = qs.get("period", [])
    return vals[0] if vals else None


def test_build_overview_day_derives_stats_period_to_this_week(client, router):
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/statistics", _statistics_payload("this-week"))

    result = build_overview(client, "day", today="2026-01-15")
    stats_calls = [c for c in router.calls if "/statistics" in str(c.url)]
    assert len(stats_calls) == 1
    assert _stats_period_in_url(str(stats_calls[0].url)) == "this-week"
    assert result.statistics is not None
    assert result.statistics.period.value == "this-week"


def test_build_overview_week_derives_stats_period_to_this_week(client, router):
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/statistics", _statistics_payload("this-week"))

    build_overview(client, "week", today="2026-01-15")
    stats_calls = [c for c in router.calls if "/statistics" in str(c.url)]
    assert _stats_period_in_url(str(stats_calls[0].url)) == "this-week"


def test_build_overview_month_derives_stats_period_to_this_month(client, router):
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/statistics", _statistics_payload("this-month"))

    build_overview(client, "month", today="2026-01-15")
    stats_calls = [c for c in router.calls if "/statistics" in str(c.url)]
    assert _stats_period_in_url(str(stats_calls[0].url)) == "this-month"


def test_build_overview_year_derives_stats_period_to_all_time(client, router):
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/statistics", _statistics_payload("all-time"))

    build_overview(client, "year", today="2026-06-15")
    stats_calls = [c for c in router.calls if "/statistics" in str(c.url)]
    assert _stats_period_in_url(str(stats_calls[0].url)) == "all-time"


def test_build_overview_explicit_stats_period_overrides_derived(client, router):
    """Explicit ``stats_period`` always wins, even if it disagrees with the period mapping."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/statistics", _statistics_payload("last-30-days"))

    # day normally derives to this-week, but the user asked for last-30-days.
    build_overview(client, "day", today="2026-01-15", stats_period="last-30-days")
    stats_calls = [c for c in router.calls if "/statistics" in str(c.url)]
    assert _stats_period_in_url(str(stats_calls[0].url)) == "last-30-days"


def test_build_overview_year_all_time_stats_block_tag(client, router):
    """The <STATISTICS> tag echoes the derived period so the LLM sees it."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/statistics", _statistics_payload("all-time"))

    result = build_overview(client, "year", today="2026-06-15")
    assert '<STATISTICS period="all-time">' in result.markdown


# ---------------------------------------------------------------------------
# By-category rendering in the overview stats block
# ---------------------------------------------------------------------------


def test_build_overview_stats_block_has_by_category_section(client, router):
    """The stats block in the overview renders the new ``## By category`` table."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/statistics", _statistics_payload())

    result = build_overview(client, "day", today="2026-01-15")
    md = result.markdown
    assert "## By category" in md
    # The fixture has work=1h, other≈162m — both should appear in the table.
    assert "| work | 1 |" in md
    assert "| other | 3 |" in md
    # Zero rows are also rendered (the full table is always shown).
    assert "| play | 0 |" in md


def test_build_overview_stats_block_per_day_breakdown(client, router):
    """Days with a non-``other`` non-zero bucket get a `↳` breakdown line."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/statistics", _statistics_payload())

    result = build_overview(client, "day", today="2026-01-15")
    md = result.markdown
    # 2026-09-09 has both work (60m) and other (68.1m) — the breakdown
    # should fire because there's a non-``other`` non-zero category.
    # The duration formats vary (60m rounds to 1h, 68.1m rounds to 1h 8m
    # or stays as 68m depending on the rounding path), so just look for
    # the marker prefix + the work label rather than the exact duration.
    assert "2026-09-09" in md
    assert re.search(r"\u21b3.*\bwork\b", md) is not None
    # 2026-09-07 has all zeros — no breakdown line under it.


def test_build_overview_kpi_by_category_line(client, router):
    """The KPIs section surfaces a one-line per-category breakdown."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/statistics", _statistics_payload())

    result = build_overview(client, "day", today="2026-01-15")
    md = result.markdown
    assert "**By category:**" in md
    assert "work" in md
    assert "other" in md


# ---------------------------------------------------------------------------
# Missing-slot detection
# ---------------------------------------------------------------------------
#
# The overview learns which periodic entries were expected but absent and
# renders those gaps inside ``<JOURNALS>`` as ``<{TYPE}_JOURNAL>`` blocks
# with a ``[missing — no entry created]`` header. Real and missing blocks
# are interleaved by date descending so the gaps appear in chronological
# context rather than dumped at the bottom. The agent can grep
# ``**[missing`` to find every gap at once.


def _journal_out(uid: str, type_: str, d: str, **overrides) -> JournalEntryOut:
    """Build a JournalEntryOut model directly (used by unit tests for
    ``find_missing_slots`` so they don't go through the API mock)."""
    from my_extensions.genesis.models import EntryType, JournalEntryOut as M
    return M(
        uid=uid,
        type=EntryType(type_),
        date=date.fromisoformat(d),
        title=overrides.get("title"),
        content=overrides.get("content", ""),
    )


def test_find_missing_slots_all_present_returns_empty():
    slots = [
        Slot("daily", date(2026, 1, 15), date(2026, 1, 15), "Daily for 2026-01-15"),
        Slot("daily", date(2026, 1, 14), date(2026, 1, 14), "Daily for 2026-01-14"),
    ]
    journals = [
        _journal_out("a", "daily", "2026-01-15"),
        _journal_out("b", "daily", "2026-01-14"),
    ]
    assert find_missing_slots(slots, journals) == []


def test_find_missing_slots_all_absent_returns_all_slots():
    slots = [
        Slot("daily", date(2026, 1, 15), date(2026, 1, 15), "Daily for 2026-01-15"),
        Slot("weekly", date(2026, 1, 12), date(2026, 1, 18), "Weekly for 2026-01-12–2026-01-18"),
    ]
    assert len(find_missing_slots(slots, [])) == 2


def test_find_missing_slots_type_mismatch_does_not_fill():
    """A weekly journal must not fill a monthly slot even if dates overlap."""
    slots = [Slot("monthly", date(2026, 1, 1), date(2026, 1, 31), "Monthly for January 2026")]
    journals = [_journal_out("w", "weekly", "2026-01-15")]
    missing = find_missing_slots(slots, journals)
    assert len(missing) == 1
    assert missing[0].type == "monthly"


def test_find_missing_slots_multi_day_range_filled_by_in_range_date():
    """A weekly slot Mon–Sun is filled by a journal dated any day in that range."""
    slots = [Slot("weekly", date(2026, 1, 12), date(2026, 1, 18), "Weekly for 2026-01-12–2026-01-18")]
    # Edge cases: exactly at start, in the middle, exactly at end.
    for d in ("2026-01-12", "2026-01-15", "2026-01-18"):
        journals = [_journal_out("w", "weekly", d)]
        assert find_missing_slots(slots, journals) == [], (
            f"Weekly slot should be filled by journal dated {d}"
        )


def test_find_missing_slots_multi_day_range_one_day_outside_does_not_fill():
    slots = [Slot("weekly", date(2026, 1, 12), date(2026, 1, 18), "Weekly for 2026-01-12–2026-01-18")]
    # 2026-01-19 is the next-day-outside (Monday of the following week).
    # 2026-01-11 is the day-before (Sunday of the previous week).
    for d in ("2026-01-11", "2026-01-19"):
        journals = [_journal_out("w", "weekly", d)]
        missing = find_missing_slots(slots, journals)
        assert len(missing) == 1, f"Weekly slot should NOT be filled by journal dated {d}"


def test_find_missing_slots_uses_iso_week_boundary_correctly():
    """A weekly for "Week of Dec 29 – Jan 4" is its own slot, not the
    week's-end neighbor. The narrowing here matters because November's
    overview (for example) asks for weeklies around the boundary; if a
    weekly entry filed under Dec 29 fills a January slot by mistake,
    the LLM would see a January gap as "filled"."""
    slots = [Slot("weekly", date(2025, 12, 29), date(2026, 1, 4), "Weekly for 2025-12-29–2026-01-04")]
    journals = [_journal_out("w", "weekly", "2025-12-29")]
    assert find_missing_slots(slots, journals) == []
    journals = [_journal_out("w", "weekly", "2026-01-04")]
    assert find_missing_slots(slots, journals) == []
    journals = [_journal_out("w", "weekly", "2026-01-05")]  # next Monday
    assert len(find_missing_slots(slots, journals)) == 1


# ---------------------------------------------------------------------------
# End-to-end: missing slots in build_overview
# ---------------------------------------------------------------------------


def test_build_overview_month_reports_missing_anchors(client, router):
    """No journals at all → all 3 monthly-period anchors are missing.

    A month overview expects: prev monthly, current monthly, current
    yearly = 3. With an empty journal response, all 3 surface in the
    ``missing_slots`` field and the rendered markdown.
    """
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})

    result = build_overview(client, "month", today="2026-01-15")
    # 2 monthlies + 1 yearly.
    assert len(result.missing_slots) == 3
    types = [s.type for s in result.missing_slots]
    assert types.count("monthly") == 2
    assert types.count("yearly") == 1

    md = result.markdown
    # Every expected slot renders one index line; the 3 unfilled ones
    # carry the missing marker.
    assert md.count("[missing — no entry created]") == 3
    # Plain-words slot labels: previous month, current month, yearly.
    assert "Journal for December 2025" in md
    assert "This month's journal (January)" in md
    assert "Yearly journal for 2026" in md


def test_build_overview_month_partial_fill_keeps_only_unfilled(client, router):
    """If the user has created SOME entries, only the still-missing
    slots appear in the report. We supply prev + current monthlies;
    the report should call out only the yearly anchor as missing."""
    # prev monthly (Dec 2025)
    monthly_prev = _journal_d("m-prev", type="monthly", date="2025-12-01")
    # current monthly (Jan 2026)
    monthly_current = _journal_d("m-current", type="monthly", date="2026-01-01")

    router.add_json(
        "GET", "/productivity/journals",
        {"items": [monthly_prev, monthly_current], "total": 2, "offset": 0, "limit": 30},
    )
    router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})

    result = build_overview(client, "month", today="2026-01-15")
    # 3 total slots - 2 filled = 1 missing (the yearly).
    assert len(result.missing_slots) == 1
    missing_labels = {s.label for s in result.missing_slots}
    assert "Monthly for December 2025" not in missing_labels
    assert "Monthly for January 2026" not in missing_labels
    assert "Yearly for 2026" in missing_labels


def test_build_overview_missing_blocks_interleave_with_real_entries(client, router):
    """Existing journals and missing slots render as ordered index lines
    (yearly first, then monthlies newest-first), so the agent reads one
    flat list instead of two passes."""
    # One monthly that exists, plus a missing prev-monthly slot.
    monthly_present = _journal_d("m-present", type="monthly", date="2026-01-01", title="January themes")
    router.add_json(
        "GET", "/productivity/journals",
        {"items": [monthly_present], "total": 1, "offset": 0, "limit": 30},
    )
    router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})

    result = build_overview(client, "month", today="2026-01-15")
    md = result.markdown

    # Pull out the <JOURNALS> body so we can inspect ordering.
    body_start = md.index("<JOURNALS>") + len("<JOURNALS>") + 1
    body_end = md.index("</JOURNALS>")
    body = md[body_start:body_end]

    # The filled monthly shows its uid; the unfilled ones show the
    # missing marker; yearly comes before the monthlies.
    assert "Yearly journal for 2026: [missing — no entry created]" in body
    assert "[m-present]" in body
    assert "Journal for December 2025: [missing — no entry created]" in body
    assert body.index("Yearly journal") < body.index("[m-present]") < body.index("Journal for December 2025")

    # Both should be inside <JOURNALS>...</JOURNALS>.
    assert "<JOURNALS>" in md
    assert "</JOURNALS>" in md


def test_build_overview_day_marks_yesterday_missing_when_unfilled(client, router):
    """Day overview: today-daily present, yesterday-daily absent → both
    slots surface in the report. The day-before daily is fetched for
    context but is NOT surfaced as a missing slot. The briefing slot
    is also surfaced as missing because no briefing journal is provided."""
    today_daily = _journal_d("today", type="daily", date="2026-01-15")
    router.add_json(
        "GET", "/productivity/journals",
        {"items": [today_daily], "total": 1, "offset": 0, "limit": 30},
    )
    router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})

    result = build_overview(client, "day", today="2026-01-15")
    # 5 anchors (briefing + today + yesterday dailies + monthly +
    # yearly) - 1 filled (today's daily) = 4 missing.
    assert len(result.missing_slots) == 4
    # The yesterday-daily is one of them.
    labels = {s.label for s in result.missing_slots}
    assert "Briefing for 2026-01-15" in labels
    assert "Daily for 2026-01-14" in labels
    assert "Daily for 2026-01-15" not in labels  # filled
    assert "Daily for 2026-01-13" not in labels  # day-before is fetched but not an expected slot
    assert "Monthly for January 2026" in labels
    assert "Yearly for 2026" in labels


def test_build_overview_week_marks_missing_dailies_per_day(client, router):
    """Week overview: 7 daily slots + monthly + yearly. None filled by
    default → all 7 in the missing list, alongside the 2 anchors."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})

    result = build_overview(client, "week", today="2026-01-15")
    # 7 dailies + 1 monthly + 1 yearly = 9.
    assert len(result.missing_slots) == 9
    daily_missing = [s for s in result.missing_slots if s.type == "daily"]
    assert len(daily_missing) == 7
    # All 7 days of the week.
    daily_dates = sorted(s.date_start for s in daily_missing)
    assert daily_dates == [date(2026, 1, 12) + _td(i) for i in range(7)]


def _td(i: int):
    from datetime import timedelta as _td_inner
    return _td_inner(days=i)


def test_build_overview_missing_block_holds_no_journal_read_uid(client, router):
    """Missing blocks must NOT expose a UID-prefixed header — the agent
    shouldn't try to ``journal_read`` a non-existent entry."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})

    result = build_overview(client, "month", today="2026-01-15")
    md = result.markdown
    # Every `[missing` is its own header inside a block; the *first*
    # non-whitespace char of each header line tells us the marker.
    for line in md.splitlines():
        if line.startswith("**[missing"):
            assert not line.startswith("**[missing-uid-"), (
                "Missing header must not look like a uid-marked entry: " + line
            )


def test_build_overview_year_missing_monthly_anchors(client, router):
    """Year overview: when nothing is created, expect 12 monthlies + 2
    yearlies = 14 missing slots."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})

    result = build_overview(client, "year", today="2026-06-15")
    assert len(result.missing_slots) == 14
    types = [s.type for s in result.missing_slots]
    assert types.count("monthly") == 12
    assert types.count("yearly") == 2


def test_build_overview_day_fetches_day_before_for_context(client, router):
    """Day overview fetches the day-before daily for context even though
    it's not an expected slot. If a journal exists for that date it
    appears inline; if missing, no missing-slot block surfaces."""
    # Yesterday's daily exists.
    yesterday_daily = _journal_d("yesterday", type="daily", date="2026-01-14")
    router.add_json(
        "GET", "/productivity/journals",
        {"items": [yesterday_daily], "total": 1, "offset": 0, "limit": 30},
    )
    router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})

    result = build_overview(client, "day", today="2026-01-15")
    md = result.markdown
    # Yesterday's daily appears as an index line with its uid.
    assert "Yesterday's journal: [yesterday]" in md
    # Day-before slot is not surfaced even though it's not filled.
    assert "2026-01-13" not in md
    # Briefing slot is surfaced as missing (no briefing journal provided).
    assert "Today's briefing: [missing — no entry created]" in md


def test_build_overview_day_renders_briefing_block(client, router):
    """When a briefing journal exists for today, the day overview
    surfaces it as an index line (``Today's briefing: [uid]``); the
    agent reads the content with ``journal_read <uid>``."""
    briefing = _journal_d(
        "briefing-today",
        type="briefing",
        date="2026-01-15",
        title="Morning briefing",
        content="## Briefing\n\n- Yearly focus: build skill\n- Today: focus",
    )
    today_daily = _journal_d("today", type="daily", date="2026-01-15")
    router.add_json(
        "GET", "/productivity/journals",
        {"items": [briefing, today_daily], "total": 2, "offset": 0, "limit": 30},
    )
    router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})

    result = build_overview(client, "day", today="2026-01-15")
    md = result.markdown
    # Briefing renders as an index line with its uid.
    assert "Today's briefing: [briefing-today]" in md
    # Journal content never inlines; the index line is the only mention.
    assert "Morning briefing" not in md
    assert "## Briefing" not in md
    # Briefing block is NOT marked as missing.
    assert "Briefing for 2026-01-15" not in [s.label for s in result.missing_slots]


# ---------------------------------------------------------------------------
# <COMPLETED_IN_PERIOD> block
# ---------------------------------------------------------------------------
#
# The overview fetches and renders a ``<COMPLETED_IN_PERIOD>`` block
# so the agent can see "what got done in this period" alongside the
# usual journals / tasks / statistics. The block is sourced from a
# ``status=completed`` query scoped to the window via
# ``completed_at_start`` / ``completed_at_end``, sorted by completion
# time descending, and rendered after ``<TASKS>``.


def _task_with_completed_at(
    uid: str, *, completed_at: str | None = None, **overrides
) -> dict:
    """Build a task payload with a ``completed_at`` field.

    Default ``status="completed"`` so the same payload can be served
    by both the ``status=completed`` query and the completed-in-period
    block without manual overrides.
    """
    base = {
        "uid": uid,
        "title": f"Completed {uid}",
        "description": None,
        "status": "completed",
        "assigned_date": None,
        "hard_deadline": None,
        "scheduled_start": None,
        "duration_minutes": None,
        "priority": None,
        "project_id": None,
        "completed_at": completed_at,
        "created": None,
        "modified": None,
    }
    base.update(overrides)
    return base


def test_build_overview_day_renders_completed_in_period_block(client, router, monkeypatch):
    """Day overview renders the new ``<COMPLETED_IN_PERIOD>`` block
    and includes the completed task from the wire response."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        done = _task_with_completed_at(
            "c1", completed_at="2026-01-15T10:30:00Z"
        )
        # The completed query is a separate URL hit from the journal
        # + overdue + assigned queries; mock all of them with the
        # completed-task payload so any path that asks for it gets it.
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json(
            "GET", "/productivity/tasks",
            {"items": [done], "total": 1, "offset": 0, "limit": 50},
        )

        result = build_overview(client, "day", today="2026-01-15")
        md = result.markdown
        assert "<COMPLETED_IN_PERIOD>" in md
        assert "</COMPLETED_IN_PERIOD>" in md
        assert "[Task ID: c1]" in md
        assert "completed" in md.lower()
    finally:
        reset_timezone_cache()


def test_build_overview_completed_in_period_block_sends_completed_at_query(client, router, monkeypatch):
    """The overview issues a ``status=completed`` request scoped by
    ``completed_at_start`` / ``completed_at_end`` matching the window."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})

        build_overview(client, "day", today="2026-01-15")
        task_calls = [c for c in router.calls if "/tasks" in str(c.url)]
        completed_calls = [
            c for c in task_calls
            if "status=completed" in str(c.url)
        ]
        assert len(completed_calls) >= 1, (
            "Expected at least one completed task query, got: " +
            ", ".join(str(c.url) for c in task_calls)
        )
        url = str(completed_calls[0].url)
        assert "completed_at_start=" in url
        assert "completed_at_end=" in url
        # Day window: start=today UTC, end=tomorrow UTC (next day).
        assert "completed_at_start=2026-01-15T00%3A00%3A00Z" in url or \
               "completed_at_start=2026-01-15T00:00:00Z" in url
        assert "completed_at_end=2026-01-16T00%3A00%3A00Z" in url or \
               "completed_at_end=2026-01-16T00:00:00Z" in url
    finally:
        reset_timezone_cache()


def test_build_overview_completed_in_period_sorted_by_completed_at_desc(client, router, monkeypatch):
    """Most recently completed tasks appear first."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        older = _task_with_completed_at(
            "older", completed_at="2026-01-15T08:00:00Z"
        )
        newer = _task_with_completed_at(
            "newer", completed_at="2026-01-15T17:00:00Z"
        )
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json(
            "GET", "/productivity/tasks",
            {"items": [older, newer], "total": 2, "offset": 0, "limit": 50},
        )

        result = build_overview(client, "day", today="2026-01-15")
        md = result.markdown
        # The newer task appears in the markdown before the older one.
        assert md.index("[Task ID: newer]") < md.index("[Task ID: older]")
    finally:
        reset_timezone_cache()


def test_build_overview_completed_in_period_empty_state_message(client, router, monkeypatch):
    """When no completions fall in the window, the block renders an
    explicit empty-state note (not silently omitted) so the agent
    sees the absence as data, not a missing feature."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})

        result = build_overview(client, "day", today="2026-01-15")
        md = result.markdown
        assert "<COMPLETED_IN_PERIOD>" in md
        assert "_No tasks were completed in this window._" in md
    finally:
        reset_timezone_cache()


def test_build_overview_week_includes_completed_in_period_block(client, router, monkeypatch):
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        done = _task_with_completed_at(
            "wk-c1", completed_at="2026-01-14T12:00:00Z"
        )
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json(
            "GET", "/productivity/tasks",
            {"items": [done], "total": 1, "offset": 0, "limit": 50},
        )

        result = build_overview(client, "week", today="2026-01-15")
        assert "<COMPLETED_IN_PERIOD>" in result.markdown
        assert "[Task ID: wk-c1]" in result.markdown
    finally:
        reset_timezone_cache()


def test_build_overview_month_includes_completed_in_period_block(client, router, monkeypatch):
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        done = _task_with_completed_at(
            "m-c1", completed_at="2026-01-10T09:00:00Z"
        )
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json(
            "GET", "/productivity/tasks",
            {"items": [done], "total": 1, "offset": 0, "limit": 50},
        )

        result = build_overview(client, "month", today="2026-01-15")
        assert "<COMPLETED_IN_PERIOD>" in result.markdown
        assert "[Task ID: m-c1]" in result.markdown
    finally:
        reset_timezone_cache()


def test_build_overview_year_includes_completed_in_period_block(client, router, monkeypatch):
    """Year horizon: the regular task list is omitted, but the
    completed-in-period block still renders — that's the whole reason
    the new query is year-only at the year horizon."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        done = _task_with_completed_at(
            "y-c1", completed_at="2026-03-15T14:00:00Z"
        )
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json(
            "GET", "/productivity/tasks",
            {"items": [done], "total": 1, "offset": 0, "limit": 50},
        )

        result = build_overview(client, "year", today="2026-06-15")
        md = result.markdown
        # Year still gets the completed-in-period block.
        assert "<COMPLETED_IN_PERIOD>" in md
        assert "[Task ID: y-c1]" in md
        # And the regular task block stays omitted.
        assert "Task list omitted at the year horizon" in md
    finally:
        reset_timezone_cache()


def test_build_overview_year_completed_in_period_uses_year_window_bounds(client, router, monkeypatch):
    """Year horizon: ``completed_at_start`` / ``completed_at_end``
    span the full calendar year (``[Jan 1, next Jan 1)``)."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})

        build_overview(client, "year", today="2026-06-15")
        task_calls = [c for c in router.calls if "/tasks" in str(c.url)]
        completed_calls = [
            c for c in task_calls if "status=completed" in str(c.url)
        ]
        assert len(completed_calls) == 1  # year: only the completed query
        url = str(completed_calls[0].url)
        assert "completed_at_start=2026-01-01T00%3A00%3A00Z" in url or \
               "completed_at_start=2026-01-01T00:00:00Z" in url
        assert "completed_at_end=2027-01-01T00%3A00%3A00Z" in url or \
               "completed_at_end=2027-01-01T00:00:00Z" in url
    finally:
        reset_timezone_cache()


def test_build_overview_completed_in_period_truncates_with_footer(client, router, monkeypatch):
    """When the completed count exceeds the truncation limit, the
    block shows the cap plus a hint to use ``tasks list`` for more."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        # Day limit is 30; emit 35 completed tasks.
        items = [
            _task_with_completed_at(
                f"c{i:02d}", completed_at=f"2026-01-15T{i % 24:02d}:00:00Z"
            )
            for i in range(35)
        ]
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json(
            "GET", "/productivity/tasks",
            {"items": items, "total": 35, "offset": 0, "limit": 50},
        )

        result = build_overview(client, "day", today="2026-01-15")
        md = result.markdown
        # Truncation footer mentions the cap and the count.
        assert "Showing 30 of 35 completed" in md
        # Hint to use tasks list with the right flags.
        assert "genesis tasks list" in md
        assert "--completed-at-start" in md
        assert "--completed-at-end" in md
    finally:
        reset_timezone_cache()


def test_build_overview_completed_in_period_under_limit_no_footer(client, router, monkeypatch):
    """When the completed count is under the cap, no truncation footer."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        done = _task_with_completed_at("c1", completed_at="2026-01-15T10:00:00Z")
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json(
            "GET", "/productivity/tasks",
            {"items": [done], "total": 1, "offset": 0, "limit": 50},
        )

        result = build_overview(client, "day", today="2026-01-15")
        md = result.markdown
        assert "Showing 1 of 1 completed" in md
        # No "Use tasks list" hint when nothing was truncated.
        assert "Use" not in md.split("</COMPLETED_IN_PERIOD>")[0].split(
            "Showing 1 of 1 completed"
        )[1]
    finally:
        reset_timezone_cache()


def test_build_overview_completed_in_period_dedupes_across_queries(client, router, monkeypatch):
    """The completed-in-period query and the overdue (review-mode)
    query can both return the same task. The block must dedupe."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        # Same task returned by both queries (review-mode month with
        # include_completed=true).
        shared = _task_with_completed_at(
            "shared", completed_at="2026-01-05T10:00:00Z"
        )
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json(
            "GET", "/productivity/tasks",
            {"items": [shared], "total": 1, "offset": 0, "limit": 50},
        )

        result = build_overview(client, "month", offset=-1, today="2026-02-15")
        # Single occurrence in the rendered block.
        # The string appears exactly once in <COMPLETED_IN_PERIOD>.
        body_start = result.markdown.index("<COMPLETED_IN_PERIOD>")
        body_end = result.markdown.index("</COMPLETED_IN_PERIOD>")
        body = result.markdown[body_start:body_end]
        assert body.count("[Task ID: shared]") == 1
    finally:
        reset_timezone_cache()


def test_build_overview_completed_tasks_in_json_output(client, router, monkeypatch):
    """The ``--json`` payload carries ``completed_tasks`` so a
    structured consumer (or a test) can read the list without
    parsing markdown."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        done = _task_with_completed_at("c1", completed_at="2026-01-15T10:00:00Z")
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json(
            "GET", "/productivity/tasks",
            {"items": [done], "total": 1, "offset": 0, "limit": 50},
        )

        result = build_overview(client, "day", today="2026-01-15")
        assert len(result.completed_tasks) == 1
        assert result.completed_tasks[0].uid == "c1"
        assert result.total_completed_tasks_returned == 1
    finally:
        reset_timezone_cache()


def test_build_overview_completed_in_period_block_positioned_after_tasks(client, router, monkeypatch):
    """The reading order is: ``<TASKS>`` → ``<STATISTICS>`` → ``<XP>``
    → ``<COMPLETED_IN_PERIOD>``. The stats + gamification blocks sit
    *after* the open-task agenda and *before* the "what got done"
    block, so the agent reads task data in the order: agenda,
    summary metrics, gamification metrics, what got done.

    The game layer is disabled in this test (no ``/game/character``
    handler registered → 404 → caught and the ``<XP>`` block is
    skipped), so the chain reduces to ``TASKS → STATISTICS →
    COMPLETED_IN_PERIOD``.
    """
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})
        router.add_json("GET", "/productivity/statistics", _statistics_payload())

        result = build_overview(client, "day", today="2026-01-15")
        md = result.markdown
        tasks_pos = md.index("</TASKS>")
        stats_pos = md.index("<STATISTICS")
        completed_pos = md.index("<COMPLETED_IN_PERIOD>")
        assert tasks_pos < stats_pos < completed_pos, (
            f"Block order wrong: tasks={tasks_pos} stats={stats_pos} "
            f"completed={completed_pos}"
        )
        # Game layer is disabled in this fixture (no /game/character
        # handler), so ``<XP>`` is omitted entirely — not sandwiched
        # between STATISTICS and COMPLETED_IN_PERIOD.
        assert "<XP" not in md
    finally:
        reset_timezone_cache()


def test_build_overview_future_window_skips_completed_query(client, router, monkeypatch):
    """A future day window doesn't even issue the completed query —
    nothing can be complete there yet, so the block is empty but
    present (with the empty-state note)."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})

        result = build_overview(client, "day", offset=5, today="2026-01-15")
        # No completed query on the wire.
        task_calls = [c for c in router.calls if "/tasks" in str(c.url)]
        assert not any("status=completed" in str(c.url) for c in task_calls)
        # But the block still renders.
        assert "<COMPLETED_IN_PERIOD>" in result.markdown
        assert "_No tasks were completed in this window._" in result.markdown
    finally:
        reset_timezone_cache()


# ---------------------------------------------------------------------------
# Task-type journal entries: the overview must tolerate them
# ---------------------------------------------------------------------------


def test_filter_journals_by_window_decodes_a_task_type_entry():
    """Regression for the crash that motivated the task-linked-journal
    work: ``JournalEntryOut`` is decoded here, and a ``type: "task"``
    entry used to raise a pydantic ValidationError."""
    from my_extensions.genesis.overview import _filter_journals_by_window

    out = _filter_journals_by_window(
        [
            {
                "uid": "j-task",
                "type": "task",
                "date": "2026-01-15",
                "reference_date": None,
                "title": "Shipped the CLI patch",
                "content": "Worked on the thing.",
                "project_id": None,
                "task_id": "t-abc",
                "created": None,
                "modified": None,
            }
        ],
        "2026-01-01",
        "2026-01-31",
    )
    assert len(out) == 1
    assert out[0].type.value == "task"
    assert out[0].task_id == "t-abc"


def test_build_overview_tolerates_a_task_type_journal(client, router):
    """A task-type entry in a journal response must not break the
    overview: it decodes and surfaces in the "other entries" section
    (it is not an expected slot), and the report is deterministic."""
    router.add_json(
        "GET", "/productivity/journals",
        {
            "items": [
                _journal_d(
                    "j-task",
                    type="task",
                    date="2026-01-15",
                    title="Shipped the CLI patch",
                    content="Worked on the thing.",
                    task_id="t-abc",
                )
            ],
            "total": 1,
            "offset": 0,
            "limit": 30,
        },
    )
    router.add_json(
        "GET", "/productivity/tasks",
        {"items": [], "total": 0, "offset": 0, "limit": 50},
    )

    result = build_overview(client, "day", today="2026-01-15")
    md = result.markdown
    assert "_Other entries in the response (not expected slots):_" in md
    assert "Shipped the CLI patch" in md
    assert "j-task" in md
    # Deterministic: the same input renders the same report.
    again = build_overview(client, "day", today="2026-01-15")
    assert again.markdown == md


# ---------------------------------------------------------------------------
# Journal slot index rendering (the <JOURNALS> index, not a content dump)
# ---------------------------------------------------------------------------


def test_build_overview_day_journal_index_lines(client, router):
    """Day overview renders one labelled line per expected slot; journal
    content never appears inline."""
    briefing = _journal_d("br", type="briefing", date="2026-01-15", content="B" * 12345)
    today = _journal_d("td", type="daily", date="2026-01-15", content="T" * 2048)
    yesterday = _journal_d("yd", type="daily", date="2026-01-14", content="Y" * 1024)
    router.add_json(
        "GET", "/productivity/journals",
        {"items": [briefing, today, yesterday], "total": 3, "offset": 0, "limit": 30},
    )
    router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})

    result = build_overview(client, "day", today="2026-01-15")
    md = result.markdown

    # All expected slots render, filled ones with uid + size.
    assert "Today's journal: [td] (2.0 KB)" in md
    assert "Yesterday's journal: [yd] (1.0 KB)" in md
    assert "Today's briefing: [br] (12.1 KB)" in md
    # Unfilled slots: monthly + yearly.
    assert "This month's journal (January): [missing — no entry created]" in md
    assert "Yearly journal for 2026: [missing — no entry created]" in md

    # No content inlines, even for a 12 KB briefing.
    assert "B" * 100 not in md
    # Ordering: yearly first, then monthly, briefing, then dailies newest-first.
    assert md.index("Yearly journal") < md.index("This month's journal")
    assert md.index("This month's journal") < md.index("Today's briefing")
    assert md.index("Today's briefing") < md.index("Today's journal")
    assert md.index("Today's journal") < md.index("Yesterday's journal")


def test_build_overview_week_daily_labels_use_weekday_names(client, router):
    """Week overview: each of the 7 daily slots carries a plain-words
    label with its weekday and date; present dailies show their uid."""
    monday = _journal_d("mon", type="daily", date="2026-01-12")
    router.add_json(
        "GET", "/productivity/journals",
        {"items": [monday], "total": 1, "offset": 0, "limit": 30},
    )
    router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})

    result = build_overview(client, "week", today="2026-01-15")
    md = result.markdown

    assert "Daily journal for Mon 2026-01-12: [mon]" in md
    assert "Daily journal for Sun 2026-01-18: [missing — no entry created]" in md
    # 2026-01-15 is the reference date, so its slot is labeled by role.
    assert "Today's journal: [missing — no entry created]" in md
    # Monthly + yearly anchors present.
    assert "This month's journal (January): [missing — no entry created]" in md
    assert "Yearly journal for 2026: [missing — no entry created]" in md


def test_build_overview_journal_index_never_inlines_content(client, router):
    """A long journal's content never appears in the overview markdown;
    only the index line with its size does."""
    big = _journal_d(
        "big", type="daily", date="2026-01-15",
        content="SENTINEL-LINE " * 5000,  # 68.4 KB, well past any old limit
    )
    router.add_json(
        "GET", "/productivity/journals",
        {"items": [big], "total": 1, "offset": 0, "limit": 30},
    )
    router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})

    result = build_overview(client, "day", today="2026-01-15")
    md = result.markdown
    assert "SENTINEL-LINE" not in md
    assert "truncated" not in md.lower()
    assert "Today's journal: [big] (68.4 KB)" in md


def test_build_overview_day_renders_day_before_line_when_present(client, router):
    """Day horizon: the day-before daily (fetched for context) renders as
    its own labelled line after Yesterday's; a missing day-before shows
    no line at all."""
    today = _journal_d("td", type="daily", date="2026-01-15")
    yesterday = _journal_d("yd", type="daily", date="2026-01-14")
    day_before = _journal_d("db", type="daily", date="2026-01-13")
    router.add_json(
        "GET", "/productivity/journals",
        {"items": [today, yesterday, day_before], "total": 3, "offset": 0, "limit": 30},
    )
    router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})

    result = build_overview(client, "day", today="2026-01-15")
    md = result.markdown

    assert "Day-before-yesterday's journal: [db]" in md
    # Positioned after yesterday's line.
    assert md.index("Yesterday's journal") < md.index("Day-before-yesterday's journal")
    # The day-before is not an expected slot: its presence does not
    # remove it from the missing check, and its absence renders no line
    # (covered by test_build_overview_day_fetches_day_before_for_context).
    assert "2026-01-13" not in [s.label for s in result.missing_slots]


# ---------------------------------------------------------------------------
# The list fetches carry a limit (and every page)
# ---------------------------------------------------------------------------


def test_the_overview_fetches_send_a_limit(client, router):
    """Every journal/task fetch carries an explicit ``limit``.

    The API's collection endpoints default to a page size of 50, so a
    fetch without a limit would silently truncate the report.
    """
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
    router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})

    build_overview(client, "day", today="2026-01-15")

    list_calls = [
        c for c in router.calls
        if "/journals" in str(c.url) or "/tasks" in str(c.url)
    ]
    assert list_calls
    for call in list_calls:
        assert call.url.params.get("limit"), f"{call.url} carries no limit"


def test_the_overview_paginates_beyond_the_first_page(client, router):
    """The overview fetches every page, not just the first one."""
    router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})

    total = 250

    def tasks_handler(request: httpx.Request) -> httpx.Response:
        router.calls.append(request)
        offset = int(request.url.params.get("offset", 0))
        limit = int(request.url.params.get("limit", 50))
        items = [
            _task_d(f"t{i}")
            for i in range(offset, min(offset + limit, total))
        ]
        return httpx.Response(
            200,
            json={
                "items": items,
                "total": total,
                "offset": offset,
                "limit": limit,
            },
            request=request,
        )

    router.handlers.append(("GET /productivity/tasks", tasks_handler))

    result = build_overview(client, "day", today="2026-01-15")

    # A second page was requested (offset 200 after the first 200).
    offsets = {
        int(c.url.params.get("offset", 0))
        for c in router.calls if "/tasks" in str(c.url)
    }
    assert 200 in offsets, f"no second page was fetched (offsets: {offsets})"
    # Every task made it into the report — no silent truncation.
    assert len(result.tasks) == total
    assert {t.uid for t in result.tasks} == {f"t{i}" for i in range(total)}
