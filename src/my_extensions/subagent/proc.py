"""Process-group helpers for the subagent CLI.

The subagent child is spawned in its own process group
(``start_new_session=True``), so the only thing that actually stops a run —
child *and* the tools pi spawned underneath it — is a signal to the **group**.
Signalling the child pid alone leaks the tree (audit F-08).

This module is deliberately dependency-free (it imports nothing from the rest
of the package) so that both ``jobs.py`` and ``spawn.py`` can use it without
an import cycle.

Public surface:

``terminate_group(pid, pgrp)``
    SIGTERM the group → grace period → SIGKILL the group → verified outcome.
``group_alive(pgid)`` / ``pid_alive(pid)``
    Liveness probes that ignore zombies (a zombie is not "running").
``safe_getpgid(pid)``
    ``os.getpgid`` with the error swallowed (audit F-12).
``read_boot_id()``
    Host boot identity, stored on the job record (audit F-14).
"""

from __future__ import annotations

import os
import signal
import time
from pathlib import Path
from typing import Literal, Optional

# Grace period between SIGTERM and SIGKILL when terminating a group.
KILL_GRACE_S = 5.0

# How long to wait for the group to disappear after SIGKILL.
KILL_CONFIRM_S = 2.0

# Poll interval while waiting for a group to die.
POLL_INTERVAL_S = 0.05

# Outcome of a termination attempt.
KillResult = Literal["killed", "already-gone", "could-not-verify"]

_BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")


# ---------------------------------------------------------------------------
# Host identity
# ---------------------------------------------------------------------------

def read_boot_id() -> Optional[str]:
    """Return the host's boot id, or ``None`` when it cannot be read.

    The boot id changes on every reboot, so a recorded pid + boot id is
    enough to tell "the process died" from "the machine restarted and the
    pid now belongs to somebody else" (audit F-14).
    """
    try:
        value = _BOOT_ID_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


# ---------------------------------------------------------------------------
# /proc helpers
# ---------------------------------------------------------------------------

def _proc_stat(pid: int) -> Optional[tuple[str, int]]:
    """Return ``(state, pgrp)`` for ``pid`` from ``/proc/<pid>/stat``.

    ``state`` is the single-letter process state ("S", "R", "Z", …) and
    ``pgrp`` is the process group id.  Returns ``None`` when the process is
    gone or the file cannot be parsed.
    """
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    # comm (field 2) may contain spaces and parentheses — split from the right.
    idx = raw.rfind(")")
    if idx == -1:
        return None
    fields = raw[idx + 2:].split()
    if len(fields) < 3:
        return None
    state = fields[0]
    try:
        pgrp = int(fields[2])
    except ValueError:
        return None
    return state, pgrp


def pid_alive(pid: int) -> bool:
    """True when ``pid`` exists and is not a zombie."""
    info = _proc_stat(pid)
    if info is None:
        return False
    return info[0] != "Z"


def group_alive(pgid: int) -> bool:
    """True when any *non-zombie* process is still a member of ``pgid``.

    Zombies are ignored on purpose: a child that has exited but has not been
    reaped by its parent is not "running" any more, and treating it as alive
    would make every kill report "could not verify death".
    """
    try:
        entries = list(Path("/proc").iterdir())
    except OSError:
        # Cannot tell — assume alive (conservative: never claim a kill).
        return True
    for entry in entries:
        if not entry.name.isdigit():
            continue
        info = _proc_stat(int(entry.name))
        if info is None:
            continue
        state, pgrp = info
        if pgrp == pgid and state != "Z":
            return True
    return False


def safe_getpgid(pid: int) -> Optional[int]:
    """``os.getpgid`` with the error swallowed (audit F-12).

    Returns ``None`` when the pid is gone or the call is not permitted; the
    caller then degrades to signalling the pid alone.
    """
    try:
        return os.getpgid(pid)
    except (ProcessLookupError, PermissionError, OSError):
        return None


# ---------------------------------------------------------------------------
# Termination
# ---------------------------------------------------------------------------

def _send(pgid: Optional[int], pid: Optional[int], sig: int) -> bool:
    """Send ``sig`` to the process group, degrading to the pid alone."""
    if pgid is not None:
        try:
            os.killpg(pgid, sig)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            pass  # fall through to the pid-only path
    if pid is not None:
        try:
            os.kill(pid, sig)
            return True
        except OSError:
            return False
    return False


def _is_gone(pgid: Optional[int], pid: Optional[int]) -> bool:
    if pgid is not None:
        return not group_alive(pgid)
    if pid is not None:
        return not pid_alive(pid)
    return True


def _wait_gone(pgid: Optional[int], pid: Optional[int], timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        if _is_gone(pgid, pid):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_INTERVAL_S)


def terminate_group(
    pid: Optional[int] = None,
    pgrp: Optional[int] = None,
    *,
    grace_s: Optional[float] = None,
    escalate: bool = True,
) -> KillResult:
    """Terminate a process group: SIGTERM → grace → SIGKILL.

    Args:
        pid: the child's pid (used when the group id is unknown).
        pgrp: the child's process group id, if known.
        grace_s: seconds to wait after SIGTERM before escalating.  Defaults
            to :data:`KILL_GRACE_S` (resolved at call time, so tests can
            monkeypatch the constant).
        escalate: when False, only SIGTERM is sent (no SIGKILL).

    Returns:
        ``"killed"``           — the group is verified gone.
        ``"already-gone"``     — there was nothing to signal.
        ``"could-not-verify"`` — signals were sent but the group is still up.
    """
    if grace_s is None:
        grace_s = KILL_GRACE_S

    target_pgid = pgrp
    if target_pgid is None and pid is not None:
        target_pgid = safe_getpgid(pid)

    # Safety net: never signal our *own* process group.  If the child was
    # not started in a new session (e.g. a test double that ignores
    # ``start_new_session``), killing the group would take the caller down
    # with it.  Degrade to signalling the pid alone.
    try:
        own_pgid = os.getpgrp()
    except OSError:  # pragma: no cover — very unusual
        own_pgid = None
    if target_pgid is not None and own_pgid is not None and target_pgid == own_pgid:
        target_pgid = None

    if target_pgid is None and pid is None:
        return "already-gone"

    # Nothing to signal: the target is already gone.
    if target_pgid is not None:
        if not group_alive(target_pgid):
            return "already-gone"
    elif pid is not None and not pid_alive(pid):
        return "already-gone"

    _send(target_pgid, pid, signal.SIGTERM)

    if _wait_gone(target_pgid, pid, grace_s):
        return "killed"

    if escalate:
        _send(target_pgid, pid, signal.SIGKILL)
        if _wait_gone(target_pgid, pid, KILL_CONFIRM_S):
            return "killed"

    return "could-not-verify"
