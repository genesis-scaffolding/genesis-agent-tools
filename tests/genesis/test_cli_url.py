"""Tests for the ``genesis url`` / ``genesis config`` commands.

The deep link is the configured ``ui_host`` **verbatim** plus the UI's
path convention (the id is a path segment) — there is no port arithmetic
anywhere.
These tests pin that, the two-host config surface (``config show``,
``config set-ui-host``), the two-prompt login flow, and the legacy
``host`` → ``api_host`` migration (no forced re-login).
"""

from __future__ import annotations

import json
import time

import httpx
import pytest
from typer.testing import CliRunner

from my_extensions.genesis import auth as auth_mod
from my_extensions.genesis.cli import app


runner = CliRunner()


def _write_tokens(path, **overrides):
    """Write a token file with the given fields (defaults: seeded hosts)."""
    payload = {
        "access_token": "fake-access",
        "refresh_token": "fake-refresh",
        "token_type": "bearer",
        "expires_at": time.time() + 3600,
        "api_host": "http://test-host:8765",
        "ui_host": "http://test-host:3000",
    }
    payload.update(overrides)
    path.write_text(json.dumps(payload))
    return payload


def _fake_post(calls: list[str]):
    """A stand-in for the auth HTTP poster."""

    def post(url, *, data=None, json=None, headers=None):
        calls.append(url)
        request = httpx.Request("POST", url)
        return httpx.Response(
            200,
            json={
                "access_token": "new-access",
                "refresh_token": "new-refresh",
                "token_type": "bearer",
                "expires_in": 3600,
            },
            request=request,
        )

    return post


# ---------------------------------------------------------------------------
# url — the link is the configured ui_host, verbatim
# ---------------------------------------------------------------------------


def test_url_uses_the_configured_ui_host_verbatim(seed_tokens):
    result = runner.invoke(app, ["url", "journal", "abc"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "http://test-host:3000/journal/j-abc"


def test_url_does_not_contain_the_api_host(seed_tokens):
    """The API host plays no part in a UI link."""
    result = runner.invoke(app, ["url", "journal", "abc"])
    assert result.exit_code == 0, result.output
    assert "8765" not in result.output
    assert "test-host:3000" in result.output


def test_url_with_a_domain_style_ui_host(seed_tokens):
    """The forward-migration case: a domain, and no port invented."""
    _write_tokens(seed_tokens.path, ui_host="https://genesis.example.com")
    result = runner.invoke(app, ["url", "project", "9ab1"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == (
        "https://genesis.example.com/projects/p-9ab1"
    )
    assert ":8765" not in result.output


def test_url_with_a_trailing_slash_ui_host(seed_tokens):
    """No double slash in the link."""
    _write_tokens(seed_tokens.path, ui_host="http://test-host:3000/")
    result = runner.invoke(app, ["url", "journal", "abc"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "http://test-host:3000/journal/j-abc"
    assert "//journal" not in result.output


def test_url_without_an_id_is_the_page(seed_tokens):
    result = runner.invoke(app, ["url", "journal"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "http://test-host:3000/journal"


def test_url_host_flag_overrides_the_configured_value(seed_tokens):
    result = runner.invoke(
        app, ["url", "journal", "abc", "--ui-host", "http://other:3000"]
    )
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "http://other:3000/journal/j-abc"


def test_url_json_shape(seed_tokens):
    result = runner.invoke(app, ["url", "journal", "abc", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload == {
        "kind": "journal",
        "id": "j-abc",
        "url": "http://test-host:3000/journal/j-abc",
        "ui_host": "http://test-host:3000",
        "note": None,
    }


def test_url_unknown_kind_exits_1_and_lists_the_kinds(seed_tokens):
    result = runner.invoke(app, ["url", "nope"])
    assert result.exit_code == 1
    assert "Unknown kind" in result.output
    assert "journal" in result.output
    assert "project" in result.output


def test_url_without_a_ui_host_is_actionable(seed_tokens):
    _write_tokens(seed_tokens.path, ui_host=None)
    result = runner.invoke(app, ["url", "journal", "abc"])
    assert result.exit_code == 1
    assert "No UI host configured" in result.output
    assert "genesis config set-ui-host" in result.output


def test_url_task_carries_the_id_in_the_path(seed_tokens):
    """The Tasks page addresses one task by path (``/tasks/t-…``)."""
    result = runner.invoke(app, ["url", "task", "t-7js6hw", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["url"] == "http://test-host:3000/tasks/t-7js6hw"


def test_url_task_prefixed_bare_tail(seed_tokens):
    result = runner.invoke(app, ["url", "task", "1234", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["url"] == "http://test-host:3000/tasks/t-1234"


@pytest.mark.parametrize(
    "kind,uid,expected",
    [
        ("journal", "j-4b7g9g", "http://test-host:3000/journal/j-4b7g9g"),
        ("task", "t-7js6hw", "http://test-host:3000/tasks/t-7js6hw"),
        ("project", "p-9ab1", "http://test-host:3000/projects/p-9ab1"),
        ("contact", "c-31kd", "http://test-host:3000/contacts/c-31kd"),
    ],
)
def test_url_carries_the_id_in_the_path_for_every_entity_kind(
    seed_tokens, kind, uid, expected
):
    """The SPA's convention: the id is a path segment, not a query param."""
    result = runner.invoke(app, ["url", kind, uid])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == expected


@pytest.mark.parametrize(
    "kind,expected",
    [
        ("profile", "http://test-host:3000/profile"),
        ("life_story", "http://test-host:3000/life-story"),
        ("character", "http://test-host:3000/character"),
        ("dashboard", "http://test-host:3000/"),
        ("focus", "http://test-host:3000/focus"),
        ("calendar", "http://test-host:3000/calendar"),
        ("statistics", "http://test-host:3000/statistics"),
        ("settings", "http://test-host:3000/settings"),
    ],
)
def test_url_without_an_id_is_the_spa_route(seed_tokens, kind, expected):
    result = runner.invoke(app, ["url", kind])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == expected


def test_url_makes_no_network_call(seed_tokens, monkeypatch):
    """``url`` is a pure function of the config — it never talks to the API."""
    import my_extensions.genesis.api.client as client_mod

    def boom(*args, **kwargs):
        raise AssertionError("url must not construct an API client")

    monkeypatch.setattr(client_mod.GenesisClient, "__init__", boom)
    result = runner.invoke(app, ["url", "journal", "abc"])
    assert result.exit_code == 0, result.output


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------


def test_config_show_prints_both_hosts_and_the_path(seed_tokens):
    result = runner.invoke(app, ["config", "show"])
    assert result.exit_code == 0, result.output
    assert "API host: http://test-host:8765" in result.output
    assert "UI host: http://test-host:3000" in result.output
    assert str(seed_tokens.path) in result.output


def test_config_show_json(seed_tokens):
    result = runner.invoke(app, ["config", "show", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["api_host"] == "http://test-host:8765"
    assert payload["ui_host"] == "http://test-host:3000"
    assert payload["path"] == str(seed_tokens.path)


def test_config_set_ui_host_persists_without_re_auth(seed_tokens):
    result = runner.invoke(app, ["config", "set-ui-host", "http://p3:3000"])
    assert result.exit_code == 0, result.output
    on_disk = json.loads(seed_tokens.path.read_text())
    assert on_disk["ui_host"] == "http://p3:3000"
    # The API host is untouched.
    assert on_disk["api_host"] == "http://test-host:8765"


def test_config_set_ui_host_strips_the_trailing_slash(seed_tokens):
    result = runner.invoke(app, ["config", "set-ui-host", "http://p3:3000/"])
    assert result.exit_code == 0, result.output
    on_disk = json.loads(seed_tokens.path.read_text())
    assert on_disk["ui_host"] == "http://p3:3000"


def test_config_set_ui_host_rejects_a_bare_host_port(seed_tokens):
    result = runner.invoke(app, ["config", "set-ui-host", "p3:3000"])
    assert result.exit_code == 1
    assert "Invalid UI host" in result.output


def test_config_set_ui_host_without_tokens_is_not_authenticated(seed_tokens):
    seed_tokens.clear()
    result = runner.invoke(app, ["config", "set-ui-host", "http://p3:3000"])
    assert result.exit_code == 1
    assert "Not authenticated" in result.output


# ---------------------------------------------------------------------------
# Legacy migration: ``host`` → ``api_host``, no forced re-login
# ---------------------------------------------------------------------------


def test_a_legacy_token_file_still_works(seed_tokens):
    """The legacy ``host`` key is carried over verbatim."""
    seed_tokens.path.write_text(json.dumps({
        "access_token": "fake-access",
        "refresh_token": "fake-refresh",
        "token_type": "bearer",
        "expires_at": time.time() + 3600,
        "host": "http://p3:8765",
    }))
    result = runner.invoke(app, ["auth", "status"])
    assert result.exit_code == 0, result.output
    assert "API host: http://p3:8765" in result.output


def test_the_legacy_api_host_still_resolves(seed_tokens):
    """Existing commands are unaffected: the API host resolves as before."""
    from my_extensions.genesis._cli_helpers import _resolve_api_host

    seed_tokens.path.write_text(json.dumps({
        "access_token": "fake-access",
        "refresh_token": "fake-refresh",
        "token_type": "bearer",
        "expires_at": time.time() + 3600,
        "host": "http://p3:8765",
    }))
    assert _resolve_api_host(
        cwd=None, flag_host=None, prompt=False
    ) == "http://p3:8765"


def test_a_legacy_token_file_has_no_ui_host(seed_tokens):
    """``ui_host`` is not derived from the API host — it is configured."""
    seed_tokens.path.write_text(json.dumps({
        "access_token": "fake-access",
        "refresh_token": "fake-refresh",
        "token_type": "bearer",
        "expires_at": time.time() + 3600,
        "host": "http://p3:8765",
    }))
    result = runner.invoke(app, ["url", "journal", "abc"])
    assert result.exit_code == 1
    assert "No UI host configured" in result.output
    assert "genesis config set-ui-host" in result.output


def test_the_next_write_drops_the_legacy_host_key(seed_tokens):
    """The file heals itself on the next write."""
    seed_tokens.path.write_text(json.dumps({
        "access_token": "fake-access",
        "refresh_token": "fake-refresh",
        "token_type": "bearer",
        "expires_at": time.time() + 3600,
        "host": "http://p3:8765",
    }))
    result = runner.invoke(app, ["config", "set-ui-host", "http://p3:3000"])
    assert result.exit_code == 0, result.output
    on_disk = json.loads(seed_tokens.path.read_text())
    assert on_disk["api_host"] == "http://p3:8765"
    assert on_disk["ui_host"] == "http://p3:3000"
    assert "host" not in on_disk


# ---------------------------------------------------------------------------
# auth login — two hosts, two prompts
# ---------------------------------------------------------------------------


def test_auth_login_persists_both_hosts(seed_tokens, monkeypatch):
    monkeypatch.setattr(auth_mod, "_default_http_post", _fake_post([]))
    result = runner.invoke(app, [
        "auth", "login",
        "--api-host", "http://p3:8765",
        "--ui-host", "http://p3:3000",
        "--user", "gen",
        "--password", "pw",
    ])
    assert result.exit_code == 0, result.output
    on_disk = json.loads(seed_tokens.path.read_text())
    assert on_disk["api_host"] == "http://p3:8765"
    assert on_disk["ui_host"] == "http://p3:3000"
    assert "host" not in on_disk


def test_auth_login_accepts_the_host_flag_as_an_alias(seed_tokens, monkeypatch):
    monkeypatch.setattr(auth_mod, "_default_http_post", _fake_post([]))
    result = runner.invoke(app, [
        "auth", "login",
        "--host", "http://p3:8765",
        "--ui-host", "http://p3:3000",
        "--user", "gen",
        "--password", "pw",
    ])
    assert result.exit_code == 0, result.output
    on_disk = json.loads(seed_tokens.path.read_text())
    assert on_disk["api_host"] == "http://p3:8765"
    assert on_disk["ui_host"] == "http://p3:3000"


def test_auth_login_echoes_the_stripped_host(seed_tokens, monkeypatch):
    """The message shows the host that is stored, prefix or not.

    The API version prefix is applied per request, never stored in the
    host, so a host that arrives with the prefix is stored (and echoed)
    without it.
    """
    calls: list[str] = []
    monkeypatch.setattr(auth_mod, "_default_http_post", _fake_post(calls))
    result = runner.invoke(app, [
        "auth", "login",
        "--host", "http://p3:8765/api/v1",
        "--ui-host", "http://p3:3000",
        "--user", "gen",
        "--password", "pw",
    ])
    assert result.exit_code == 0, result.output
    assert "Logged in to http://p3:8765 as gen." in result.output
    on_disk = json.loads(seed_tokens.path.read_text())
    assert on_disk["api_host"] == "http://p3:8765"
    # The request still went to the versioned path.
    assert calls == ["http://p3:8765/api/v1/auth/login"]


def test_auth_login_prompts_for_both_hosts_on_a_fresh_workspace(
    seed_tokens, monkeypatch
):
    """A workspace with neither host configured is asked for both."""
    monkeypatch.setattr(auth_mod, "_default_http_post", _fake_post([]))
    seed_tokens.clear()

    prompts = []

    def fake_prompt(text, *args, **kwargs):
        prompts.append(text)
        if "UI host" in text:
            return "http://p3:3000"
        if "API host" in text:
            return "http://p3:8765"
        return "gen"

    monkeypatch.setattr("my_extensions.genesis.cli.typer.prompt", fake_prompt)
    result = runner.invoke(app, ["auth", "login", "--password", "pw"])
    assert result.exit_code == 0, result.output
    assert any("API host" in p for p in prompts)
    assert any("UI host" in p for p in prompts)
    on_disk = json.loads(seed_tokens.path.read_text())
    assert on_disk["api_host"] == "http://p3:8765"
    assert on_disk["ui_host"] == "http://p3:3000"


def test_auth_login_does_not_reprompt_for_a_configured_ui_host(
    seed_tokens, monkeypatch
):
    """A workspace that already has a ui_host is not asked again."""
    monkeypatch.setattr(auth_mod, "_default_http_post", _fake_post([]))
    prompts = []

    def fake_prompt(text, *args, **kwargs):
        prompts.append(text)
        return "http://should-not-be-used"

    monkeypatch.setattr("my_extensions.genesis.cli.typer.prompt", fake_prompt)
    result = runner.invoke(app, [
        "auth", "login",
        "--api-host", "http://p3:8765",
        "--user", "gen",
        "--password", "pw",
    ])
    assert result.exit_code == 0, result.output
    assert not any("UI host" in p for p in prompts)
    on_disk = json.loads(seed_tokens.path.read_text())
    # The configured UI host survives the login.
    assert on_disk["ui_host"] == "http://test-host:3000"
