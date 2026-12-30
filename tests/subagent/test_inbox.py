"""Tests for the inbox: the per-session callback channel.

Covers the three properties the channel rests on:

- **Atomicity** — a reader never sees a partial envelope (the writer
  publishes with a rename), and the claim is a rename too.
- **Exactly-once** — concurrent claimers of the same envelope: exactly
  one wins.
- **Retention** — delivered envelopes are swept after 7 days, pending
  ones after 30.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

from my_extensions.subagent import inbox as _inbox


SESSION = "01a26d02-65f3-73c0-a1af-fb3f1a323058"
OTHER_SESSION = "01a26d02-65f3-73c0-a1af-fb3f1a323059"


def _envelope(session: str = SESSION, text: str = "hello") -> _inbox.Envelope:
    return _inbox.Envelope(
        id=_inbox.new_envelope_id(),
        type="job.finished",
        target_session=session,
        created=time.time(),
        text=text,
        payload={"job_id": "s-7k2mf", "status": "ok", "duration_s": 192},
    )


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

def test_deliver_envelope_writes_into_pending():
    env = _envelope()
    path = _inbox.deliver_envelope(SESSION, env)

    assert path == _inbox.pending_dir(SESSION) / f"{env.id}.json"
    assert path.is_file()
    assert path.parent == _inbox.pending_dir(SESSION)


def test_delivered_envelope_is_complete_json():
    """The publish is atomic: no temp file, no partial content."""
    env = _envelope(text="Background job s-7k2mf finished: ok.")
    path = _inbox.deliver_envelope(SESSION, env)

    raw = path.read_text(encoding="utf-8")
    parsed = json.loads(raw)
    assert parsed["id"] == env.id
    assert parsed["type"] == "job.finished"
    assert parsed["target_session"] == SESSION
    assert parsed["text"] == "Background job s-7k2mf finished: ok."
    assert parsed["payload"]["job_id"] == "s-7k2mf"

    # No leftover temp files in the pending directory.
    leftovers = [p.name for p in _inbox.pending_dir(SESSION).iterdir() if p.name.startswith(".")]
    assert leftovers == []


def test_envelope_roundtrip():
    env = _envelope()
    restored = _inbox.Envelope.from_dict(json.loads(json.dumps(env.to_dict())))
    assert restored == env


def test_list_pending_reads_envelopes():
    env = _envelope()
    _inbox.deliver_envelope(SESSION, env)

    pending = _inbox.list_pending(SESSION)
    assert [e.id for e in pending] == [env.id]
    assert pending[0].text == env.text


def test_list_pending_ignores_unreadable_files():
    _inbox.pending_dir(SESSION).mkdir(parents=True, exist_ok=True)
    (_inbox.pending_dir(SESSION) / "cb-broken.json").write_text("{not json", encoding="utf-8")

    assert _inbox.list_pending(SESSION) == []


def test_list_pending_on_missing_inbox_is_empty():
    assert _inbox.list_pending("session-that-never-existed") == []


# ---------------------------------------------------------------------------
# Claiming (exactly-once)
# ---------------------------------------------------------------------------

def test_claim_moves_the_envelope_to_delivered():
    env = _envelope()
    _inbox.deliver_envelope(SESSION, env)

    claimed = _inbox.claim(SESSION, env.id)

    assert claimed == _inbox.delivered_dir(SESSION) / f"{env.id}.json"
    assert claimed is not None and claimed.is_file()
    assert not (_inbox.pending_dir(SESSION) / f"{env.id}.json").exists()
    assert _inbox.list_pending(SESSION) == []


def test_claim_of_a_missing_envelope_returns_none():
    assert _inbox.claim(SESSION, "cb-nope") is None


def test_claim_is_exactly_once_under_concurrent_claimers():
    """Ten threads race for one envelope: exactly one wins."""
    env = _envelope()
    _inbox.deliver_envelope(SESSION, env)

    winners: list[Path] = []
    lock = threading.Lock()
    start = threading.Barrier(10)

    def claimer() -> None:
        start.wait()
        result = _inbox.claim(SESSION, env.id)
        if result is not None:
            with lock:
                winners.append(result)

    threads = [threading.Thread(target=claimer) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(winners) == 1
    assert winners[0].is_file()
    assert _inbox.list_pending(SESSION) == []


def test_concurrent_claims_of_many_envelopes_deliver_each_one_once():
    """Every envelope is claimed by exactly one claimer."""
    envelopes = [_envelope(text=f"body {i}") for i in range(8)]
    for env in envelopes:
        _inbox.deliver_envelope(SESSION, env)

    claimed_ids: list[str] = []
    lock = threading.Lock()
    start = threading.Barrier(6)

    def claimer() -> None:
        start.wait()
        for env in envelopes:
            result = _inbox.claim(SESSION, env.id)
            if result is not None:
                with lock:
                    claimed_ids.append(env.id)

    threads = [threading.Thread(target=claimer) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(claimed_ids) == sorted(e.id for e in envelopes)


def test_claim_does_not_touch_another_session():
    env = _envelope()
    _inbox.deliver_envelope(SESSION, env)

    assert _inbox.claim(OTHER_SESSION, env.id) is None
    assert _inbox.list_pending(SESSION) != []


# ---------------------------------------------------------------------------
# Listing across sessions (the pull path)
# ---------------------------------------------------------------------------

def test_list_all_pending_spans_sessions():
    a = _envelope(SESSION)
    b = _envelope(OTHER_SESSION)
    _inbox.deliver_envelope(SESSION, a)
    _inbox.deliver_envelope(OTHER_SESSION, b)

    found = dict((sid, env.id) for sid, env in _inbox.list_all_pending())
    assert found.get(SESSION) == a.id
    assert found.get(OTHER_SESSION) == b.id


def test_list_all_pending_on_empty_inbox():
    assert _inbox.list_all_pending() == []


# ---------------------------------------------------------------------------
# Retention
# ---------------------------------------------------------------------------

def test_sweep_removes_old_delivered_but_keeps_recent():
    env = _envelope()
    _inbox.deliver_envelope(SESSION, env)
    _inbox.claim(SESSION, env.id)

    delivered_file = _inbox.delivered_dir(SESSION) / f"{env.id}.json"
    old = time.time() - (8 * 86400)
    os.utime(delivered_file, (old, old))

    removed = _inbox.sweep_inbox()

    assert str(delivered_file) in removed
    assert not delivered_file.exists()


def test_sweep_removes_old_pending_but_keeps_recent():
    old_env = _envelope()
    _inbox.deliver_envelope(SESSION, old_env)
    old = time.time() - (31 * 86400)
    os.utime(_inbox.pending_dir(SESSION) / f"{old_env.id}.json", (old, old))

    fresh_env = _envelope()
    _inbox.deliver_envelope(SESSION, fresh_env)

    _inbox.sweep_inbox()

    assert not (_inbox.pending_dir(SESSION) / f"{old_env.id}.json").exists()
    assert (_inbox.pending_dir(SESSION) / f"{fresh_env.id}.json").exists()


def test_sweep_on_missing_inbox_is_a_noop():
    assert _inbox.sweep_inbox() == []


# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------

def test_directories_are_private():
    _inbox.ensure_session_dirs(SESSION)
    mode = _inbox.session_dir(SESSION).stat().st_mode & 0o777
    assert mode == 0o700
