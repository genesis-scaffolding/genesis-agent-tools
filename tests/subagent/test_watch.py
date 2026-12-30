"""Tests for the per-job watchdog (the callback writer).

The watcher is the "somebody" that notices a background job's death and
pushes a ``job.finished`` envelope to the dispatching pi session.  The
tests use the existing fake-``pi`` pattern (a shell script that emits a
real-shaped ``--mode json`` stream) so the whole path — spawn, death,
settlement, envelope — runs for real.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from my_extensions.subagent import inbox as _inbox
from my_extensions.subagent import jobs as _jobs
from my_extensions.subagent import spawn as _spawn
from my_extensions.subagent import watch as _watch

from .helpers import kill_watcher, watcher_pids_for_job, write_fake_pi

SESSION = "01a26d02-65f3-73c0-a1af-fb3f1a323058"


def _wait_for(predicate, timeout_s: float = 30.0, interval_s: float = 0.1) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval_s)
    return False


# ---------------------------------------------------------------------------
# Envelope shape
# ---------------------------------------------------------------------------

def test_watch_job_delivers_an_envelope_when_the_job_dies(tmp_path, monkeypatch):
    monkeypatch.setenv("PI_SESSION_ID", SESSION)
    monkeypatch.delenv("PI_SESSION_FILE", raising=False)
    # The watcher under test is the in-process one; the background spawn's
    # own watcher is stubbed out so the envelope is delivered exactly once.
    monkeypatch.setattr(_watch, "launch_watcher", lambda job_id: None)

    fake_pi = write_fake_pi(tmp_path / "pi", text="all done", sleep_s=0.2)
    job_id = _spawn.spawn_single(
        "test prompt",
        background=True,
        _pi_bin=str(fake_pi),
    )

    delivered = _watch.watch_job(job_id, poll_interval_s=0.05)
    assert delivered is True

    pending = _inbox.list_pending(SESSION)
    assert len(pending) == 1
    env = pending[0]

    # Envelope schema (section 3 of the design).
    assert env.id.startswith("cb-")
    assert env.type == "job.finished"
    assert env.target_session == SESSION
    assert env.created > 0
    assert env.payload["job_id"] == job_id
    assert env.payload["status"] == "ok"
    assert isinstance(env.payload["duration_s"], float)

    # The text names the job, its status, and how to collect the output.
    assert job_id in env.text
    assert "ok" in env.text
    assert f"Run `subagent result {job_id}` for the full output." in env.text
    assert "all done" in env.text

    # The job record was settled by the *existing* lazy exit path.
    job = _jobs.read_job(job_id)
    assert job is not None
    assert job.status.value == "ok"
    assert job.exit_recorded is True


def test_watch_job_settles_the_record_it_reads(tmp_path, monkeypatch):
    monkeypatch.setenv("PI_SESSION_ID", SESSION)
    monkeypatch.setattr(_watch, "launch_watcher", lambda job_id: None)
    fake_pi = write_fake_pi(tmp_path / "pi", text="done", sleep_s=0.1)
    job_id = _spawn.spawn_single("p", background=True, _pi_bin=str(fake_pi))

    _watch.watch_job(job_id, poll_interval_s=0.05)

    job = _jobs.read_job(job_id)
    assert job is not None
    assert job.status.value == "ok"
    assert job.exit_recorded is True


def test_watch_job_without_a_parent_session_delivers_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("PI_SESSION_ID", raising=False)
    monkeypatch.delenv("PI_SESSION_FILE", raising=False)
    monkeypatch.setattr(_watch, "launch_watcher", lambda job_id: None)

    fake_pi = write_fake_pi(tmp_path / "pi", text="done", sleep_s=0.1)
    job_id = _spawn.spawn_single("p", background=True, _pi_bin=str(fake_pi))

    delivered = _watch.watch_job(job_id, poll_interval_s=0.05)

    assert delivered is False
    assert _inbox.list_all_pending() == []


def test_watch_job_for_an_unknown_job_delivers_nothing():
    assert _watch.watch_job("s-nope", poll_interval_s=0.05) is False


def test_watch_job_skips_a_record_that_was_swept(tmp_path, monkeypatch):
    """A job whose record is gone has nobody to tell."""
    monkeypatch.setenv("PI_SESSION_ID", SESSION)
    monkeypatch.setattr(_watch, "launch_watcher", lambda job_id: None)

    fake_pi = write_fake_pi(tmp_path / "pi", text="done", sleep_s=0.2)
    job_id = _spawn.spawn_single("p", background=True, _pi_bin=str(fake_pi))

    shutil.rmtree(_jobs._job_dir(job_id), ignore_errors=True)

    assert _watch.watch_job(job_id, poll_interval_s=0.05) is False
    assert _inbox.list_all_pending() == []


def test_envelope_id_charset():
    for _ in range(20):
        env_id = _inbox.new_envelope_id()
        assert env_id.startswith("cb-")
        assert len(env_id) == 8
        assert env_id[3:].isalnum() and env_id[3:].islower() or env_id[3:].isdigit()


# ---------------------------------------------------------------------------
# Sync spawn: no watcher, no envelope
# ---------------------------------------------------------------------------

def test_sync_spawn_launches_no_watcher_and_writes_no_envelope(tmp_path, monkeypatch):
    """A sync run blocks the CLI, which is itself the watcher."""
    monkeypatch.setenv("PI_SESSION_ID", SESSION)
    monkeypatch.delenv("PI_SESSION_FILE", raising=False)
    launched: list[str] = []
    monkeypatch.setattr(_watch, "launch_watcher", lambda job_id: launched.append(job_id))

    fake_pi = write_fake_pi(tmp_path / "pi", text="done")
    result = _spawn.spawn_single("test prompt", background=False, _pi_bin=str(fake_pi))

    job_id = result.job_id
    assert job_id is not None

    # No watcher process was minted for this job.
    assert launched == []
    job_dir = _jobs._job_dir(job_id)
    assert not (job_dir / "watch.log").exists()

    # And no envelope was produced.
    assert _inbox.list_all_pending() == []


def test_background_spawn_launches_a_watcher(tmp_path, monkeypatch):
    """The background path mints the watcher, which delivers the envelope."""
    monkeypatch.setenv("PI_SESSION_ID", SESSION)
    monkeypatch.delenv("PI_SESSION_FILE", raising=False)

    fake_pi = write_fake_pi(tmp_path / "pi", text="all done", sleep_s=0.3)
    job_id = _spawn.spawn_single("test prompt", background=True, _pi_bin=str(fake_pi))

    job_dir = _jobs._job_dir(job_id)
    assert _wait_for(lambda: (job_dir / "watch.log").exists(), timeout_s=10)

    # The watcher (a separate process) notices the death and delivers.
    assert _wait_for(lambda: bool(_inbox.list_pending(SESSION)), timeout_s=30)

    env = _inbox.list_pending(SESSION)[0]
    assert env.type == "job.finished"
    assert env.target_session == SESSION
    assert env.payload["job_id"] == job_id

    # The watcher is a *detached* process: the test must not end while it
    # is still alive.  A surviving watcher keeps polling and would
    # deliver its envelope into a later test's inbox.
    try:
        assert _wait_for(lambda: not watcher_pids_for_job(job_id), timeout_s=30)
    finally:
        for pid in watcher_pids_for_job(job_id):
            kill_watcher(pid)


# ---------------------------------------------------------------------------
# The watcher as a module
# ---------------------------------------------------------------------------

def test_watch_module_runs_as_a_script(tmp_path, monkeypatch):
    """`python -m my_extensions.subagent.watch <job-id>` is the launch shape."""
    monkeypatch.setenv("PI_SESSION_ID", SESSION)
    monkeypatch.setattr(_watch, "launch_watcher", lambda job_id: None)
    fake_pi = write_fake_pi(tmp_path / "pi", text="done", sleep_s=0.1)
    job_id = _spawn.spawn_single("p", background=True, _pi_bin=str(fake_pi))

    proc = subprocess.run(
        [sys.executable, "-m", "my_extensions.subagent.watch", job_id],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert proc.returncode == 0, proc.stderr
    pending = _inbox.list_pending(SESSION)
    assert len(pending) == 1
    assert pending[0].payload["job_id"] == job_id


def test_watch_module_rejects_a_missing_job_id():
    proc = subprocess.run(
        [sys.executable, "-m", "my_extensions.subagent.watch"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 2
    assert "usage" in proc.stderr.lower()


def test_watch_module_reports_failure_for_an_unknown_job():
    proc = subprocess.run(
        [sys.executable, "-m", "my_extensions.subagent.watch", "s-nope"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 1


# ---------------------------------------------------------------------------
# The job record carries the return address
# ---------------------------------------------------------------------------

def test_job_record_captures_the_parent_session(tmp_path, monkeypatch):
    monkeypatch.setenv("PI_SESSION_ID", SESSION)
    monkeypatch.setenv("PI_SESSION_FILE", "/tmp/some-session.jsonl")

    job = _jobs.create_job("hello")
    assert job.parent_session_id == SESSION
    assert job.parent_session_file == "/tmp/some-session.jsonl"

    record = json.loads((_jobs._job_dir(job.id) / "job.json").read_text(encoding="utf-8"))
    assert record["parent_session_id"] == SESSION
    assert record["parent_session_file"] == "/tmp/some-session.jsonl"


def test_job_record_omits_the_parent_session_when_there_is_none(monkeypatch):
    monkeypatch.delenv("PI_SESSION_ID", raising=False)
    monkeypatch.delenv("PI_SESSION_FILE", raising=False)

    job = _jobs.create_job("hello")
    assert job.parent_session_id is None

    record = json.loads((_jobs._job_dir(job.id) / "job.json").read_text(encoding="utf-8"))
    assert "parent_session_id" not in record
    assert "parent_session_file" not in record
