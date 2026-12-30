"""Tests for the tag validators and the tag commands (ADR-048).

Two halves:

- the pure validators in :mod:`my_extensions.genesis.tags` — they
  refuse a bad tag before any request goes on the wire, so an agent
  cannot write a corrupt tag;
- the commands that write the tags — ``genesis tasks tags``,
  ``genesis projects tags``, and the ``--tag`` flags of the two
  create commands.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from typer.testing import CliRunner

from my_extensions.genesis.cli import app as genesis_app
from my_extensions.genesis.models import BacklogSpec, ProjectOut, Status, TaskOut
from my_extensions.genesis.tags import (
    STATE_TAG_PREFIX,
    is_state_tag,
    state_name,
    state_tag,
    validate_states,
    validate_tags,
)


runner = CliRunner()


# ---------------------------------------------------------------------------
# The pure validators
# ---------------------------------------------------------------------------


def test_state_tag_prefix_is_the_spa_convention():
    """The prefix is the SPA's, so a tag written here reads the same there."""
    assert STATE_TAG_PREFIX == "state:"


def test_validate_tags_accepts_a_plain_tag():
    validate_tags(["se", "urgent"])


def test_validate_tags_accepts_a_state_tag():
    validate_tags(["state:planned"])


def test_validate_tags_refuses_an_empty_tag():
    with pytest.raises(ValueError, match="must not be empty"):
        validate_tags([""])


def test_validate_tags_refuses_a_blank_tag():
    with pytest.raises(ValueError, match="must not be empty"):
        validate_tags(["   "])


def test_validate_tags_refuses_a_tag_with_a_comma():
    """The comma separates the tags in the storage encoding."""
    with pytest.raises(ValueError, match="must not carry a comma"):
        validate_tags(["a,b"])


def test_validate_tags_refuses_the_doubled_state_prefix():
    with pytest.raises(ValueError, match="must not repeat"):
        validate_tags(["state:state:planned"])


def test_validate_tags_refuses_a_state_tag_without_a_state():
    with pytest.raises(ValueError, match="must carry a state"):
        validate_tags(["state:"])


def test_state_tag_builds_the_tag_from_a_bare_state():
    assert state_tag("planned") == "state:planned"


def test_state_tag_refuses_an_input_that_carries_the_prefix():
    """The message names the two correct forms."""
    with pytest.raises(ValueError) as excinfo:
        state_tag("state:planned")
    message = str(excinfo.value)
    assert message == (
        "a state must not carry the state: prefix: pass the bare state "
        "(planned), or set the tag state:planned directly."
    )


def test_state_tag_refuses_an_empty_state():
    with pytest.raises(ValueError, match="must not be empty"):
        state_tag("")


def test_validate_states_accepts_a_bare_name():
    validate_states(["planned", "pr-open"])


def test_validate_states_refuses_the_state_prefix():
    """The project's states are the bare names; the task's tag carries
    the prefix."""
    with pytest.raises(ValueError, match="must not carry the state: prefix"):
        validate_states(["state:planned"])


def test_validate_states_refuses_a_state_with_a_comma():
    with pytest.raises(ValueError, match="must not carry a comma"):
        validate_states(["planned,doing"])


def test_is_state_tag_and_state_name_read_the_tag():
    assert is_state_tag("state:planned") is True
    assert is_state_tag("se") is False
    assert state_name("state:planned") == "planned"
    assert state_name("se") == "se"


# ---------------------------------------------------------------------------
# The commands
# ---------------------------------------------------------------------------


def _task(uid: str = "t-abc", tags: list[str] | None = None) -> TaskOut:
    return TaskOut(
        uid=uid,
        title="Ship the thing",
        status=Status.IN_PROGRESS,
        tags=list(tags or []),
        created=datetime(2026, 1, 1, tzinfo=timezone.utc),
        modified=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )


def _project(uid: str = "p-abc", tags: list[str] | None = None) -> ProjectOut:
    return ProjectOut(
        uid=uid,
        name="SE backlog",
        status=Status.IN_PROGRESS,
        tags=list(tags or []),
    )


@pytest.fixture
def task_calls(monkeypatch):
    """Patch the task read / update and record the calls."""
    from my_extensions.genesis.api.client import GenesisClient

    state = {"task": _task(), "reads": [], "updates": []}

    def _read(self, uid: str):
        state["reads"].append(uid)
        return state["task"]

    def _update(self, uid: str, body):
        state["updates"].append((uid, body))
        task = state["task"]
        task.tags = list(body.tags or [])
        return task

    monkeypatch.setattr(GenesisClient, "read_task", _read)
    monkeypatch.setattr(GenesisClient, "update_task", _update)
    return state


@pytest.fixture
def project_calls(monkeypatch):
    """Patch the project read / update and record the calls."""
    from my_extensions.genesis.api.client import GenesisClient

    state = {"project": _project(), "reads": [], "updates": []}

    def _read(self, uid: str):
        state["reads"].append(uid)
        return state["project"]

    def _update(self, uid: str, body):
        state["updates"].append((uid, body))
        project = state["project"]
        if body.tags is not None:
            project.tags = list(body.tags)
        return project

    monkeypatch.setattr(GenesisClient, "read_project", _read)
    monkeypatch.setattr(GenesisClient, "update_project", _update)
    return state


# --- the fail-fast rule ----------------------------------------------------


def test_tasks_tags_refuses_a_state_that_carries_the_prefix(task_calls):
    """``--state state:planned`` is refused before any request."""
    result = runner.invoke(genesis_app, ["tasks", "tags", "t-abc", "--state", "state:planned"])
    assert result.exit_code == 1, result.output
    assert "must not carry the state: prefix" in result.output
    assert "Traceback" not in result.output
    # Nothing went on the wire.
    assert task_calls["reads"] == []
    assert task_calls["updates"] == []


def test_tasks_tags_refuses_a_doubled_state_prefix_tag(task_calls):
    """``--tag state:state:planned`` is refused before any request."""
    result = runner.invoke(
        genesis_app, ["tasks", "tags", "t-abc", "--tag", "state:state:planned"]
    )
    assert result.exit_code == 1, result.output
    assert "must not repeat" in result.output
    assert task_calls["reads"] == []
    assert task_calls["updates"] == []


def test_tasks_tags_refuses_a_tag_with_a_comma(task_calls):
    result = runner.invoke(genesis_app, ["tasks", "tags", "t-abc", "--tag", "a,b"])
    assert result.exit_code == 1, result.output
    assert "must not carry a comma" in result.output
    assert task_calls["updates"] == []


def test_tasks_create_refuses_a_bad_tag_before_the_request(monkeypatch):
    from my_extensions.genesis.api.client import GenesisClient

    created: list = []

    def _create(self, body):
        created.append(body)
        return body

    monkeypatch.setattr(GenesisClient, "create_task", _create)
    result = runner.invoke(
        genesis_app, ["tasks", "create", "--title", "x", "--tag", "state:state:x"]
    )
    assert result.exit_code == 1, result.output
    assert "must not repeat" in result.output
    assert created == []


# --- the state flip --------------------------------------------------------


def test_tasks_tags_writes_the_state_tag(task_calls):
    """``--state planned`` writes the tag ``state:planned``."""
    task_calls["task"] = _task(tags=["se"])
    result = runner.invoke(genesis_app, ["tasks", "tags", "t-abc", "--state", "planned"])
    assert result.exit_code == 0, result.output
    uid, body = task_calls["updates"][0]
    assert uid == "t-abc"
    assert body.tags == ["se", "state:planned"]


def test_tasks_tags_state_flip_is_idempotent(task_calls):
    """The same state twice gives the same tag list."""
    task_calls["task"] = _task(tags=["state:planned"])
    result = runner.invoke(genesis_app, ["tasks", "tags", "t-abc", "--state", "planned"])
    assert result.exit_code == 0, result.output
    assert task_calls["updates"][0][1].tags == ["state:planned"]


def test_tasks_tags_state_flip_replaces_the_previous_state(task_calls):
    """A task carries at most one state tag."""
    task_calls["task"] = _task(tags=["state:pr-open", "se"])
    result = runner.invoke(genesis_app, ["tasks", "tags", "t-abc", "--state", "planned"])
    assert result.exit_code == 0, result.output
    assert task_calls["updates"][0][1].tags == ["se", "state:planned"]


def test_tasks_tags_state_flip_keeps_the_free_form_tags(task_calls):
    task_calls["task"] = _task(tags=["se", "urgent"])
    result = runner.invoke(genesis_app, ["tasks", "tags", "t-abc", "--state", "planned"])
    assert result.exit_code == 0, result.output
    assert task_calls["updates"][0][1].tags == ["se", "urgent", "state:planned"]


# --- the other modes -------------------------------------------------------


def test_tasks_tags_replaces_the_whole_list(task_calls):
    task_calls["task"] = _task(tags=["old"])
    result = runner.invoke(genesis_app, ["tasks", "tags", "t-abc", "--tag", "a", "--tag", "b"])
    assert result.exit_code == 0, result.output
    assert task_calls["updates"][0][1].tags == ["a", "b"]


def test_tasks_tags_adds_a_tag_to_the_current_list(task_calls):
    task_calls["task"] = _task(tags=["se"])
    result = runner.invoke(genesis_app, ["tasks", "tags", "t-abc", "--add-tag", "urgent"])
    assert result.exit_code == 0, result.output
    assert task_calls["updates"][0][1].tags == ["se", "urgent"]


def test_tasks_tags_removes_a_tag_from_the_current_list(task_calls):
    task_calls["task"] = _task(tags=["se", "urgent"])
    result = runner.invoke(genesis_app, ["tasks", "tags", "t-abc", "--remove-tag", "urgent"])
    assert result.exit_code == 0, result.output
    assert task_calls["updates"][0][1].tags == ["se"]


def test_tasks_tags_clears_every_tag(task_calls):
    task_calls["task"] = _task(tags=["se"])
    result = runner.invoke(genesis_app, ["tasks", "tags", "t-abc", "--clear-tags"])
    assert result.exit_code == 0, result.output
    assert task_calls["updates"][0][1].tags == []


def test_tasks_tags_refuses_two_modes_at_once(task_calls):
    result = runner.invoke(
        genesis_app, ["tasks", "tags", "t-abc", "--tag", "a", "--clear-tags"]
    )
    assert result.exit_code == 1, result.output
    assert "not more than one" in result.output
    assert task_calls["updates"] == []


def test_tasks_tags_refuses_a_call_with_no_mode(task_calls):
    result = runner.invoke(genesis_app, ["tasks", "tags", "t-abc"])
    assert result.exit_code == 1, result.output
    assert "Pass one of" in result.output
    assert task_calls["updates"] == []


def test_projects_tags_adds_a_tag_to_the_current_list(project_calls):
    project_calls["project"] = _project(tags=["se"])
    result = runner.invoke(genesis_app, ["projects", "tags", "p-abc", "--add-tag", "cc"])
    assert result.exit_code == 0, result.output
    assert project_calls["updates"][0][1].tags == ["se", "cc"]


def test_projects_tags_has_no_state_flag(project_calls):
    """The state flag belongs to the tasks; a project carries the states."""
    result = runner.invoke(genesis_app, ["projects", "tags", "p-abc", "--state", "planned"])
    assert result.exit_code != 0
    assert "no such option" in result.output.lower()


# --- the create commands ---------------------------------------------------


def test_tasks_create_sends_the_tags(monkeypatch):
    from my_extensions.genesis.api.client import GenesisClient

    created: list = []

    def _create(self, body):
        created.append(body)
        return _task()

    monkeypatch.setattr(GenesisClient, "create_task", _create)
    result = runner.invoke(
        genesis_app, ["tasks", "create", "--title", "x", "--tag", "se", "--tag", "state:planned"]
    )
    assert result.exit_code == 0, result.output
    assert created[0].tags == ["se", "state:planned"]


def test_projects_create_sends_the_tags_and_the_backlog(monkeypatch):
    from my_extensions.genesis.api.client import GenesisClient

    created: list = []

    def _create(self, body):
        created.append(body)
        return _project()

    monkeypatch.setattr(GenesisClient, "create_project", _create)
    result = runner.invoke(
        genesis_app,
        [
            "projects", "create", "--name", "SE backlog",
            "--tag", "se",
            "--backlog-type", "se",
            "--backlog-state", "planned",
            "--backlog-state", "pr-open",
        ],
    )
    assert result.exit_code == 0, result.output
    assert created[0].tags == ["se"]
    assert created[0].backlog == BacklogSpec(type="se", states=["planned", "pr-open"])


def test_projects_create_refuses_a_backlog_state_with_the_prefix(monkeypatch):
    from my_extensions.genesis.api.client import GenesisClient

    created: list = []
    monkeypatch.setattr(
        GenesisClient, "create_project", lambda self, body: created.append(body)
    )
    result = runner.invoke(
        genesis_app,
        [
            "projects", "create", "--name", "x",
            "--backlog-type", "se",
            "--backlog-state", "state:planned",
        ],
    )
    assert result.exit_code == 1, result.output
    assert "must not carry the state: prefix" in result.output
    assert created == []


def test_projects_create_refuses_backlog_states_without_a_kind(monkeypatch):
    """The states belong to a designation, and a designation is a kind
    plus its states. Without the kind they would be dropped silently."""
    from my_extensions.genesis.api.client import GenesisClient

    created: list = []

    def _create(self, body):
        created.append(body)
        return _project()

    monkeypatch.setattr(GenesisClient, "create_project", _create)
    result = runner.invoke(
        genesis_app,
        ["projects", "create", "--name", "x", "--backlog-state", "planned"],
    )
    assert result.exit_code == 1, result.output
    assert "--backlog-type" in result.output
    assert "Traceback" not in result.output
    # The refusal is the fail-fast kind: nothing went on the wire.
    assert created == []
