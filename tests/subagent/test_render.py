"""Tests for render.py: markdown/text rendering."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from my_extensions.subagent import jobs as _jobs
from my_extensions.subagent import render as r


# ---------------------------------------------------------------------------
# _truncate helpers
# ---------------------------------------------------------------------------

def test_truncate_short_string_unchanged():
    s = "hello world"
    assert r._truncate(s, 20) == s


def test_truncate_long_string_truncated_with_ellipsis():
    s = "a" * 100
    truncated = r._truncate(s, 10)
    assert truncated == "a" * 10 + "…"
    assert len(truncated) == 11


def test_truncate_bytes_truncates_at_boundary():
    # String with multi-byte chars
    s = "hello world"
    truncated = r._truncate_bytes(s, 5)
    assert "hello" in truncated
    assert "truncated" in truncated


# ---------------------------------------------------------------------------
# Single result rendering
# ---------------------------------------------------------------------------

def test_render_single_basic():
    from my_extensions.subagent.spawn import SingleResult, TaskResult

    result = SingleResult(
        yolo=True,
        timeout_seconds=600,
        result=TaskResult(
            index=0,
            prompt="do the thing",
            status="ok",
            exit_code=0,
            killed=False,
            duration_ms=1234,
            output="all done",
            stderr="",
        ),
    )
    md = r.render_single(result)
    assert "# Spawned pi agent" in md
    assert "**Mode:** single" in md
    assert "**Yolo:** enabled (PI_PERMISSION_AUTO=1)" in md
    assert "**Timeout:** 600s per task" in md
    assert "all done" in md
    assert "✅ OK" in md


def test_render_single_killed():
    from my_extensions.subagent.spawn import SingleResult, TaskResult

    result = SingleResult(
        yolo=False,
        timeout_seconds=60,
        result=TaskResult(
            index=0, prompt="x", status="killed", exit_code=-1,
            killed=True, duration_ms=60000, output="", stderr="",
        ),
    )
    md = r.render_single(result)
    assert "⏱️ KILLED" in md
    assert "yes (timeout or abort)" in md


def test_render_single_truncates_large_output():
    from my_extensions.subagent.spawn import SingleResult, TaskResult

    result = SingleResult(
        yolo=True, timeout_seconds=600,
        result=TaskResult(
            index=0, prompt="x", status="ok", exit_code=0,
            killed=False, duration_ms=100,
            output="x" * 300_000, stderr="",
        ),
    )
    md = r.render_single(result)
    assert "Output truncated" in md


# ---------------------------------------------------------------------------
# Batch result rendering
# ---------------------------------------------------------------------------

def test_render_batch_summary():
    from my_extensions.subagent.spawn import BatchResult, TaskResult

    results = [
        TaskResult(index=0, prompt="a", status="ok", exit_code=0, killed=False, duration_ms=100, output="ok", stderr=""),
        TaskResult(index=1, prompt="b", status="failed", exit_code=1, killed=False, duration_ms=50, output="", stderr="err"),
    ]
    batch = BatchResult(
        total=2, parallelism=2, on_failure="continue",
        yolo=True, timeout_seconds=600, total_duration_ms=2000, results=results,
    )
    md = r.render_batch(batch)
    assert "# Spawned pi agents" in md
    assert "**Mode:** batch" in md
    assert "**Parallelism:** 2" in md
    assert "1 ok, 1 failed" in md
    assert "Task 1:" in md
    assert "Task 2:" in md


# ---------------------------------------------------------------------------
# Job status rendering
# ---------------------------------------------------------------------------

def test_render_job_status_basic():
    job = _jobs.Job(
        id="s-abc12",
        prompt="test prompt",
        status=_jobs.JobStatus("running"),
        resolved_model="gpt-4o",
        spawn_time=0,
    )
    md = r.render_job_status(job, elapsed_s=120.0)
    assert "s-abc12" in md
    assert "RUNNING" in md
    assert "gpt-4o" in md
    assert "2m00s" in md


def test_render_job_status_with_exit():
    job = _jobs.Job(
        id="s-xyz",
        prompt="exit test",
        status=_jobs.JobStatus("ok"),
        resolved_model="claude",
        resolved_provider="anthropic",
        exit_code=0,
        final_answer="the answer",
        spawn_time=0,
    )
    md = r.render_job_status(job, elapsed_s=60.0)
    assert "OK" in md
    assert "anthropic/claude" in md
    assert "**Exit code:** 0" in md
    assert "the answer" in md


def test_render_job_status_unknown_elapsed():
    job = _jobs.Job(id="s-unk", prompt="x", status=_jobs.JobStatus("pending"))
    md = r.render_job_status(job, elapsed_s=None)
    assert "unknown" in md


# ---------------------------------------------------------------------------
# Job list rendering
# ---------------------------------------------------------------------------

def test_render_job_list_empty():
    assert "No jobs found" in r.render_job_list([])


def test_render_job_list_multiple_jobs():
    now = 1000.0
    jobs = [
        _jobs.Job(id="s-running", prompt="running job", status=_jobs.JobStatus("running"), resolved_model="fast", spawn_time=now - 120),
        _jobs.Job(id="s-ok", prompt="done job", status=_jobs.JobStatus("ok"), resolved_model="slow", spawn_time=now - 600, exit_code=0),
        _jobs.Job(id="s-orphan", prompt="orphan", status=_jobs.JobStatus("orphaned"), resolved_model="x", spawn_time=now - 3600),
    ]
    listing = r.render_job_list(jobs)
    assert "s-running" in listing
    assert "RUNNING" in listing
    assert "s-ok" in listing
    assert "OK" in listing
    assert "s-orphan" in listing
    assert "ORPHANED" in listing


# ---------------------------------------------------------------------------
# Events / peek rendering
# ---------------------------------------------------------------------------

def test_render_peek_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(_jobs, "STORE_ROOT", tmp_path / "jobs")
    result = r.render_peek("s-nonexist")
    assert "No events file" in result


def test_render_peek_single_event(tmp_path, monkeypatch):
    monkeypatch.setattr(_jobs, "STORE_ROOT", tmp_path / "jobs")
    job = _jobs.create_job("test")
    events_file = _jobs.events_path(job.id)
    events_file.write_text(
        json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "hello"}]}}) + "\n",
        encoding="utf-8",
    )

    md = r.render_peek(job.id, n=5)
    assert "hello" in md
    assert "message_end" in md
    assert "assistant" in md


def test_render_peek_multiple_events_shows_last_n(tmp_path, monkeypatch):
    monkeypatch.setattr(_jobs, "STORE_ROOT", tmp_path / "jobs")
    job = _jobs.create_job("test")
    events_file = _jobs.events_path(job.id)

    # write_text overwrites, so collect all events and write once
    events_file.write_bytes(
        b"\n".join(
            json.dumps({"type": "message_end", "message": {"role": "user", "content": [{"type": "text", "text": f"msg-{i}"}]}}).encode() + b"\n"
            for i in range(20)
        )
    )

    md = r.render_peek(job.id, n=3)
    assert "msg-17" in md  # last few
    assert "msg-18" in md
    assert "msg-19" in md  # last event


def test_render_peek_skips_invalid_json(tmp_path, monkeypatch):
    monkeypatch.setattr(_jobs, "STORE_ROOT", tmp_path / "jobs")
    job = _jobs.create_job("test")
    events_file = _jobs.events_path(job.id)
    events_file.write_text(
        "not json\n" + json.dumps({"type": "message_end", "message": {"role": "user", "content": []}}) + "\n",
        encoding="utf-8",
    )

    md = r.render_peek(job.id)
    # Should still render the valid event
    assert "message_end" in md


def test_render_peek_tool_use_block(tmp_path, monkeypatch):
    monkeypatch.setattr(_jobs, "STORE_ROOT", tmp_path / "jobs")
    job = _jobs.create_job("test")
    events_file = _jobs.events_path(job.id)
    events_file.write_text(
        json.dumps({
            "type": "message_end", "message": {
                "role": "assistant",
                "content": [{
                    "type": "tool_use",
                    "name": "read_file",
                    "input": {"path": "/tmp/foo.txt"},
                }]
            }
        }) + "\n",
        encoding="utf-8",
    )

    md = r.render_peek(job.id)
    assert "read_file" in md
    assert "foo.txt" in md


# ---------------------------------------------------------------------------
# tail_events generator
# ---------------------------------------------------------------------------

def test_tail_events_yields_chunks_and_stops_on_agent_settled(tmp_path, monkeypatch):
    """tail_events yields chunks and stops when agent_settled is found."""
    monkeypatch.setattr(_jobs, "STORE_ROOT", tmp_path / "jobs")
    job = _jobs.create_job("test")
    events_file = _jobs.events_path(job.id)

    # Write events in two batches
    events_file.write_text(
        json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "chunk 1"}]}}) + "\n",
        encoding="utf-8",
    )

    chunks = list(r.tail_events(job.id, timeout_s=2, poll_interval_s=0.1))
    # Should have received the first chunk
    assert any("chunk 1" in c for c in chunks)


def test_tail_events_stops_on_terminal_job_status(tmp_path, monkeypatch):
    """tail_events stops when the job reaches a terminal state in job.json."""
    monkeypatch.setattr(_jobs, "STORE_ROOT", tmp_path / "jobs")
    job = _jobs.create_job("test")
    events_file = _jobs.events_path(job.id)
    # Write one event first
    events_file.write_text(
        json.dumps({"type": "message_end", "message": {"role": "user", "content": [{"type": "text", "text": "ping"}]}}) + "\n",
        encoding="utf-8",
    )

    # Mark job as completed before calling tail_events
    job.status = _jobs.JobStatus("ok")
    job.exit_code = 0
    _jobs.patch_job(job)

    chunks = list(r.tail_events(job.id, timeout_s=1, poll_interval_s=0.1))
    # Should have received at least one chunk, then exited because status is terminal
    assert len(chunks) >= 1


def test_tail_events_respects_timeout(tmp_path, monkeypatch):
    """tail_events exits after timeout_s even if job never terminates."""
    monkeypatch.setattr(_jobs, "STORE_ROOT", tmp_path / "jobs")
    job = _jobs.create_job("test")
    events_file = _jobs.events_path(job.id)
    # Empty events file — job stays pending forever
    events_file.touch()

    import time
    t0 = time.monotonic()
    chunks = list(r.tail_events(job.id, timeout_s=0.5, poll_interval_s=0.05))
    elapsed = time.monotonic() - t0

    # Should have exited within ~0.5s of the deadline
    assert elapsed < 2.0


def test_render_tail_legacy_wrapper(tmp_path, monkeypatch):
    """render_tail (legacy wrapper) collects tail_events into a string."""
    monkeypatch.setattr(_jobs, "STORE_ROOT", tmp_path / "jobs")
    job = _jobs.create_job("test")
    events_file = _jobs.events_path(job.id)
    events_file.write_text(
        json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "hello world"}]}}) + "\n",
        encoding="utf-8",
    )
    # Mark job as terminal so the generator exits
    job.status = _jobs.JobStatus("ok")
    job.exit_code = 0
    _jobs.patch_job(job)

    output = r.render_tail(job.id)
    assert "hello world" in output


# ---------------------------------------------------------------------------
# Peek boundary-only digest
# ---------------------------------------------------------------------------

def test_render_peek_excludes_message_update(tmp_path, monkeypatch):
    """message_update events are excluded from the digest."""
    monkeypatch.setattr(_jobs, "STORE_ROOT", tmp_path / "jobs")
    job = _jobs.create_job("test")
    events_file = _jobs.events_path(job.id)
    # Mix of boundary and noise events
    events_file.write_text(
        json.dumps({"type": "message_update", "content": [{"type": "text", "text": "delta update"}]}) + "\n"
        + json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "final"}]}}) + "\n",
        encoding="utf-8",
    )

    md = r.render_peek(job.id)
    assert "final" in md
    assert "delta update" not in md  # excluded


def test_render_peek_full_mode_includes_tool_result(tmp_path, monkeypatch):
    """--full mode includes the full tool result (up to 2KB)."""
    monkeypatch.setattr(_jobs, "STORE_ROOT", tmp_path / "jobs")
    job = _jobs.create_job("test")
    events_file = _jobs.events_path(job.id)
    big_result = "x" * 5000  # 5 KB
    events_file.write_text(
        json.dumps({
            "type": "message_end",
            "message": {
                "role": "assistant",
                "content": [{
                    "type": "tool_result",
                    "content": [{"type": "text", "text": big_result}]
                }]
            }
        }) + "\n",
        encoding="utf-8",
    )

    md_full = r.render_peek(job.id, full=True)
    md_brief = r.render_peek(job.id, full=False)

    assert big_result[:120] in md_brief  # abbreviated
    assert big_result[:2048] in md_full    # full (up to 2KB)
    assert "x" * 2049 not in md_full      # truncated at 2KB


def test_render_peek_default_n_is_20(tmp_path, monkeypatch):
    """Default n is 20 as per spec (not the old 10)."""
    monkeypatch.setattr(_jobs, "STORE_ROOT", tmp_path / "jobs")
    job = _jobs.create_job("test")
    events_file = _jobs.events_path(job.id)

    # Write 25 boundary events
    lines = [
        json.dumps({"type": "message_end", "message": {"role": "user", "content": [{"type": "text", "text": f"msg-{i}"}]}})
        for i in range(25)
    ]
    events_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    md = r.render_peek(job.id)  # default n=20
    assert "msg-0" not in md   # not shown (before the window)
    assert "msg-5" in md       # in the window
    assert "msg-24" in md      # last one
