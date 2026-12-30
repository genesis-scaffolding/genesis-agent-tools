"""Shared helpers for the subagent test-suite.

The fake ``pi`` binaries written here emit a **real-shaped** ``--mode json``
event stream (``message_start`` / ``message_end`` with the role nested in a
``message`` object, terminated by ``agent_settled``), because the classifier
requires the completion marker before it will call a run "ok" (audit F-01).

The watcher helpers at the bottom deal with the **detached watchdog
process** the background spawn path launches (``python -m
my_extensions.subagent.watch <job-id>``).  Such a process outlives the
test that spawned it unless the test waits for it, so the suite needs to
find and reap them.
"""

from __future__ import annotations

import json
import os
import signal
import time
from pathlib import Path

# The marker that identifies a watcher process on the command line.
WATCHER_MARKER = "my_extensions.subagent.watch"


def real_shaped_stream(text: str = "done") -> str:
    """A pi-shaped ``--mode json`` event stream ending in ``agent_settled``."""
    return "\n".join([
        json.dumps({"type": "agent_start"}),
        json.dumps({"type": "message_start", "message": {"role": "assistant", "content": []}}),
        json.dumps({
            "type": "message_end",
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
        }),
        json.dumps({"type": "agent_settled"}),
    ]) + "\n"


def write_fake_pi(
    path: Path,
    *,
    text: str = "done",
    exit_code: int = 0,
    sleep_s: float | None = None,
    preamble: str = "",
    emit_stream: bool = True,
) -> Path:
    """Write an executable fake ``pi`` and return its path."""
    script = "#!/bin/bash\n"
    if preamble:
        script += preamble.rstrip("\n") + "\n"
    if sleep_s:
        script += f"sleep {sleep_s}\n"
    if emit_stream:
        script += "cat <<'PIEOF'\n" + real_shaped_stream(text) + "PIEOF\n"
    script += f"exit {exit_code}\n"
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


# ---------------------------------------------------------------------------
# Watcher processes (the detached callback watchdog)
# ---------------------------------------------------------------------------

def watcher_processes() -> list[tuple[int, list[str]]]:
    """Every live watcher process on this host, as ``(pid, argv)``."""
    found: list[tuple[int, list[str]]] = []
    try:
        entries = list(Path("/proc").iterdir())
    except OSError:
        return found
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        args = [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]
        if any(WATCHER_MARKER in a for a in args):
            found.append((int(entry.name), args))
    return found


def watcher_pids_for_job(job_id: str) -> list[int]:
    """The pids of the watchers that watch ``job_id``."""
    pids = []
    for pid, args in watcher_processes():
        if args and args[-1] == job_id:
            pids.append(pid)
    return pids


def watcher_pids_for_store(store_root: Path) -> list[int]:
    """The pids of the watchers that watch a job in ``store_root``.

    Used to attribute a stray watcher to *this* test session: the job
    store is redirected to a temp dir, so the job id in the watcher's
    command line says which session it belongs to.
    """
    pids = []
    for pid, args in watcher_processes():
        if not args:
            continue
        job_id = args[-1]
        if (store_root / job_id).is_dir():
            pids.append(pid)
    return pids


def watcher_pids_for_inbox(inbox_root: Path) -> list[int]:
    """The pids of the watchers that would deliver into ``inbox_root``.

    A watcher inherits ``PI_INBOX_ROOT`` from the process that launched
    it, so the inbox root in the watcher's environment says exactly
    which session it belongs to — regardless of where the job store
    happened to be redirected.
    """
    marker = str(inbox_root).encode()
    pids = []
    for pid, _args in watcher_processes():
        try:
            environ = Path(f"/proc/{pid}/environ").read_bytes()
        except OSError:
            continue
        if marker in environ:
            pids.append(pid)
    return pids


def kill_watcher(pid: int, *, timeout_s: float = 2.0) -> bool:
    """Kill a watcher process group and wait for it to be gone.

    Returns True when the process was signalled.  A pid whose command
    line is no longer a watcher is never signalled: a recycled pid must
    not be hit by mistake.
    """
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False
    if WATCHER_MARKER.encode() not in raw:
        return False

    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            # The watcher runs in its own session (start_new_session), so
            # its process group is its pid.
            os.killpg(pid, sig)
        except OSError:
            try:
                os.kill(pid, sig)
            except OSError:
                return False
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if not Path(f"/proc/{pid}").exists():
                return True
            time.sleep(0.02)
    return True
