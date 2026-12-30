"""Markdown/text rendering for status, peek, list, and spawn results."""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Literal, Optional

from my_extensions.utils.dates import format_for_display

if TYPE_CHECKING:
    from .jobs import Job
    from .progress import ProgressReport
    from .spawn import BatchResult, SingleResult, TaskResult

INLINE_WARN_BYTES = 100_000
INLINE_HARD_CAP_BYTES = 200_000


# ---------------------------------------------------------------------------
# Spawn result rendering
# ---------------------------------------------------------------------------

def render_single(s: "SingleResult") -> str:
    lines = []
    lines.append("# Spawned pi agent")
    lines.append("")
    lines.append(f"**Mode:** single")
    if getattr(s, "job_id", None):
        lines.append(f"**Job ID:** `{s.job_id}`")
    session_id = getattr(s, "session_id", None)
    if session_id and session_id != getattr(s, "job_id", None):
        lines.append(f"**Resumed session of:** `{session_id}`")
    lines.append(f"**Yolo:** {'enabled (PI_PERMISSION_AUTO=1)' if s.yolo else 'disabled'}")
    if s.timeout_seconds is None:
        lines.append("**Timeout:** none (unbounded)")
    else:
        lines.append(f"**Timeout:** {s.timeout_seconds}s per task")
    lines.append("")
    lines.extend(_render_task(s.result))
    return "\n".join(lines)


def render_batch(s: "BatchResult") -> str:
    lines = []
    ok_n = sum(1 for r in s.results if r.status == "ok")
    failed_n = sum(1 for r in s.results if r.status == "failed")
    killed_n = sum(1 for r in s.results if r.status == "killed")
    skipped_n = sum(1 for r in s.results if r.status == "skipped")
    incomplete_n = sum(1 for r in s.results if r.status == "incomplete")

    lines.append("# Spawned pi agents")
    lines.append("")
    lines.append(f"**Mode:** batch")
    lines.append(f"**Total tasks:** {s.total}")
    lines.append(f"**Parallelism:** {s.parallelism} (1 = sequential)")
    lines.append(f"**On failure:** {s.on_failure}")
    lines.append(f"**Yolo:** {'enabled (PI_PERMISSION_AUTO=1)' if s.yolo else 'disabled'}")
    lines.append(f"**Per-task timeout:** {_format_timeout(s.timeout_seconds)}")
    lines.append(f"**Total duration:** {s.total_duration_ms / 1000:.2f}s")
    lines.append("")
    lines.append(
        f"**Summary:** {ok_n} ok, {failed_n} failed, {killed_n} killed, {skipped_n} skipped"
        + (f", {incomplete_n} incomplete" if incomplete_n else "")
    )
    lines.append("")
    lines.append("---")
    lines.append("")

    for r in s.results:
        lines.extend(_render_task(r))
        lines.append("")
        lines.append("---")
        lines.append("")

    return "\n".join(lines)


def _render_task(r: "TaskResult") -> list[str]:
    lines: list[str] = []
    emoji = {"ok": "✅", "failed": "❌", "killed": "⏱️", "skipped": "⏭️", "incomplete": "⚠️"}.get(r.status, "")
    lines.append(f"## Task {r.index + 1}: {emoji} {r.status.upper()}")
    lines.append("")
    lines.append(f"- **Prompt:** `{_truncate(r.prompt, 120)}`")
    lines.append(f"- **Exit code:** {r.exit_code}")
    lines.append(f"- **Killed:** {'yes (timeout or abort)' if r.killed else 'no'}")
    lines.append(f"- **Duration:** {r.duration_ms / 1000:.2f}s")
    if r.error_message:
        lines.append(f"- **Error:** {r.error_message}")
    lines.append("")

    if r.final_answer:
        lines.append("**Final answer:**")
        lines.append("")
        lines.append(_truncate(r.final_answer, 1000))
        lines.append("")
    elif r.output:
        lines.append("**Output:**")
        lines.append("")
        lines.append("```")
        lines.append(_truncate_bytes(r.output, INLINE_HARD_CAP_BYTES))
        lines.append("```")
        if len(r.output) > INLINE_HARD_CAP_BYTES:
            lines.append("")
            lines.append(
                f"> Output truncated ({len(r.output):,} bytes → "
                f"{INLINE_HARD_CAP_BYTES:,} bytes). "
                f"Full output is in `details.results[{r.index}].output`."
            )
        elif len(r.output) > INLINE_WARN_BYTES:
            lines.append("")
            lines.append(
                f"> Large output ({len(r.output):,} bytes). Full text in `details.results[{r.index}].output`."
            )
    if r.stderr.strip() and not r.output:
        lines.append("**Stderr:**")
        lines.append("")
        lines.append("```")
        lines.append(r.stderr.strip())
        lines.append("```")

    return lines


# ---------------------------------------------------------------------------
# Job status / list rendering
# ---------------------------------------------------------------------------

def render_job_status(job: "Job", elapsed_s: Optional[float] = None) -> str:
    """One-line-ish status view of a job."""
    lines = []
    elapsed_str = _format_elapsed(elapsed_s) if elapsed_s is not None else "unknown"

    model_str = job.resolved_model or "(default)"
    if job.resolved_provider:
        model_str = f"{job.resolved_provider}/{model_str}"

    lines.append(f"# Job {job.id}")
    lines.append("")
    lines.append(f"- **Status:** {job.status.value.upper()}")
    if getattr(job, "is_resumed", False):
        lines.append(f"- **Resumed session of:** `{job.session_id}`")
    lines.append(f"- **Model:** {model_str}")
    lines.append(f"- **Elapsed:** {elapsed_str}")
    if job.cwd:
        lines.append(f"- **CWD:** `{job.cwd}`")
    if job.pid:
        lines.append(f"- **PID:** {job.pid}")
    if job.has_exit:
        lines.append(f"- **Exit code:** {job.exit_code}")
    if getattr(job, "reason", None):
        lines.append(f"- **Reason:** {job.reason}")
    if getattr(job, "boot_id", None):
        lines.append(f"- **Boot ID:** `{job.boot_id}`")
    if job.status.value == "incomplete":
        lines.append("")
        lines.append(
            "> ⚠️ **INCOMPLETE** — the job did not emit a completion marker "
            "(`agent_settled`). The text below is the last message the agent "
            "produced, not a finished answer."
        )
    if job.final_answer:
        lines.append("")
        if job.status.value == "incomplete":
            lines.append("**Last message (incomplete):**")
        else:
            lines.append("**Final answer:**")
        lines.append("")
        lines.append("```")
        lines.append(_truncate(job.final_answer, 500))
        lines.append("```")
    else:
        lines.append("")
        lines.append("_(no final answer recorded yet)_")

    return "\n".join(lines)


def render_job_list(jobs: list["Job"]) -> str:
    """Tabular list of jobs."""
    if not jobs:
        return "No jobs found."

    lines = []
    lines.append(f"{'ID':<10} {'STATUS':<10} {'ELAPSED':<10} {'MODEL':<25} {'PROMPT SNIPPET'}")
    lines.append("-" * 80)

    now = _jobs_now()
    for job in jobs:
        elapsed = _job_elapsed(job, now)
        elapsed_str = _format_elapsed(elapsed)

        status = job.status.value.upper()
        model = job.resolved_model or "(default)"
        if job.resolved_provider:
            model = f"{job.resolved_provider}/{model}"

        prompt_snippet = _truncate(job.prompt, 30)
        lines.append(f"{job.id:<10} {status:<10} {elapsed_str:<10} {model:<25} {prompt_snippet}")

    return "\n".join(lines)


def render_quarantined(job_ids: list[str]) -> str:
    """Table of quarantined (unreadable) job records."""
    if not job_ids:
        return ""
    lines = []
    lines.append(f"{'ID':<10} {'STATUS':<10} {'NOTE'}")
    lines.append("-" * 80)
    for job_id in job_ids:
        lines.append(
            f"{job_id:<10} {'UNREADABLE':<10} job.json could not be parsed — quarantined"
        )
    return "\n".join(lines)


def render_pending_callbacks(entries: list[dict]) -> str:
    """Render the Pending callbacks section (undelivered inbox envelopes).

    Each line is the pull-path summary of one envelope: its id, its type,
    whether the session it targets still exists, and how old it is.
    """
    if not entries:
        return ""

    lines = [f"Pending callbacks ({len(entries)}):"]
    for entry in entries:
        target = entry.get("target_session") or "(unknown session)"
        state = "session alive" if entry.get("target_session_alive") else "session gone"
        age = _format_elapsed(entry.get("age_s"))
        lines.append(
            f"  {entry.get('id', '?'):<10} {entry.get('type', '?'):<16} "
            f"{state:<14} {age:<8} target {target}"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Events / peek rendering
# ---------------------------------------------------------------------------

import json
from pathlib import Path
from .jobs import events_path as _events_path, Job


# Boundary event types that carry meaningful state transitions.
# All other event types (message_update, tool_execution_update, etc.) are noise
# and excluded from the peek digest per the spec.
_BOUNDARY_TYPES = frozenset([
    "message_start",
    "message_end",
    "tool_execution_start",
    "tool_execution_end",
    "turn_start",
    "turn_end",
])


def render_peek(job_id: str, n: int = 20, *, full: bool = False) -> str:
    """Build a boundary-only digest of the last N boundary events.

    Filters to ``message_start``/``message_end``/``tool_execution_start``/
    ``tool_execution_end``/``turn_start``/``turn_end`` only.  ``message_update``
    deltas and other transient event types are excluded.

    Each digest line shows: timestamp, event type, role, and a summary of
    the content (tool name + args, or assistant text truncated to ~120 chars).

    With ``full=True``, tool result payloads are included truncated to 2 KB
    each instead of the abbreviated 80-char summary.
    """
    events_file = _events_path(job_id)
    if not events_file.is_file():
        return f"No events file found for job {job_id}."

    try:
        raw = events_file.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return f"Error reading events: {e}"

    all_lines = [l.strip() for l in raw.splitlines() if l.strip()]
    if not all_lines:
        return f"No events yet for job {job_id}."

    # Collect all boundary events in order
    boundary_events: list[dict] = []
    for line in all_lines:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") in _BOUNDARY_TYPES:
            boundary_events.append(ev)

    if not boundary_events:
        return f"No boundary events yet for job {job_id}."

    # Take last n
    recent = boundary_events[-n:]

    lines: list[str] = []
    lines.append(f"# Last {len(recent)} boundary event(s) for job {job_id}")
    if full:
        lines.append("*(full mode — tool results included, truncated to 2 KB)*")
    lines.append("")

    for ev in recent:
        ev_type = ev.get("type", "?")
        lines.append(_digest_line(ev, full=full))
        lines.append("")

    return "\n".join(lines)


def _digest_line(ev: dict, *, full: bool = False) -> str:
    """Render one boundary event as a compact one-line digest."""
    ev_type = ev.get("type", "?")
    role = ""

    # message events store role inside a "message" dict
    if "message" in ev:
        role = ev["message"].get("role", "")
        content = ev["message"].get("content", [])
    else:
        content = ev.get("content", [])

    type_str = f"[{ev_type}]" if role else f"[{ev_type}]"
    role_str = f"({role})" if role else ""

    summary = _summarize_content(content, full=full)
    if summary:
        return f"{type_str}{role_str} {summary}"
    return f"{type_str}{role_str}"


def _summarize_content(content: list, *, full: bool = False) -> str:
    """Summarize message content blocks for the digest."""
    if not isinstance(content, list):
        return ""

    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue

        btype = block.get("type", "")

        if btype == "tool_use":
            name = block.get("name", "?")
            raw_input = block.get("input", {})
            # Summarize args: show key=value pairs, truncate overall
            try:
                input_str = json.dumps(raw_input, separators=(",", ":"))
            except (TypeError, ValueError):
                input_str = str(raw_input)
            parts.append(f"call {name}({_truncate(input_str, 100)})" if input_str else f"call {name}()")

        elif btype == "tool_result":
            result_text = ""
            result_content = block.get("content", [])
            if isinstance(result_content, list):
                for rb in result_content:
                    if isinstance(rb, dict) and rb.get("type") == "text":
                        result_text = rb.get("text", "")
                        break
            if full:
                # Include full tool result, truncated to 2 KB
                parts.append(f"→ {_truncate(result_text, 2048)}")
            else:
                # Abbreviated: first 120 chars
                parts.append(f"→ {_truncate(result_text, 120)}")

        elif btype == "text":
            text = block.get("text", "")
            parts.append(_truncate(text, 120))

        elif btype == "thinking":
            # Skip thinking blocks in digest (they're verbose and not actionable)
            continue

    return " | ".join(parts)


def _has_settled_event(lines: list[str]) -> bool:
    """True when one of ``lines`` is a *real* completion event.

    F-37: the completion test parses the events; it never greps the raw
    text.  A tool payload that merely *mentions* ``agent_settled`` must not
    end the follow.
    """
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(ev, dict):
            continue
        if ev.get("type") in ("agent_settled", "agent_end"):
            return True
    return False


def tail_events(
    job_id: str,
    *,
    timeout_s: float = 60.0,
    poll_interval_s: float = 0.5,
    chunk_size: int = 8192,
) -> "Generator[str, None, None]":
    """Generator: yield new chunks from the events file as they appear.

    Stops when:
    - a real completion event (``agent_settled`` / ``agent_end``) is parsed
      from the stream, or
    - the job reaches a terminal state in job.json (ok/failed/killed/
      orphaned/incomplete) — the record is healed with ``patch_exit`` first
      (F-34), or
    - ``timeout_s`` elapses.

    ``timeout_s == 0`` performs exactly one read and then exits (F-33).
    """
    import time as _time

    events_file = _events_path(job_id)
    if not events_file.is_file():
        return  # type: ignore[return-value]

    try:
        fd = os.open(str(events_file), os.O_RDONLY)
    except OSError:
        return  # type: ignore[return-value]

    pos = 0
    pending = ""       # trailing partial line, not yet yielded
    settled = False    # a real completion event was parsed
    deadline = _time.monotonic() + timeout_s
    first = True

    try:
        while True:
            # F-33: the deadline is checked *after* the first read, so
            # ``--timeout 0`` still yields one read before exiting.
            if not first and _time.monotonic() >= deadline:
                return

            os.lseek(fd, pos, os.SEEK_SET)
            chunk = os.read(fd, chunk_size)
            if not chunk:
                # No new data: flush a trailing partial line, heal the
                # record (F-34) and check for completion.
                if pending:
                    tail, pending = pending, ""
                    yield tail

                from . import jobs as _j
                job = _j.read_job(job_id)
                if job is not None:
                    job = _j.patch_exit(job)
                    if job.status.value not in ("pending", "running"):
                        return
                if settled:
                    return
                if _time.monotonic() >= deadline:
                    return
                _time.sleep(poll_interval_s)
                continue

            first = False
            pos += len(chunk)
            text = pending + chunk.decode("utf-8", errors="replace")
            lines = text.split("\n")
            pending = lines.pop()      # trailing (possibly partial) line
            complete = "\n".join(lines)
            if complete:
                # F-37: parse the events, do not grep the text.
                if _has_settled_event(lines):
                    settled = True
                yield complete + "\n"
    finally:
        os.close(fd)


def render_tail(job_id: str, timeout_s: float = 60.0) -> str:
    """Legacy wrapper: collect all output from ``tail_events`` into a string.

    For programmatic use prefer ``tail_events`` directly; this exists for
    any callers that expected the old blocking-return API.
    """
    return "".join(tail_events(job_id, timeout_s=timeout_s))


# ---------------------------------------------------------------------------
# Progress check rendering (loop detection)
# ---------------------------------------------------------------------------

def render_progress(
    report: "ProgressReport",
    *,
    job: Optional["Job"] = None,
    elapsed_s: Optional[float] = None,
) -> str:
    """Render the ACTIVE / NO-PROGRESS verdict and its evidence trail.

    The verdict is the first token of the output so a caller can read it
    with a one-line shell test.  Everything below it is evidence: the
    repeated result, the window span, and the last turn timestamp.
    """
    job_id = job.id if job is not None else "(unknown)"
    status = job.status.value.upper() if job is not None else "UNKNOWN"

    lines: list[str] = []
    lines.append(
        f"{report.verdict}  {job_id}  (job {status}, {_format_elapsed(elapsed_s)} elapsed)"
    )

    window_count = len(report.windows)
    repeated_count = _common_digest_count(report)
    lines.append(
        f"  {window_count} window{_plural(window_count)} compared, "
        f"{report.total_results} tool result{_plural(report.total_results)}, "
        f"{repeated_count} result{_plural(repeated_count)} repeated in "
        f"{window_count}/{window_count} windows"
    )

    if report.insufficient_windows:
        lines.append(f"  {report.reason}")

    if not report.active and report.repeated is not None:
        lines.append(
            f"  repeated:  {report.repeated.tool}  \"{report.repeated.preview}\""
        )
    elif report.windows and report.windows[-1].results:
        newest = report.windows[-1].results[-1]
        lines.append(f"  newest result:  {newest.tool}  \"{newest.preview}\"")

    span = _format_window_span(report)
    if span:
        lines.append(f"  window span: {span}")

    last_turn = _format_last_turn(report)
    if last_turn:
        lines.append(f"  last turn:   {last_turn}")

    if report.new_turn_content:
        lines.append("  new turn content in the compared windows")
    else:
        lines.append("  no new turn content in the compared windows")

    if report.call_hint:
        lines.append(f"  same call repeated: {report.call_hint}")

    return "\n".join(lines)


def progress_payload(
    report: "ProgressReport",
    *,
    job: Optional["Job"] = None,
    elapsed_s: Optional[float] = None,
) -> dict:
    """Machine-readable view of a progress report (the ``--json`` shape)."""
    window_count = len(report.windows)
    span = _window_span(report)
    return {
        "id": job.id if job is not None else None,
        "verdict": report.verdict,
        "active": report.active,
        "reason": report.reason,
        "job_status": job.status.value if job is not None else None,
        "elapsed_s": elapsed_s,
        "windows_compared": window_count,
        "results_per_window": [len(w.results) for w in report.windows],
        "total_results": report.total_results,
        "repeated": (
            None
            if report.repeated is None
            else {
                "tool": report.repeated.tool,
                "digest": report.repeated.digest,
                "preview": report.repeated.preview,
                "windows": report.repeated_windows,
            }
        ),
        "new_turn_content": report.new_turn_content,
        "window_span": span,
        "last_turn_at": _iso_utc(report.last_turn_ms),
        "last_turn_age_s": _last_turn_age_s(report),
        "call_hint": report.call_hint,
    }


def _common_digest_count(report: "ProgressReport") -> int:
    """How many result digests occur in *every* compared window."""
    digest_sets = [{r.digest for r in w.results} for w in report.windows]
    if not digest_sets:
        return 0
    common = set(digest_sets[0])
    for digests in digest_sets[1:]:
        common &= digests
    return len(common)


def _window_span(report: "ProgressReport") -> Optional[dict]:
    """The ISO span of the compared windows (``None`` without timestamps)."""
    start_ms = None
    end_ms = None
    for window in report.windows:
        if window.start_ms is not None:
            start_ms = window.start_ms if start_ms is None else min(start_ms, window.start_ms)
        if window.end_ms is not None:
            end_ms = window.end_ms if end_ms is None else max(end_ms, window.end_ms)
    if start_ms is None or end_ms is None:
        return None
    return {
        "start": _iso_utc(start_ms),
        "end": _iso_utc(end_ms),
        "seconds": round((end_ms - start_ms) / 1000.0, 3),
    }


def _format_window_span(report: "ProgressReport") -> Optional[str]:
    """Human-readable window span, e.g. ``2026-11-17 13:12:03 → 13:42:11 ACST``."""
    start_ms = None
    end_ms = None
    for window in report.windows:
        if window.start_ms is not None:
            start_ms = window.start_ms if start_ms is None else min(start_ms, window.start_ms)
        if window.end_ms is not None:
            end_ms = window.end_ms if end_ms is None else max(end_ms, window.end_ms)
    if start_ms is None or end_ms is None:
        return None

    start_label = format_for_display(
        datetime.fromtimestamp(start_ms / 1000.0), include_seconds=True
    )
    end_label = format_for_display(
        datetime.fromtimestamp(end_ms / 1000.0), include_seconds=True
    )
    tz_label = end_label.rsplit(" ", 1)[-1]
    start_text = start_label.rsplit(" ", 1)[0]
    end_text = end_label.rsplit(" ", 1)[0]
    duration = _format_elapsed((end_ms - start_ms) / 1000.0)
    return f"{start_text} → {end_text} {tz_label} ({duration})"


def _format_last_turn(report: "ProgressReport") -> Optional[str]:
    """Human-readable last turn timestamp with its age."""
    if report.last_turn_ms is None:
        return None
    label = format_for_display(
        datetime.fromtimestamp(report.last_turn_ms / 1000.0), include_seconds=True
    )
    age = _last_turn_age_s(report)
    if age is None:
        return label
    return f"{label} ({_format_elapsed(age)} ago)"


def _last_turn_age_s(report: "ProgressReport") -> Optional[float]:
    """Seconds since the last assistant turn, or ``None`` without a timestamp."""
    if report.last_turn_ms is None:
        return None
    age = time.time() - report.last_turn_ms / 1000.0
    return round(age, 3)


def _iso_utc(timestamp_ms: Optional[int]) -> Optional[str]:
    """Unix-ms timestamp as an ISO-8601 UTC instant (``...Z``)."""
    if timestamp_ms is None:
        return None
    dt = datetime.fromtimestamp(timestamp_ms / 1000.0, tz=timezone.utc)
    return dt.replace(tzinfo=None).isoformat(timespec="milliseconds") + "Z"


def _plural(count: int) -> str:
    """``""`` for one, ``"s"`` otherwise."""
    return "" if count == 1 else "s"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _format_timeout(timeout_s: Optional[int]) -> str:
    """Render a timeout value.  ``None`` means "no timeout" (unbounded)."""
    if timeout_s is None:
        return "none (unbounded)"
    return f"{timeout_s}s"


def _truncate(s: str, max_len: int) -> str:
    if len(s) <= max_len:
        return s
    return s[:max_len] + "…"


def _truncate_bytes(s: str, max_bytes: int) -> str:
    b = s.encode("utf-8")
    if len(b) <= max_bytes:
        return s
    # Find a code-point boundary
    cut = max_bytes
    while cut > 0 and (ord(s[cut - 1]) & 0xdc00) == 0xdc00:
        cut -= 1
    return s[:cut] + "\n…[truncated]"


def _format_elapsed(seconds: Optional[float]) -> str:
    if seconds is None:
        return "unknown"
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}h{m:02d}m"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def _jobs_now() -> float:
    import time
    return time.time()


def _job_elapsed(job: "Job", now: float) -> Optional[float]:
    if job.spawn_time:
        return now - job.spawn_time
    return None


# Re-export Job for type hints
from .jobs import Job
