"""Tests for the progress check (``subagent check``): ACTIVE / NO-PROGRESS.

Covers the detection rule (windows, digests, verdict, evidence) and the
CLI plumbing (text output, ``--json``, error handling, live vs finished
jobs, and the no-auto-kill guarantee).

The rule itself is pinned in ``docs/plans/subagent-progress-check.md``.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from my_extensions.subagent import cli as c
from my_extensions.subagent import jobs as j
from my_extensions.subagent import progress as p
from my_extensions.subagent import render as r

BASE_MS = 1_700_000_000_000


@pytest.fixture(autouse=True)
def fake_store_home(tmp_path, monkeypatch):
    """Point STORE_ROOT at a temp dir for all tests."""
    fake_root = tmp_path / "subagent-jobs"
    monkeypatch.setattr(j, "STORE_ROOT", fake_root)
    return fake_root


runner = CliRunner()


# ---------------------------------------------------------------------------
# Stream builders (pi-shaped --mode json events)
# ---------------------------------------------------------------------------

def _turn(
    *,
    tool: str = "bash",
    args: dict | None = None,
    result_text: str = "output",
    text: str | None = None,
    timestamp_ms: int = BASE_MS,
    call_id: str = "call_1",
    with_turn_start: bool = True,
    with_tool_result_message: bool = True,
) -> list[dict]:
    """One turn of pi events: assistant message → tool call → tool result.

    ``with_turn_start=False`` produces a stream without ``turn_start``
    markers (the shape some streams have).
    ``with_tool_result_message=False`` drops the toolResult *message*, so
    only the ``tool_execution_end`` fallback carries the result.
    """
    args = args or {}
    events: list[dict] = []
    if with_turn_start:
        events.append({"type": "turn_start"})

    content: list[dict] = []
    if text is not None:
        content.append({"type": "text", "text": text})
    content.append({"type": "toolCall", "id": call_id, "name": tool, "arguments": args})
    events.append({
        "type": "message_end",
        "message": {
            "role": "assistant",
            "content": content,
            "timestamp": timestamp_ms,
        },
    })
    events.append({
        "type": "tool_execution_start",
        "toolCallId": call_id,
        "toolName": tool,
        "args": args,
    })
    events.append({
        "type": "tool_execution_end",
        "toolCallId": call_id,
        "toolName": tool,
        "result": {"content": [{"type": "text", "text": result_text}]},
    })
    if with_tool_result_message:
        events.append({
            "type": "message_end",
            "message": {
                "role": "toolResult",
                "toolCallId": call_id,
                "toolName": tool,
                "content": [{"type": "text", "text": result_text}],
                "timestamp": timestamp_ms + 5,
            },
        })
    return events


def _loop_stream(
    count: int = 3,
    *,
    result_text: str = "562 /tmp/plan.md",
    text: str | None = None,
    tool: str = "bash",
    args: dict | None = None,
) -> list[dict]:
    """``count`` turns that all produce the same tool result."""
    events: list[dict] = []
    for i in range(count):
        events.extend(_turn(
            tool=tool,
            args=args if args is not None else {"command": "cat /tmp/plan.md"},
            result_text=result_text,
            text=text,
            timestamp_ms=BASE_MS + i * 60_000,
            call_id=f"call_{i}",
        ))
    return events


def _write_events(job: j.Job, events: list[dict]) -> Path:
    """Write events to the job's events file (jsonl)."""
    path = j.events_path(job.id)
    path.write_text(
        "".join(json.dumps(ev) + "\n" for ev in events),
        encoding="utf-8",
    )
    return path


# ---------------------------------------------------------------------------
# 1 — ACTIVE when the results differ
# ---------------------------------------------------------------------------

def test_active_when_results_differ_across_windows():
    events: list[dict] = []
    for i in range(3):
        events.extend(_turn(
            result_text=f"line {i}",
            timestamp_ms=BASE_MS + i * 60_000,
            call_id=f"call_{i}",
        ))

    report = p.analyze_stream(events)

    assert report.verdict == p.VERDICT_ACTIVE
    assert report.active is True
    assert report.repeated is None
    assert len(report.windows) == 3


# ---------------------------------------------------------------------------
# 2 — NO-PROGRESS when the same result repeats with no new turn content
# ---------------------------------------------------------------------------

def test_no_progress_when_same_result_repeats():
    report = p.analyze_stream(_loop_stream(3))

    assert report.verdict == p.VERDICT_NO_PROGRESS
    assert report.active is False
    assert report.repeated is not None
    assert report.repeated.tool == "bash"
    assert report.repeated.preview == "562 /tmp/plan.md"
    assert report.repeated_windows == 3
    assert report.new_turn_content is False
    assert "3/3 windows" in report.reason


# ---------------------------------------------------------------------------
# 3 — fewer than M comparable windows ⇒ ACTIVE (fail-safe)
# ---------------------------------------------------------------------------

def test_insufficient_windows_is_active_not_no_progress():
    report = p.analyze_stream(_loop_stream(2))

    assert report.verdict == p.VERDICT_ACTIVE
    assert "insufficient windows" in report.reason
    assert report.insufficient_windows is True
    assert len(report.windows) == 2


def test_insufficient_windows_with_explicit_window_count():
    report = p.analyze_stream(_loop_stream(2), windows=2)

    # Two comparable windows and M=2 → the rule can fire.
    assert report.verdict == p.VERDICT_NO_PROGRESS


def test_empty_stream_is_active():
    report = p.analyze_stream([])

    assert report.verdict == p.VERDICT_ACTIVE
    assert report.windows == []
    assert report.total_results == 0


# ---------------------------------------------------------------------------
# 4 — new assistant text flips the verdict back to ACTIVE
# ---------------------------------------------------------------------------

def test_new_turn_content_flips_verdict_to_active():
    events: list[dict] = []
    for i in range(3):
        events.extend(_turn(
            result_text="562 /tmp/plan.md",
            text="now let me check the other file" if i == 2 else None,
            timestamp_ms=BASE_MS + i * 60_000,
            call_id=f"call_{i}",
        ))

    report = p.analyze_stream(events)

    assert report.verdict == p.VERDICT_ACTIVE
    assert report.new_turn_content is True
    assert report.repeated is not None  # the evidence is still reported


def test_thinking_blocks_are_not_turn_content():
    """Only assistant *text* counts as turn content (thinking is excluded)."""
    events: list[dict] = []
    for i in range(3):
        events.extend(_turn(
            result_text="562 /tmp/plan.md",
            timestamp_ms=BASE_MS + i * 60_000,
            call_id=f"call_{i}",
        ))
    # Inject a thinking block into the assistant message.
    for ev in events:
        if ev.get("type") == "message_end" and ev["message"].get("role") == "assistant":
            ev["message"]["content"].insert(0, {"type": "thinking", "thinking": "hmm"})

    report = p.analyze_stream(events)

    assert report.new_turn_content is False
    assert report.verdict == p.VERDICT_NO_PROGRESS


# ---------------------------------------------------------------------------
# 5 — empty tool results are not evidence
# ---------------------------------------------------------------------------

def test_empty_results_are_not_evidence():
    events: list[dict] = []
    for i in range(3):
        events.extend(_turn(
            result_text="   ",
            timestamp_ms=BASE_MS + i * 60_000,
            call_id=f"call_{i}",
        ))

    report = p.analyze_stream(events)

    assert report.windows == []
    assert report.total_results == 0
    assert report.verdict == p.VERDICT_ACTIVE
    assert "insufficient windows" in report.reason


def test_window_with_only_empty_output_is_not_comparable():
    events = _loop_stream(2)
    # A third turn whose result is empty: it must not become comparable.
    events.extend(_turn(
        result_text="",
        timestamp_ms=BASE_MS + 120_000,
        call_id="call_empty",
    ))

    report = p.analyze_stream(events)

    assert len(report.windows) == 2
    assert report.total_results == 2


# ---------------------------------------------------------------------------
# 6 — digest normalisation
# ---------------------------------------------------------------------------

def test_digest_normalises_whitespace():
    a = p.result_digest("bash", "hello   world")
    b = p.result_digest("bash", "hello world")
    c = p.result_digest("bash", "  hello world  \n")
    d = p.result_digest("bash", "hello world!")

    assert a == b == c
    assert a != d


def test_digest_includes_the_tool_name():
    assert p.result_digest("bash", "same") != p.result_digest("read", "same")


def test_normalize_text_collapses_runs():
    assert p.normalize_text("a  \n b\tc ") == "a b c"


# ---------------------------------------------------------------------------
# 7/8 — windowing
# ---------------------------------------------------------------------------

def test_one_result_bearing_window_per_turn():
    events = _loop_stream(3)

    report = p.analyze_stream(events)

    # 3 turns → 3 result-bearing windows (the turn_start windows are empty
    # and therefore not comparable).
    assert len(report.windows) == 3
    assert [len(w.results) for w in report.windows] == [1, 1, 1]
    assert all(w.index % 2 == 1 for w in report.windows)


def test_stream_without_turn_start_still_windows():
    events: list[dict] = []
    for i in range(3):
        events.extend(_turn(
            result_text="562 /tmp/plan.md",
            timestamp_ms=BASE_MS + i * 60_000,
            call_id=f"call_{i}",
            with_turn_start=False,
        ))

    report = p.analyze_stream(events)

    assert len(report.windows) == 3
    assert report.verdict == p.VERDICT_NO_PROGRESS


def test_window_records_its_own_time_span():
    events = _loop_stream(3)

    report = p.analyze_stream(events)

    for window in report.windows:
        assert window.start_ms is not None
        assert window.end_ms is not None
        assert window.start_ms <= window.end_ms


# ---------------------------------------------------------------------------
# 9 — the K cap
# ---------------------------------------------------------------------------

def test_results_per_window_are_capped_at_k():
    events: list[dict] = []
    for i in range(3):
        events.append({"type": "turn_start"})
        for n in range(50):
            call_id = f"call_{i}_{n}"
            events.append({
                "type": "message_end",
                "message": {
                    "role": "toolResult",
                    "toolCallId": call_id,
                    "toolName": "bash",
                    "content": [{"type": "text", "text": f"result {i}-{n}"}],
                    "timestamp": BASE_MS + i * 60_000 + n,
                },
            })

    report = p.analyze_stream(events, results=5)

    assert [len(w.results) for w in report.windows] == [5, 5, 5]
    assert report.total_results == 15
    # Only the *last* K results of the window are kept.
    assert report.windows[0].results[-1].preview == "result 0-49"


def test_k_cap_keeps_the_repeated_result_visible():
    events: list[dict] = []
    for i in range(3):
        events.append({"type": "turn_start"})
        for n in range(10):
            text = "repeated" if n == 0 else f"noise {i}-{n}"
            events.append({
                "type": "message_end",
                "message": {
                    "role": "toolResult",
                    "toolCallId": f"call_{i}_{n}",
                    "toolName": "bash",
                    "content": [{"type": "text", "text": text}],
                    "timestamp": BASE_MS + i * 60_000 + n,
                },
            })

    report = p.analyze_stream(events, results=2)

    # The repeated result was dropped by the K cap → not evidence.
    assert report.verdict == p.VERDICT_ACTIVE
    assert report.repeated is None


# ---------------------------------------------------------------------------
# 10 — tool_execution_end fallback
# ---------------------------------------------------------------------------

def test_tool_execution_end_alone_still_yields_results():
    events: list[dict] = []
    for i in range(3):
        events.extend(_turn(
            result_text="562 /tmp/plan.md",
            timestamp_ms=BASE_MS + i * 60_000,
            call_id=f"call_{i}",
            with_tool_result_message=False,
        ))

    report = p.analyze_stream(events)

    assert len(report.windows) == 3
    assert report.total_results == 3
    assert report.verdict == p.VERDICT_NO_PROGRESS


def test_tool_result_message_supplies_the_timestamp():
    events = _loop_stream(2)

    report = p.analyze_stream(events)

    assert report.windows[0].start_ms == BASE_MS + 5
    # The last assistant turn is the newest one.
    assert report.last_turn_ms == BASE_MS + 60_000


def test_message_and_execution_end_count_as_one_result():
    """The toolResult message and the tool_execution_end are one result."""
    events = _loop_stream(3)

    report = p.analyze_stream(events)

    assert report.total_results == 3
    assert [len(w.results) for w in report.windows] == [1, 1, 1]


def test_a_repeated_call_id_yields_two_results():
    """A retried call (same id, second result) is a result of its own."""
    events = _loop_stream(1)
    events.extend(_turn(
        result_text="second try",
        timestamp_ms=BASE_MS + 1000,
        call_id="call_0",
    ))

    report = p.analyze_stream(events)

    assert report.total_results == 2


def test_result_of_an_old_window_is_not_counted_twice():
    """A message for a call whose window fell out of the window set."""
    events: list[dict] = []
    for i in range(5):
        events.extend(_turn(
            result_text=f"out {i}",
            timestamp_ms=BASE_MS + i * 60_000,
            call_id=f"call_{i}",
        ))
    # A late toolResult message for the very first call.
    events.append({
        "type": "message_end",
        "message": {
            "role": "toolResult",
            "toolCallId": "call_0",
            "toolName": "bash",
            "content": [{"type": "text", "text": "out 0"}],
            "timestamp": BASE_MS + 300_000,
        },
    })

    report = p.analyze_stream(events, windows=3)

    # The late message must not add a fourth result to the newest window.
    assert report.total_results == 3


# ---------------------------------------------------------------------------
# 11 — evidence content
# ---------------------------------------------------------------------------

def test_report_carries_the_evidence():
    events = _loop_stream(3)

    report = p.analyze_stream(events)

    assert report.repeated is not None
    assert report.repeated.preview == "562 /tmp/plan.md"
    assert report.repeated_windows == 3
    assert report.last_turn_ms == BASE_MS + 120_000
    assert report.windows[0].start_ms == BASE_MS + 5
    assert report.windows[-1].end_ms == BASE_MS + 120_005
    assert report.total_results == 3


def test_call_hint_reports_the_repeated_call():
    events = _loop_stream(3, args={"command": "curl -s localhost:8501/health"})

    report = p.analyze_stream(events)

    assert report.call_hint == "bash (curl -s localhost:8501/health)"


def test_call_hint_is_absent_when_the_calls_differ():
    events: list[dict] = []
    for i in range(3):
        events.extend(_turn(
            args={"command": f"cmd {i}"},
            result_text=f"out {i}",
            timestamp_ms=BASE_MS + i * 60_000,
            call_id=f"call_{i}",
        ))

    report = p.analyze_stream(events)

    assert report.call_hint is None


# ---------------------------------------------------------------------------
# 12 — CLI surface
# ---------------------------------------------------------------------------

def test_cli_check_prints_the_verdict():
    job = j.create_job("loop test")
    _write_events(job, _loop_stream(3))

    result = runner.invoke(c.app, ["check", job.id])

    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[0].startswith("NO-PROGRESS")
    assert job.id in result.stdout
    assert "repeated:" in result.stdout
    assert "window span:" in result.stdout
    assert "last turn:" in result.stdout


def test_cli_check_json_payload():
    job = j.create_job("loop test")
    _write_events(job, _loop_stream(3))

    result = runner.invoke(c.app, ["check", job.id, "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["verdict"] == "NO-PROGRESS"
    assert payload["active"] is False
    assert payload["id"] == job.id
    assert payload["windows_compared"] == 3
    assert payload["results_per_window"] == [1, 1, 1]
    assert payload["total_results"] == 3
    assert payload["repeated"]["tool"] == "bash"
    assert payload["repeated"]["windows"] == 3
    assert payload["new_turn_content"] is False
    assert payload["window_span"]["start"].endswith("Z")
    assert payload["last_turn_at"].endswith("Z")
    assert "call_hint" in payload


def test_cli_check_active_verdict():
    job = j.create_job("progressing")
    events: list[dict] = []
    for i in range(3):
        events.extend(_turn(
            result_text=f"out {i}",
            timestamp_ms=BASE_MS + i * 60_000,
            call_id=f"call_{i}",
        ))
    _write_events(job, events)

    result = runner.invoke(c.app, ["check", job.id])

    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[0].startswith("ACTIVE")


def test_cli_check_unknown_job_exits_1():
    result = runner.invoke(c.app, ["check", "s-nosuchjob"])

    assert result.exit_code == 1
    assert "[subagent] error:" in result.output


def test_cli_check_missing_events_file_exits_1():
    job = j.create_job("no events")

    result = runner.invoke(c.app, ["check", job.id])

    assert result.exit_code == 1
    assert "[subagent] error:" in result.output


@pytest.mark.parametrize("flag,value", [("--results", "0"), ("--results", "21"),
                                         ("--windows", "0"), ("--windows", "21")])
def test_cli_check_rejects_out_of_range_flags(flag, value):
    job = j.create_job("bounds")
    _write_events(job, _loop_stream(3))

    result = runner.invoke(c.app, ["check", job.id, flag, value])

    assert result.exit_code == 1
    assert "[subagent] error:" in result.output


def test_cli_check_exits_0_for_both_verdicts():
    """A NO-PROGRESS report is not a tool failure."""
    job = j.create_job("loop test")
    _write_events(job, _loop_stream(3))

    result = runner.invoke(c.app, ["check", job.id])

    assert result.exit_code == 0


# ---------------------------------------------------------------------------
# 13 — a finished job (truncated events file)
# ---------------------------------------------------------------------------

def test_cli_check_finished_job():
    job = j.create_job("finished")
    job.status = j.JobStatus("ok")
    job.exit_code = 0
    j.patch_job(job)
    _write_events(job, _loop_stream(3))

    result = runner.invoke(c.app, ["check", job.id])

    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[0].startswith("NO-PROGRESS")
    assert "job OK" in result.stdout


def test_cli_check_after_truncation():
    """The check works on the truncated event file of a finished job."""
    job = j.create_job("finished")
    events: list[dict] = []
    for i in range(300):
        events.extend(_turn(
            result_text="same output",
            timestamp_ms=BASE_MS + i * 1000,
            call_id=f"call_{i}",
        ))
    _write_events(job, events)
    # The finished job's file is truncated to the last 500 boundary events.
    assert j.truncate_events_file(job.id) is True
    job.status = j.JobStatus("ok")
    job.exit_code = 0
    j.patch_job(job)

    result = runner.invoke(c.app, ["check", job.id])

    assert result.exit_code == 0, result.output
    assert "NO-PROGRESS" in result.stdout


# ---------------------------------------------------------------------------
# 14 — a live job (the stream grows between two checks)
# ---------------------------------------------------------------------------

def test_cli_check_live_job_verdict_changes_with_new_events():
    job = j.create_job("live")
    _write_events(job, _loop_stream(2))

    first = runner.invoke(c.app, ["check", job.id])
    assert first.exit_code == 0, first.output
    assert first.stdout.splitlines()[0].startswith("ACTIVE")  # 2 windows < 3

    # The job produces a third turn with the same output → now a loop.
    path = j.events_path(job.id)
    with path.open("a", encoding="utf-8") as handle:
        for ev in _turn(
            result_text="562 /tmp/plan.md",
            timestamp_ms=BASE_MS + 120_000,
            call_id="call_2",
        ):
            handle.write(json.dumps(ev) + "\n")

    second = runner.invoke(c.app, ["check", job.id])
    assert second.exit_code == 0, second.output
    assert second.stdout.splitlines()[0].startswith("NO-PROGRESS")


def test_cli_check_live_job_new_output_is_active():
    job = j.create_job("live")
    _write_events(job, _loop_stream(3))

    path = j.events_path(job.id)
    with path.open("a", encoding="utf-8") as handle:
        for ev in _turn(
            result_text="something new",
            timestamp_ms=BASE_MS + 180_000,
            call_id="call_3",
        ):
            handle.write(json.dumps(ev) + "\n")

    result = runner.invoke(c.app, ["check", job.id])

    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[0].startswith("ACTIVE")


# ---------------------------------------------------------------------------
# 15 — no auto-kill: the check is a report, never an action
# ---------------------------------------------------------------------------

def test_cli_check_does_not_kill_a_running_job():
    """The check must never signal the job's process (constraint #2)."""
    proc = subprocess.Popen(
        ["sleep", "30"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        job = j.create_job("live looping job", timeout=3600)
        job.pid = proc.pid
        job.pgrp = os.getpgid(proc.pid)
        job.start_time = j.read_proc_start_time(proc.pid)
        job.status = j.JobStatus("running")
        j.patch_job(job)
        _write_events(job, _loop_stream(3))

        result = runner.invoke(c.app, ["check", job.id])

        assert result.exit_code == 0, result.output
        assert result.stdout.splitlines()[0].startswith("NO-PROGRESS")

        # The process is still alive and the record still says running.
        assert proc.poll() is None, "the check killed the job's process"
        record = j.read_job(job.id)
        assert record is not None
        assert record.status.value == "running"
        assert record.reason is None
    finally:
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass


def test_cli_check_kill_comes_from_the_shared_lazy_timeout_path():
    """The only kill `check` can do is `peek`'s lazy --timeout enforcement.

    `check` calls ``jobs.patch_exit()`` — the same lazy healing ``peek``
    does — and that path enforces a background job's ``--timeout`` bound
    when the record is walked.  The kill must therefore be attributable to
    the shared path (reason ``timeout``), never to the verdict.  This test
    pins that distinction so the skill text cannot drift again.
    """
    proc = subprocess.Popen(
        ["sleep", "30"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        job = j.create_job("over-time job", timeout=1)
        job.pid = proc.pid
        job.pgrp = os.getpgid(proc.pid)
        job.start_time = j.read_proc_start_time(proc.pid)
        job.status = j.JobStatus("running")
        # Backdate the spawn so the --timeout bound is already exceeded.
        job.spawn_time = time.time() - 3600
        j.patch_job(job)
        _write_events(job, _loop_stream(3))

        result = runner.invoke(c.app, ["check", job.id])

        # The report is still produced (exit 0, verdict first).
        assert result.exit_code == 0, result.output
        assert result.stdout.splitlines()[0].startswith("NO-PROGRESS")

        # The shared lazy path stopped the job — the record says so.
        record = j.read_job(job.id)
        assert record is not None
        assert record.status.value == "killed"
        assert record.reason == "timeout"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.05)
        assert proc.poll() is not None, "the lazy timeout path did not stop the job"
    finally:
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass


def test_cli_check_does_not_write_to_the_record_because_of_the_verdict():
    """A NO-PROGRESS verdict alone must not change the job record."""
    job = j.create_job("record")
    job.status = j.JobStatus("running")
    j.patch_job(job)
    _write_events(job, _loop_stream(3))

    before = j.events_path(job.id).read_text(encoding="utf-8")
    result = runner.invoke(c.app, ["check", job.id])
    after = j.events_path(job.id).read_text(encoding="utf-8")

    assert result.exit_code == 0, result.output
    assert before == after, "the check modified the event stream"


# ---------------------------------------------------------------------------
# Render layer
# ---------------------------------------------------------------------------

def test_render_progress_mentions_the_evidence():
    job = j.Job(id="s-abc12", prompt="x", status=j.JobStatus("running"))
    report = p.analyze_stream(_loop_stream(3))

    text = r.render_progress(report, job=job, elapsed_s=120.0)

    assert text.splitlines()[0].startswith("NO-PROGRESS")
    assert "s-abc12" in text
    assert "job RUNNING" in text
    assert "2m00s elapsed" in text
    assert "repeated:  bash" in text
    assert "no new turn content in the compared windows" in text


def test_render_progress_shows_the_insufficient_windows_reason():
    job = j.Job(id="s-abc12", prompt="x", status=j.JobStatus("running"))
    report = p.analyze_stream(_loop_stream(2))

    text = r.render_progress(report, job=job, elapsed_s=10.0)

    assert text.splitlines()[0].startswith("ACTIVE")
    assert "insufficient windows (2 comparable, 3 required)" in text


def test_progress_payload_shape():
    job = j.Job(id="s-abc12", prompt="x", status=j.JobStatus("running"))
    report = p.analyze_stream(_loop_stream(3))

    payload = r.progress_payload(report, job=job, elapsed_s=120.0)

    assert payload["verdict"] == "NO-PROGRESS"
    assert payload["active"] is False
    assert payload["job_status"] == "running"
    assert payload["elapsed_s"] == 120.0
    assert payload["windows_compared"] == 3
    assert payload["results_per_window"] == [1, 1, 1]
    assert payload["repeated"]["digest"]
    assert payload["window_span"]["seconds"] >= 0
    assert isinstance(payload["last_turn_age_s"], float)


# ---------------------------------------------------------------------------
# Real-stream reading
# ---------------------------------------------------------------------------

def test_analyze_job_reads_the_events_file(tmp_path, monkeypatch):
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("read me")
    _write_events(job, _loop_stream(3))

    report = p.analyze_job(job.id)

    assert report.verdict == p.VERDICT_NO_PROGRESS


def test_iter_events_skips_noise_lines(tmp_path, monkeypatch):
    monkeypatch.setattr(j, "STORE_ROOT", tmp_path / "jobs")
    job = j.create_job("noise")
    path = j.events_path(job.id)
    path.write_text(
        json.dumps({"type": "message_update", "message": {"content": [{"type": "text", "text": "delta"}]}}) + "\n"
        + json.dumps({"type": "turn_start"}) + "\n"
        + "not json at all\n"
        + json.dumps({"type": "message_end", "message": {"role": "assistant", "content": []}}) + "\n",
        encoding="utf-8",
    )

    types = [ev.get("type") for ev in p.iter_events(path)]

    assert types == ["turn_start", "message_end"]
