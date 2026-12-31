"""Tests for my_extensions.genesis.auth."""

from __future__ import annotations

import json
import stat
import time
from pathlib import Path

import httpx
import pytest

from my_extensions.genesis.auth import AuthClient, StoredTokens, TokenStore, token_paths


# ---------------------------------------------------------------------------
# StoredTokens
# ---------------------------------------------------------------------------


def _tok(expires_in: int = 3600, now: float | None = None) -> StoredTokens:
    if now is None:
        now = time.time()
    return StoredTokens(
        access_token="a",
        refresh_token="r",
        token_type="bearer",
        expires_at=now + expires_in,
    )


def test_stored_tokens_is_expired_past():
    t = _tok(expires_in=-100)
    assert t.is_expired() is True


def test_stored_tokens_is_expired_within_skew():
    t = _tok(expires_in=10)  # Less than default 30-second skew.
    assert t.is_expired() is True


def test_stored_tokens_not_expired():
    t = _tok(expires_in=3600)
    assert t.is_expired() is False


def test_stored_tokens_custom_skew():
    t = _tok(expires_in=50)
    assert t.is_expired(skew_seconds=100) is True
    assert t.is_expired(skew_seconds=10) is False


# ---------------------------------------------------------------------------
# TokenStore
# ---------------------------------------------------------------------------


def test_token_store_roundtrip(tmp_path):
    path = tmp_path / "tokens.json"
    store = TokenStore(path)
    tokens = _tok()
    store.save(tokens)
    loaded = store.load()
    assert loaded == tokens


def test_token_store_creates_parent_dirs(tmp_path):
    path = tmp_path / "deep" / "nested" / "tokens.json"
    store = TokenStore(path)
    store.save(_tok())
    assert path.is_file()


def test_token_store_save_sets_chmod_600(tmp_path):
    path = tmp_path / "tokens.json"
    TokenStore(path).save(_tok())
    mode = path.stat().st_mode & 0o777
    # Owner-only read+write. 0o600.
    assert mode == stat.S_IRUSR | stat.S_IWUSR


def test_token_store_load_missing_returns_none(tmp_path):
    assert TokenStore(tmp_path / "nope.json").load() is None


def test_token_store_load_malformed_returns_none(tmp_path):
    path = tmp_path / "tokens.json"
    path.write_text("not valid json")
    assert TokenStore(path).load() is None


def test_token_store_load_missing_field_returns_none(tmp_path):
    path = tmp_path / "tokens.json"
    path.write_text(json.dumps({"access_token": "a"}))  # Missing fields.
    assert TokenStore(path).load() is None


def test_token_store_clear(tmp_path):
    path = tmp_path / "tokens.json"
    TokenStore(path).save(_tok())
    assert path.is_file()
    TokenStore(path).clear()
    assert not path.exists()


def test_token_store_clear_missing_is_noop(tmp_path):
    TokenStore(tmp_path / "nope.json").clear()  # Should not raise.


def test_token_paths_explicit_cwd_is_a_hard_pin(tmp_path, monkeypatch):
    """An explicit ``--cwd`` resolves only at ``<cwd>/.pi/`` — no
    walk up, no pi home — even when an ancestor or the pi home holds
    a tokens file.
    """
    home = tmp_path / "home"
    pi_home = home / ".pi" / "agent"
    pi_home.mkdir(parents=True)
    (pi_home / "genesis-tokens.json").write_text("{}")
    ancestor = tmp_path / "ancestor"
    (ancestor / ".pi").mkdir(parents=True)
    (ancestor / ".pi" / "genesis-tokens.json").write_text("{}")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    pinned = ancestor / "child"
    pinned.mkdir()
    p = token_paths(pinned)
    assert p.tokens_path == pinned / ".pi" / "genesis-tokens.json"


def test_token_paths_implicit_walks_up_to_ancestor(tmp_path, monkeypatch):
    """``cwd=None`` walks up from the process cwd: a nested directory
    finds the ancestor workspace's tokens file.
    """
    (tmp_path / ".pi").mkdir(exist_ok=True)
    (tmp_path / ".pi" / "genesis-tokens.json").write_text("{}")
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: nested))
    assert token_paths().tokens_path == tmp_path / ".pi" / "genesis-tokens.json"


def test_token_paths_implicit_falls_back_to_pi_home(tmp_path, monkeypatch):
    """No ancestor holds a tokens file: the implicit lookup lands in
    the pi home (``$HOME/.pi/agent``).
    """
    home = tmp_path / "home"
    nested = tmp_path / "work" / "sub"
    nested.mkdir(parents=True)
    # The autouse conftest seeds tmp_path/.pi/genesis-tokens.json; remove
    # it so this test exercises the pi-home fallback.
    (tmp_path / ".pi" / "genesis-tokens.json").unlink()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: nested))
    assert token_paths().tokens_path == home / ".pi" / "agent" / "genesis-tokens.json"


def test_token_paths_project_local_beats_home(tmp_path, monkeypatch):
    """A project-local tokens file always wins over the pi home."""
    home = tmp_path / "home"
    (home / ".pi" / "agent").mkdir(parents=True)
    (home / ".pi" / "agent" / "genesis-tokens.json").write_text("{}")
    (tmp_path / ".pi").mkdir(exist_ok=True)
    (tmp_path / ".pi" / "genesis-tokens.json").write_text("{}")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    assert token_paths(tmp_path).tokens_path == tmp_path / ".pi" / "genesis-tokens.json"
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: tmp_path))
    assert token_paths().tokens_path == tmp_path / ".pi" / "genesis-tokens.json"


def test_write_target_follows_resolution(tmp_path, monkeypatch):
    """A save through the resolved path lands in the pi home when no
    ancestor holds a tokens file, and in the ancestor when one does.
    """
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    (tmp_path / ".pi" / "genesis-tokens.json").unlink()  # drop conftest seed
    nested = tmp_path / "sub"
    nested.mkdir()
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: nested))
    TokenStore(token_paths().tokens_path).save(_tok())
    assert (home / ".pi" / "agent" / "genesis-tokens.json").is_file()

    (tmp_path / ".pi" / "genesis-tokens.json").write_text("{}")
    TokenStore(token_paths().tokens_path).save(_tok())
    assert (tmp_path / ".pi" / "genesis-tokens.json").is_file()


def test_token_paths_does_not_read_xdg(tmp_path, monkeypatch):
    """Setting ``XDG_DATA_HOME`` must not affect the resolved path.
    The fallback is the pi home (``$HOME/.pi/agent``), never XDG.
    """
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    home = tmp_path / "home"
    # Remove the conftest-seeded token file so the walk finds nothing.
    (tmp_path / ".pi" / "genesis-tokens.json").unlink()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: tmp_path))
    p = token_paths()
    assert p.tokens_path == home / ".pi" / "agent" / "genesis-tokens.json"
    assert "xdg" not in str(p.tokens_path)


def test_auth_client_requires_store():
    """Regression: ``AuthClient(host, store)`` used to fall back to a
    globally-resolved ``TokenStore()`` (which read from XDG). Now it
    requires an explicit store — silent global fallback is gone."""
    import pytest

    from my_extensions.genesis.auth import AuthClient
    with pytest.raises(TypeError):
        AuthClient("http://localhost:8765")


# ---------------------------------------------------------------------------
# AuthClient (with injected http_post)
# ---------------------------------------------------------------------------


def _stub_post(responses: list[httpx.Response]):
    """Return an ``_HttpPost`` callable that yields successive responses."""
    iterator = iter(responses)

    def post(url, *, data=None, json=None, headers=None):
        return next(iterator)

    return post


def _response(status: int, body: dict | None = None) -> httpx.Response:
    """Build a real httpx.Response with an attached request so raise_for_status works."""
    request = httpx.Request("POST", "http://test/x")
    return httpx.Response(status, json=body or {}, request=request)


def test_auth_client_login_persists_tokens(tmp_path):
    store = TokenStore(tmp_path / "tokens.json")
    post = _stub_post([_response(200, {
        "access_token": "new-a",
        "refresh_token": "new-r",
        "token_type": "bearer",
        "expires_in": 3600,
    })])
    client = AuthClient("http://h", store=store, http_post=post)
    tokens = client.login("alice", "pw")
    assert tokens.access_token == "new-a"
    # Persisted to disk.
    assert store.load() is not None
    assert store.load().access_token == "new-a"


def test_auth_client_login_raises_on_http_error(tmp_path):
    store = TokenStore(tmp_path / "tokens.json")
    post = _stub_post([_response(401, {"detail": "bad creds"})])
    client = AuthClient("http://h", store=store, http_post=post)
    with pytest.raises(httpx.HTTPStatusError):
        client.login("alice", "wrong")


def test_auth_client_refresh_rotates_tokens(tmp_path):
    store = TokenStore(tmp_path / "tokens.json")
    store.save(_tok(expires_in=3600))
    post = _stub_post([_response(200, {
        "access_token": "rotated-a",
        "refresh_token": "rotated-r",
        "expires_in": 3600,
    })])
    client = AuthClient("http://h", store=store, http_post=post)
    new_tokens = client.refresh()
    assert new_tokens.access_token == "rotated-a"
    assert store.load().access_token == "rotated-a"


def test_auth_client_refresh_requires_existing(tmp_path):
    client = AuthClient("http://h", store=TokenStore(tmp_path / "x.json"))
    with pytest.raises(RuntimeError):
        client.refresh()


def test_ensure_authenticated_uses_valid_existing(tmp_path):
    store = TokenStore(tmp_path / "tokens.json")
    store.save(_tok(expires_in=3600))
    post = _stub_post([])  # No HTTP calls expected.
    client = AuthClient("http://h", store=store, http_post=post)
    tokens = client.ensure_authenticated("alice")
    assert tokens.access_token == "a"


def test_ensure_authenticated_refreshes_expired(tmp_path):
    store = TokenStore(tmp_path / "tokens.json")
    store.save(_tok(expires_in=-100))  # Already expired.
    post = _stub_post([_response(200, {
        "access_token": "rotated",
        "refresh_token": "rotated-r",
        "expires_in": 3600,
    })])
    client = AuthClient("http://h", store=store, http_post=post)
    tokens = client.ensure_authenticated("alice")
    assert tokens.access_token == "rotated"


def test_rejected_refresh_clears_the_token_store(tmp_path):
    store = TokenStore(tmp_path / "tokens.json")
    store.save(_tok(expires_in=-100))
    file_state_during_calls: list[bool] = []

    def post(url, *, data=None, json=None, headers=None):
        file_state_during_calls.append(store.path.exists())
        if url.endswith("/auth/refresh"):
            return _response(401, {"detail": "refresh token expired"})
        return _response(200, {
            "access_token": "fresh",
            "refresh_token": "fresh-r",
            "token_type": "bearer",
            "expires_in": 3600,
        })

    client = AuthClient("http://h", store=store, http_post=post)
    tokens = client.ensure_authenticated("alice", password="pw")
    assert tokens.access_token == "fresh"
    # The rejected grant was cleared before the password-grant fallback.
    assert file_state_during_calls == [True, False]
    assert store.load() is not None


def test_transient_refresh_error_does_not_clear_the_token_store(tmp_path):
    store = TokenStore(tmp_path / "tokens.json")
    store.save(_tok(expires_in=-100))
    calls: list[str] = []

    def post(url, *, data=None, json=None, headers=None):
        calls.append(url)
        if len(calls) == 1:
            raise httpx.ConnectError("backend unreachable")
        return _response(503, {"detail": "backend temporarily unavailable"})

    client = AuthClient("http://h", store=store, http_post=post)
    with pytest.raises(RuntimeError, match="retry later") as excinfo:
        client.ensure_authenticated("alice", password="pw")

    message = str(excinfo.value)
    assert "503" in message
    assert "backend temporarily unavailable" in message
    assert len(calls) == 2
    assert store.path.is_file()
    assert store.load() is not None


def test_refresh_failure_message_includes_the_backend_detail(tmp_path):
    store = TokenStore(tmp_path / "tokens.json")
    store.save(_tok(expires_in=-100))
    post = _stub_post([
        _response(401, {"detail": "refresh token expired"}),
    ])
    client = AuthClient("http://h", store=store, http_post=post)

    with pytest.raises(RuntimeError) as excinfo:
        client.refresh()

    message = str(excinfo.value)
    assert "401" in message
    assert "refresh token expired" in message
    assert not isinstance(excinfo.value, httpx.HTTPStatusError)


def test_ensure_authenticated_prompts_for_password_when_missing(tmp_path):
    store = TokenStore(tmp_path / "tokens.json")
    store.save(_tok(expires_in=-100))
    post = _stub_post([
        _response(401),  # Refresh fails.
        _response(200, {
            "access_token": "fresh",
            "refresh_token": "fresh-r",
            "expires_in": 3600,
        }),
    ])
    client = AuthClient("http://h", store=store, http_post=post)
    prompted = []
    def prompt():
        prompted.append(True)
        return "typed-pw"
    tokens = client.ensure_authenticated("alice", password_prompt=prompt)
    assert prompted == [True]
    assert tokens.access_token == "fresh"


def test_ensure_authenticated_raises_when_no_creds(tmp_path):
    client = AuthClient("http://h", store=TokenStore(tmp_path / "x.json"))
    with pytest.raises(RuntimeError, match="No valid tokens"):
        client.ensure_authenticated(None)


def test_logout_clears_tokens(tmp_path):
    store = TokenStore(tmp_path / "tokens.json")
    store.save(_tok())
    AuthClient("http://h", store=store, http_post=_stub_post([])).logout()
    assert store.load() is None


def test_is_authenticated_false_when_missing(tmp_path):
    client = AuthClient("http://h", store=TokenStore(tmp_path / "x.json"))
    assert client.is_authenticated() is False


def test_is_authenticated_true_when_valid(tmp_path):
    store = TokenStore(tmp_path / "tokens.json")
    store.save(_tok(expires_in=3600))
    client = AuthClient("http://h", store=store)
    assert client.is_authenticated() is True


def test_api_host_trailing_slash_stripped(tmp_path):
    post = _stub_post([])
    client = AuthClient("http://h/", store=TokenStore(tmp_path / "x.json"), http_post=post)
    assert client.api_host == "http://h"


# ---------------------------------------------------------------------------
# Host persistence (no more localhost:8765 default)
# ---------------------------------------------------------------------------


def test_login_persists_api_host_with_tokens(tmp_path):
    """Login must record the host so subsequent commands don't need it."""
    store = TokenStore(tmp_path / "tokens.json")
    post = _stub_post([_response(200, {
        "access_token": "a", "refresh_token": "r",
        "token_type": "bearer", "expires_in": 3600,
    })])
    client = AuthClient("https://genesis.example.com", store=store, http_post=post)
    client.login("alice", "pw")
    loaded = store.load()
    assert loaded is not None
    assert loaded.api_host == "https://genesis.example.com"


def test_login_persists_the_ui_host(tmp_path):
    """The UI host travels with the login — it is part of the config."""
    store = TokenStore(tmp_path / "tokens.json")
    post = _stub_post([_response(200, {
        "access_token": "a", "refresh_token": "r",
        "token_type": "bearer", "expires_in": 3600,
    })])
    client = AuthClient("https://genesis.example.com", store=store, http_post=post)
    client.login("alice", "pw", ui_host="http://p3:3000")
    loaded = store.load()
    assert loaded is not None
    assert loaded.ui_host == "http://p3:3000"
    assert json.loads(store.path.read_text())["ui_host"] == "http://p3:3000"


def test_login_without_a_ui_host_keeps_the_stored_one(tmp_path):
    """A login that doesn't mention the UI host must not wipe it."""
    store = TokenStore(tmp_path / "tokens.json")
    store.save(StoredTokens(
        access_token="a", refresh_token="r", token_type="bearer",
        expires_at=time.time() + 3600,
        api_host="http://p3:8765", ui_host="http://p3:3000",
    ))
    post = _stub_post([_response(200, {
        "access_token": "a2", "refresh_token": "r2",
        "token_type": "bearer", "expires_in": 3600,
    })])
    AuthClient("http://p3:8765", store=store, http_post=post).login("u", "pw")
    assert store.load().ui_host == "http://p3:3000"


def test_saved_api_host_returns_persisted_host(tmp_path):
    store = TokenStore(tmp_path / "tokens.json")
    post = _stub_post([_response(200, {
        "access_token": "a", "refresh_token": "r",
        "token_type": "bearer", "expires_in": 3600,
    })])
    AuthClient("https://saved.example.com", store=store, http_post=post).login("u", "pw")
    # Construct a new AuthClient with a different host — it should still
    # be able to recover the persisted host via saved_api_host().
    fresh = AuthClient("http://different", store=store)
    assert fresh.saved_api_host() == "https://saved.example.com"


def test_saved_api_host_returns_none_when_no_tokens(tmp_path):
    client = AuthClient("http://h", store=TokenStore(tmp_path / "x.json"))
    assert client.saved_api_host() is None


def test_refresh_preserves_both_hosts(tmp_path):
    """The regression guard for the refresh path.

    A refresh rebuilds the stored tokens from the refresh response, so
    a host that is not threaded through would be wiped by the first
    silent refresh — the API calls would go to the wrong place and every
    deep link would break with no visible cause.
    """
    store = TokenStore(tmp_path / "tokens.json")
    store.save(StoredTokens(
        access_token="a", refresh_token="r", token_type="bearer",
        expires_at=time.time() + 3600,
        api_host="http://p3:8765", ui_host="http://p3:3000",
    ))
    post = _stub_post([_response(200, {
        "access_token": "rotated-a", "refresh_token": "rotated-r",
        "token_type": "bearer", "expires_in": 3600,
    })])
    AuthClient("http://p3:8765", store=store, http_post=post).refresh()
    loaded = store.load()
    assert loaded.api_host == "http://p3:8765"
    assert loaded.ui_host == "http://p3:3000"
    on_disk = json.loads(store.path.read_text())
    assert on_disk["api_host"] == "http://p3:8765"
    assert on_disk["ui_host"] == "http://p3:3000"


def test_refresh_failure_then_relogin_preserves_both_hosts(tmp_path):
    """The regression guard for the refresh-failure → re-login path.

    A failed refresh clears the token file, and the re-login that
    follows reads the hosts *after* the clear — so the configured
    ui_host used to be wiped, silently, and every deep link broke with
    no visible cause. Both hosts must survive the whole path.
    """
    store = TokenStore(tmp_path / "tokens.json")
    store.save(StoredTokens(
        access_token="a", refresh_token="r", token_type="bearer",
        expires_at=time.time() - 100,  # expired → refresh
        api_host="http://p3:8765", ui_host="http://p3:3000",
    ))
    calls: list[str] = []

    def shim(url, *, data=None, json=None, headers=None):
        calls.append(url)
        if url.endswith("/auth/refresh"):
            return _response(401)
        return _response(200, {
            "access_token": "fresh", "refresh_token": "fresh-r",
            "token_type": "bearer", "expires_in": 3600,
        })

    client = AuthClient("http://p3:8765", store=store, http_post=shim)
    tokens = client.ensure_authenticated("alice", password="pw")
    assert tokens.access_token == "fresh"
    assert calls == [
        "http://p3:8765/api/v1/auth/refresh",
        "http://p3:8765/api/v1/auth/login",
    ]
    loaded = store.load()
    assert loaded.api_host == "http://p3:8765"
    assert loaded.ui_host == "http://p3:3000"
    on_disk = json.loads(store.path.read_text())
    assert on_disk["api_host"] == "http://p3:8765"
    assert on_disk["ui_host"] == "http://p3:3000"
    assert "host" not in on_disk


def test_refresh_uses_persisted_host(tmp_path):
    """If the AuthClient was constructed with a different host than the
    tokens were issued against, refresh must still go to the original
    host (where the refresh token is valid)."""
    store = TokenStore(tmp_path / "tokens.json")
    # Save tokens as if they were issued against the "real" host.
    real_host = "https://real.example.com"
    post = _stub_post([_response(200, {
        "access_token": "rotated-a",
        "refresh_token": "rotated-r",
        "token_type": "bearer",
        "expires_in": 3600,
    })])
    AuthClient(real_host, store=store, http_post=post).login("u", "pw")

    # Now construct a new AuthClient with a wrong host. The refresh
    # call should still hit the real host (where the refresh token is
    # valid), not the wrong host.
    calls: list[str] = []

    def shim(url, *, data=None, json=None, headers=None):
        calls.append(url)
        return _response(200, {
            "access_token": "rotated-2",
            "refresh_token": "rotated-2-r",
            "token_type": "bearer",
            "expires_in": 3600,
        })

    wrong = AuthClient("https://wrong.example.com", store=store, http_post=shim)
    # Force the existing token to be considered expired so refresh runs.
    loaded = store.load()
    loaded.expires_at = time.time() - 100
    store.save(loaded)
    wrong.refresh()
    assert any(real_host in url for url in calls), (
        f"refresh should hit the persisted host {real_host}; got {calls}"
    )
    assert not any("wrong.example.com" in url for url in calls), (
        f"refresh must NOT hit the wrong host; got {calls}"
    )


def test_load_tokens_without_host_field_for_backward_compat(tmp_path):
    """Old token files (written before host was persisted) should still
    load. The host field is Optional."""
    raw = {
        "access_token": "a", "refresh_token": "r",
        "token_type": "bearer", "expires_at": time.time() + 3600,
        # no "host" key — pre-config-change token file
    }
    (tmp_path / "tokens.json").write_text(json.dumps(raw))
    store = TokenStore(tmp_path / "tokens.json")
    loaded = store.load()
    assert loaded is not None
    assert loaded.api_host is None
    assert loaded.ui_host is None
    assert loaded.access_token == "a"


# ---------------------------------------------------------------------------
# Legacy migration: ``host`` → ``api_host`` (no forced re-login)
# ---------------------------------------------------------------------------


def test_legacy_host_key_loads_as_api_host(tmp_path):
    """A token file written before the rename keeps working.

    ``host`` → ``api_host`` is a rename, not a guess: the legacy value
    is carried over verbatim, so no re-authentication is needed.
    """
    raw = {
        "access_token": "a", "refresh_token": "r",
        "token_type": "bearer", "expires_at": time.time() + 3600,
        "host": "http://p3:8765",
    }
    path = tmp_path / "tokens.json"
    path.write_text(json.dumps(raw))
    loaded = TokenStore(path).load()
    assert loaded is not None
    assert loaded.api_host == "http://p3:8765"
    # The UI host is new — a legacy file has none, and it is not derived.
    assert loaded.ui_host is None


def test_the_next_write_drops_the_legacy_host_key(tmp_path):
    """The file heals itself: the next write persists the new shape."""
    raw = {
        "access_token": "a", "refresh_token": "r",
        "token_type": "bearer", "expires_at": time.time() + 3600,
        "host": "http://p3:8765",
    }
    path = tmp_path / "tokens.json"
    path.write_text(json.dumps(raw))
    store = TokenStore(path)
    tokens = store.load()
    store.save(tokens)
    on_disk = json.loads(path.read_text())
    assert on_disk["api_host"] == "http://p3:8765"
    assert "host" not in on_disk

# ---------------------------------------------------------------------------
# The API version prefix
# ---------------------------------------------------------------------------


def test_login_posts_to_the_prefixed_auth_url(tmp_path):
    """The login call carries the API version prefix."""
    calls: list[str] = []

    def post(url, *, data=None, json=None, headers=None):
        calls.append(url)
        return _response(200, {
            "access_token": "a", "refresh_token": "r",
            "token_type": "bearer", "expires_in": 3600,
        })

    store = TokenStore(tmp_path / "tokens.json")
    AuthClient("http://p3:8765", store=store, http_post=post).login("u", "pw")
    assert calls == ["http://p3:8765/api/v1/auth/login"]
    # The stored host stays bare: the prefix is not part of the config.
    assert store.load().api_host == "http://p3:8765"


def test_refresh_posts_to_the_prefixed_auth_url(tmp_path):
    """The refresh call carries the API version prefix."""
    calls: list[str] = []

    def post(url, *, data=None, json=None, headers=None):
        calls.append(url)
        return _response(200, {
            "access_token": "a2", "refresh_token": "r2",
            "token_type": "bearer", "expires_in": 3600,
        })

    store = TokenStore(tmp_path / "tokens.json")
    store.save(StoredTokens(
        access_token="a", refresh_token="r", token_type="bearer",
        expires_at=time.time() + 3600,
        api_host="http://p3:8765",
    ))
    AuthClient("http://p3:8765", store=store, http_post=post).refresh()
    assert calls == ["http://p3:8765/api/v1/auth/refresh"]


def test_a_host_that_already_carries_the_prefix_is_not_doubled(tmp_path):
    """A hand-edited token file must not produce ``/api/v1/api/v1``."""
    calls: list[str] = []

    def post(url, *, data=None, json=None, headers=None):
        calls.append(url)
        return _response(200, {
            "access_token": "a", "refresh_token": "r",
            "token_type": "bearer", "expires_in": 3600,
        })

    store = TokenStore(tmp_path / "tokens.json")
    AuthClient(
        "http://p3:8765/api/v1", store=store, http_post=post
    ).login("u", "pw")
    assert calls == ["http://p3:8765/api/v1/auth/login"]
    assert store.load().api_host == "http://p3:8765"
