"""Spawn a pi subagent.

Key design:
- Child is spawned in its own process group (start_new_session=True).
  Signalling the *group* — not just the child pid — is what actually stops a
  run: the tools pi spawns underneath it live in the same group (F-08).
- stdout is redirected to events.jsonl via --mode json.
- stderr goes to stderr.log.
- Liveness uses os.kill(pid, 0) + /proc/<pid>/stat start_time (PID-reuse guard).
- Background mode: CLI returns immediately after spawning.
- Sync mode: CLI blocks until the child exits, then records the outcome.
- Background mode also launches a per-job watchdog (``watch.py``) when
  the dispatch came from a pi session: it notices the job's death and
  pushes a ``job.finished`` envelope to that session's inbox.  Sync mode
  never gets one — the blocking CLI is itself the watcher.

Timeout semantics (honest version):

- **No default.**  ``--timeout`` is opt-in.  Without it a run is
  **unbounded**: the sync mode blocks until the child exits, and a
  background job is never killed by the timeout path.  A timeout must be a
  deliberate choice — a silent ceiling once killed a legitimate
  long-running build.
- **Sync mode**: the bound (when given) is a hard cap.  On timeout the
  whole process group is signalled — SIGTERM, a grace period, then SIGKILL
  — so no grandchild survives the timeout (F-08).
- **Background mode**: the ``--timeout`` bound is enforced **lazily**, by
  the store-touching commands (``list``/``status``/``result``/``peek``/
  ``tail``) the next time they walk the record (F-07).  There is no daemon:
  the bound holds as long as somebody looks.  It is not timely.
"""

from __future__ import annotations

import os
import subprocess
import threading
import time
from concurrent.futures import (
    FIRST_COMPLETED,
    CancelledError,
    ThreadPoolExecutor,
    wait,
)
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal, Optional

from . import jobs as _jobs
from . import proc as _proc
from .models import ResolvedModel, resolve_model, load_catalog, build_pi_argv, pi_which

PI_AUTO_ENV = "PI_PERMISSION_AUTO"
PI_BIN = "pi"

# Timeout bounds.
#
# There is deliberately **no default timeout**: ``--timeout`` is opt-in and
# an omitted value means "no timeout" (unbounded).  A silent ceiling once
# killed a legitimate long-running build, so a bound must be a deliberate
# choice by the caller.
#
# When a value *is* given it is honoured exactly: the only bound left is a
# floor of 1 second (a zero/negative timeout would mean "kill immediately",
# which is never what the caller meant).
MIN_TIMEOUT_S = 1

# Parallelism bounds
DEFAULT_PARALLELISM = 1
MIN_PARALLELISM = 1
MAX_PARALLELISM = 16

# Batch size cap
MAX_BATCH_SIZE = 32

# How much of the child's stdout is kept in memory for rendering.  The full
# stream lives in the job's events file; this is only the inline excerpt.
MAX_INLINE_OUTPUT_BYTES = 200_000

# How long to wait for the stdout/stderr reader threads to finish after the
# child is gone (F-08: the old code abandoned them after 1 s).
READER_JOIN_S = 5.0


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------

class SpawnError(Exception):
    def __init__(self, message: str, hint: Optional[str] = None):
        super().__init__(message)
        self.hint = hint


@dataclass
class TaskResult:
    index: int
    prompt: str
    status: Literal["ok", "failed", "killed", "skipped", "incomplete"]
    exit_code: int
    killed: bool
    duration_ms: int
    output: str       # raw stdout (JSON event stream)
    stderr: str
    error_message: Optional[str] = None
    final_answer: Optional[str] = None
    job_id: Optional[str] = None   # the store record for this task (if any)


@dataclass
class BatchResult:
    total: int
    parallelism: int
    on_failure: Literal["continue", "abort"]
    yolo: bool
    timeout_seconds: Optional[int]
    total_duration_ms: int
    results: list[TaskResult]


@dataclass
class SingleResult:
    yolo: bool
    timeout_seconds: Optional[int]
    result: TaskResult
    job_id: Optional[str] = None
    # The pi session the run appended to.  Equal to ``job_id`` for a normal
    # spawn; for a resume it is the ORIGINAL session id.
    session_id: Optional[str] = None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def spawn_single(
    prompt: str,
    *,
    cwd: Optional[str] = None,
    timeout: Optional[int] = None,
    yolo: bool = True,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    thinking: Optional[str] = None,
    background: bool = False,
    resume_session_id: Optional[str] = None,
    _pi_bin: Optional[str] = None,
    _fetch_impl: Optional[Callable[..., subprocess.Popen]] = None,
) -> SingleResult | str:
    """Spawn a single pi subagent.

    In sync mode (default): blocks until done, returns SingleResult.
    In background mode: returns the job id immediately.

    Both modes mint a job record, so a sync run is observable (status,
    result, kill) exactly like a background one (F-26).

    ``resume_session_id`` turns the spawn into a **resume**: the new job
    record carries that session id (``session_id``) and pi is told to open
    the EXISTING session (``--session <id>``) instead of creating a new
    one (``--session-id <id>``).  The dispatch machinery is unchanged —
    only the session addressing differs.

    Raises SpawnError on pre-flight failures.
    """
    # Pre-flight
    pi_bin = _pi_bin or pi_which()
    if pi_bin is None:
        raise SpawnError(
            f"`{PI_BIN}` not found on PATH. Install pi: npm install -g @earendil-works/pi-coding-agent",
            hint=None,
        )

    timeout_s = _normalize_timeout(timeout)

    # Resolve model. The catalog is a property of the dispatching context
    # (this process's cwd), not of --cwd: the subagent never reads the
    # catalog, the spawn command maps the archetype name to pi flags.
    # Keying on --cwd meant dispatches into worktrees (which carry no
    # catalog) silently lost archetype resolution.
    catalog = load_catalog(Path.cwd())
    resolved, warning = resolve_model(catalog, model)
    if provider is not None:
        resolved.provider = provider
    if thinking is not None:
        resolved.thinking = thinking

    if background:
        return _spawn_background(
            prompt=prompt,
            pi_bin=pi_bin,
            resolved=resolved,
            cwd=cwd,
            yolo=yolo,
            timeout=timeout_s,
            mode="single",
            session_id=resume_session_id,
            resume=resume_session_id is not None,
            _fetch_impl=_fetch_impl,
        )

    return _spawn_sync_single(
        prompt=prompt,
        pi_bin=pi_bin,
        resolved=resolved,
        cwd=cwd,
        yolo=yolo,
        timeout_s=timeout_s,
        session_id=resume_session_id,
        resume=resume_session_id is not None,
        _fetch_impl=_fetch_impl,
    )


def spawn_batch(
    prompts: list[str],
    *,
    cwd: Optional[str] = None,
    timeout: Optional[int] = None,
    yolo: bool = True,
    parallelism: int = 1,
    on_failure: Literal["continue", "abort"] = "continue",
    model: Optional[str] = None,
    provider: Optional[str] = None,
    thinking: Optional[str] = None,
    background: bool = False,
    _pi_bin: Optional[str] = None,
    _fetch_impl: Optional[Callable[..., subprocess.Popen]] = None,
) -> BatchResult | list[str]:
    """Spawn multiple pi subagents in parallel.

    In sync mode: blocks until all done, returns BatchResult.
    In background mode: returns list of job ids immediately.
    """
    if len(prompts) > MAX_BATCH_SIZE:
        raise SpawnError(
            f"Batch size {len(prompts)} exceeds cap of {MAX_BATCH_SIZE}. "
            "Split into multiple calls."
        )

    if not prompts:
        # F-20: an empty batch used to reach ThreadPoolExecutor(max_workers=0)
        # and blow up with a bare ValueError.
        raise SpawnError(
            "Batch prompt list is empty — nothing to spawn.",
            hint="Pass at least one prompt in --prompts.",
        )

    pi_bin = _pi_bin or pi_which()
    if pi_bin is None:
        raise SpawnError(
            f"`{PI_BIN}` not found on PATH. Install pi: npm install -g @earendil-works/pi-coding-agent",
        )

    timeout_s = _normalize_timeout(timeout)
    parallelism = _clamp(parallelism, MIN_PARALLELISM, MAX_PARALLELISM, DEFAULT_PARALLELISM)

    # Catalog resolution: process cwd, not --cwd (see _spawn_one).
    catalog = load_catalog(Path.cwd())
    resolved, warning = resolve_model(catalog, model)
    if provider is not None:
        resolved.provider = provider
    if thinking is not None:
        resolved.thinking = thinking

    if background:
        # F-25: honour --parallelism for background batches too.
        workers = min(parallelism, len(prompts))
        job_ids: list[Optional[str]] = [None] * len(prompts)
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = {
                ex.submit(
                    _spawn_background,
                    prompt=prompt,
                    pi_bin=pi_bin,
                    resolved=resolved,
                    cwd=cwd,
                    yolo=yolo,
                    timeout=timeout_s,
                    mode="batch",
                    _fetch_impl=_fetch_impl,
                ): i
                for i, prompt in enumerate(prompts)
            }
            for future in futures:
                job_ids[futures[future]] = future.result()
        return [jid for jid in job_ids if jid]

    return _spawn_sync_batch(
        prompts=prompts,
        pi_bin=pi_bin,
        resolved=resolved,
        cwd=cwd,
        yolo=yolo,
        timeout_s=timeout_s,
        parallelism=parallelism,
        on_failure=on_failure,
        _fetch_impl=_fetch_impl,
    )


# ---------------------------------------------------------------------------
# Sync spawn helpers
# ---------------------------------------------------------------------------

def _record_proc(job: "_jobs.Job", proc: subprocess.Popen) -> None:
    """Record the child's pid / group / start time on the job record.

    The start time is the PID-reuse guard: without it a recycled pid would
    read as "live" (F-11).
    """
    job.pid = proc.pid
    job.pgrp = _proc.safe_getpgid(proc.pid)
    job.start_time = _jobs.read_proc_start_time(proc.pid)
    job.status = _jobs.JobStatus("running")
    if not job.boot_id:
        job.boot_id = _proc.read_boot_id()
    try:
        _jobs.patch_job(job)
    except OSError:
        pass


def _build_job_argv(
    prompt: str,
    resolved: ResolvedModel,
    job: "_jobs.Job",
    *,
    pi_bin: str,
    resume: bool,
) -> list[str]:
    """Build pi's argv for a job.

    A normal spawn addresses the session it just minted with
    ``--session-id <job id>``.  A resume addresses the EXISTING session
    with ``--session <session id>``.  The two flags are never mixed.
    """
    if resume:
        return build_pi_argv(
            prompt,
            resolved,
            session_id=job.target_session_id,
            pi_bin=pi_bin,
            resume=True,
        )
    # The job id *is* the pi session id (F-26).
    return build_pi_argv(prompt, resolved, session_id=job.id, pi_bin=pi_bin)


def _spawn_sync_single(
    prompt: str,
    pi_bin: str,
    resolved: ResolvedModel,
    cwd: Optional[str],
    yolo: bool,
    timeout_s: Optional[int],
    session_id: Optional[str] = None,
    resume: bool = False,
    _fetch_impl: Optional[Callable[..., subprocess.Popen]] = None,
) -> SingleResult:
    """Spawn one subagent and block until it finishes.

    F-26: a job record is minted *before* the spawn (pending → running) and
    the job id is the pi session id, so a sync run is observable and
    recoverable exactly like a background one.

    F-27: the outcome is derived by the *same* classifier the background
    path uses, over the events the child wrote, with the child's exit code
    as an input.

    A resume (``resume=True``) mints a *new* job record that points at the
    existing session (``session_id``) and opens it with ``--session``.
    """
    t0 = time.monotonic()

    job = _jobs.create_job(
        prompt=prompt,
        mode="single",
        timeout=timeout_s,
        yolo=yolo,
        cwd=cwd,
        session_id=session_id if resume else None,
        resolved_provider=resolved.provider,
        resolved_model=resolved.model,
        resolved_thinking=resolved.thinking,
        resolved_source=resolved.source,
    )

    argv = _build_job_argv(prompt, resolved, job, pi_bin=pi_bin, resume=resume)

    events_file = _jobs.events_path(job.id)
    stderr_file = _jobs.stderr_path(job.id)

    try:
        killed, code, stdout, stderr = _run_pi(
            argv,
            pi_bin=pi_bin,
            cwd=cwd,
            yolo=yolo,
            timeout_s=timeout_s,
            _fetch_impl=_fetch_impl,
            stdout_path=events_file,
            stderr_path=stderr_file,
            on_spawn=lambda proc: _record_proc(job, proc),
        )
    except Exception as exc:  # noqa: BLE001 — surface as a failed task
        duration_ms = int((time.monotonic() - t0) * 1000)
        message = f"{type(exc).__name__}: {exc}"
        job.status = _jobs.JobStatus("failed")
        job.reason = message
        job.exit_recorded = True
        try:
            _jobs.patch_job(job)
        except OSError:
            pass
        return SingleResult(
            yolo=yolo,
            timeout_seconds=timeout_s,
            job_id=job.id,
            session_id=job.target_session_id,
            result=TaskResult(
                index=0,
                prompt=prompt,
                status="failed",
                exit_code=-1,
                killed=False,
                duration_ms=duration_ms,
                output="",
                stderr="",
                error_message=message,
                job_id=job.id,
            ),
        )

    duration_ms = int((time.monotonic() - t0) * 1000)

    # F-27: one shared classifier.  The events file the child just wrote is
    # the evidence; the exit code is an input, never a promotion to "ok".
    status, derived_code, final_answer = _jobs.derive_exit_from_events(
        job, known_exit_code=code
    )
    if killed:
        status = "killed"

    job.status = _jobs.JobStatus(status)
    job.exit_code = code if code is not None else derived_code
    job.final_answer = final_answer
    job.exit_recorded = True
    if killed:
        job.reason = "timeout"
    _jobs.patch_job(job)

    # Same bounded-growth treatment as the background path.
    _jobs.truncate_events_file(job.id)

    return SingleResult(
        yolo=yolo,
        timeout_seconds=timeout_s,
        job_id=job.id,
        session_id=job.target_session_id,
        result=TaskResult(
            index=0,
            prompt=prompt,
            status=status,
            exit_code=job.exit_code if job.exit_code is not None else -1,
            killed=killed,
            duration_ms=duration_ms,
            output=stdout,
            stderr=stderr,
            final_answer=final_answer,
            job_id=job.id,
        ),
    )


def _skipped_row(index: int, prompt: str, reason: str) -> TaskResult:
    return TaskResult(
        index=index,
        prompt=prompt,
        status="skipped",
        exit_code=-1,
        killed=False,
        duration_ms=0,
        output="",
        stderr="",
        error_message=reason,
    )


def _spawn_sync_batch(
    prompts: list[str],
    pi_bin: str,
    resolved: ResolvedModel,
    cwd: Optional[str],
    yolo: bool,
    timeout_s: Optional[int],
    parallelism: int,
    on_failure: Literal["continue", "abort"],
    _fetch_impl: Optional[Callable[..., subprocess.Popen]] = None,
) -> BatchResult:
    total = len(prompts)
    results: list[Optional[TaskResult]] = [None] * total
    # F-22: one shared abort flag.  Workers check it before starting, the
    # main loop sets it, cancels the not-yet-started futures and kills the
    # running children.
    abort_event = threading.Event()
    live_procs: dict[int, subprocess.Popen] = {}
    t0 = time.monotonic()

    def worker(i: int) -> TaskResult:
        if on_failure == "abort" and abort_event.is_set():
            return _skipped_row(
                i, prompts[i], "skipped (batch aborted by an earlier failure)"
            )

        # F-21: one task blowing up must not destroy the whole batch.
        started = time.monotonic()
        try:
            killed, code, stdout, stderr = _run_pi(
                build_pi_argv(prompts[i], resolved, pi_bin=pi_bin),
                pi_bin=pi_bin,
                cwd=cwd,
                yolo=yolo,
                timeout_s=timeout_s,
                _fetch_impl=_fetch_impl,
                on_spawn=lambda proc: live_procs.__setitem__(i, proc),
            )
        except Exception as exc:  # noqa: BLE001 — batch isolation is the point
            if on_failure == "abort":
                abort_event.set()
            return TaskResult(
                index=i,
                prompt=prompts[i],
                status="failed",
                exit_code=-1,
                killed=False,
                duration_ms=int((time.monotonic() - started) * 1000),
                output="",
                stderr="",
                error_message=f"{type(exc).__name__}: {exc}",
            )
        finally:
            live_procs.pop(i, None)

        # F-23: a real per-task duration.
        duration_ms = int((time.monotonic() - started) * 1000)

        # F-27: the same classifier as the single path.
        status, derived_code, final_answer = _jobs.classify_stream(
            stdout.splitlines(), code
        )
        if killed:
            status = "killed"

        # Trigger abort
        if on_failure == "abort" and status != "ok":
            abort_event.set()

        return TaskResult(
            index=i,
            prompt=prompts[i],
            status=status,
            exit_code=code if code is not None else (derived_code or -1),
            killed=killed,
            duration_ms=duration_ms,
            output=stdout,
            stderr=stderr,
            final_answer=final_answer,
        )

    workers = min(parallelism, total)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = {ex.submit(worker, i): i for i in range(total)}
        pending = set(futures)
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                i = futures[future]
                try:
                    res = future.result()
                except CancelledError:
                    res = _skipped_row(
                        i, prompts[i], "skipped (batch aborted by an earlier failure)"
                    )
                except Exception as exc:  # noqa: BLE001 — belt and braces
                    res = TaskResult(
                        index=i,
                        prompt=prompts[i],
                        status="failed",
                        exit_code=-1,
                        killed=False,
                        duration_ms=0,
                        output="",
                        stderr="",
                        error_message=f"{type(exc).__name__}: {exc}",
                    )
                results[i] = res

                if on_failure != "abort" or res.status == "ok":
                    continue

                # F-22: abort really aborts.  Stop the tasks that have not
                # started and kill the ones that are running.
                abort_event.set()
                for other, idx in futures.items():
                    if idx != i and not other.done():
                        other.cancel()
                for proc in list(live_procs.values()):
                    _proc.terminate_group(proc.pid, _proc.safe_getpgid(proc.pid))

    total_duration_ms = int((time.monotonic() - t0) * 1000)

    return BatchResult(
        total=total,
        parallelism=parallelism,
        on_failure=on_failure,
        yolo=yolo,
        timeout_seconds=timeout_s,
        total_duration_ms=total_duration_ms,
        results=[r for r in results if r is not None],
    )


def _run_pi(
    argv: list[str],
    pi_bin: str,
    cwd: Optional[str],
    yolo: bool,
    timeout_s: Optional[int],
    _fetch_impl: Optional[Callable[..., subprocess.Popen]] = None,
    stdout_path: Optional[Path] = None,
    stderr_path: Optional[Path] = None,
    on_spawn: Optional[Callable[[subprocess.Popen], None]] = None,
) -> tuple[bool, int, str, str]:
    """Run pi synchronously, return (killed, exit_code, stdout, stderr).

    When ``stdout_path`` / ``stderr_path`` are given the child's output is
    redirected straight to those files (exactly like the background path) —
    no pipe, no unbounded in-memory accumulation (F-29).  The text handed
    back is a bounded excerpt of the file.
    """
    env = dict(os.environ)
    if yolo:
        env[PI_AUTO_ENV] = "1"
    else:
        env.pop(PI_AUTO_ENV, None)

    fetch_impl: Callable[..., subprocess.Popen] = _fetch_impl or _default_spawn

    out_fd: Optional[int] = None
    err_fd: Optional[int] = None
    out_target: object = subprocess.PIPE
    err_target: object = subprocess.PIPE

    if stdout_path is not None:
        out_fd = os.open(str(stdout_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        out_target = out_fd
    if stderr_path is not None:
        err_fd = os.open(str(stderr_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        err_target = err_fd

    try:
        proc = fetch_impl(argv, cwd=cwd, env=env, stdout=out_target, stderr=err_target)
    except Exception:
        _close_fd(out_fd)
        _close_fd(err_fd)
        raise
    _close_fd(out_fd)
    _close_fd(err_fd)

    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []
    stdout_lock = threading.Lock()
    stderr_lock = threading.Lock()

    def read_stdout():
        while True:
            chunk = proc.stdout.read(4096)
            if not chunk:
                break
            with stdout_lock:
                stdout_chunks.append(chunk)

    def read_stderr():
        while True:
            chunk = proc.stderr.read(4096)
            if not chunk:
                break
            with stderr_lock:
                stderr_chunks.append(chunk)

    t_out = None
    t_err = None
    if out_target is subprocess.PIPE:
        t_out = threading.Thread(target=read_stdout, daemon=True)
        t_out.start()
    if err_target is subprocess.PIPE:
        t_err = threading.Thread(target=read_stderr, daemon=True)
        t_err.start()

    if on_spawn is not None:
        on_spawn(proc)

    # Wait with timeout.  ``timeout_s is None`` means "no timeout": the
    # caller asked for an unbounded run, so we block until the child exits.
    try:
        code = proc.wait(timeout=timeout_s)
        killed = False
    except subprocess.TimeoutExpired:
        # F-08: kill the *whole process group*.  proc.kill() only reached the
        # direct child and leaked the tools pi had spawned underneath it.
        pgid = _proc.safe_getpgid(proc.pid)
        _proc.terminate_group(proc.pid, pgid)
        try:
            code = proc.wait(timeout=_proc.KILL_CONFIRM_S + 1.0)
        except subprocess.TimeoutExpired:
            code = proc.wait()
        killed = True

    # F-08: the readers are joined, not abandoned.  Once the group is gone
    # the pipes are closed and the readers see EOF.
    if t_out is not None:
        t_out.join(timeout=READER_JOIN_S)
    if t_err is not None:
        t_err.join(timeout=READER_JOIN_S)

    if stdout_path is not None:
        stdout = _read_bounded(stdout_path)
    else:
        stdout = b"".join(stdout_chunks).decode("utf-8", errors="replace")

    if stderr_path is not None:
        stderr = _read_bounded(stderr_path)
    else:
        stderr = b"".join(stderr_chunks).decode("utf-8", errors="replace")

    return killed, code, stdout, stderr


def _close_fd(fd: Optional[int]) -> None:
    if fd is None:
        return
    try:
        os.close(fd)
    except OSError:
        pass


def _read_bounded(path: Path, limit: int = MAX_INLINE_OUTPUT_BYTES) -> str:
    """Read at most ``limit`` bytes from ``path`` as text."""
    try:
        with path.open("rb") as fh:
            data = fh.read(limit)
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace")


def _default_spawn(
    argv: list[str],
    cwd: Optional[str],
    env: dict,
    stdout: object = None,
    stderr: object = None,
) -> subprocess.Popen:
    return subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=stdout if stdout is not None else subprocess.PIPE,
        stderr=stderr if stderr is not None else subprocess.PIPE,
        start_new_session=True,
    )


# ---------------------------------------------------------------------------
# Background spawn
# ---------------------------------------------------------------------------

def _spawn_background(
    prompt: str,
    pi_bin: str,
    resolved: ResolvedModel,
    cwd: Optional[str],
    yolo: bool,
    timeout: Optional[int],
    mode: Literal["single", "batch"],
    session_id: Optional[str] = None,
    resume: bool = False,
    _fetch_impl: Optional[Callable[..., subprocess.Popen]] = None,
) -> str:
    """Spawn pi in background, create a job record, return the job id.

    The CLI exits immediately; the child runs independently.

    A resume (``resume=True``) mints a *new* job record that points at the
    existing session (``session_id``) and opens it with ``--session``.
    """
    # Create job record first (pending)
    job = _jobs.create_job(
        prompt=prompt,
        mode=mode,
        timeout=timeout,
        yolo=yolo,
        cwd=cwd,
        session_id=session_id if resume else None,
        resolved_provider=resolved.provider,
        resolved_model=resolved.model,
        resolved_thinking=resolved.thinking,
        resolved_source=resolved.source,
    )

    events_file = _jobs.events_path(job.id)
    stderr_file = _jobs.stderr_path(job.id)

    env = dict(os.environ)
    if yolo:
        env[PI_AUTO_ENV] = "1"
    else:
        env.pop(PI_AUTO_ENV, None)

    # Build argv with session id (--session for a resume, --session-id otherwise)
    argv = _build_job_argv(prompt, resolved, job, pi_bin=pi_bin, resume=resume)

    # In background mode, redirect stdout to events.jsonl and stderr to stderr.log.
    # We do this by opening the FDs before spawning and passing them.
    stdout_fd = os.open(str(events_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    stderr_fd = os.open(str(stderr_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)

    try:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=stdout_fd,
            stderr=stderr_fd,
            start_new_session=True,
        )
    except Exception as exc:
        job.status = _jobs.JobStatus("failed")
        job.reason = f"{type(exc).__name__}: {exc}"
        job.exit_recorded = True
        try:
            _jobs.patch_job(job)
        except OSError:
            pass
        raise SpawnError(f"Failed to spawn pi: {exc}") from exc
    finally:
        _close_fd(stdout_fd)
        _close_fd(stderr_fd)

    # Record PID, process group and boot identity.
    _record_proc(job, proc)

    # Push callback: launch the per-job watchdog that will notice this
    # job's death and deliver a `job.finished` envelope to the pi session
    # that dispatched it.  Only the background path gets one — a sync run
    # blocks this CLI, which is itself the watcher (and already holds the
    # turn), so a callback there would be a duplicate delivery.
    if job.parent_session_id:
        try:
            # Imported here, not at module scope: the watcher is also run
            # as `python -m my_extensions.subagent.watch`, and importing it
            # eagerly would put it in sys.modules before runpy executes it.
            from . import watch as _watch

            _watch.launch_watcher(job.id)
        except Exception:  # noqa: BLE001 — the callback is a convenience
            pass

    return job.id


# ---------------------------------------------------------------------------
# Kill
# ---------------------------------------------------------------------------

def kill_job(job_id: str) -> str:
    """Kill a job's process group and report the **verified** outcome.

    F-09/F-10: the kill is guarded, escalating and verified.

    Returns one of:
      ``"killed"``           — the group was signalled and is verified gone.
      ``"already-gone"``     — the recorded process is verified dead; nothing
                               was signalled.
      ``"unverifiable"``     — the process identity could not be verified (no
                               recorded start_time), so nothing was signalled:
                               the pid may have been recycled.
      ``"could-not-verify"`` — signals were sent but the process is still up.
      ``"not-found"``        — no such job record.
    """
    job = _jobs.read_job(job_id)
    if job is None:
        return "not-found"

    if job.pid is None:
        # Never started (or a legacy record without a pid).
        return "already-gone"

    liveness = _jobs.check_liveness(job)
    if liveness == "dead":
        # Verified gone — nothing to signal.
        return "already-gone"
    if liveness == "unknown":
        # F-10/F-11: we cannot prove the pid is still ours, so we must not
        # signal it.
        return "unverifiable"

    outcome = _proc.terminate_group(job.pid, job.pgrp)
    if outcome == "killed":
        job.status = _jobs.JobStatus("killed")
        job.exit_code = None
        job.reason = "killed"
        job.exit_recorded = True
        try:
            _jobs.patch_job(job)
        except OSError:
            pass
    return outcome


# ---------------------------------------------------------------------------
# Utility
# ---------------------------------------------------------------------------

def _clamp(n: Optional[int], min_val: int, max_val: int, fallback: int) -> int:
    if n is None:
        return fallback
    if not isinstance(n, (int, float)) or not n == n:  # type: ignore[comparison-overload]
        return fallback
    i = int(n)
    return max(min_val, min(max_val, i))


def _normalize_timeout(n: Optional[int]) -> Optional[int]:
    """Normalise a ``--timeout`` value.

    ``None`` (no flag given) stays ``None`` — **no timeout at all**.  A
    given value is honoured exactly, with a floor of ``MIN_TIMEOUT_S``
    (1 s): a zero or negative timeout would mean "kill immediately", which
    is never what the caller meant.  There is deliberately no upper cap —
    an explicit value is an explicit promise.
    """
    if n is None:
        return None
    if not isinstance(n, (int, float)) or not n == n:  # type: ignore[comparison-overload]
        return None
    return max(MIN_TIMEOUT_S, int(n))
