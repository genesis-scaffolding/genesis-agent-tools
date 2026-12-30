"""Smoke + functional tests for the utils package.

These are written before the subagents start so the shared surface
they'll be importing is already verified green.
"""
from __future__ import annotations

import json
import stat
from pathlib import Path

import httpx
import pytest

from my_extensions.utils.fs import chmod_600, read_json, write_json
from my_extensions.utils.http import (
    DEFAULT_USER_AGENT,
    FetchResult,
    polite_fetch,
    reset_throttle_for_tests,
)
from my_extensions.utils.paths import (
    app_config_dir,
    app_state_dir,
    legacy_app_dir,
    xdg_config_home,
    xdg_state_home,
)
from my_extensions.utils.render import id_label, no_results_message, pagination_footer


# ---------------------------------------------------------------------------
# fs.write_json / read_json
# ---------------------------------------------------------------------------


def test_write_json_creates_parent_dirs(tmp_path: Path):
    target = tmp_path / "nested" / "deep" / "file.json"
    write_json(target, {"x": 1})
    assert json.loads(target.read_text()) == {"x": 1}


def test_write_json_atomic_no_partial_writes(tmp_path: Path):
    target = tmp_path / "atomic.json"
    write_json(target, {"v": 1})
    # No .atomic.* siblings left behind
    siblings = [p for p in tmp_path.iterdir() if p.name.startswith(".atomic")]
    assert siblings == []


def test_write_json_chmod_600(tmp_path: Path):
    target = tmp_path / "secret.json"
    write_json(target, {"token": "x"})
    mode = target.stat().st_mode & 0o777
    assert mode == 0o600


def test_read_json_returns_default_on_missing(tmp_path: Path):
    target = tmp_path / "missing.json"
    assert read_json(target, default={}) == {}
    assert read_json(target) is None


def test_read_json_returns_default_on_malformed(tmp_path: Path):
    target = tmp_path / "broken.json"
    target.write_text("not json")
    assert read_json(target, default=[]) == []


def test_chmod_600_sets_user_only(tmp_path: Path):
    target = tmp_path / "x.json"
    target.write_text("{}")
    target.chmod(0o644)
    chmod_600(target)
    mode = target.stat().st_mode & 0o777
    assert mode == 0o600


# ---------------------------------------------------------------------------
# http.polite_fetch
# ---------------------------------------------------------------------------


def _fake_response(status: int, body: dict | str) -> httpx.Response:
    request = httpx.Request("GET", "http://test/x")
    if isinstance(body, dict):
        return httpx.Response(status, json=body, request=request)
    return httpx.Response(status, text=body, request=request)


def test_polite_fetch_returns_parsed_json():
    def impl(method, url, **kw):
        return _fake_response(200, {"ok": True, "url": url})

    result = polite_fetch("http://example.com/api", fetch_impl=impl)
    assert isinstance(result, FetchResult)
    assert result.status_code == 200
    assert result.body == {"ok": True, "url": "http://example.com/api"}


def test_polite_fetch_sets_user_agent_when_missing():
    captured = {}

    def impl(method, url, headers=None, **kw):
        captured.update(headers or {})
        return _fake_response(200, {})

    polite_fetch("http://x", fetch_impl=impl)
    assert captured.get("User-Agent") == DEFAULT_USER_AGENT


def test_polite_fetch_preserves_caller_supplied_user_agent():
    captured = {}

    def impl(method, url, headers=None, **kw):
        captured.update(headers or {})
        return _fake_response(200, {})

    polite_fetch("http://x", fetch_impl=impl, user_agent="custom/1.0")
    assert captured.get("User-Agent") == "custom/1.0"


def test_polite_fetch_returns_text_when_as_json_false():
    def impl(method, url, **kw):
        return _fake_response(200, "raw text")

    result = polite_fetch("http://x", fetch_impl=impl, as_json=False)
    assert result.body == "raw text"


def test_polite_fetch_returns_raw_text_when_response_not_json():
    def impl(method, url, **kw):
        return _fake_response(200, "<html>not json</html>")

    result = polite_fetch("http://x", fetch_impl=impl)
    assert result.body == "<html>not json</html>"


def test_polite_fetch_does_not_retry_4xx():
    calls = []

    def impl(method, url, **kw):
        calls.append(url)
        return _fake_response(404, {"err": "missing"})

    polite_fetch("http://x", fetch_impl=impl)
    assert len(calls) == 1


def test_polite_fetch_retries_5xx_then_succeeds():
    reset_throttle_for_tests()
    calls = []

    def impl(method, url, **kw):
        calls.append(url)
        if len(calls) < 3:
            return _fake_response(503, {"err": "busy"})
        return _fake_response(200, {"ok": True})

    result = polite_fetch("http://x", fetch_impl=impl, max_retries=2)
    assert result.status_code == 200
    assert len(calls) == 3


def test_polite_fetch_returns_last_5xx_when_exhausted():
    calls = []

    def impl(method, url, **kw):
        calls.append(url)
        return _fake_response(503, {"err": "busy"})

    result = polite_fetch("http://x", fetch_impl=impl, max_retries=1)
    assert result.status_code == 503
    assert len(calls) == 2


def test_polite_fetch_throttle_via_min_interval_ms(monkeypatch):
    reset_throttle_for_tests()
    times = []

    def impl(method, url, **kw):
        import time as t
        times.append(t.monotonic())
        return _fake_response(200, {})

    polite_fetch("http://x", fetch_impl=impl, min_interval_ms=20)
    polite_fetch("http://x", fetch_impl=impl, min_interval_ms=20)
    assert len(times) == 2
    # Second call must wait at least ~20 ms after the first.
    assert times[1] - times[0] >= 0.015  # tolerate small clock jitter


# ---------------------------------------------------------------------------
# paths
# ---------------------------------------------------------------------------


def test_xdg_state_home_default(monkeypatch, tmp_path):
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert xdg_state_home() == tmp_path / ".local" / "state"


def test_xdg_state_home_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert xdg_state_home() == tmp_path / "state"


def test_app_state_dir_creates(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    target = app_state_dir("my-app")
    assert target == tmp_path / "my-app"
    assert target.is_dir()


def test_app_config_dir_creates(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    target = app_config_dir("my-app")
    assert target.is_dir()


def test_legacy_app_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert legacy_app_dir("genesis") == tmp_path / ".local" / "share" / "genesis"


# ---------------------------------------------------------------------------
# render
# ---------------------------------------------------------------------------


def test_pagination_footer_basic():
    footer = pagination_footer(shown=10, total=42, limit=10, offset=0, has_more=True)
    assert "_Showing 10 of 42 total" in footer
    assert "limit=10" in footer
    assert "offset=0" in footer
    assert "has more=yes" in footer


def test_pagination_footer_with_filters():
    footer = pagination_footer(
        shown=5, total=12, limit=5, offset=10, has_more=True,
        filters={"status": "needs-action", "search": "", "unused": None},
    )
    # Only non-empty filters are listed.
    assert "status=needs-action" in footer
    assert "search=" not in footer
    assert "unused=" not in footer


def test_pagination_footer_unknown_total():
    footer = pagination_footer(shown=3, total=None, limit=5, offset=0, has_more=True)
    assert "3 of ?" in footer


def test_pagination_footer_approximate_prefix():
    """``approximate=True`` prefixes the total with ``≈`` to signal
    that it's an estimate (Gmail's ``resultSizeEstimate``). Default
    behavior is unchanged so genesis's footers don't get touched.
    """
    exact = pagination_footer(shown=1, total=42, limit=10, offset=0, has_more=True)
    assert "of 42 total" in exact
    assert "≈" not in exact

    approx = pagination_footer(
        shown=1, total=42, limit=10, offset=0, has_more=True, approximate=True,
    )
    assert "of ≈42 total" in approx


def test_pagination_footer_approximate_ignored_when_total_none():
    """When ``total`` is ``None``, the unknown marker stays ``?`` —
    ``approximate`` only affects numeric totals.
    """
    footer = pagination_footer(
        shown=3, total=None, limit=5, offset=0, has_more=True, approximate=True,
    )
    assert "3 of ?" in footer
    assert "≈" not in footer


def test_no_results_message():
    assert no_results_message("tasks") == "No tasks found."
    assert no_results_message("journal entries") == "No journal entries found."


def test_id_label():
    assert id_label("Task", "t-abc") == "[Task ID: t-abc]"
    assert id_label("Project", "p-xyz") == "[Project ID: p-xyz]"
