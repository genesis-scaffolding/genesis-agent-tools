"""Tests for jobs.py: job store round-trip, liveness, PID-reuse guard, orphan detection."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import time
from pathlib import Path

import pytest

from my_extensions.subagent import jobs as j


@pytest.fixture(autouse=True)
def fake_store_home(tmp_path, monkeypatch):
    """Point STORE_ROOT at a temp dir for all tests."""
    fake_root = tmp_path / "subagent-jobs"
    monkeypatch.setattr(j, "STORE_ROOT", fake_root)
    return fake_root


# ---------------------------------------------------------------------------
# ID generation
# ---------------------------------------------------------------------------

def test_job_id_format():
    """IDs should be s- + exactly 5 lowercase alphanumerics."""
    id1 = j._generate_id()
    id2 = j._generate_id()
    assert id1.startswith("s-")
    assert len(id1) == 7
    assert id1[2:].isalnum()
    assert id1[2:].islower()
    # Uniqueness (probabilistic)
    assert id1 != id2


def test_create_job_returns_valid_job():
    job = j.create_job("do the thing")
    assert job.id.startswith("s-")
    assert job.prompt == "do the thing"
    assert job.status.value == "pending"
    assert job.yolo is True
    assert job.exit_code is None  # sentinel


def test_create_job_stores_on_disk():
    job = j.create_job("test prompt", yolo=False, timeout=300)
    assert job.exit_code is None

    stored = j.read_job(job.id)
    assert stored is not None
    assert stored.id == job.id
    assert stored.prompt == "test prompt"
    assert stored.yolo is False
    assert stored.timeout == 300


def test_create_job_directory_exists():
    job = j.create_job("test")
    job_dir = j._job_dir(job.id)
    assert job_dir.is_dir()


def test_read_job_nonexistent():
    assert j.read_job("s-doesntexist") is None


def test_patch_job_updates_on_disk():
    job = j.create_job("original")
    job.prompt = "updated"
    j.patch_job(job)

    reloaded = j.read_job(job.id)
    assert reloaded is not None
    assert reloaded.prompt == "updated"


def test_job_to_dict_roundtrip():
    """Job.to_dict / from_dict is lossless (except sentinel handling)."""
    job = j.create_job("test", timeout=60, yolo=False, cwd="/tmp/foo")
    job.status = j.JobStatus("running")
    job.pid = 12345
    job.pgrp = 12344
    job.start_time = 1234.5

    d = job.to_dict()
    assert isinstance(d["exit_code"], type(None))  # sentinel → null
    assert d["status"] == "running"

    reloaded = j.Job.from_dict(d)
    assert reloaded.prompt == "test"
    assert reloaded.timeout == 60
    assert reloaded.yolo is False
    assert reloaded.cwd == "/tmp/foo"
    assert reloaded.status.value == "running"
    assert reloaded.pid == 12345
    assert reloaded.pgrp == 12344
    assert reloaded.start_time == 1234.5


def test_job_exit_code_sentinel():
    job = j.create_job("test")
    assert job.exit_code is None
    assert job.has_exit is False

    job.exit_code = 0
    assert job.has_exit is True


# ---------------------------------------------------------------------------
# Events / stderr paths
# ---------------------------------------------------------------------------

def test_events_path(tmp_path, monkeypatch):
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "store")
    job = j.create_job("test")
    ep = j.events_path(job.id)
    assert ep.parent == tmp_path / "store" / job.id
    assert ep.name == "events.jsonl"


def test_stderr_path(tmp_path, monkeypatch):
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "store")
    job = j.create_job("test")
    sp = j.stderr_path(job.id)
    assert sp.parent == tmp_path / "store" / job.id
    assert sp.name == "stderr.log"


# ---------------------------------------------------------------------------
# Liveness detection
# ---------------------------------------------------------------------------

def test_check_liveness_unknown_when_no_pid():
    """No PID recorded yet → unknown."""
    job = j.create_job("test")
    assert j.check_liveness(job) == "unknown"


def test_check_liveness_dead_for_nonexistent_pid():
    """A PID that doesn't exist → dead."""
    job = j.create_job("test")
    job.pid = 99999  # highly unlikely to exist
    assert j.check_liveness(job) == "dead"


def test_check_liveness_live_for_current_pid(tmp_path, monkeypatch):
    """The current process (us) should appear live."""
    job = j.create_job("test")
    my_pid = os.getpid()
    job.pid = my_pid

    # Get our actual start time
    start = j._read_proc_start_time(my_pid)
    assert start is not None
    job.start_time = start

    assert j.check_liveness(job) == "live"


def test_check_liveness_dead_on_pid_reuse(tmp_path, monkeypatch):
    """If start_time doesn't match, the PID was reused → dead."""
    job = j.create_job("test")
    job.pid = os.getpid()
    job.start_time = 0.0  # wrong start time

    assert j.check_liveness(job) == "dead"


def test_read_proc_start_time_works_for_current_pid():
    start = j._read_proc_start_time(os.getpid())
    assert start is not None
    assert isinstance(start, float)


def test_read_proc_start_time_none_for_bad_pid():
    assert j._read_proc_start_time(99999) is None


# ---------------------------------------------------------------------------
# Lazy exit patch
# ---------------------------------------------------------------------------

def test_patch_exit_idempotent_when_already_exited():
    """If job already has exit code, patch_exit is a no-op."""
    job = j.create_job("test")
    job.status = j.JobStatus("ok")
    job.exit_code = 0
    j.patch_job(job)

    updated = j.patch_exit(job)
    assert updated.exit_code == 0
    assert updated.status.value == "ok"


def test_patch_exit_dead_job_without_events_becomes_failed():
    """A dead job with no events.jsonl → failed."""
    job = j.create_job("test")
    job.status = j.JobStatus("running")
    job.pid = 99999  # dead
    job.start_time = 1.0
    j.patch_job(job)

    updated = j.patch_exit(job)
    assert updated.status.value in ("failed", "orphaned")


def test_patch_exit_live_job_not_patched():
    """A running job → not patched."""
    job = j.create_job("test")
    job.status = j.JobStatus("running")
    job.pid = os.getpid()
    job.start_time = j._read_proc_start_time(os.getpid())
    j.patch_job(job)

    # patch_exit should not change anything for a live job
    updated = j.patch_exit(job)
    assert updated.status.value == "running"


# ---------------------------------------------------------------------------
# Derive exit from events
# ---------------------------------------------------------------------------

def test_derive_exit_no_events():
    """No events file → orphaned (process was killed before writing anything)."""
    job = j.create_job("test")
    status, code, answer = j.derive_exit_from_events(job)
    assert status == "orphaned"
    assert code is None
    assert answer is None


def test_derive_exit_from_assistant_message():
    """Last assistant message_end with text + agent_settled → ok + the text as answer."""
    job = j.create_job("test")
    events_file = j.events_path(job.id)
    events_file.write_text(
        json.dumps({"type": "agent_settled"}) + "\n"
        + json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "the final answer is 42"}]}}) + "\n",
        encoding="utf-8",
    )

    status, code, answer = j.derive_exit_from_events(job)
    assert status == "ok"
    assert code == 0
    assert answer == "the final answer is 42"


def test_derive_exit_multiple_events_takes_last():
    """Multiple events: last assistant message_end wins."""
    job = j.create_job("test")
    events_file = j.events_path(job.id)
    events_file.write_text(
        json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "first"}]}}) + "\n"
        + json.dumps({"type": "agent_settled"}) + "\n"
        + json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "last answer"}]}}) + "\n",
        encoding="utf-8",
    )

    _, _, answer = j.derive_exit_from_events(job)
    assert answer == "last answer"


def test_derive_exit_error_event():
    """Error event → failed."""
    job = j.create_job("test")
    events_file = j.events_path(job.id)
    events_file.write_text(json.dumps({"type": "error", "error": "something went wrong"}) + "\n", encoding="utf-8")

    status, _, _ = j.derive_exit_from_events(job)
    assert status == "failed"


def test_derive_exit_skips_invalid_json():
    """Invalid JSON lines are skipped."""
    job = j.create_job("test")
    events_file = j.events_path(job.id)
    events_file.write_text(
        "not json here\n"
        + json.dumps({"type": "agent_settled"}) + "\n"
        + json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}}) + "\n",
        encoding="utf-8",
    )

    status, _, answer = j.derive_exit_from_events(job)
    assert status == "ok"
    assert answer == "ok"


# ---------------------------------------------------------------------------
# Orphan detection
# ---------------------------------------------------------------------------

def test_list_jobs_shows_orphaned(tmp_path, monkeypatch):
    """Jobs that were running but are now dead without an exit → orphaned."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")

    # Create a job that was "running" but the process is dead
    job = j.create_job("orphan test")
    job.status = j.JobStatus("running")
    job.pid = 99999  # dead
    job.start_time = 1.0
    j.patch_job(job)

    listed = j.list_jobs()
    assert len(listed) == 1
    assert listed[0].status.value == "orphaned"


def test_list_jobs_active_only(tmp_path, monkeypatch):
    """--active only returns running jobs."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")

    # Running job
    job1 = j.create_job("running")
    job1.status = j.JobStatus("running")
    job1.pid = os.getpid()
    job1.start_time = j._read_proc_start_time(os.getpid())
    j.patch_job(job1)

    # Dead job
    job2 = j.create_job("dead")
    job2.status = j.JobStatus("failed")
    job2.exit_code = 1
    j.patch_job(job2)

    active = j.list_jobs(active_only=True)
    assert len(active) == 1
    assert active[0].id == job1.id

    all_jobs = j.list_jobs()
    assert len(all_jobs) == 2


def test_list_jobs_empty_store(tmp_path, monkeypatch):
    """Empty store → empty list."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "empty")
    listed = j.list_jobs()
    assert listed == []


# ---------------------------------------------------------------------------
# TTL sweep
# ---------------------------------------------------------------------------

def test_sweep_old_jobs_deletes_old_terminal_jobs(tmp_path, monkeypatch):
    """Terminal jobs older than retention_days are deleted."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    import time

    # Create two jobs; create_job calls sweep internally so old_job must be
    # made old AFTER patching (otherwise internal sweep deletes it).
    old_job = j.create_job("old ok")
    recent_job = j.create_job("recent ok")

    # Now mark old_job as terminal and old, recent_job as terminal and recent
    old_job.status = j.JobStatus("ok")
    old_job.exit_code = 0
    old_job.spawn_time = time.time() - (8 * 86400)  # 8 days old
    j.patch_job(old_job)

    recent_job.status = j.JobStatus("ok")
    recent_job.exit_code = 0
    recent_job.spawn_time = time.time() - (3 * 86400)  # 3 days old
    j.patch_job(recent_job)

    # Explicit sweep with retention=7 days
    deleted = j.sweep_old_jobs(retention_days=7, orphan_days=30)

    assert old_job.id in deleted
    assert recent_job.id not in deleted
    assert not (tmp_path / "jobs" / old_job.id).exists()
    assert (tmp_path / "jobs" / recent_job.id).exists()


def test_sweep_old_jobs_keeps_orphans_for_30_days(tmp_path, monkeypatch):
    """Orphaned jobs get orphan_days, not retention_days."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    import time

    # Create an orphaned job that's 20 days old (within 30-day orphan window)
    orphan = j.create_job("old orphan")
    orphan.status = j.JobStatus("orphaned")
    orphan.spawn_time = time.time() - (20 * 86400)
    j.patch_job(orphan)

    # Same age but terminal (should be deleted)
    terminal = j.create_job("old terminal")
    terminal.status = j.JobStatus("ok")
    terminal.exit_code = 0
    terminal.spawn_time = time.time() - (20 * 86400)
    j.patch_job(terminal)

    deleted = j.sweep_old_jobs(retention_days=7, orphan_days=30)

    assert orphan.id not in deleted  # within orphan window
    assert terminal.id in deleted    # outside retention window


def test_sweep_old_jobs_skips_running_jobs(tmp_path, monkeypatch):
    """Running jobs are never deleted."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    import time

    # Running job (no status change needed — default is pending then set to running)
    running = j.create_job("still running")
    running.status = j.JobStatus("running")
    running.pid = os.getpid()
    running.start_time = j._read_proc_start_time(os.getpid())
    running.spawn_time = time.time() - (100 * 86400)  # very old but still running
    j.patch_job(running)

    deleted = j.sweep_old_jobs(retention_days=1, orphan_days=1)
    assert running.id not in deleted
    assert (tmp_path / "jobs" / running.id).exists()


# ---------------------------------------------------------------------------
# Truncate-on-completion
# ---------------------------------------------------------------------------

def test_truncate_events_file_keeps_last_500_boundary_events(tmp_path, monkeypatch):
    """events.jsonl is truncated to last 500 boundary events."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    events_file = j.events_path(job.id)

    # Write 600 boundary events + 600 noise events (1200 total lines, 600 boundary)
    boundary = json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "boundary"}]}})
    noise = json.dumps({"type": "message_update", "content": []})

    events_file.write_bytes(
        b"\n".join(
            boundary.encode() + b"\n" + noise.encode() + b"\n"
            for _ in range(600)
        )
    )

    result = j.truncate_events_file(job.id, keep=500)
    assert result is True

    # Re-read and count boundary events (should be exactly 500)
    lines = [l.strip() for l in events_file.read_text().splitlines() if l.strip()]
    assert len(lines) == 500


def test_truncate_events_file_does_nothing_when_under_limit(tmp_path, monkeypatch):
    """events.jsonl is not truncated when it has ≤ keep boundary events."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    events_file = j.events_path(job.id)

    # Write only 50 boundary events
    boundary = json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "boundary"}]}})
    events_file.write_bytes(b"\n".join(boundary.encode() + b"\n" for _ in range(50)))
    original_content = events_file.read_bytes()

    result = j.truncate_events_file(job.id, keep=500)
    assert result is False
    assert events_file.read_bytes() == original_content


# ---------------------------------------------------------------------------
# Exit derivation with agent_settled
# ---------------------------------------------------------------------------

def test_derive_exit_agent_settled_marks_ok_without_final_answer(tmp_path, monkeypatch):
    """agent_settled without a final text answer still marks the job as ok."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    events_file = j.events_path(job.id)
    events_file.write_text(
        json.dumps({"type": "agent_settled"}) + "\n",
        encoding="utf-8",
    )

    status, code, answer = j.derive_exit_from_events(job)
    assert status == "ok"
    assert code == 0
    assert answer is None


def test_derive_exit_agent_settled_with_final_answer(tmp_path, monkeypatch):
    """agent_settled + last assistant message_end with text → ok + answer."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    events_file = j.events_path(job.id)
    events_file.write_text(
        json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "final answer"}]}}) + "\n"
        + json.dumps({"type": "agent_settled"}) + "\n",
        encoding="utf-8",
    )

    status, code, answer = j.derive_exit_from_events(job)
    assert status == "ok"
    assert answer == "final answer"


def test_patch_exit_preserves_killed_status(tmp_path, monkeypatch):
    """patch_exit uses the status from derive_exit even when job was running."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    job.status = j.JobStatus("running")
    job.pid = 99999  # dead
    job.start_time = 1.0

    # Write agent_settled so derive_exit returns ok (the process ran to completion)
    events_file = j.events_path(job.id)
    events_file.write_text(
        json.dumps({"type": "agent_settled"}) + "\n",
        encoding="utf-8",
    )

    j.patch_job(job)
    updated = j.patch_exit(job)
    # Since the process ran to agent_settled, it should be ok, not orphaned
    assert updated.status.value == "ok"
    assert updated.exit_code == 0
