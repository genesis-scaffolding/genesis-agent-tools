"""Tests for my_extensions.genesis.api.client."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Callable

import httpx
import pytest

from my_extensions.genesis.api.client import GenesisAPIError, GenesisClient
from my_extensions.genesis.api_paths import API_PREFIX
from my_extensions.genesis.auth import AuthClient, TokenStore
from my_extensions.genesis.models import (
    ActivityEventKind,
    BacklogSpec,
    ContactUpdateIn,
    JournalEntryCreateIn,
    JournalEntryUpdateIn,
    ProjectCreateIn,
    ProjectUpdateIn,
    RecurrenceSeriesUpdateIn,
    TaskBatchItemIn,
    TaskCreateIn,
    TaskUpdateIn,
)


# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------


def _make_response(
    request: httpx.Request, status: int, body: dict | list | None = None
) -> httpx.Response:
    return httpx.Response(status, json=body, request=request)


class _MockRouter:
    """Routes requests to canned responses, capturing all calls."""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.handlers: list[tuple[str, Callable[[httpx.Request], httpx.Response]]] = []

    def add(
        self,
        method: str,
        path: str,
        status: int,
        body: dict | list | None = None,
    ) -> None:
        """Register a canned response. ``path`` may contain ``{uid}``-style placeholders."""
        def handler(request: httpx.Request) -> httpx.Response:
            self.calls.append(request)
            return _make_response(request, status, body)

        self.handlers.append((f"{method.upper()} {path}", handler))

    def handler(self, request: httpx.Request) -> httpx.Response:
        # The router only serves the versioned API: a request whose path
        # does not carry the prefix is a client bug, not a routing miss,
        # so it is failed loudly. Every route registration therefore
        # enforces the prefix.
        path = request.url.path
        if path != API_PREFIX and not path.startswith(API_PREFIX + "/"):
            return _make_response(
                request, 500,
                {"detail": f"missing API prefix: {path}"},
            )
        # The API version prefix is stripped before matching: the
        # registered patterns describe the route, not the version.
        target = f"{request.method.upper()} {self._strip_prefix(path)}"
        for pattern, h in self.handlers:
            if self._matches(pattern, target):
                return h(request)
        return _make_response(request, 404, {"detail": f"unmocked: {target}"})

    @staticmethod
    def _strip_prefix(path: str) -> str:
        if path == API_PREFIX:
            return "/"
        if path.startswith(API_PREFIX + "/"):
            return path[len(API_PREFIX):]
        return path

    @staticmethod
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
    """Write a valid token file and return its path."""
    path = tmp_path / "tokens.json"
    path.write_text(json.dumps({
        "access_token": "test-access",
        "refresh_token": "test-refresh",
        "token_type": "bearer",
        "expires_at": 9_999_999_999.0,
    }))
    return path


@pytest.fixture
def router() -> _MockRouter:
    return _MockRouter()


@pytest.fixture
def client(stored_token: Path, base_url: str, router: _MockRouter) -> GenesisClient:
    auth = AuthClient(base_url, store=TokenStore(stored_token))
    http_client = httpx.Client(transport=httpx.MockTransport(router.handler))
    return GenesisClient(base_url, auth, client=http_client, username="alice")


# ---------------------------------------------------------------------------
# Auth passthrough
# ---------------------------------------------------------------------------


def test_login_delegates_to_auth_client(stored_token, base_url):
    auth = AuthClient(base_url, store=TokenStore(stored_token))
    c = GenesisClient(base_url, auth, username="alice")
    assert hasattr(c, "login")
    assert hasattr(c, "logout")


def test_logout_clears_tokens(stored_token, base_url):
    auth = AuthClient(base_url, store=TokenStore(stored_token))
    c = GenesisClient(base_url, auth, username="alice")
    c.logout()
    assert auth.current() is None


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------


def _task_payload(uid: str = "t1") -> dict:
    return {
        "uid": uid,
        "title": "Test task",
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


def test_list_tasks(client, base_url, router):
    router.add(
        "GET", "/productivity/tasks", 200,
        {"items": [_task_payload()], "total": 1, "offset": 0, "limit": 50},
    )
    out = client.list_tasks(status="needs-action")
    assert out.total == 1
    assert out.items[0].uid == "t1"
    # Auth header sent.
    assert router.calls[0].headers["Authorization"] == "Bearer test-access"


def test_list_tasks_drops_none_query_params(client, base_url, router):
    router.add(
        "GET", "/productivity/tasks", 200,
        {"items": [], "total": 0, "offset": 0, "limit": 50},
    )
    client.list_tasks(status="needs-action", search_query=None, project_id="p1")
    url = router.calls[0].url
    assert "status=needs-action" in str(url)
    assert "project_id=p1" in str(url)
    assert "search_query" not in str(url)


def test_list_tasks_passes_completed_at_params(client, base_url, router):
    """``completed_at_start`` / ``completed_at_end`` reach the wire."""
    router.add(
        "GET", "/productivity/tasks", 200,
        {"items": [], "total": 0, "offset": 0, "limit": 50},
    )
    client.list_tasks(
        status="completed",
        completed_at_start="2026-01-15T00:00:00Z",
        completed_at_end="2026-01-16T00:00:00Z",
    )
    url = str(router.calls[0].url)
    assert "status=completed" in url
    assert "completed_at_start=2026-01-15T00%3A00%3A00Z" in url or \
           "completed_at_start=2026-01-15T00:00:00Z" in url
    assert "completed_at_end=2026-01-16T00%3A00%3A00Z" in url or \
           "completed_at_end=2026-01-16T00:00:00Z" in url


def test_list_tasks_drops_none_completed_at_params(client, base_url, router):
    """When ``completed_at_*`` are None, they're stripped from the wire."""
    router.add(
        "GET", "/productivity/tasks", 200,
        {"items": [], "total": 0, "offset": 0, "limit": 50},
    )
    client.list_tasks(completed_at_start=None, completed_at_end=None)
    url = str(router.calls[0].url)
    assert "completed_at_start" not in url
    assert "completed_at_end" not in url


def test_list_tasks_forwards_the_tag_and_the_presence_filters(client, base_url, router):
    """The tag and the two presence filters reach the wire."""
    router.add(
        "GET", "/productivity/tasks", 200,
        {"items": [], "total": 0, "offset": 0, "limit": 50},
    )
    client.list_tasks(tag="state:planned", has_project=True, has_series=False)
    url = str(router.calls[0].url)
    assert "tag=state%3Aplanned" in url or "tag=state:planned" in url
    assert "has_project=true" in url
    assert "has_series=false" in url


def test_list_tasks_drops_an_absent_presence_filter(client, base_url, router):
    """An absent filter is not sent: the server applies its own default."""
    router.add(
        "GET", "/productivity/tasks", 200,
        {"items": [], "total": 0, "offset": 0, "limit": 50},
    )
    client.list_tasks()
    url = str(router.calls[0].url)
    assert "has_project" not in url
    assert "has_series" not in url
    assert "tag=" not in url


def test_update_task_sends_the_whole_tag_list(client, base_url, router):
    """The tags are a whole-list replace on the wire."""
    router.add("PATCH", "/productivity/tasks/{uid}", 200, _task_payload("t1"))
    client.update_task("t1", TaskUpdateIn(tags=["se", "state:planned"]))
    payload = json.loads(router.calls[0].content)
    assert payload == {"tags": ["se", "state:planned"]}


def test_read_task_returns_none_on_404(client, base_url, router):
    router.add("GET", "/productivity/tasks/{uid}", 404, {"detail": "not found"})
    assert client.read_task("missing") is None


def test_read_task_returns_task(client, base_url, router):
    router.add("GET", "/productivity/tasks/{uid}", 200, _task_payload("abc"))
    task = client.read_task("abc")
    assert task is not None
    assert task.uid == "abc"


def test_create_task_posts_body(client, base_url, router):
    router.add("POST", "/productivity/tasks", 201, _task_payload("new"))
    body = TaskCreateIn(title="Created", assigned_date=date(2026, 1, 15))
    task = client.create_task(body)
    assert task.uid == "new"
    payload = json.loads(router.calls[0].content)
    assert payload["title"] == "Created"
    assert payload["assigned_date"] == "2026-01-15"


def test_update_task_patches_excluding_unset(client, base_url, router):
    router.add("PATCH", "/productivity/tasks/{uid}", 200, _task_payload("abc"))
    body = TaskUpdateIn(title="Updated", status="in-progress")
    client.update_task("abc", body)
    payload = json.loads(router.calls[0].content)
    assert payload == {"title": "Updated", "status": "in-progress"}


def test_update_task_sends_an_explicit_null_for_a_clear(client, base_url, router):
    """A deliberate clear is an explicit ``null`` on the field."""
    router.add("PATCH", "/productivity/tasks/{uid}", 200, _task_payload("abc"))
    body = TaskUpdateIn(assigned_date=None)
    client.update_task("abc", body)
    payload = json.loads(router.calls[0].content)
    assert payload == {"assigned_date": None}


def test_batch_update_tasks_patches_the_batch_endpoint(client, base_url, router):
    router.add(
        "PATCH", "/productivity/tasks/batch", 200,
        {"items": [_task_payload("abc")], "errors": []},
    )
    out = client.batch_update_tasks(
        [TaskBatchItemIn(uid="abc", title="Updated", status="in-progress")]
    )
    payload = json.loads(router.calls[0].content)
    assert payload == {
        "items": [{"uid": "abc", "title": "Updated", "status": "in-progress"}]
    }
    assert [item.uid for item in out.items] == ["abc"]
    assert out.errors == []


def test_batch_update_tasks_reports_the_failing_item(client, base_url, router):
    router.add(
        "PATCH", "/productivity/tasks/batch", 200,
        {"items": [], "errors": [{"uid": "abc", "detail": "Task not found"}]},
    )
    out = client.batch_update_tasks([TaskBatchItemIn(uid="abc")])
    assert out.items == []
    assert out.errors[0].uid == "abc"
    assert out.errors[0].detail == "Task not found"


def test_batch_update_tasks_raises_on_a_missing_endpoint(client, base_url, router):
    """A backend without the batch endpoint answers 404."""
    router.add("PATCH", "/productivity/tasks/batch", 404, {"detail": "Not Found"})
    with pytest.raises(GenesisAPIError) as excinfo:
        client.batch_update_tasks([TaskBatchItemIn(uid="abc")])
    assert excinfo.value.status == 404


def test_the_client_reuses_one_http_client(stored_token, base_url, router):
    """One client per instance keeps the connection alive."""
    router.add("GET", "/productivity/projects", 200, {"items": [], "total": 0, "offset": 0, "limit": 50})
    auth = AuthClient(base_url, store=TokenStore(stored_token))
    c = GenesisClient(base_url, auth, username="alice")
    try:
        first = c._client()
        second = c._client()
        assert first is second
    finally:
        c.close()


def test_delete_task_returns_true_on_success(client, base_url, router):
    router.add("DELETE", "/productivity/tasks/{uid}", 204, None)
    assert client.delete_task("abc") is True


def test_delete_task_returns_false_on_404(client, base_url, router):
    router.add("DELETE", "/productivity/tasks/{uid}", 404, {"detail": "not found"})
    assert client.delete_task("missing") is False


def test_delete_task_can_cancel_its_series(client, base_url, router):
    router.add("DELETE", "/productivity/tasks/{uid}", 204, None)
    assert client.delete_task("abc", cancel_series=True) is True
    assert router.calls[0].url.params["cancel_series"] == "true"


def test_list_tasks_can_filter_by_series_uid(client, base_url, router):
    router.add(
        "GET", "/productivity/tasks", 200,
        {"items": [], "total": 0, "offset": 0, "limit": 50},
    )
    client.list_tasks(series_uid="r-abc")
    assert router.calls[0].url.params["series_uid"] == "r-abc"


# ---------------------------------------------------------------------------
# Recurrence series
# ---------------------------------------------------------------------------


def _series_summary_payload(uid: str = "r-abc") -> dict:
    return {
        "uid": uid,
        "title": "Pay rent",
        "project_id": "p-1",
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


def _series_payload(uid: str = "r-abc") -> dict:
    return {
        "uid": uid,
        "frequency": "monthly",
        "interval": 1,
        "anchor": "assigned_date",
        "start_date": "2026-11-21",
        "end_date": None,
        "materialized_future_count": 4,
        "active": True,
        "stop_reason": None,
        "current_task_uid": "t-current",
        "next_occurrence_date": "2026-12-21",
        "future_occurrences": [
            {"uid": "t-future", "index": 1, "occurrence_date": "2026-12-21"}
        ],
        "template": {
            "title": "Pay rent",
            "description": None,
            "project_id": "p-1",
            "priority": None,
            "scheduled_duration": None,
            "deadline_local_time": None,
            "scheduled_local_time": None,
            "assigned_offset_days": 0,
            "deadline_offset_days": None,
            "scheduled_offset_days": None,
        },
    }


def test_list_recurrence_series_uses_the_discovery_endpoint(client, base_url, router):
    router.add(
        "GET", "/productivity/recurrences", 200,
        {"items": [_series_summary_payload()], "total": 1},
    )
    out = client.list_recurrence_series()
    assert out.total == 1
    assert out.items[0].uid == "r-abc"
    assert out.items[0].frequency.value == "monthly"


def test_read_recurrence_series_returns_none_on_404(client, base_url, router):
    router.add(
        "GET", "/productivity/recurrences/{uid}", 404,
        {"detail": "Recurrence series not found"},
    )
    assert client.read_recurrence_series("missing") is None


def test_read_recurrence_series_returns_the_inspection_state(client, base_url, router):
    router.add("GET", "/productivity/recurrences/{uid}", 200, _series_payload())
    out = client.read_recurrence_series("r-abc")
    assert out is not None
    assert out.uid == "r-abc"
    assert out.future_occurrences[0].uid == "t-future"


def test_update_recurrence_series_excludes_unset_fields(client, base_url, router):
    router.add(
        "PATCH", "/productivity/recurrences/{uid}", 200,
        {
            "series_uid": "r-abc",
            "active": True,
            "end_date": None,
            "materialized_future_count": 4,
            "current_task_uid": "t-current",
            "next_occurrence_date": "2026-12-21",
            "updated_task_uids": ["t-current"],
            "created_task_uids": [],
            "canceled_task_uids": [],
        },
    )
    body = RecurrenceSeriesUpdateIn(interval=2)
    out = client.update_recurrence_series("r-abc", body)
    assert out.series_uid == "r-abc"
    assert json.loads(router.calls[0].content) == {"interval": 2}


def test_cancel_recurrence_series_uses_the_cancel_endpoint(client, base_url, router):
    router.add(
        "POST", "/productivity/recurrences/{uid}/cancel", 200,
        {"series_uid": "r-abc", "canceled_uids": ["t-future"], "active": False},
    )
    out = client.cancel_recurrence_series("r-abc")
    assert out.series_uid == "r-abc"
    assert out.canceled_uids == ["t-future"]
    assert out.active is False


# ---------------------------------------------------------------------------
# Activity events (ADR-048)
# ---------------------------------------------------------------------------


def _event_payload(uid: str = "e1") -> dict:
    return {
        "uid": uid,
        "kind": "progress",
        "text": "stage landed",
        "task_id": "t1",
        "project_id": None,
        "occurred_at": "2026-12-19T10:00:00Z",
        "created": "2026-12-19T10:00:00Z",
    }


def test_list_task_events(client, base_url, router):
    router.add(
        "GET", "/productivity/tasks/{uid}/events", 200,
        {"items": [_event_payload()], "total": 1, "offset": 0, "limit": 30},
    )
    out = client.list_task_events("t1", kind=["progress"], limit=10, offset=0)
    assert out.total == 1
    assert out.items[0].uid == "e1"
    assert out.items[0].kind == ActivityEventKind.PROGRESS
    url = str(router.calls[0].url)
    assert "kind=progress" in url
    assert "limit=10" in url


def test_append_task_event(client, base_url, router):
    router.add("POST", "/productivity/tasks/{uid}/events", 201, _event_payload())
    event = client.append_task_event("t1", text="stage landed", kind="progress")
    assert event.text == "stage landed"
    payload = json.loads(router.calls[0].content)
    assert payload == {"text": "stage landed", "kind": "progress"}


def test_list_project_events(client, base_url, router):
    router.add(
        "GET", "/productivity/projects/{uid}/events", 200,
        {"items": [_event_payload()], "total": 1, "offset": 0, "limit": 30},
    )
    out = client.list_project_events("p1")
    assert out.total == 1
    assert out.items[0].uid == "e1"


def test_append_project_event(client, base_url, router):
    router.add("POST", "/productivity/projects/{uid}/events", 201, _event_payload())
    event = client.append_project_event("p1", text="stage landed")
    assert event.uid == "e1"
    payload = json.loads(router.calls[0].content)
    assert payload == {"text": "stage landed", "kind": "progress"}


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------


def _project_payload(uid: str = "p1") -> dict:
    return {
        "uid": uid,
        "name": "Q4",
        "description": None,
        "status": "needs-action",
        "start_date": None,
        "deadline": None,
        "tags": [],
        "backlog": None,
        "created": None,
        "modified": None,
    }


def test_list_projects(client, base_url, router):
    router.add(
        "GET", "/productivity/projects", 200,
        {"items": [_project_payload()], "total": 1, "offset": 0, "limit": 30},
    )
    out = client.list_projects()
    assert out.total == 1
    assert len(out.items) == 1
    assert out.items[0].uid == "p1"
    assert out.offset == 0
    assert out.limit == 30


def test_create_project(client, base_url, router):
    router.add("POST", "/productivity/projects", 201, _project_payload("new"))
    body = ProjectCreateIn(name="Q4 launch")
    proj = client.create_project(body)
    assert proj.uid == "new"


def test_update_project(client, base_url, router):
    router.add("PATCH", "/productivity/projects/{uid}", 200, _project_payload("p1"))
    body = ProjectUpdateIn(name="Renamed")
    client.update_project("p1", body)
    payload = json.loads(router.calls[0].content)
    assert payload == {"name": "Renamed"}


def test_delete_project(client, base_url, router):
    router.add("DELETE", "/productivity/projects/{uid}", 204, None)
    assert client.delete_project("p1") is True


def test_list_projects_forwards_the_backlog_filters(client, base_url, router):
    """The tag, the designation and the backlog kind reach the wire."""
    router.add(
        "GET", "/productivity/projects", 200,
        {"items": [], "total": 0, "offset": 0, "limit": 30},
    )
    client.list_projects(tag="se", is_backlog=True, backlog_type="se")
    url = str(router.calls[0].url)
    assert "tag=se" in url
    assert "is_backlog=true" in url
    assert "backlog_type=se" in url


def test_list_projects_drops_an_absent_backlog_filter(client, base_url, router):
    """An absent filter is not sent: the server applies its own default."""
    router.add(
        "GET", "/productivity/projects", 200,
        {"items": [], "total": 0, "offset": 0, "limit": 30},
    )
    client.list_projects()
    url = str(router.calls[0].url)
    assert "is_backlog" not in url
    assert "backlog_type" not in url


def test_update_project_sends_the_tags_and_the_backlog(client, base_url, router):
    """The tags are a whole-list replace; the backlog rides as an object."""
    router.add("PATCH", "/productivity/projects/{uid}", 200, _project_payload("p1"))
    client.update_project(
        "p1",
        ProjectUpdateIn(tags=["se"], backlog=BacklogSpec(type="se", states=["planned"])),
    )
    payload = json.loads(router.calls[0].content)
    assert payload == {
        "tags": ["se"],
        "backlog": {"type": "se", "states": ["planned"]},
    }


def test_update_project_clears_the_backlog_with_an_explicit_null(client, base_url, router):
    router.add("PATCH", "/productivity/projects/{uid}", 200, _project_payload("p1"))
    client.update_project("p1", ProjectUpdateIn(backlog=None))
    payload = json.loads(router.calls[0].content)
    assert payload == {"backlog": None}


# ---------------------------------------------------------------------------
# Journals
# ---------------------------------------------------------------------------


def _journal_payload(uid: str = "j1") -> dict:
    return {
        "uid": uid,
        "type": "daily",
        "date": "2026-01-15",
        "title": None,
        "content": "hello",
        "project_id": None,
        "created": None,
        "modified": None,
    }


def test_list_journals(client, base_url, router):
    router.add(
        "GET", "/productivity/journals", 200,
        {"items": [_journal_payload()], "total": 1, "offset": 0, "limit": 30},
    )
    out = client.list_journals(type="daily")
    assert out.total == 1
    assert out.offset == 0
    assert out.limit == 30


def test_list_journals_by_task_id(client, base_url, router):
    """The ``task_id`` filter goes on the wire — it is how the CLI finds
    the journals linked to a task."""
    router.add(
        "GET", "/productivity/journals", 200,
        {"items": [], "total": 0, "offset": 0, "limit": 30},
    )
    client.list_journals(task_id="t-abc")
    query = router.calls[0].url.params
    assert query["task_id"] == "t-abc"


def test_list_journals_without_task_id_omits_it(client, base_url, router):
    """An unfiltered call is unchanged — ``None`` query values are
    dropped, so the request is byte-identical to before."""
    router.add(
        "GET", "/productivity/journals", 200,
        {"items": [], "total": 0, "offset": 0, "limit": 30},
    )
    client.list_journals(type="daily")
    assert "task_id" not in router.calls[0].url.params


def test_create_journal(client, base_url, router):
    router.add("POST", "/productivity/journals", 201, _journal_payload("new"))
    body = JournalEntryCreateIn(
        type="daily", date=date(2026, 1, 15), content="Today I shipped."
    )
    j = client.create_journal(body)
    assert j.uid == "new"


def test_create_journal_sends_the_task_id(client, base_url, router):
    """The task link is in the create body."""
    router.add("POST", "/productivity/journals", 201, _journal_payload("new"))
    body = JournalEntryCreateIn(
        type="task", date=date(2026, 1, 15), content="Worked on it.",
        task_id="t-abc",
    )
    client.create_journal(body)
    payload = json.loads(router.calls[0].content)
    assert payload["task_id"] == "t-abc"
    assert payload["type"] == "task"


def test_update_journal(client, base_url, router):
    router.add("PATCH", "/productivity/journals/{uid}", 200, _journal_payload("j1"))
    body = JournalEntryUpdateIn(content="new")
    client.update_journal("j1", body)
    payload = json.loads(router.calls[0].content)
    assert payload == {"content": "new"}


def test_update_journal_sends_the_task_id(client, base_url, router):
    """Re-pointing the task link is a body field."""
    router.add("PATCH", "/productivity/journals/{uid}", 200, _journal_payload("j1"))
    body = JournalEntryUpdateIn(task_id="t-abc")
    client.update_journal("j1", body)
    payload = json.loads(router.calls[0].content)
    assert payload["task_id"] == "t-abc"


def test_update_journal_sends_an_explicit_null_for_a_clear(client, base_url, router):
    """Clearing the link is an explicit ``null`` on ``task_id``."""
    router.add("PATCH", "/productivity/journals/{uid}", 200, _journal_payload("j1"))
    body = JournalEntryUpdateIn(task_id=None)
    client.update_journal("j1", body)
    payload = json.loads(router.calls[0].content)
    assert payload == {"task_id": None}


def test_delete_journal(client, base_url, router):
    router.add("DELETE", "/productivity/journals/{uid}", 204, None)
    assert client.delete_journal("j1") is True


# ---------------------------------------------------------------------------
# Time logs
# ---------------------------------------------------------------------------


def _time_log_payload(uid: str = "tl1", category: str = "other") -> dict:
    return {
        "uid": uid,
        "label": "Focus session",
        "start": "2026-01-15T09:00:00Z",
        "due": None,
        "completed_at": None,
        "status": "in-progress",
        "mode": "countup",
        "task_id": None,
        "category": category,
        "description": None,
        "created": None,
        "modified": None,
    }


def test_list_time_log(client, base_url, router):
    router.add(
        "GET", "/productivity/time_log", 200,
        {"items": [_time_log_payload()], "total": 1, "offset": 0, "limit": 30},
    )
    out = client.list_time_log(active_only=True)
    assert out.total == 1
    assert out.offset == 0
    assert out.limit == 30
    assert out.items[0].mode.value == "countup"
    assert out.items[0].category.value == "other"


def test_read_time_log(client, base_url, router):
    router.add("GET", "/productivity/time_log/{uid}", 200, _time_log_payload("tl1", category="work"))
    entry = client.read_time_log("tl1")
    assert entry is not None
    assert entry.uid == "tl1"
    assert entry.category.value == "work"


def test_read_time_log_defaults_category_to_other(client, base_url, router):
    """Server omits ``category`` for legacy entries → model defaults to ``other``."""
    payload = _time_log_payload("tl1")
    del payload["category"]
    router.add("GET", "/productivity/time_log/{uid}", 200, payload)
    entry = client.read_time_log("tl1")
    assert entry is not None
    assert entry.category.value == "other"


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


def test_4xx_raises_genesis_api_error(client, base_url, router):
    router.add("GET", "/productivity/tasks", 422, {"detail": "bad request"})
    with pytest.raises(GenesisAPIError) as exc_info:
        client.list_tasks()
    assert exc_info.value.status == 422
    assert "bad request" in str(exc_info.value)


def test_5xx_raises_genesis_api_error(client, base_url, router):
    router.add("GET", "/productivity/tasks", 500, {"detail": "internal"})
    with pytest.raises(GenesisAPIError):
        client.list_tasks()


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------


def _statistics_payload() -> dict:
    return {
        "period": "this-month",
        "kpis": {
            "total_minutes": 222.2,
            "session_count": 4,
            "avg_minutes": 55.5,
            "tasks_touched": 0,
            "minutes_by_category": {
                "work": 0.0,
                "play": 0.0,
                "workout": 0.0,
                "personal": 0.0,
                "other": 222.2,
            },
        },
        "daily": [
            {"day": "2026-09-09", "minutes": 128.1,
             "minutes_by_category": {
                 "work": 0.0, "play": 0.0, "workout": 0.0,
                 "personal": 0.0, "other": 128.1,
             }},
        ],
        "by_task": [],
        "by_category": [
            {"category": "other", "count": 4, "total_seconds": 13330.0},
            {"category": "work", "count": 0, "total_seconds": 0.0},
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


def test_get_statistics_default_query(client, base_url, router):
    """No params \u2192 server receives an empty query (lets server apply defaults)."""
    router.add("GET", "/productivity/statistics", 200, _statistics_payload())
    out = client.get_statistics()
    assert out.period.value == "this-month"
    assert out.kpis.session_count == 4
    # No None values get serialized, so query should be empty.
    assert str(router.calls[0].url).endswith("/productivity/statistics")


def test_get_statistics_passes_all_params(client, base_url, router):
    router.add("GET", "/productivity/statistics", 200, _statistics_payload())
    client.get_statistics(period="this-month", top_n=5, recent_limit=15)
    url = str(router.calls[0].url)
    assert "period=this-month" in url
    assert "top_n=5" in url
    assert "recent_limit=15" in url


def test_get_statistics_drops_none_params(client, base_url, router):
    router.add("GET", "/productivity/statistics", 200, _statistics_payload())
    client.get_statistics(period="all-time", top_n=None, recent_limit=None)
    url = str(router.calls[0].url)
    assert "period=all-time" in url
    assert "top_n" not in url
    assert "recent_limit" not in url


def test_get_statistics_sends_bearer(client, base_url, router):
    router.add("GET", "/productivity/statistics", 200, _statistics_payload())
    client.get_statistics()
    assert router.calls[0].headers["Authorization"] == "Bearer test-access"


def test_get_statistics_raises_on_500(client, base_url, router):
    router.add("GET", "/productivity/statistics", 500, {"detail": "boom"})
    with pytest.raises(GenesisAPIError) as exc_info:
        client.get_statistics()
    assert exc_info.value.status == 500


def test_login_raises_when_no_username(stored_token, base_url):
    auth = AuthClient(base_url, store=TokenStore(stored_token))
    c = GenesisClient(base_url, auth)  # No username.
    with pytest.raises(RuntimeError, match="Username required"):
        c.login("pw")


# ---------------------------------------------------------------------------
# Missing auth falls through to login (integration-flavored test)
# ---------------------------------------------------------------------------


def test_missing_token_triggers_login(monkeypatch, tmp_path, base_url, router):
    """If no token is on disk, ensure_authenticated should prompt or fail gracefully."""
    # No token file at all.
    store = TokenStore(tmp_path / "missing.json")

    # Provide a login http_post that succeeds.
    def login_post(url, *, data=None, json=None, headers=None):
        req = httpx.Request("POST", url)
        return httpx.Response(
            200,
            json={"access_token": "new", "refresh_token": "new-r", "expires_in": 3600},
            request=req,
        )

    auth = AuthClient(base_url, store=store, http_post=login_post)
    c = GenesisClient(
        base_url, auth, username="alice", password="pw",
        client=httpx.Client(transport=httpx.MockTransport(router.handler)),
    )
    # Stub the actual API call.
    router.add("GET", "/productivity/tasks", 200, {"items": [], "total": 0, "offset": 0, "limit": 50})
    out = c.list_tasks()
    assert out.total == 0
    # And the token got saved.
    assert store.load() is not None
    assert store.load().access_token == "new"


def test_request_translates_auth_runtime_error_to_genesis_api_error(
    monkeypatch, tmp_path, base_url, router
):
    """When the refresh token is dead AND no password is supplied, the
    auth layer raises ``RuntimeError``. ``GenesisClient._request``
    translates that into a clean ``GenesisAPIError(401, ...)`` so the
    CLI handlers print a friendly hint instead of a stack trace.
    """
    from my_extensions.genesis.api.client import GenesisAPIError

    # No tokens on disk, no password, no username — ensure_authenticated
    # will raise ``RuntimeError("No valid tokens and no credentials...")``.
    store = TokenStore(tmp_path / "missing.json")
    auth = AuthClient(base_url, store=store)
    c = GenesisClient(base_url, auth)
    # Stub ``_ensure_auth`` to short-circuit straight to the RuntimeError.
    monkeypatch.setattr(
        c, "_ensure_auth",
        lambda: (_ for _ in ()).throw(RuntimeError("No valid tokens and no credentials.")),
    )
    with pytest.raises(GenesisAPIError) as exc_info:
        c._request("GET", "/productivity/tasks")
    assert exc_info.value.status == 401
    assert "No valid tokens" in str(exc_info.value.body)


# ---------------------------------------------------------------------------
# Focus sessions (start / stop / lodge / discard)
# ---------------------------------------------------------------------------


def test_start_session_countup_omits_task_id(client, router):
    """Countup start; ``task_id=None`` must be OMITTED from the body
    (the server 400s on an empty string)."""
    router.add("POST", "/productivity/time_log", 201, _time_log_payload("s1"))
    entry = client.start_session(label="Gym", category="workout")
    assert entry.uid == "s1"
    body = json.loads(router.calls[-1].content)
    assert body == {"label": "Gym", "mode": "countup", "category": "workout"}
    assert "task_id" not in body
    assert "duration_minutes" not in body


def test_start_session_countdown_includes_duration_and_task(client, router):
    router.add("POST", "/productivity/time_log", 201, _time_log_payload("s2"))
    entry = client.start_session(
        label="Deep work", mode="countdown", duration_minutes=50,
        task_id="t-abc", description="API design",
    )
    body = json.loads(router.calls[-1].content)
    assert body == {
        "label": "Deep work",
        "mode": "countdown",
        "duration_minutes": 50,
        "task_id": "t-abc",
        "description": "API design",
    }


def test_start_session_countdown_without_duration_raises(client, router):
    with pytest.raises(ValueError, match="duration_minutes"):
        client.start_session(label="x", mode="countdown")
    assert router.calls == []


def test_stop_session_empty_body(client, router):
    """Bare stop sends an empty JSON object — the server body param is
    required (no default), so a bodyless POST would 422. The server
    defaults ``completed_at`` to now when it's absent."""
    router.add("POST", "/productivity/time_log/{uid}/stop", 200, _time_log_payload("s3"))
    entry = client.stop_session("s3")
    assert entry.uid == "s3"
    assert json.loads(router.calls[-1].content) == {}


def test_stop_session_with_completed_at_and_category(client, router):
    router.add("POST", "/productivity/time_log/{uid}/stop", 200, _time_log_payload("s4"))
    client.stop_session(
        "s4", completed_at="2026-02-11T14:40:00Z", category="workout"
    )
    body = json.loads(router.calls[-1].content)
    assert body == {"completed_at": "2026-02-11T14:40:00Z", "category": "workout"}


def test_stop_session_409_already_completed(client, router):
    router.add(
        "POST", "/productivity/time_log/{uid}/stop", 409,
        {"detail": "Session already completed"},
    )
    with pytest.raises(GenesisAPIError) as exc_info:
        client.stop_session("s5")
    assert exc_info.value.status == 409
    assert "already completed" in str(exc_info.value)


def test_lodge_completed_session(client, router):
    """Lodge is the retrospective path; ``task_id`` omitted when None."""
    router.add(
        "POST", "/productivity/time_log/completed", 201,
        _time_log_payload("s6"),
    )
    entry = client.lodge_completed_session(
        label="Morning run", start="2026-02-11T06:30:00Z",
        duration_minutes=45, category="workout",
    )
    assert entry.uid == "s6"
    body = json.loads(router.calls[-1].content)
    assert body == {
        "label": "Morning run",
        "start": "2026-02-11T06:30:00Z",
        "duration_minutes": 45,
        "category": "workout",
    }
    assert "task_id" not in body


def test_lodge_completed_session_400_unknown_task(client, router):
    router.add(
        "POST", "/productivity/time_log/completed", 400,
        {"detail": "unknown task_id: t-nope"},
    )
    with pytest.raises(GenesisAPIError) as exc_info:
        client.lodge_completed_session(
            label="x", start="2026-02-11T06:30:00Z",
            duration_minutes=30, task_id="t-nope",
        )
    assert exc_info.value.status == 400
    assert "unknown task_id" in str(exc_info.value)


def test_discard_session(client, router):
    router.add("DELETE", "/productivity/time_log/{uid}", 204)
    assert client.discard_session("s7") is None


def test_discard_session_404(client, router):
    router.add(
        "DELETE", "/productivity/time_log/{uid}", 404,
        {"detail": "Session not found"},
    )
    with pytest.raises(GenesisAPIError) as exc_info:
        client.discard_session("s8")
    assert exc_info.value.status == 404


# ---------------------------------------------------------------------------
# The API version prefix
# ---------------------------------------------------------------------------


def _contact_payload(uid: str = "c1") -> dict:
    return {
        "uid": uid,
        "name": "Victor Prokhorenko",
        "emails": [],
        "phones": [],
        "urls": [],
        "addresses": [],
    }


def test_every_client_path_carries_the_api_prefix(client, base_url, router):
    """Every path the client sends lives under ``/api/v1``.

    The prefix is applied in one place (the URL construction), so one
    client method per route family is enough to prove it: a literal
    path that forgot the prefix would 404 in production.
    """
    router.add(
        "GET", "/productivity/tasks", 200,
        {"items": [], "total": 0, "offset": 0, "limit": 50},
    )
    router.add("GET", "/productivity/tasks/{uid}", 200, _task_payload("t1"))
    router.add("POST", "/productivity/tasks", 201, _task_payload("t1"))
    # Registered before the ``{uid}`` route: the batch path would
    # otherwise be matched by the single-task pattern.
    router.add(
        "PATCH", "/productivity/tasks/batch", 200, {"items": [], "errors": []},
    )
    router.add("PATCH", "/productivity/tasks/{uid}", 200, _task_payload("t1"))
    router.add(
        "GET", "/productivity/projects", 200,
        {"items": [], "total": 0, "offset": 0, "limit": 30},
    )
    router.add("PATCH", "/productivity/projects/{uid}", 200, _project_payload("p1"))
    router.add(
        "GET", "/productivity/contacts", 200,
        {"items": [], "total": 0, "offset": 0, "limit": 30},
    )
    router.add("PATCH", "/productivity/contacts/{uid}", 200, _contact_payload("c1"))
    router.add(
        "GET", "/productivity/journals", 200,
        {"items": [], "total": 0, "offset": 0, "limit": 30},
    )
    router.add("PATCH", "/productivity/journals/{uid}", 200, _journal_payload("j1"))
    router.add(
        "PATCH", "/productivity/recurrences/{uid}", 200,
        {
            "series_uid": "r-abc",
            "active": True,
            "materialized_future_count": 3,
            "updated_task_uids": [],
            "created_task_uids": [],
            "canceled_task_uids": [],
        },
    )
    router.add(
        "GET", "/productivity/time_log", 200,
        {"items": [], "total": 0, "offset": 0, "limit": 30},
    )
    router.add("GET", "/productivity/statistics", 200, _statistics_payload())
    router.add(
        "GET", "/profile", 200,
        {"rows": [], "profile_root": "/srv"},
    )
    router.add("GET", "/game/character", 200, {"progress": []})
    router.add(
        "GET", "/game/character/xp-events", 200,
        {"items": [], "total": 0, "offset": 0, "limit": 30},
    )

    client.list_tasks()
    client.read_task("t1")
    client.create_task(TaskCreateIn(title="x"))
    client.update_task("t1", TaskUpdateIn(title="x"))
    client.batch_update_tasks([TaskBatchItemIn(uid="t1", title="x")])
    client.list_projects()
    client.update_project("p1", ProjectUpdateIn(name="x"))
    client.list_contacts()
    client.update_contact("c1", ContactUpdateIn(name="x"))
    client.list_journals()
    client.update_journal("j1", JournalEntryUpdateIn(title="x"))
    client.update_recurrence_series("r-abc", RecurrenceSeriesUpdateIn(interval=2))
    client.list_time_log()
    client.get_statistics()
    client.list_profiles()
    client.list_stats()
    client.list_xp_events()

    assert router.calls, "no request was made"
    for call in router.calls:
        assert call.url.path.startswith(f"{API_PREFIX}/"), (
            f"{call.method} {call.url.path} is not under {API_PREFIX}"
        )

    # The prefix is only half the contract: the path *after* the prefix
    # must be the expected route. A path that carries the prefix but the
    # wrong route is caught here.
    expected = [
        ("GET", "/productivity/tasks"),
        ("GET", "/productivity/tasks/t1"),
        ("POST", "/productivity/tasks"),
        ("PATCH", "/productivity/tasks/t1"),
        ("PATCH", "/productivity/tasks/batch"),
        ("GET", "/productivity/projects"),
        ("PATCH", "/productivity/projects/p1"),
        ("GET", "/productivity/contacts"),
        ("PATCH", "/productivity/contacts/c1"),
        ("GET", "/productivity/journals"),
        ("PATCH", "/productivity/journals/j1"),
        ("PATCH", "/productivity/recurrences/r-abc"),
        ("GET", "/productivity/time_log"),
        ("GET", "/productivity/statistics"),
        ("GET", "/profile"),
        ("GET", "/game/character"),
        ("GET", "/game/character/xp-events"),
    ]
    actual = [
        (call.method, call.url.path[len(API_PREFIX):]) for call in router.calls
    ]
    assert actual == expected


def test_the_prefix_is_applied_exactly_once(client, base_url, router, stored_token):
    """A host that already carries the prefix is not doubled."""
    router.add(
        "GET", "/productivity/tasks", 200,
        {"items": [], "total": 0, "offset": 0, "limit": 50},
    )
    auth = AuthClient(base_url, store=TokenStore(stored_token))
    doubled = GenesisClient(
        f"{base_url}{API_PREFIX}", auth, client=client._client(), username="alice",
    )
    doubled.list_tasks()
    assert router.calls[0].url.path == f"{API_PREFIX}/productivity/tasks"
