"""Typer CLI for the subagent subpackage.

Command surface::

    subagent spawn       [--prompt TEXT | --prompt-file FILE | --prompts FILE/JSON]
                         [--model NAME] [--provider P] [--thinking L]
                         [--cwd DIR] [--timeout S] [--yolo]
                         [--background] [--parallelism N] [--on-failure continue|abort]
    subagent resume <id> [--message TEXT | --message-file FILE] [--verify] [--model NAME]
                         [--timeout S] [--yolo] [--background]
    subagent status <id>
    subagent peek <id> [--lines N]
    subagent check <id> [--results K] [--windows M] [--json]
    subagent tail <id>
    subagent result <id>
    subagent kill <id>
    subagent list [--active]
    subagent models [all]

Conventions:
- All commands accept ``--json`` for machine-readable output where noted.
- Job ids are ``s-`` + 5 lowercase alphanumerics (genesis style).
- Background spawns return the job id immediately; the CLI exits.
- In sync mode, the CLI blocks until the subagent finishes.
- Long text values have a file counterpart (``--prompt-file``,
  ``--message-file``); every file flag accepts ``-`` for stdin.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Literal, Optional

import typer

from . import __version__
from . import inbox as _inbox
from . import jobs as _jobs
from . import models as _models
from . import progress as _progress
from . import render as _render
from . import spawn as _spawn
from my_extensions.utils.errors import InputError
from my_extensions.utils.files import (
    read_file_text,
    resolve_required_text_input,
)

# Set global retention config before any store-touching operation.
# Updated by --retention flag on each command call.
def _set_retention(retention_days: int, orphan_days: int = 30) -> None:
    _jobs._RETENTION_DAYS = retention_days
    _jobs._ORPHAN_DAYS = orphan_days

app = typer.Typer(help="Spawn and manage pi subagents.")

# Re-export for convenience
pi_which = _models.pi_which


def _err(msg: str) -> None:
    typer.echo(f"[subagent] error: {msg}", err=True)
    raise typer.Exit(code=1)


def _read_required(
    flag_value: Optional[str],
    file_value: Optional[Path],
    *,
    flag_name: str,
    file_name: str,
) -> str:
    """Resolve a text flag against its file counterpart; one is required.

    Thin wrapper over
    :func:`my_extensions.utils.files.resolve_required_text_input`
    that turns the shared failure into the subagent CLI's one-line
    error convention (with the ``[subagent] error:`` prefix).
    """
    return resolve_required_text_input(
        flag_value, file_value,
        flag_name=flag_name, file_name=file_name,
        on_error=_err,
    )


def _job_json(job: "_jobs.Job") -> dict:
    """Machine-readable view of a job record (the ``--json`` shape)."""
    elapsed = time.time() - job.spawn_time if job.spawn_time else None
    model = job.resolved_model
    if job.resolved_provider:
        model = f"{job.resolved_provider}/{model}"
    return {
        "id": job.id,
        "status": job.status.value,
        "model": model,
        "prompt": job.prompt,
        "elapsed_s": elapsed,
        "pid": job.pid,
        "exit_code": job.exit_code,
        "final_answer": job.final_answer,
        "reason": job.reason,
        "boot_id": job.boot_id,
        "session_id": job.session_id,
        "resumed_from": job.session_id if job.is_resumed else None,
    }


# ---------------------------------------------------------------------------
# Pending callbacks (the inbox pull path)
# ---------------------------------------------------------------------------

def _session_file_exists(session_id: str) -> bool:
    """True when pi still has a session file for ``session_id``.

    pi names a session file ``<timestamp>_<session-id>.jsonl`` under
    ``~/.pi/agent/sessions/<encoded-cwd>/``.
    """
    if not session_id:
        return False
    sessions_root = Path.home() / ".pi" / "agent" / "sessions"
    if not sessions_root.is_dir():
        return False
    suffix = f"_{session_id}.jsonl"
    try:
        for d in sessions_root.iterdir():
            if not d.is_dir():
                continue
            try:
                for f in d.iterdir():
                    if f.name.endswith(suffix):
                        return True
            except OSError:
                continue
    except OSError:
        return False
    return False


def _target_session_alive(env: "_inbox.Envelope") -> bool:
    """Whether the session an envelope targets still exists on disk."""
    payload = env.payload or {}
    job_id = payload.get("job_id")
    if job_id:
        job = _jobs.read_job(str(job_id))
        if job is not None and job.parent_session_file:
            return Path(job.parent_session_file).exists()
    return _session_file_exists(env.target_session)


def _pending_callbacks() -> list[dict]:
    """The undelivered envelopes in the inbox, with their age and target state."""
    now = time.time()
    entries: list[dict] = []
    for session_id, env in _inbox.list_all_pending():
        created = env.created or now
        entries.append({
            "id": env.id,
            "type": env.type,
            "target_session": env.target_session,
            "target_session_alive": _target_session_alive(env),
            "age_s": round(max(0.0, now - created), 1),
            "text": env.text,
            "payload": env.payload,
        })
    return entries


# ---------------------------------------------------------------------------
# models
# ---------------------------------------------------------------------------

@app.command("models")
def models_cmd(
    all_models: bool = typer.Option(
        False, "--all",
        help="Also run `pi --list-models` to show all available models.",
    ),
    cwd: Optional[Path] = typer.Option(
        None, "--cwd",
        help="Working directory for resolving the workspace catalog.",
    ),
) -> None:
    """Show the configured model catalog (and optionally all available models)."""
    resolve_cwd = cwd or Path.cwd()
    catalog = _models.load_catalog(resolve_cwd)

    if catalog.path is None:
        typer.echo("No model catalog found.")
        typer.echo("")
        typer.echo("Create one at:")
        typer.echo(f"  {resolve_cwd}/.pi/subagent/models.yaml")
        typer.echo(f"  ~/.pi/agent/subagent/models.yaml")
        typer.echo("")
        typer.echo("Example:")
        typer.echo("  default: big-cloud")
        typer.echo("  models:")
        typer.echo("    big-cloud:")
        typer.echo("      provider: openai")
        typer.echo("      model: gpt-x-large")
        typer.echo("      thinking: low")
        return

    typer.echo(f"Catalog: {catalog.path}")
    typer.echo(f"Default: {catalog.default or '(none)'}")
    typer.echo("")
    if catalog.models:
        for name, entry in catalog.models.items():
            marker = " (default)" if name == catalog.default else ""
            typer.echo(f"  {name}{marker}")
            if entry.provider:
                typer.echo(f"    provider: {entry.provider}")
            typer.echo(f"    model: {entry.model}")
            if entry.thinking:
                typer.echo(f"    thinking: {entry.thinking}")
            typer.echo("")

    if all_models:
        pi_bin = _models.pi_which()
        if pi_bin is None:
            _err(f"`pi` not found on PATH. Install it first.")
        typer.echo("Running `pi --list-models`...")
        # F-35: no unquoted os.system, and the call is bounded by a timeout.
        try:
            proc = subprocess.run(
                [pi_bin, "--list-models"],
                capture_output=True,
                text=True,
                timeout=60,
            )
        except subprocess.TimeoutExpired:
            typer.echo("(pi --list-models timed out after 60s)", err=True)
            return
        except OSError as e:
            typer.echo(f"(failed to run pi --list-models: {e})", err=True)
            return
        if proc.stdout:
            typer.echo(proc.stdout.rstrip("\n"))
        if proc.returncode != 0:
            typer.echo(f"(pi --list-models exited with code {proc.returncode})", err=True)
            if proc.stderr:
                typer.echo(proc.stderr.rstrip("\n"), err=True)


# ---------------------------------------------------------------------------
# spawn
# ---------------------------------------------------------------------------

@app.command("spawn")
def spawn_cmd(
    prompt: Optional[str] = typer.Option(
        None, "--prompt",
        help="Single-task mode: the prompt to send to the subagent. "
             "Conflicts with --prompt-file.",
    ),
    prompt_file: Optional[Path] = typer.Option(
        None, "--prompt-file",
        help="Single-task mode: path to a file holding the prompt, or '-' to "
             "read from stdin. Conflicts with --prompt.",
    ),
    prompts: Optional[str] = typer.Option(
        None, "--prompts",
        help="Batch mode: path to a JSON file containing an array of prompts, or '-' to read from stdin.",
    ),
    model: Optional[str] = typer.Option(
        None, "--model",
        help="Model name from the catalog, or a raw model string passed to pi --model.",
    ),
    provider: Optional[str] = typer.Option(
        None, "--provider",
        help="Override the provider for this spawn (e.g. openai, anthropic).",
    ),
    thinking: Optional[str] = typer.Option(
        None, "--thinking",
        help="Thinking level: low, medium, high, or a custom string.",
    ),
    cwd: Optional[Path] = typer.Option(
        None, "--cwd",
        help="Working directory for the subagent(s).",
    ),
    timeout: Optional[int] = typer.Option(
        None, "--timeout",
        help="Per-task timeout in seconds. No default: without this flag the run is "
             "unbounded (sync mode blocks until the child exits, background mode is "
             "never killed by the timeout path). Minimum 1. A given value is honoured "
             "exactly — there is no upper cap.",
    ),
    yolo: bool = typer.Option(
        True, "--yolo/--no-yolo",
        help="Inject PI_PERMISSION_AUTO=1 into the subagent's env (default: yolo).",
    ),
    background: bool = typer.Option(
        False, "--background",
        help="Return immediately with a job id; don't block.",
    ),
    parallelism: int = typer.Option(
        1, "--parallelism",
        help="Batch only: number of concurrent subagents. Default 1, max 16.",
    ),
    on_failure: Literal["continue", "abort"] = typer.Option(
        "continue", "--on-failure",
        help="Batch only: what to do when a task fails. 'continue' (default) collects all results.",
    ),
    json_output: bool = typer.Option(
        False, "--json",
        help="Machine-readable output.",
    ),
    retention: int = typer.Option(
        7, "--retention",
        help="TTL for terminal jobs in days (default 7). Orphans get 30 days.",
    ),
) -> None:
    """Spawn one or more pi subagents.

    Pass exactly one of --prompt / --prompt-file (single task) or --prompts
    (batch, JSON array).
    In sync mode, blocks until all tasks finish and prints the result.  Both
    modes mint a job record whose id is the pi session id, so a sync run is
    addressable with status/result/kill like a background one.
    In --background mode, prints the job id(s) and exits.
    """
    _set_retention(retention)
    # Validation: exactly one of prompt / prompt-file / prompts
    if prompt is not None and prompt_file is not None:
        _err("pass either --prompt or --prompt-file, not both")
    if prompt is not None and prompts is not None:
        _err("pass either --prompt (single) or --prompts (batch), not both")
    if prompt_file is not None and prompts is not None:
        _err("pass either --prompt-file (single) or --prompts (batch), not both")
    if prompt is None and prompt_file is None and prompts is None:
        _err("pass --prompt / --prompt-file (single) or --prompts (batch)")

    # Resolve prompts list
    prompt_list: Optional[list[str]] = None
    mode: Literal["single", "batch"] = "single"
    single_prompt: Optional[str] = None

    if prompts is not None:
        mode = "batch"
        try:
            raw = read_file_text(prompts, file_name="--prompts")
        except InputError as e:
            _err(str(e))
        try:
            prompt_list = json.loads(raw)
        except json.JSONDecodeError as e:
            _err(f"invalid JSON in --prompts file: {e}")
        if not isinstance(prompt_list, list):
            _err("--prompts must be a JSON array of strings")
        if not all(isinstance(p, str) for p in prompt_list):
            _err("every entry in --prompts must be a string")
        if not prompt_list:
            _err("--prompts is empty — nothing to spawn")
    else:
        single_prompt = _read_required(
            prompt, prompt_file,
            flag_name="--prompt", file_name="--prompt-file",
        )

    cwd_str = str(cwd) if cwd else None

    # The inbox TTL sweep rides on the store-touching commands, like the
    # job store's own sweep (which runs inside create_job).
    _inbox.sweep_inbox()

    try:
        if mode == "single":
            result = _spawn.spawn_single(
                prompt=single_prompt,  # type: ignore[arg-type]
                cwd=cwd_str,
                timeout=timeout,
                yolo=yolo,
                model=model,
                provider=provider,
                thinking=thinking,
                background=background,
            )
            if background:
                if json_output:
                    typer.echo(json.dumps({"job_id": result}, indent=2))
                else:
                    typer.echo(result)
            else:
                if not json_output:
                    typer.echo(_render.render_single(result))
                if json_output:
                    typer.echo(json.dumps({
                        "job_id": getattr(result, "job_id", None),
                        "status": result.result.status,
                        "exit_code": result.result.exit_code,
                        "final_answer": result.result.final_answer,
                        "duration_ms": result.result.duration_ms,
                        "stderr": result.result.stderr,
                        "error_message": result.result.error_message,
                    }, indent=2))
                # F-30: a failed run must be visible in the exit code.
                if result.result.status != "ok":
                    raise typer.Exit(code=1)

        else:
            assert prompt_list is not None
            result = _spawn.spawn_batch(
                prompts=prompt_list,
                cwd=cwd_str,
                timeout=timeout,
                yolo=yolo,
                parallelism=parallelism,
                on_failure=on_failure,
                model=model,
                provider=provider,
                thinking=thinking,
                background=background,
            )
            if background:
                # result is list[str] of job ids
                if json_output:
                    typer.echo(json.dumps({"job_ids": list(result)}, indent=2))
                else:
                    for jid in result:
                        typer.echo(jid)
            else:
                if not json_output:
                    typer.echo(_render.render_batch(result))
                if json_output:
                    typer.echo(json.dumps({
                        "total": result.total,
                        "parallelism": result.parallelism,
                        "on_failure": result.on_failure,
                        "total_duration_ms": result.total_duration_ms,
                        "results": [
                            {
                                "index": r.index,
                                "status": r.status,
                                "exit_code": r.exit_code,
                                "duration_ms": r.duration_ms,
                                "final_answer": r.final_answer,
                                "error_message": r.error_message,
                            }
                            for r in result.results
                        ],
                    }, indent=2))
                # F-30: exit non-zero when zero tasks succeeded.
                succeeded = any(r.status == "ok" for r in result.results)
                if not succeeded:
                    raise typer.Exit(code=1)

    except _spawn.SpawnError as e:
        _err(str(e))


# ---------------------------------------------------------------------------
# resume
# ---------------------------------------------------------------------------

# Prepended to the user's message when ``--verify`` is given: the resumed
# agent's picture of the world may be out of date, and it should reconcile
# it before acting.
RESUME_VERIFY_PREAMBLE = (
    "NOTE: you are resuming a previous session. Your earlier context may be "
    "stale relative to the current state of the repository and system. Before "
    "acting, verify the current state (git status, recent changes, relevant "
    "files) and reconcile it with your memory of where you left off."
)


@app.command("resume")
def resume_cmd(
    job_id: str = typer.Argument(
        ..., help="The id of the job whose session should be resumed.",
    ),
    message: Optional[str] = typer.Option(
        None,
        "--message",
        "-m",
        help="The message to send to the resumed session. Conflicts with --message-file.",
    ),
    message_file: Optional[Path] = typer.Option(
        None,
        "--message-file",
        help="Path to a file holding the message, or '-' to read from stdin. "
             "Conflicts with --message.",
    ),
    verify: bool = typer.Option(
        False,
        "--verify",
        help="Prepend a stale-context warning: the agent must verify the current "
             "state of the repo before acting on its earlier memory.",
    ),
    model: Optional[str] = typer.Option(
        None, "--model",
        help="Model name from the catalog, or a raw model string passed to pi. "
             "Normal spawn semantics — the original job's model is NOT inherited.",
    ),
    provider: Optional[str] = typer.Option(
        None, "--provider",
        help="Override the provider for this resume (e.g. openai, anthropic).",
    ),
    thinking: Optional[str] = typer.Option(
        None, "--thinking",
        help="Thinking level: low, medium, high, or a custom string.",
    ),
    timeout: Optional[int] = typer.Option(
        None, "--timeout",
        help="Timeout in seconds for the resumed run. No default: unbounded.",
    ),
    yolo: bool = typer.Option(
        True, "--yolo/--no-yolo",
        help="Inject PI_PERMISSION_AUTO=1 into the subagent's env (default: yolo).",
    ),
    background: bool = typer.Option(
        False, "--background",
        help="Return immediately with a job id; don't block.",
    ),
    json_output: bool = typer.Option(
        False, "--json",
        help="Machine-readable output.",
    ),
    retention: int = typer.Option(
        7, "--retention",
        help="TTL for terminal jobs in days (default 7). Orphans get 30 days.",
    ),
) -> None:
    """Resume an existing job's session with a new message.

    The session file is the *same* file the original run used, so the agent
    keeps its full prior context and does not re-explore the repository.
    A resume is a normal job: it gets a new job id, and ``list`` / ``status``
    / ``kill`` / ``result`` all work on it without special-casing.  It can be
    resumed again (chains).

    The run happens in the ORIGINAL job's working directory — sessions are
    per-project, and running from another directory would make pi offer to
    fork a cross-project session instead.
    """
    _set_retention(retention)

    message_text = _read_required(
        message, message_file,
        flag_name="--message", file_name="--message-file",
    )

    original = _jobs.read_job(job_id)
    if original is None:
        _err(f"Job {job_id} not found.")

    # Two writers on one transcript corrupt it: refuse while the original
    # run is still alive.
    liveness = _jobs.check_liveness(original)
    if liveness == "live":
        _err(
            f"Job {job_id} is still running — refusing to resume a live session "
            f"(two writers on one transcript corrupt it). Wait for it to finish, "
            f"or stop it with `subagent kill {job_id}`, then resume."
        )

    # Sessions are per-project: run in the ORIGINAL job's cwd.  There is
    # deliberately no --cwd override.
    resume_cwd = original.cwd
    if resume_cwd:
        candidate = Path(resume_cwd).expanduser()
        resume_cwd = str(candidate)

    prompt = (
        f"{RESUME_VERIFY_PREAMBLE}\n\n{message_text}" if verify else message_text
    )

    # Store-touching command: the inbox TTL sweep rides along.
    _inbox.sweep_inbox()

    try:
        result = _spawn.spawn_single(
            prompt=prompt,
            cwd=resume_cwd,
            timeout=timeout,
            yolo=yolo,
            model=model,
            provider=provider,
            thinking=thinking,
            background=background,
            # The session to append to: the original job's own session
            # (for a chain, the root session).
            resume_session_id=original.target_session_id,
        )
    except _spawn.SpawnError as e:
        _err(str(e))
        return

    if background:
        if json_output:
            typer.echo(json.dumps({
                "job_id": result,
                "session_id": original.target_session_id,
                "resumed_from": job_id,
            }, indent=2))
        else:
            typer.echo(result)
        return

    if not json_output:
        typer.echo(_render.render_single(result))
    if json_output:
        typer.echo(json.dumps({
            "job_id": getattr(result, "job_id", None),
            "session_id": getattr(result, "session_id", None),
            "resumed_from": job_id,
            "status": result.result.status,
            "exit_code": result.result.exit_code,
            "final_answer": result.result.final_answer,
            "duration_ms": result.result.duration_ms,
            "stderr": result.result.stderr,
            "error_message": result.result.error_message,
        }, indent=2))
    if result.result.status != "ok":
        raise typer.Exit(code=1)


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------

@app.command("status")
def status_cmd(
    job_id: str = typer.Argument(..., help="The job id (e.g. s-7k2mf)."),
    retention: int = typer.Option(
        7, "--retention",
        help="TTL for terminal jobs in days (default 7). Orphans get 30 days.",
    ),
    json_output: bool = typer.Option(
        False, "--json",
        help="Machine-readable output.",
    ),
) -> None:
    """Show job status, last event, elapsed time, model, and cwd."""
    _set_retention(retention)
    job = _jobs.read_job(job_id)
    if job is None:
        _err(f"Job {job_id} not found.")

    # Lazy exit patch (+ lazy timeout enforcement) + TTL sweep + truncate
    job = _jobs.patch_exit(job)

    elapsed = time.time() - job.spawn_time if job.spawn_time else None

    # F-13: surface the child's stderr (bounded tail).
    stderr_tail = _jobs.read_stderr_tail(job_id)

    if json_output:
        payload = _job_json(job)
        payload["elapsed_s"] = elapsed
        payload["stderr"] = stderr_tail
        typer.echo(json.dumps(payload, indent=2))
        return

    typer.echo(_render.render_job_status(job, elapsed))

    if stderr_tail:
        typer.echo("")
        typer.echo("stderr:")
        typer.echo(stderr_tail)


# ---------------------------------------------------------------------------
# peek
# ---------------------------------------------------------------------------

@app.command("peek")
def peek_cmd(
    job_id: str = typer.Argument(..., help="The job id."),
    lines: int = typer.Option(
        20, "--lines", "-n",
        help="Number of last boundary events to show (default 20).",
    ),
    full: bool = typer.Option(
        False, "--full/--no-full",
        help="Include full tool-result payloads (truncated to 2 KB each). "
             "Without this flag tool results are abbreviated to ~120 chars.",
    ),
) -> None:
    """Show a compact digest of the last N boundary events from a job.

    Shows only state-transition events (message_start/end, tool_execution_start/end,
    turn_start/end).  ``message_update`` deltas are excluded.  Each line shows
    the event type, role, and a summary of the content.

    Use ``--full`` to include full tool-result payloads (truncated to 2 KB).
    """
    # F-34: peek is the recommended polling command, so it must heal a
    # stale record (lazy exit patch / lazy timeout enforcement).
    job = _jobs.read_job(job_id)
    if job is not None:
        _jobs.patch_exit(job)

    typer.echo(_render.render_peek(job_id, n=lines, full=full))


# ---------------------------------------------------------------------------
# check
# ---------------------------------------------------------------------------

@app.command("check")
def check_cmd(
    job_id: str = typer.Argument(..., help="The job id."),
    results: int = typer.Option(
        _progress.DEFAULT_RESULTS, "--results",
        help="Tool results compared per window (default 5).",
    ),
    windows: int = typer.Option(
        _progress.DEFAULT_WINDOWS, "--windows",
        help="Consecutive windows compared (default 3).",
    ),
    json_output: bool = typer.Option(
        False, "--json",
        help="Machine-readable output.",
    ),
) -> None:
    """Report ACTIVE / NO-PROGRESS for a job (loop detection)."""
    if not (1 <= results <= _progress.MAX_RESULTS):
        _err(f"--results must be between 1 and {_progress.MAX_RESULTS} (got {results}).")
    if not (1 <= windows <= _progress.MAX_WINDOWS):
        _err(f"--windows must be between 1 and {_progress.MAX_WINDOWS} (got {windows}).")

    job = _jobs.read_job(job_id)
    if job is None:
        _err(f"Job {job_id} not found.")

    # F-34 (same lazy healing `peek` / `status` / `result` do): heal a
    # stale record before reporting.  This is the *pre-existing* lazy exit
    # patch / lazy --timeout path — it is NOT a verdict-driven kill: the
    # check never signals a process because of what it found.
    job = _jobs.patch_exit(job)

    if not _jobs.events_path(job_id).is_file():
        _err(f"No events file for job {job_id}.")

    report = _progress.analyze_job(
        job_id,
        windows=windows,
        results=results,
    )
    elapsed = time.time() - job.spawn_time if job.spawn_time else None

    if json_output:
        typer.echo(json.dumps(
            _render.progress_payload(report, job=job, elapsed_s=elapsed),
            indent=2,
        ))
        return

    typer.echo(_render.render_progress(report, job=job, elapsed_s=elapsed))


# ---------------------------------------------------------------------------
# tail
# ---------------------------------------------------------------------------

@app.command("tail")
def tail_cmd(
    job_id: str = typer.Argument(..., help="The job id."),
    timeout: float = typer.Option(
        60.0, "--timeout", "-t",
        help="Maximum seconds to follow (default 60). Use 0 to read once and exit.",
    ),
) -> None:
    """Follow the event stream (blocks, tail -f style).

    Iterates the ``tail_events`` generator and prints chunks as they appear.
    Exits when the job reaches a terminal state, the file is unreadable,
    or ``--timeout`` seconds elapse.
    """
    for chunk in _render.tail_events(job_id, timeout_s=timeout):
        typer.echo(chunk, nl=False)


# ---------------------------------------------------------------------------
# result
# ---------------------------------------------------------------------------

@app.command("result")
def result_cmd(
    job_id: str = typer.Argument(..., help="The job id."),
    timeout: Optional[int] = typer.Option(
        None, "--timeout",
        help="Wait up to this many seconds for the job to finish.",
    ),
    json_output: bool = typer.Option(
        False, "--json",
        help="Machine-readable output.",
    ),
) -> None:
    """Show the final output and exit code of a job.

    Waits if the job is still running (up to --timeout seconds).
    """
    job = _jobs.read_job(job_id)
    if job is None:
        _err(f"Job {job_id} not found.")

    # If still running, wait
    waited = 0.0
    if job.status.value == "running":
        import time as _time
        t0 = _time.time()
        while True:
            _time.sleep(1)
            # Re-read so we pick up any concurrent changes (e.g. kill from
            # another process), then run patch_exit to derive the current
            # status from events so a killed/orphaned job exits the loop.
            job = _jobs.read_job(job_id)
            if job is None:
                _err(f"Job {job_id} disappeared")
            job = _jobs.patch_exit(job)
            # F-36: the waited time is measured *before* the break, so a
            # fast finish does not report "(waited 0s)".
            waited = _time.time() - t0
            if job.status.value != "running":
                break
            if timeout is not None and waited >= timeout:
                _err(f"Timed out after {timeout}s waiting for job {job_id}")

    stderr_tail = _jobs.read_stderr_tail(job_id)

    if json_output:
        typer.echo(json.dumps({
            "id": job.id,
            "status": job.status.value,
            "exit_code": job.exit_code,
            "final_answer": job.final_answer,
            "reason": job.reason,
            "waited_s": round(waited, 3),
            "stderr": stderr_tail,
            "session_id": job.session_id,
            "resumed_from": job.session_id if job.is_resumed else None,
        }, indent=2))
        return

    if waited:
        typer.echo(f"(waited {int(waited)}s for job to finish)\n")

    if job.is_resumed:
        typer.echo(f"(resumed session of {job.session_id})\n")

    if job.status.value == "incomplete":
        typer.echo(
            "⚠️  Job did NOT complete cleanly (no agent_settled marker). "
            "The text below is the last message the agent produced, "
            "not a finished answer."
        )
        typer.echo("")

    if job.final_answer:
        typer.echo(job.final_answer)
    else:
        # Show last few events
        typer.echo(_render.render_peek(job_id, n=3))

    if job.has_exit:
        typer.echo(f"\nExit code: {job.exit_code}")
    elif job.status.value == "incomplete":
        typer.echo("\nExit code: unknown (job did not complete cleanly)")
    else:
        typer.echo("\nExit code: unknown (job still running or no exit recorded)")

    # F-13: surface the child's stderr (bounded tail).
    if stderr_tail:
        typer.echo("")
        typer.echo("stderr:")
        typer.echo(stderr_tail)


# ---------------------------------------------------------------------------
# kill
# ---------------------------------------------------------------------------

@app.command("kill")
def kill_cmd(
    job_id: str = typer.Argument(..., help="The job id."),
) -> None:
    """Kill the job's process group (SIGTERM → grace → SIGKILL).

    The liveness of the recorded pid is checked first: a dead or unverifiable
    process is never signalled.  The outcome is verified and reported.
    """
    outcome = _spawn.kill_job(job_id)

    if outcome == "killed":
        typer.echo(f"Killed job {job_id} (process group terminated, death verified).")
    elif outcome == "already-gone":
        typer.echo(
            f"Job {job_id}: the recorded process is already gone — nothing was signalled."
        )
    elif outcome == "unverifiable":
        typer.echo(
            f"Job {job_id}: the recorded pid could not be verified (it may have been "
            f"recycled) — nothing was signalled."
        )
        raise typer.Exit(code=1)
    elif outcome == "could-not-verify":
        typer.echo(
            f"Job {job_id}: signals were sent but the process is still alive "
            f"(could not verify death)."
        )
        raise typer.Exit(code=1)
    else:
        _err(f"Job {job_id} not found.")


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------

@app.command("list")
def list_cmd(
    active_only: bool = typer.Option(
        False, "--active",
        help="Show only running jobs.",
    ),
    limit: int = typer.Option(
        20, "--limit",
        help="Maximum number of recent jobs to show.",
    ),
    retention: int = typer.Option(
        7, "--retention",
        help="TTL for terminal jobs in days (default 7). Orphans get 30 days.",
    ),
    json_output: bool = typer.Option(
        False, "--json",
        help="Machine-readable output.",
    ),
) -> None:
    """List running, recent, and orphaned jobs."""
    _set_retention(retention)
    all_jobs = _jobs.list_jobs(active_only=active_only)

    # The inbox TTL sweep rides on the store-touching commands, like the
    # job store's own sweep.
    _inbox.sweep_inbox()
    pending_callbacks = _pending_callbacks()

    # Sort: running first, then by spawn_time descending
    def sort_key(j: _jobs.Job):
        running_order = 0 if j.status.value == "running" else 1
        return (running_order, -(j.spawn_time or 0))

    # F-32: the orphan count is computed *before* the --limit slice, so the
    # warning is not silently truncated away.
    orphaned = [j for j in all_jobs if j.status.value == "orphaned"]
    quarantined = _jobs.list_quarantined()

    sorted_jobs = sorted(all_jobs, key=sort_key)[:limit]

    if json_output:
        typer.echo(json.dumps({
            "jobs": [_job_json(j) for j in sorted_jobs],
            "orphaned": [j.id for j in orphaned],
            "quarantined": quarantined,
            "pending_callbacks": pending_callbacks,
        }, indent=2))
        return

    typer.echo(_render.render_job_list(sorted_jobs))

    # F-05: surface quarantined (unreadable) records instead of hiding them.
    if quarantined:
        typer.echo("")
        typer.echo(_render.render_quarantined(quarantined))

    if orphaned:
        typer.echo("")
        # F-32: "orphaned" means the recorded pid was VERIFIED GONE — the
        # process is not running any more.  The old wording said the
        # opposite and advised a kill that could not do anything.
        typer.echo(
            f"⚠️  {len(orphaned)} orphaned job(s) — the recorded process is verified "
            f"gone, but the run's outcome could not be determined."
        )
        typer.echo(
            "   Inspect with `subagent result <id>` / `subagent peek <id>`. "
            "Use `subagent kill <id>` only for a job that is still live but unresponsive."
        )

    # The pull path for callbacks nobody picked up (the dispatching session
    # is gone, or the inbox extension is not installed).
    if pending_callbacks:
        typer.echo("")
        typer.echo(_render.render_pending_callbacks(pending_callbacks))


def main() -> None:
    app()


if __name__ == "__main__":
    main()
