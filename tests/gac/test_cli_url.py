"""Tests for the ``gac url`` / ``gac config`` commands.

The deep link is the configured ``ui_host`` **verbatim** plus the UI's
path convention plus the query — there is no port arithmetic anywhere.
These tests pin that, the two-host config surface (``config show``,
``config set-ui-host``), and the legacy ``host`` → ``api_host``
migration (no forced re-login).
"""

from __future__ import annotations

import json
import time

import httpx
from typer.testing import CliRunner

from my_extensions.gac import auth as auth_mod
from my_extensions.gac.cli import app


runner = CliRunner()


def _write_tokens(path, **overrides):
    """Write a token file with the given fields (defaults: seeded hosts)."""
    payload = {
        "access_token": "fake-access-token",
        "refresh_token": "fake-refresh-token",
        "token_type": "bearer",
        "expires_at": time.time() + 3600,
        "api_host": "http://test-host:8765",
        "ui_host": "http://test-host:3000",
    }
    payload.update(overrides)
    path.write_text(json.dumps(payload))
    return payload


def _post_to(fake_gac):
    """Build an ``http_post`` callable backed by the fake GAC server."""

    def post(url, *, data=None, json=None, headers=None):
        request = httpx.Request("POST", url, data=data, json=json, headers=headers)
        resp = fake_gac.handle(request)
        resp.request = request
        return resp

    return post


# ---------------------------------------------------------------------------
# url — the link is the configured ui_host, verbatim
# ---------------------------------------------------------------------------


def test_url_uses_the_configured_ui_host_verbatim(seed_tokens):
    result = runner.invoke(app, ["url", "memory", "abc"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "http://test-host:3000/memory?uid=j-abc"


def test_url_does_not_contain_the_api_host(seed_tokens):
    """The API host plays no part in a UI link."""
    result = runner.invoke(app, ["url", "memory", "abc"])
    assert result.exit_code == 0, result.output
    assert "8765" not in result.output
    assert "test-host:3000" in result.output


def test_url_with_a_domain_style_ui_host(seed_tokens):
    """The forward-migration case: a domain, and no port invented."""
    _write_tokens(seed_tokens.path, ui_host="https://agent.example.com")
    result = runner.invoke(app, ["url", "handover", "71ce"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == (
        "https://agent.example.com/memory?uid=j-71ce"
    )
    assert ":8765" not in result.output


def test_url_with_a_trailing_slash_ui_host(seed_tokens):
    """No double slash in the link."""
    _write_tokens(seed_tokens.path, ui_host="http://test-host:3000/")
    result = runner.invoke(app, ["url", "memory", "abc"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "http://test-host:3000/memory?uid=j-abc"
    assert "//memory" not in result.output


def test_url_without_an_id_is_the_page(seed_tokens):
    result = runner.invoke(app, ["url", "memory"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "http://test-host:3000/memory"


def test_url_host_flag_overrides_the_configured_value(seed_tokens):
    result = runner.invoke(
        app, ["url", "memory", "abc", "--ui-host", "http://other:3000"]
    )
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "http://other:3000/memory?uid=j-abc"


def test_url_json_shape(seed_tokens):
    result = runner.invoke(app, ["url", "memory", "abc", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload == {
        "kind": "memory",
        "id": "j-abc",
        "url": "http://test-host:3000/memory?uid=j-abc",
        "ui_host": "http://test-host:3000",
        "note": None,
    }


def test_url_json_reports_the_shared_page_note(seed_tokens):
    result = runner.invoke(app, ["url", "handover", "71ce", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["url"] == "http://test-host:3000/memory?uid=j-71ce"
    assert payload["note"] is not None
    assert "Memory page" in payload["note"]


def test_url_unknown_kind_exits_1_and_lists_the_kinds(seed_tokens):
    result = runner.invoke(app, ["url", "nope"])
    assert result.exit_code == 1
    assert "Unknown kind" in result.output
    assert "memory" in result.output
    assert "persona" in result.output


def test_url_without_a_ui_host_is_actionable(seed_tokens):
    _write_tokens(seed_tokens.path, ui_host=None)
    result = runner.invoke(app, ["url", "memory", "abc"])
    assert result.exit_code == 1
    assert "No UI host configured" in result.output
    assert "gac config set-ui-host" in result.output


def test_url_makes_no_network_call(seed_tokens, monkeypatch):
    """``url`` is a pure function of the config — it never talks to the API."""

    def boom(*args, **kwargs):
        raise AssertionError("url must not resolve an API client")

    monkeypatch.setattr("my_extensions.gac.cli._resolve_client", boom)
    result = runner.invoke(app, ["url", "memory", "abc"])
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
    result = runner.invoke(app, ["config", "set-ui-host", "http://p3:3001"])
    assert result.exit_code == 0, result.output
    on_disk = json.loads(seed_tokens.path.read_text())
    assert on_disk["ui_host"] == "http://p3:3001"
    # The API host is untouched.
    assert on_disk["api_host"] == "http://test-host:8765"


def test_config_set_ui_host_strips_the_trailing_slash(seed_tokens):
    result = runner.invoke(app, ["config", "set-ui-host", "http://p3:3001/"])
    assert result.exit_code == 0, result.output
    on_disk = json.loads(seed_tokens.path.read_text())
    assert on_disk["ui_host"] == "http://p3:3001"


def test_config_set_ui_host_rejects_a_bare_host_port(seed_tokens):
    result = runner.invoke(app, ["config", "set-ui-host", "p3:3001"])
    assert result.exit_code == 1
    assert "Invalid UI host" in result.output


def test_config_set_ui_host_without_tokens_is_not_authenticated(seed_tokens):
    seed_tokens.clear()
    result = runner.invoke(app, ["config", "set-ui-host", "http://p3:3001"])
    assert result.exit_code == 1
    assert "Not authenticated" in result.output


# ---------------------------------------------------------------------------
# Legacy migration: ``host`` → ``api_host``, no forced re-login
# ---------------------------------------------------------------------------


def test_a_legacy_token_file_still_works(seed_tokens):
    """The legacy ``host`` key is carried over verbatim."""
    seed_tokens.path.write_text(json.dumps({
        "access_token": "fake-access-token",
        "refresh_token": "fake-refresh-token",
        "token_type": "bearer",
        "expires_at": time.time() + 3600,
        "host": "http://p3:8766",
    }))
    result = runner.invoke(app, ["auth", "status"])
    assert result.exit_code == 0, result.output
    assert "API host: http://p3:8766" in result.output


def test_the_legacy_api_host_still_resolves(seed_tokens):
    """Existing commands are unaffected: the API host resolves as before."""
    from my_extensions.gac._cli_helpers import _resolve_api_host

    seed_tokens.path.write_text(json.dumps({
        "access_token": "fake-access-token",
        "refresh_token": "fake-refresh-token",
        "token_type": "bearer",
        "expires_at": time.time() + 3600,
        "host": "http://p3:8766",
    }))
    assert _resolve_api_host(
        cwd=None, flag_host=None, prompt=False
    ) == "http://p3:8766"


def test_a_legacy_token_file_has_no_ui_host(seed_tokens):
    """``ui_host`` is not derived from the API host — it is configured."""
    seed_tokens.path.write_text(json.dumps({
        "access_token": "fake-access-token",
        "refresh_token": "fake-refresh-token",
        "token_type": "bearer",
        "expires_at": time.time() + 3600,
        "host": "http://p3:8766",
    }))
    result = runner.invoke(app, ["url", "memory", "abc"])
    assert result.exit_code == 1
    assert "No UI host configured" in result.output
    assert "gac config set-ui-host" in result.output


def test_the_next_write_drops_the_legacy_host_key(seed_tokens):
    """The file heals itself on the next write."""
    seed_tokens.path.write_text(json.dumps({
        "access_token": "fake-access-token",
        "refresh_token": "fake-refresh-token",
        "token_type": "bearer",
        "expires_at": time.time() + 3600,
        "host": "http://p3:8766",
    }))
    result = runner.invoke(app, ["config", "set-ui-host", "http://p3:3001"])
    assert result.exit_code == 0, result.output
    on_disk = json.loads(seed_tokens.path.read_text())
    assert on_disk["api_host"] == "http://p3:8766"
    assert on_disk["ui_host"] == "http://p3:3001"
    assert "host" not in on_disk


# ---------------------------------------------------------------------------
# auth login — the two-host flow
# ---------------------------------------------------------------------------


def test_auth_login_persists_both_hosts(seed_tokens, fake_gac, monkeypatch):
    monkeypatch.setattr(auth_mod, "_default_http_post", _post_to(fake_gac))
    result = runner.invoke(app, [
        "auth", "login",
        "--api-host", "http://p3:8766",
        "--ui-host", "http://p3:3001",
        "--user", "gen",
        "--password", "hunter2",
    ])
    assert result.exit_code == 0, result.output
    on_disk = json.loads(seed_tokens.path.read_text())
    assert on_disk["api_host"] == "http://p3:8766"
    assert on_disk["ui_host"] == "http://p3:3001"
    assert "host" not in on_disk
