"""Job store: create, read, patch, liveness check, orphan detection.

Job id charset: ``s-`` + 5 lowercase alphanumerics (genesis style).
Store location: ``~/.pi/agent/subagent-jobs/<jobid>/``.

Files per job:
    job.json        # id, prompt, params, resolved model, cwd, pid, pgrp,
                   # start_time, spawn_time, mode, status, exit_code (absent until exit),
                   # parent_session_id / parent_session_file (the dispatching
                   # pi session — the callback's return address)
    events.jsonl    # pi --mode json stream (stdout redirection)
    stderr.log      # pi stderr

Liveness: ``os.kill(pid, 0)`` + compare /proc/<pid>/stat start time
against the recorded start time (PID-reuse guard).  A *missing* recorded
start_time yields ``unknown`` — never ``live`` (F-11).

Orphan: job.json says running, PID check says dead, no exit recorded.

Timeout enforcement (F-07): a background job's ``--timeout`` is enforced
**lazily** — inside ``patch_exit``, i.e. the next time a store-touching
command walks the record.  There is no daemon, so the bound is honoured only
when somebody looks.
"""

from __future__ import annotations

import json
import os
import random
import shutil
import string
import time
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Literal, Optional

from my_extensions.utils.fs import write_json

from . import proc as _proc

# Store root
STORE_ROOT = Path.home() / ".pi" / "agent" / "subagent-jobs"

# Byte cap for the per-job events file (F-15).  The file is bounded in
# *bytes*, not in event count: a stream of ``message_update`` deltas is
# mostly noise but can reach tens of megabytes.
MAX_EVENTS_FILE_BYTES = 2 * 1024 * 1024  # 2 MB

# Unreadable records are moved here instead of being silently skipped.
QUARANTINE_DIRNAME = "quarantine"

# A pending / running record older than this is considered leaked and is
# swept (patched to ``failed`` with a reason, then deleted).
STALE_JOB_THRESHOLD_S = 2 * 3600  # 2 hours

# Job id alphabet
_ID_ALPHABET = string.ascii_lowercase + string.digits


def _generate_id() -> str:
    """Generate a unique-ish short id: s- + 5 lowercase alphanumerics."""
    chars = "".join(random.choices(_ID_ALPHABET, k=5))
    return f"s-{chars}"


def ensure_store() -> None:
    """Ensure the store root directory exists."""
    STORE_ROOT.mkdir(parents=True, exist_ok=True)


@dataclass
class JobStatus:
    value: Literal[
        "pending", "running", "ok", "failed", "killed", "orphaned", "incomplete"
    ]

    def __str__(self) -> str:
        return self.value





@dataclass
class Job:
    id: str
    prompt: str
    mode: Literal["single", "batch"] = "single"
    status: JobStatus = field(default_factory=lambda: JobStatus("pending"))

    # Spawn params (what was passed to this CLI)
    timeout: Optional[int] = None          # seconds (None = no timeout: unbounded)
    yolo: bool = True
    cwd: Optional[str] = None

    # The pi session this job points at.
    #
    # ``None`` for a normal spawn: the session id *is* the job id, so the
    # record does not need to carry it.  A *resume* job carries the ORIGINAL
    # session id here, so the record knows which transcript it appends to
    # even though its own job id is new.  Legacy records (field absent)
    # resolve to the job id — see :attr:`target_session_id`.
    session_id: Optional[str] = None

    # Resolved model
    resolved_provider: Optional[str] = None
    resolved_model: Optional[str] = None
    resolved_thinking: Optional[str] = None
    resolved_source: str = "pi-default"

    # Process info (populated at spawn time)
    pid: Optional[int] = None
    pgrp: Optional[int] = None   # process group id
    start_time: Optional[float] = None  # /proc/<pid>/stat start_time (reboot-invariant)

    # Timing
    spawn_time: float = field(default_factory=lambda: time.time())
    exit_code: Optional[int] = field(default=None)  # None = not yet recorded

    # Derived from last event (for lazy exit patch)
    final_answer: Optional[str] = None

    # F-03: "the exit has been recorded" — separate from ``exit_code is not
    # None`` because a failed job may legitimately have no exit code.
    exit_recorded: bool = False

    # F-04: why a leaked record was failed (e.g. "spawn_failed", "stale_running")
    reason: Optional[str] = None

    # F-14: host boot identity at spawn time.  A recorded pid means nothing
    # across a reboot, so the boot id is what makes "dead" vs "recycled pid
    # after a reboot" distinguishable.
    boot_id: Optional[str] = None

    # The pi session that dispatched this job — the callback's return
    # address.  Captured from the spawn environment (``PI_SESSION_ID`` /
    # ``PI_SESSION_FILE``, which pi injects into every bash tool call).
    # ``None`` for a dispatch that did not come from a pi session.
    parent_session_id: Optional[str] = None
    parent_session_file: Optional[str] = None

    @property
    def has_exit(self) -> bool:
        return self.exit_code is not None

    @property
    def target_session_id(self) -> str:
        """The pi session this job points at.

        This is the ONE place that answers "which transcript does this job
        point at":  a normal spawn's session id is its own job id, a resume
        job carries the original session id in ``session_id``, and a legacy
        record (no ``session_id`` field) resolves to the job id.
        """
        return self.session_id or self.id

    @property
    def is_resumed(self) -> bool:
        """True when this job appends to a session minted by another job."""
        return bool(self.session_id) and self.session_id != self.id

    def to_dict(self) -> dict:
        d = asdict(self)
        # Serialize the JobStatus enum as a plain string
        d["status"] = self.status.value
        if d.get("session_id") is None:
            # A normal spawn points at its own session — keep the record
            # shaped exactly as it was before resume existed.
            d.pop("session_id", None)
        for optional in ("parent_session_id", "parent_session_file"):
            if d.get(optional) is None:
                d.pop(optional, None)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Job":
        if not isinstance(d, dict):
            raise TypeError("job record is not a JSON object")
        known = {f.name for f in fields(cls)}
        kwargs = {k: v for k, v in d.items() if k in known}
        for required in ("id", "prompt"):
            if required not in kwargs:
                raise KeyError(required)
        kwargs["status"] = JobStatus(kwargs.get("status", "pending"))
        if "exit_recorded" not in d:
            # Legacy record (written before the flag existed): treat a
            # recorded ok/killed outcome as "exit recorded" so we don't
            # re-derive and rewrite it on every poll.
            legacy_status = kwargs.get("status")
            legacy_status = legacy_status.value if hasattr(legacy_status, "value") else legacy_status
            if legacy_status in ("ok", "killed") or kwargs.get("exit_code") is not None:
                kwargs["exit_recorded"] = True
        return cls(**kwargs)


# ---------------------------------------------------------------------------
# Store operations
# ---------------------------------------------------------------------------

def _job_dir(job_id: str) -> Path:
    return STORE_ROOT / job_id


def create_job(
    prompt: str,
    *,
    mode: Literal["single", "batch"] = "single",
    timeout: Optional[int] = None,
    yolo: bool = True,
    cwd: Optional[str] = None,
    session_id: Optional[str] = None,
    resolved_provider: Optional[str] = None,
    resolved_model: Optional[str] = None,
    resolved_thinking: Optional[str] = None,
    resolved_source: str = "pi-default",
    parent_session_id: Optional[str] = None,
    parent_session_file: Optional[str] = None,
) -> Job:
    """Create a new job record and its directory.

    F-19: the TTL sweep runs here too, as the docstring of
    ``sweep_old_jobs`` always promised ("run on any command that touches the
    store (create_job, list_jobs)").
    """
    ensure_store()
    sweep_old_jobs()

    # The dispatching pi session is the callback's return address.  pi
    # injects PI_SESSION_ID / PI_SESSION_FILE into the environment of
    # every bash tool call, so a spawn run from a pi session captures them
    # for free; a spawn run from a plain shell captures nothing.
    if parent_session_id is None:
        parent_session_id = os.environ.get("PI_SESSION_ID") or None
    if parent_session_file is None:
        parent_session_file = os.environ.get("PI_SESSION_FILE") or None

    job_id = _generate_id()
    # Ensure uniqueness by regenerating if the dir already exists (collision improbable)
    while _job_dir(job_id).exists():
        job_id = _generate_id()

    job_dir = _job_dir(job_id)
    job_dir.mkdir(parents=True, exist_ok=True)

    job = Job(
        id=job_id,
        prompt=prompt,
        mode=mode,
        timeout=timeout,
        yolo=yolo,
        cwd=cwd,
        session_id=session_id,
        resolved_provider=resolved_provider,
        resolved_model=resolved_model,
        resolved_thinking=resolved_thinking,
        resolved_source=resolved_source,
        parent_session_id=parent_session_id,
        parent_session_file=parent_session_file,
    )

    _write_job(job)
    return job


def read_job_record(
    job_id: str,
) -> tuple[Optional[Job], Literal["ok", "absent", "unreadable"]]:
    """Read a job record, distinguishing *absent* from *present but unreadable*.

    Returns ``(job, state)`` where state is:
      - "ok"        → the record was read and parsed
      - "absent"    → there is no job.json for this id
      - "unreadable"→ job.json exists but could not be parsed (corrupt bytes,
                      unknown schema, permission error)
    """
    path = _job_dir(job_id) / "job.json"
    if not path.is_file():
        return None, "absent"
    try:
        raw = path.read_text(encoding="utf-8")
        d = json.loads(raw)
        return Job.from_dict(d), "ok"
    except (json.JSONDecodeError, TypeError, KeyError, ValueError, OSError):
        return None, "unreadable"


def read_job(job_id: str) -> Optional[Job]:
    """Read a job record. Returns None if not found *or* unreadable."""
    job, _state = read_job_record(job_id)
    return job


def patch_job(job: Job) -> None:
    """Write a job record back to disk."""
    _write_job(job)


def _write_job(job: Job) -> None:
    """Write job.json atomically (F-16).

    Uses the shared ``write_json(atomic=True)`` helper so a concurrent reader
    never observes a half-written file.  Shape stays indent-2 JSON so existing
    records remain readable.
    """
    path = _job_dir(job.id) / "job.json"
    write_json(path, job.to_dict(), atomic=True, mode=0o644)


def events_path(job_id: str) -> Path:
    return _job_dir(job_id) / "events.jsonl"


def stderr_path(job_id: str) -> Path:
    return _job_dir(job_id) / "stderr.log"


def read_stderr_tail(job_id: str, max_lines: int = 40) -> str:
    """Return a bounded tail of the job's stderr log (F-13).

    Returns "" when there is no stderr file or it is empty.
    """
    path = stderr_path(job_id)
    if not path.is_file():
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    return "\n".join(lines[-max_lines:])


# ---------------------------------------------------------------------------
# Liveness detection
# ---------------------------------------------------------------------------

def _read_proc_start_time(pid: int) -> Optional[float]:
    """Read the start_time (field 19, 0-indexed 18) from /proc/<pid>/stat.

    Returns the start_time in clock ticks (same units as os.times()).
    Returns None if the process is gone.
    """
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        # The stat file is: pid (comm) state ... start_time ...
        # comm can contain spaces/paren so split from the right.
        # Find the last ')' to split reliably.
        last_paren = stat.rfind(")")
        if last_paren == -1:
            return None
        fields = stat[last_paren + 2:].split()
        # start_time is field 20 (0-indexed 19) after comm (pid=1, comm=2, state=3...)
        if len(fields) < 20:
            return None
        return float(fields[19])
    except (FileNotFoundError, PermissionError, ValueError, OSError):
        return None


def read_proc_start_time(pid: int) -> Optional[float]:
    """Public alias for the /proc start-time read (the PID-reuse guard).

    ``spawn.py`` uses this instead of reaching into the private symbol.
    """
    return _read_proc_start_time(pid)


def check_liveness(job: Job) -> Literal["live", "dead", "unknown"]:
    """Check whether the process is still running (not a zombie).

    Uses /proc/<pid>/status to check the process state.
    - 'Z (zombie)' or gone → dead
    - any other state → live (or unknown if no PID)
    
    PID-reuse guard: if the process exists but the start_time in
    /proc/<pid>/stat differs from the recorded start_time, the PID
    was reused by a new process → dead.

    F-11: when the recorded ``start_time`` is missing the guard cannot be
    applied, so the answer is ``"unknown"`` — *not* ``"live"``.  A recycled
    pid must never read as a running job.
    """
    if job.pid is None:
        return "unknown"

    pid = job.pid
    recorded_start = job.start_time

    # Step 1: check if process exists and its state
    try:
        status = Path(f"/proc/{pid}/status").read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, PermissionError, OSError):
        return "dead"

    # Step 2: parse the State line (e.g. "State:\tS (sleeping)")
    for line in status.splitlines():
        if line.startswith("State:"):
            state = line.split("\t", 1)[1]
            if state.startswith("Z"):  # Z (zombie)
                return "dead"
            break

    # Step 3: check start_time to guard against PID reuse
    current_start = _read_proc_start_time(pid)
    if current_start is None:
        return "dead"

    if recorded_start is None:
        # F-11: no recorded start_time → the PID-reuse guard is disabled.
        # "unknown" is the honest answer; "live" would let a recycled pid
        # masquerade as a running job forever.
        return "unknown"

    if current_start != recorded_start:
        # PID was reused by a different process
        return "dead"

    return "live"


# ---------------------------------------------------------------------------
# Lazy exit patch
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Event stream parsing (shared by the background and sync paths)
# ---------------------------------------------------------------------------

@dataclass
class EventScan:
    """Summary of a pi ``--mode json`` event stream."""

    last_event: Optional[dict] = None
    last_assistant_message: Optional[dict] = None
    agent_settled: bool = False
    saw_error: bool = False
    final_answer: Optional[str] = None


def scan_event_lines(lines: Iterable[str]) -> EventScan:
    """Scan an iterable of raw event lines and summarise the stream.

    This is the single event parser used by both the background path (which
    reads ``events.jsonl``) and the sync path (which reads stdout from a
    pipe).  Real pi emits ``message_start`` / ``message_end`` events with the
    role nested inside a ``message`` object.
    """
    scan = EventScan()

    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(event, dict):
            continue

        scan.last_event = event
        event_type = event.get("type")

        if event_type == "agent_settled":
            scan.agent_settled = True
        elif event_type == "error":
            scan.saw_error = True
        elif event_type == "message_end":
            message = event.get("message")
            if isinstance(message, dict) and message.get("role") == "assistant":
                scan.last_assistant_message = message

    scan.final_answer = _text_from_content(scan.last_assistant_message)
    return scan


def _text_from_content(message: Optional[dict]) -> Optional[str]:
    """Extract the last text block from a message dict (if any)."""
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if not isinstance(content, list):
        return None
    for block in reversed(content):
        if isinstance(block, dict) and block.get("type") == "text":
            return block.get("text")
    return None


def extract_final_answer(lines: Iterable[str]) -> Optional[str]:
    """Return the last assistant message text from an event stream.

    ``None`` when there is no assistant ``message_end`` with text.
    """
    return scan_event_lines(lines).final_answer


def escalate_status(
    status: str, exit_code: Optional[int]
) -> str:
    """Escalate a derived status using a *known* exit code.

    An exit code may escalate ``incomplete`` to ``failed``, but it never
    promotes anything to ``ok`` — only the positive completion marker
    (``agent_settled``) can do that.
    """
    if status == "incomplete" and exit_code is not None and exit_code != 0:
        return "failed"
    return status


def _classify_scan(
    scan: EventScan, known_exit_code: Optional[int]
) -> tuple[
    Literal["ok", "failed", "killed", "orphaned", "incomplete"],
    Optional[int],
    Optional[str],
]:
    """Classify a scanned event stream.

    This is the single classifier shared by the background path (which reads
    ``events.jsonl``) and the sync path (which knows the child's exit code).
    """
    final_answer = scan.final_answer

    # A negative exit code means the child was terminated by a signal
    # (SIGTERM / SIGKILL / …).  That is a *kill*, not a failure of its own
    # accord — report it as such.
    if known_exit_code is not None and known_exit_code < 0:
        return "killed", known_exit_code, final_answer

    # A known non-zero exit code is a failure in its own right — whatever
    # the marker says.  (In background mode the exit code is unknown, so
    # this branch never fires there.)
    if known_exit_code is not None and known_exit_code != 0:
        return "failed", known_exit_code, final_answer

    # agent_settled means the job ran to completion cleanly, even if the
    # final message had no text (e.g. the agent wrote output to a file).
    if scan.agent_settled:
        return "ok", 0, final_answer

    # An explicit error event is a failure.
    if scan.saw_error:
        return "failed", 1, None

    # No completion marker but the agent did speak: the run is *incomplete*,
    # not ok.  The partial text is still captured and labelled as such.
    if final_answer is not None:
        return escalate_status("incomplete", known_exit_code), None, final_answer

    return "failed", None, None


def classify_stream(
    lines: Iterable[str], known_exit_code: Optional[int] = None
) -> tuple[
    Literal["ok", "failed", "killed", "orphaned", "incomplete"],
    Optional[int],
    Optional[str],
]:
    """Classify an in-memory event stream with a known exit code.

    Used by the sync batch path, which captures stdout in memory rather
    than writing an events file.  Same rules as
    :func:`derive_exit_from_events` — one classifier, two entry points.
    """
    return _classify_scan(scan_event_lines(lines), known_exit_code)


def derive_exit_from_events(
    job: Job, *, known_exit_code: Optional[int] = None
) -> tuple[
    Literal["ok", "failed", "killed", "orphaned", "incomplete"],
    Optional[int],
    Optional[str],
]:
    """Read events.jsonl and derive the outcome.

    Returns (status, exit_code, final_answer).
    exit_code is None if we can't determine it.

    Completion marker: pi's ``agent_settled`` event is the *only* positive
    signal that the job finished.  Absence of the marker is an
    absence-of-signal condition and yields ``incomplete`` (never ``ok``).
    The final answer is extracted from the last ``message_end`` with
    ``role: assistant`` anywhere in the file (not from the raw last-event
    line, which may be ``agent_settled``).
    """
    events_file = events_path(job.id)
    if not events_file.is_file():
        # No events file means the process was killed before writing anything.
        # With a known exit code (sync mode) we know the process *ran*, so the
        # honest verdict is "failed" (or "killed", if it died by a signal),
        # not "orphaned".
        if known_exit_code is not None:
            if known_exit_code < 0:
                return "killed", known_exit_code, None
            return "failed", known_exit_code, None
        # Surface as orphaned so the user can investigate.
        return "orphaned", None, None

    try:
        text = events_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "failed", None, None

    scan = scan_event_lines(text.splitlines())

    if scan.last_event is None and not scan.agent_settled:
        # Empty file — nothing to go on.
        if known_exit_code is not None:
            if known_exit_code < 0:
                # Terminated by a signal — killed, not failed.
                return "killed", known_exit_code, None
            return "failed", known_exit_code, None
        return "orphaned", None, None

    return _classify_scan(scan, known_exit_code)


def _timeout_exceeded(job: Job, now: Optional[float] = None) -> bool:
    """True when a running job is past its recorded ``--timeout`` bound."""
    if job.timeout is None or not job.timeout:
        return False
    if not job.spawn_time:
        return False
    now = now if now is not None else time.time()
    return (now - job.spawn_time) > job.timeout


def _host_rebooted(job: Job) -> bool:
    """True when the host's boot id differs from the one recorded at spawn."""
    if not job.boot_id:
        return False
    current = _proc.read_boot_id()
    if current is None:
        return False
    return current != job.boot_id


def patch_exit(job: Job) -> Job:
    """Idempotently patch exit info into a job whose CLI exited without doing it.

    Reads the last event, derives the outcome, and writes back.
    Returns the updated job.

    F-07: this is also where a background job's ``--timeout`` bound is
    enforced — **lazily**.  There is no daemon: the deadline is honoured the
    next time a store-touching command (``list``, ``status``, ``result``,
    ``peek``, ``tail``) walks this record.  The bound therefore holds as
    long as somebody looks; it is not timely.
    """
    # F-03: the "exit has been recorded" flag (not ``exit_code is not None``)
    # is what makes this idempotent — a failed job may have no exit code.
    if job.exit_recorded or job.exit_code is not None:
        return job

    liveness = check_liveness(job)

    if liveness == "live":
        # F-07: lazy enforcement of the background --timeout bound.
        if _timeout_exceeded(job):
            outcome = _proc.terminate_group(job.pid, job.pgrp)
            if outcome == "could-not-verify":
                # Could not stop it — leave the record alone and try again
                # on the next pass.
                return job
            # The kill intent is recorded, so the classifier's answer is
            # overridden: this run was terminated, not completed.
            _status, _code, final_answer = derive_exit_from_events(job)
            job.status = JobStatus("killed")
            job.exit_code = None
            job.reason = "timeout"
            if final_answer:
                job.final_answer = final_answer
            job.exit_recorded = True
            patch_job(job)
            truncate_events_file(job.id)
            return job
        # Still running — don't patch yet
        return job

    if liveness == "unknown":
        # Not started yet, or the PID-reuse guard could not be applied —
        # don't patch.
        return job

    # Dead or orphaned
    status, exit_code, final_answer = derive_exit_from_events(job)

    # Priority: use what derive_exit found when it has a definite answer;
    # fall back to orphaned only when we cannot determine what happened.
    # The m-2 bug was: derive_exit("killed") was returned but discarded because
    # the orphan branch overrode it.
    definite = status in ("ok", "killed", "failed", "incomplete")
    if definite:
        job.status = JobStatus(status)
        job.exit_code = exit_code  # type: ignore[assignment]
    elif job.status.value == "running":
        # Process was recorded as running but is now dead without a clear outcome
        # (e.g. CLI was SIGKILLed mid-run, or the process died before emitting
        # agent_settled).  Surface it as orphaned so the user can investigate.
        job.status = JobStatus("orphaned")

    if final_answer:
        job.final_answer = final_answer

    # F-14: a recorded pid means nothing across a reboot — say so.
    if job.reason is None and _host_rebooted(job):
        job.reason = "host_rebooted"

    # Record that the exit outcome has been settled so the next poll is a no-op.
    job.exit_recorded = True

    patch_job(job)

    # Truncate events.jsonl (bounded growth, in bytes *and* in events)
    truncate_events_file(job.id)

    return job


# ---------------------------------------------------------------------------
# Orphan surfacing
# ---------------------------------------------------------------------------

def list_jobs(
    active_only: bool = False,
) -> list[Job]:
    """List all jobs in the store.

    If active_only=True, returns only jobs whose status is "running".
    Applies lazy exit patching so jobs that exited without a CLI writer
    show their correct status.  Also runs a TTL sweep on every call.
    """
    # TTL sweep runs on every list call (store-touching)
    sweep_old_jobs()
    if not STORE_ROOT.is_dir():
        return []

    jobs: list[Job] = []
    for job_dir in sorted(STORE_ROOT.iterdir()):
        if not job_dir.is_dir():
            continue
        if job_dir.name == QUARANTINE_DIRNAME:
            continue
        job, state = read_job_record(job_dir.name)
        if state == "unreadable":
            # F-05: don't hide it forever — quarantine it so the sweeper
            # can reclaim the disk.
            quarantine_job(job_dir.name)
            continue
        if job is None:
            continue
        # Lazy exit patch
        job = patch_exit(job)
        if active_only and job.status.value != "running":
            continue
        jobs.append(job)

    return jobs


# ---------------------------------------------------------------------------
# Quarantine (F-05)
# ---------------------------------------------------------------------------

def quarantine_dir(job_id: str) -> Path:
    """Directory holding the quarantined copy of an unreadable record."""
    return STORE_ROOT / QUARANTINE_DIRNAME / job_id


def quarantine_job(job_id: str) -> Optional[Path]:
    """Move an unreadable job directory into the quarantine area.

    The whole directory is preserved (``job.json`` + ``events.jsonl``) so the
    evidence survives; the sweep deletes quarantined directories under the
    normal retention window.
    """
    src = _job_dir(job_id)
    if not src.is_dir():
        return None
    dst = quarantine_dir(job_id)
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            shutil.rmtree(dst, ignore_errors=True)
        shutil.move(str(src), str(dst))
    except (OSError, shutil.Error):
        return None
    try:
        (dst / "quarantined_at").write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass
    return dst


def list_quarantined() -> list[str]:
    """Ids of job records currently in quarantine."""
    qroot = STORE_ROOT / QUARANTINE_DIRNAME
    if not qroot.is_dir():
        return []
    return sorted(d.name for d in qroot.iterdir() if d.is_dir())


_TERMINAL_STATUSES = frozenset(["ok", "failed", "killed", "orphaned", "incomplete"])

# Global retention config; set by CLI before any store-touching operation
_RETENTION_DAYS: int = 7
_ORPHAN_DAYS: int = 30


def _remove_job_dir(path: Path) -> bool:
    """Remove a job directory (best-effort)."""
    try:
        shutil.rmtree(path)
        return True
    except OSError:
        return False  # best-effort; another process may be touching it


def _is_stale(job: Job) -> Optional[str]:
    """Return a failure reason if the record is a leaked non-terminal one.

    - ``pending`` records never got a PID: the spawn died before it could
      start the child (or the CLI was killed in that window).
    - ``running`` records whose PID is no longer live.
    """
    status = job.status.value
    if status == "pending":
        return "spawn_failed"
    if status == "running":
        if check_liveness(job) in ("dead", "unknown"):
            return "stale_running"
    return None


def sweep_old_jobs(
    *, retention_days: Optional[int] = None, orphan_days: Optional[int] = None
) -> list[str]:
    """Delete terminal-state job directories older than their retention window.

    This is the O(jobs) bounded-growth mechanism from the spec.  Run on any
    command that touches the store (create_job, list_jobs).

    Terminal jobs (ok/failed/killed) are deleted after ``retention_days``.
    Orphaned jobs get ``orphan_days`` so there is time to investigate them.

    Additionally (F-04):
      - ``pending`` / dead ``running`` records older than
        ``STALE_JOB_THRESHOLD_S`` are patched to ``failed`` (with a reason)
        and then deleted — they are leaked store entries.
      - unreadable records (F-05) are quarantined, and quarantined
        directories are deleted under the normal retention window.

    Returns a list of deleted job ids.
    """
    if not STORE_ROOT.is_dir():
        return []

    now_s = time.time()
    ret_days = retention_days if retention_days is not None else _RETENTION_DAYS
    orphan_s_days = orphan_days if orphan_days is not None else _ORPHAN_DAYS
    retention_s = ret_days * 86400
    orphan_s = orphan_s_days * 86400
    deleted: list[str] = []

    for job_dir in sorted(STORE_ROOT.iterdir()):
        if not job_dir.is_dir():
            continue
        if job_dir.name == QUARANTINE_DIRNAME:
            continue

        job, state = read_job_record(job_dir.name)
        if state == "unreadable":
            # F-05: quarantine instead of silently skipping.
            quarantine_job(job_dir.name)
            continue
        if job is None:
            continue

        if job.status.value not in _TERMINAL_STATUSES:
            # F-04: leaked non-terminal record.
            age = now_s - (job.spawn_time or now_s)
            if age > STALE_JOB_THRESHOLD_S:
                reason = _is_stale(job)
                if reason:
                    job.status = JobStatus("failed")
                    job.reason = reason
                    job.exit_code = None
                    job.exit_recorded = True
                    try:
                        patch_job(job)
                    except OSError:
                        pass
                    if _remove_job_dir(job_dir):
                        deleted.append(job.id)
            continue  # still running or pending — otherwise skip

        age = now_s - (job.spawn_time or now_s)
        threshold = orphan_s if job.status.value == "orphaned" else retention_s
        if age > threshold:
            if _remove_job_dir(job_dir):
                deleted.append(job.id)

    deleted.extend(_sweep_quarantine(retention_s, now_s))

    return deleted


def _sweep_quarantine(retention_s: float, now_s: float) -> list[str]:
    """Delete quarantined records older than the retention window."""
    qroot = STORE_ROOT / QUARANTINE_DIRNAME
    if not qroot.is_dir():
        return []
    deleted: list[str] = []
    for entry in sorted(qroot.iterdir()):
        if not entry.is_dir():
            continue
        quarantined_at: Optional[float] = None
        marker = entry / "quarantined_at"
        if marker.is_file():
            try:
                quarantined_at = float(marker.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                quarantined_at = None
        if quarantined_at is None:
            try:
                quarantined_at = entry.stat().st_mtime
            except OSError:
                quarantined_at = now_s
        if now_s - quarantined_at > retention_s:
            if _remove_job_dir(entry):
                deleted.append(entry.name)
    return deleted


# Boundary types used by peek digest and truncate-on-completion.
# F-02: ``agent_settled`` / ``agent_end`` are the completion markers — they
# must survive truncation, otherwise the evidence that a job finished
# cleanly is destroyed.
_BOUNDARY_TYPES = frozenset([
    "message_start",
    "message_end",
    "tool_execution_start",
    "tool_execution_end",
    "turn_start",
    "turn_end",
    "agent_settled",
    "agent_end",
])


def truncate_events_file(
    job_id: str, *, keep: int = 500, max_bytes: int = MAX_EVENTS_FILE_BYTES
) -> bool:
    """Bound the events file in **bytes** *and* in event count.

    Two bounds are applied:

    1. Event count: only the last ``keep`` *boundary* events are kept.  The
       non-boundary events (``message_update`` deltas and friends) are noise.
    2. Byte size (F-15): the kept set is dropped from the front until the
       result fits in ``max_bytes``.  Without this, a stream whose bytes are
       dominated by deltas (or by one giant boundary event) stays huge even
       after the event-count truncation.

    Returns True if the file was rewritten, False otherwise.
    """
    events_file = events_path(job_id)
    if not events_file.is_file():
        return False

    try:
        raw = events_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False

    all_lines = [l.strip() for l in raw.splitlines() if l.strip()]
    if not all_lines:
        return False

    boundary_lines: list[str] = []
    for line in all_lines:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict) and ev.get("type") in _BOUNDARY_TYPES:
            boundary_lines.append(line)

    total_bytes = len(raw.encode("utf-8"))
    if len(boundary_lines) <= keep and total_bytes <= max_bytes:
        return False

    # Keep the last `keep` boundary lines; write them back preserving order.
    kept = boundary_lines[-keep:]

    # F-15: the output must be byte-bounded too.  Drop the oldest kept
    # events (never the last one — that is the completion marker).
    while len(kept) > 1 and _lines_bytes(kept) > max_bytes:
        kept.pop(0)

    truncated = ("\n".join(kept) + "\n") if kept else ""
    try:
        events_file.write_text(truncated, encoding="utf-8")
    except OSError:
        return False

    return True


def _lines_bytes(lines: list[str]) -> int:
    """Byte size of ``lines`` joined with newlines (plus a trailing newline)."""
    if not lines:
        return 0
    return sum(len(line.encode("utf-8")) for line in lines) + len(lines)
