"""Per-job watchdog for background subagent jobs.

A background job has no daemon watching it: the CLI exits right after the
spawn and the record is settled *lazily*, the next time somebody looks.
That is fine for the record, but it means nobody is told when the job
finishes.

This module is the "somebody".  For one job, a short-lived **watcher
process** is launched: it polls the job's liveness (with the existing
PID-reuse guard), and when the job dies it

1. runs the *existing* lazy exit path (``jobs.patch_exit``) so the record
   settles exactly as a polled one would, and
2. writes a ``job.finished`` envelope into the dispatching pi session's
   inbox (``inbox.deliver_envelope``).

The watcher is **not** a daemon: its lifetime is the job's lifetime.  It
polls one pid, writes one file, and exits.

A **sync** spawn never gets a watcher: the blocking CLI is itself the
watcher (it holds the turn and prints the result), so a callback would
duplicate the delivery.  The launcher therefore lives in the background
spawn path only.

Launch shape (see :func:`launch_watcher`)::

    sys.executable -m my_extensions.subagent.watch <job-id>

detached (its own session / process group), with stdout and stderr
redirected to ``<job-dir>/watch.log``.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from . import inbox as _inbox
from . import jobs as _jobs

# How often the watcher checks the job's liveness.
WATCH_POLL_INTERVAL_S = 2.0

# The watcher's debug log, next to the job's other files.
WATCH_LOG_NAME = "watch.log"

# How much of the final answer travels in the envelope.
EXCERPT_CHARS = 500

# How much of the job prompt travels in the envelope.
PROMPT_CHARS = 80


# ---------------------------------------------------------------------------
# Envelope construction
# ---------------------------------------------------------------------------

def format_duration(seconds: float) -> str:
    """``3m12s`` / ``1h04m`` / ``12s``."""
    seconds = max(0, int(seconds))
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}h{m:02d}m"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def _one_line(text: str, limit: int) -> str:
    flat = " ".join((text or "").split())
    if len(flat) > limit:
        return flat[: limit - 1].rstrip() + "…"
    return flat


def build_job_finished_envelope(job: "_jobs.Job") -> _inbox.Envelope:
    """Build the ``job.finished`` envelope for a settled job record."""
    status = job.status.value
    elapsed = (time.time() - job.spawn_time) if job.spawn_time else 0.0

    prompt = _one_line(job.prompt, PROMPT_CHARS)
    excerpt = _one_line(job.final_answer or "", EXCERPT_CHARS)

    lines = [
        f'Background job {job.id} ("{prompt}") finished: {status}, '
        f"{format_duration(elapsed)}."
    ]
    if excerpt:
        lines.append(f"Excerpt: {excerpt}")
    lines.append(f"Run `subagent result {job.id}` for the full output.")

    return _inbox.Envelope(
        id=_inbox.new_envelope_id(),
        type="job.finished",
        target_session=job.parent_session_id or "",
        created=time.time(),
        text="\n".join(lines),
        payload={
            "job_id": job.id,
            "status": status,
            "duration_s": round(elapsed, 1),
        },
    )


# ---------------------------------------------------------------------------
# The watcher
# ---------------------------------------------------------------------------

def watch_job(
    job_id: str,
    *,
    poll_interval_s: float = WATCH_POLL_INTERVAL_S,
    max_wait_s: Optional[float] = None,
) -> bool:
    """Wait for a job's death, settle its record, deliver the callback.

    Returns True when an envelope was delivered, False otherwise (no such
    job, no parent session, an unverifiable liveness, or a failed write).
    """
    job = _jobs.read_job(job_id)
    if job is None:
        return False

    # A job that was already settled when this watcher started has been
    # collected by somebody else — no callback for it.
    settled_at_start = job.exit_recorded or job.exit_code is not None

    deadline = None if max_wait_s is None else time.monotonic() + max_wait_s

    while True:
        liveness = _jobs.check_liveness(job)
        if liveness != "live":
            break
        if deadline is not None and time.monotonic() >= deadline:
            return False
        time.sleep(poll_interval_s)

    if liveness == "unknown":
        # The PID-reuse guard cannot be applied (no recorded start_time).
        # "Unknown" is never "dead": leave the record alone — the lazy
        # path settles it on the next CLI touch.
        return False

    # The job is dead: settle the record through the *existing* lazy exit
    # path, so the watcher and a polled reader agree on the outcome.
    # The record is re-read first — it is the freshest evidence, and a
    # record that has been swept away means the job is gone and there is
    # nobody left to tell.
    fresh = _jobs.read_job(job_id)
    if fresh is None:
        return False
    settled = _jobs.patch_exit(fresh)

    if settled_at_start:
        return False

    session_id = settled.parent_session_id
    if not session_id:
        # Dispatched outside a pi session: nobody to call back.
        return False

    envelope = build_job_finished_envelope(settled)
    _inbox.deliver_envelope(session_id, envelope)
    return True


# ---------------------------------------------------------------------------
# Launching the watcher
# ---------------------------------------------------------------------------

def watch_log_path(job_id: str) -> Path:
    """Where the watcher's stdout/stderr go."""
    return _jobs._job_dir(job_id) / WATCH_LOG_NAME


def launch_watcher(job_id: str) -> Optional[int]:
    """Launch the detached watcher for ``job_id``.

    Returns the watcher's pid, or None when it could not be launched
    (the job still runs; the record remains the source of truth).
    """
    log_path = watch_log_path(job_id)
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log = open(log_path, "ab", 0)
    except OSError:
        return None

    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "my_extensions.subagent.watch", job_id],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    except OSError:
        return None
    finally:
        try:
            log.close()
        except OSError:
            pass

    return proc.pid


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main(argv: Optional[list[str]] = None) -> int:
    """``python -m my_extensions.subagent.watch <job-id>``."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        sys.stderr.write("usage: python -m my_extensions.subagent.watch <job-id>\n")
        return 2

    job_id = args[0]
    try:
        delivered = watch_job(job_id)
    except Exception as exc:  # noqa: BLE001 — the watcher must never crash loudly
        sys.stderr.write(f"watcher failed for {job_id}: {type(exc).__name__}: {exc}\n")
        return 1

    if not delivered:
        sys.stderr.write(f"watcher for {job_id}: nothing delivered\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
