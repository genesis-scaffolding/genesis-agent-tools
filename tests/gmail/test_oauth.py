"""Tests for my_extensions.gmail.oauth.

Covers:

- ``generate_pkce``: length range, unreserved charset, deterministic
  challenge when randomness + hash are injected.
- ``parse_callback``: pure URL parser + state validator.
- ``resolve_config``: caller > env > persisted precedence.
- ``run_auth_flow`` end-to-end with injected loopback, browser, and
  token-exchange functions (no real network, no real browser).
"""

from __future__ import annotations

import base64
import hashlib

import pytest

from my_extensions.gmail.oauth import (
    CallbackError,
    PkcePair,
    generate_pkce,
    parse_callback,
    resolve_config,
    run_auth_flow,
    _capture_callback_manual,
    GmailNotConfiguredError,
)
from my_extensions.gmail.storage import GmailConfig, GmailTokens


# ---------------------------------------------------------------------------
# PKCE
# ---------------------------------------------------------------------------


def test_generate_pkce_verifier_length_in_range():
    pair = generate_pkce()
    assert 43 <= len(pair.code_verifier) <= 128


def test_generate_pkce_verifier_uses_unreserved_chars():
    pair = generate_pkce()
    import re
    assert re.match(r"^[A-Za-z0-9\-._~]+$", pair.code_verifier)


def test_generate_pkce_challenge_is_sha256_of_verifier():
    pair = generate_pkce()
    expected = base64.urlsafe_b64encode(
        hashlib.sha256(pair.code_verifier.encode("ascii")).digest()
    ).rstrip(b"=").decode("ascii")
    assert pair.code_challenge == expected
    assert pair.code_challenge_method == "S256"


def test_generate_pkce_deterministic_with_stubs():
    """Inject randomness + hash to produce a known fixture."""
    # All-zero bytes → index 0 → "A" for every char (UNRESERVED[0] == "A")
    fake_rb = lambda n: bytes(n)
    fake_hash = lambda data: b"\xde\xad\xbe\xef" * 8  # 32 bytes
    pair = generate_pkce(random_bytes=fake_rb, sha256=fake_hash)
    assert pair.code_verifier == "A" * 64
    expected_challenge = base64.urlsafe_b64encode(b"\xde\xad\xbe\xef" * 8).rstrip(b"=").decode("ascii")
    assert pair.code_challenge == expected_challenge


def test_generate_pkce_two_calls_differ():
    a = generate_pkce()
    b = generate_pkce()
    assert a.code_verifier != b.code_verifier
    assert a.code_challenge != b.code_challenge


# ---------------------------------------------------------------------------
# parse_callback — pure URL parser + state validator
# ---------------------------------------------------------------------------


REDIRECT = "http://127.0.0.1:55555/cb/abc123"


def test_parse_callback_happy_relative():
    code, state = parse_callback("/cb/abc123?code=the-code&state=csrf", "csrf", REDIRECT)
    assert code == "the-code"
    assert state == "csrf"


def test_parse_callback_happy_absolute():
    code, state = parse_callback(f"{REDIRECT}?code=the-code&state=csrf", "csrf", REDIRECT)
    assert code == "the-code"
    assert state == "csrf"


def test_parse_callback_state_mismatch_raises():
    with pytest.raises(CallbackError):
        parse_callback("/cb/abc123?code=x&state=wrong", "expected", REDIRECT)


def test_parse_callback_missing_code_raises():
    with pytest.raises(CallbackError):
        parse_callback("/cb/abc123?state=csrf", "csrf", REDIRECT)


def test_parse_callback_provider_error_surfaced():
    with pytest.raises(CallbackError, match="access_denied"):
        parse_callback(
            "/cb/abc123?error=access_denied&error_description=User+denied",
            "csrf",
            REDIRECT,
        )


def test_parse_callback_absolute_wrong_origin_raises():
    with pytest.raises(CallbackError):
        parse_callback("http://evil.com/cb/abc123?code=x&state=csrf", "csrf", REDIRECT)


# ---------------------------------------------------------------------------
# resolve_config — caller > env > persisted
# ---------------------------------------------------------------------------


def test_resolve_config_caller_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("GMAIL_CLIENT_ID", "env-id")
    monkeypatch.setenv("GMAIL_CLIENT_SECRET", "env-secret")
    cfg = resolve_config(
        client_id="caller-id",
        client_secret="caller-secret",
        cwd=str(tmp_path),
    )
    assert cfg.client_id == "caller-id"
    assert cfg.client_secret == "caller-secret"


def test_resolve_config_env_used_when_no_caller(monkeypatch, tmp_path):
    monkeypatch.setenv("GMAIL_CLIENT_ID", "env-id")
    monkeypatch.setenv("GMAIL_CLIENT_SECRET", "env-secret")
    cfg = resolve_config(cwd=str(tmp_path))
    assert cfg.client_id == "env-id"


def test_resolve_config_persisted_when_no_env(monkeypatch, tmp_path):
    monkeypatch.delenv("GMAIL_CLIENT_ID", raising=False)
    monkeypatch.delenv("GMAIL_CLIENT_SECRET", raising=False)
    from my_extensions.gmail.storage import save_config
    save_config(GmailConfig(client_id="file-id", client_secret="file-secret"), tmp_path)
    cfg = resolve_config(cwd=str(tmp_path))
    assert cfg.client_id == "file-id"


def test_resolve_config_raises_when_nothing_configured(monkeypatch, tmp_path):
    monkeypatch.delenv("GMAIL_CLIENT_ID", raising=False)
    monkeypatch.delenv("GMAIL_CLIENT_SECRET", raising=False)
    with pytest.raises(GmailNotConfiguredError):
        resolve_config(cwd=str(tmp_path))


# ---------------------------------------------------------------------------
# run_auth_flow — end-to-end with injected deps
# ---------------------------------------------------------------------------


class _FakeLoopback:
    def __init__(self, code: str, state: str | None = None):
        self.port = 55555
        self.origin = "http://127.0.0.1:55555"
        self.redirect_uri = f"{self.origin}/cb/xyz"
        self._code = code
        self._state = state
        self.closed = False

    def wait_for_callback(self, expected_state, timeout_ms):
        if self._state is None:
            # Real auth flow passes the state from run_auth_flow; we echo it back.
            self._state = expected_state
        return (self._code, self._state)

    def close(self):
        self.closed = True


def _run_with_stubs(
    tmp_path,
    *,
    code: str = "auth-code-123",
    timeout_ms: int = 1000,
    exchange_result: GmailTokens | None = None,
    exchange_raises: Exception | None = None,
):
    """Drive ``run_auth_flow`` with stubbed loopback / browser / exchange.

    Returns the (AuthResult, fake_loopback, opened_urls, exchange_calls).
    """
    opened_urls: list[str] = []
    exchange_calls: list[dict] = []
    loopback = _FakeLoopback(code=code)

    def start_loopback_fn():
        return loopback

    def open_browser_fn(url):
        opened_urls.append(url)

    def exchange_fn(**kwargs):
        exchange_calls.append(kwargs)
        if exchange_raises is not None:
            raise exchange_raises
        return exchange_result or GmailTokens(
            access_token="ya29.access",
            refresh_token="1//refresh",
            expiry=1_700_000_000_000,
        )

    result = run_auth_flow(
        client_id="id",
        client_secret="sec",
        timeout_ms=timeout_ms,
        cwd=str(tmp_path),
        start_loopback_fn=start_loopback_fn,
        open_browser_fn=open_browser_fn,
        exchange_fn=exchange_fn,
    )
    return result, loopback, opened_urls, exchange_calls


def test_run_auth_flow_happy_path_persists_tokens(tmp_path):
    tokens = GmailTokens(access_token="ya29.access", refresh_token="1//refresh", expiry=1_700_000_000_000)
    result, loopback, opened_urls, exchange_calls = _run_with_stubs(
        tmp_path, exchange_result=tokens,
    )

    assert result.ok is True
    assert "Authorized" in result.message
    assert "Tokens saved" in result.message
    assert "Testing publishing status" in result.message
    assert "expire after 7 days" in result.message
    assert len(opened_urls) == 1
    assert opened_urls[0].startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert "code_challenge=" in opened_urls[0]
    assert "state=" in opened_urls[0]
    assert "access_type=offline" in opened_urls[0]
    assert "prompt=consent" in opened_urls[0]

    # exchange_fn was called with the right kwargs.
    assert exchange_calls[0]["code"] == "auth-code-123"
    assert exchange_calls[0]["client_id"] == "id"
    assert exchange_calls[0]["client_secret"] == "sec"
    assert exchange_calls[0]["redirect_uri"] == loopback.redirect_uri

    # Tokens + config persisted to disk.
    from my_extensions.gmail.storage import load_config, load_tokens
    assert load_config(tmp_path) == GmailConfig(client_id="id", client_secret="sec")
    persisted_tokens = load_tokens(tmp_path)
    assert persisted_tokens is not None
    assert persisted_tokens.access_token == "ya29.access"
    assert persisted_tokens.refresh_token == "1//refresh"
    assert persisted_tokens.refresh_obtained_at is not None

    # Loopback was closed in finally.
    assert loopback.closed is True


def test_run_auth_flow_no_config_returns_failure(tmp_path, monkeypatch):
    """No client_id/secret, no env, no persisted config → ok=False."""
    monkeypatch.delenv("GMAIL_CLIENT_ID", raising=False)
    monkeypatch.delenv("GMAIL_CLIENT_SECRET", raising=False)

    opened_urls: list[str] = []
    exchange_calls: list[dict] = []
    loopback = _FakeLoopback(code="x")

    result = run_auth_flow(
        # No client_id / client_secret kwargs.
        cwd=str(tmp_path),
        timeout_ms=1000,
        start_loopback_fn=lambda: loopback,
        open_browser_fn=lambda url: opened_urls.append(url),
        exchange_fn=lambda **kw: (exchange_calls.append(kw) or GmailTokens(
            access_token="a", refresh_token="r", expiry=1,
        )),
    )
    assert result.ok is False
    assert "credentials not configured" in result.error
    # No browser opened and no exchange attempted.
    assert opened_urls == []
    assert exchange_calls == []


def test_run_auth_flow_exchange_failure_returns_failure(tmp_path):
    result, _, _, _ = _run_with_stubs(
        tmp_path, exchange_raises=RuntimeError("bad token"),
    )
    assert result.ok is False
    assert "Token exchange failed" in result.error
    assert "bad token" in result.error

# ---------------------------------------------------------------------------
# Real loopback server (the part the stubs above skip)
# ---------------------------------------------------------------------------
#
# The previous tests in this file mock out the loopback server entirely,
# which is what allowed a serious hang bug to ship: ``HTTPServer.shutdown()``
# blocks waiting on an internal ``__is_shut_down`` event that only
# ``serve_forever()`` ever sets. Because we use ``handle_request()``
# (one-shot), ``shutdown()`` hangs forever once the request has been
# served, and the CLI never exits. The test below exercises the real
# ``_real_start_loopback_server`` against a real TCP socket so this class
# of bug is caught going forward.
# ---------------------------------------------------------------------------


def test_real_loopback_server_tears_down_cleanly_after_one_request():
    import socket
    import threading
    import time
    import urllib.request

    from my_extensions.gmail.oauth import _real_start_loopback_server

    received: list[str] = []
    event = threading.Event()

    def on_request(url: str) -> None:
        received.append(url)
        event.set()

    port, close = _real_start_loopback_server(on_request, "/cb/test")

    # Simulate the browser hitting the OAuth callback.
    def hit() -> None:
        try:
            urllib.request.urlopen(
                f"http://127.0.0.1:{port}/cb/test?code=abc&state=xyz",
                timeout=3,
            )
        except Exception:
            pass  # The server may close the socket before the response is read.

    threading.Thread(target=hit, daemon=True).start()

    # Give the request time to land and the serve thread time to exit.
    deadline = time.monotonic() + 3
    while not event.is_set() and time.monotonic() < deadline:
        time.sleep(0.05)

    assert event.is_set(), f"server never received the request: {received}"
    assert received == ["/cb/test?code=abc&state=xyz"]

    # The bug we're guarding against: close() used to hang here because
    # HTTPServer.shutdown() waits on an event that handle_request()
    # never sets. We give it 2 seconds; the buggy version hangs forever.
    close_done = threading.Event()

    def _do_close() -> None:
        close()
        close_done.set()

    t = threading.Thread(target=_do_close, daemon=True)
    t.start()
    assert close_done.wait(timeout=2), (
        "close() hung — the loopback server's shutdown() / server_close() "
        "contract has regressed (see _real_start_loopback_server)."
    )


def test_real_loopback_server_close_is_idempotent():
    """Calling close() multiple times must be safe — the OAuth flow
    always calls it twice (once via wait_for_callback's finally, once
    via the explicit close on the returned handle)."""
    import time
    import urllib.request
    import threading

    from my_extensions.gmail.oauth import _real_start_loopback_server

    event = threading.Event()

    def on_request(url: str) -> None:
        event.set()

    port, close = _real_start_loopback_server(on_request, "/cb/test")

    def hit() -> None:
        try:
            urllib.request.urlopen(
                f"http://127.0.0.1:{port}/cb/test?code=x&state=y",
                timeout=3,
            )
        except Exception:
            pass

    threading.Thread(target=hit, daemon=True).start()

    deadline = time.monotonic() + 3
    while not event.is_set() and time.monotonic() < deadline:
        time.sleep(0.05)

    close_done = threading.Event()

    def _do_two_closes() -> None:
        close()
        close()  # must not raise
        close_done.set()

    t = threading.Thread(target=_do_two_closes, daemon=True)
    t.start()
    assert close_done.wait(timeout=2), "second close() blocked the first"


# ---------------------------------------------------------------------------
# Manual (paste-back) mode
# ---------------------------------------------------------------------------


def test_manual_capture_parses_pasted_loopback_url():
    captured: list[str] = []

    def prompt_fn(msg):
        captured.append(msg)
        return f"  {REDIRECT}?code=pasted-code&state=csrf  "

    code, state = _capture_callback_manual(REDIRECT, "csrf", prompt_fn=prompt_fn)
    assert code == "pasted-code"
    assert state == "csrf"
    assert captured
    assert "address bar" in captured[0]
    assert REDIRECT in captured[0]  # expected redirect printed for reference


def test_manual_capture_rejects_wrong_origin():
    def prompt_fn(msg):
        return "http://10.0.0.5:8080/cb/xyz?code=x&state=csrf"

    with pytest.raises(CallbackError, match="origin/path"):
        _capture_callback_manual(REDIRECT, "csrf", prompt_fn=prompt_fn)


def test_manual_capture_rejects_empty_paste():
    def prompt_fn(msg):
        return "   "

    with pytest.raises(CallbackError, match="No callback URL pasted"):
        _capture_callback_manual(REDIRECT, "csrf", prompt_fn=prompt_fn)


def test_manual_capture_rejects_state_mismatch():
    def prompt_fn(msg):
        return f"{REDIRECT}?code=x&state=not-the-state"

    with pytest.raises(CallbackError, match="State mismatch"):
        _capture_callback_manual(REDIRECT, "csrf", prompt_fn=prompt_fn)


def _run_manual_flow(tmp_path, *, prompt_url: str, exchange_code: list[str]):
    """Run run_auth_flow in manual mode with a deterministic PKCE pair.

    generate_pkce is patched so the state (verifier[:32]) is known to
    the test; the prompt fn 'pastes' the given URL, standing in for the
    human copying the redirect URL from their browser's address bar.
    """
    import my_extensions.gmail.oauth as o

    loopback = _FakeLoopback(code="unused")
    o.generate_pkce = lambda: PkcePair(code_verifier="v" * 64, code_challenge="chal")
    try:
        return run_auth_flow(
            client_id="id",
            client_secret="sec",
            timeout_ms=1000,
            cwd=str(tmp_path),
            start_loopback_fn=lambda: loopback,
            open_browser_fn=lambda url: (_ for _ in ()).throw(
                AssertionError("no browser in manual mode")
            ),
            exchange_fn=lambda **kw: (exchange_code.append(kw["code"]) or GmailTokens(
                access_token="ya29.m", refresh_token="1//r", expiry=1_700_000_000_000,
            )),
            manual=True,
            prompt_fn=lambda msg: prompt_url,
        ), loopback
    finally:
        import importlib
        importlib.reload(o)


def test_run_auth_flow_manual_happy_path(tmp_path):
    """Manual mode: no browser opened, prompt supplies the code, tokens persist."""
    exchange_code: list[str] = []
    redirect = _FakeLoopback(code="x").redirect_uri
    expected_state = "v" * 32

    result, loopback = _run_manual_flow(
        tmp_path,
        prompt_url=f"{redirect}?code=manual-code&state={expected_state}",
        exchange_code=exchange_code,
    )
    assert result.ok is True
    assert "Authorized" in result.message
    assert exchange_code == ["manual-code"]
    from my_extensions.gmail.storage import load_tokens
    persisted = load_tokens(tmp_path)
    assert persisted is not None
    assert persisted.access_token == "ya29.m"
    assert loopback.closed is True


def test_run_auth_flow_manual_state_is_honored(tmp_path):
    """The state in the pasted URL must equal the flow's generated state."""
    # Patch generate_pkce to produce a known verifier so the state is
    # deterministic, then verify a paste with the wrong state fails.
    redirect = _FakeLoopback(code="x").redirect_uri
    expected_state = "v" * 32

    result, _ = _run_manual_flow(
        tmp_path,
        prompt_url=f"{redirect}?code=c&state={expected_state}",
        exchange_code=[],
    )
    assert result.ok is True

    # Wrong state -> refused.
    result2, _ = _run_manual_flow(
        tmp_path,
        prompt_url=f"{redirect}?code=c&state=wrong",
        exchange_code=[],
    )
    assert result2.ok is False
    assert "State mismatch" in result2.error
