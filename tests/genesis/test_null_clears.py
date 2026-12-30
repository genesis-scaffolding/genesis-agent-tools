"""Regression tests for the null-clears patch convention.

The API's patch convention is uniform: **a ``null`` in a PATCH body
clears the field**. So the extension must send only the fields the user
supplied — an unset field must stay out of the body entirely — and a
deliberate clear must be an explicit ``null`` on the field.

These tests drive the real CLI and patch the client's request layer, so
what is asserted is the exact wire body, not an intermediate model.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from my_extensions.genesis.api.client import GenesisClient
from my_extensions.genesis.auth import StoredTokens
from my_extensions.genesis.cli import app as genesis_app
from my_extensions.genesis.profile.cli import app as profile_app


runner = CliRunner()

HOST = "http://genesis.test"


# ---------------------------------------------------------------------------
# Wire-level harness
# ---------------------------------------------------------------------------


class _StubResponse:
    """The minimum surface ``GenesisClient._request`` callers need."""

    def __init__(self, body: dict, status_code: int = 200) -> None:
        self._body = body
        self.status_code = status_code
        self.text = json.dumps(body)

    def json(self) -> dict:
        return self._body


_TASK = {
    "uid": "t-1",
    "title": "A task",
    "status": "needs-action",
}
_PROJECT = {"uid": "p-1", "name": "A project"}
_CONTACT = {"uid": "c-1", "name": "A contact"}
_JOURNAL = {
    "uid": "j-1",
    "type": "task",
    "date": "2026-01-15",
    "content": "An entry.",
}
_SERIES_UPDATE = {
    "series_uid": "r-1",
    "active": True,
    "materialized_future_count": 3,
    "updated_task_uids": [],
    "created_task_uids": [],
    "canceled_task_uids": [],
}
_PROFILE_WRITE = {
    "target": "profile",
    "path": "/srv/profile.md",
    "bytes_written": 10,
    "replacements": 1,
    "snapshot": "",
}


def _payload_for(path: str) -> dict:
    if "/recurrences" in path:
        return _SERIES_UPDATE
    if "/profile" in path:
        return _PROFILE_WRITE
    if "/tasks/batch" in path:
        return {"items": [], "errors": []}
    if "/tasks" in path:
        return _TASK
    if "/projects" in path:
        return _PROJECT
    if "/contacts" in path:
        return _CONTACT
    if "/journals" in path:
        return _JOURNAL
    return {}


class _Wire:
    """Records every request the client would put on the wire."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def __call__(self, method, path, *, query=None, json=None, allow_404=False):
        self.calls.append(
            {"method": method, "path": path, "query": query, "json": json}
        )
        return _StubResponse(_payload_for(path))

    def last_body(self) -> dict:
        assert self.calls, "no request was made"
        return self.calls[-1]["json"]


@pytest.fixture
def wire(monkeypatch):
    """Patch the client's request layer and the auth check.

    ``_request`` is the last stop before the HTTP call, so what it
    receives is exactly what goes on the wire.
    """
    recorder = _Wire()
    tokens = StoredTokens(
        access_token="test",
        refresh_token="test-r",
        token_type="bearer",
        expires_at=9_999_999_999.0,
    )
    monkeypatch.setattr(GenesisClient, "_request", recorder)
    monkeypatch.setattr(
        GenesisClient, "_ensure_auth", lambda self: tokens, raising=True
    )
    return recorder


def _run(*args: str):
    return runner.invoke(genesis_app, [*args, "--host", HOST])


# ---------------------------------------------------------------------------
# Tasks: an unset field must not reach the wire
# ---------------------------------------------------------------------------


def test_a_title_only_task_update_sends_no_nulls(wire):
    """The regression guard: a title-only update must not clear anything."""
    result = _run("tasks", "update", "t-1", "--title", "Renamed")
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {"title": "Renamed"}


def test_a_task_update_with_one_field_sends_only_that_field(wire):
    result = _run("tasks", "update", "t-1", "--status", "in-progress")
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {"status": "in-progress"}


def test_a_deliberate_task_clear_sends_an_explicit_null(wire):
    """--clear-project-id is an explicit null on ``project_id``."""
    result = _run("tasks", "update", "t-1", "--clear-project-id")
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {"project_id": None}


def test_the_task_clear_assigned_date_sends_an_explicit_null(wire):
    result = _run("tasks", "update", "t-1", "--clear-assigned-date")
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {"assigned_date": None}


def test_the_task_clear_scheduled_start_sends_an_explicit_null(wire):
    result = _run("tasks", "update", "t-1", "--clear-scheduled-start")
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {"scheduled_start": None}


def test_a_task_value_and_its_clear_are_mutually_exclusive(wire):
    result = _run(
        "tasks", "update", "t-1",
        "--project-id", "p-1", "--clear-project-id",
    )
    assert result.exit_code == 1
    assert "not both" in result.output
    assert wire.calls == []


def test_the_task_conflict_is_reported_before_the_client_is_resolved(tmp_path):
    """The conflict is the answer, not "Not authenticated".

    The check must run before the client is resolved, so an
    unauthenticated workspace still learns that the flags conflict.
    """
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "update", "t-1",
            "--project-id", "p-1", "--clear-project-id",
            "--cwd", str(tmp_path),
        ],
    )
    assert result.exit_code == 1
    assert "not both" in result.output
    assert "Not authenticated" not in result.output


def test_an_empty_description_clears_the_description(wire):
    """``--description ""`` is a deliberate clear."""
    result = _run("tasks", "update", "t-1", "--description", "")
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {"description": None}


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------


def test_a_name_only_project_update_sends_no_nulls(wire):
    result = _run("projects", "update", "p-1", "--name", "Renamed")
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {"name": "Renamed"}


def test_a_project_description_is_sent_when_supplied(wire):
    result = _run("projects", "update", "p-1", "--description", "hello")
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {"description": "hello"}


# ---------------------------------------------------------------------------
# Contacts
# ---------------------------------------------------------------------------


def test_a_name_only_contact_update_sends_no_nulls(wire):
    result = _run("contacts", "update", "c-1", "--name", "Renamed")
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {"name": "Renamed"}


def test_the_contact_clear_note_sends_an_explicit_null(wire):
    result = _run("contacts", "update", "c-1", "--clear-note")
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {"note": None}


def test_the_contact_clear_birthday_sends_an_explicit_null(wire):
    result = _run("contacts", "update", "c-1", "--clear-birthday")
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {"birthday": None}


def test_the_contact_list_clears_send_an_empty_list(wire):
    """A list is replaced wholesale — an empty list, not a null."""
    result = _run(
        "contacts", "update", "c-1",
        "--clear-phones", "--clear-emails", "--clear-urls",
    )
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {"emails": [], "phones": [], "urls": []}


def test_a_contact_note_and_its_clear_are_mutually_exclusive(wire):
    """The clear must not be silently dropped in favour of the value."""
    result = _run(
        "contacts", "update", "c-1", "--note", "keep", "--clear-note",
    )
    assert result.exit_code == 1
    assert "not both" in result.output
    assert wire.calls == []


def test_a_contact_birthday_and_its_clear_are_mutually_exclusive(wire):
    result = _run(
        "contacts", "update", "c-1",
        "--birthday", "1990-01-01", "--clear-birthday",
    )
    assert result.exit_code == 1
    assert "not both" in result.output
    assert wire.calls == []


def test_a_contact_email_and_its_clear_are_mutually_exclusive(wire):
    result = _run(
        "contacts", "update", "c-1", "--email", "a@b.c", "--clear-emails",
    )
    assert result.exit_code == 1
    assert "not both" in result.output
    assert wire.calls == []


def test_a_contact_phone_and_its_clear_are_mutually_exclusive(wire):
    result = _run(
        "contacts", "update", "c-1", "--phone", "123", "--clear-phones",
    )
    assert result.exit_code == 1
    assert "not both" in result.output
    assert wire.calls == []


def test_a_contact_url_and_its_clear_are_mutually_exclusive(wire):
    result = _run(
        "contacts", "update", "c-1", "--url", "https://x.test", "--clear-urls",
    )
    assert result.exit_code == 1
    assert "not both" in result.output
    assert wire.calls == []


def test_the_contact_conflict_is_reported_before_the_client_is_resolved(tmp_path):
    """The conflict is the answer, not "Not authenticated"."""
    result = runner.invoke(
        genesis_app,
        [
            "contacts", "update", "c-1",
            "--note", "keep", "--clear-note",
            "--cwd", str(tmp_path),
        ],
    )
    assert result.exit_code == 1
    assert "not both" in result.output
    assert "Not authenticated" not in result.output


# ---------------------------------------------------------------------------
# Journals
# ---------------------------------------------------------------------------


def test_the_journal_update_meta_sends_no_nulls(wire):
    """``journals update-meta --title`` must not clear the project link."""
    result = _run("journals", "update-meta", "j-1", "--title", "Renamed")
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {"title": "Renamed"}


def test_the_journal_clear_project_id_sends_an_explicit_null(wire):
    result = _run("journals", "update-meta", "j-1", "--clear-project-id")
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {"project_id": None}


def test_the_journal_clear_task_id_sends_an_explicit_null(wire):
    """The task link is cleared with an explicit null (task-type entries)."""
    result = _run("journals", "update-meta", "j-1", "--clear-task-id")
    assert result.exit_code == 0, result.output
    # The CLI reads the entry first (to check its type), then patches.
    assert wire.calls[-1]["json"] == {"task_id": None}


# ---------------------------------------------------------------------------
# Recurrence series
# ---------------------------------------------------------------------------


def test_the_recurrence_clear_end_date_sends_an_explicit_null(wire):
    result = _run("recurrences", "update", "r-1", "--clear-end-date")
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {"end_date": None}


def test_a_recurrence_update_without_a_clear_sends_no_nulls(wire):
    result = _run("recurrences", "update", "r-1", "--recurrence-interval", "3")
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {"interval": 3}


# ---------------------------------------------------------------------------
# Profile edit
# ---------------------------------------------------------------------------


def test_the_profile_edit_sends_no_null_note(wire):
    """No ``--note`` means no ``note`` key — a null would clear it."""
    result = runner.invoke(
        profile_app,
        ["edit", "profile", "--old", "a", "--new", "b", "--host", HOST],
    )
    assert result.exit_code == 0, result.output
    body = wire.last_body()
    assert "note" not in body
    assert body["old_text"] == "a"
    assert body["new_text"] == "b"


def test_the_profile_edit_sends_the_note_when_supplied(wire):
    result = runner.invoke(
        profile_app,
        [
            "edit", "profile", "--old", "a", "--new", "b",
            "--note", "why", "--host", HOST,
        ],
    )
    assert result.exit_code == 0, result.output
    assert wire.last_body()["note"] == "why"


# ---------------------------------------------------------------------------
# The batch path
# ---------------------------------------------------------------------------


def test_the_batch_item_keeps_the_deliberate_clear(wire):
    """The batch body must carry the explicit null, not drop it."""
    payload = json.dumps([{"uid": "t-1", "clear_project_id": True}])
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "--batch", "-", "--host", HOST],
        input=payload,
    )
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {
        "items": [{"uid": "t-1", "project_id": None}]
    }


def test_the_batch_body_carries_no_null_for_an_unset_field(wire):
    payload = json.dumps([{"uid": "t-1", "title": "Renamed"}])
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "--batch", "-", "--host", HOST],
        input=payload,
    )
    assert result.exit_code == 0, result.output
    body = wire.last_body()
    assert body == {"items": [{"uid": "t-1", "title": "Renamed"}]}
    assert all(
        value is not None
        for item in body["items"]
        for value in item.values()
    )


def test_a_null_in_a_batch_spec_means_not_supplied(wire):
    """The regression guard: a null must not clear anything.

    An LLM writing a batch file routinely writes ``"project_id": null``
    for "leave the project alone". Under the API's patch convention a
    null in the body CLEARS the field, so the spec's null must mean
    *not supplied* — only the ``clear_*`` keys clear.
    """
    payload = json.dumps([
        {
            "uid": "t-1",
            "title": "Renamed",
            "assigned_date": None,
            "project_id": None,
            "priority": None,
            "description": None,
            "hard_deadline": None,
            "scheduled_start": None,
            "duration_minutes": None,
            "status": None,
        }
    ])
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "--batch", "-", "--host", HOST],
        input=payload,
    )
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {"items": [{"uid": "t-1", "title": "Renamed"}]}


def test_a_null_in_a_batch_spec_does_not_shadow_its_clear_key(wire):
    """``"project_id": null`` + ``"clear_project_id": true`` still clears."""
    payload = json.dumps([
        {"uid": "t-1", "project_id": None, "clear_project_id": True}
    ])
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "--batch", "-", "--host", HOST],
        input=payload,
    )
    assert result.exit_code == 0, result.output
    assert wire.last_body() == {
        "items": [{"uid": "t-1", "project_id": None}]
    }


def test_a_batch_item_with_a_value_and_its_clear_is_rejected(wire):
    payload = json.dumps(
        [{"uid": "t-1", "project_id": "p-1", "clear_project_id": True}]
    )
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "--batch", "-", "--host", HOST],
        input=payload,
    )
    assert result.exit_code == 1
    assert "cannot both be set" in result.output
    assert wire.calls == []


def test_the_batch_fallback_keeps_the_deliberate_clear(wire):
    """The per-item fallback (a server without the batch endpoint) keeps
    the explicit null."""
    from my_extensions.genesis.api.client import GenesisAPIError

    def _no_batch(self, items):
        raise GenesisAPIError(
            404, {"detail": "Not Found"}, "PATCH /productivity/tasks/batch failed"
        )

    payload = json.dumps([{"uid": "t-1", "clear_project_id": True}])
    with patch.object(GenesisClient, "batch_update_tasks", _no_batch):
        result = runner.invoke(
            genesis_app,
            ["tasks", "update", "--batch", "-", "--host", HOST],
            input=payload,
        )
    assert result.exit_code == 0, result.output
    assert wire.calls[-1]["json"] == {"project_id": None}
