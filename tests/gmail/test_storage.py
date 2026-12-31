"""Tests for my_extensions.gmail.storage.

Covers:

- ``StoragePaths`` resolution under ``<cwd>/.pi/``.
- ``GmailConfig`` / ``GmailTokens`` (de)serialization round-trips.
- ``is_token_fresh`` (with the 60-second safety margin).
- File I/O via ``save_config`` / ``load_config`` / ``save_tokens`` /
  ``load_tokens`` — using ``tmp_path`` so the real ``<cwd>/.pi/`` is
  never touched.
- File mode is 0o600 after writing (secrets don't leak).
- ``build_auth_url`` carries the critical ``access_type=offline`` and
  ``prompt=consent`` flags that produce a refresh_token.
- ``exchange_code_for_tokens`` round-trips a successful response and
  rejects a response missing the refresh_token.
- ``refresh_access_token`` ignores the missing-refresh_token warning
  (Google omits it on refresh by design).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
import pytest

from my_extensions.gmail.storage import (
    AuthUrlRequest,
    GMAIL_SCOPE_MODIFY,
    GOOGLE_AUTH_ENDPOINT,
    GmailConfig,
    GmailOAuthError,
    GmailTokens,
    build_auth_url,
    exchange_code_for_tokens,
    has_tokens,
    is_token_fresh,
    load_config,
    load_tokens,
    parse_config,
    parse_tokens,
    refresh_access_token,
    save_config,
    save_tokens,
    serialize_config,
    serialize_tokens,
    token_paths,
)


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


def test_token_paths_explicit_cwd_is_a_hard_pin(tmp_path, monkeypatch):
    """An explicit ``--cwd`` resolves only at ``<cwd>/.pi/`` — no walk
    up, no pi home — even when an ancestor or the pi home holds a
    file. Both files are pinned together.
    """
    home = tmp_path / "home"
    pi_home = home / ".pi" / "agent"
    pi_home.mkdir(parents=True)
    (pi_home / "gmail-tokens.json").write_text("{}")
    ancestor = tmp_path / "ancestor"
    (ancestor / ".pi").mkdir(parents=True)
    (ancestor / ".pi" / "gmail-config.json").write_text("{}")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    pinned = ancestor / "child"
    pinned.mkdir()
    p = token_paths(pinned)
    assert p.config_path == pinned / ".pi" / "gmail-config.json"
    assert p.tokens_path == pinned / ".pi" / "gmail-tokens.json"


def test_token_paths_implicit_walks_up_to_ancestor(tmp_path, monkeypatch):
    """``cwd=None`` walks up from the process cwd: a nested directory
    finds the ancestor workspace's pair.
    """
    (tmp_path / ".pi").mkdir()
    (tmp_path / ".pi" / "gmail-tokens.json").write_text("{}")
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: nested))
    p = token_paths()
    assert p.config_path == tmp_path / ".pi" / "gmail-config.json"
    assert p.tokens_path == tmp_path / ".pi" / "gmail-tokens.json"


def test_token_paths_implicit_falls_back_to_pi_home(tmp_path, monkeypatch):
    """No ancestor holds either file: the implicit lookup lands in
    the pi home (``$HOME/.pi/agent``).
    """
    monkeypatch.delenv("PI_CODING_AGENT_DIR", raising=False)
    home = tmp_path / "home"
    nested = tmp_path / "work" / "sub"
    nested.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: nested))
    p = token_paths()
    assert p.config_path == home / ".pi" / "agent" / "gmail-config.json"
    assert p.tokens_path == home / ".pi" / "agent" / "gmail-tokens.json"


def test_token_paths_config_only_ancestor_anchors_the_pair(tmp_path, monkeypatch):
    """A config-only ancestor (tokens deleted) anchors both files:
    re-authentication writes locally instead of splitting config and
    tokens across two directories.
    """
    (tmp_path / ".pi").mkdir()
    (tmp_path / ".pi" / "gmail-config.json").write_text("{}")
    nested = tmp_path / "sub"
    nested.mkdir()
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: nested))
    p = token_paths()
    assert p.config_path == tmp_path / ".pi" / "gmail-config.json"
    assert p.tokens_path == tmp_path / ".pi" / "gmail-tokens.json"


def test_save_tokens_write_target_follows_resolution(tmp_path, monkeypatch):
    """Writes land where reads resolve: with a local file present the
    save updates it in place; with no local file it goes to the pi
    home.
    """
    monkeypatch.delenv("PI_CODING_AGENT_DIR", raising=False)
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    (tmp_path / ".pi").mkdir()
    (tmp_path / ".pi" / "gmail-tokens.json").write_text("{}")
    nested = tmp_path / "sub"
    nested.mkdir()
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: nested))
    save_tokens(
        GmailTokens(access_token="a", refresh_token="r", expiry=1), None
    )
    assert json.loads((tmp_path / ".pi" / "gmail-tokens.json").read_text())["accessToken"] == "a"
    assert not (home / ".pi" / "agent" / "gmail-tokens.json").exists()

    (tmp_path / ".pi" / "gmail-tokens.json").unlink()
    save_tokens(GmailTokens(access_token="b", refresh_token="r", expiry=2), None)
    assert json.loads((home / ".pi" / "agent" / "gmail-tokens.json").read_text())["accessToken"] == "b"


# ---------------------------------------------------------------------------
# Config (de)serialization
# ---------------------------------------------------------------------------


def test_config_round_trip():
    cfg = GmailConfig(client_id="abc.apps.googleusercontent.com", client_secret="GOCSPX-xyz")
    parsed = parse_config(serialize_config(cfg))
    assert parsed == cfg


def test_parse_config_rejects_missing_fields():
    assert parse_config({}) is None
    assert parse_config({"client_id": "x"}) is None
    assert parse_config({"client_secret": "x"}) is None


def test_parse_config_rejects_empty_strings():
    assert parse_config({"client_id": "", "client_secret": "y"}) is None
    assert parse_config({"client_id": "x", "client_secret": ""}) is None


def test_parse_config_rejects_non_dict():
    assert parse_config("not json") is None
    assert parse_config(None) is None
    assert parse_config([]) is None


# ---------------------------------------------------------------------------
# Tokens (de)serialization
# ---------------------------------------------------------------------------


def test_tokens_round_trip():
    t = GmailTokens(access_token="ya29.x", refresh_token="1//y", expiry=1_700_000_000_000)
    parsed = parse_tokens(serialize_tokens(t))
    assert parsed == t


def test_tokens_roundtrip_preserves_refresh_obtained_at():
    issued_at = 1_700_000_000_000
    token = GmailTokens(
        access_token="ya29.x",
        refresh_token="1//y",
        expiry=1_700_000_000_000,
        refresh_obtained_at=issued_at,
    )

    serialized = serialize_tokens(token)
    assert serialized["refreshObtainedAt"] == issued_at
    assert parse_tokens(serialized) == token


def test_parse_tokens_tolerates_missing_refresh_obtained_at():
    parsed = parse_tokens({
        "accessToken": "ya29.x",
        "refreshToken": "1//y",
        "expiry": 1_700_000_000_000,
    })

    assert parsed is not None
    assert parsed.refresh_obtained_at is None


def test_parse_tokens_rejects_wrong_field_types():
    assert parse_tokens({"accessToken": "x", "refreshToken": "y", "expiry": "not-a-number"}) is None
    assert parse_tokens({"accessToken": 1, "refreshToken": "y", "expiry": 1}) is None
    assert parse_tokens({"accessToken": "x", "refreshToken": "y"}) is None  # no expiry
    assert parse_tokens("not json") is None


# ---------------------------------------------------------------------------
# Freshness
# ---------------------------------------------------------------------------


def test_is_token_fresh_true_with_2min_margin():
    now = 1_000_000_000_000
    t = GmailTokens(access_token="x", refresh_token="y", expiry=now + 120_000)
    assert is_token_fresh(t, now=now) is True


def test_is_token_fresh_false_inside_60s_safety_window():
    now = 1_000_000_000_000
    t = GmailTokens(access_token="x", refresh_token="y", expiry=now + 30_000)
    assert is_token_fresh(t, now=now) is False


def test_is_token_fresh_false_when_already_expired():
    now = 1_000_000_000_000
    t = GmailTokens(access_token="x", refresh_token="y", expiry=now - 1)
    assert is_token_fresh(t, now=now) is False


def test_is_token_fresh_uses_real_clock_when_now_omitted():
    t = GmailTokens(access_token="x", refresh_token="y", expiry=int(time.time() * 1000) + 3600_000)
    assert is_token_fresh(t) is True


# ---------------------------------------------------------------------------
# File I/O
# ---------------------------------------------------------------------------


def test_save_and_load_config_round_trip(tmp_path):
    cfg = GmailConfig(client_id="abc", client_secret="def")
    save_config(cfg, tmp_path)
    assert load_config(tmp_path) == cfg


def test_save_config_creates_parent_dirs(tmp_path):
    save_config(GmailConfig(client_id="a", client_secret="b"), tmp_path)
    assert (tmp_path / ".pi").is_dir()
    assert (tmp_path / ".pi" / "gmail-config.json").is_file()


def test_save_config_writes_chmod_600(tmp_path):
    save_config(GmailConfig(client_id="a", client_secret="b"), tmp_path)
    path = tmp_path / ".pi" / "gmail-config.json"
    import stat
    mode = path.stat().st_mode & 0o777
    assert mode == stat.S_IRUSR | stat.S_IWUSR


def test_load_config_missing_returns_none(tmp_path):
    assert load_config(tmp_path) is None


def test_load_config_malformed_returns_none(tmp_path):
    path = tmp_path / ".pi" / "gmail-config.json"
    path.parent.mkdir(parents=True)
    path.write_text("not valid json")
    assert load_config(tmp_path) is None


def test_save_and_load_tokens_round_trip(tmp_path):
    t = GmailTokens(access_token="a", refresh_token="b", expiry=42)
    save_tokens(t, tmp_path)
    assert load_tokens(tmp_path) == t


def test_save_tokens_writes_chmod_600(tmp_path):
    save_tokens(GmailTokens(access_token="a", refresh_token="b", expiry=1), tmp_path)
    path = tmp_path / ".pi" / "gmail-tokens.json"
    import stat
    mode = path.stat().st_mode & 0o777
    assert mode == stat.S_IRUSR | stat.S_IWUSR


def test_load_tokens_missing_returns_none(tmp_path):
    assert load_tokens(tmp_path) is None


def test_load_tokens_corrupt_returns_none(tmp_path):
    path = tmp_path / ".pi" / "gmail-tokens.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not valid json")
    assert load_tokens(tmp_path) is None


def test_load_tokens_missing_field_returns_none(tmp_path):
    path = tmp_path / ".pi" / "gmail-tokens.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"accessToken": "a"}))
    assert load_tokens(tmp_path) is None


def test_has_tokens(tmp_path):
    assert has_tokens(tmp_path) is False
    save_tokens(GmailTokens(access_token="a", refresh_token="b", expiry=1), tmp_path)
    assert has_tokens(tmp_path) is True


# ---------------------------------------------------------------------------
# build_auth_url
# ---------------------------------------------------------------------------


def _auth_url() -> str:
    return build_auth_url(
        AuthUrlRequest(
            client_id="client-id",
            redirect_uri="http://127.0.0.1:55555",
            scope=GMAIL_SCOPE_MODIFY,
            state="csrf-state",
            code_challenge="challenge",
        )
    )


def test_build_auth_url_includes_required_params():
    url = _auth_url()
    assert url.startswith(GOOGLE_AUTH_ENDPOINT)
    from urllib.parse import urlparse, parse_qs
    q = parse_qs(urlparse(url).query)
    assert q["client_id"] == ["client-id"]
    assert q["redirect_uri"] == ["http://127.0.0.1:55555"]
    assert q["response_type"] == ["code"]
    assert q["scope"] == [GMAIL_SCOPE_MODIFY]
    assert q["state"] == ["csrf-state"]
    assert q["code_challenge"] == ["challenge"]
    assert q["code_challenge_method"] == ["S256"]


def test_build_auth_url_includes_critical_refresh_token_flags():
    url = _auth_url()
    from urllib.parse import urlparse, parse_qs
    q = parse_qs(urlparse(url).query)
    assert q["access_type"] == ["offline"]
    assert q["prompt"] == ["consent"]


def test_build_auth_url_optional_login_hint():
    url = build_auth_url(
        AuthUrlRequest(
            client_id="id",
            redirect_uri="http://127.0.0.1:1",
            scope=GMAIL_SCOPE_MODIFY,
            state="s",
            code_challenge="c",
            login_hint="alice@example.com",
        )
    )
    assert "login_hint=alice%40example.com" in url


# ---------------------------------------------------------------------------
# exchange_code_for_tokens
# ---------------------------------------------------------------------------


def _stub_response(status: int, body: dict) -> httpx.Response:
    request = httpx.Request("POST", "https://oauth2.googleapis.com/token")
    return httpx.Response(status, json=body, request=request)


def test_exchange_code_for_tokens_happy_path():
    captured: dict = {}

    def fetch(method, url, **kwargs):
        captured["method"] = method
        captured["url"] = url
        captured["content"] = kwargs.get("content", "")
        return _stub_response(200, {
            "access_token": "ya29.access",
            "refresh_token": "1//refresh",
            "expires_in": 3600,
            "scope": GMAIL_SCOPE_MODIFY,
            "token_type": "Bearer",
        })

    now = 1_000_000_000_000
    result = exchange_code_for_tokens(
        code="auth-code",
        code_verifier="the-verifier",
        client_id="client-id",
        client_secret="client-secret",
        redirect_uri="http://127.0.0.1:55555",
        fetch_impl=fetch,
        now_ms=now,
    )

    assert captured["method"] == "POST"
    assert captured["url"] == "https://oauth2.googleapis.com/token"
    from urllib.parse import parse_qs
    body = parse_qs(captured["content"])
    assert body["grant_type"] == ["authorization_code"]
    assert body["code"] == ["auth-code"]
    assert body["code_verifier"] == ["the-verifier"]
    assert body["redirect_uri"] == ["http://127.0.0.1:55555"]

    assert result.access_token == "ya29.access"
    assert result.refresh_token == "1//refresh"
    assert result.expiry == now + 3600 * 1000
    assert result.token_type == "Bearer"


def test_exchange_code_for_tokens_requires_refresh_token():
    def fetch(method, url, **kwargs):
        return _stub_response(200, {
            "access_token": "ya29.access",
            "expires_in": 3600,
            "token_type": "Bearer",
        })

    with pytest.raises(RuntimeError, match="did not return a refresh_token"):
        exchange_code_for_tokens(
            code="c",
            code_verifier="v",
            client_id="id",
            client_secret="sec",
            redirect_uri="http://127.0.0.1:1",
            fetch_impl=fetch,
        )


def test_exchange_code_for_tokens_surfaces_error_description():
    def fetch(method, url, **kwargs):
        return _stub_response(400, {"error": "invalid_grant", "error_description": "Code has expired"})

    with pytest.raises(RuntimeError, match="Code has expired"):
        exchange_code_for_tokens(
            code="c",
            code_verifier="v",
            client_id="id",
            client_secret="sec",
            redirect_uri="http://127.0.0.1:1",
            fetch_impl=fetch,
        )


# ---------------------------------------------------------------------------
# refresh_access_token
# ---------------------------------------------------------------------------


def test_refresh_access_token_happy_path():
    captured: dict = {}

    def fetch(method, url, **kwargs):
        captured["content"] = kwargs.get("content", "")
        return _stub_response(200, {
            "access_token": "ya29.new",
            "expires_in": 3600,
            "scope": GMAIL_SCOPE_MODIFY,
            "token_type": "Bearer",
        })

    now = 2_000_000_000_000
    result = refresh_access_token(
        refresh_token="1//old",
        client_id="id",
        client_secret="sec",
        fetch_impl=fetch,
        now_ms=now,
    )

    from urllib.parse import parse_qs
    body = parse_qs(captured["content"])
    assert body["grant_type"] == ["refresh_token"]
    assert body["refresh_token"] == ["1//old"]

    assert result.access_token == "ya29.new"
    assert result.expiry == now + 3600 * 1000
    # No refresh_token in refresh response — caller must carry the old one.
    assert result.refresh_token == ""


def test_refresh_access_token_error_surfaces():
    def fetch(method, url, **kwargs):
        return _stub_response(400, {"error": "invalid_grant", "error_description": "Token has been revoked"})

    with pytest.raises(RuntimeError, match="revoked"):
        refresh_access_token(
            refresh_token="x",
            client_id="id",
            client_secret="sec",
            fetch_impl=fetch,
        )


def test_token_endpoint_error_exposes_oauth_code():
    def fetch(method, url, **kwargs):
        return _stub_response(400, {
            "error": "invalid_grant",
            "error_description": "Token has been expired or revoked.",
        })

    with pytest.raises(GmailOAuthError) as excinfo:
        refresh_access_token(
            refresh_token="x",
            client_id="id",
            client_secret="sec",
            fetch_impl=fetch,
        )

    error = excinfo.value
    assert error.error_code == "invalid_grant"
    assert error.http_status == 400
    assert error.error_description == "Token has been expired or revoked."


def test_token_endpoint_error_message_leads_with_the_code():
    def fetch(method, url, **kwargs):
        return _stub_response(400, {
            "error": "invalid_grant",
            "error_description": "Token has been expired or revoked.",
        })

    with pytest.raises(GmailOAuthError) as excinfo:
        refresh_access_token(
            refresh_token="x",
            client_id="id",
            client_secret="sec",
            fetch_impl=fetch,
        )

    assert str(excinfo.value).startswith("Token endpoint error: invalid_grant")


def _stub_response_text(status: int, text: str) -> httpx.Response:
    """Build an httpx.Response with a raw text body (non-JSON).

    Used to simulate a 4xx response from a proxy or CDN in front of
    Google's token endpoint that returns HTML or a non-standard body.
    """
    request = httpx.Request("POST", "https://oauth2.googleapis.com/token")
    return httpx.Response(status, text=text, request=request)


def test_refresh_access_token_opaque_error_includes_body():
    """When Google's ``error`` / ``error_description`` fields are
    themselves unhelpful (e.g. the bare string "Bad Request"), the
    message should still include a body snippet so the user can see
    what actually came back.

    This mirrors the live failure mode where the message would
    otherwise just say ``Token endpoint error: Bad Request`` with no
    way to diagnose the cause.
    """
    body = {"error": "Bad Request"}
    def fetch(method, url, **kwargs):
        return _stub_response(400, body)

    with pytest.raises(RuntimeError, match="Bad Request") as excinfo:
        refresh_access_token(
            refresh_token="x",
            client_id="id",
            client_secret="sec",
            fetch_impl=fetch,
        )
    # The raw response body is appended as a hint so users can see
    # what Google's endpoint actually said.
    assert "Bad Request" in str(excinfo.value)
    assert "body:" in str(excinfo.value)


def test_token_endpoint_non_json_body_still_diagnosed():
    """A 4xx that comes back as HTML or empty body shouldn't be silently
    swallowed — the user needs to see something actionable."""
    def fetch(method, url, **kwargs):
        return _stub_response_text(502, "<html><body>Bad Gateway</body></html>")

    with pytest.raises(RuntimeError, match="non-JSON body") as excinfo:
        refresh_access_token(
            refresh_token="x",
            client_id="id",
            client_secret="sec",
            fetch_impl=fetch,
        )
    # The raw text is included so the user can see it's a proxy issue,
    # not an OAuth issue.
    assert "Bad Gateway" in str(excinfo.value)