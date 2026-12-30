"""Unit tests for :mod:`my_extensions._context_cache`.

The module is the whole point of the feature, so it is tested directly
rather than only through the CLIs that use it: TTL hit, expiry, remote
drift, hard-failure-without-stale-fallback, host mismatch, ``fresh``
bypass, atomic write, invalidation.

The fetch function is a parameter, so no network and no backend stub is
needed — a closure that records its calls is the whole harness.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from my_extensions import _context_cache as cc


NAME = cc.GAC_CACHE_DIR
HOST = "http://test-host:8765"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch):
    """Pin the module clock so TTL boundaries are exact, not flaky."""
    now = datetime(2026, 10, 22, 12, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(cc, "_now", lambda: now)
    return now


@pytest.fixture
def counter():
    """A fetch stub. Each call to the factory gets its own call counter."""

    def make(payload="fresh content"):
        calls: list[int] = []

        def fetch() -> str:
            calls.append(1)
            return payload

        fetch.calls = calls  # type: ignore[attr-defined]
        return fetch

    return make


def _payload_file(tmp_path: Path, key: str = "persona") -> Path:
    return tmp_path / ".pi" / NAME / f"{key}.json"


def _read_payload(tmp_path: Path, key: str = "persona") -> dict:
    return json.loads(_payload_file(tmp_path, key).read_text())


#: The instant the autouse fixture pins the module clock to.
START = datetime(2026, 10, 22, 12, 0, 0, tzinfo=timezone.utc)


def _clock(monkeypatch, when: datetime) -> None:
    """Move the module clock to ``when``."""
    monkeypatch.setattr(cc, "_now", lambda: when)


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------


def test_cache_dir_lives_under_cwd_dot_pi(tmp_path):
    path = cc.cache_path(tmp_path, NAME, "memory-2026-10-22")
    assert path == tmp_path / ".pi" / "gac-cache" / "memory-2026-10-22.json"


def test_the_two_clis_use_separate_cache_dirs():
    assert cc.GAC_CACHE_DIR != cc.GENESIS_CACHE_DIR


@pytest.mark.parametrize("key", ["", ".", "..", ".hidden", "a/b", "a\\b"])
def test_path_traversal_keys_are_rejected(tmp_path, key):
    with pytest.raises(ValueError):
        cc.cache_path(tmp_path, NAME, key)


# ---------------------------------------------------------------------------
# Miss → fetch → store
# ---------------------------------------------------------------------------


def test_first_read_fetches_and_writes_the_cache_file(tmp_path, counter):
    fetch = counter("persona v1")

    out = cc.read(tmp_path, NAME, "persona", fetch, host=HOST)

    assert out == "persona v1"
    assert fetch.calls == [1]
    stored = _read_payload(tmp_path)
    assert stored["host"] == HOST
    assert stored["content"] == "persona v1"
    assert stored["fetched_at"] == "2026-10-22T12:00:00+00:00"


def test_warm_read_within_ttl_serves_from_cache_without_calling_fetch(
    tmp_path, counter
):
    cc.read(tmp_path, NAME, "persona", counter("persona v1"), host=HOST)
    fetch = counter("persona v2")

    out = cc.read(tmp_path, NAME, "persona", fetch, host=HOST)

    assert out == "persona v1"  # the cache, not the remote
    assert fetch.calls == []  # zero network


def test_each_key_gets_its_own_file(tmp_path, counter):
    cc.read(tmp_path, NAME, "persona", counter("p"), host=HOST)
    cc.read(tmp_path, NAME, "protocol", counter("q"), host=HOST)
    cc.read(tmp_path, NAME, "memory-2026-10-21", counter("r"), host=HOST)

    assert _read_payload(tmp_path, "persona")["content"] == "p"
    assert _read_payload(tmp_path, "protocol")["content"] == "q"
    assert _read_payload(tmp_path, "memory-2026-10-21")["content"] == "r"


# ---------------------------------------------------------------------------
# TTL expiry
# ---------------------------------------------------------------------------


def test_expired_read_refetches_and_updates_the_cache(tmp_path, counter, monkeypatch):
    cc.read(tmp_path, NAME, "persona", counter("persona v1"), host=HOST)
    before = _read_payload(tmp_path)["fetched_at"]

    _clock(monkeypatch, START + cc.CACHE_TTL + timedelta(seconds=1))
    fetch = counter("persona v2")

    out = cc.read(tmp_path, NAME, "persona", fetch, host=HOST)

    assert out == "persona v2"
    assert fetch.calls == [1]
    stored = _read_payload(tmp_path)
    assert stored["content"] == "persona v2"
    assert stored["fetched_at"] > before


def test_cache_is_still_warm_one_second_before_the_ttl(
    tmp_path, counter, monkeypatch
):
    cc.read(tmp_path, NAME, "persona", counter("persona v1"), host=HOST)
    _clock(monkeypatch, START + cc.CACHE_TTL - timedelta(seconds=1))
    fetch = counter("persona v2")

    assert cc.read(tmp_path, NAME, "persona", fetch, host=HOST) == "persona v1"
    assert fetch.calls == []


def test_ttl_is_twenty_four_hours():
    assert cc.CACHE_TTL == timedelta(hours=24)


# ---------------------------------------------------------------------------
# No stale fallback — a failed fetch is a signal, not something to hide
# ---------------------------------------------------------------------------


def test_expired_read_with_a_failing_fetch_propagates_and_keeps_no_stale_answer(
    tmp_path, counter, monkeypatch
):
    cc.read(tmp_path, NAME, "persona", counter("persona v1"), host=HOST)
    _clock(monkeypatch, START + cc.CACHE_TTL + timedelta(seconds=1))

    def boom() -> str:
        raise RuntimeError("backend down")

    with pytest.raises(RuntimeError, match="backend down"):
        cc.read(tmp_path, NAME, "persona", boom, host=HOST)


def test_a_failed_fetch_leaves_the_previous_cache_file_untouched(tmp_path, counter):
    cc.read(tmp_path, NAME, "persona", counter("persona v1"), host=HOST)
    before = _read_payload(tmp_path)

    def boom() -> str:
        raise RuntimeError("backend down")

    with pytest.raises(RuntimeError):
        cc.read(tmp_path, NAME, "persona", boom, host=HOST, fresh=True)

    assert _read_payload(tmp_path) == before


# ---------------------------------------------------------------------------
# Host binding
# ---------------------------------------------------------------------------


def test_a_different_host_is_treated_as_a_miss(tmp_path, counter):
    cc.read(tmp_path, NAME, "persona", counter("from a"), host="http://a:8765")
    fetch = counter("from b")

    out = cc.read(tmp_path, NAME, "persona", fetch, host="http://b:8765")

    assert out == "from b"
    assert fetch.calls == [1]
    assert _read_payload(tmp_path)["host"] == "http://b:8765"


def test_an_unknown_host_never_serves_from_cache(tmp_path, counter):
    """No readable token file → we cannot tell whose content this is."""
    cc.read(tmp_path, NAME, "persona", counter("persona v1"), host=HOST)
    fetch = counter("persona v2")

    out = cc.read(tmp_path, NAME, "persona", fetch, host=None)

    assert out == "persona v2"
    assert fetch.calls == [1]


# ---------------------------------------------------------------------------
# Out-of-band remote mutation
# ---------------------------------------------------------------------------


def test_remote_change_on_the_fetch_path_updates_the_cache(tmp_path, counter, monkeypatch):
    """The cache went stale on the server, not here: pick the server's answer."""
    cc.read(tmp_path, NAME, "persona", counter("persona v1"), host=HOST)
    _clock(monkeypatch, START + cc.CACHE_TTL + timedelta(seconds=1))
    fetch = counter("persona edited elsewhere")

    assert cc.read(tmp_path, NAME, "persona", fetch, host=HOST) == (
        "persona edited elsewhere"
    )
    assert _read_payload(tmp_path)["content"] == "persona edited elsewhere"


def test_an_unchanged_payload_leaves_the_cache_file_byte_identical(
    tmp_path, counter, monkeypatch
):
    cc.read(tmp_path, NAME, "persona", counter("persona v1"), host=HOST)
    before = _payload_file(tmp_path).read_bytes()
    _clock(monkeypatch, START + cc.CACHE_TTL + timedelta(seconds=1))

    assert cc.read(tmp_path, NAME, "persona", counter("persona v1"), host=HOST)
    assert _payload_file(tmp_path).read_bytes() == before


# ---------------------------------------------------------------------------
# fresh bypass
# ---------------------------------------------------------------------------


def test_fresh_skips_a_warm_cache_and_refetches(tmp_path, counter):
    cc.read(tmp_path, NAME, "persona", counter("persona v1"), host=HOST)
    fetch = counter("persona v2")

    out = cc.read(tmp_path, NAME, "persona", fetch, host=HOST, fresh=True)

    assert out == "persona v2"
    assert fetch.calls == [1]
    assert _read_payload(tmp_path)["content"] == "persona v2"


def test_fresh_with_a_failing_fetch_is_a_hard_failure(tmp_path, counter):
    cc.read(tmp_path, NAME, "persona", counter("persona v1"), host=HOST)

    def boom() -> str:
        raise RuntimeError("backend down")

    with pytest.raises(RuntimeError, match="backend down"):
        cc.read(tmp_path, NAME, "persona", boom, host=HOST, fresh=True)


def test_fresh_on_a_cold_cache_writes_the_file(tmp_path, counter):
    fetch = counter("persona v1")

    assert cc.read(tmp_path, NAME, "persona", fetch, host=HOST, fresh=True) == (
        "persona v1"
    )
    assert fetch.calls == [1]
    assert _read_payload(tmp_path)["content"] == "persona v1"


# ---------------------------------------------------------------------------
# Nothing to cache
# ---------------------------------------------------------------------------


def test_a_fetch_returning_none_writes_nothing(tmp_path, counter):
    fetch = counter()

    assert cc.read(tmp_path, NAME, "persona", lambda: None, host=HOST) is None
    assert fetch.calls == []
    assert not _payload_file(tmp_path).exists()


def test_a_none_fetch_does_not_disturb_an_existing_entry(tmp_path, counter):
    cc.read(tmp_path, NAME, "persona", counter("persona v1"), host=HOST)
    before = _payload_file(tmp_path).read_bytes()

    assert cc.read(tmp_path, NAME, "persona", lambda: None, host=HOST, fresh=True) is None
    assert _payload_file(tmp_path).read_bytes() == before


# ---------------------------------------------------------------------------
# Corrupt / hostile cache files
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        "{not json",
        "[]",
        '{"host": "http://test-host:8765"}',              # no content
        '{"host": "http://test-host:8765", "content": 7}',  # wrong type
        '{"content": "x", "fetched_at": "nonsense"}',        # no host
        '{"host": "http://test-host:8765", "content": "x"}',  # no fetched_at
        '{"host": "http://test-host:8765", "content": "x",'
        ' "fetched_at": "nonsense"}',                        # bad timestamp
    ],
)
def test_a_corrupt_cache_file_falls_back_to_fetching(tmp_path, counter, body):
    path = _payload_file(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(body)
    fetch = counter("from the server")

    out = cc.read(tmp_path, NAME, "persona", fetch, host=HOST)

    assert out == "from the server"
    assert fetch.calls == [1]
    # And the healthy payload replaces the garbage.
    assert _read_payload(tmp_path)["content"] == "from the server"


def test_a_naive_timestamp_is_read_as_utc(tmp_path, counter, monkeypatch):
    """A cache file written by a naive-clock tool must not read as expired."""
    cc.read(tmp_path, NAME, "persona", counter("persona v1"), host=HOST)
    path = _payload_file(tmp_path)
    data = json.loads(path.read_text())
    data["fetched_at"] = "2026-10-22T11:00:00"
    path.write_text(json.dumps(data))
    fetch = counter("persona v2")

    assert cc.read(tmp_path, NAME, "persona", fetch, host=HOST) == "persona v1"
    assert fetch.calls == []


# ---------------------------------------------------------------------------
# Atomic write
# ---------------------------------------------------------------------------


def test_writes_leave_no_temporary_files_behind(tmp_path, counter):
    cc.read(tmp_path, NAME, "persona", counter("persona v1"), host=HOST)

    assert [p.name for p in (tmp_path / ".pi" / NAME).iterdir()] == [
        "persona.json"
    ]


def test_a_failed_replace_leaves_the_previous_entry_intact(
    tmp_path, counter, monkeypatch
):
    """The write is temp-file + rename, so a crash can't truncate the cache."""
    cc.read(tmp_path, NAME, "persona", counter("persona v1"), host=HOST)
    before = _payload_file(tmp_path).read_bytes()

    def boom(src, dst):
        raise OSError("no space left on device")

    monkeypatch.setattr(os, "replace", boom)

    with pytest.raises(OSError, match="no space left"):
        cc.read(tmp_path, NAME, "persona", counter("persona v2"), host=HOST, fresh=True)

    assert _payload_file(tmp_path).read_bytes() == before
    assert [p.name for p in (tmp_path / ".pi" / NAME).iterdir()] == [
        "persona.json"
    ]


# ---------------------------------------------------------------------------
# invalidate
# ---------------------------------------------------------------------------


def test_invalidate_removes_the_file(tmp_path, counter):
    cc.read(tmp_path, NAME, "persona", counter("persona v1"), host=HOST)

    assert cc.invalidate(tmp_path, NAME, "persona") is True
    assert not _payload_file(tmp_path).exists()


def test_invalidate_is_a_no_op_when_nothing_is_cached(tmp_path):
    assert cc.invalidate(tmp_path, NAME, "persona") is False


def test_invalidate_leaves_the_other_targets_alone(tmp_path, counter):
    cc.read(tmp_path, NAME, "persona", counter("p"), host=HOST)
    cc.read(tmp_path, NAME, "protocol", counter("q"), host=HOST)

    cc.invalidate(tmp_path, NAME, "persona")

    assert not _payload_file(tmp_path, "persona").exists()
    assert _read_payload(tmp_path, "protocol")["content"] == "q"


def test_read_after_invalidate_refetches(tmp_path, counter):
    cc.read(tmp_path, NAME, "persona", counter("persona v1"), host=HOST)
    cc.invalidate(tmp_path, NAME, "persona")
    fetch = counter("persona v2")

    assert cc.read(tmp_path, NAME, "persona", fetch, host=HOST) == "persona v2"
    assert fetch.calls == [1]