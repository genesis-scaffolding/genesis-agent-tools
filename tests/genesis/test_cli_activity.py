"""Tests for the backlog and activity-event commands (ADR-048).

The commands under test:

- ``genesis projects backlog`` — the designation (kind + states);
- ``genesis tasks events`` / ``genesis projects events`` — the log;
- ``genesis tasks append-event`` / ``genesis projects append-event`` —
  one progress or note record.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from typer.testing import CliRunner

from my_extensions.genesis.cli import app as genesis_app
from my_extensions.genesis.models import (
    ActivityEvent,
    ActivityEventKind,
    BacklogSpec,
    ProjectOut,
    Status,
)


runner = CliRunner()


def _project(uid: str = "p-abc", backlog: BacklogSpec | None = None) -> ProjectOut:
    return ProjectOut(
        uid=uid,
        name="SE backlog",
        status=Status.IN_PROGRESS,
        tags=["se"],
        backlog=backlog,
    )


def _event(uid: str = "e-1", kind: str = "progress", text: str = "stage landed") -> ActivityEvent:
    return ActivityEvent(
        uid=uid,
        kind=ActivityEventKind(kind),
        text=text,
        task_id="t-abc",
        occurred_at=datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc),
    )


@pytest.fixture
def project_calls(monkeypatch):
    """Patch the project read / update / events and record the calls."""
    from my_extensions.genesis.api.client import GenesisClient

    state = {
        "project": _project(),
        "reads": [],
        "updates": [],
        "events": [],
        "appended": [],
    }

    def _read(self, uid: str):
        state["reads"].append(uid)
        return state["project"]

    def _update(self, uid: str, body):
        state["updates"].append((uid, body))
        if body.backlog is not None:
            state["project"].backlog = body.backlog
        return state["project"]

    def _list_events(self, uid: str, **kwargs):
        state["events"].append((uid, kwargs))
        from my_extensions.genesis.models import ActivityEventListOut

        return ActivityEventListOut(items=[], total=0, offset=0, limit=30)

    def _append(self, uid: str, *, text: str, kind: str = "progress"):
        state["appended"].append((uid, text, kind))
        return _event(kind=kind, text=text)

    monkeypatch.setattr(GenesisClient, "read_project", _read)
    monkeypatch.setattr(GenesisClient, "update_project", _update)
    monkeypatch.setattr(GenesisClient, "list_project_events", _list_events)
    monkeypatch.setattr(GenesisClient, "append_project_event", _append)
    return state


# ---------------------------------------------------------------------------
# The backlog designation
# ---------------------------------------------------------------------------


def test_projects_backlog_sets_the_kind_and_the_states(project_calls):
    result = runner.invoke(
        genesis_app,
        [
            "projects", "backlog", "p-abc",
            "--type", "se",
            "--backlog-state", "planned",
            "--backlog-state", "pr-open",
        ],
    )
    assert result.exit_code == 0, result.output
    uid, body = project_calls["updates"][0]
    assert uid == "p-abc"
    assert body.backlog == BacklogSpec(type="se", states=["planned", "pr-open"])


def test_projects_backlog_keeps_the_current_states_when_none_are_given(project_calls):
    """``--type`` alone names the kind; the states stay as they are."""
    project_calls["project"] = _project(
        backlog=BacklogSpec(type="se", states=["planned", "pr-open"])
    )
    result = runner.invoke(genesis_app, ["projects", "backlog", "p-abc", "--type", "se"])
    assert result.exit_code == 0, result.output
    assert project_calls["updates"][0][1].backlog == BacklogSpec(
        type="se", states=["planned", "pr-open"]
    )


def test_projects_backlog_clears_the_designation(project_calls):
    """``--clear-backlog`` sends an explicit null."""
    project_calls["project"] = _project(backlog=BacklogSpec(type="se"))
    result = runner.invoke(genesis_app, ["projects", "backlog", "p-abc", "--clear-backlog"])
    assert result.exit_code == 0, result.output
    uid, body = project_calls["updates"][0]
    assert body.backlog is None


def test_projects_backlog_refuses_a_clear_with_a_value(project_calls):
    result = runner.invoke(
        genesis_app, ["projects", "backlog", "p-abc", "--clear-backlog", "--type", "se"]
    )
    assert result.exit_code == 1, result.output
    assert "not both" in result.output
    assert project_calls["updates"] == []


def test_projects_backlog_refuses_a_state_with_the_prefix(project_calls):
    result = runner.invoke(
        genesis_app,
        ["projects", "backlog", "p-abc", "--type", "se", "--backlog-state", "state:planned"],
    )
    assert result.exit_code == 1, result.output
    assert "must not carry the state: prefix" in result.output
    assert project_calls["updates"] == []


def test_projects_backlog_needs_a_kind_when_the_project_has_none(project_calls):
    """The states alone cannot name a backlog."""
    result = runner.invoke(
        genesis_app, ["projects", "backlog", "p-abc", "--backlog-state", "planned"]
    )
    assert result.exit_code == 1, result.output
    assert "--type" in result.output
    assert project_calls["updates"] == []


# ---------------------------------------------------------------------------
# The activity log
# ---------------------------------------------------------------------------


def test_projects_events_lists_the_log(project_calls, monkeypatch):
    from my_extensions.genesis.api.client import GenesisClient
    from my_extensions.genesis.models import ActivityEventListOut

    def _list_events(self, uid: str, **kwargs):
        project_calls["events"].append((uid, kwargs))
        return ActivityEventListOut(
            items=[_event()], total=1, offset=0, limit=kwargs.get("limit") or 30
        )

    monkeypatch.setattr(GenesisClient, "list_project_events", _list_events)
    result = runner.invoke(genesis_app, ["projects", "events", "p-abc"])
    assert result.exit_code == 0, result.output
    assert "stage landed" in result.output
    assert "progress" in result.output


def test_projects_events_forwards_the_kind_filter(project_calls):
    result = runner.invoke(
        genesis_app, ["projects", "events", "p-abc", "--kind", "progress", "--kind", "note"]
    )
    assert result.exit_code == 0, result.output
    uid, kwargs = project_calls["events"][0]
    assert uid == "p-abc"
    assert kwargs["kind"] == ["progress", "note"]


def test_projects_events_refuses_an_unknown_kind(project_calls):
    result = runner.invoke(genesis_app, ["projects", "events", "p-abc", "--kind", "bogus"])
    assert result.exit_code == 1, result.output
    assert "Invalid activity kind" in result.output
    assert project_calls["events"] == []


def test_tasks_events_lists_the_log(monkeypatch):
    from my_extensions.genesis.api.client import GenesisClient
    from my_extensions.genesis.models import ActivityEventListOut

    calls: list = []

    def _list_events(self, uid: str, **kwargs):
        calls.append((uid, kwargs))
        return ActivityEventListOut(
            items=[_event()], total=1, offset=0, limit=kwargs.get("limit") or 30
        )

    monkeypatch.setattr(GenesisClient, "list_task_events", _list_events)
    result = runner.invoke(genesis_app, ["tasks", "events", "t-abc"])
    assert result.exit_code == 0, result.output
    assert "stage landed" in result.output
    assert calls[0][0] == "t-abc"


def test_projects_append_event_sends_the_text(project_calls):
    result = runner.invoke(
        genesis_app, ["projects", "append-event", "p-abc", "--text", "the plan landed"]
    )
    assert result.exit_code == 0, result.output
    assert project_calls["appended"] == [("p-abc", "the plan landed", "progress")]


def test_projects_append_event_reads_the_file(project_calls, tmp_path):
    """ADR-001: the file form reads the text verbatim."""
    path = tmp_path / "note.txt"
    path.write_text("the plan landed\n", encoding="utf-8")
    result = runner.invoke(
        genesis_app, ["projects", "append-event", "p-abc", "--text-file", str(path)]
    )
    assert result.exit_code == 0, result.output
    assert project_calls["appended"] == [("p-abc", "the plan landed\n", "progress")]


def test_projects_append_event_refuses_both_forms(project_calls):
    result = runner.invoke(
        genesis_app,
        ["projects", "append-event", "p-abc", "--text", "x", "--text-file", "y"],
    )
    assert result.exit_code == 1, result.output
    assert "Exactly one of --text or --text-file is required." in result.output
    assert project_calls["appended"] == []


def test_projects_append_event_needs_one_of_the_pair(project_calls):
    result = runner.invoke(genesis_app, ["projects", "append-event", "p-abc"])
    assert result.exit_code == 1, result.output
    assert "Exactly one of --text or --text-file is required." in result.output
    assert project_calls["appended"] == []


def test_projects_append_event_refuses_a_lifecycle_kind(project_calls):
    """The lifecycle kinds are the system's."""
    result = runner.invoke(
        genesis_app,
        ["projects", "append-event", "p-abc", "--text", "x", "--kind", "created"],
    )
    assert result.exit_code == 1, result.output
    assert "Invalid activity kind" in result.output
    assert project_calls["appended"] == []


def test_tasks_append_event_sends_a_note(monkeypatch):
    from my_extensions.genesis.api.client import GenesisClient

    appended: list = []

    def _append(self, uid: str, *, text: str, kind: str = "progress"):
        appended.append((uid, text, kind))
        return _event(kind=kind, text=text)

    monkeypatch.setattr(GenesisClient, "append_task_event", _append)
    result = runner.invoke(
        genesis_app, ["tasks", "append-event", "t-abc", "--text", "noted", "--kind", "note"]
    )
    assert result.exit_code == 0, result.output
    assert appended == [("t-abc", "noted", "note")]


def test_tasks_read_shows_the_activity_section(monkeypatch):
    """The task detail carries the activity log."""
    from my_extensions.genesis.api.client import GenesisClient
    from my_extensions.genesis.models import (
        ActivityEventListOut,
        JournalListOut,
        TaskOut,
    )

    task = TaskOut(uid="t-abc", title="Ship the thing", status=Status.IN_PROGRESS)

    monkeypatch.setattr(GenesisClient, "read_task", lambda self, uid: task)
    monkeypatch.setattr(
        GenesisClient,
        "list_journals",
        lambda self, **kwargs: JournalListOut(items=[], total=0, offset=0, limit=30),
    )
    monkeypatch.setattr(
        GenesisClient,
        "list_task_events",
        lambda self, uid, **kwargs: ActivityEventListOut(
            items=[_event()], total=1, offset=0, limit=30
        ),
    )
    result = runner.invoke(genesis_app, ["tasks", "read", "t-abc"])
    assert result.exit_code == 0, result.output
    assert "## Activity" in result.output
    assert "stage landed" in result.output


def test_tasks_read_json_carries_the_events_key(monkeypatch):
    from my_extensions.genesis.api.client import GenesisClient
    from my_extensions.genesis.models import (
        ActivityEventListOut,
        JournalListOut,
        TaskOut,
    )

    task = TaskOut(uid="t-abc", title="Ship the thing", status=Status.IN_PROGRESS)

    monkeypatch.setattr(GenesisClient, "read_task", lambda self, uid: task)
    monkeypatch.setattr(
        GenesisClient,
        "list_journals",
        lambda self, **kwargs: JournalListOut(items=[], total=0, offset=0, limit=30),
    )
    monkeypatch.setattr(
        GenesisClient,
        "list_task_events",
        lambda self, uid, **kwargs: ActivityEventListOut(
            items=[_event()], total=1, offset=0, limit=30
        ),
    )
    result = runner.invoke(genesis_app, ["tasks", "read", "t-abc", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert "events" in data
    assert data["events"][0]["text"] == "stage landed"
