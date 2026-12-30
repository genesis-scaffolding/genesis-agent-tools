"""Phase 2 lifecycle tests for the subagent CLI.

Covers the audit items implemented in Phase 2:

  F-08  sync timeout kills the whole process group (no leaked tree)
  F-09  kill escalates SIGTERM → grace → SIGKILL and verifies the death
  F-10  kill refuses to signal a dead / unverifiable pid
  F-07  background --timeout is enforced lazily (in patch_exit)
  F-26  sync spawn mints a job record and a session id
  F-27  sync spawn judges the outcome with the shared classifier
  F-22  --on-failure abort really stops the work that has not started
  F-19  the TTL sweep also runs from create_job
  F-32  the orphan warning says what "orphaned" actually means
  F-34  peek / tail heal a stale record
  F-37  tail completion detection parses the events (no substring grep)
  F-33  tail --timeout 0 performs exactly one read
  F-31  --json shapes for list / status / result / spawn
  F-11  a missing start_time means "unknown", not "live"
  F-12  os.getpgid is guarded (degrade to pid-only signalling)
  F-14  the boot id is stored and a host reboot is labelled
  F-15  the events file is bounded in bytes
  F-23  per-task duration_ms is measured
  F-25  a background batch honours --parallelism
  F-35  `models --all` does not use an unquoted os.system
  F-36  `result` does not print "(waited 0s)"
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from my_extensions.subagent import cli as c
from my_extensions.subagent import jobs as j
from my_extensions.subagent import proc as p
from my_extensions.subagent import render as r
from my_extensions.subagent import spawn as s

from .helpers import write_fake_pi


@pytest.fixture(autouse=True)
def fake_store_home(tmp_path, monkeypatch):
    """Point STORE_ROOT at a temp dir for all tests."""
    fake_root = tmp_path / "subagent-jobs"
    monkeypatch.setattr(j, "STORE_ROOT", fake_root)
    return fake_root


runner = CliRunner()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _live_job(prompt: str = "live", *, timeout=None) -> tuple[j.Job, subprocess.Popen]:
    """A job record whose child is genuinely running."""
    proc = subprocess.Popen(
        ["sleep", "30"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    job = j.create_job(prompt, timeout=timeout)
    job.pid = proc.pid
    job.pgrp = os.getpgid(proc.pid)
    job.start_time = j.read_proc_start_time(proc.pid)
    job.status = j.JobStatus("running")
    j.patch_job(job)
    return job, proc


def _cleanup(proc: subprocess.Popen) -> None:
    try:
        proc.kill()
        proc.wait(timeout=5)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# F-08 — the sync timeout kills the whole process group
# ---------------------------------------------------------------------------

def test_f08_sync_timeout_kills_the_whole_group(tmp_path, monkeypatch):
    """A grandchild that ignores SIGTERM is killed with the group."""
    monkeypatch.setattr(p, "KILL_GRACE_S", 0.5)

    pidfile = tmp_path / "grandchild.pid"
    fake_pi = tmp_path / "pi"
    fake_pi.write_text(
        "#!/bin/bash\n"
        # The grandchild stays in *our* process group but ignores SIGTERM.
        "bash -c 'trap \"\" TERM; sleep 30' &\n"
        f"echo $! > {pidfile}\n"
        "sleep 30\n",
        encoding="utf-8",
    )
    fake_pi.chmod(0o755)

    result = s.spawn_single("group kill test", timeout=1, _pi_bin=str(fake_pi))

    assert result.result.status == "killed"
    assert result.result.killed is True

    assert pidfile.is_file(), "the fake pi never recorded its grandchild"
    grandchild = int(pidfile.read_text().strip())

    # The grandchild must be gone: SIGTERM alone would not have done it
    # (it ignores SIGTERM) — the escalation to SIGKILL did.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and p.pid_alive(grandchild):
        time.sleep(0.05)
    assert not p.pid_alive(grandchild), "the grandchild survived the timeout"


def test_f08_group_kill_helper_escalates_to_sigkill(tmp_path, monkeypatch):
    """terminate_group escalates when SIGTERM is ignored."""
    monkeypatch.setattr(p, "KILL_GRACE_S", 0.3)

    proc = subprocess.Popen(
        [
            "python3",
            "-c",
            "import signal, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "time.sleep(60)\n",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        pgid = os.getpgid(proc.pid)
        outcome = p.terminate_group(proc.pid, pgid)
        assert outcome == "killed"
        assert not p.pid_alive(proc.pid)
    finally:
        _cleanup(proc)


def test_f08_getpgid_failure_degrades_to_pid_only(tmp_path, monkeypatch):
    """F-12: a failing os.getpgid degrades to signalling the pid alone."""
    monkeypatch.setattr(p, "safe_getpgid", lambda pid: None)

    proc = subprocess.Popen(
        ["sleep", "30"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        outcome = p.terminate_group(proc.pid, None)
        assert outcome == "killed"
        assert not p.pid_alive(proc.pid)
    finally:
        _cleanup(proc)


# ---------------------------------------------------------------------------
# F-09 / F-10 — kill is guarded, escalating and verified
# ---------------------------------------------------------------------------

def test_f09_kill_on_dead_pid_signals_nothing(tmp_path, monkeypatch):
    """A dead pid is never signalled; the outcome is 'already gone'."""
    job = j.create_job("dead")
    job.pid = 99999  # not a live pid
    job.start_time = 1.0
    job.status = j.JobStatus("running")
    j.patch_job(job)

    signals: list = []
    monkeypatch.setattr(p.os, "killpg", lambda *a: signals.append(("killpg", a)))
    monkeypatch.setattr(p.os, "kill", lambda *a: signals.append(("kill", a)))

    assert s.kill_job(job.id) == "already-gone"
    assert signals == [], f"a dead pid must not be signalled, got {signals}"


def test_f09_kill_escalates_when_sigterm_is_ignored(tmp_path, monkeypatch):
    """A child that ignores SIGTERM is killed by the escalation."""
    monkeypatch.setattr(p, "KILL_GRACE_S", 0.3)

    fake_pi = tmp_path / "pi"
    fake_pi.write_text(
        "#!/usr/bin/env python3\n"
        "import signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    fake_pi.chmod(0o755)

    job_id = s.spawn_single("stubborn", background=True, _pi_bin=str(fake_pi))
    try:
        outcome = s.kill_job(job_id)
        assert outcome == "killed"
        job = j.read_job(job_id)
        assert job.status.value == "killed"
        assert job.reason == "killed"
    finally:
        s.kill_job(job_id)


def test_f10_kill_refuses_an_unverifiable_pid(tmp_path, monkeypatch):
    """F-11: without a recorded start_time the pid cannot be verified."""
    job, proc = _live_job("unverifiable")
    job.start_time = None  # the PID-reuse guard is disabled
    j.patch_job(job)

    signals: list = []
    monkeypatch.setattr(p.os, "killpg", lambda *a: signals.append(("killpg", a)))
    monkeypatch.setattr(p.os, "kill", lambda *a: signals.append(("kill", a)))

    try:
        assert s.kill_job(job.id) == "unverifiable"
        assert signals == [], "an unverifiable pid must not be signalled"
    finally:
        _cleanup(proc)


def test_f11_missing_start_time_is_unknown_not_live(tmp_path):
    """A live pid with no recorded start_time reads as 'unknown'."""
    job, proc = _live_job("no start time")
    job.start_time = None
    j.patch_job(job)
    try:
        assert j.check_liveness(job) == "unknown"
    finally:
        _cleanup(proc)


def test_f09_cli_kill_renders_the_outcomes(tmp_path):
    """`subagent kill` reports each outcome distinctly."""
    job = j.create_job("dead one")
    job.pid = 99999
    job.start_time = 1.0
    j.patch_job(job)

    result = runner.invoke(c.app, ["kill", job.id])
    assert result.exit_code == 0
    assert "already gone" in result.output

    result = runner.invoke(c.app, ["kill", "s-nosuchjob"])
    assert result.exit_code == 1
    assert "not found" in result.output


# ---------------------------------------------------------------------------
# F-07 — lazy timeout enforcement
# ---------------------------------------------------------------------------

def test_f07_patch_exit_enforces_the_background_timeout(tmp_path, monkeypatch):
    """A running job past its deadline is killed by the next store pass."""
    monkeypatch.setattr(p, "KILL_GRACE_S", 0.3)

    job, proc = _live_job("will time out", timeout=1)
    # Pretend the deadline passed long ago.
    job.spawn_time = time.time() - 3600
    j.patch_job(job)

    updated = j.patch_exit(j.read_job(job.id))

    assert updated.status.value == "killed"
    assert updated.reason == "timeout"
    assert updated.exit_recorded is True

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and p.pid_alive(proc.pid):
        time.sleep(0.05)
    assert not p.pid_alive(proc.pid), "the timed-out job is still running"


def test_f07_list_triggers_the_lazy_timeout(tmp_path, monkeypatch):
    """`subagent list` is a store-touching command → it enforces the bound."""
    monkeypatch.setattr(p, "KILL_GRACE_S", 0.3)

    job, proc = _live_job("will time out in list", timeout=1)
    job.spawn_time = time.time() - 3600
    j.patch_job(job)

    try:
        runner.invoke(c.app, ["list"])
        updated = j.read_job(job.id)
        assert updated.status.value == "killed"
        assert updated.reason == "timeout"
    finally:
        _cleanup(proc)


def test_f07_a_job_inside_its_timeout_is_not_touched(tmp_path):
    """A job that is still inside its deadline is left alone."""
    job, proc = _live_job("not yet", timeout=3600)
    try:
        updated = j.patch_exit(j.read_job(job.id))
        assert updated.status.value == "running"
    finally:
        _cleanup(proc)


# ---------------------------------------------------------------------------
# F-26 / F-27 — sync spawn mints a record and shares the classifier
# ---------------------------------------------------------------------------

def test_f26_sync_spawn_creates_a_job_record_with_a_session_id(tmp_path):
    """The sync path mints a job record and passes it as the pi session id."""
    captured: dict = {}

    def fake_spawn(argv, cwd, env, stdout=None, stderr=None):
        captured["argv"] = list(argv)
        return subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=stdout if stdout is not None else subprocess.PIPE,
            stderr=stderr if stderr is not None else subprocess.PIPE,
        )

    fake_pi = write_fake_pi(tmp_path / "pi", text="the answer")

    result = s.spawn_single("sync record", _pi_bin=str(fake_pi), _fetch_impl=fake_spawn)

    job_id = result.job_id
    assert job_id and job_id.startswith("s-")

    job = j.read_job(job_id)
    assert job is not None
    assert job.prompt == "sync record"
    assert job.status.value == "ok"
    assert job.exit_recorded is True
    assert job.final_answer == "the answer"
    # The job id *is* the pi session id.
    assert "--session-id" in captured["argv"]
    assert captured["argv"][captured["argv"].index("--session-id") + 1] == job_id
    # The events landed on disk (not only in memory).
    assert j.events_path(job_id).is_file()
    assert "agent_settled" in j.events_path(job_id).read_text(encoding="utf-8")


def test_f27_sync_without_the_marker_is_incomplete(tmp_path):
    """A sync run that never settled is 'incomplete', never 'ok'."""
    fake_pi = tmp_path / "pi"
    fake_pi.write_text(
        "#!/bin/bash\n"
        'printf \'%s\\n\' \'{"type":"message_end","message":{"role":"assistant",'
        '"content":[{"type":"text","text":"half a thought"}]}}\'\n'
        "exit 0\n",
        encoding="utf-8",
    )
    fake_pi.chmod(0o755)

    result = s.spawn_single("no marker", _pi_bin=str(fake_pi))

    assert result.result.status == "incomplete"
    assert result.result.final_answer == "half a thought"
    job = j.read_job(result.job_id)
    assert job.status.value == "incomplete"


def test_f27_sync_failure_is_failed(tmp_path):
    """A sync run that exits non-zero is 'failed'."""
    fake_pi = write_fake_pi(tmp_path / "pi", text="boom", exit_code=3)
    result = s.spawn_single("fails", _pi_bin=str(fake_pi))
    assert result.result.status == "failed"
    assert result.result.exit_code == 3
    job = j.read_job(result.job_id)
    assert job.status.value == "failed"


def test_f26_cli_sync_spawn_prints_the_job_id(tmp_path, monkeypatch):
    """The sync output carries the job id, so the run is addressable."""
    fake_pi = write_fake_pi(tmp_path / "pi", text="hi")
    monkeypatch.setattr(s, "pi_which", lambda: str(fake_pi))

    result = runner.invoke(c.app, ["spawn", "--prompt", "do it"])
    assert result.exit_code == 0
    assert "Job ID" in result.output
    assert "s-" in result.output


# ---------------------------------------------------------------------------
# F-22 — abort really aborts
# ---------------------------------------------------------------------------

def test_f22_abort_prevents_pending_tasks_from_starting(tmp_path):
    """With parallelism 2, the third task never starts."""
    fake_pi = tmp_path / "pi"
    fake_pi.write_text(
        "#!/bin/bash\n"
        'if [ "$2" = "fail" ]; then exit 1; fi\n'
        "sleep 5\n",
        encoding="utf-8",
    )
    fake_pi.chmod(0o755)

    started: list[str] = []
    lock = threading.Lock()

    def fake_spawn(argv, cwd, env, stdout=None, stderr=None):
        prompt = argv[argv.index("-p") + 1]
        with lock:
            started.append(prompt)
        return subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    result = s.spawn_batch(
        ["fail", "slow", "later"],
        parallelism=2,
        on_failure="abort",
        _pi_bin=str(fake_pi),
        _fetch_impl=fake_spawn,
    )

    by_prompt = {r.prompt: r for r in result.results}
    assert by_prompt["fail"].status == "failed"
    # The third task never started.
    assert "later" not in started
    assert by_prompt["later"].status == "skipped"
    # The running sibling was killed, not left to finish.
    assert by_prompt["slow"].status in ("killed", "failed", "skipped")


# ---------------------------------------------------------------------------
# F-33 / F-34 / F-37 — the polling path
# ---------------------------------------------------------------------------

def test_f33_tail_timeout_zero_reads_once(tmp_path):
    """`tail --timeout 0` performs exactly one read."""
    job = j.create_job("tail once")
    j.events_path(job.id).write_text(
        json.dumps({"type": "message_end", "message": {"role": "assistant", "content": []}}) + "\n",
        encoding="utf-8",
    )

    chunks = list(r.tail_events(job.id, timeout_s=0))
    assert len(chunks) == 1
    assert "message_end" in chunks[0]


def test_f37_tail_ignores_a_substring_mention_of_agent_settled(tmp_path):
    """A tool payload that merely mentions the marker does not end the tail."""
    job, proc = _live_job("tail substring")

    mention = json.dumps({
        "type": "tool_execution_end",
        "toolCallId": "t1",
        "result": {"output": "the string agent_settled appears in this payload"},
    })
    sentinel = json.dumps({"type": "turn_end"})
    j.events_path(job.id).write_text(mention + "\n", encoding="utf-8")

    def append_later():
        time.sleep(0.2)
        with j.events_path(job.id).open("a", encoding="utf-8") as fh:
            fh.write(sentinel + "\n")

    thread = threading.Thread(target=append_later, daemon=True)
    thread.start()
    try:
        text = "".join(r.tail_events(job.id, timeout_s=3.0))
    finally:
        thread.join(timeout=5)
        _cleanup(proc)

    assert "agent_settled" in text
    assert "turn_end" in text, "the tail stopped early on a substring match"


def test_f34_peek_heals_a_stale_record(tmp_path):
    """`peek` is the recommended polling command → it repairs the record."""
    job = j.create_job("stale")
    job.pid = 99999  # dead
    job.start_time = 1.0
    job.status = j.JobStatus("running")
    j.patch_job(job)
    j.events_path(job.id).write_text(
        json.dumps({
            "type": "message_end",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "partial"}]},
        }) + "\n",
        encoding="utf-8",
    )

    result = runner.invoke(c.app, ["peek", job.id])
    assert result.exit_code == 0

    healed = j.read_job(job.id)
    assert healed.status.value == "incomplete"


def test_f34_tail_heals_a_stale_record(tmp_path):
    """`tail` also repairs the record while it polls."""
    job = j.create_job("stale tail")
    job.pid = 99999
    job.start_time = 1.0
    job.status = j.JobStatus("running")
    j.patch_job(job)
    j.events_path(job.id).write_text(
        json.dumps({"type": "turn_start"}) + "\n", encoding="utf-8"
    )

    list(r.tail_events(job.id, timeout_s=0.5))

    healed = j.read_job(job.id)
    assert healed.status.value == "failed"


# ---------------------------------------------------------------------------
# F-15 — byte-bounded events file
# ---------------------------------------------------------------------------

def test_f15_truncation_is_bounded_in_bytes(tmp_path):
    """A >2 MB events file is truncated to the byte cap."""
    job = j.create_job("big events")
    events_file = j.events_path(job.id)

    boundary = json.dumps({
        "type": "message_end",
        "message": {"role": "assistant", "content": [{"type": "text", "text": "b"}]},
    })
    huge_delta = json.dumps({
        "type": "message_update",
        "message": {"role": "assistant", "content": [{"type": "text", "text": "x" * 3_000_000}]},
    })
    events_file.write_text(
        boundary + "\n" + huge_delta + "\n"
        + json.dumps({"type": "agent_settled"}) + "\n",
        encoding="utf-8",
    )
    assert events_file.stat().st_size > j.MAX_EVENTS_FILE_BYTES

    assert j.truncate_events_file(job.id) is True

    size = events_file.stat().st_size
    assert size <= j.MAX_EVENTS_FILE_BYTES, f"events file is still {size} bytes"
    # The completion marker survives.
    assert "agent_settled" in events_file.read_text(encoding="utf-8")


def test_f15_small_files_are_left_alone(tmp_path):
    """A small events file is not rewritten."""
    job = j.create_job("small events")
    events_file = j.events_path(job.id)
    events_file.write_text(
        json.dumps({"type": "agent_settled"}) + "\n", encoding="utf-8"
    )
    before = events_file.read_bytes()
    assert j.truncate_events_file(job.id) is False
    assert events_file.read_bytes() == before


# ---------------------------------------------------------------------------
# F-31 — --json
# ---------------------------------------------------------------------------

def test_f31_list_json_shape(tmp_path):
    """`list --json` emits a stable machine-readable shape."""
    job = j.create_job("json list")
    job.status = j.JobStatus("ok")
    job.exit_code = 0
    j.patch_job(job)

    result = runner.invoke(c.app, ["list", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert set(payload) == {"jobs", "orphaned", "quarantined", "pending_callbacks"}
    assert payload["jobs"]
    assert payload["pending_callbacks"] == []
    entry = payload["jobs"][0]
    for key in ("id", "status", "model", "prompt", "elapsed_s", "pid",
                "exit_code", "final_answer", "reason", "boot_id"):
        assert key in entry


def test_f31_status_json_shape(tmp_path):
    """`status --json` emits a stable machine-readable shape."""
    job = j.create_job("json status")
    job.status = j.JobStatus("ok")
    job.exit_code = 0
    j.patch_job(job)

    result = runner.invoke(c.app, ["status", job.id, "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["id"] == job.id
    assert payload["status"] == "ok"
    assert payload["exit_code"] == 0
    assert "stderr" in payload


def test_f31_result_json_shape(tmp_path):
    """`result --json` emits a stable machine-readable shape."""
    job = j.create_job("json result")
    job.status = j.JobStatus("ok")
    job.exit_code = 0
    job.final_answer = "the answer"
    job.exit_recorded = True
    j.patch_job(job)

    result = runner.invoke(c.app, ["result", job.id, "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["id"] == job.id
    assert payload["status"] == "ok"
    assert payload["final_answer"] == "the answer"
    assert payload["waited_s"] == 0


def test_f31_spawn_json_shape(tmp_path, monkeypatch):
    """`spawn --json` reports the job id and the outcome."""
    fake_pi = write_fake_pi(tmp_path / "pi", text="json answer")
    monkeypatch.setattr(s, "pi_which", lambda: str(fake_pi))

    result = runner.invoke(c.app, ["spawn", "--prompt", "do it", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["job_id"].startswith("s-")
    assert payload["status"] == "ok"
    assert payload["final_answer"] == "json answer"


# ---------------------------------------------------------------------------
# F-32 — the orphan warning
# ---------------------------------------------------------------------------

def test_f32_orphan_warning_is_not_backwards(tmp_path):
    """'orphaned' means the pid is verified gone — the warning says so."""
    job = j.create_job("orphan")
    job.pid = 99999
    job.start_time = 1.0
    job.status = j.JobStatus("running")
    j.patch_job(job)

    result = runner.invoke(c.app, ["list"])
    assert result.exit_code == 0
    assert "verified" in result.output
    assert "may still be running" not in result.output


def test_f32_orphans_are_counted_before_the_limit(tmp_path):
    """The orphan count is not truncated away by --limit."""
    for i in range(3):
        job = j.create_job(f"orphan {i}")
        job.pid = 99999
        job.start_time = 1.0
        job.status = j.JobStatus("running")
        j.patch_job(job)

    result = runner.invoke(c.app, ["list", "--limit", "1"])
    assert result.exit_code == 0
    assert "3 orphaned job(s)" in result.output


# ---------------------------------------------------------------------------
# F-19 — the sweep runs from create_job too
# ---------------------------------------------------------------------------

def test_f19_create_job_sweeps_old_records(tmp_path):
    """create_job honours the TTL sweep, as its docstring promises."""
    old = j.create_job("old terminal")
    old.status = j.JobStatus("ok")
    old.exit_code = 0
    old.spawn_time = time.time() - (30 * 86400)
    j.patch_job(old)

    j.create_job("new job")

    assert not j._job_dir(old.id).exists(), "the old record was not swept"


# ---------------------------------------------------------------------------
# F-14 — boot identity
# ---------------------------------------------------------------------------

def test_f14_boot_id_is_stored(tmp_path):
    """The spawn records the host's boot id."""
    fake_pi = write_fake_pi(tmp_path / "pi", text="x")
    result = s.spawn_single("boot id", _pi_bin=str(fake_pi))
    job = j.read_job(result.job_id)
    assert job.boot_id == p.read_boot_id()


def test_f14_host_reboot_is_labelled(tmp_path):
    """A recorded pid from another boot is labelled 'host_rebooted'."""
    job = j.create_job("old boot")
    job.pid = 99999
    job.start_time = 1.0
    job.boot_id = "00000000-0000-0000-0000-000000000000"
    job.status = j.JobStatus("running")
    j.patch_job(job)

    updated = j.patch_exit(j.read_job(job.id))
    assert updated.reason == "host_rebooted"


# ---------------------------------------------------------------------------
# F-23 — real durations
# ---------------------------------------------------------------------------

def test_f23_batch_reports_real_durations(tmp_path):
    """Per-task duration_ms is measured, not hardcoded to 0."""
    fake_pi = tmp_path / "pi"
    fake_pi.write_text(
        "#!/bin/bash\n"
        "sleep 0.3\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_pi.chmod(0o755)

    result = s.spawn_batch(["a", "b"], parallelism=2, _pi_bin=str(fake_pi))
    durations = [r.duration_ms for r in result.results]
    assert all(d > 100 for d in durations), f"durations were {durations}"


# ---------------------------------------------------------------------------
# F-25 — background batch honours --parallelism
# ---------------------------------------------------------------------------

def test_f25_background_batch_honours_parallelism(tmp_path):
    """A background batch spawns its jobs concurrently."""
    fake_pi = tmp_path / "pi"
    fake_pi.write_text(
        "#!/bin/bash\n"
        "sleep 0.6\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_pi.chmod(0o755)

    t0 = time.monotonic()
    job_ids = s.spawn_batch(
        ["a", "b", "c"], parallelism=3, background=True, _pi_bin=str(fake_pi)
    )
    elapsed = time.monotonic() - t0

    assert len(job_ids) == 3
    assert all(jid.startswith("s-") for jid in job_ids)
    # Serial would be ~1.8 s; concurrent is ~0.6 s.
    assert elapsed < 1.4, f"background batch looks serial ({elapsed:.2f}s)"

    for jid in job_ids:
        s.kill_job(jid)


# ---------------------------------------------------------------------------
# F-35 / F-36 — small cleanups
# ---------------------------------------------------------------------------

def test_f35_models_all_does_not_use_os_system(tmp_path, monkeypatch):
    """`models --all` runs pi through subprocess.run, with a timeout."""
    fake_pi = tmp_path / "pi"
    fake_pi.write_text(
        "#!/bin/bash\n"
        "echo 'model-a'\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_pi.chmod(0o755)

    cat_dir = tmp_path / ".pi" / "subagent"
    cat_dir.mkdir(parents=True)
    (cat_dir / "models.yaml").write_text(
        "default: fast\nmodels:\n  fast:\n    provider: openai\n    model: gpt-4o-mini\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(c._models, "pi_which", lambda: str(fake_pi))

    def boom(*args, **kwargs):
        raise AssertionError("os.system must not be used")

    monkeypatch.setattr("os.system", boom)

    result = runner.invoke(c.app, ["models", "--all", "--cwd", str(tmp_path)])
    assert result.exit_code == 0
    assert "model-a" in result.output


def test_f36_result_does_not_say_waited_zero(tmp_path):
    """A job that was already finished does not print '(waited 0s)'."""
    job = j.create_job("finished")
    job.status = j.JobStatus("ok")
    job.exit_code = 0
    job.exit_recorded = True
    j.patch_job(job)

    result = runner.invoke(c.app, ["result", job.id])
    assert result.exit_code == 0
    assert "(waited 0s)" not in result.output


# ---------------------------------------------------------------------------
# The timeout default (product decision, 2026-10-23)
# ---------------------------------------------------------------------------

def test_timeout_default_is_none_not_600():
    """There is no default timeout: omitting --timeout means "no timeout"."""
    assert s._normalize_timeout(None) is None
    # The old 600 s default (and its 1800 s cap) are gone.
    assert not hasattr(s, "DEFAULT_TIMEOUT_S")
    assert not hasattr(s, "MAX_TIMEOUT_S")


def test_timeout_normalisation_honours_an_explicit_value():
    """An explicit timeout is honoured exactly — there is no upper cap."""
    assert s._normalize_timeout(60) == 60
    assert s._normalize_timeout(7200) == 7200
    assert s._normalize_timeout(100000) == 100000
    # A floor of 1 s: a zero/negative timeout would mean "kill immediately".
    assert s._normalize_timeout(0) == 1
    assert s._normalize_timeout(-5) == 1


def test_spawn_without_a_timeout_records_no_timeout(tmp_path):
    """A spawn without --timeout stores timeout=None on the job record."""
    fake_pi = write_fake_pi(tmp_path / "pi", text="no ceiling")
    result = s.spawn_single("unbounded", _pi_bin=str(fake_pi))

    job = j.read_job(result.job_id)
    assert job is not None
    assert job.timeout is None
    assert result.timeout_seconds is None
    assert result.result.status == "ok"


def test_spawn_with_a_timeout_records_it(tmp_path):
    """An explicit --timeout is stored on the job record."""
    fake_pi = write_fake_pi(tmp_path / "pi", text="bounded")
    result = s.spawn_single("bounded", timeout=42, _pi_bin=str(fake_pi))

    job = j.read_job(result.job_id)
    assert job is not None
    assert job.timeout == 42
    assert result.timeout_seconds == 42


def test_a_job_without_a_timeout_is_never_killed_by_the_lazy_path(tmp_path):
    """F-07 + no default: a job with timeout=None is left alone, however old."""
    job, proc = _live_job("unbounded job")   # no timeout at all
    job.spawn_time = time.time() - 3600
    j.patch_job(job)

    try:
        updated = j.patch_exit(j.read_job(job.id))
        assert updated.status.value == "running", "a job with no timeout was killed"
        assert updated.reason is None
        assert p.pid_alive(proc.pid), "the unbounded job's process was killed"
    finally:
        _cleanup(proc)


def test_cli_spawn_without_timeout_has_no_default(tmp_path, monkeypatch):
    """The CLI does not inject a default timeout either."""
    fake_pi = write_fake_pi(tmp_path / "pi", text="hi")
    monkeypatch.setattr(s, "pi_which", lambda: str(fake_pi))

    result = runner.invoke(c.app, ["spawn", "--prompt", "do it", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.output)
    job = j.read_job(payload["job_id"])
    assert job.timeout is None


def test_render_shows_no_timeout_as_unbounded():
    """The rendering says "none (unbounded)" rather than a fake number."""
    from my_extensions.subagent.spawn import SingleResult, TaskResult

    result = SingleResult(
        yolo=True,
        timeout_seconds=None,
        result=TaskResult(
            index=0, prompt="x", status="ok", exit_code=0,
            killed=False, duration_ms=1, output="", stderr="",
        ),
    )
    md = r.render_single(result)
    assert "none (unbounded)" in md


def test_f07_status_triggers_the_lazy_timeout(tmp_path, monkeypatch):
    """`subagent status` is a store-touching command → it enforces the bound."""
    monkeypatch.setattr(p, "KILL_GRACE_S", 0.3)

    job, proc = _live_job("will time out on status", timeout=1)
    job.spawn_time = time.time() - 3600
    j.patch_job(job)

    try:
        result = runner.invoke(c.app, ["status", job.id])
        assert result.exit_code == 0
        updated = j.read_job(job.id)
        assert updated.status.value == "killed"
        assert updated.reason == "timeout"
    finally:
        _cleanup(proc)


def test_a_signal_exit_code_is_reported_as_killed(tmp_path):
    """A child terminated by a signal is 'killed', not 'failed'."""
    fake_pi = tmp_path / "pi"
    fake_pi.write_text(
        "#!/usr/bin/env python3\n"
        "import os, signal\n"
        "os.kill(os.getpid(), signal.SIGKILL)\n",
        encoding="utf-8",
    )
    fake_pi.chmod(0o755)

    result = s.spawn_single("signalled", _pi_bin=str(fake_pi))
    assert result.result.status == "killed"
    assert result.result.exit_code is not None and result.result.exit_code < 0


def test_kill_unverifiable_exits_non_zero(tmp_path, monkeypatch):
    """An unverifiable pid is never signalled, and the CLI says so."""
    job, proc = _live_job("unverifiable")
    job.start_time = None
    j.patch_job(job)

    signals: list = []
    monkeypatch.setattr(p.os, "killpg", lambda *a: signals.append(("killpg", a)))
    monkeypatch.setattr(p.os, "kill", lambda *a: signals.append(("kill", a)))

    try:
        result = runner.invoke(c.app, ["kill", job.id])
        assert result.exit_code == 1
        assert "could not be verified" in result.output
        assert signals == []
    finally:
        _cleanup(proc)
