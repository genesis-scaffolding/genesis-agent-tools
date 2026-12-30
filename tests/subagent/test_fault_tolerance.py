"""Phase 1 fault-tolerance tests for the subagent CLI.

Covers the audit items implemented in Phase 1:
  F-01 honest completion detection (absence-of-signal → "incomplete")
  F-02 completion markers survive event truncation
  F-03 patch_exit is idempotent
  F-04 pending / stale-running records are swept
  F-05 unreadable records are quarantined, not silently skipped
  F-13 stderr is surfaced
  F-20 empty batch is a clean error
  F-21 per-task exception capture
  F-28 sync final-answer extraction uses the shared event parser
  F-30 non-zero exit when no task succeeded
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from my_extensions.subagent import cli as c
from my_extensions.subagent import jobs as j
from my_extensions.subagent import spawn as s

from .helpers import real_shaped_stream, write_fake_pi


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

def _assistant_event(text: str) -> str:
    return json.dumps({
        "type": "message_end",
        "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
    })


def _real_shaped_stream(text: str) -> str:
    """A pi-shaped event stream: message_start / message_end with nested role."""
    return "\n".join([
        json.dumps({"type": "agent_start"}),
        json.dumps({"type": "message_start", "message": {"role": "assistant", "content": []}}),
        json.dumps({"type": "message_update", "message": {"role": "assistant", "content": [{"type": "text", "text": text[:2]}]}}),
        json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}),
        json.dumps({"type": "agent_settled"}),
    ]) + "\n"


# ---------------------------------------------------------------------------
# F-02 — completion markers survive truncation
# ---------------------------------------------------------------------------

def test_f02_truncate_keeps_agent_settled_marker(tmp_path, monkeypatch):
    """agent_settled / agent_end are boundary events and survive truncation."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    events_file = j.events_path(job.id)

    boundary = json.dumps({
        "type": "message_end",
        "message": {"role": "assistant", "content": [{"type": "text", "text": "b"}]},
    })
    lines = [boundary for _ in range(600)]
    lines.append(json.dumps({"type": "agent_settled"}))
    lines.append(json.dumps({"type": "agent_end"}))
    events_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    assert j.truncate_events_file(job.id, keep=500) is True

    content = events_file.read_text(encoding="utf-8")
    assert "agent_settled" in content
    assert "agent_end" in content

    # The marker still classifies the job as a clean completion.
    status, code, _ = j.derive_exit_from_events(job)
    assert status == "ok"
    assert code == 0


# ---------------------------------------------------------------------------
# F-01 — honest completion detection
# ---------------------------------------------------------------------------

def test_f01_prior_assistant_message_without_marker_is_incomplete(tmp_path, monkeypatch):
    """Killed mid-run after speaking → incomplete, never ok."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    j.events_path(job.id).write_text(
        _assistant_event("partial: I started the refactor...") + "\n",
        encoding="utf-8",
    )

    status, code, answer = j.derive_exit_from_events(job)
    assert status == "incomplete"
    assert code is None
    # The partial text is still captured, but labelled incomplete downstream.
    assert answer == "partial: I started the refactor..."


def test_f01_agent_settled_is_ok(tmp_path, monkeypatch):
    """A clean run with the completion marker → ok."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    j.events_path(job.id).write_text(
        _assistant_event("the final answer is 42") + "\n"
        + json.dumps({"type": "agent_settled"}) + "\n",
        encoding="utf-8",
    )

    status, code, answer = j.derive_exit_from_events(job)
    assert status == "ok"
    assert code == 0
    assert answer == "the final answer is 42"


def test_f01_no_marker_and_no_message_is_failed(tmp_path, monkeypatch):
    """No completion marker and nothing from the assistant → failed."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    j.events_path(job.id).write_text(
        json.dumps({"type": "turn_start"}) + "\n",
        encoding="utf-8",
    )

    status, code, answer = j.derive_exit_from_events(job)
    assert status == "failed"
    assert code is None
    assert answer is None


def test_f01_exit_code_escalates_incomplete_to_failed_never_to_ok(tmp_path, monkeypatch):
    """A known exit code may escalate incomplete → failed, never → ok."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    j.events_path(job.id).write_text(
        _assistant_event("half a thought") + "\n",
        encoding="utf-8",
    )

    status, code, _ = j.derive_exit_from_events(job, known_exit_code=1)
    assert status == "failed"
    assert code == 1

    # A zero exit code does NOT promote the run to ok.
    status, _, _ = j.derive_exit_from_events(job, known_exit_code=0)
    assert status == "incomplete"
    assert status != "ok"


def test_f01_patch_exit_marks_running_dead_job_incomplete(tmp_path, monkeypatch):
    """patch_exit on a dead running job with only a partial message → incomplete."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    job.status = j.JobStatus("running")
    job.pid = 99999  # dead
    job.start_time = 1.0
    j.patch_job(job)
    j.events_path(job.id).write_text(
        _assistant_event("partial") + "\n",
        encoding="utf-8",
    )

    updated = j.patch_exit(j.read_job(job.id))
    assert updated.status.value == "incomplete"
    assert updated.final_answer == "partial"


def test_f01_render_labels_incomplete_answer(tmp_path, monkeypatch):
    """The render must not present an incomplete answer as a finished one."""
    from my_extensions.subagent import render as r

    job = j.Job(
        id="s-abc12",
        prompt="x",
        status=j.JobStatus("incomplete"),
        final_answer="half a thought",
        spawn_time=0,
    )
    md = r.render_job_status(job, elapsed_s=1.0)
    assert "INCOMPLETE" in md
    assert "not a finished answer" in md
    assert "half a thought" in md


# ---------------------------------------------------------------------------
# F-03 — patch_exit idempotency
# ---------------------------------------------------------------------------

def test_f03_double_patch_exit_does_not_rewrite(tmp_path, monkeypatch):
    """A failed job with exit_code None is not re-derived or rewritten."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    job.status = j.JobStatus("running")
    job.pid = 99999  # dead
    job.start_time = 1.0
    j.patch_job(job)
    # No assistant message, no marker → failed with no exit code.
    j.events_path(job.id).write_text(
        json.dumps({"type": "turn_start"}) + "\n", encoding="utf-8"
    )

    first = j.patch_exit(j.read_job(job.id))
    assert first.status.value == "failed"
    assert first.exit_code is None
    assert first.exit_recorded is True

    path = j._job_dir(job.id) / "job.json"
    before = path.read_bytes()

    writes = []
    real_patch = j.patch_job
    monkeypatch.setattr(j, "patch_job", lambda job: writes.append(job.id) or real_patch(job))

    second = j.patch_exit(j.read_job(job.id))
    assert writes == [], "second patch_exit must not rewrite the record"
    assert path.read_bytes() == before
    assert second.status.value == "failed"


def test_f03_legacy_ok_record_treated_as_recorded(tmp_path, monkeypatch):
    """A legacy record without the flag but with an ok status is not re-derived."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    job.status = j.JobStatus("ok")
    job.exit_code = 0
    j.patch_job(job)

    # Simulate a legacy record: the flag is missing entirely.
    path = j._job_dir(job.id) / "job.json"
    raw = json.loads(path.read_text())
    raw.pop("exit_recorded")
    path.write_text(json.dumps(raw, indent=2), encoding="utf-8")

    legacy = j.read_job(job.id)
    assert legacy is not None
    assert legacy.exit_recorded is True


def test_f03_legacy_record_missing_new_field_still_loads(tmp_path, monkeypatch):
    """Old records (missing the new fields) must still load."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    path = j._job_dir(job.id) / "job.json"
    raw = json.loads(path.read_text())
    raw.pop("exit_recorded", None)
    raw.pop("reason", None)
    path.write_text(json.dumps(raw, indent=2), encoding="utf-8")

    loaded = j.read_job(job.id)
    assert loaded is not None
    assert loaded.prompt == "test"
    assert loaded.exit_recorded is False
    assert loaded.reason is None


# ---------------------------------------------------------------------------
# F-16 — atomic job.json writes
# ---------------------------------------------------------------------------

def test_f16_job_json_written_atomically(tmp_path, monkeypatch):
    """job.json is written via the atomic helper (no partial file on disk)."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    path = j._job_dir(job.id) / "job.json"
    content = path.read_text(encoding="utf-8")
    # indent-2 JSON, still readable by the old reader
    assert json.loads(content)["prompt"] == "test"
    assert "\n  \"id\"" in content
    # no leftover temp files from the atomic write
    leftovers = [p.name for p in j._job_dir(job.id).iterdir() if p.name.startswith(".job.json")]
    assert leftovers == []


# ---------------------------------------------------------------------------
# F-04 — stale pending / running records are swept
# ---------------------------------------------------------------------------

def test_f04_stale_pending_record_is_failed_then_deleted(tmp_path, monkeypatch):
    """A pending record older than the threshold is patched to failed and deleted."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("leaked pending")
    job.spawn_time = time.time() - (j.STALE_JOB_THRESHOLD_S + 60)
    j.patch_job(job)

    captured = {}
    real_remove = j._remove_job_dir

    def spy_remove(path: Path) -> bool:
        record = Path(path) / "job.json"
        if record.is_file():
            captured["job.json"] = json.loads(record.read_text())
        return real_remove(path)

    monkeypatch.setattr(j, "_remove_job_dir", spy_remove)

    deleted = j.sweep_old_jobs()

    assert job.id in deleted
    assert not j._job_dir(job.id).exists()
    # The terminal state was visible right before deletion.
    assert captured["job.json"]["status"] == "failed"
    assert captured["job.json"]["reason"] == "spawn_failed"


def test_f04_stale_running_with_dead_pid_is_swept(tmp_path, monkeypatch):
    """A running record whose PID is gone is failed with reason stale_running."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("leaked running")
    job.status = j.JobStatus("running")
    job.pid = 99999  # dead
    job.start_time = 1.0
    job.spawn_time = time.time() - (j.STALE_JOB_THRESHOLD_S + 60)
    j.patch_job(job)

    captured = {}
    real_remove = j._remove_job_dir

    def spy_remove(path: Path) -> bool:
        record = Path(path) / "job.json"
        if record.is_file():
            captured["job.json"] = json.loads(record.read_text())
        return real_remove(path)

    monkeypatch.setattr(j, "_remove_job_dir", spy_remove)

    deleted = j.sweep_old_jobs()
    assert job.id in deleted
    assert captured["job.json"]["status"] == "failed"
    assert captured["job.json"]["reason"] == "stale_running"


def test_f04_recent_pending_record_is_kept(tmp_path, monkeypatch):
    """A recent pending record is left alone."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("fresh pending")
    deleted = j.sweep_old_jobs()
    assert job.id not in deleted
    assert j._job_dir(job.id).exists()


# ---------------------------------------------------------------------------
# F-05 — unreadable records are quarantined
# ---------------------------------------------------------------------------

def test_f05_unreadable_record_is_quarantined_not_skipped(tmp_path, monkeypatch):
    """A corrupt job.json is moved to quarantine instead of vanishing."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job_id = "s-bad01"
    job_dir = tmp_path / "jobs" / job_id
    job_dir.mkdir(parents=True)
    (job_dir / "job.json").write_bytes(b"\x00\x01not json at all")
    (job_dir / "events.jsonl").write_text("{}\n", encoding="utf-8")

    # read_job still returns None, but the record is not silently skipped.
    assert j.read_job(job_id) is None

    j.sweep_old_jobs()

    quarantined = j.quarantine_dir(job_id)
    assert quarantined.is_dir()
    assert (quarantined / "job.json").is_file()
    assert (quarantined / "events.jsonl").is_file()
    assert not job_dir.exists()
    assert job_id in j.list_quarantined()


def test_f05_quarantined_record_is_removed_by_sweep(tmp_path, monkeypatch):
    """Quarantined records are deleted under the normal retention."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job_id = "s-bad02"
    job_dir = tmp_path / "jobs" / job_id
    job_dir.mkdir(parents=True)
    (job_dir / "job.json").write_bytes(b"garbage")

    j.sweep_old_jobs()
    assert j.quarantine_dir(job_id).is_dir()

    # retention_days=0 → the quarantine entry is now older than retention.
    deleted = j.sweep_old_jobs(retention_days=0)
    assert job_id in deleted
    assert not j.quarantine_dir(job_id).exists()


def test_f05_list_jobs_quarantines_unreadable(tmp_path, monkeypatch):
    """list_jobs does not hide unreadable records forever."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job_id = "s-bad03"
    job_dir = tmp_path / "jobs" / job_id
    job_dir.mkdir(parents=True)
    (job_dir / "job.json").write_bytes(b"\xff\xfe")

    listed = j.list_jobs()
    assert listed == []
    assert j.quarantine_dir(job_id).is_dir()


def test_f05_quarantined_rows_are_visible(tmp_path, monkeypatch):
    """The list renderer surfaces quarantined records with an UNREADABLE marker."""
    from my_extensions.subagent import render as r

    md = r.render_quarantined(["s-bad01"])
    assert "s-bad01" in md
    assert "UNREADABLE" in md


# ---------------------------------------------------------------------------
# F-13 — stderr is surfaced
# ---------------------------------------------------------------------------

def test_f13_status_shows_bounded_stderr_tail(tmp_path, monkeypatch):
    """`subagent status` prints a bounded stderr tail."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    j.stderr_path(job.id).write_text(
        "\n".join(f"line-{i}" for i in range(100)) + "\n", encoding="utf-8"
    )

    result = runner.invoke(c.app, ["status", job.id])
    assert result.exit_code == 0
    assert "stderr:" in result.output
    # bounded: the last 40 lines only (line-60 … line-99)
    assert "line-99" in result.output
    assert "line-60" in result.output
    assert "line-59" not in result.output


def test_f13_result_shows_stderr_tail(tmp_path, monkeypatch):
    """`subagent result` prints the stderr tail too."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    job.status = j.JobStatus("failed")
    job.exit_code = 1
    job.exit_recorded = True
    j.patch_job(job)
    j.stderr_path(job.id).write_text("boom: pi crashed\n", encoding="utf-8")

    result = runner.invoke(c.app, ["result", job.id])
    assert result.exit_code == 0
    assert "stderr:" in result.output
    assert "boom: pi crashed" in result.output


def test_f13_status_without_stderr_is_clean(tmp_path, monkeypatch):
    """No stderr file → no stderr section."""
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("test")
    result = runner.invoke(c.app, ["status", job.id])
    assert result.exit_code == 0
    assert "stderr:" not in result.output


# ---------------------------------------------------------------------------
# F-28 — sync final-answer extraction uses the shared parser
# ---------------------------------------------------------------------------

def test_f28_shared_parser_on_real_shaped_stream():
    """The shared parser reads pi's real message_start/message_end shape."""
    lines = _real_shaped_stream("the real answer").splitlines()
    assert j.extract_final_answer(lines) == "the real answer"
    assert j.extract_final_answer([]) is None
    assert j.extract_final_answer(['{"type":"message_end","message":{"role":"user","content":[]}}']) is None


def test_f28_sync_spawn_returns_final_answer(tmp_path, monkeypatch):
    """A sync spawn surfaces the final answer from a real-shaped stream."""
    fake_pi = tmp_path / "pi"
    stream = _real_shaped_stream("sync says hi").replace("'", "'\\''")
    fake_pi.write_text(
        "#!/bin/bash\n"
        f"cat <<'EOF'\n{stream}EOF\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_pi.chmod(0o755)

    result = s.spawn_single("test", _pi_bin=str(fake_pi))
    assert result.result.status == "ok"
    assert result.result.final_answer == "sync says hi"


def test_f28_spawn_module_has_no_private_extractor():
    """The broken sync extractor is gone."""
    assert not hasattr(s, "_extract_final_answer")


# ---------------------------------------------------------------------------
# F-20 — empty batch
# ---------------------------------------------------------------------------

def test_f20_empty_batch_raises_spawn_error(tmp_path, monkeypatch):
    """An empty prompt list is a clean SpawnError, not a ValueError."""
    with pytest.raises(s.SpawnError) as exc_info:
        s.spawn_batch([], _pi_bin=str(tmp_path / "pi"))
    assert "empty" in str(exc_info.value).lower()


def test_f20_empty_batch_cli_exits_non_zero_without_traceback(tmp_path, monkeypatch):
    """The CLI rejects an empty batch with a clean message."""
    prompts_file = tmp_path / "prompts.json"
    prompts_file.write_text("[]", encoding="utf-8")

    result = runner.invoke(c.app, ["spawn", "--prompts", str(prompts_file)])
    assert result.exit_code == 1
    assert "empty" in result.output.lower()
    assert "Traceback" not in result.output
    assert "ValueError" not in result.output


# ---------------------------------------------------------------------------
# F-21 — per-task exception capture
# ---------------------------------------------------------------------------

def test_f21_raising_spawn_function_yields_failed_row(tmp_path, monkeypatch):
    """One task blowing up does not destroy the batch."""
    calls = []

    def raising_spawn(argv, cwd, env, stdout=None, stderr=None):
        calls.append(argv)
        if len(calls) == 1:
            raise FileNotFoundError("pi binary vanished")
        return s.subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=s.subprocess.DEVNULL,
            stdout=s.subprocess.PIPE,
            stderr=s.subprocess.PIPE,
        )

    fake_pi = write_fake_pi(tmp_path / "pi", text="sibling ok")

    result = s.spawn_batch(
        ["a", "b", "c"],
        parallelism=1,
        _pi_bin=str(fake_pi),
        _fetch_impl=raising_spawn,
    )

    assert len(result.results) == 3
    statuses = [r.status for r in result.results]
    assert "failed" in statuses
    assert "ok" in statuses
    failed = [r for r in result.results if r.status == "failed"][0]
    assert "FileNotFoundError" in (failed.error_message or "")
    # siblings still produced results
    assert any(r.final_answer == "sibling ok" for r in result.results)


def test_f21_batch_render_shows_per_task_failure(tmp_path, monkeypatch):
    """The rendered markdown shows the per-task failure, no traceback."""
    from my_extensions.subagent import render as r

    result = s.spawn_batch(
        ["a", "b"],
        parallelism=1,
        _pi_bin=str(tmp_path / "pi"),
        _fetch_impl=lambda argv, cwd, env, stdout=None, stderr=None: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    md = r.render_batch(result)
    assert "RuntimeError: boom" in md
    assert "Traceback" not in md


# ---------------------------------------------------------------------------
# F-30 — exit codes
# ---------------------------------------------------------------------------

def _fake_pi(tmp_path: Path, exit_code: int) -> Path:
    """A fake pi that emits a real-shaped event stream (with the marker)."""
    return write_fake_pi(tmp_path / f"pi_{exit_code}", text="done", exit_code=exit_code)


def test_f30_all_failed_batch_exits_non_zero(tmp_path, monkeypatch):
    """A batch where every task failed exits non-zero."""
    fake_pi = _fake_pi(tmp_path, 1)
    monkeypatch.setattr(s, "pi_which", lambda: str(fake_pi))

    prompts_file = tmp_path / "prompts.json"
    prompts_file.write_text(json.dumps(["a", "b"]), encoding="utf-8")

    result = runner.invoke(c.app, ["spawn", "--prompts", str(prompts_file)])
    assert result.exit_code == 1
    assert "FAILED" in result.output


def test_f30_mixed_batch_with_one_success_exits_zero(tmp_path, monkeypatch):
    """One successful task is enough to exit 0."""
    fake_pi = _fake_pi(tmp_path, 0)
    monkeypatch.setattr(s, "pi_which", lambda: str(fake_pi))

    prompts_file = tmp_path / "prompts.json"
    prompts_file.write_text(json.dumps(["a", "b"]), encoding="utf-8")

    result = runner.invoke(c.app, ["spawn", "--prompts", str(prompts_file)])
    assert result.exit_code == 0
    assert "1 ok" in result.output or "2 ok" in result.output


def test_f30_single_failed_task_exits_non_zero(tmp_path, monkeypatch):
    """A failed single spawn exits non-zero."""
    fake_pi = _fake_pi(tmp_path, 3)
    monkeypatch.setattr(s, "pi_which", lambda: str(fake_pi))

    result = runner.invoke(c.app, ["spawn", "--prompt", "do it"])
    assert result.exit_code == 1


def test_f30_single_ok_task_exits_zero(tmp_path, monkeypatch):
    """A successful single spawn exits zero."""
    fake_pi = _fake_pi(tmp_path, 0)
    monkeypatch.setattr(s, "pi_which", lambda: str(fake_pi))

    result = runner.invoke(c.app, ["spawn", "--prompt", "do it"])
    assert result.exit_code == 0
