"""CLI-level tests for the ``subagent list`` pending-callbacks section.

The pending callbacks section is the *pull* path of the callback channel:
callbacks nobody picked up (the dispatching session is gone, or the inbox
extension is not installed) are surfaced by ``subagent list`` so the agent
can collect the result and tell the human.
"""

from __future__ import annotations

import json
import time

import pytest
from typer.testing import CliRunner

from my_extensions.subagent import cli as c
from my_extensions.subagent import inbox as _inbox

runner = CliRunner()

SESSION = "01a26d02-65f3-73c0-a1af-fb3f1a323058"


def _deliver(session_id: str = SESSION, text: str = "Background job s-7k2mf finished: ok.") -> _inbox.Envelope:
    env = _inbox.Envelope(
        id=_inbox.new_envelope_id(),
        type="job.finished",
        target_session=session_id,
        created=time.time(),
        text=text,
        payload={"job_id": "s-7k2mf", "status": "ok", "duration_s": 192},
    )
    _inbox.deliver_envelope(session_id, env)
    return env


def test_list_shows_no_pending_section_when_the_inbox_is_empty():
    result = runner.invoke(c.app, ["list"])
    assert result.exit_code == 0
    assert "Pending callbacks" not in result.stdout


def test_list_renders_the_pending_callbacks_section():
    env = _deliver()

    result = runner.invoke(c.app, ["list"])

    assert result.exit_code == 0
    assert "Pending callbacks (1):" in result.stdout
    assert env.id in result.stdout
    assert "job.finished" in result.stdout
    # The target session does not exist in the fake home → "session gone".
    assert "session gone" in result.stdout
    assert SESSION in result.stdout


def test_list_json_carries_the_pending_callbacks():
    env = _deliver()

    result = runner.invoke(c.app, ["list", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert len(payload["pending_callbacks"]) == 1
    entry = payload["pending_callbacks"][0]
    assert entry["id"] == env.id
    assert entry["type"] == "job.finished"
    assert entry["target_session"] == SESSION
    assert entry["target_session_alive"] is False
    assert entry["payload"]["job_id"] == "s-7k2mf"
    assert entry["age_s"] >= 0


def test_list_json_has_an_empty_pending_callbacks_list_by_default():
    result = runner.invoke(c.app, ["list", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["pending_callbacks"] == []


def test_list_sweeps_the_inbox():
    """The retention sweep rides on the store-touching commands."""
    env = _deliver()
    _inbox.claim(SESSION, env.id)

    delivered_file = _inbox.delivered_dir(SESSION) / f"{env.id}.json"
    old = time.time() - (8 * 86400)
    import os

    os.utime(delivered_file, (old, old))

    result = runner.invoke(c.app, ["list"])

    assert result.exit_code == 0
    assert not delivered_file.exists()
