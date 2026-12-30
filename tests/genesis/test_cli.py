"""Tests for genesis CLI command handlers (typer-level).

Focused on individual commands rather than the whole CLI surface. Each
test stubs out the network layer and verifies the command's shape:
what it sends to the client, what it prints, what errors it surfaces.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from my_extensions.genesis.cli import app as genesis_app
from my_extensions.genesis.models import (
    Status,
    TaskBatchItemIn,
    TaskBatchUpdateOut,
    TaskCreateIn,
    TaskOut,
    TaskUpdateIn,
)


runner = CliRunner()


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


def _make_task(
    uid: str = "t-abc",
    *,
    status: Status = Status.NEEDS_ACTION,
    description: str | None = None,
) -> TaskOut:
    return TaskOut(
        uid=uid,
        title=f"Task {uid}",
        status=status,
        assigned_date=None,
        hard_deadline=None,
        scheduled_start=None,
        duration_minutes=None,
        priority=None,
        project_id=None,
        description=description,
        completed_at=None,
        created=datetime(2026, 1, 1, tzinfo=timezone.utc),
        modified=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )


@pytest.fixture
def fake_update_task():
    """Patch ``GenesisClient.update_task`` to return a canned TaskOut.

    The patched function records every call so the test can assert on
    the (uid, TaskUpdateIn) pairs the CLI handler sent.
    """
    calls: list[tuple[str, TaskUpdateIn]] = []

    def _fake(self, uid: str, body: TaskUpdateIn) -> TaskOut:
        calls.append((uid, body))
        # Echo back whatever status the CLI sent, so the test can
        # verify the round-trip without needing a real DB.
        return _make_task(uid=uid, status=body.status or Status.NEEDS_ACTION)

    with patch.object(
        # Patch on the class so the bound method is replaced.
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"])
        .GenesisClient,
        "update_task",
        _fake,
    ) as _:
        yield calls


@pytest.fixture
def fake_task_reads():
    """Patch task reads with known descriptions and record the calls."""
    descriptions = {
        "t-abc": "old body",
        "t-empty": None,
        "t-blank": "",
    }
    calls: list[str] = []

    def _fake(self, uid: str) -> TaskOut | None:
        calls.append(uid)
        if uid == "t-missing":
            return None
        return _make_task(
            uid=uid,
            description=descriptions.get(uid, "old body"),
        )

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"])
        .GenesisClient,
        "read_task",
        _fake,
    ):
        yield {"descriptions": descriptions, "calls": calls}


@pytest.fixture
def fake_batch_update_tasks():
    """Patch ``GenesisClient.batch_update_tasks`` to return canned TaskOuts.

    The patched function records every call so the test can assert on
    the items the CLI handler sent and on the number of requests it
    made.
    """
    calls: list[list[TaskBatchItemIn]] = []

    def _fake(self, items: list[TaskBatchItemIn]) -> TaskBatchUpdateOut:
        calls.append(list(items))
        return TaskBatchUpdateOut(
            items=[
                _make_task(uid=item.uid, status=item.status or Status.NEEDS_ACTION)
                for item in items
            ],
            errors=[],
        )

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"])
        .GenesisClient,
        "batch_update_tasks",
        _fake,
    ) as _:
        yield calls


# ---------------------------------------------------------------------------
# tasks complete
# ---------------------------------------------------------------------------


def test_tasks_complete_single_uid_sends_completed_status(fake_update_task):
    """Single-UID path: send exactly one update with status=completed."""
    result = runner.invoke(genesis_app, ["tasks", "complete", "t-abc"])
    assert result.exit_code == 0, result.output
    assert "Marked task t-abc as completed." in result.output
    assert len(fake_update_task) == 1
    uid, body = fake_update_task[0]
    assert uid == "t-abc"
    assert body.status == Status.COMPLETED


def test_tasks_complete_batch_string_array(fake_batch_update_tasks):
    """``--batch`` with a JSON array of UID strings marks all complete."""
    payload = json.dumps(["t-1", "t-2", "t-3"])
    result = runner.invoke(
        genesis_app, ["tasks", "complete", "--batch", "-"], input=payload
    )
    assert result.exit_code == 0, result.output
    assert "Marked 3 of 3 tasks as completed." in result.output
    assert len(fake_batch_update_tasks) == 1
    items = fake_batch_update_tasks[0]
    assert [item.uid for item in items] == ["t-1", "t-2", "t-3"]
    for item in items:
        assert item.status == Status.COMPLETED


def test_tasks_complete_batch_dict_array(fake_batch_update_tasks):
    """``--batch`` also accepts the ``[{"uid": "..."}]`` dict form."""
    payload = json.dumps([{"uid": "t-1"}, {"uid": "t-2"}])
    result = runner.invoke(
        genesis_app, ["tasks", "complete", "--batch", "-"], input=payload
    )
    assert result.exit_code == 0, result.output
    assert "Marked 2 of 2 tasks as completed." in result.output
    assert len(fake_batch_update_tasks) == 1
    assert [item.uid for item in fake_batch_update_tasks[0]] == ["t-1", "t-2"]


def test_tasks_complete_batch_from_file(tmp_path: Path, fake_batch_update_tasks):
    payload = tmp_path / "uids.json"
    payload.write_text(json.dumps(["t-1", "t-2"]))
    result = runner.invoke(
        genesis_app, ["tasks", "complete", "--batch", str(payload)]
    )
    assert result.exit_code == 0, result.output
    assert "Marked 2 of 2 tasks as completed." in result.output
    assert len(fake_batch_update_tasks) == 1


def test_tasks_complete_json_output(fake_update_task):
    result = runner.invoke(genesis_app, ["tasks", "complete", "t-abc", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["uid"] == "t-abc"
    assert data["status"] == "completed"


def test_tasks_complete_rejects_both_uid_and_batch():
    """Exactly one of (uid arg) or (--batch) must be provided."""
    result = runner.invoke(
        genesis_app, ["tasks", "complete", "t-abc", "--batch", "-"]
    )
    assert result.exit_code != 0
    assert "not both" in result.output


def test_tasks_complete_rejects_neither_uid_nor_batch():
    result = runner.invoke(genesis_app, ["tasks", "complete"])
    assert result.exit_code != 0
    assert "Pass a UID argument" in result.output


def test_tasks_complete_batch_rejects_bad_entry_shape():
    """An int in the batch (no uid field, not a string) is a hard error."""
    payload = json.dumps([123])
    result = runner.invoke(
        genesis_app, ["tasks", "complete", "--batch", "-"], input=payload
    )
    assert result.exit_code != 0
    assert "Batch entry must be" in result.output


def test_tasks_complete_help_documents_shortcut():
    """The help text should mention the relationship to ``tasks update``
    so the agent knows it's a shortcut, not a new mechanism."""
    result = runner.invoke(genesis_app, ["tasks", "complete", "--help"])
    assert result.exit_code == 0
    assert "tasks update" in result.output
    assert "completed" in result.output


# ---------------------------------------------------------------------------
# tasks update: clear flags
# ---------------------------------------------------------------------------


def test_tasks_update_clear_assigned_date_flag(fake_update_task):
    """--clear-assigned-date sends an explicit null on the field."""
    result = runner.invoke(
        genesis_app, ["tasks", "update", "t-abc", "--clear-assigned-date"]
    )
    assert result.exit_code == 0, result.output
    assert len(fake_update_task) == 1
    uid, body = fake_update_task[0]
    assert uid == "t-abc"
    assert "assigned_date" in body.model_fields_set
    assert body.assigned_date is None


def test_tasks_update_without_clear_flag_leaves_it_false(fake_update_task):
    """An ordinary update must not ask the server to clear the date."""
    result = runner.invoke(
        genesis_app, ["tasks", "update", "t-abc", "--title", "Renamed"]
    )
    assert result.exit_code == 0, result.output
    _, body = fake_update_task[0]
    assert "assigned_date" not in body.model_fields_set
    assert body.model_fields_set == {"title"}


def test_tasks_update_batch_supports_clear_assigned_date(fake_batch_update_tasks):
    """The batch spec accepts the same clear_assigned_date key.

    ``tasks update`` takes the UID as an optional positional argument;
    with ``--batch`` the batch entries drive the update and the
    positional UID is not passed.
    """
    payload = json.dumps([{"uid": "t-1", "clear_assigned_date": True}])
    result = runner.invoke(
        genesis_app, ["tasks", "update", "--batch", "-"], input=payload
    )
    assert result.exit_code == 0, result.output
    assert len(fake_batch_update_tasks) == 1
    items = fake_batch_update_tasks[0]
    assert len(items) == 1
    assert items[0].uid == "t-1"
    assert "assigned_date" in items[0].model_fields_set
    assert items[0].assigned_date is None


# ---------------------------------------------------------------------------
# tasks list: completed_at filter + help text
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_list_tasks():
    """Patch ``GenesisClient.list_tasks`` and capture every call.

    Each call records the kwargs the CLI sent so tests can assert on
    the full filter set without parsing URLs.
    """
    calls: list[dict] = []

    def _fake(self, **kwargs):
        calls.append(kwargs)
        from my_extensions.genesis.models import (
            Status,
            TaskListOut,
            TaskOut,
        )

        return TaskListOut(
            items=[
                TaskOut(
                    uid="t1",
                    title="stub",
                    status=Status(kwargs.get("status") or "needs-action"),
                )
            ],
            total=1,
            offset=kwargs.get("offset", 0),
            limit=kwargs.get("limit", 30),
        )

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"])
        .GenesisClient,
        "list_tasks",
        _fake,
    ):
        yield calls


def test_tasks_list_completed_at_filters_pass_through(fake_list_tasks):
    """``--completed-at-start/end`` reach the client."""
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "list",
            "--status", "completed",
            "--completed-at-start", "2026-01-15T00:00:00Z",
            "--completed-at-end", "2026-01-16T00:00:00Z",
        ],
    )
    assert result.exit_code == 0, result.output
    assert len(fake_list_tasks) == 1
    sent = fake_list_tasks[0]
    assert sent["completed_at_start"] == "2026-01-15T00:00:00Z"
    assert sent["completed_at_end"] == "2026-01-16T00:00:00Z"


def test_tasks_list_naive_completed_at_filter_is_converted_to_utc(fake_list_tasks, monkeypatch):
    """A naive ISO datetime input is converted to UTC for the wire.

    This is the whole point of the convention: the agent passes
    naive / date-only / offset-aware strings, the CLI converts to
    UTC internally. Forcing the agent to convert would defeat the
    purpose.
    """
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        result = runner.invoke(
            genesis_app,
            [
                "tasks", "list",
                "--status", "completed",
                "--completed-at-start", "2026-01-15",  # date only
                "--completed-at-end", "2026-01-16",  # date only
            ],
        )
        assert result.exit_code == 0, result.output
        sent = fake_list_tasks[0]
        # Date-only → start-of-day in local TZ → UTC ISO with Z suffix.
        assert sent["completed_at_start"] == "2026-01-15T00:00:00Z"
        assert sent["completed_at_end"] == "2026-01-16T00:00:00Z"
    finally:
        reset_timezone_cache()


def test_tasks_list_naive_iso_datetime_is_converted_using_local_tz(fake_list_tasks, monkeypatch):
    """A naive ISO datetime input is assumed to be local TZ."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "America/Los_Angeles")
    reset_timezone_cache()
    try:
        result = runner.invoke(
            genesis_app,
            [
                "tasks", "list",
                "--status", "completed",
                "--completed-at-start", "2026-01-15T17:00:00",  # naive = PST
            ],
        )
        assert result.exit_code == 0, result.output
        sent = fake_list_tasks[0]
        # PST is UTC-8, so 17:00 PST → 01:00 UTC next day.
        assert sent["completed_at_start"] == "2026-01-16T01:00:00Z"
    finally:
        reset_timezone_cache()


def test_tasks_list_offset_aware_datetime_is_normalized_to_utc(fake_list_tasks):
    """An offset-aware input is normalized to UTC; the offset itself
    is dropped (the wire uses Z-suffixed UTC)."""
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "list",
            "--status", "completed",
            "--completed-at-start", "2026-01-15T17:00:00-08:00",
        ],
    )
    assert result.exit_code == 0, result.output
    sent = fake_list_tasks[0]
    assert sent["completed_at_start"] == "2026-01-16T01:00:00Z"


def test_tasks_list_invalid_datetime_errors_cleanly(fake_list_tasks):
    """Malformed datetime input is rejected at CLI parsing time
    with a clear message, not propagated to the server as 422."""
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "list",
            "--status", "completed",
            "--completed-at-start", "not-a-date",
        ],
    )
    assert result.exit_code != 0
    assert "Invalid datetime" in result.output
    assert "not-a-date" in result.output
    # Network was never touched.
    assert fake_list_tasks == []


def test_tasks_list_hard_deadline_filter_parses_too(fake_list_tasks, monkeypatch):
    """The same parsing logic applies to ``--hard-deadline-*`` —
    existing datetime filter, now also accepts naive inputs."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        result = runner.invoke(
            genesis_app,
            [
                "tasks", "list",
                "--hard-deadline-start", "2026-01-15",  # date only = end-of-day
                "--hard-deadline-end", "2026-01-16",
            ],
        )
        assert result.exit_code == 0, result.output
        sent = fake_list_tasks[0]
        # end_of_day=True: date-only → 23:59:59 local.
        assert sent["hard_deadline_start"] == "2026-01-15T23:59:59Z"
        assert sent["hard_deadline_end"] == "2026-01-16T23:59:59Z"
    finally:
        reset_timezone_cache()


def test_tasks_list_scheduled_start_filter_parses_start_of_day(fake_list_tasks, monkeypatch):
    """``--scheduled-start-*`` treats date-only as start-of-day (it's an
    appointment field, not a deadline field)."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        result = runner.invoke(
            genesis_app,
            [
                "tasks", "list",
                "--scheduled-start-start", "2026-01-15",
            ],
        )
        assert result.exit_code == 0, result.output
        sent = fake_list_tasks[0]
        # end_of_day=False: date-only → 00:00:00 local.
        assert sent["scheduled_start_start"] == "2026-01-15T00:00:00Z"
    finally:
        reset_timezone_cache()


def test_tasks_list_pagination_footer_includes_completed_at(fake_list_tasks):
    """The two new filters surface in the markdown footer so the agent
    always knows which window shaped the result set.

    The footer shows the *local-tz* display value (e.g. ``2026-01-15
    09:30 ACST``), not the wire UTC string — same convention as every
    other CLI surface that prints a datetime.
    """
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "list",
            "--status", "completed",
            "--completed-at-start", "2026-01-15T00:00:00Z",
            "--completed-at-end", "2026-01-16T00:00:00Z",
        ],
    )
    assert result.exit_code == 0, result.output
    # Footer carries both filter keys (with local-tz display values).
    assert "completed_at_start=" in result.output
    assert "completed_at_end=" in result.output
    # No Z-suffixed UTC in the footer (the wire string is internal only).
    assert "completed_at_start=2026-01-15T00:00:00Z" not in result.output


def test_tasks_list_footer_shows_local_tz_not_utc(fake_list_tasks, monkeypatch):
    """The footer echoes the *local* representation of parsed datetime
    filters (not the wire UTC), matching the snapshot header's own
    local-TZ convention.
    """
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "America/Los_Angeles")
    reset_timezone_cache()
    try:
        result = runner.invoke(
            genesis_app,
            [
                "tasks", "list",
                "--status", "completed",
                "--completed-at-start", "2026-01-15",  # date only
                "--completed-at-end", "2026-01-16",
            ],
        )
        assert result.exit_code == 0, result.output
        # PST (UTC-8): Jan 15 00:00 local = Jan 15 08:00 UTC.
        # The footer shows the local label, not the wire UTC.
        assert "completed_at_start=2026-01-15 00:00 PST" in result.output
        assert "completed_at_start=2026-01-15T08:00:00Z" not in result.output
    finally:
        reset_timezone_cache()


def test_tasks_list_footer_keeps_wire_in_utc_for_api(fake_list_tasks, monkeypatch):
    """While the footer shows local time, the actual wire request
    still uses UTC ISO 8601. The two are derived from the same parse
    but surface differently.
    """
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        result = runner.invoke(
            genesis_app,
            [
                "tasks", "list",
                "--status", "completed",
                "--completed-at-start", "2026-01-15",
            ],
        )
        assert result.exit_code == 0, result.output
        # Footer: local form (UTC == local here, but without Z suffix).
        assert "completed_at_start=2026-01-15 00:00 UTC" in result.output
        # Wire: UTC ISO with Z.
        sent = fake_list_tasks[0]
        assert sent["completed_at_start"] == "2026-01-15T00:00:00Z"
    finally:
        reset_timezone_cache()


def test_tasks_list_help_describes_datetime_flag_types():
    """The ``--help`` text must document each date/datetime flag's
    accepted formats so the agent doesn't have to guess.

    The flag pair table in the docstring is the canonical reference;
    the per-flag ``help=`` strings back it up. Asserting on the union
    catches any future drift where one side updates and the other
    doesn't.

    Note: we say "Date or ISO 8601 datetime" — NOT "ISO 8601 UTC
    datetime". The whole point of the convention is that the CLI
    accepts naive inputs and converts to UTC for the wire, so the
    agent never has to think in UTC.
    """
    result = runner.invoke(genesis_app, ["tasks", "list", "--help"])
    assert result.exit_code == 0
    # The help is rendered in a narrow terminal, so a phrase can be
    # wrapped across lines, with the panel's border between the parts.
    # Drop the border and flatten the whitespace: the assertion is
    # about the wording, not about where the renderer broke the line.
    text = " ".join(result.output.replace("│", " ").split())
    # Per-flag help text mentions the data type.
    assert "YYYY-MM-DD" in text  # assigned_date
    # Datetime fields accept the broader "Date or ISO 8601 datetime" form.
    assert "Date or ISO 8601 datetime" in text
    # Docstring table has a row for each pair so the agent can scan it.
    assert "--assigned-date-start/end" in text
    assert "--hard-deadline-start/end" in text
    assert "--scheduled-start-start/end" in text
    assert "--completed-at-start/end" in text
    # The new ``completed_at`` row carries the server-set caveat.
    assert "server" in text.lower()
    assert "completed_at" in text or "completed-at" in text


def test_tasks_list_help_does_not_require_utc_conversion_from_agent():
    """The help text must NOT tell the agent they need to compute UTC.

    This is the convention the codebase deliberately enforces: the CLI
    accepts naive / date-only / offset-aware inputs and converts to
    UTC internally. Saying "ISO 8601 UTC datetime" puts the burden
    on the agent to do the conversion, which is exactly what the
    convention is supposed to prevent.
    """
    result = runner.invoke(genesis_app, ["tasks", "list", "--help"])
    assert result.exit_code == 0
    # Flattened: the rendered help wraps, and the assertion is about
    # the wording.
    text = " ".join(result.output.replace("│", " ").lower().split())
    # We document that the CLI converts to UTC *for the agent*, not
    # that the agent must convert.
    assert "cli converts to utc" in text or "converts to utc" in text
    # We never say the agent must produce a UTC string themselves.
    assert "must convert" not in text
    # And the example string in --hard-deadline-start is offset-aware
    # (e.g. "...-08:00"), not Z-suffixed — that phrasing made it
    # sound like the agent should pass Z-suffixed strings themselves.
    assert "'2026-01-15t17:00:00z'" not in text
    # And the per-flag help text uses "Date or ISO 8601 datetime"
    # rather than "ISO 8601 UTC datetime".
    assert "date or iso 8601 datetime" in text
    assert "iso 8601 utc datetime" not in text


def test_tasks_list_help_lists_three_accepted_datetime_forms():
    """Help text must enumerate the three accepted forms (date-only,
    naive ISO, with offset) so the agent knows it can pass any of them."""
    result = runner.invoke(genesis_app, ["tasks", "list", "--help"])
    assert result.exit_code == 0
    text = result.output.lower()
    assert "yyyy-mm-dd" in text  # date only
    assert "naive iso" in text  # naive ISO datetime
    assert "explicit offset" in text or "with offset" in text.lower()


def test_tasks_list_help_notes_local_tz_assumption_for_naive_input():
    """Help text must say naive datetimes are assumed to be local TZ
    so the agent doesn't have to compute UTC offsets themselves."""
    result = runner.invoke(genesis_app, ["tasks", "list", "--help"])
    assert result.exit_code == 0
    text = result.output.lower()
    # The "local TZ" phrasing carries the same meaning — don't lock
    # the test to the exact wording, just assert the contract.
    assert "local tz" in text or "local timezone" in text
    # Both date-only and naive-datetime forms are covered.
    assert "end-of-day" in text or "start-of-day" in text


def test_tasks_list_help_explains_inclusive_start_exclusive_end():
    """Each ``*_start`` is inclusive, each ``*_end`` is exclusive —
    the half-open interval convention. Without this in help, the
    agent has to guess at the edge semantics."""
    result = runner.invoke(genesis_app, ["tasks", "list", "--help"])
    assert result.exit_code == 0
    text = result.output.lower()
    assert "inclusive" in text
    assert "exclusive" in text


# ---------------------------------------------------------------------------
# tasks read: --description (body only) and --json (raw payload)
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_read_task():
    """Patch ``GenesisClient.read_task`` and return the task it serves.

    The patched function takes the uid the CLI asked for and returns a
    task whose description is ``DESCRIPTION`` (or empty when the uid is
    ``t-empty``).

    ``GenesisClient.list_journals`` is patched too: ``tasks read``
    fetches the task's linked journals (the ``## Linked journals``
    section), and without this stub the command would hit the network
    in the test suite. The stub records the calls so a test can assert
    the filter that was sent.

    ``GenesisClient.list_task_events`` is patched for the same reason:
    the read also fetches the task's activity log (the ``## Activity``
    section).
    """
    from my_extensions.genesis.models import (
        ActivityEventListOut,
        JournalListOut,
        TaskOut,
    )

    DESCRIPTION = "First line.\n\nSecond paragraph."

    def _fake(self, uid: str) -> TaskOut:
        return TaskOut(
            uid=uid,
            title="Ship the thing",
            status=Status.IN_PROGRESS,
            description=None if uid == "t-empty" else DESCRIPTION,
            priority=2,
            project_id="p-1",
            created=datetime(2026, 1, 1, tzinfo=timezone.utc),
            modified=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )

    list_calls: list[dict] = []

    def _fake_list(self, **kwargs) -> JournalListOut:
        list_calls.append(kwargs)
        return JournalListOut(items=[], total=0, offset=0, limit=kwargs.get("limit") or 30)

    def _fake_events(self, uid: str, **kwargs) -> ActivityEventListOut:
        return ActivityEventListOut(
            items=[], total=0, offset=0, limit=kwargs.get("limit") or 30
        )

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"])
        .GenesisClient,
        "read_task",
        _fake,
    ), patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"])
        .GenesisClient,
        "list_journals",
        _fake_list,
    ), patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"])
        .GenesisClient,
        "list_task_events",
        _fake_events,
    ):
        yield {"description": DESCRIPTION, "list_calls": list_calls}


def test_tasks_read_description_prints_only_the_body(fake_read_task):
    """``--description`` is the machine read: the body, nothing else."""
    result = runner.invoke(genesis_app, ["tasks", "read", "t-abc", "--description"])
    assert result.exit_code == 0, result.output
    assert result.output == fake_read_task["description"]
    assert "# Task" not in result.output
    assert "**status:**" not in result.output
    assert "**description:**" not in result.output


def test_tasks_read_description_has_no_trailing_newline(fake_read_task):
    """The body is printed verbatim, so a read→update round-trip is exact."""
    result = runner.invoke(genesis_app, ["tasks", "read", "t-abc", "--description"])
    assert result.exit_code == 0, result.output
    assert not result.output.endswith("\n")
    assert result.output == fake_read_task["description"]


def test_tasks_read_description_round_trips_byte_for_byte(fake_read_task, tmp_path):
    """read → file → read-back is the same bytes, with no drift.

    ``tasks update --description-file`` reads the file verbatim, so a
    trailing newline would grow the stored description on every cycle.
    """
    result = runner.invoke(genesis_app, ["tasks", "read", "t-abc", "--description"])
    assert result.exit_code == 0, result.output
    path = tmp_path / "description.md"
    path.write_bytes(result.output.encode("utf-8"))
    assert path.read_text(encoding="utf-8") == fake_read_task["description"]


def test_tasks_read_description_on_a_task_without_one(fake_read_task):
    """An absent description prints zero bytes and exits 0."""
    result = runner.invoke(genesis_app, ["tasks", "read", "t-empty", "--description"])
    assert result.exit_code == 0, result.output
    assert result.output == ""


def test_tasks_read_description_never_leaks_the_sentinel(fake_read_task):
    """The empty-description sentinel belongs to the markdown block only.

    If it leaked into the body read, a round-trip would write the
    sentinel into the task's description.
    """
    result = runner.invoke(genesis_app, ["tasks", "read", "t-empty", "--description"])
    assert result.exit_code == 0, result.output
    assert "this task does not have a description" not in result.output


def test_tasks_read_description_and_json_are_mutually_exclusive(fake_read_task):
    result = runner.invoke(
        genesis_app, ["tasks", "read", "t-abc", "--description", "--json"]
    )
    assert result.exit_code == 1
    assert "Pass either --description or --json, not both." in result.output


def test_tasks_read_default_renders_the_labelled_description_block(fake_read_task):
    """The default block labels the description."""
    result = runner.invoke(genesis_app, ["tasks", "read", "t-abc"])
    assert result.exit_code == 0, result.output
    assert "**description:** First line.\n\nSecond paragraph." in result.output
    assert "**status:** in-progress" in result.output


def test_tasks_read_json_is_raw_and_complete(fake_read_task):
    """``--json`` is the raw task payload — no banner, no header, no footer."""
    result = runner.invoke(genesis_app, ["tasks", "read", "t-abc", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    for field in (
        "uid",
        "title",
        "description",
        "status",
        "priority",
        "project_id",
        "assigned_date",
        "hard_deadline",
        "scheduled_start",
        "completed_at",
        "created",
        "modified",
    ):
        assert field in data, field
    assert data["uid"] == "t-abc"
    assert data["description"] == fake_read_task["description"]
    assert "---" not in result.output
    assert "# Task" not in result.output
    assert "Showing" not in result.output


# ---------------------------------------------------------------------------
# tasks list: the `open` pseudo-status
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_list_tasks_by_status():
    """Patch ``GenesisClient.list_tasks`` and serve per-status fixtures.

    Each status gets its own set of tasks so the merged ``open`` page
    can be checked against the single-status pages.
    """
    from my_extensions.genesis.models import TaskListOut, TaskOut

    catalogue: dict[str, list[TaskOut]] = {
        "needs-action": [
            TaskOut(uid="t-na-1", title="Actionable one", status=Status.NEEDS_ACTION),
            TaskOut(uid="t-na-2", title="Actionable two", status=Status.NEEDS_ACTION),
        ],
        "in-progress": [
            TaskOut(uid="t-ip-1", title="Running one", status=Status.IN_PROGRESS),
        ],
        "completed": [
            TaskOut(uid="t-done-1", title="Done one", status=Status.COMPLETED),
        ],
        "canceled": [
            TaskOut(uid="t-cancel-1", title="Canceled one", status=Status.CANCELED),
        ],
    }

    calls: list[dict] = []

    def _fake(self, **kwargs):
        calls.append(kwargs)
        status = kwargs.get("status")
        items = list(catalogue.get(status or "", []))
        offset = kwargs.get("offset") or 0
        limit = kwargs.get("limit") or len(items)
        page = items[offset : offset + limit]
        return TaskListOut(
            items=page,
            total=len(items),
            offset=offset,
            limit=limit,
        )

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"])
        .GenesisClient,
        "list_tasks",
        _fake,
    ):
        yield calls


def test_tasks_list_open_makes_two_calls(fake_list_tasks_by_status):
    """``open`` fans out one call per open status — never a status="open"."""
    result = runner.invoke(genesis_app, ["tasks", "list", "--status", "open"])
    assert result.exit_code == 0, result.output
    assert len(fake_list_tasks_by_status) == 2
    sent_statuses = [c["status"] for c in fake_list_tasks_by_status]
    assert sent_statuses == ["needs-action", "in-progress"]
    assert "open" not in sent_statuses


def test_tasks_list_open_merges_both_statuses(fake_list_tasks_by_status):
    """The merged page holds the tasks from both open statuses."""
    result = runner.invoke(genesis_app, ["tasks", "list", "--status", "open"])
    assert result.exit_code == 0, result.output
    assert "Actionable one" in result.output
    assert "Actionable two" in result.output
    assert "Running one" in result.output
    assert "Done one" not in result.output


def test_tasks_list_open_caps_the_page_at_the_limit(fake_list_tasks_by_status):
    """The merged page is sliced to ``--limit``."""
    result = runner.invoke(
        genesis_app, ["tasks", "list", "--status", "open", "--limit", "2"]
    )
    assert result.exit_code == 0, result.output
    rendered = [line for line in result.output.splitlines() if line.startswith("[Task ID:")]
    assert len(rendered) == 2


def test_tasks_list_open_footer_echoes_the_pseudo_status(fake_list_tasks_by_status):
    """The footer shows the user's literal filter value, like ``all``."""
    result = runner.invoke(genesis_app, ["tasks", "list", "--status", "open"])
    assert result.exit_code == 0, result.output
    assert "status=open" in result.output


def test_tasks_list_open_json_echoes_the_pseudo_status_and_the_summed_total(
    fake_list_tasks_by_status,
):
    """``--json`` reports the literal ``open`` and the summed total."""
    result = runner.invoke(genesis_app, ["tasks", "list", "--status", "open", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["status"] == "open"
    assert data["total"] == 3
    assert len(data["items"]) == 3


def test_tasks_list_open_forwards_every_other_filter(fake_list_tasks_by_status):
    """The fan-out keeps the rest of the filter set intact."""
    result = runner.invoke(
        genesis_app,
        ["tasks", "list", "--status", "open", "--project-id", "p-1"],
    )
    assert result.exit_code == 0, result.output
    assert len(fake_list_tasks_by_status) == 2
    for call in fake_list_tasks_by_status:
        assert call["project_id"] == "p-1"
        assert call["offset"] == 0


def test_tasks_list_real_statuses_still_make_one_call(fake_list_tasks_by_status):
    """Regression: every real status keeps the single-call path."""
    for status in ("needs-action", "in-progress", "completed", "canceled"):
        fake_list_tasks_by_status.clear()
        result = runner.invoke(genesis_app, ["tasks", "list", "--status", status])
        assert result.exit_code == 0, result.output
        assert len(fake_list_tasks_by_status) == 1
        assert fake_list_tasks_by_status[0]["status"] == status


def test_tasks_list_all_still_makes_one_call_without_a_status(fake_list_tasks_by_status):
    """Regression: ``all`` disables the status filter with one call."""
    result = runner.invoke(genesis_app, ["tasks", "list", "--status", "all"])
    assert result.exit_code == 0, result.output
    assert len(fake_list_tasks_by_status) == 1
    assert fake_list_tasks_by_status[0]["status"] is None


def test_tasks_list_open_help_documents_the_pseudo_status():
    """The help text says ``open`` is a filter, not a status."""
    result = runner.invoke(genesis_app, ["tasks", "list", "--help"])
    assert result.exit_code == 0
    # The rich help panel wraps the text and frames it with box-drawing
    # characters, so compare against a normalised copy.
    text = " ".join(result.output.replace("│", " ").split()).lower()
    assert "open" in text
    assert "not a real status" in text


def test_tasks_create_rejects_the_open_pseudo_status():
    """``open`` is a read-side filter — it is not a creatable status."""
    result = runner.invoke(
        genesis_app, ["tasks", "create", "--title", "x", "--status", "open"]
    )
    assert result.exit_code == 1
    assert "Invalid status 'open'" in result.output


def test_tasks_update_rejects_the_open_pseudo_status():
    """Same on the update side."""
    result = runner.invoke(
        genesis_app, ["tasks", "update", "t-abc", "--status", "open"]
    )
    assert result.exit_code == 1
    assert "Invalid status 'open'" in result.output


# ---------------------------------------------------------------------------
# tasks list: the filter header + the empty-result wording
#
# An empty `tasks list` used to read as "No tasks found." + a footer
# blob, which an agent could not tell apart from "your filter hid
# everything". The output now states the conditions that were applied
# up front, and says plainly why the result set is empty.
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_list_tasks_empty():
    """Patch ``GenesisClient.list_tasks`` to return an empty page.

    ``total=0`` — nothing matched the filters at all.
    """
    calls: list[dict] = []

    def _fake(self, **kwargs):
        calls.append(kwargs)
        from my_extensions.genesis.models import TaskListOut

        return TaskListOut(
            items=[],
            total=0,
            offset=kwargs.get("offset", 0),
            limit=kwargs.get("limit", 30),
        )

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"])
        .GenesisClient,
        "list_tasks",
        _fake,
    ):
        yield calls


@pytest.fixture
def fake_list_tasks_past_end():
    """Patch ``GenesisClient.list_tasks`` to return an empty page that
    is *not* the end of the result set: ``total=3`` rows exist, the
    requested page is empty (the reader asked for a page past the
    end).
    """

    def _fake(self, **kwargs):
        from my_extensions.genesis.models import TaskListOut

        return TaskListOut(
            items=[],
            total=3,
            offset=kwargs.get("offset", 0),
            limit=kwargs.get("limit", 30),
        )

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"])
        .GenesisClient,
        "list_tasks",
        _fake,
    ):
        yield


def test_tasks_list_header_states_the_effective_filters(fake_list_tasks):
    """The first line states the conditions that were actually applied,
    so the reader can see what was searched for without parsing the
    footer."""
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "list",
            "--status", "in-progress",
            "--project-id", "p-1",
            "--search-query", "invoice",
            "--assigned-date-start", "2026-01-01",
            "--assigned-date-end", "2026-02-01",
        ],
    )
    assert result.exit_code == 0, result.output
    header = result.output.splitlines()[0]
    assert header == (
        "_Filters: status=in-progress, project_id=p-1, search_query=invoice, "
        "assigned_date_start=2026-01-01, assigned_date_end=2026-02-01._"
    )


def test_tasks_list_header_precedes_the_task_lines(fake_list_tasks):
    """The header comes first, then the task lines, then the footer."""
    result = runner.invoke(genesis_app, ["tasks", "list"])
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0].startswith("_Filters: ")
    assert lines[1] == ""
    assert lines[2].startswith("[Task ID: ")


def test_tasks_list_header_omits_unset_filters(fake_list_tasks):
    """Only the conditions that were actually set are stated."""
    result = runner.invoke(genesis_app, ["tasks", "list"])
    assert result.exit_code == 0, result.output
    header = result.output.splitlines()[0]
    # The default is the ``open`` pseudo-status, spelled out in the
    # header (it fans out to two real statuses on the wire).
    assert header == "_Filters: status=open (needs-action|in-progress)._"
    assert "search_query" not in header
    assert "project_id" not in header
    assert "assigned_date_start" not in header


def test_tasks_list_header_uses_local_tz_not_utc_for_datetimes(
    fake_list_tasks, monkeypatch
):
    """The header shows the *local* representation of the parsed
    datetime filters (not the wire UTC), matching the footer's own
    convention."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "America/Los_Angeles")
    reset_timezone_cache()
    try:
        result = runner.invoke(
            genesis_app,
            [
                "tasks", "list",
                "--status", "completed",
                "--completed-at-start", "2026-01-15",  # date only
                "--completed-at-end", "2026-01-16",
            ],
        )
        assert result.exit_code == 0, result.output
        header = result.output.splitlines()[0]
        assert "completed_at_start=2026-01-15 00:00 PST" in header
        assert "completed_at_end=2026-01-16 00:00 PST" in header
        # No Z-suffixed UTC in the header (the wire string is internal).
        assert "2026-01-15T08:00:00Z" not in header
    finally:
        reset_timezone_cache()


def test_tasks_list_header_spells_out_the_open_fan_out(fake_list_tasks_by_status):
    """``open`` is a CLI-side expansion — the header says which statuses
    were actually asked for."""
    result = runner.invoke(genesis_app, ["tasks", "list", "--status", "open"])
    assert result.exit_code == 0, result.output
    header = result.output.splitlines()[0]
    assert header == "_Filters: status=open (needs-action|in-progress)._"
    # The footer keeps the literal value (its format is a stable contract).
    assert "has more=no, status=open)._" in result.output


def test_tasks_list_header_shows_status_all_when_no_status_filter(
    fake_list_tasks_by_status,
):
    """``all`` disables the status filter — the header says so."""
    result = runner.invoke(genesis_app, ["tasks", "list", "--status", "all"])
    assert result.exit_code == 0, result.output
    header = result.output.splitlines()[0]
    assert header == "_Filters: status=all._"


def test_tasks_list_zero_matches_says_no_task_matches(fake_list_tasks_empty):
    """The headline fix: an empty result set says *that the filter
    excluded everything*, not the generic "No tasks found."."""
    result = runner.invoke(
        genesis_app, ["tasks", "list", "--search-query", "invoice"]
    )
    assert result.exit_code == 0, result.output
    assert "No task matches these filter conditions." in result.output
    # The old generic wording is gone.
    assert "No tasks found." not in result.output


def test_tasks_list_page_past_the_end_does_not_claim_no_match(
    fake_list_tasks_past_end,
):
    """``total > 0`` with an empty page means "wrong page", not "no
    task matches" — the verdict must not lie."""
    result = runner.invoke(genesis_app, ["tasks", "list", "--offset", "90"])
    assert result.exit_code == 0, result.output
    assert "No task matches these filter conditions." not in result.output
    assert "No tasks on this page" in result.output
    assert "retry with --offset 0" in result.output


def test_tasks_list_no_filters_says_the_list_is_empty(fake_list_tasks_empty):
    """With no narrowing condition at all, the list itself is empty —
    saying "no task matches these filters" would be misleading."""
    result = runner.invoke(genesis_app, ["tasks", "list", "--status", "all"])
    assert result.exit_code == 0, result.output
    assert "No task found — the task list is empty." in result.output
    assert "No task matches these filter conditions." not in result.output


def test_tasks_list_json_includes_the_filters_object(fake_list_tasks_empty):
    """The JSON payload carries the same conditions (additive — the
    pre-existing keys keep their meaning)."""
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "list",
            "--project-id", "p-1",
            "--search-query", "invoice",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    # The default status is the ``open`` pseudo-status; the wire
    # fan-out statuses never leak into the payload (the single-status
    # path's old behaviour of echoing the wire status is replaced).
    assert data["filters"]["status"] == "open"
    assert data["filters"]["project_id"] == "p-1"
    assert data["filters"]["search_query"] == "invoice"
    # The pre-existing keys are untouched.
    assert data["status"] == "open"
    assert data["total"] == 0
    assert data["items"] == []
    # The plain verdict rides along too.
    assert data["message"] == "No task matches these filter conditions."


# ---------------------------------------------------------------------------
# stats
# ---------------------------------------------------------------------------


def _statistics_payload(period: str = "this-week") -> dict:
    return {
        "period": period,
        "kpis": {
            "total_minutes": 120.0,
            "session_count": 3,
            "avg_minutes": 40.0,
            "tasks_touched": 1,
            "minutes_by_category": {
                "work": 0.0, "play": 0.0, "workout": 0.0,
                "personal": 0.0, "other": 120.0,
            },
        },
        "daily": [
            {"day": "2026-09-09", "minutes": 120.0,
             "minutes_by_category": {
                 "work": 0.0, "play": 0.0, "workout": 0.0,
                 "personal": 0.0, "other": 120.0,
             }},
        ],
        "by_task": [
            {
                "title": "Write report",
                "count": 2,
                "total_seconds": 4800.0,
                "avg_seconds": 2400.0,
            },
        ],
        "by_category": [
            {"category": "other", "count": 3, "total_seconds": 7200.0},
            {"category": "work", "count": 0, "total_seconds": 0.0},
            {"category": "play", "count": 0, "total_seconds": 0.0},
            {"category": "workout", "count": 0, "total_seconds": 0.0},
            {"category": "personal", "count": 0, "total_seconds": 0.0},
        ],
        "recent": [
            {
                "uid": "l-abc",
                "start": "2026-09-09T10:00:00.000Z",
                "label": "Writing",
                "task_title": "Write report",
                "mode": "countup",
                "duration_seconds": 2400.0,
            },
        ],
    }


@pytest.fixture
def fake_get_statistics():
    """Patch ``GenesisClient.get_statistics`` with a canned payload.

    Records every call so tests can assert on (period, top_n, recent_limit).
    """
    calls: list[dict] = []

    def _fake(self, *, period=None, top_n=None, recent_limit=None):
        calls.append(
            {"period": period, "top_n": top_n, "recent_limit": recent_limit}
        )
        # The patched function returns a real pydantic model — the CLI's
        # --json path calls ``model_dump`` on it.
        from my_extensions.genesis.models import (
            ByCategory,
            ByTask,
            DailyPoint,
            Kpis,
            RecentSession,
            StatisticsOut,
            StatisticsPeriod,
            TimeLogCategory,
            TimeLogMode,
        )

        return StatisticsOut(
            period=StatisticsPeriod(period) if period else StatisticsPeriod.THIS_WEEK,
            kpis=Kpis(
                total_minutes=120.0,
                session_count=3,
                avg_minutes=40.0,
                tasks_touched=1,
                minutes_by_category={
                    TimeLogCategory.WORK: 0.0,
                    TimeLogCategory.PLAY: 0.0,
                    TimeLogCategory.WORKOUT: 0.0,
                    TimeLogCategory.PERSONAL: 0.0,
                    TimeLogCategory.OTHER: 120.0,
                },
            ),
            daily=[
                DailyPoint(
                    day=date(2026, 9, 9),
                    minutes=120.0,
                    minutes_by_category={
                        TimeLogCategory.WORK: 0.0,
                        TimeLogCategory.PLAY: 0.0,
                        TimeLogCategory.WORKOUT: 0.0,
                        TimeLogCategory.PERSONAL: 0.0,
                        TimeLogCategory.OTHER: 120.0,
                    },
                ),
            ],
            by_task=[
                ByTask(
                    title="Write report",
                    count=2,
                    total_seconds=4800.0,
                    avg_seconds=2400.0,
                ),
            ],
            by_category=[
                ByCategory(category=TimeLogCategory.OTHER, count=3, total_seconds=7200.0),
                ByCategory(category=TimeLogCategory.WORK, count=0, total_seconds=0.0),
                ByCategory(category=TimeLogCategory.PLAY, count=0, total_seconds=0.0),
                ByCategory(category=TimeLogCategory.WORKOUT, count=0, total_seconds=0.0),
                ByCategory(category=TimeLogCategory.PERSONAL, count=0, total_seconds=0.0),
            ],
            recent=[
                RecentSession(
                    uid="l-abc",
                    start=datetime(2026, 9, 9, 10, 0, tzinfo=timezone.utc),
                    label="Writing",
                    task_title="Write report",
                    mode=TimeLogMode.COUNTUP,
                    duration_seconds=2400.0,
                ),
            ],
        )

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"])
        .GenesisClient,
        "get_statistics",
        _fake,
    ):
        yield calls


def test_stats_default_invokes_endpoint_with_no_params(fake_get_statistics):
    result = runner.invoke(genesis_app, ["stats"])
    assert result.exit_code == 0, result.output
    assert len(fake_get_statistics) == 1
    # No params means no overrides \u2014 let the server apply defaults.
    assert fake_get_statistics[0] == {
        "period": None,
        "top_n": None,
        "recent_limit": None,
    }
    assert "Statistics \u2014 this-week" in result.output
    assert "Total focus time" in result.output


def test_stats_period_validates_then_passes_through(fake_get_statistics):
    """Invalid period fails before the network is touched."""
    result = runner.invoke(genesis_app, ["stats", "--period", "next-week"])
    assert result.exit_code != 0
    assert "Invalid stats period" in result.output
    assert fake_get_statistics == []


def test_stats_period_valid_passes_through(fake_get_statistics):
    result = runner.invoke(
        genesis_app,
        ["stats", "--period", "this-month", "--top-n", "5", "--recent-limit", "15"],
    )
    assert result.exit_code == 0, result.output
    assert fake_get_statistics[0] == {
        "period": "this-month",
        "top_n": 5,
        "recent_limit": 15,
    }


def test_stats_json_returns_full_payload(fake_get_statistics):
    result = runner.invoke(genesis_app, ["stats", "--period", "all-time", "--json"])
    assert result.exit_code == 0, result.output
    body = json.loads(result.output)
    assert body["period"] == "all-time"
    assert body["kpis"]["session_count"] == 3
    assert len(body["recent"]) == 1


def test_stats_error_surfaces_genesis_api_error():
    from my_extensions.genesis.api.client import GenesisAPIError

    def _boom(self, **_):
        raise GenesisAPIError(503, {"detail": "service down"}, "GET ... failed")

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"])
        .GenesisClient,
        "get_statistics",
        _boom,
    ):
        result = runner.invoke(genesis_app, ["stats"])
    assert result.exit_code != 0
    assert "503" in result.output


# ---------------------------------------------------------------------------
# overview: --stats-period flows through
# ---------------------------------------------------------------------------


def test_overview_stats_period_passes_through_to_build_overview():
    """``--stats-period`` on overview is forwarded to build_overview."""
    from unittest.mock import patch as _patch

    captured: dict = {}

    def _fake_build_overview(client, period, **kwargs):
        captured.update(kwargs)
        from datetime import date as _d

        from my_extensions.genesis.overview import OverviewResult

        return OverviewResult(
            window={"start": "2026-01-15", "end": "2026-01-15", "direction": "plan", "label": "day"},
            period="day",
            journals=[],
            tasks=[],
            total_tasks_returned=0,
            markdown="# stub",
        )

    with _patch(
        "my_extensions.genesis.commands.overview.build_overview", _fake_build_overview
    ):
        result = runner.invoke(
            genesis_app,
            ["overview", "--period", "day", "--stats-period", "last-30-days"],
        )
    assert result.exit_code == 0, result.output
    assert captured.get("stats_period") == "last-30-days"


def test_overview_stats_period_invalid_fails_before_network():
    """Invalid --stats-period fails at CLI validation, not from a 4xx."""
    result = runner.invoke(
        genesis_app,
        ["overview", "--period", "day", "--stats-period", "yesterday"],
    )
    assert result.exit_code != 0
    assert "Invalid stats period" in result.output


def test_overview_json_includes_missing_slots():
    """The ``--json`` payload carries ``missing_slots`` so a structured
    consumer can see gaps without parsing markdown."""
    from unittest.mock import patch as _patch
    from datetime import date as _d

    from my_extensions.genesis.overview import OverviewResult
    from my_extensions.genesis.queries import Slot

    def _fake_build_overview(client, period, **kwargs):
        return OverviewResult(
            window={"start": "2026-01-01", "end": "2026-01-31", "direction": "plan", "label": "month"},
            period="month",
            journals=[],
            tasks=[],
            total_tasks_returned=0,
            statistics=None,
            statistics_error=None,
            markdown="<JOURNALS>...</JOURNALS>",
            missing_slots=[
                Slot("monthly", _d(2026, 1, 1), _d(2026, 1, 31), "Monthly for January 2026"),
            ],
        )

    with _patch("my_extensions.genesis.commands.overview.build_overview", _fake_build_overview):
        result = runner.invoke(genesis_app, ["overview", "--period", "month", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert "missing_slots" in data
    assert len(data["missing_slots"]) == 1
    assert data["missing_slots"][0]["type"] == "monthly"
    assert data["missing_slots"][0]["date_start"] == "2026-01-01"
    assert data["missing_slots"][0]["label"] == "Monthly for January 2026"


# ---------------------------------------------------------------------------
# time-log: category rendering
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_read_time_log():
    """Patch ``GenesisClient.read_time_log`` with a canned entry."""

    def _make(category: str):
        from my_extensions.genesis.models import (
            Status,
            TimeLogCategory,
            TimeLogEntryOut,
            TimeLogMode,
        )

        return TimeLogEntryOut(
            uid="tl-1",
            label="Gym session",
            start=datetime(2026, 9, 9, 9, 0, tzinfo=timezone.utc),
            due=None,
            completed_at=None,
            status=Status.COMPLETED,
            mode=TimeLogMode.COUNTUP,
            task_id=None,
            description=None,
            created=None,
            modified=None,
            category=TimeLogCategory(category),
        )

    calls: list[str] = []

    def _fake(self, uid: str):
        calls.append(uid)
        # Return whatever the test set up via a module-level handle.
        return _last_entry[0]

    # Use a single-element list as a mutable handle so each test can
    # stage the entry before invoking the CLI.
    _last_entry: list = [None]

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"])
        .GenesisClient,
        "read_time_log",
        _fake,
    ):
        # Stash helpers on the fixture so tests can call them.
        fake_read_time_log.set_category = lambda c: _last_entry.__setitem__(0, _make(c))
        fake_read_time_log.calls = calls
        yield fake_read_time_log


def test_time_log_read_includes_category_line(fake_read_time_log):
    """``time_log read`` always renders the category, including ``other``."""
    fake_read_time_log.set_category("workout")
    result = runner.invoke(genesis_app, ["time-log", "read", "tl-1"])
    assert result.exit_code == 0, result.output
    assert "**category:** workout" in result.output


def test_time_log_read_shows_other_category(fake_read_time_log):
    """``other`` is an explicit tag and is shown, not hidden."""
    fake_read_time_log.set_category("other")
    result = runner.invoke(genesis_app, ["time-log", "read", "tl-1"])
    assert result.exit_code == 0, result.output
    assert "**category:** other" in result.output


def test_time_log_read_renders_local_time(fake_read_time_log):
    """Time stamps must render in local time (with TZ label), not UTC ``+00:00``.

    Regression: ``time_log read`` used to call ``.isoformat()`` on the
    tz-aware datetime, which preserves the wire's UTC offset. The
    rest of the CLI uses ``format_for_display`` which converts to the
    user's local timezone and adds the TZ label.
    """
    fake_read_time_log.set_category("workout")
    result = runner.invoke(genesis_app, ["time-log", "read", "tl-1"])
    assert result.exit_code == 0, result.output
    # The wire start is 2026-09-09 09:00 UTC. output must not contain
    # the UTC-iso suffix ``+00:00`` anywhere on the timestamp lines.
    assert "+00:00" not in result.output
    # And the start line should mention the local-time formatted value.
    # ``format_for_display`` produces ``YYYY-MM-DD HH:MM TZ`` — we just
    # check the date and a space (no trailing ``T`` / offset).
    assert "**start:** 2026-09-09" in result.output
    assert "**start:** 2026-09-09T" not in result.output


def test_stats_renders_by_category_section(fake_get_statistics):
    """The new ``## By category`` section appears in the stats output."""
    result = runner.invoke(genesis_app, ["stats"])
    assert result.exit_code == 0, result.output
    assert "## By category" in result.output
    # Other is the only non-zero category in the fixture, so it's the
    # only row visible.
    assert "| other | 3 |" in result.output


def test_stats_renders_per_day_breakdown(fake_get_statistics):
    """Days with non-zero non-``other`` categories get a `↳ ...` line."""
    # The fixture has day 2026-09-09 with 120 minutes all in ``other``.
    # The breakdown line should be skipped because every non-zero bucket
    # is ``other`` (per the formatter's noise-control rule).
    result = runner.invoke(genesis_app, ["stats"])
    assert result.exit_code == 0, result.output
    assert "2026-09-09" in result.output
    # No `↳` line because the only non-zero bucket is ``other``.
    assert "\u21b3" not in result.output


def test_stats_renders_kpi_by_category_line(fake_get_statistics):
    """The KPI section adds a per-category breakdown line for non-zero buckets."""
    result = runner.invoke(genesis_app, ["stats"])
    assert result.exit_code == 0, result.output
    assert "**By category:** other 2h" in result.output


# ---------------------------------------------------------------------------
# stats: the best-effort XP section
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_game_for_stats():
    """Patch the game-layer methods the ``stats`` XP block depends on.

    ``list_stats`` → canned config (two stats, config order); ``
    list_xp_events`` → canned events. ``holder`` carries the canned
    responses so a test can swap in an exception.
    """
    from my_extensions.genesis import api
    from my_extensions.genesis.models import (
        StatConfigOut,
        XpEventKind,
        XpEventListOut,
        XpEventOut,
    )

    calls: list[dict] = []
    holder: dict = {
        "stats": [
            StatConfigOut(id="discipline", label="Discipline"),
            StatConfigOut(id="vitality", label="Vitality"),
        ],
        "events": XpEventListOut(
            items=[
                XpEventOut(
                    uid="x-1", stat_id="discipline", delta=30,
                    kind=XpEventKind.GAIN, reason="",
                    occurred_at=datetime(2026, 11, 25, 9, 0, tzinfo=timezone.utc),
                    idempotency_key="k1",
                ),
                XpEventOut(
                    uid="x-2", stat_id="discipline", delta=-5,
                    kind=XpEventKind.LOSS, reason="missed goal",
                    occurred_at=datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc),
                    idempotency_key="k2",
                ),
            ],
            total=2, offset=0, limit=500,
        ),
    }

    def _fake_list_stats(self) -> list:
        calls.append({"method": "list_stats"})
        value = holder["stats"]
        if isinstance(value, Exception):
            raise value
        return value

    def _fake_list_xp_events(self, **kwargs):
        calls.append({"method": "list_xp_events", **kwargs})
        value = holder["events"]
        if isinstance(value, Exception):
            raise value
        return value

    with patch.object(api.client.GenesisClient, "list_stats", _fake_list_stats), \
         patch.object(api.client.GenesisClient, "list_xp_events", _fake_list_xp_events):
        yield {"calls": calls, "holder": holder}


def test_stats_xp_section_renders_delta_and_pointer(
    fake_get_statistics, fake_game_for_stats
):
    """With the game layer active, ``stats`` appends a ``## XP`` section:
    the per-stat delta for the period, and a dig-in pointer carrying
    the period's date bounds."""
    result = runner.invoke(genesis_app, ["stats", "--period", "this-week"])
    assert result.exit_code == 0, result.output
    assert "## XP (this-week" in result.output
    # discipline: 30 gain, 5 loss, 2 events.
    assert "- discipline: +25 net" in result.output
    assert "\u22125 loss, 2 events" in result.output
    # vitality: no events in the period → a zero line, not missing.
    assert "- vitality: +0 net" in result.output
    # Dig-in pointer: --since is the week's Monday, --until is today
    # (the last covered day; xp list applies end-of-day itself).
    today = date.today()
    monday = today - __import__("datetime").timedelta(days=today.isoweekday() - 1)
    assert f"--since {monday.isoformat()} --until {today.isoformat()}" in result.output
    # The XP fetch used the window's dates, not raw user input.
    xp_call = [c for c in fake_game_for_stats["calls"] if c["method"] == "list_xp_events"]
    assert len(xp_call) == 1


def test_stats_xp_section_all_time_has_no_since(
    fake_get_statistics, fake_game_for_stats
):
    """``all-time`` has no lower bound: the pointer carries only
    ``--until``."""
    result = runner.invoke(genesis_app, ["stats", "--period", "all-time"])
    assert result.exit_code == 0, result.output
    today = date.today()
    assert f"Dig in: `genesis xp list --until {today.isoformat()}`" in result.output
    assert "--since" not in result.output.split("Dig in:")[-1]


def test_stats_game_disabled_skips_xp_section_silently(
    fake_get_statistics, fake_game_for_stats
):
    """A 403 from the game gate means the user opted out: no section,
    no error, the stats output stands alone."""
    from my_extensions.genesis.api.client import GenesisAPIError

    fake_game_for_stats["holder"]["stats"] = GenesisAPIError(
        403, {"detail": "disabled"}, "GET /game/character failed"
    )
    result = runner.invoke(genesis_app, ["stats"])
    assert result.exit_code == 0, result.output
    assert "## XP" not in result.output


def test_stats_xp_fetch_failure_renders_note_not_error(
    fake_get_statistics, fake_game_for_stats
):
    """A non-403 failure of the XP fetch renders a one-line note in the
    section; the stats output itself still succeeds."""
    from my_extensions.genesis.api.client import GenesisAPIError

    fake_game_for_stats["holder"]["events"] = GenesisAPIError(
        500, {"detail": "boom"}, "GET /game/character/xp-events failed"
    )
    result = runner.invoke(genesis_app, ["stats"])
    assert result.exit_code == 0, result.output
    assert "## XP" in result.output
    # The note carries the error's str() form (the HTTP envelope), the
    # same convention as every other CLI error surface.
    assert "HTTP 500" in result.output


def test_stats_json_carries_xp_payload(
    fake_get_statistics, fake_game_for_stats
):
    """``--json`` adds an ``xp`` key with the window, the per-stat
    rollup, and a note on failure; the key is null when the game
    layer is absent."""
    result = runner.invoke(genesis_app, ["stats", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["xp"] is not None
    assert data["xp"]["period"] == "this-week"
    assert data["xp"]["by_stat"]["discipline"]["gained"] == 30
    assert data["xp"]["by_stat"]["vitality"]["events"] == 0
    assert data["xp"]["note"] is None


# ---------------------------------------------------------------------------
# journals read: UID lookup (unchanged) vs period-anchor lookup (new)
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_read_journal():
    """Patch ``GenesisClient.read_journal`` with a canned payload keyed by uid."""
    from my_extensions.genesis.models import (
        EntryType,
        JournalEntryOut,
        JournalListOut,
    )

    def _make_journal(uid: str, type_: str, d: str, ref: str | None, content: str) -> JournalEntryOut:
        return JournalEntryOut(
            uid=uid,
            type=EntryType(type_),
            date=date.fromisoformat(d),
            reference_date=date.fromisoformat(ref) if ref else None,
            content=content,
        )

    store: dict[str, JournalEntryOut] = {
        "abc": _make_journal("abc", "weekly", "2026-01-15", "2026-01-12", "Big launch week."),
        "def": _make_journal("def", "daily", "2026-01-15", None, "Today I shipped the report."),
    }

    def _read(self, uid: str) -> JournalEntryOut | None:
        return store.get(uid)

    list_calls: list[dict] = []

    def _list(self, **kwargs) -> JournalListOut:
        list_calls.append(kwargs)
        # Simulate "found an entry anchored on date_start==date_end==anchor".
        anchor = kwargs.get("date_start")
        if anchor and anchor in (j.reference_date.isoformat() if j.reference_date else j.date.isoformat() for j in store.values()):
            for j in store.values():
                ref_iso = j.reference_date.isoformat() if j.reference_date else j.date.isoformat()
                if ref_iso == anchor and j.type.value == kwargs.get("type"):
                    return JournalListOut(items=[j], total=1, offset=0, limit=1)
        return JournalListOut(items=[], total=0, offset=0, limit=1)

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"]).GenesisClient,
        "read_journal",
        _read,
    ), patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"]).GenesisClient,
        "list_journals",
        _list,
    ):
        yield {"store": store, "list_calls": list_calls}


def test_journals_read_by_uid_still_works(fake_read_journal):
    """The existing UID path must be unchanged after extending the
    command with --type/--date."""
    result = runner.invoke(genesis_app, ["journals", "read", "abc"])
    assert result.exit_code == 0, result.output
    assert "Big launch week." in result.output
    # The period label replaces the bare creation date in the header.
    assert "Week of Jan 12 – Jan 18, 2026" in result.output


def test_journals_read_by_period_weekly_resolves_midweek_date(fake_read_journal):
    """An agent typing any day in the ISO week (here Wednesday Jan 14)
    should land on the Monday-anchored weekly entry. The CLI normalises
    before the list call, so the agent doesn't need to know what's a Monday."""
    result = runner.invoke(
        genesis_app, ["journals", "read", "--type", "weekly", "--date", "2026-01-14"]
    )
    assert result.exit_code == 0, result.output
    assert "Big launch week." in result.output
    # The list call was for the Monday anchor, not the user-typed date.
    assert fake_read_journal["list_calls"][0]["type"] == "weekly"
    assert fake_read_journal["list_calls"][0]["date_start"] == "2026-01-12"
    assert fake_read_journal["list_calls"][0]["date_end"] == "2026-01-12"


def test_journals_read_by_period_daily(fake_read_journal):
    """Daily type is its own anchor — the user types the date directly."""
    result = runner.invoke(
        genesis_app, ["journals", "read", "--type", "daily", "--date", "2026-01-15"]
    )
    assert result.exit_code == 0, result.output
    assert "Today I shipped the report." in result.output
    assert fake_read_journal["list_calls"][0]["type"] == "daily"
    assert fake_read_journal["list_calls"][0]["date_start"] == "2026-01-15"


def test_journals_read_by_period_monthly_normalises_to_first(fake_read_journal, fake_read_journal_extra_store):
    """Any date in the month resolves to the 1st as the lookup anchor."""
    # Add a monthly entry to the store for this test only.
    from my_extensions.genesis.models import (
        EntryType,
        JournalEntryOut,
    )
    fake_read_journal["store"]["m1"] = JournalEntryOut(
        uid="m1", type=EntryType.MONTHLY,
        date=date(2026, 1, 1), reference_date=date(2026, 1, 1),
        content="Monthly theme: focus on the launch.",
    )
    result = runner.invoke(
        genesis_app, ["journals", "read", "--type", "monthly", "--date", "2026-01-25"]
    )
    assert result.exit_code == 0, result.output
    assert "Monthly theme: focus on the launch." in result.output
    assert fake_read_journal["list_calls"][-1]["date_start"] == "2026-01-01"


@pytest.fixture
def fake_read_journal_extra_store(fake_read_journal):
    """Trap to keep pytest happy when the next test's store-mutation
    fixture chain is examined in isolation. Currently a no-op."""
    return fake_read_journal


def test_journals_read_by_period_missing_entry_emits_create_hint(fake_read_journal):
    """The whole point of period lookup: when nothing exists, the
    error tells the agent exactly what command to run to create it,
    so they don't have to compute the anchor themselves."""
    result = runner.invoke(
        genesis_app, ["journals", "read", "--type", "weekly", "--date", "2026-02-04"]
    )
    assert result.exit_code != 0
    assert "No weekly journal for Week of Feb 2 – Feb 8, 2026 exists." in result.output
    assert "genesis journals create --type weekly --date 2026-02-04" in result.output


def test_journals_read_uid_and_period_is_rejected(fake_read_journal):
    """The two lookup forms are mutually exclusive — picking both
    is a CLI-level error, not a silent ambiguity."""
    result = runner.invoke(
        genesis_app,
        ["journals", "read", "abc", "--type", "weekly", "--date", "2026-01-14"],
    )
    assert result.exit_code != 0
    assert "not both" in result.output


def test_journals_read_neither_uid_nor_period_is_rejected(fake_read_journal):
    """Neither form is also a CLI-level error — the command has no
    sensible default."""
    result = runner.invoke(genesis_app, ["journals", "read"])
    assert result.exit_code != 0
    assert "Pass a UID argument" in result.output


def test_journals_read_period_requires_period_type(fake_read_journal):
    """``project``, ``task`` and ``misc`` have no period anchor — the CLI
    refuses period lookup rather than silently resolving to the bare
    date."""
    result = runner.invoke(
        genesis_app, ["journals", "read", "--type", "project", "--date", "2026-01-15"]
    )
    assert result.exit_code != 0
    assert "project/task/misc have no anchor" in result.output


def test_journals_read_period_rejects_a_task_type(fake_read_journal):
    """A task journal has no period anchor either — it is found by UID
    or by ``journals list --task-id``."""
    result = runner.invoke(
        genesis_app, ["journals", "read", "--type", "task", "--date", "2026-01-15"]
    )
    assert result.exit_code != 0
    assert "project/task/misc have no anchor" in result.output


def test_journals_read_period_partial_args_rejected(fake_read_journal):
    """Passing only one of (--type, --date) is not enough — both required."""
    result = runner.invoke(
        genesis_app, ["journals", "read", "--type", "weekly"]
    )
    assert result.exit_code != 0
    assert "--date YYYY-MM-DD" in result.output


# ---------------------------------------------------------------------------
# journals create --batch
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_create_journal():
    """Patch ``GenesisClient.create_journal`` and ``list_journals``.

    The duplicate precheck is what gives ``journals create --batch``
    its tight per-item semantics, so both methods need stubs.
    """
    from my_extensions.genesis.models import (
        EntryType,
        JournalEntryCreateIn,
        JournalEntryOut,
        JournalListOut,
    )

    created: list[JournalEntryCreateIn] = []
    existing_anchors: set[tuple[str, str]] = set()  # (type, anchor_iso)
    list_calls: list[dict] = []

    def _create(self, body: JournalEntryCreateIn) -> JournalEntryOut:
        created.append(body)
        # Simulate the backend's anchor: weekly→Monday, monthly→1st, etc.
        from my_extensions.genesis.dates import normalize_journal_date

        anchor_iso = normalize_journal_date(body.type.value, body.date.isoformat())
        existing_anchors.add((body.type.value, anchor_iso))
        return JournalEntryOut(
            uid=f"j-{len(created)}",
            type=body.type,
            date=body.date,
            reference_date=date.fromisoformat(anchor_iso),
            title=body.title,
            content=body.content,
            project_id=body.project_id,
        )

    def _list(self, **kwargs) -> JournalListOut:
        list_calls.append(kwargs)
        type_ = kwargs.get("type")
        anchor = kwargs.get("date_start")
        if (type_, anchor) in existing_anchors:
            return JournalListOut(
                items=[
                    JournalEntryOut(
                        uid=f"existing-{type_}-{anchor}",
                        type=EntryType(type_),
                        date=date.fromisoformat(anchor),
                        reference_date=date.fromisoformat(anchor),
                        title=None,
                        content="pre-existing",
                        project_id=None,
                    )
                ],
                total=1,
                offset=0,
                limit=kwargs.get("limit") or 30,
            )
        return JournalListOut(items=[], total=0, offset=0, limit=kwargs.get("limit") or 30)

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"]).GenesisClient,
        "create_journal",
        _create,
    ), patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"]).GenesisClient,
        "list_journals",
        _list,
    ):
        yield {"created": created, "list_calls": list_calls}


def test_journals_create_batch_seeds_multiple_periodics(fake_create_journal):
    """A monthly seed: four weeklies + one monthly anchor."""
    payload = json.dumps([
        {"type": "weekly", "date": "2026-01-05", "content": "Wk1"},
        {"type": "weekly", "date": "2026-01-12", "content": "Wk2"},
        {"type": "weekly", "date": "2026-01-19", "content": "Wk3"},
        {"type": "weekly", "date": "2026-01-26", "content": "Wk4"},
        {"type": "monthly", "date": "2026-01-01", "content": "Jan theme"},
    ])
    result = runner.invoke(
        genesis_app, ["journals", "create", "--batch", "-"], input=payload
    )
    assert result.exit_code == 0, result.output
    assert "Created 5 journals." in result.output
    assert len(fake_create_journal["created"]) == 5
    types = [b.type.value for b in fake_create_journal["created"]]
    assert types == ["weekly", "weekly", "weekly", "weekly", "monthly"]


def test_journals_create_batch_rejects_duplicate_per_item(fake_create_journal):
    """If item 2 conflicts with an existing entry, the CLI aborts on
    that item with a pointer to the conflicting UID. Items 0 and 1
    are still created (the agent can retry without them)."""
    payload = json.dumps([
        {"type": "weekly", "date": "2026-01-05", "content": "Wk1"},
        {"type": "weekly", "date": "2026-01-12", "content": "Wk2"},
        {"type": "weekly", "date": "2026-01-12", "content": "dup of Wk2"},
    ])
    result = runner.invoke(
        genesis_app, ["journals", "create", "--batch", "-"], input=payload
    )
    assert result.exit_code != 0
    assert "Batch item 2" in result.output
    assert "already exists" in result.output
    # First two were created before the duplicate was hit.
    assert len(fake_create_journal["created"]) == 2


def test_journals_create_batch_rejects_partial_flags(fake_create_journal):
    """--batch is mutually exclusive with --type/--date/--content."""
    payload = json.dumps([{"type": "weekly", "date": "2026-01-05", "content": "x"}])
    result = runner.invoke(
        genesis_app,
        ["journals", "create", "--type", "weekly", "--date", "2026-01-05",
         "--content", "x", "--batch", "-"],
        input=payload,
    )
    assert result.exit_code != 0
    assert "not both" in result.output


def test_journals_create_batch_requires_required_fields(fake_create_journal):
    """Every spec needs type/date/content; the CLI refuses silently-
    missing fields so the agent doesn't get a confusing 422 from the
    server."""
    payload = json.dumps([
        {"type": "weekly", "content": "missing date"},
    ])
    result = runner.invoke(
        genesis_app, ["journals", "create", "--batch", "-"], input=payload
    )
    assert result.exit_code != 0
    assert "must include a 'date' field" in result.output


def test_journals_create_batch_json_output(fake_create_journal):
    """The --json flag returns a list of created journals, parallel
    to tasks create --batch --json."""
    payload = json.dumps([
        {"type": "daily", "date": "2026-01-15", "content": "Today."},
    ])
    result = runner.invoke(
        genesis_app, ["journals", "create", "--batch", "-", "--json"], input=payload
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert isinstance(data, list)
    assert len(data) == 1
    assert data[0]["type"] == "daily"


def test_journals_create_batch_rejects_non_object_spec(fake_create_journal):
    """An array containing a string (where an object was expected)
    fails fast with a clear error rather than crashing on .get()."""
    payload = json.dumps(["not-a-dict"])
    result = runner.invoke(
        genesis_app, ["journals", "create", "--batch", "-"], input=payload
    )
    assert result.exit_code != 0
    assert "must be a JSON object" in result.output


def test_journals_create_single_still_requires_required_flags(fake_create_journal):
    """The CLI must not silently default missing required flags. The
    previous '...' default was unsafe once --batch was added."""
    result = runner.invoke(genesis_app, ["journals", "create"])
    assert result.exit_code != 0
    assert "--type and --content are required" in result.output
    # --date is optional now (it defaults to today).
    assert "--date defaults to today" in result.output


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# journals create: --date defaults to today
# ---------------------------------------------------------------------------


def test_journals_create_defaults_to_today(fake_create_journal, monkeypatch):
    """An omitted ``--date`` means today (local time)."""
    from my_extensions.genesis.dates import format_local_date, reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    result = runner.invoke(
        genesis_app, ["journals", "create", "--type", "daily", "--content", "x"]
    )
    assert result.exit_code == 0, result.output
    created = fake_create_journal["created"]
    assert len(created) == 1
    assert created[0].date == date.fromisoformat(format_local_date())


def test_journals_create_defaults_to_todays_period_anchor(
    fake_create_journal, monkeypatch
):
    """A periodic type with no ``--date`` lands on today's anchor."""
    from my_extensions.genesis.dates import (
        format_local_date,
        normalize_journal_date,
        reset_timezone_cache,
    )

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    result = runner.invoke(
        genesis_app, ["journals", "create", "--type", "weekly", "--content", "x"]
    )
    assert result.exit_code == 0, result.output
    created = fake_create_journal["created"]
    assert len(created) == 1
    expected = normalize_journal_date("weekly", format_local_date())
    assert created[0].date == date.fromisoformat(expected)


def test_journals_create_still_honours_an_explicit_date(fake_create_journal):
    """An explicit ``--date`` wins over the default."""
    result = runner.invoke(
        genesis_app,
        ["journals", "create", "--type", "daily", "--date", "2026-01-05", "--content", "x"],
    )
    assert result.exit_code == 0, result.output
    created = fake_create_journal["created"]
    assert len(created) == 1
    assert created[0].date == date(2026, 1, 5)


def test_journals_create_default_still_rejects_a_duplicate(fake_create_journal):
    """The duplicate precheck fires on the defaulted anchor too."""
    first = runner.invoke(
        genesis_app, ["journals", "create", "--type", "daily", "--content", "x"]
    )
    assert first.exit_code == 0, first.output
    second = runner.invoke(
        genesis_app, ["journals", "create", "--type", "daily", "--content", "y"]
    )
    assert second.exit_code == 1
    assert "already exists (ID:" in second.output
    assert "journals patch" in second.output


def test_journals_create_help_says_the_date_defaults_to_today():
    """The help text states the default."""
    result = runner.invoke(genesis_app, ["journals", "create", "--help"])
    assert result.exit_code == 0
    text = " ".join(result.output.replace("│", " ").split()).lower()
    assert "defaults to today" in text


# ---------------------------------------------------------------------------
# journals create / patch / overwrite: file-backed text flags
# ---------------------------------------------------------------------------


def test_journals_create_accepts_a_content_file(fake_create_journal, tmp_path):
    """``--content-file`` reaches the same code path as ``--content``."""
    src = tmp_path / "body.md"
    src.write_text("body from a file", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "journals", "create",
            "--type", "project", "--date", "2026-01-05",
            "--content-file", str(src),
        ],
    )
    assert result.exit_code == 0, result.output
    created = fake_create_journal["created"]
    assert len(created) == 1
    assert created[0].content == "body from a file"


def test_journals_create_rejects_both_content_sources(fake_create_journal, tmp_path):
    src = tmp_path / "body.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "journals", "create",
            "--type", "project", "--date", "2026-01-05",
            "--content", "inline", "--content-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "Exactly one of --content or --content-file" in result.output


def test_journals_patch_accepts_old_and_new_str_files(tmp_path):
    """``--old-str-file`` / ``--new-str-file`` resolve like the inline flags."""
    from my_extensions.genesis.models import EntryType, JournalEntryOut

    class _Client:
        def read_journal(self, uid):
            return JournalEntryOut(
                uid=uid,
                type=EntryType.PROJECT,
                date=date(2026, 1, 5),
                reference_date=date(2026, 1, 5),
                title=None,
                content="keep the old text",
                project_id=None,
            )

        def update_journal(self, uid, body):
            self.sent = body.content
            return None

    old = tmp_path / "old.txt"
    old.write_text("old", encoding="utf-8")
    new = tmp_path / "new.txt"
    new.write_text("new", encoding="utf-8")

    from my_extensions.genesis.commands import journals as journals_mod

    fake = _Client()
    with patch.object(
        journals_mod, "_resolve_client", lambda cwd=None, host=None: fake
    ):
        result = runner.invoke(
            genesis_app,
            [
                "journals", "patch", "j-1",
                "--old-str-file", str(old),
                "--new-str-file", str(new),
            ],
        )
    assert result.exit_code == 0, result.output
    assert fake.sent == "keep the new text"


def test_journals_overwrite_accepts_a_content_file(tmp_path):
    """``--content-file`` replaces the journal body wholesale."""
    from my_extensions.genesis.models import EntryType, JournalEntryOut

    class _Client:
        def update_journal(self, uid, body):
            self.sent = body.content
            return None

    src = tmp_path / "body.md"
    src.write_text("brand new body", encoding="utf-8")

    from my_extensions.genesis.commands import journals as journals_mod

    fake = _Client()
    with patch.object(
        journals_mod, "_resolve_client", lambda cwd=None, host=None: fake
    ):
        result = runner.invoke(
            genesis_app,
            ["journals", "overwrite", "j-1", "--content-file", str(src)],
        )
    assert result.exit_code == 0, result.output
    assert fake.sent == "brand new body"



# ---------------------------------------------------------------------------
# time-log start / stop / lodge / discard
# ---------------------------------------------------------------------------


def _make_time_log_entry(
    uid: str = "s-abc",
    *,
    status: str = "in-progress",
    mode: str = "countup",
    category: str = "other",
    task_id: str | None = None,
) -> "TaskOut":
    from my_extensions.genesis.models import TimeLogEntryOut

    return TimeLogEntryOut(
        uid=uid,
        label=f"Session {uid}",
        start=datetime(2026, 2, 11, 9, 0, tzinfo=timezone.utc),
        due=datetime(2026, 2, 11, 10, 0, tzinfo=timezone.utc) if mode == "countdown" else None,
        completed_at=datetime(2026, 2, 11, 9, 45, tzinfo=timezone.utc) if status == "completed" else None,
        status=status,
        mode=mode,
        task_id=task_id,
        category=category,
        description=None,
        created=None,
        modified=None,
    )


@pytest.fixture
def fake_time_log_mutations():
    """Patch the four mutating session methods and capture calls."""
    start_calls: list[dict] = []
    stop_calls: list[tuple[str, dict]] = []
    lodge_calls: list[dict] = []
    discard_calls: list[str] = []

    def _fake_start(self, **kwargs):
        start_calls.append(kwargs)
        return _make_time_log_entry(mode=kwargs.get("mode", "countup"))

    def _fake_stop(self, uid, **kwargs):
        stop_calls.append((uid, kwargs))
        return _make_time_log_entry(uid=uid, status="completed")

    def _fake_lodge(self, **kwargs):
        lodge_calls.append(kwargs)
        return _make_time_log_entry(status="completed")

    def _fake_discard(self, uid):
        discard_calls.append(uid)

    from my_extensions.genesis.api.client import GenesisClient

    with (
        patch.object(GenesisClient, "start_session", _fake_start),
        patch.object(GenesisClient, "stop_session", _fake_stop),
        patch.object(GenesisClient, "lodge_completed_session", _fake_lodge),
        patch.object(GenesisClient, "discard_session", _fake_discard),
    ):
        yield {
            "start": start_calls,
            "stop": stop_calls,
            "lodge": lodge_calls,
            "discard": discard_calls,
        }


def test_time_log_start_defaults_to_countup(fake_time_log_mutations):
    result = runner.invoke(genesis_app, ["time-log", "start", "--label", "Gym"])
    assert result.exit_code == 0, result.output
    sent = fake_time_log_mutations["start"][0]
    assert sent["label"] == "Gym"
    assert sent["mode"] == "countup"
    assert sent["duration_minutes"] is None
    assert sent["task_id"] is None
    assert "Started session s-abc (countup)" in result.output
    assert "# Time log s-abc: Session s-abc" in result.output


def test_time_log_start_countdown_requires_duration(fake_time_log_mutations):
    result = runner.invoke(
        genesis_app, ["time-log", "start", "--label", "x", "--mode", "countdown"]
    )
    assert result.exit_code != 0
    assert "--duration-minutes is required for countdown mode" in result.output
    assert fake_time_log_mutations["start"] == []


def test_time_log_start_countdown_passes_duration(fake_time_log_mutations):
    result = runner.invoke(
        genesis_app,
        [
            "time-log", "start", "--label", "Deep work",
            "--mode", "countdown", "--duration-minutes", "50",
            "--task-id", "t-abc", "--category", "work",
        ],
    )
    assert result.exit_code == 0, result.output
    sent = fake_time_log_mutations["start"][0]
    assert sent["mode"] == "countdown"
    assert sent["duration_minutes"] == 50
    assert sent["task_id"] == "t-abc"
    assert sent["category"] == "work"
    assert "Started session s-abc (countdown, 50m)" in result.output


def test_time_log_stop_bare(fake_time_log_mutations):
    result = runner.invoke(genesis_app, ["time-log", "stop", "s-abc"])
    assert result.exit_code == 0, result.output
    uid, kwargs = fake_time_log_mutations["stop"][0]
    assert uid == "s-abc"
    assert kwargs == {"completed_at": None, "category": None}
    assert "Stopped session s-abc" in result.output
    assert "**status:** completed" in result.output


def test_time_log_stop_naive_completed_at_is_converted(fake_time_log_mutations, monkeypatch):
    """Naive --completed-at is assumed local TZ and converted to UTC."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        result = runner.invoke(
            genesis_app,
            ["time-log", "stop", "s-abc", "--completed-at", "2026-02-11T14:40"],
        )
        assert result.exit_code == 0, result.output
        _, kwargs = fake_time_log_mutations["stop"][0]
        assert kwargs["completed_at"] == "2026-02-11T14:40:00Z"
    finally:
        reset_timezone_cache()


def test_time_log_stop_offset_aware_completed_at_normalized(fake_time_log_mutations):
    result = runner.invoke(
        genesis_app,
        ["time-log", "stop", "s-abc", "--completed-at", "2026-02-11T21:40+07:00"],
    )
    assert result.exit_code == 0, result.output
    _, kwargs = fake_time_log_mutations["stop"][0]
    assert kwargs["completed_at"] == "2026-02-11T14:40:00Z"


def test_time_log_stop_invalid_completed_at_errors_cleanly(fake_time_log_mutations):
    result = runner.invoke(
        genesis_app, ["time-log", "stop", "s-abc", "--completed-at", "not-a-date"]
    )
    assert result.exit_code != 0
    assert "Invalid datetime" in result.output
    assert fake_time_log_mutations["stop"] == []


def test_time_log_lodge_sends_wire_datetime(fake_time_log_mutations, monkeypatch):
    """--start date-only → start-of-day local TZ → UTC wire string."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        result = runner.invoke(
            genesis_app,
            [
                "time-log", "lodge",
                "--label", "Morning run",
                "--start", "2026-02-11T06:30",
                "--duration-minutes", "45",
                "--category", "workout",
            ],
        )
        assert result.exit_code == 0, result.output
        sent = fake_time_log_mutations["lodge"][0]
        assert sent["label"] == "Morning run"
        assert sent["start"] == "2026-02-11T06:30:00Z"
        assert sent["duration_minutes"] == 45
        assert sent["category"] == "workout"
        assert sent["task_id"] is None
        assert "Lodged session s-abc (45m)" in result.output
        assert "**status:** completed" in result.output
    finally:
        reset_timezone_cache()


def test_time_log_discard(fake_time_log_mutations):
    result = runner.invoke(genesis_app, ["time-log", "discard", "s-abc"])
    assert result.exit_code == 0, result.output
    assert fake_time_log_mutations["discard"] == ["s-abc"]
    assert "Discarded session s-abc." in result.output


def test_time_log_start_json_output(fake_time_log_mutations):
    result = runner.invoke(
        genesis_app, ["time-log", "start", "--label", "Gym", "--json"]
    )
    assert result.exit_code == 0, result.output
    # Output = confirmation line + blank line + indented JSON dump.
    lines = result.output.splitlines()
    payload = json.loads("\n".join(lines[2:]))
    assert payload["uid"] == "s-abc"
    assert payload["mode"] == "countup"


# ---------------------------------------------------------------------------
# contacts
# ---------------------------------------------------------------------------


def _make_contact(uid: str = "c-abc", **over) -> "ContactOut":
    from my_extensions.genesis.models import ContactOut

    base = dict(
        uid=uid, name=f"Contact {uid}", given_name=None, family_name=None,
        additional_names=[], name_prefix=None, name_suffix=None, nickname=None,
        organization=None, title=None, emails=[], phones=[], urls=[],
        addresses=[], note=None, birthday=None,
        created=None, modified=None,
    )
    base.update(over)
    return ContactOut(**base)


@pytest.fixture
def fake_contacts():
    """Patch the GenesisClient contact methods and record calls."""
    state = {
        "list": [],
        "read": [],
        "create": [],
        "update": [],
        "delete": [],
    }
    client = __import__(
        "my_extensions.genesis.api.client", fromlist=["GenesisClient"]
    ).GenesisClient

    def _list(self, **kwargs):
        from my_extensions.genesis.models import ContactListOut
        state["list"].append(kwargs)
        return ContactListOut(
            items=[_make_contact(
                "c-abc", name="Victor Prokhorenko",
                organization="Swordfish", phones=["+61 422 893 688"],
            )],
            total=1, offset=kwargs.get("offset", 0), limit=kwargs.get("limit", 30),
        )

    def _read(self, uid):
        state["read"].append(uid)
        return _make_contact(uid, name="Victor Prokhorenko",
                             organization="Swordfish", phones=["+61 422 893 688"],
                             birthday=date(1990, 5, 20), note="a note")

    def _create(self, body):
        state["create"].append(body)
        return _make_contact("c-new", name=body.name, organization=body.organization,
                             phones=list(body.phones), emails=list(body.emails))

    def _update(self, uid, body):
        state["update"].append((uid, body))
        return _make_contact(uid, name=body.name or "Victor Prokhorenko")

    def _delete(self, uid):
        state["delete"].append(uid)
        return True

    with (
        patch.object(client, "list_contacts", _list),
        patch.object(client, "read_contact", _read),
        patch.object(client, "create_contact", _create),
        patch.object(client, "update_contact", _update),
        patch.object(client, "delete_contact", _delete),
    ):
        yield state


def test_contacts_list_passes_search_and_renders(fake_contacts):
    result = runner.invoke(genesis_app, ["contacts", "list", "--search-query", "victor"])
    assert result.exit_code == 0, result.output
    assert fake_contacts["list"][0]["search_query"] == "victor"
    assert "[Contact ID: c-abc]" in result.output
    assert "Victor Prokhorenko" in result.output
    assert "Swordfish" in result.output


def test_contacts_list_empty(fake_contacts):
    client = __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"]).GenesisClient
    from my_extensions.genesis.models import ContactListOut
    with patch.object(client, "list_contacts", lambda self, **k: ContactListOut(items=[], total=0, offset=0, limit=30)):
        result = runner.invoke(genesis_app, ["contacts", "list"])
    assert result.exit_code == 0, result.output
    assert "No contacts found." in result.output


def test_contacts_read_renders_sections(fake_contacts):
    result = runner.invoke(genesis_app, ["contacts", "read", "c-abc"])
    assert result.exit_code == 0, result.output
    assert fake_contacts["read"] == ["c-abc"]
    assert "Swordfish" in result.output
    assert "1990-05-20" in result.output
    assert "+61 422 893 688" in result.output
    assert "a note" in result.output


def test_contacts_read_not_found(fake_contacts):
    client = __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"]).GenesisClient
    with patch.object(client, "read_contact", lambda self, uid: None):
        result = runner.invoke(genesis_app, ["contacts", "read", "c-nope"])
    assert result.exit_code != 0
    assert "not found" in result.output


def test_contacts_create_collects_repeatable_flags(fake_contacts):
    result = runner.invoke(genesis_app, [
        "contacts", "create",
        "--name", "Victor Prokhorenko",
        "--organization", "Swordfish",
        "--phone", "+61 422 893 688",
        "--email", "victor@example.com",
        "--birthday", "1990-05-20",
    ])
    assert result.exit_code == 0, result.output
    body = fake_contacts["create"][0]
    assert body.name == "Victor Prokhorenko"
    assert body.phones == ["+61 422 893 688"]
    assert body.emails == ["victor@example.com"]
    assert body.birthday == date(1990, 5, 20)
    assert "Created contact [c-new]" in result.output


def test_contacts_create_invalid_birthday_errors(fake_contacts):
    result = runner.invoke(genesis_app, ["contacts", "create", "--name", "X", "--birthday", "not-a-date"])
    assert result.exit_code != 0
    assert "Invalid birthday" in result.output


def test_contacts_update_replaces_phone_list(fake_contacts):
    result = runner.invoke(genesis_app, [
        "contacts", "update", "c-abc",
        "--phone", "+61 111", "--phone", "+61 222", "--note", "hi",
    ])
    assert result.exit_code == 0, result.output
    uid, body = fake_contacts["update"][0]
    assert uid == "c-abc"
    assert body.phones == ["+61 111", "+61 222"]
    assert body.note == "hi"


def test_contacts_update_clear_phones(fake_contacts):
    result = runner.invoke(genesis_app, ["contacts", "update", "c-abc", "--clear-phones"])
    assert result.exit_code == 0, result.output
    _, body = fake_contacts["update"][0]
    assert body.phones == []


def test_contacts_delete(fake_contacts):
    result = runner.invoke(genesis_app, ["contacts", "delete", "c-abc"])
    assert result.exit_code == 0, result.output
    assert fake_contacts["delete"] == ["c-abc"]
    assert "Deleted contact c-abc." in result.output


# ---------------------------------------------------------------------------
# file-backed text flags: --description / --note / --reason
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_task_create():
    """Patch ``GenesisClient.create_task`` and capture every call."""
    calls: list[TaskCreateIn] = []

    def _fake(self, body: TaskCreateIn) -> TaskOut:
        calls.append(body)
        return _make_task(uid="t-new")

    client = __import__(
        "my_extensions.genesis.api.client", fromlist=["GenesisClient"]
    ).GenesisClient

    with patch.object(client, "create_task", _fake):
        yield calls


@pytest.fixture
def fake_projects():
    """Patch the project create/update methods and capture every call."""
    from my_extensions.genesis.models import ProjectOut

    state = {"create": [], "update": []}

    def _create(self, body):
        state["create"].append(body)
        return ProjectOut(uid="p-new", name=body.name, description=body.description)

    def _update(self, uid, body):
        state["update"].append((uid, body))
        return ProjectOut(uid=uid, name=body.name or "P", description=body.description)

    client = __import__(
        "my_extensions.genesis.api.client", fromlist=["GenesisClient"]
    ).GenesisClient

    with (
        patch.object(client, "create_project", _create),
        patch.object(client, "update_project", _update),
    ):
        yield state


def test_tasks_create_accepts_a_description_file(fake_task_create, tmp_path):
    """``--description-file`` reaches the same code path as ``--description``."""
    src = tmp_path / "description.md"
    src.write_text("body with `backticks` and $(whoami)", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        ["tasks", "create", "--title", "T", "--description-file", str(src)],
    )
    assert result.exit_code == 0, result.output
    assert fake_task_create[0].description == "body with `backticks` and $(whoami)"


def test_tasks_create_reads_a_description_file_from_stdin(fake_task_create):
    result = runner.invoke(
        genesis_app,
        ["tasks", "create", "--title", "T", "--description-file", "-"],
        input="piped description\n",
    )
    assert result.exit_code == 0, result.output
    assert fake_task_create[0].description == "piped description\n"


def test_tasks_create_rejects_both_description_sources(fake_task_create, tmp_path):
    src = tmp_path / "description.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "create", "--title", "T",
            "--description", "inline", "--description-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "Exactly one of --description or --description-file" in result.output
    assert fake_task_create == []


def test_tasks_create_reports_a_missing_description_file(fake_task_create, tmp_path):
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "create", "--title", "T",
            "--description-file", str(tmp_path / "nope.md"),
        ],
    )
    assert result.exit_code == 1
    assert "--description-file" in result.output
    assert fake_task_create == []


def test_tasks_create_rejects_a_description_file_with_batch(fake_task_create, tmp_path):
    """A description must not be silently dropped in batch mode."""
    src = tmp_path / "description.md"
    src.write_text("from a file", encoding="utf-8")
    batch = tmp_path / "batch.json"
    batch.write_text(json.dumps([{"title": "T"}]), encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "create",
            "--batch", str(batch),
            "--description-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "--batch" in result.output
    assert fake_task_create == []


def test_tasks_create_batch_reports_a_missing_description_file(fake_task_create, tmp_path):
    """The file is resolved before the batch branch, so a missing file
    fails loudly even when --batch is given."""
    batch = tmp_path / "batch.json"
    batch.write_text(json.dumps([{"title": "T"}]), encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "create",
            "--batch", str(batch),
            "--description-file", str(tmp_path / "nope.md"),
        ],
    )
    assert result.exit_code == 1
    assert "--description-file" in result.output
    assert fake_task_create == []


def test_tasks_update_accepts_a_description_file(fake_update_task, tmp_path):
    src = tmp_path / "description.md"
    src.write_text("updated body", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "t-abc", "--description-file", str(src)],
    )
    assert result.exit_code == 0, result.output
    _, body = fake_update_task[0]
    assert body.description == "updated body"


def test_tasks_update_rejects_both_description_sources(fake_update_task, tmp_path):
    src = tmp_path / "description.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "update", "t-abc",
            "--description", "inline", "--description-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "Exactly one of --description or --description-file" in result.output
    assert fake_update_task == []


def test_tasks_update_rejects_a_description_file_with_batch(fake_update_task, tmp_path):
    src = tmp_path / "description.md"
    src.write_text("from a file", encoding="utf-8")
    batch = tmp_path / "batch.json"
    batch.write_text(json.dumps([{"uid": "t-abc"}]), encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "update", "t-abc",
            "--batch", str(batch),
            "--description-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "--batch" in result.output
    assert fake_update_task == []


# ---------------------------------------------------------------------------
# tasks update: append description
# ---------------------------------------------------------------------------


def test_tasks_update_appends_to_existing_description(
    fake_task_reads, fake_update_task
):
    """Append mode preserves the old body and adds one separating newline."""
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "t-abc", "--append-description", "new note"],
    )
    assert result.exit_code == 0, result.output
    assert fake_task_reads["calls"] == ["t-abc"]
    _, body = fake_update_task[0]
    assert body.description == "old body\nnew note"


def test_tasks_update_append_file_is_read_verbatim(
    fake_task_reads, fake_update_task, tmp_path
):
    """The append file keeps its trailing newline."""
    src = tmp_path / "append.md"
    src.write_bytes(b"new note\n")
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "t-abc", "--append-description-file", str(src)],
    )
    assert result.exit_code == 0, result.output
    _, body = fake_update_task[0]
    assert body.description == "old body\nnew note\n"


def test_tasks_update_append_file_reads_stdin(
    fake_task_reads, fake_update_task
):
    """``-`` reads the append text from stdin."""
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "t-abc", "--append-description-file", "-"],
        input="piped note\n",
    )
    assert result.exit_code == 0, result.output
    _, body = fake_update_task[0]
    assert body.description == "old body\npiped note\n"


@pytest.mark.parametrize("uid", ["t-empty", "t-blank"])
def test_tasks_update_append_to_empty_description_has_no_leading_newline(
    uid, fake_task_reads, fake_update_task
):
    """An absent or empty description becomes the append payload as-is."""
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", uid, "--append-description", "new note"],
    )
    assert result.exit_code == 0, result.output
    _, body = fake_update_task[0]
    assert body.description == "new note"


def test_tasks_update_append_preserves_existing_trailing_newline(
    fake_task_reads, fake_update_task
):
    """The requested separator is added even if the old body ends in one."""
    fake_task_reads["descriptions"]["t-abc"] = "old body\n"
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "t-abc", "--append-description", "new note"],
    )
    assert result.exit_code == 0, result.output
    _, body = fake_update_task[0]
    assert body.description == "old body\n\nnew note"


def test_tasks_update_append_combines_with_other_fields(
    fake_task_reads, fake_update_task
):
    """Description and metadata changes travel in the same PATCH body."""
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "update", "t-abc",
            "--append-description", "new note",
            "--status", "in-progress",
        ],
    )
    assert result.exit_code == 0, result.output
    _, body = fake_update_task[0]
    assert body.description == "old body\nnew note"
    assert body.status == Status.IN_PROGRESS


@pytest.mark.parametrize(
    "replace_flag", ["--description", "--description-file"]
)
@pytest.mark.parametrize(
    "append_flag", ["--append-description", "--append-description-file"]
)
def test_tasks_update_rejects_replace_and_append_modes(
    replace_flag,
    append_flag,
    fake_task_reads,
    fake_update_task,
    tmp_path,
):
    """Every replace/append flag combination is a hard conflict."""
    replace_file = tmp_path / "replace.md"
    replace_file.write_text("replace body", encoding="utf-8")
    append_file = tmp_path / "append.md"
    append_file.write_text("append body", encoding="utf-8")

    args = ["tasks", "update", "t-abc", replace_flag]
    args.append(str(replace_file) if replace_flag.endswith("-file") else "replace body")
    args.append(append_flag)
    args.append(str(append_file) if append_flag.endswith("-file") else "append body")

    result = runner.invoke(genesis_app, args)
    assert result.exit_code == 1
    assert "not both" in result.output
    assert fake_task_reads["calls"] == []
    assert fake_update_task == []


def test_tasks_update_rejects_empty_replace_and_append_values(
    fake_task_reads, fake_update_task
):
    """Mode detection uses option presence, not truthiness."""
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "update", "t-abc",
            "--description", "",
            "--append-description", "",
        ],
    )
    assert result.exit_code == 1
    assert "not both" in result.output
    assert fake_task_reads["calls"] == []
    assert fake_update_task == []


def test_tasks_update_rejects_replace_append_conflict_before_reading_files(
    fake_task_reads, fake_update_task, tmp_path
):
    """The mode conflict wins before an unreadable replace file is opened."""
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "update", "t-abc",
            "--description-file", str(tmp_path / "missing.md"),
            "--append-description", "new note",
        ],
    )
    assert result.exit_code == 1
    assert "not both" in result.output
    assert "Failed to read" not in result.output
    assert fake_task_reads["calls"] == []
    assert fake_update_task == []


def test_tasks_update_rejects_both_append_sources(
    fake_task_reads, fake_update_task, tmp_path
):
    """The append inline/file pair is mutually exclusive."""
    src = tmp_path / "append.md"
    src.write_text("append body", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "update", "t-abc",
            "--append-description", "inline body",
            "--append-description-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "Exactly one of --append-description or --append-description-file" in result.output
    assert fake_task_reads["calls"] == []
    assert fake_update_task == []


def test_tasks_update_reports_a_missing_append_file(
    fake_task_reads, fake_update_task, tmp_path
):
    """A missing append file fails loudly without reading or writing."""
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "update", "t-abc",
            "--append-description-file", str(tmp_path / "missing.md"),
        ],
    )
    assert result.exit_code == 1
    assert "--append-description-file" in result.output
    assert fake_task_reads["calls"] == []
    assert fake_update_task == []


def test_tasks_update_batch_appends_description(
    fake_task_reads, fake_batch_update_tasks
):
    """A batch item may carry inline append text."""
    payload = json.dumps(
        [{"uid": "t-abc", "append_description": "batch note"}]
    )
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "--batch", "-"],
        input=payload,
    )
    assert result.exit_code == 0, result.output
    assert fake_task_reads["calls"] == ["t-abc"]
    assert len(fake_batch_update_tasks) == 1
    item = fake_batch_update_tasks[0][0]
    assert item.uid == "t-abc"
    assert item.description == "old body\nbatch note"


def test_tasks_update_batch_appends_empty_description(
    fake_task_reads, fake_batch_update_tasks
):
    """An explicitly empty batch append value is still an append."""
    payload = json.dumps(
        [{"uid": "t-abc", "append_description": ""}]
    )
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "--batch", "-"],
        input=payload,
    )
    assert result.exit_code == 0, result.output
    assert fake_batch_update_tasks[0][0].description == "old body\n"


def test_tasks_update_batch_appends_description_file(
    fake_task_reads, fake_batch_update_tasks, tmp_path
):
    """A batch item may carry a file-backed append value."""
    src = tmp_path / "append.md"
    src.write_text("batch note\n", encoding="utf-8")
    payload = json.dumps(
        [{"uid": "t-abc", "append_description_file": str(src)}]
    )
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "--batch", "-"],
        input=payload,
    )
    assert result.exit_code == 0, result.output
    assert fake_batch_update_tasks[0][0].description == "old body\nbatch note\n"


def test_tasks_update_batch_append_file_can_read_stdin(
    fake_task_reads, fake_batch_update_tasks, tmp_path
):
    """A file-backed batch may use stdin when the batch itself is a file."""
    batch = tmp_path / "batch.json"
    batch.write_text(
        json.dumps([{"uid": "t-abc", "append_description_file": "-"}]),
        encoding="utf-8",
    )
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "--batch", str(batch)],
        input="batch stdin note\n",
    )
    assert result.exit_code == 0, result.output
    assert fake_batch_update_tasks[0][0].description == "old body\nbatch stdin note\n"


def test_tasks_update_batch_validates_all_items_before_writing(
    fake_task_reads, fake_batch_update_tasks
):
    """A conflict in a later item prevents all earlier item updates."""
    payload = json.dumps(
        [
            {"uid": "t-first", "append_description": "first note"},
            {
                "uid": "t-second",
                "description": "replace body",
                "append_description": "second note",
            },
        ]
    )
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "--batch", "-"],
        input=payload,
    )
    assert result.exit_code == 1
    assert "not both" in result.output
    assert fake_task_reads["calls"] == []
    assert fake_batch_update_tasks == []


def test_tasks_update_batch_rejects_both_append_sources(
    fake_task_reads, fake_batch_update_tasks, tmp_path
):
    """A batch item's inline/file append pair is mutually exclusive."""
    src = tmp_path / "append.md"
    src.write_text("append body", encoding="utf-8")
    payload = json.dumps(
        [
            {
                "uid": "t-abc",
                "append_description": "inline body",
                "append_description_file": str(src),
            }
        ]
    )
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "--batch", "-"],
        input=payload,
    )
    assert result.exit_code == 1
    assert "append_description or append_description_file" in result.output
    assert fake_task_reads["calls"] == []
    assert fake_batch_update_tasks == []


def test_tasks_update_batch_rejects_stdin_collision(
    fake_task_reads, fake_batch_update_tasks
):
    """The batch JSON and an append file cannot both consume stdin."""
    payload = json.dumps(
        [{"uid": "t-abc", "append_description_file": "-"}]
    )
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "--batch", "-"],
        input=payload,
    )
    assert result.exit_code == 1
    assert "append_description_file" in result.output
    assert "also reads from stdin" in result.output
    assert fake_task_reads["calls"] == []
    assert fake_batch_update_tasks == []


def test_tasks_update_rejects_top_level_append_with_batch(
    fake_task_reads, fake_update_task, tmp_path
):
    """Top-level append flags are single-item modes, like replace flags."""
    batch = tmp_path / "batch.json"
    batch.write_text("[]", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "update",
            "--append-description", "new note",
            "--batch", str(batch),
        ],
    )
    assert result.exit_code == 1
    assert "--batch" in result.output
    assert fake_task_reads["calls"] == []
    assert fake_update_task == []


def test_tasks_update_batch_missing_task_uses_item_error_convention(
    fake_task_reads, fake_batch_update_tasks
):
    """A missing batch task uses the batch item error convention."""
    payload = json.dumps(
        [{"uid": "t-missing", "append_description": "new note"}]
    )
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "--batch", "-"],
        input=payload,
    )
    assert result.exit_code == 1
    assert "Failed at item t-missing: Task t-missing not found." in result.output
    assert fake_task_reads["calls"] == ["t-missing"]
    assert fake_batch_update_tasks == []


def test_tasks_update_append_to_missing_task_does_not_patch(
    fake_task_reads, fake_update_task
):
    """A missing task gets the existing friendly error and no PATCH."""
    result = runner.invoke(
        genesis_app,
        ["tasks", "update", "t-missing", "--append-description", "new note"],
    )
    assert result.exit_code == 1
    assert "Task t-missing not found." in result.output
    assert fake_task_reads["calls"] == ["t-missing"]
    assert fake_update_task == []


def test_tasks_update_help_documents_append_modes():
    """Help exposes both flags and their stdin/conflict semantics."""
    result = runner.invoke(genesis_app, ["tasks", "update", "--help"])
    assert result.exit_code == 0
    assert "--append-description" in result.output
    assert "--append-description-file" in result.output
    assert "stdin" in result.output
    assert "Conflicts with" in result.output


def test_projects_create_accepts_a_description_file(fake_projects, tmp_path):
    src = tmp_path / "description.md"
    src.write_text("project body", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        ["projects", "create", "--name", "P", "--description-file", str(src)],
    )
    assert result.exit_code == 0, result.output
    assert fake_projects["create"][0].description == "project body"


def test_projects_create_rejects_both_description_sources(fake_projects, tmp_path):
    src = tmp_path / "description.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "projects", "create", "--name", "P",
            "--description", "inline", "--description-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "Exactly one of --description or --description-file" in result.output
    assert fake_projects["create"] == []


def test_projects_update_accepts_a_description_file(fake_projects, tmp_path):
    src = tmp_path / "description.md"
    src.write_text("project body", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        ["projects", "update", "p-abc", "--description-file", str(src)],
    )
    assert result.exit_code == 0, result.output
    uid, body = fake_projects["update"][0]
    assert uid == "p-abc"
    assert body.description == "project body"


def test_projects_update_rejects_both_description_sources(fake_projects, tmp_path):
    src = tmp_path / "description.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "projects", "update", "p-abc",
            "--description", "inline", "--description-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "Exactly one of --description or --description-file" in result.output
    assert fake_projects["update"] == []


def test_contacts_create_accepts_a_note_file(fake_contacts, tmp_path):
    src = tmp_path / "note.md"
    src.write_text("contact note", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        ["contacts", "create", "--name", "X", "--note-file", str(src)],
    )
    assert result.exit_code == 0, result.output
    assert fake_contacts["create"][0].note == "contact note"


def test_contacts_create_rejects_both_note_sources(fake_contacts, tmp_path):
    src = tmp_path / "note.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "contacts", "create", "--name", "X",
            "--note", "inline", "--note-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "Exactly one of --note or --note-file" in result.output
    assert fake_contacts["create"] == []


def test_contacts_update_accepts_a_note_file(fake_contacts, tmp_path):
    src = tmp_path / "note.md"
    src.write_text("contact note", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        ["contacts", "update", "c-abc", "--note-file", str(src)],
    )
    assert result.exit_code == 0, result.output
    _, body = fake_contacts["update"][0]
    assert body.note == "contact note"


def test_contacts_update_rejects_both_note_sources(fake_contacts, tmp_path):
    src = tmp_path / "note.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "contacts", "update", "c-abc",
            "--note", "inline", "--note-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "Exactly one of --note or --note-file" in result.output
    assert fake_contacts["update"] == []


def test_time_log_start_accepts_a_description_file(fake_time_log_mutations, tmp_path):
    src = tmp_path / "description.md"
    src.write_text("session body", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        ["time-log", "start", "--label", "Gym", "--description-file", str(src)],
    )
    assert result.exit_code == 0, result.output
    assert fake_time_log_mutations["start"][0]["description"] == "session body"


def test_time_log_start_rejects_both_description_sources(fake_time_log_mutations, tmp_path):
    src = tmp_path / "description.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "time-log", "start", "--label", "Gym",
            "--description", "inline", "--description-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "Exactly one of --description or --description-file" in result.output
    assert fake_time_log_mutations["start"] == []


def test_time_log_lodge_accepts_a_description_file(fake_time_log_mutations, tmp_path):
    src = tmp_path / "description.md"
    src.write_text("session body", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "time-log", "lodge", "--label", "Gym",
            "--start", "2026-01-05T09:00",
            "--duration-minutes", "30",
            "--description-file", str(src),
        ],
    )
    assert result.exit_code == 0, result.output
    assert fake_time_log_mutations["lodge"][0]["description"] == "session body"


def test_time_log_lodge_rejects_both_description_sources(fake_time_log_mutations, tmp_path):
    src = tmp_path / "description.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "time-log", "lodge", "--label", "Gym",
            "--start", "2026-01-05T09:00",
            "--duration-minutes", "30",
            "--description", "inline", "--description-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "Exactly one of --description or --description-file" in result.output
    assert fake_time_log_mutations["lodge"] == []


# ---------------------------------------------------------------------------
# Task-linked journals: the task type, the --task-id link, the filter
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_task_journals():
    """Patch ``GenesisClient.list_journals`` / ``create_journal`` /
    ``read_journal`` / ``update_journal`` for the task-journal tests.

    The list stub echoes back the entries linked to the requested task,
    so the CLI's linked-journals section has something to render.
    """
    from my_extensions.genesis.models import (
        EntryType,
        JournalEntryCreateIn,
        JournalEntryOut,
        JournalListOut,
    )

    list_calls: list[dict] = []
    created: list[JournalEntryCreateIn] = []
    updates: list[tuple[str, object]] = []
    read_calls: list[str] = []

    def _read_task(self, uid: str) -> TaskOut:
        return TaskOut(
            uid=uid,
            title="Ship the thing",
            status=Status.IN_PROGRESS,
            description="First line.",
            priority=2,
            project_id="p-1",
        )

    def _linked(uid: str, title: str) -> JournalEntryOut:
        return JournalEntryOut(
            uid=uid,
            type=EntryType.TASK,
            date=date(2026, 11, 10),
            title=title,
            content="Worked on the thing.",
            task_id="t-abc",
        )

    def _list(self, **kwargs) -> JournalListOut:
        list_calls.append(kwargs)
        task_id = kwargs.get("task_id")
        if task_id:
            items = [_linked("j-abc", "Shipped the CLI patch")]
            return JournalListOut(
                items=items, total=len(items), offset=0, limit=kwargs.get("limit") or 30
            )
        return JournalListOut(items=[], total=0, offset=0, limit=kwargs.get("limit") or 30)

    def _create(self, body: JournalEntryCreateIn) -> JournalEntryOut:
        created.append(body)
        return JournalEntryOut(
            uid="j-new",
            type=body.type,
            date=body.date,
            title=body.title,
            content=body.content,
            task_id=body.task_id,
        )

    def _read(self, uid: str) -> JournalEntryOut | None:
        read_calls.append(uid)
        return _linked(uid, "Shipped the CLI patch")

    def _update(self, uid: str, body) -> JournalEntryOut:
        updates.append((uid, body))
        return _linked(uid, "Shipped the CLI patch")

    def _events(self, uid: str, **kwargs):
        from my_extensions.genesis.models import ActivityEventListOut

        return ActivityEventListOut(
            items=[], total=0, offset=0, limit=kwargs.get("limit") or 30
        )

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"]).GenesisClient,
        "list_journals",
        _list,
    ), patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"]).GenesisClient,
        "read_task",
        _read_task,
    ), patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"]).GenesisClient,
        "list_task_events",
        _events,
    ), patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"]).GenesisClient,
        "create_journal",
        _create,
    ), patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"]).GenesisClient,
        "read_journal",
        _read,
    ), patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"]).GenesisClient,
        "update_journal",
        _update,
    ):
        yield {
            "list_calls": list_calls,
            "created": created,
            "updates": updates,
            "read_calls": read_calls,
        }


def test_journals_list_forwards_the_task_id_filter(fake_task_journals):
    """``--task-id`` is a server-side filter — the CLI forwards it."""
    result = runner.invoke(genesis_app, ["journals", "list", "--task-id", "t-abc"])
    assert result.exit_code == 0, result.output
    assert fake_task_journals["list_calls"][0]["task_id"] == "t-abc"


def test_journals_list_shows_the_task_id_in_the_footer(fake_task_journals):
    """The footer tells the agent which filter produced the page."""
    result = runner.invoke(genesis_app, ["journals", "list", "--task-id", "t-abc"])
    assert result.exit_code == 0, result.output
    assert "task_id=t-abc" in result.output


def test_journals_list_marks_a_linked_entry(fake_task_journals):
    """A task journal in a list carries its task marker."""
    result = runner.invoke(genesis_app, ["journals", "list", "--task-id", "t-abc"])
    assert result.exit_code == 0, result.output
    assert "[Journal ID: j-abc]" in result.output
    assert "[task: t-abc]" in result.output


def test_journals_create_task_type_sends_the_link(fake_task_journals):
    """``--type task --task-id <uid>`` creates a linked entry."""
    result = runner.invoke(
        genesis_app,
        [
            "journals", "create",
            "--type", "task",
            "--task-id", "t-abc",
            "--date", "2026-11-10",
            "--content", "Worked on the thing.",
        ],
    )
    assert result.exit_code == 0, result.output
    created = fake_task_journals["created"]
    assert len(created) == 1
    assert created[0].type.value == "task"
    assert created[0].task_id == "t-abc"


def test_journals_create_task_type_has_no_duplicate_precheck(fake_task_journals):
    """A task journal is not periodic: several may hang off one task."""
    result = runner.invoke(
        genesis_app,
        [
            "journals", "create",
            "--type", "task",
            "--task-id", "t-abc",
            "--date", "2026-11-10",
            "--content", "Worked on the thing.",
        ],
    )
    assert result.exit_code == 0, result.output
    # No anchor lookup was made for the duplicate precheck.
    assert fake_task_journals["list_calls"] == []


def test_journals_create_rejects_task_id_on_a_non_task_type(fake_task_journals):
    """The task link lives on a task-type journal — the CLI says so
    instead of letting the server answer with a 422."""
    result = runner.invoke(
        genesis_app,
        [
            "journals", "create",
            "--type", "daily",
            "--task-id", "t-abc",
            "--date", "2026-11-10",
            "--content", "x",
        ],
    )
    assert result.exit_code == 1
    assert "--task-id requires --type task" in result.output
    assert "got 'daily'" in result.output
    assert fake_task_journals["created"] == []


def test_journals_create_batch_carries_the_task_id(fake_task_journals):
    """A batch spec may carry ``task_id`` with ``type: "task"``."""
    payload = json.dumps([
        {
            "type": "task",
            "date": "2026-11-10",
            "content": "Worked on the thing.",
            "title": "SE t-abc: plan round 1 - 2026-11-10",
            "task_id": "t-abc",
        },
    ])
    result = runner.invoke(
        genesis_app, ["journals", "create", "--batch", "-"], input=payload
    )
    assert result.exit_code == 0, result.output
    created = fake_task_journals["created"]
    assert len(created) == 1
    assert created[0].task_id == "t-abc"
    assert created[0].type.value == "task"


def test_journals_create_batch_rejects_task_id_on_a_non_task_type(fake_task_journals):
    """The batch path carries the same rule, reported per item."""
    payload = json.dumps([
        {
            "type": "daily",
            "date": "2026-11-10",
            "content": "x",
            "task_id": "t-abc",
        },
    ])
    result = runner.invoke(
        genesis_app, ["journals", "create", "--batch", "-"], input=payload
    )
    assert result.exit_code == 1
    assert "Batch entry 0" in result.output
    assert "task_id requires type 'task'" in result.output
    assert fake_task_journals["created"] == []


def test_journals_read_omits_the_task_trailer(fake_task_journals):
    """A linked entry does not re-print its task on the read path.

    The output after the identity header is byte-perfect with the stored
    content, so no ``**task:**`` trailer is appended; the link lives in
    ``--json`` and in ``journals list``'s ``[task: <uid>]`` suffix.
    """
    result = runner.invoke(genesis_app, ["journals", "read", "j-abc"])
    assert result.exit_code == 0, result.output
    assert "**task:**" not in result.output
    lines = result.output.splitlines()
    # header, content — nothing else (no injected blank line, no trailer).
    assert lines[0] == "# Journal j-abc (task, 2026-11-10): Shipped the CLI patch"
    assert lines[1] == "Worked on the thing."
    assert len(lines) == 2


def test_journals_read_json_carries_the_task_link(fake_task_journals):
    """The ``--json`` path still exposes ``task_id``."""
    result = runner.invoke(genesis_app, ["journals", "read", "j-abc", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["task_id"] == "t-abc"


def test_journals_update_meta_sets_the_task_id_on_a_task_entry(fake_task_journals):
    """Re-pointing the link is allowed on a task-type entry."""
    result = runner.invoke(
        genesis_app, ["journals", "update-meta", "j-abc", "--task-id", "t-new"]
    )
    assert result.exit_code == 0, result.output
    uid, body = fake_task_journals["updates"][0]
    assert uid == "j-abc"
    assert body.task_id == "t-new"
    assert "task_id" in body.model_fields_set


def test_journals_update_meta_clears_the_task_id_on_a_task_entry(fake_task_journals):
    """Clearing the link sends an explicit null on ``task_id``."""
    result = runner.invoke(
        genesis_app, ["journals", "update-meta", "j-abc", "--clear-task-id"]
    )
    assert result.exit_code == 0, result.output
    _uid, body = fake_task_journals["updates"][0]
    assert "task_id" in body.model_fields_set
    assert body.task_id is None


def test_journals_update_meta_rejects_task_id_and_clear_together(fake_task_journals):
    """The two ways of changing the link are mutually exclusive."""
    result = runner.invoke(
        genesis_app,
        ["journals", "update-meta", "j-abc", "--task-id", "t-new", "--clear-task-id"],
    )
    assert result.exit_code == 1
    assert "Pass either --task-id or --clear-task-id, not both." in result.output
    assert fake_task_journals["updates"] == []


def test_journals_update_meta_rejects_a_task_id_on_a_non_task_entry(
    fake_task_journals,
):
    """Only a task-type entry carries a task link — the CLI checks the
    entry's type before sending."""
    from my_extensions.genesis.models import EntryType, JournalEntryOut

    def _read(self, uid: str) -> JournalEntryOut:
        return JournalEntryOut(
            uid=uid,
            type=EntryType.DAILY,
            date=date(2026, 11, 10),
            content="A daily entry.",
        )

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"]).GenesisClient,
        "read_journal",
        _read,
    ):
        result = runner.invoke(
            genesis_app, ["journals", "update-meta", "j-abc", "--task-id", "t-new"]
        )
    assert result.exit_code == 1
    assert "is a 'daily' entry" in result.output
    assert "apply only to task-type journals" in result.output
    assert fake_task_journals["updates"] == []


def test_journals_update_meta_rejects_clear_task_id_on_a_non_task_entry(
    fake_task_journals,
):
    """The clear flag is guarded by the same rule."""
    from my_extensions.genesis.models import EntryType, JournalEntryOut

    def _read(self, uid: str) -> JournalEntryOut:
        return JournalEntryOut(
            uid=uid,
            type=EntryType.PROJECT,
            date=date(2026, 11, 10),
            content="A project entry.",
        )

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"]).GenesisClient,
        "read_journal",
        _read,
    ):
        result = runner.invoke(
            genesis_app, ["journals", "update-meta", "j-abc", "--clear-task-id"]
        )
    assert result.exit_code == 1
    assert "is a 'project' entry" in result.output
    assert fake_task_journals["updates"] == []


def test_journals_update_meta_title_only_makes_one_call(fake_task_journals):
    """A plain metadata update keeps its one-call shape — the type check
    (and its extra GET) only happens for a task flag."""
    result = runner.invoke(
        genesis_app, ["journals", "update-meta", "j-abc", "--title", "New title"]
    )
    assert result.exit_code == 0, result.output
    assert fake_task_journals["read_calls"] == []
    assert len(fake_task_journals["updates"]) == 1


def test_tasks_read_shows_the_linked_journals_section(fake_task_journals):
    """The task block gains a linked-journals section."""
    result = runner.invoke(genesis_app, ["tasks", "read", "t-abc"])
    assert result.exit_code == 0, result.output
    assert "## Linked journals" in result.output
    assert "[Journal ID: j-abc]" in result.output
    assert "Shipped the CLI patch" in result.output


def test_tasks_read_filters_the_journals_by_task(fake_task_journals):
    """The section is a client-side ``?task_id=`` fetch."""
    result = runner.invoke(genesis_app, ["tasks", "read", "t-abc"])
    assert result.exit_code == 0, result.output
    assert fake_task_journals["list_calls"][0]["task_id"] == "t-abc"


def test_tasks_read_json_carries_the_journals_key(fake_task_journals):
    """``--json`` gains one extra key: the linked journal objects."""
    result = runner.invoke(genesis_app, ["tasks", "read", "t-abc", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert "journals" in data
    assert len(data["journals"]) == 1
    assert data["journals"][0]["uid"] == "j-abc"
    # Every pre-existing key keeps its meaning.
    assert data["uid"] == "t-abc"
    assert data["title"] == "Ship the thing"


def test_tasks_read_description_makes_no_journals_call(fake_read_task):
    """The machine read stays byte-exact and does no extra round trip."""
    result = runner.invoke(genesis_app, ["tasks", "read", "t-abc", "--description"])
    assert result.exit_code == 0, result.output
    assert result.output == fake_read_task["description"]
    assert fake_read_task["list_calls"] == []


def test_tasks_read_survives_a_failed_journals_fetch(fake_read_task):
    """The journals are an enrichment — the task is still printed."""
    from my_extensions.genesis.api.client import GenesisAPIError

    def _boom(self, **kwargs):
        raise GenesisAPIError(503, {"detail": "connection refused"}, "connection refused")

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"]).GenesisClient,
        "list_journals",
        _boom,
    ):
        result = runner.invoke(genesis_app, ["tasks", "read", "t-abc"])
    assert result.exit_code == 0, result.output
    assert "# Task t-abc: Ship the thing" in result.output
    assert "_Linked journals unavailable: HTTP 503: connection refused_" in result.output


# ---------------------------------------------------------------------------
# Recurrence support on task commands
# ---------------------------------------------------------------------------


def _recurrence_block(series_uid: str = "r-abc"):
    from my_extensions.genesis.models import TaskRecurrenceOut

    return TaskRecurrenceOut(
        series_uid=series_uid,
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


def test_tasks_create_recurrence_flags_reach_the_wire():
    from my_extensions.genesis.api.client import GenesisClient

    calls = []

    def _fake(self, body):
        calls.append(body)
        task = _make_task(uid="t-new")
        task.recurrence = _recurrence_block()
        task.recurrence.interval = 2
        return task

    with patch.object(GenesisClient, "create_task", _fake):
        result = runner.invoke(
            genesis_app,
            [
                "tasks", "create",
                "--title", "Pay rent",
                "--assigned-date", "2026-11-21",
                "--recurrence-frequency", "monthly",
                "--recurrence-interval", "2",
                "--recurrence-anchor", "assigned_date",
                "--recurrence-count", "4",
                "--recurrence-end-date", "2027-11-21",
            ],
        )
    assert result.exit_code == 0, result.output
    assert len(calls) == 1
    recurrence = calls[0].recurrence
    assert recurrence is not None
    assert recurrence.frequency.value == "monthly"
    assert recurrence.interval == 2
    assert recurrence.anchor.value == "assigned_date"
    assert recurrence.materialized_future_count == 4
    assert recurrence.end_date == date(2027, 11, 21)
    assert "series r-abc, monthly/2, horizon 4" in result.output


@pytest.mark.parametrize(
    "args",
    [
        ["--recurrence-frequency", "monthly"],
        ["--recurrence-anchor", "assigned_date"],
    ],
)
def test_tasks_create_recurrence_frequency_and_anchor_are_required_together(args):
    from my_extensions.genesis.api.client import GenesisClient

    with patch.object(GenesisClient, "create_task") as create:
        result = runner.invoke(
            genesis_app,
            ["tasks", "create", "--title", "Pay rent", "--assigned-date", "2026-11-21", *args],
        )
    assert result.exit_code == 1
    assert "must be given together" in result.output
    create.assert_not_called()


@pytest.mark.parametrize(
    ("anchor", "task_flag"),
    [
        ("assigned_date", "--assigned-date"),
        ("hard_deadline", "--hard-deadline"),
        ("scheduled_start", "--scheduled-start"),
    ],
)
def test_tasks_create_recurrence_anchor_field_must_exist(anchor, task_flag):
    from my_extensions.genesis.api.client import GenesisClient

    with patch.object(GenesisClient, "create_task") as create:
        result = runner.invoke(
            genesis_app,
            [
                "tasks", "create",
                "--title", "Pay rent",
                "--recurrence-frequency", "monthly",
                "--recurrence-anchor", anchor,
            ],
        )
    assert result.exit_code == 1
    assert f"--recurrence-anchor {anchor} needs {task_flag}" in result.output
    create.assert_not_called()


@pytest.mark.parametrize(
    "args",
    [
        ["--recurrence-interval", "0"],
        ["--recurrence-count", "0"],
        ["--recurrence-count", "101"],
    ],
)
def test_tasks_create_recurrence_values_are_validated_client_side(args):
    from my_extensions.genesis.api.client import GenesisClient

    with patch.object(GenesisClient, "create_task") as create:
        result = runner.invoke(
            genesis_app,
            [
                "tasks", "create",
                "--title", "Pay rent",
                "--assigned-date", "2026-11-21",
                "--recurrence-frequency", "monthly",
                "--recurrence-anchor", "assigned_date",
                *args,
            ],
        )
    assert result.exit_code == 1
    assert "must be" in result.output
    create.assert_not_called()


def test_tasks_create_batch_accepts_the_nested_recurrence_shape():
    from my_extensions.genesis.api.client import GenesisClient

    calls = []
    payload = json.dumps(
        [
            {
                "title": "Appointment",
                "scheduled_start": "2026-11-21T09:00:00Z",
                "recurrence": {
                    "frequency": "weekly",
                    "interval": 2,
                    "anchor": "scheduled_start",
                    "materialized_future_count": 3,
                    "end_date": "2027-01-01",
                },
            }
        ]
    )

    def _fake(self, body):
        calls.append(body)
        return _make_task(uid="t-new")

    with patch.object(GenesisClient, "create_task", _fake):
        result = runner.invoke(
            genesis_app, ["tasks", "create", "--batch", "-"], input=payload
        )
    assert result.exit_code == 0, result.output
    recurrence = calls[0].recurrence
    assert recurrence.frequency.value == "weekly"
    assert recurrence.interval == 2
    assert recurrence.anchor.value == "scheduled_start"
    assert recurrence.materialized_future_count == 3
    assert recurrence.end_date == date(2027, 1, 1)


def test_tasks_create_batch_recurrence_anchor_error_names_the_item_index():
    from my_extensions.genesis.api.client import GenesisClient

    payload = json.dumps(
        [
            {"title": "First"},
            {
                "title": "Second",
                "recurrence": {
                    "frequency": "weekly",
                    "anchor": "scheduled_start",
                },
            },
        ]
    )
    with patch.object(GenesisClient, "create_task") as create:
        result = runner.invoke(
            genesis_app, ["tasks", "create", "--batch", "-"], input=payload
        )
    assert result.exit_code == 1
    assert "item 1" in result.output
    assert "--scheduled-start" in result.output
    # The valid first item was created before the second item failed.
    assert create.call_count == 1


def test_tasks_list_series_uid_implies_all_status(fake_list_tasks):
    result = runner.invoke(
        genesis_app, ["tasks", "list", "--series-uid", "r-abc"]
    )
    assert result.exit_code == 0, result.output
    assert len(fake_list_tasks) == 1
    sent = fake_list_tasks[0]
    assert sent["series_uid"] == "r-abc"
    assert sent["status"] is None
    assert "series_uid=r-abc" in result.output
    assert "status=all" in result.output


def test_tasks_list_series_uid_keeps_an_explicit_status(fake_list_tasks):
    result = runner.invoke(
        genesis_app,
        [
            "tasks", "list",
            "--series-uid", "r-abc",
            "--status", "needs-action",
        ],
    )
    assert result.exit_code == 0, result.output
    sent = fake_list_tasks[0]
    assert sent["series_uid"] == "r-abc"
    assert sent["status"] == "needs-action"
    assert "status=needs-action" in result.output


def test_tasks_list_renders_the_recurrence_block():
    from my_extensions.genesis.api.client import GenesisClient
    from my_extensions.genesis.models import TaskListOut

    task = _make_task(uid="t-abc")
    task.recurrence = _recurrence_block()
    with patch.object(
        GenesisClient,
        "list_tasks",
        return_value=TaskListOut(items=[task], total=1, offset=0, limit=30),
    ):
        result = runner.invoke(genesis_app, ["tasks", "list", "--status", "all"])
    assert result.exit_code == 0, result.output
    assert "[series r-abc · monthly · current · N=4]" in result.output


def test_tasks_read_renders_the_recurrence_block():
    from my_extensions.genesis.api.client import GenesisClient
    from my_extensions.genesis.models import ActivityEventListOut, JournalListOut

    task = _make_task(uid="t-abc")
    task.recurrence = _recurrence_block()
    with patch.object(
        GenesisClient, "read_task", return_value=task
    ), patch.object(
        GenesisClient,
        "list_journals",
        return_value=JournalListOut(items=[], total=0, offset=0, limit=30),
    ), patch.object(
        GenesisClient,
        "list_task_events",
        return_value=ActivityEventListOut(items=[], total=0, offset=0, limit=30),
    ):
        result = runner.invoke(genesis_app, ["tasks", "read", "t-abc"])
    assert result.exit_code == 0, result.output
    assert "**recurrence:** series r-abc · monthly every 1" in result.output
    assert "role current" in result.output
    assert "horizon 4" in result.output
    assert "occurrence 2026-11-21 (index 0)" in result.output


def test_tasks_update_translates_the_series_owned_field_refusal():
    from my_extensions.genesis.api.client import GenesisAPIError, GenesisClient

    def _refuse(self, uid, body):
        raise GenesisAPIError(
            409,
            {
                "detail": (
                    f"task {uid} is an occurrence of recurrence series r-abc; "
                    "its assigned_date is owned by the series. Edit the series "
                    "with PATCH /productivity/recurrences/r-abc instead."
                )
            },
            "failed",
        )

    with patch.object(GenesisClient, "update_task", _refuse):
        result = runner.invoke(
            genesis_app,
            ["tasks", "update", "t-abc", "--assigned-date", "2026-12-01"],
        )
    assert result.exit_code == 1
    assert "r-abc" in result.output
    assert "genesis recurrences update r-abc" in result.output
    assert "PATCH /productivity/recurrences" not in result.output


def test_tasks_update_uses_the_task_recurrence_block_as_a_fallback():
    from my_extensions.genesis.api.client import GenesisAPIError, GenesisClient

    task = _make_task(uid="t-abc")
    task.recurrence = _recurrence_block("r-fallback")
    reads = []

    def _refuse(self, uid, body):
        raise GenesisAPIError(409, {"detail": "schedule fields are owned"}, "failed")

    def _read(self, uid):
        reads.append(uid)
        return task

    with patch.object(GenesisClient, "update_task", _refuse), patch.object(
        GenesisClient, "read_task", _read
    ):
        result = runner.invoke(
            genesis_app,
            ["tasks", "update", "t-abc", "--project-id", "p-2"],
        )
    assert result.exit_code == 1
    assert reads == ["t-abc"]
    assert "genesis recurrences update r-fallback" in result.output


def test_tasks_delete_cancel_series_names_the_cancelled_series():
    from my_extensions.genesis.api.client import GenesisClient

    task = _make_task(uid="t-abc")
    task.recurrence = _recurrence_block("r-abc")
    calls = []

    def _delete(self, uid, *, cancel_series=False):
        calls.append((uid, cancel_series))
        return True

    with patch.object(
        GenesisClient, "read_task", return_value=task
    ), patch.object(GenesisClient, "delete_task", _delete):
        result = runner.invoke(
            genesis_app, ["tasks", "delete", "t-abc", "--cancel-series"]
        )
    assert result.exit_code == 0, result.output
    assert calls == [("t-abc", True)]
    assert "Deleted task t-abc and cancelled series r-abc." in result.output


# ---------------------------------------------------------------------------
# tasks update --batch: one request, and the fallback for an old backend
# ---------------------------------------------------------------------------


class _StubResponse:
    """A stand-in for an httpx response with a JSON body."""

    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict:
        return self._payload


def _task_payload(uid: str, status: str = "needs-action") -> dict:
    return {
        "uid": uid,
        "title": f"Task {uid}",
        "status": status,
        "assigned_date": None,
        "hard_deadline": None,
        "scheduled_start": None,
        "duration_minutes": None,
        "priority": None,
        "project_id": None,
        "description": None,
        "completed_at": None,
        "created": None,
        "modified": None,
    }


@pytest.fixture
def fake_batch_request():
    """Patch the HTTP layer so a test can count the requests the CLI makes."""
    calls: list[tuple[str, str, object]] = []

    def _fake(self, method, path, *, query=None, json=None, allow_404=False):
        calls.append((method, path, json))
        if path != "/productivity/tasks/batch":
            return _StubResponse({"detail": "Not Found"}, status_code=404)
        items = (json or {}).get("items", [])
        return _StubResponse(
            {
                "items": [_task_payload(item["uid"]) for item in items],
                "errors": [],
            }
        )

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"])
        .GenesisClient,
        "_request",
        _fake,
    ):
        yield calls


def test_tasks_update_batch_issues_one_request(fake_batch_request):
    """The whole batch goes out as one request to the batch endpoint."""
    payload = json.dumps(
        [
            {"uid": "t-1", "status": "in-progress"},
            {"uid": "t-2", "status": "in-progress"},
            {"uid": "t-3", "title": "renamed"},
        ]
    )
    result = runner.invoke(genesis_app, ["tasks", "update", "--batch", "-"], input=payload)

    assert result.exit_code == 0, result.output
    assert len(fake_batch_request) == 1
    method, path, body = fake_batch_request[0]
    assert method == "PATCH"
    assert path == "/productivity/tasks/batch"
    assert [item["uid"] for item in body["items"]] == ["t-1", "t-2", "t-3"]
    assert body["items"][0]["status"] == "in-progress"
    assert body["items"][2]["title"] == "renamed"


def test_tasks_complete_batch_issues_one_request(fake_batch_request):
    """``tasks complete --batch`` uses the batch endpoint too."""
    payload = json.dumps(["t-1", "t-2"])
    result = runner.invoke(genesis_app, ["tasks", "complete", "--batch", "-"], input=payload)

    assert result.exit_code == 0, result.output
    assert len(fake_batch_request) == 1
    method, path, body = fake_batch_request[0]
    assert method == "PATCH"
    assert path == "/productivity/tasks/batch"
    assert [item["uid"] for item in body["items"]] == ["t-1", "t-2"]
    assert all(item["status"] == "completed" for item in body["items"])


def test_tasks_update_batch_falls_back_to_the_per_item_loop(fake_update_task):
    """A backend without the batch endpoint still gets every update."""
    from my_extensions.genesis.api.client import GenesisAPIError

    def _fake(self, items):
        raise GenesisAPIError(
            404, {"detail": "Not Found"}, "PATCH /productivity/tasks/batch failed"
        )

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"])
        .GenesisClient,
        "batch_update_tasks",
        _fake,
    ):
        payload = json.dumps(
            [{"uid": "t-1", "status": "in-progress"}, {"uid": "t-2", "status": "in-progress"}]
        )
        result = runner.invoke(
            genesis_app, ["tasks", "update", "--batch", "-"], input=payload
        )

    assert result.exit_code == 0, result.output
    assert [uid for uid, _ in fake_update_task] == ["t-1", "t-2"]
    assert all(body.status == Status.IN_PROGRESS for _, body in fake_update_task)


def test_tasks_update_batch_reports_the_failing_item(fake_batch_request):
    """The server's error entry becomes the CLI's item error."""
    def _fake(self, method, path, *, query=None, json=None, allow_404=False):
        if path != "/productivity/tasks/batch":
            return _StubResponse({"detail": "Not Found"}, status_code=404)
        return _StubResponse(
            {
                "items": [_task_payload("t-1", "in-progress")],
                "errors": [{"uid": "t-2", "detail": "Task not found"}],
            }
        )

    with patch.object(
        __import__("my_extensions.genesis.api.client", fromlist=["GenesisClient"])
        .GenesisClient,
        "_request",
        _fake,
    ):
        payload = json.dumps(
            [{"uid": "t-1", "status": "in-progress"}, {"uid": "t-2", "status": "in-progress"}]
        )
        result = runner.invoke(
            genesis_app, ["tasks", "update", "--batch", "-"], input=payload
        )

    assert result.exit_code == 1
    assert "Failed at item t-2: Task not found" in result.output


def test_tasks_update_batch_needs_no_positional_uid(fake_batch_request):
    """``--batch`` alone is a complete invocation."""
    payload = json.dumps([{"uid": "t-1", "status": "in-progress"}])
    result = runner.invoke(genesis_app, ["tasks", "update", "--batch", "-"], input=payload)

    assert result.exit_code == 0, result.output
    assert "Updated 1 tasks." in result.output


def test_tasks_update_rejects_uid_and_batch_together(fake_batch_request):
    """Exactly one of (uid) or (--batch) is accepted."""
    payload = json.dumps([{"uid": "t-1", "status": "in-progress"}])
    result = runner.invoke(
        genesis_app, ["tasks", "update", "t-1", "--batch", "-"], input=payload
    )

    assert result.exit_code == 1
    assert "not both" in result.output
    assert fake_batch_request == []


def test_tasks_update_rejects_neither_uid_nor_batch(fake_batch_request):
    result = runner.invoke(genesis_app, ["tasks", "update"])

    assert result.exit_code == 1
    assert "Pass a UID argument" in result.output
    assert fake_batch_request == []


def test_tasks_delete_rejects_uid_and_batch_together():
    result = runner.invoke(genesis_app, ["tasks", "delete", "t-1", "--batch", "-"], input="[]")

    assert result.exit_code == 1
    assert "not both" in result.output


def test_tasks_delete_rejects_neither_uid_nor_batch():
    result = runner.invoke(genesis_app, ["tasks", "delete"])

    assert result.exit_code == 1
    assert "Pass a UID argument" in result.output


def test_tasks_update_batch_reports_a_malformed_file(tmp_path: Path):
    """A malformed batch file is a one-line error, not a traceback."""
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")

    result = runner.invoke(genesis_app, ["tasks", "update", "--batch", str(bad)])

    assert result.exit_code == 1
    assert "Invalid JSON in --batch input" in result.output
    assert "Traceback" not in result.output


def test_tasks_update_batch_reports_a_missing_file(tmp_path: Path):
    """A missing batch file is a one-line error, not a traceback."""
    missing = tmp_path / "nope.json"

    result = runner.invoke(genesis_app, ["tasks", "update", "--batch", str(missing)])

    assert result.exit_code == 1
    assert "Cannot read --batch file" in result.output
    assert "Traceback" not in result.output


def test_tasks_update_batch_sends_no_explicit_nulls(fake_batch_request):
    """The batch body carries no null for an unset field."""
    payload = json.dumps([{"uid": "t-1", "title": "Renamed"}])
    result = runner.invoke(genesis_app, ["tasks", "update", "--batch", "-"], input=payload)

    assert result.exit_code == 0, result.output
    method, path, body = fake_batch_request[0]
    assert method == "PATCH"
    assert path == "/productivity/tasks/batch"
    assert body["items"][0]["uid"] == "t-1"
    assert body["items"][0]["title"] == "Renamed"
    assert all(
        value is not None
        for item in body["items"]
        for value in item.values()
    ), "the batch body must not carry explicit nulls"


def test_close_clients_closes_the_open_client():
    """The keep-alive client is closed when the command is done."""
    from my_extensions.genesis import _cli_helpers as helpers_mod

    closed: list[str] = []

    class _FakeClient:
        def close(self) -> None:
            closed.append("closed")

    helpers_mod._open_client = _FakeClient()  # type: ignore[assignment]
    try:
        helpers_mod.close_clients()
        assert closed == ["closed"]
        assert helpers_mod._open_client is None
    finally:
        helpers_mod._open_client = None


def test_main_closes_the_client(monkeypatch):
    """``main`` closes the client even when the command fails."""
    from my_extensions.genesis import cli as cli_mod

    called: list[str] = []
    monkeypatch.setattr(cli_mod, "close_clients", lambda: called.append("closed"))
    monkeypatch.setattr(cli_mod, "app", lambda: None)

    cli_mod.main()

    assert called == ["closed"]
