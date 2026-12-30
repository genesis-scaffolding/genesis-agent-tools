"""The inbox: a per-session, file-based message channel for pi sessions.

Layout (global, like the job store)::

    ~/.pi/agent/inbox/
      <session_id>/
        pending/     <cb-id>.json    # writers drop here (atomic)
        delivered/   <cb-id>.json    # the delivering extension renames here

The channel is *generic*: it is not a job-callback queue.  Any local
process that knows a target pi session id can deliver a message to it
(the subagent watcher is the first writer; a future genesis focus-session
callback would be the second).

Envelope schema::

    {
      "id": "cb-7k2mf",
      "type": "job.finished",
      "target_session": "01a26d02-65f3-73c0-a1af-fb3f1a323058",
      "created": 1765610400.123,
      "text": "...",
      "payload": {"job_id": "s-7k2mf", "status": "ok", "duration_s": 192}
    }

Writer contract:

1. Build the envelope.
2. Write it to a temp file inside ``<session_id>/pending/`` and
   ``rename()`` it to ``<cb-id>.json`` — atomic on the same filesystem, so
   a reader never sees a partial file.
3. Done.  The writer never blocks on delivery.

Delivery contract: the consumer claims an envelope by *renaming* it from
``pending/`` to ``delivered/``.  The rename is atomic, so exactly one
consumer ever wins the claim: that is the exactly-once guarantee.

Retention: ``delivered/`` is swept after 7 days, ``pending/`` after 30
(a message whose target session is gone gets investigation time, mirroring
the job store's orphan window).

The inbox root can be overridden with the ``PI_INBOX_ROOT`` environment
variable.  It exists so a test (or an operator) can point the whole
channel at a scratch directory; unset, the root is
``~/.pi/agent/inbox``.
"""

from __future__ import annotations

import json
import os
import random
import string
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# The inbox root.  Read through :func:`inbox_root` at call time so tests
# (and the ``PI_INBOX_ROOT`` override) can redirect it.
INBOX_ROOT = Path(
    os.environ.get("PI_INBOX_ROOT") or (Path.home() / ".pi" / "agent" / "inbox")
)

PENDING_DIRNAME = "pending"
DELIVERED_DIRNAME = "delivered"

# Directory / file permissions.
DIR_MODE = 0o700
FILE_MODE = 0o600

# Retention windows (seconds).
DELIVERED_TTL_S = 7 * 86400
PENDING_TTL_S = 30 * 86400

# Envelope id charset: "cb-" + 5 lowercase alphanumerics (job-id style).
_ID_ALPHABET = string.ascii_lowercase + string.digits


def new_envelope_id() -> str:
    """Generate a unique-ish short id: ``cb-`` + 5 lowercase alphanumerics."""
    chars = "".join(random.choices(_ID_ALPHABET, k=5))
    return f"cb-{chars}"


def inbox_root() -> Path:
    """The current inbox root (honours the ``PI_INBOX_ROOT`` override)."""
    override = os.environ.get("PI_INBOX_ROOT")
    if override:
        return Path(override)
    return INBOX_ROOT


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------

def session_dir(session_id: str) -> Path:
    """The directory holding one session's inbox."""
    return inbox_root() / session_id


def pending_dir(session_id: str) -> Path:
    """Where writers drop envelopes."""
    return session_dir(session_id) / PENDING_DIRNAME


def delivered_dir(session_id: str) -> Path:
    """Where claimed envelopes land."""
    return session_dir(session_id) / DELIVERED_DIRNAME


def _ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(DIR_MODE)
    except OSError:
        pass


def ensure_session_dirs(session_id: str) -> Path:
    """Create ``<session>/pending`` and ``<session>/delivered`` (0700)."""
    sdir = session_dir(session_id)
    _ensure_dir(sdir)
    _ensure_dir(sdir / PENDING_DIRNAME)
    _ensure_dir(sdir / DELIVERED_DIRNAME)
    return sdir


# ---------------------------------------------------------------------------
# Envelope
# ---------------------------------------------------------------------------

@dataclass
class Envelope:
    """One message on the inbox."""

    id: str
    type: str
    target_session: str
    created: float
    text: str
    payload: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "type": self.type,
            "target_session": self.target_session,
            "created": self.created,
            "text": self.text,
            "payload": self.payload,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Envelope":
        if not isinstance(d, dict):
            raise TypeError("envelope is not a JSON object")
        for required in ("id", "type", "target_session", "text"):
            if required not in d:
                raise KeyError(required)
        return cls(
            id=str(d["id"]),
            type=str(d["type"]),
            target_session=str(d["target_session"]),
            created=float(d.get("created") or 0.0),
            text=str(d.get("text") or ""),
            payload=d.get("payload") if isinstance(d.get("payload"), dict) else {},
        )


# ---------------------------------------------------------------------------
# Writing (the writer contract)
# ---------------------------------------------------------------------------

def deliver_envelope(session_id: str, envelope: Envelope) -> Path:
    """Write ``envelope`` into ``<session>/pending/`` atomically.

    Returns the path of the delivered file.  The writer never blocks on
    delivery — the file *is* the delivery.
    """
    ensure_session_dirs(session_id)
    pdir = pending_dir(session_id)

    target = pdir / f"{envelope.id}.json"
    for _ in range(5):
        if not target.exists():
            break
        # Id collision (astronomically unlikely): take a fresh id.
        envelope.id = new_envelope_id()
        target = pdir / f"{envelope.id}.json"

    tmp = pdir / f".{envelope.id}.{os.getpid()}.tmp"
    payload = json.dumps(envelope.to_dict(), indent=2) + "\n"

    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise

    try:
        # ``link`` fails when the target exists, so the publish is
        # exclusive *and* atomic; the fallback (``rename``) is atomic too.
        try:
            os.link(tmp, target)
            tmp.unlink(missing_ok=True)
        except FileExistsError:
            envelope.id = new_envelope_id()
            target = pdir / f"{envelope.id}.json"
            os.rename(tmp, target)
        except OSError:
            os.rename(tmp, target)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise

    return target


# ---------------------------------------------------------------------------
# Reading and claiming
# ---------------------------------------------------------------------------

def list_pending(session_id: str) -> list[Envelope]:
    """List the envelopes waiting in ``<session>/pending/``.

    Unreadable files are skipped (they are not messages the consumer can
    deliver).  Returns them oldest first.
    """
    pdir = pending_dir(session_id)
    if not pdir.is_dir():
        return []

    envelopes: list[Envelope] = []
    for entry in sorted(pdir.iterdir()):
        if not entry.is_file() or entry.suffix != ".json":
            continue
        try:
            raw = entry.read_text(encoding="utf-8")
            envelopes.append(Envelope.from_dict(json.loads(raw)))
        except (OSError, json.JSONDecodeError, TypeError, KeyError, ValueError):
            continue
    envelopes.sort(key=lambda e: e.created)
    return envelopes


def claim(session_id: str, cb_id: str) -> Optional[Path]:
    """Claim one envelope by renaming it ``pending/`` → ``delivered/``.

    The rename is the exactly-once guarantee: the loser of the race gets
    ``FileNotFoundError`` and returns ``None``.
    """
    pdir = pending_dir(session_id)
    ddir = delivered_dir(session_id)
    if not pdir.is_dir():
        return None
    _ensure_dir(ddir)

    src = pdir / f"{cb_id}.json"
    dst = ddir / f"{cb_id}.json"
    try:
        os.rename(src, dst)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        return None
    return dst


def list_all_pending() -> list[tuple[str, Envelope]]:
    """Every undelivered envelope in the inbox, across all sessions.

    This is the *pull* path: a session whose parent went away leaves its
    envelope behind, and ``subagent list`` surfaces it.  No process ever
    reclaims another session's inbox — listing is not claiming.
    """
    root = inbox_root()
    if not root.is_dir():
        return []

    found: list[tuple[str, Envelope]] = []
    for sdir in sorted(root.iterdir()):
        if not sdir.is_dir():
            continue
        for env in list_pending(sdir.name):
            found.append((sdir.name, env))
    return found


# ---------------------------------------------------------------------------
# Retention
# ---------------------------------------------------------------------------

def sweep_inbox(
    *,
    delivered_ttl_s: int = DELIVERED_TTL_S,
    pending_ttl_s: int = PENDING_TTL_S,
    now: Optional[float] = None,
) -> list[str]:
    """Delete envelopes past their retention window.

    ``delivered/`` keeps 7 days, ``pending/`` 30.  Returns the paths that
    were removed.  Runs on the store-touching commands (``list``,
    ``spawn``), mirroring the job store's sweep.
    """
    root = inbox_root()
    if not root.is_dir():
        return []

    now_s = time.time() if now is None else now
    removed: list[str] = []

    for sdir in sorted(root.iterdir()):
        if not sdir.is_dir():
            continue

        for sub, ttl in (
            (DELIVERED_DIRNAME, delivered_ttl_s),
            (PENDING_DIRNAME, pending_ttl_s),
        ):
            ddir = sdir / sub
            if not ddir.is_dir():
                continue
            for entry in sorted(ddir.iterdir()):
                if not entry.is_file() or entry.suffix != ".json":
                    continue
                try:
                    age = now_s - entry.stat().st_mtime
                except OSError:
                    continue
                if age > ttl:
                    try:
                        entry.unlink()
                        removed.append(str(entry))
                    except OSError:
                        pass

    return removed
