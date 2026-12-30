"""Tests for spawn.py: argv building, spawn with fake pi, batch, background."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from my_extensions.subagent import spawn as s
from my_extensions.subagent import models as m

from .helpers import real_shaped_stream, write_fake_pi


# ---------------------------------------------------------------------------
# _clamp
# ---------------------------------------------------------------------------

def test_clamp_defaults_to_fallback():
    assert s._clamp(None, 1, 10, 5) == 5
    assert s._clamp("bad", 1, 10, 5) == 5


def test_clamp_bounds():
    assert s._clamp(0, 1, 10, 5) == 1
    assert s._clamp(99, 1, 10, 5) == 10
    assert s._clamp(5, 1, 10, 5) == 5
    assert s._clamp(7, 1, 10, 5) == 7


# ---------------------------------------------------------------------------
# spawn_single: error cases
# ---------------------------------------------------------------------------

def test_spawn_single_pi_not_found(monkeypatch):
    """When pi is not on PATH, raise SpawnError."""
    # Must patch both module-level bindings: models.pi_which and spawn.pi_which
    # (spawn.py imports pi_which at module level).
    monkeypatch.setattr(m, "pi_which", lambda: None)
    monkeypatch.setattr(s, "pi_which", lambda: None)

    with pytest.raises(s.SpawnError) as exc_info:
        s.spawn_single("do thing")
    assert "not found" in str(exc_info.value).lower()


def test_spawn_single_background_creates_job(tmp_path, monkeypatch):
    """--background spawn creates a job record and returns job id."""
    # Use `cat` as a fake pi that immediately exits
    fake_pi = tmp_path / "fake_pi.sh"
    fake_pi.write_text(
        "#!/bin/bash\n"
        "cat > /dev/null\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_pi.chmod(0o755)

    def fake_spawn(argv, cwd, env, stdout=None, stderr=None):
        return subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    monkeypatch.setattr(s, "_spawn_background", lambda **kw: "s-test1")

    job_id = s.spawn_single(
        "test prompt",
        background=True,
        _pi_bin=str(fake_pi),
        _fetch_impl=fake_spawn,
    )
    assert job_id.startswith("s-")


def test_spawn_batch_size_cap(tmp_path, monkeypatch):
    """Batch > MAX_BATCH_SIZE raises SpawnError."""
    monkeypatch.setattr(m, "pi_which", lambda: str(tmp_path / "pi"))

    with pytest.raises(s.SpawnError) as exc_info:
        s.spawn_batch(["x"] * 33, _pi_bin=str(tmp_path / "pi"))
    assert "cap of 32" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Integration: run a real fake pi (sleep) and check exit codes
# ---------------------------------------------------------------------------

def test_spawn_sync_single_sleep_exits_zero(tmp_path, monkeypatch):
    """Using a fake pi, a quick exit with the completion marker → ok."""
    fake_pi = write_fake_pi(tmp_path / "pi", text="done")

    result = s.spawn_single(
        "test",
        timeout=5,
        background=False,
        _pi_bin=str(fake_pi),
    )

    assert result.yolo is True
    assert result.result.status == "ok"
    assert result.result.exit_code == 0
    # F-26: a sync spawn mints a job record too.
    assert result.job_id and result.job_id.startswith("s-")


def test_spawn_sync_single_sleep_exits_nonzero(tmp_path, monkeypatch):
    """Non-zero exit → failed."""
    fake_pi = tmp_path / "pi"
    fake_pi.write_text("#!/bin/bash\nexit 42\n", encoding="utf-8")
    fake_pi.chmod(0o755)

    result = s.spawn_single(
        "test",
        _pi_bin=str(fake_pi),
    )

    assert result.result.status == "failed"
    assert result.result.exit_code == 42


def test_spawn_sync_single_timeout_kills(tmp_path, monkeypatch):
    """Timeout → killed."""
    fake_pi = tmp_path / "pi"
    fake_pi.write_text("#!/bin/bash\nsleep 60\nexit 0\n", encoding="utf-8")
    fake_pi.chmod(0o755)

    result = s.spawn_single(
        "test",
        timeout=1,
        _pi_bin=str(fake_pi),
    )

    assert result.result.status == "killed"
    assert result.result.killed is True


def test_spawn_sync_single_stderr_captured(tmp_path, monkeypatch):
    """Stderr is captured in the result."""
    fake_pi = tmp_path / "pi"
    fake_pi.write_text(
        "#!/bin/bash\n"
        'echo \'{"type":"message","role":"assistant","content":[]}\' >&2\n'
        "exit 0\n",
        encoding="utf-8",
    )
    fake_pi.chmod(0o755)

    result = s.spawn_single("test", _pi_bin=str(fake_pi))

    assert 'type":"message"' in result.result.stderr


def test_spawn_sync_single_stdout_captured(tmp_path, monkeypatch):
    """Stdout (the events.jsonl) is captured in output."""
    fake_pi = tmp_path / "pi"
    fake_pi.write_text(
        "#!/bin/bash\n"
        'echo \'{"type":"message","role":"assistant","content":[{"type":"text","text":"hello"}]}\'\n'
        "exit 0\n",
        encoding="utf-8",
    )
    fake_pi.chmod(0o755)

    result = s.spawn_single("test", _pi_bin=str(fake_pi))

    assert "hello" in result.result.output


# ---------------------------------------------------------------------------
# Batch spawn
# ---------------------------------------------------------------------------

def test_spawn_batch_sequential_two_tasks(tmp_path, monkeypatch):
    """Two tasks, parallelism=1 → both run and results are ordered."""
    fake_pi = tmp_path / "pi"
    # Build the bash script without quote-nesting issues.
    bash_script = "#!/bin/bash\nprintf '%s\n' '{\\\"type\\\":\\\"message\\\",\\\"role\\\":\\\"assistant\\\",\\\"content\\\":[{\\\"type\\\":\\\"text\\\",\\\"text\\\":\\\"batch-ok\\\"}]}'\nexit 0\n"
    fake_pi.write_text(bash_script, encoding="utf-8")
    fake_pi.chmod(0o755)

    result = s.spawn_batch(
        ["first", "second"],
        parallelism=1,
        _pi_bin=str(fake_pi),
    )

    assert result.total == 2
    assert result.parallelism == 1
    assert len(result.results) == 2
    assert result.results[0].index == 0
    assert result.results[1].index == 1
    assert "batch-ok" in result.results[0].output
    assert "batch-ok" in result.results[1].output



def test_spawn_batch_parallelism_2(tmp_path, monkeypatch):
    """parallelism=2 → two tasks can run concurrently."""
    fake_pi = tmp_path / "pi"
    fake_pi.write_text(
        "#!/bin/bash\n"
        "sleep 0.1\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_pi.chmod(0o755)

    t0 = time.monotonic()
    result = s.spawn_batch(
        ["a", "b"],
        parallelism=2,
        _pi_bin=str(fake_pi),
    )
    elapsed = time.monotonic() - t0

    # Sequential would be ~0.2s; parallel should be ~0.1s
    assert elapsed < 0.18
    assert result.total == 2


def test_spawn_batch_on_failure_continue(tmp_path, monkeypatch):
    """on_failure=continue → all tasks run even if one fails."""
    call_count = [0]

    def fake_spawn(argv, cwd, env, stdout=None, stderr=None):
        call_count[0] += 1
        return subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    fake_pi = tmp_path / "pi"
    fake_pi.write_text(
        "#!/bin/bash\n"
        "exit 1\n",
        encoding="utf-8",
    )
    fake_pi.chmod(0o755)

    result = s.spawn_batch(
        ["a", "b", "c"],
        on_failure="continue",
        _pi_bin=str(fake_pi),
        _fetch_impl=fake_spawn,
    )

    assert call_count[0] == 3
    assert all(r.status == "failed" for r in result.results)


def test_spawn_batch_on_failure_abort(tmp_path, monkeypatch):
    """F-22: on_failure=abort actually stops the work that has not started.

    The audit noted the old test ("skipped" in statuses or "failed" in
    statuses) passed under either behaviour and did not pin the contract.
    This one asserts that the pending tasks never started.
    """
    call_count = [0]

    def fake_spawn(argv, cwd, env, stdout=None, stderr=None):
        call_count[0] += 1
        return subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    fake_pi = tmp_path / "pi"
    fake_pi.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
    fake_pi.chmod(0o755)

    result = s.spawn_batch(
        ["a", "b", "c"],
        on_failure="abort",
        _pi_bin=str(fake_pi),
        _fetch_impl=fake_spawn,
    )

    statuses = [r.status for r in result.results]
    assert "failed" in statuses
    assert "skipped" in statuses
    # The contract: only the first task was ever started.  The other two
    # were cancelled/skipped before they could spawn anything.
    assert call_count[0] == 1, f"expected 1 spawn, got {call_count[0]}"
    assert statuses.count("skipped") == 2


# ---------------------------------------------------------------------------
# Background spawn
# ---------------------------------------------------------------------------

def test_spawn_background_returns_job_id(tmp_path, monkeypatch):
    """Background spawn returns a s-... job id."""
    fake_pi = tmp_path / "pi"
    fake_pi.write_text(
        "#!/bin/bash\n"
        'echo \'{"type":"message","role":"assistant","content":[{"type":"text","text":"bg done"}]}\'\n'
        "exit 0\n",
        encoding="utf-8",
    )
    fake_pi.chmod(0o755)

    job_id = s.spawn_single(
        "bg test",
        background=True,
        _pi_bin=str(fake_pi),
    )

    assert job_id.startswith("s-")
    assert len(job_id) == 7


def test_spawn_background_creates_job_record(tmp_path, monkeypatch):
    """Background spawn writes a job record to the store."""
    from my_extensions.subagent import jobs as _jobs

    fake_pi = tmp_path / "pi"
    fake_pi.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    fake_pi.chmod(0o755)

    job_id = s.spawn_single(
        "bg test record",
        background=True,
        _pi_bin=str(fake_pi),
    )

    job = _jobs.read_job(job_id)
    assert job is not None
    assert job.prompt == "bg test record"
    assert job.status.value in ("pending", "running")


def test_spawn_background_stores_pid(tmp_path, monkeypatch):
    """Background job has a recorded PID."""
    from my_extensions.subagent import jobs as _jobs

    fake_pi = tmp_path / "pi"
    fake_pi.write_text("#!/bin/bash\nsleep 60\nexit 0\n", encoding="utf-8")
    fake_pi.chmod(0o755)

    job_id = s.spawn_single(
        "bg pid test",
        background=True,
        _pi_bin=str(fake_pi),
    )

    job = _jobs.read_job(job_id)
    assert job is not None
    assert job.pid is not None
    assert job.pid > 0


def test_spawn_background_child_lives_after_cli(tmp_path, monkeypatch):
    """The background child is still running after the spawning function returns."""
    from my_extensions.subagent import jobs as _jobs

    fake_pi = tmp_path / "pi"
    fake_pi.write_text("#!/bin/bash\nsleep 30\nexit 0\n", encoding="utf-8")
    fake_pi.chmod(0o755)

    job_id = s.spawn_single(
        "bg child test",
        background=True,
        _pi_bin=str(fake_pi),
    )

    job = _jobs.read_job(job_id)
    liveness = _jobs.check_liveness(job)
    assert liveness == "live"

    # Clean up: kill the child
    s.kill_job(job_id)


# ---------------------------------------------------------------------------
# Kill
# ---------------------------------------------------------------------------

def test_kill_job_sends_sigterm(tmp_path, monkeypatch):
    """kill_job terminates the process group and verifies the death."""
    from my_extensions.subagent import jobs as _jobs

    # Use a Python script that exits 0 on SIGTERM.
    fake_pi = tmp_path / "pi"
    fake_pi.write_text(
        "#!/usr/bin/env python3\n"
        "import signal, time\n"
        "signal.signal(signal.SIGTERM, lambda *a: exit(0))\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    fake_pi.chmod(0o755)

    job_id = s.spawn_single(
        "kill test",
        background=True,
        _pi_bin=str(fake_pi),
    )

    job = _jobs.read_job(job_id)
    assert job is not None
    assert job.pgrp is not None

    outcome = s.kill_job(job_id)
    assert outcome == "killed", f"expected 'killed', got {outcome!r}"

    # The death is verified: the process is gone.
    liveness = _jobs.check_liveness(_jobs.read_job(job_id))
    assert liveness in ("dead", "unknown"), f"expected dead/unknown, got {liveness}"


def test_kill_nonexistent_job_returns_not_found(tmp_path, monkeypatch):
    assert s.kill_job("s-nonexist") == "not-found"


# ---------------------------------------------------------------------------
# yolo env injection
# ---------------------------------------------------------------------------

def test_yolo_injects_permission_env(tmp_path, monkeypatch):
    """When yolo=True, PI_PERMISSION_AUTO=1 is in the child env."""
    captured_env: dict = {}

    def capture_spawn(argv, cwd, env, stdout=None, stderr=None):
        captured_env.update(env)
        return subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    fake_pi = tmp_path / "pi"
    fake_pi.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    fake_pi.chmod(0o755)

    s.spawn_single("test", yolo=True, _pi_bin=str(fake_pi), _fetch_impl=capture_spawn)

    assert captured_env.get("PI_PERMISSION_AUTO") == "1"


def test_no_yolo_does_not_inject(tmp_path, monkeypatch):
    captured_env: dict = {}

    def capture_spawn(argv, cwd, env, stdout=None, stderr=None):
        captured_env.update(env)
        return subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    fake_pi = tmp_path / "pi"
    fake_pi.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    fake_pi.chmod(0o755)

    s.spawn_single("test", yolo=False, _pi_bin=str(fake_pi), _fetch_impl=capture_spawn)

    assert "PI_PERMISSION_AUTO" not in captured_env


# ---------------------------------------------------------------------------
# Model resolution flows into spawn
# ---------------------------------------------------------------------------

def test_spawn_single_with_model_catalog(tmp_path, monkeypatch):
    """When a catalog exists, model flags are passed to the subprocess."""
    captured_argv: list = []

    def capture_spawn(argv, cwd, env, stdout=None, stderr=None):
        captured_argv.extend(argv)
        return subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    # Set up catalog
    cat_dir = tmp_path / ".pi" / "subagent"
    cat_dir.mkdir(parents=True)
    cat_file = cat_dir / "models.yaml"
    cat_file.write_text(
        "default: fast\n"
        "models:\n"
        "  fast:\n"
        "    provider: openai\n"
        "    model: gpt-4o-mini\n"
        "    thinking: low\n",
        encoding="utf-8",
    )

    fake_pi = tmp_path / "pi"
    fake_pi.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    fake_pi.chmod(0o755)

    # Catalog resolution is keyed on the dispatching cwd (the process
    # cwd), not on --cwd: chdir into the workspace that carries the catalog.
    monkeypatch.chdir(tmp_path)
    s.spawn_single(
        "test model",
        model="fast",
        cwd=str(tmp_path),
        _pi_bin=str(fake_pi),
        _fetch_impl=capture_spawn,
    )

    assert "--model" in captured_argv
    assert "gpt-4o-mini" in captured_argv
    assert "--provider" in captured_argv
    assert "openai" in captured_argv
    assert "--thinking" in captured_argv
    assert "low" in captured_argv
