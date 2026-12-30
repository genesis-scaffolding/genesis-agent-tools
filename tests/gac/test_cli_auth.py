"""Tests for the ``gac`` CLI: auth group + shared error behaviour."""

from __future__ import annotations

import json
import stat

import httpx
from typer.testing import CliRunner

from my_extensions.gac import auth as auth_mod
from my_extensions.gac.cli import app


runner = CliRunner()


def _post_to(fake_gac):
    def post(url, *, data=None, json=None, headers=None):
        request = httpx.Request(
            "POST", url, data=data, json=json, headers=headers
        )
        resp = fake_gac.handle(request)
        resp.request = request
        return resp

    return post


# ---------------------------------------------------------------------------
# auth login / status / logout
# ---------------------------------------------------------------------------


def test_auth_login_persists_tokens(monkeypatch, fake_gac, seed_tokens):
    monkeypatch.setattr(auth_mod, "_default_http_post", _post_to(fake_gac))
    result = runner.invoke(
        app,
        [
            "auth", "login",
            "--host", "http://test-host:8765",
            "--ui-host", "http://test-host:3000",
            "--user", "gen",
            "--password", "hunter2",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Logged in to http://test-host:8765 as gen." in result.output
    payload = json.loads(seed_tokens.path.read_text())
    assert payload["access_token"] == "fake-access-token"
    assert payload["api_host"] == "http://test-host:8765"
    assert payload["ui_host"] == "http://test-host:3000"
    # The password never lands on disk.
    assert "hunter2" not in seed_tokens.path.read_text()


def test_auth_login_accepts_the_api_host_flag(monkeypatch, fake_gac, seed_tokens):
    """``--api-host`` is the canonical spelling; ``--host`` stays an alias."""
    monkeypatch.setattr(auth_mod, "_default_http_post", _post_to(fake_gac))
    result = runner.invoke(
        app,
        [
            "auth", "login",
            "--api-host", "http://test-host:8765",
            "--ui-host", "http://test-host:3000",
            "--user", "gen",
            "--password", "hunter2",
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(seed_tokens.path.read_text())
    assert payload["api_host"] == "http://test-host:8765"
    assert payload["ui_host"] == "http://test-host:3000"


def test_auth_login_prompts_for_the_ui_host_when_missing(
    monkeypatch, fake_gac, seed_tokens
):
    """A fresh workspace is asked for both hosts."""
    monkeypatch.setattr(auth_mod, "_default_http_post", _post_to(fake_gac))
    # No ui_host in the seeded file → the login must ask for it.
    tokens = seed_tokens.load()
    tokens.ui_host = None
    seed_tokens.save(tokens)

    prompts = []

    def fake_prompt(text, *args, **kwargs):
        prompts.append(text)
        if "UI host" in text:
            return "http://test-host:3000"
        return "http://test-host:8765"

    monkeypatch.setattr("my_extensions.gac.cli.typer.prompt", fake_prompt)
    result = runner.invoke(
        app,
        ["auth", "login", "--user", "gen", "--password", "hunter2"],
    )
    assert result.exit_code == 0, result.output
    assert any("UI host" in p for p in prompts)
    payload = json.loads(seed_tokens.path.read_text())
    assert payload["ui_host"] == "http://test-host:3000"


def test_auth_login_does_not_reprompt_for_a_configured_ui_host(
    monkeypatch, fake_gac, seed_tokens
):
    """A workspace that already has a ui_host is not asked again."""
    monkeypatch.setattr(auth_mod, "_default_http_post", _post_to(fake_gac))
    prompts = []

    def fake_prompt(text, *args, **kwargs):
        prompts.append(text)
        return "http://should-not-be-used"

    monkeypatch.setattr("my_extensions.gac.cli.typer.prompt", fake_prompt)
    result = runner.invoke(
        app,
        [
            "auth", "login",
            "--api-host", "http://test-host:8765",
            "--user", "gen",
            "--password", "hunter2",
        ],
    )
    assert result.exit_code == 0, result.output
    assert not any("UI host" in p for p in prompts)
    payload = json.loads(seed_tokens.path.read_text())
    # The configured UI host survives the login.
    assert payload["ui_host"] == "http://test-host:3000"


def test_auth_login_sets_chmod_600(monkeypatch, fake_gac, seed_tokens):
    monkeypatch.setattr(auth_mod, "_default_http_post", _post_to(fake_gac))
    result = runner.invoke(
        app,
        [
            "auth", "login",
            "--host", "http://test-host:8765",
            "--user", "gen",
            "--password", "hunter2",
        ],
    )
    assert result.exit_code == 0, result.output
    mode = seed_tokens.path.stat().st_mode & 0o777
    assert mode == stat.S_IRUSR | stat.S_IWUSR


def test_auth_login_failure_exits_non_zero(monkeypatch, fake_gac, seed_tokens):
    monkeypatch.setattr(auth_mod, "_default_http_post", _post_to(fake_gac))
    result = runner.invoke(
        app,
        [
            "auth", "login",
            "--host", "http://test-host:8765",
            "--user", "gen",
            "--password", "wrong",
        ],
    )
    assert result.exit_code == 1
    assert "Login failed" in result.output


def test_auth_status_reports_host_and_expiry(seed_tokens):
    result = runner.invoke(app, ["auth", "status"])
    assert result.exit_code == 0, result.output
    assert "API host: http://test-host:8765" in result.output
    assert "UI host: http://test-host:3000" in result.output
    assert "Access token expires" in result.output


def test_auth_status_without_tokens_exits_non_zero(seed_tokens, tmp_path):
    seed_tokens.clear()
    result = runner.invoke(app, ["auth", "status"])
    assert result.exit_code == 1
    assert "Not authenticated" in result.output


def test_auth_logout_clears_tokens(seed_tokens):
    result = runner.invoke(app, ["auth", "logout"])
    assert result.exit_code == 0, result.output
    assert "Logged out" in result.output
    assert seed_tokens.load() is None


# ---------------------------------------------------------------------------
# Unauthenticated behaviour
# ---------------------------------------------------------------------------


def test_command_without_tokens_says_how_to_log_in(seed_tokens):
    """No tokens and no host → the canonical recovery message."""
    seed_tokens.clear()
    result = runner.invoke(app, ["memory", "list"])
    assert result.exit_code == 1
    assert (
        "Not authenticated. Run `gac auth login --host <URL>` to set up."
        in result.output
    )


def test_command_with_expired_tokens_says_how_to_log_in(
    monkeypatch, seed_tokens, fake_gac
):
    """A 401 from the server collapses to the same canonical message."""
    def _offline_post(url, *, data=None, json=None, headers=None):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(auth_mod, "_default_http_post", _offline_post)
    tokens = seed_tokens.load()
    tokens.expires_at = 0
    seed_tokens.save(tokens)

    result = runner.invoke(app, ["memory", "list"])
    assert result.exit_code == 1
    assert (
        "Not authenticated. Run `gac auth login --host <URL>` to set up."
        in result.output
    )


# ---------------------------------------------------------------------------
# Version
# ---------------------------------------------------------------------------


def test_version_command():
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0, result.output
    assert result.output.strip().startswith("gac ")
