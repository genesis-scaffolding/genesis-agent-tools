"""Tests for :mod:`my_extensions.gac.auth` — token persistence + OAuth flow."""

from __future__ import annotations

import json
import stat
from pathlib import Path
import time

import httpx
import pytest

from my_extensions.gac.auth import AuthClient, StoredTokens, TokenStore, token_paths


def _post_to(fake_gac):
    """Build an ``http_post`` callable backed by the fake GAC server."""

    def post(url, *, data=None, json=None, headers=None):
        request = httpx.Request(
            "POST", url, data=data, json=json, headers=headers
        )
        resp = fake_gac.handle(request)
        # httpx requires the request on the response before
        # ``raise_for_status`` works.
        resp.request = request
        return resp

    return post


def _tok(expires_in: int = 3600, now: float | None = None) -> StoredTokens:
    if now is None:
        now = time.time()
    return StoredTokens(
        access_token="a",
        refresh_token="r",
        token_type="bearer",
        expires_at=now + expires_in,
    )


def _auth_response(status: int, body: dict | None = None) -> httpx.Response:
    """Build a response with a request attached for raise_for_status."""
    request = httpx.Request("POST", "http://test-host/auth/refresh")
    return httpx.Response(status, json=body or {}, request=request)


# ---------------------------------------------------------------------------
# StoredTokens
# ---------------------------------------------------------------------------


def test_stored_tokens_is_expired_past():
    assert _tok(expires_in=-100).is_expired() is True


def test_stored_tokens_is_expired_within_skew():
    assert _tok(expires_in=10).is_expired() is True


def test_stored_tokens_not_expired():
    assert _tok(expires_in=3600).is_expired() is False


def test_stored_tokens_custom_skew():
    assert _tok(expires_in=50).is_expired(skew_seconds=100) is True
    assert _tok(expires_in=50).is_expired(skew_seconds=10) is False


# ---------------------------------------------------------------------------
# TokenStore
# ---------------------------------------------------------------------------


def test_token_store_roundtrip(tmp_path):
    store = TokenStore(tmp_path / "tokens.json")
    tokens = _tok()
    store.save(tokens)
    assert store.load() == tokens


def test_token_store_creates_parent_dirs(tmp_path):
    path = tmp_path / "deep" / "nested" / "tokens.json"
    TokenStore(path).save(_tok())
    assert path.is_file()


def test_token_store_save_sets_chmod_600(tmp_path):
    path = tmp_path / "tokens.json"
    TokenStore(path).save(_tok())
    mode = path.stat().st_mode & 0o777
    assert mode == stat.S_IRUSR | stat.S_IWUSR


def test_token_store_load_missing_returns_none(tmp_path):
    assert TokenStore(tmp_path / "nope.json").load() is None


def test_token_store_load_corrupt_returns_none(tmp_path):
    path = tmp_path / "tokens.json"
    path.write_text("{not json")
    assert TokenStore(path).load() is None


def test_token_store_clear_removes_file(tmp_path):
    path = tmp_path / "tokens.json"
    store = TokenStore(path)
    store.save(_tok())
    store.clear()
    assert not path.exists()


def test_token_paths_explicit_cwd_is_a_hard_pin(tmp_path, monkeypatch):
    """An explicit ``--cwd`` resolves only at ``<cwd>/.pi/`` — no
    walk up, no pi home — even when an ancestor or the pi home holds
    a tokens file.
    """
    home = tmp_path / "home"
    pi_home = home / ".pi" / "agent"
    pi_home.mkdir(parents=True)
    (pi_home / "gac-tokens.json").write_text("{}")
    ancestor = tmp_path / "ancestor"
    (ancestor / ".pi").mkdir(parents=True)
    (ancestor / ".pi" / "gac-tokens.json").write_text("{}")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    pinned = ancestor / "child"
    pinned.mkdir()
    paths = token_paths(pinned)
    assert paths.tokens_path == pinned / ".pi" / "gac-tokens.json"


def test_token_paths_implicit_walks_up_and_falls_back_to_home(tmp_path, monkeypatch):
    """``cwd=None`` walks up from the process cwd to the nearest
    ancestor holding a tokens file, and falls back to the pi home
    when no ancestor has one.
    """
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    (tmp_path / ".pi").mkdir(exist_ok=True)
    (tmp_path / ".pi" / "gac-tokens.json").write_text("{}")
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: nested))
    assert token_paths().tokens_path == tmp_path / ".pi" / "gac-tokens.json"

    # Remove the ancestor file: the walk now finds nothing, so the
    # implicit lookup falls back to the pi home.
    (tmp_path / ".pi" / "gac-tokens.json").unlink()
    bare = tmp_path / "bare" / "sub"
    bare.mkdir(parents=True)
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: bare))
    assert token_paths().tokens_path == home / ".pi" / "agent" / "gac-tokens.json"


def test_write_target_follows_resolution(tmp_path, monkeypatch):
    """A save through the resolved path lands in the pi home when no
    ancestor holds a tokens file, and in the ancestor when one does.
    """
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    (tmp_path / ".pi" / "gac-tokens.json").unlink()  # drop conftest seed
    nested = tmp_path / "sub"
    nested.mkdir()
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: nested))
    TokenStore(token_paths().tokens_path).save(_tok())
    assert (home / ".pi" / "agent" / "gac-tokens.json").is_file()

    (tmp_path / ".pi" / "gac-tokens.json").write_text("{}")
    TokenStore(token_paths().tokens_path).save(_tok())
    assert (tmp_path / ".pi" / "gac-tokens.json").is_file()


def test_token_paths_project_local_beats_home(tmp_path, monkeypatch):
    """A project-local tokens file always wins over the pi home."""
    home = tmp_path / "home"
    (home / ".pi" / "agent").mkdir(parents=True)
    (home / ".pi" / "agent" / "gac-tokens.json").write_text("{}")
    (tmp_path / ".pi").mkdir(exist_ok=True)
    (tmp_path / ".pi" / "gac-tokens.json").write_text("{}")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: tmp_path))
    assert token_paths().tokens_path == tmp_path / ".pi" / "gac-tokens.json"


# ---------------------------------------------------------------------------
# AuthClient — login / refresh / logout
# ---------------------------------------------------------------------------


def test_login_persists_tokens_with_host(tmp_path, fake_gac):
    store = TokenStore(tmp_path / "gac-tokens.json")
    auth = AuthClient(
        "http://test-host:8765", store=store, http_post=_post_to(fake_gac)
    )
    tokens = auth.login("gen", "hunter2")
    assert tokens.access_token == "fake-access-token"
    assert tokens.refresh_token == "fake-refresh-token"
    assert tokens.api_host == "http://test-host:8765"
    on_disk = json.loads(store.path.read_text())
    assert on_disk["api_host"] == "http://test-host:8765"
    # The password is never written to disk.
    assert "hunter2" not in store.path.read_text()


def test_login_persists_the_ui_host(tmp_path, fake_gac):
    """The UI host travels with the login — it is part of the config."""
    store = TokenStore(tmp_path / "gac-tokens.json")
    auth = AuthClient(
        "http://test-host:8765", store=store, http_post=_post_to(fake_gac)
    )
    auth.login("gen", "hunter2", ui_host="http://test-host:3000")
    on_disk = json.loads(store.path.read_text())
    assert on_disk["ui_host"] == "http://test-host:3000"


def test_login_without_a_ui_host_keeps_the_stored_one(tmp_path, fake_gac):
    """A login that doesn't mention the UI host must not wipe it."""
    store = TokenStore(tmp_path / "gac-tokens.json")
    store.save(StoredTokens(
        access_token="a", refresh_token="r", token_type="bearer",
        expires_at=time.time() + 3600,
        api_host="http://test-host:8765", ui_host="http://test-host:3000",
    ))
    auth = AuthClient(
        "http://test-host:8765", store=store, http_post=_post_to(fake_gac)
    )
    auth.login("gen", "hunter2")
    assert store.load().ui_host == "http://test-host:3000"


def test_login_with_bad_password_raises(tmp_path, fake_gac):
    store = TokenStore(tmp_path / "gac-tokens.json")
    auth = AuthClient(
        "http://test-host:8765", store=store, http_post=_post_to(fake_gac)
    )
    with pytest.raises(httpx.HTTPStatusError):
        auth.login("gen", "wrong")


def test_refresh_rotates_tokens(tmp_path, fake_gac):
    store = TokenStore(tmp_path / "gac-tokens.json")
    store.save(_tok(expires_in=-10))
    auth = AuthClient(
        "http://test-host:8765", store=store, http_post=_post_to(fake_gac)
    )
    tokens = auth.refresh()
    assert tokens.access_token == "fake-access-token"
    assert store.load().is_expired() is False


def test_transient_refresh_error_does_not_clear_the_token_store(tmp_path):
    store = TokenStore(tmp_path / "gac-tokens.json")
    store.save(_tok(expires_in=-100))
    calls: list[str] = []

    def post(url, *, data=None, json=None, headers=None):
        calls.append(url)
        if len(calls) == 1:
            raise httpx.ConnectError("backend unreachable")
        return _auth_response(503, {"detail": "backend temporarily unavailable"})

    auth = AuthClient("http://test-host:8765", store=store, http_post=post)
    with pytest.raises(RuntimeError, match="retry later") as excinfo:
        auth.ensure_authenticated("gen", password="hunter2")

    message = str(excinfo.value)
    assert "503" in message
    assert "backend temporarily unavailable" in message
    assert len(calls) == 2
    assert store.path.is_file()
    assert store.load() is not None


def test_rejected_refresh_clears_the_token_store(tmp_path):
    store = TokenStore(tmp_path / "gac-tokens.json")
    store.save(_tok(expires_in=-100))
    file_state_during_calls: list[bool] = []

    def post(url, *, data=None, json=None, headers=None):
        file_state_during_calls.append(store.path.exists())
        if url.endswith("/auth/refresh"):
            return _auth_response(401, {"detail": "refresh token expired"})
        return _auth_response(200, {
            "access_token": "fresh",
            "refresh_token": "fresh-r",
            "token_type": "bearer",
            "expires_in": 3600,
        })

    auth = AuthClient("http://test-host:8765", store=store, http_post=post)
    tokens = auth.ensure_authenticated("gen", password="hunter2")
    assert tokens.access_token == "fresh"
    # The rejected grant was cleared before the password-grant fallback.
    assert file_state_during_calls == [True, False]
    assert store.load() is not None


def test_refresh_failure_message_includes_the_backend_detail(tmp_path):
    store = TokenStore(tmp_path / "gac-tokens.json")
    store.save(_tok(expires_in=-100))

    def post(url, *, data=None, json=None, headers=None):
        return _auth_response(401, {"detail": "refresh token expired"})

    auth = AuthClient("http://test-host:8765", store=store, http_post=post)
    with pytest.raises(RuntimeError) as excinfo:
        auth.refresh()

    message = str(excinfo.value)
    assert "401" in message
    assert "refresh token expired" in message
    assert not isinstance(excinfo.value, httpx.HTTPStatusError)


def test_ensure_authenticated_refreshes_expired_token(tmp_path, fake_gac):
    store = TokenStore(tmp_path / "gac-tokens.json")
    store.save(_tok(expires_in=-10))
    auth = AuthClient(
        "http://test-host:8765", store=store, http_post=_post_to(fake_gac)
    )
    tokens = auth.ensure_authenticated(None, None)
    assert tokens.access_token == "fake-access-token"


def test_ensure_authenticated_returns_valid_tokens_untouched(tmp_path, fake_gac):
    store = TokenStore(tmp_path / "gac-tokens.json")
    original = _tok(expires_in=3600)
    store.save(original)
    auth = AuthClient(
        "http://test-host:8765", store=store, http_post=_post_to(fake_gac)
    )
    assert auth.ensure_authenticated(None, None) == original


def test_ensure_authenticated_without_credentials_raises(tmp_path, fake_gac):
    store = TokenStore(tmp_path / "gac-tokens.json")
    auth = AuthClient(
        "http://test-host:8765", store=store, http_post=_post_to(fake_gac)
    )
    with pytest.raises(RuntimeError):
        auth.ensure_authenticated(None, None)


def test_logout_clears_tokens(tmp_path, fake_gac):
    store = TokenStore(tmp_path / "gac-tokens.json")
    store.save(_tok())
    auth = AuthClient(
        "http://test-host:8765", store=store, http_post=_post_to(fake_gac)
    )
    auth.logout()
    assert store.load() is None


def test_saved_api_host_reads_the_tokens_file(tmp_path, fake_gac):
    store = TokenStore(tmp_path / "gac-tokens.json")
    auth = AuthClient(
        "http://test-host:8765", store=store, http_post=_post_to(fake_gac)
    )
    assert auth.saved_api_host() is None
    auth.login("gen", "hunter2")
    assert auth.saved_api_host() == "http://test-host:8765"


def test_refresh_preserves_both_hosts(tmp_path, fake_gac):
    """The regression guard for the refresh path.

    A refresh rebuilds the stored tokens from the refresh response, so
    a host that is not threaded through would be wiped by the first
    silent refresh — the API calls would go to the wrong place and every
    deep link would break with no visible cause.
    """
    store = TokenStore(tmp_path / "gac-tokens.json")
    store.save(StoredTokens(
        access_token="a", refresh_token="r", token_type="bearer",
        expires_at=time.time() + 3600,
        api_host="http://test-host:8765", ui_host="http://test-host:3000",
    ))
    auth = AuthClient(
        "http://test-host:8765", store=store, http_post=_post_to(fake_gac)
    )
    auth.refresh()
    loaded = store.load()
    assert loaded.api_host == "http://test-host:8765"
    assert loaded.ui_host == "http://test-host:3000"
    on_disk = json.loads(store.path.read_text())
    assert on_disk["api_host"] == "http://test-host:8765"
    assert on_disk["ui_host"] == "http://test-host:3000"


def test_refresh_failure_then_relogin_preserves_both_hosts(tmp_path, fake_gac):
    """The regression guard for the refresh-failure → re-login path.

    A failed refresh clears the token file, and the re-login that
    follows reads the hosts *after* the clear — so the configured
    ui_host used to be wiped, silently, and every deep link broke with
    no visible cause. Both hosts must survive the whole path.
    """
    store = TokenStore(tmp_path / "gac-tokens.json")
    store.save(StoredTokens(
        access_token="a", refresh_token="r", token_type="bearer",
        expires_at=time.time() - 100,  # expired → refresh
        api_host="http://test-host:8765", ui_host="http://test-host:3000",
    ))
    calls: list[str] = []
    post_to_fake = _post_to(fake_gac)

    def shim(url, *, data=None, json=None, headers=None):
        calls.append(url)
        if url.endswith("/auth/refresh"):
            request = httpx.Request("POST", url)
            return httpx.Response(
                401, json={"detail": "expired"}, request=request
            )
        return post_to_fake(url, data=data, json=json, headers=headers)

    auth = AuthClient(
        "http://test-host:8765", store=store, http_post=shim
    )
    tokens = auth.ensure_authenticated("gen", password="hunter2")
    assert tokens.access_token == "fake-access-token"
    assert calls == [
        "http://test-host:8765/auth/refresh",
        "http://test-host:8765/auth/login",
    ]
    loaded = store.load()
    assert loaded.api_host == "http://test-host:8765"
    assert loaded.ui_host == "http://test-host:3000"
    on_disk = json.loads(store.path.read_text())
    assert on_disk["api_host"] == "http://test-host:8765"
    assert on_disk["ui_host"] == "http://test-host:3000"
    assert "host" not in on_disk


def test_legacy_host_key_loads_as_api_host(tmp_path):
    """A token file written before the rename keeps working.

    ``host`` → ``api_host`` is a rename, not a guess: the legacy value
    is carried over verbatim, so no re-authentication is needed.
    """
    raw = {
        "access_token": "a", "refresh_token": "r",
        "token_type": "bearer", "expires_at": time.time() + 3600,
        "host": "http://test-host:8765",
    }
    path = tmp_path / "gac-tokens.json"
    path.write_text(json.dumps(raw))
    loaded = TokenStore(path).load()
    assert loaded is not None
    assert loaded.api_host == "http://test-host:8765"
    # The UI host is new — a legacy file has none, and it is not derived.
    assert loaded.ui_host is None


def test_the_next_write_drops_the_legacy_host_key(tmp_path):
    """The file heals itself: the next write persists the new shape."""
    raw = {
        "access_token": "a", "refresh_token": "r",
        "token_type": "bearer", "expires_at": time.time() + 3600,
        "host": "http://test-host:8765",
    }
    path = tmp_path / "gac-tokens.json"
    path.write_text(json.dumps(raw))
    store = TokenStore(path)
    store.save(store.load())
    on_disk = json.loads(path.read_text())
    assert on_disk["api_host"] == "http://test-host:8765"
    assert "host" not in on_disk
