"""End-to-end CLI smoke tests using :class:`typer.testing.CliRunner`.

The HTTP-touching commands (auth, list, get, mark-read) need a real
fetch stub, so we exercise the wiring through a stubbed GmailClient
*construction* via monkey-patching :func:`my_extensions.gmail.cli.make_client`.

The ``status`` command is fully file-I/O and works against ``tmp_path``
without any network stubbing.

Note on list options: typer treats ``List[str]`` as ``multiple=True``,
so ``--ids`` must be repeated (``--ids a --ids b``), not space-separated
(``--ids a b``). The tests use the repeating form.
"""

from __future__ import annotations

import time
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from my_extensions.gmail.cli import app
from my_extensions.gmail.client import GmailClient, ListResult
from my_extensions.gmail.storage import (
    GmailConfig,
    GmailTokens,
    token_paths,
)


def _stub_list_result(
    body: str,
    *,
    shown: int | None = None,
    total: int | None = None,
    limit: int = 5,
    next_page_token: str | None = None,
    query: str | None = None,
    label_ids=(),
    page_token: str | None = None,
) -> ListResult:
    """Build a :class:`ListResult` with sensible defaults for CLI tests.

    Most CLI-level tests just need ``body`` to be echoed; the rest of
    the fields default to "empty page, no pagination" so the CLI's
    footer logic doesn't crash.
    """
    if shown is None:
        # Infer from the body: one numbered line per message, or 0 if
        # the body is the empty-page sentinel.
        if body == "(no messages)":
            shown = 0
        else:
            shown = body.count("\n") + 1
    return ListResult(
        body=body,
        shown=shown,
        total=total,
        limit=limit,
        next_page_token=next_page_token,
        query=query,
        label_ids=tuple(label_ids),
        page_token=page_token,
    )


runner = CliRunner()


# ---------------------------------------------------------------------------
# status — pure file I/O, no network
# ---------------------------------------------------------------------------


def test_status_no_tokens(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["status"])
    assert result.exit_code == 1
    assert "Not configured" in result.stderr
    assert f"gmail auth --cwd {tmp_path}" in result.stderr


def test_status_with_fresh_tokens(tmp_path, monkeypatch):
    from my_extensions.gmail.storage import save_config, save_tokens
    save_config(GmailConfig(client_id="id", client_secret="sec"), tmp_path)
    save_tokens(
        GmailTokens(access_token="a", refresh_token="r", expiry=10**15),
        tmp_path,
    )
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["status"])
    assert result.exit_code == 0
    assert "fresh" in result.stdout


def test_status_with_expired_tokens(tmp_path, monkeypatch):
    from my_extensions.gmail.storage import save_config, save_tokens
    save_config(GmailConfig(client_id="id", client_secret="sec"), tmp_path)
    # Expired (60s safety margin in is_token_fresh).
    save_tokens(
        GmailTokens(access_token="a", refresh_token="r", expiry=0),
        tmp_path,
    )
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["status"])
    assert result.exit_code == 0
    assert "expired" in result.stdout


def test_status_probe_reports_valid_refresh_token(tmp_path, monkeypatch):
    from my_extensions.gmail.storage import TokenSet, save_config, save_tokens

    save_config(GmailConfig(client_id="id", client_secret="sec"), tmp_path)
    issued_at = int(time.time() * 1000) - 6 * 24 * 60 * 60 * 1000
    save_tokens(
        GmailTokens(
            access_token="a",
            refresh_token="r",
            expiry=0,
            refresh_obtained_at=issued_at,
        ),
        tmp_path,
    )
    monkeypatch.chdir(tmp_path)

    captured = {}

    def fake_refresh_access_token(**kwargs):
        captured.update(kwargs)
        return TokenSet(
            access_token="probed-access",
            refresh_token="",
            expiry=1_800_000_000_000,
        )

    monkeypatch.setattr(
        "my_extensions.gmail.cli.refresh_access_token",
        fake_refresh_access_token,
    )

    result = runner.invoke(app, ["status", "--probe"])
    assert result.exit_code == 0, result.output
    assert "refresh token valid" in result.stdout.lower()
    assert "access token expires" in result.stdout.lower()
    assert "Refresh token issued:" in result.stdout
    assert "7 days" in result.stdout
    assert "Testing publishing status" in result.stdout
    assert captured["refresh_token"] == "r"


def test_status_probe_surfaces_invalid_grant(tmp_path, monkeypatch):
    from my_extensions.gmail.storage import GmailOAuthError, save_config, save_tokens

    save_config(GmailConfig(client_id="id", client_secret="sec"), tmp_path)
    save_tokens(
        GmailTokens(access_token="a", refresh_token="r", expiry=0),
        tmp_path,
    )
    monkeypatch.chdir(tmp_path)

    def fake_refresh_access_token(**kwargs):
        raise GmailOAuthError(
            "Token endpoint error: invalid_grant — Token has been expired or revoked.",
            error_code="invalid_grant",
            error_description="Token has been expired or revoked.",
            http_status=400,
        )

    monkeypatch.setattr(
        "my_extensions.gmail.cli.refresh_access_token",
        fake_refresh_access_token,
    )

    result = runner.invoke(app, ["status", "--probe"])
    assert result.exit_code == 1
    assert "invalid_grant" in result.stderr
    assert f"gmail auth --cwd {tmp_path}" in result.stderr
    assert "7 days" in result.stderr
    assert "Testing" in result.stderr


def test_status_warns_when_refresh_token_is_past_six_days(tmp_path, monkeypatch):
    from my_extensions.gmail.storage import save_config, save_tokens

    save_config(GmailConfig(client_id="id", client_secret="sec"), tmp_path)
    issued_at = int(time.time() * 1000) - 6 * 24 * 60 * 60 * 1000
    save_tokens(
        GmailTokens(
            access_token="a",
            refresh_token="r",
            expiry=10**15,
            refresh_obtained_at=issued_at,
        ),
        tmp_path,
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["status"])
    assert result.exit_code == 0, result.output
    assert "Refresh token issued:" in result.stdout
    assert "7 days" in result.stdout
    assert "Testing publishing status" in result.stdout
    assert "PUBLISH APP" in result.stdout


def test_status_tolerates_out_of_range_refresh_issue_timestamp(tmp_path, monkeypatch):
    """A hand-edited timestamp must degrade to unknown, never a traceback."""
    from my_extensions.gmail.storage import save_config, save_tokens

    save_config(GmailConfig(client_id="id", client_secret="sec"), tmp_path)
    save_tokens(
        GmailTokens(
            access_token="a",
            refresh_token="r",
            expiry=10**15,
            refresh_obtained_at=10**30,
        ),
        tmp_path,
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["status"])
    assert result.exit_code == 0, result.output
    assert "Traceback" not in result.output
    assert "refresh token issued: unknown" in result.stdout.lower()


def test_status_corrupt_tokens(tmp_path, monkeypatch):
    paths = token_paths(tmp_path)
    paths.tokens_path.parent.mkdir(parents=True, exist_ok=True)
    paths.tokens_path.write_text("{not valid json")
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["status"])
    assert result.exit_code == 1
    assert "unreadable" in result.stderr
    assert f"gmail auth --cwd {tmp_path}" in result.stderr


# ---------------------------------------------------------------------------
# mark-read — wires up collect_ids + client
# ---------------------------------------------------------------------------


def _seed(tmp_path: Path) -> None:
    from my_extensions.gmail.storage import save_config, save_tokens
    save_config(GmailConfig(client_id="id", client_secret="sec"), tmp_path)
    save_tokens(
        GmailTokens(access_token="ya29.x", refresh_token="1//r", expiry=10**15),
        tmp_path,
    )


def test_mark_read_no_args_errors(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["mark-read"])
    assert result.exit_code == 1
    assert "must provide" in result.stderr


def test_mark_read_both_id_and_ids_errors(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["mark-read", "--id", "a", "--ids", "b"])
    assert result.exit_code == 1
    assert "not both" in result.stderr


def test_mark_read_no_tokens_errors(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["mark-read", "--id", "0123456789abcdef"])
    assert result.exit_code == 1
    assert "Not configured" in result.stderr or "Run" in result.stderr


def test_mark_read_single_calls_modify(tmp_path, monkeypatch):
    _seed(tmp_path)
    monkeypatch.chdir(tmp_path)

    captured: list[tuple[str, dict]] = []

    def fake_make_client(cwd, *, fetch_impl=None):
        class FakeClient(GmailClient):
            def __init__(self):
                pass  # skip super init

            def mark_read_with_status(self, msg_id):
                captured.append(("mark_read_with_status", {"msg_id": msg_id}))
                return (True, msg_id)

        return FakeClient()

    monkeypatch.setattr("my_extensions.gmail.cli.make_client", fake_make_client)

    result = runner.invoke(app, ["mark-read", "--id", "0123456789abcdef"])
    assert result.exit_code == 0
    assert captured == [("mark_read_with_status", {"msg_id": "0123456789abcdef"})]
    assert "Marked message 0123456789abcdef as read" in result.stdout


def test_mark_read_already_read_message(tmp_path, monkeypatch):
    _seed(tmp_path)
    monkeypatch.chdir(tmp_path)

    def fake_make_client(cwd, *, fetch_impl=None):
        class FakeClient(GmailClient):
            def __init__(self):
                pass

            def mark_read_with_status(self, msg_id):
                # Pre-flight check found no UNREAD label — message already read.
                return (False, msg_id)

        return FakeClient()

    monkeypatch.setattr("my_extensions.gmail.cli.make_client", fake_make_client)

    result = runner.invoke(app, ["mark-read", "--id", "0123456789abcdef"])
    assert result.exit_code == 0
    assert "already read" in result.stdout


def test_mark_read_batch_calls_batch_modify(tmp_path, monkeypatch):
    _seed(tmp_path)
    monkeypatch.chdir(tmp_path)

    captured: list[tuple[str, list]] = []

    def fake_make_client(cwd, *, fetch_impl=None):
        class FakeClient(GmailClient):
            def __init__(self):
                pass

            def batch_mark_read(self, ids):
                captured.append(("batch_mark_read", list(ids)))
                return {"count": len(ids)}

        return FakeClient()

    monkeypatch.setattr("my_extensions.gmail.cli.make_client", fake_make_client)

    result = runner.invoke(app, ["mark-read", "--ids", "0123456789abcdef", "--ids", "fedcba9876543210", "--ids", "abcdef0123456789"])
    assert result.exit_code == 0
    assert captured == [("batch_mark_read", ["0123456789abcdef", "fedcba9876543210", "abcdef0123456789"])]
    assert "Requested marking 3 messages as read" in result.stdout


# ---------------------------------------------------------------------------
# list / get — wiring through list_and_render / get_and_render
# ---------------------------------------------------------------------------


def test_list_command_runs(tmp_path, monkeypatch):
    _seed(tmp_path)
    monkeypatch.chdir(tmp_path)

    monkeypatch.setattr(
        "my_extensions.gmail.cli.list_and_render",
        lambda client, **kwargs: _stub_list_result("rendered-list"),
    )

    result = runner.invoke(app, ["list", "--max-results", "5"])
    assert result.exit_code == 0
    assert "rendered-list" in result.stdout


def test_list_command_handles_refresh_failure_without_traceback(tmp_path, monkeypatch):
    """A refresh failure during the API call must print a clean hint,
    not bubble up as an uncaught :class:`GmailAuthRequiredError`
    traceback.

    Regression: ``list_cmd`` used to only catch
    :class:`GmailAuthRequiredError` around ``make_client()``. A
    refresh failure during ``list_and_render(...)`` would propagate
    out of the second ``try`` (which only caught ``GmailAPIError``
    and ``RuntimeError``) and dump a full traceback to the user.
    """
    from my_extensions.gmail.client import GmailAuthRequiredError

    _seed(tmp_path)
    monkeypatch.chdir(tmp_path)

    def boom(client, **kwargs):
        raise GmailAuthRequiredError(
            "Refresh failed: Token endpoint error: Bad Request. "
            "Run `gmail auth` to re-authorize."
        )

    monkeypatch.setattr("my_extensions.gmail.cli.list_and_render", boom)

    result = runner.invoke(app, ["list"])
    # Clean exit — no traceback.
    assert result.exit_code != 0
    assert "Traceback" not in result.output
    # The hint is preserved verbatim.
    assert "Run `gmail auth` to re-authorize" in result.output
    assert "Bad Request" in result.output


def test_list_command_reports_invalid_grant_with_the_reauth_command(tmp_path, monkeypatch):
    """The list command surfaces the classified grant failure and its
    copy-pasteable re-authorisation command without a traceback.
    """
    from my_extensions.gmail.client import GmailClient
    from my_extensions.gmail.storage import save_config, save_tokens

    save_config(GmailConfig(client_id="id", client_secret="sec"), tmp_path)
    tokens = GmailTokens(access_token="old", refresh_token="dead", expiry=0)
    save_tokens(tokens, tmp_path)
    monkeypatch.chdir(tmp_path)

    def fake_make_client(cwd, **kwargs):
        def fetch(method, url, **request_kwargs):
            request = httpx.Request(method, url)
            return httpx.Response(
                400,
                json={
                    "error": "invalid_grant",
                    "error_description": "Token has been expired or revoked.",
                },
                request=request,
            )

        return GmailClient(
            config=GmailConfig(client_id="id", client_secret="sec"),
            fetch_impl=fetch,
            load_tokens_fn=lambda: tokens,
            save_tokens_fn=lambda token: None,
            cwd=cwd,
        )

    monkeypatch.setattr("my_extensions.gmail.cli.make_client", fake_make_client)

    result = runner.invoke(app, ["list"])
    assert result.exit_code == 1
    assert "Traceback" not in result.output
    assert "invalid_grant" in result.stderr
    assert f"gmail auth --cwd {tmp_path}" in result.stderr
    assert "7 days" in result.stderr
    assert "Testing" in result.stderr


def test_gmail_auth_required_error_is_runtime_error_subclass():
    """Sanity-check the inheritance contract that protects CLI callers
    that wrap API calls in ``except RuntimeError``. Without this,
    forgetting an explicit ``except GmailAuthRequiredError`` would
    produce a traceback instead of a clean error message.
    """
    from my_extensions.gmail.client import GmailAuthRequiredError
    assert issubclass(GmailAuthRequiredError, RuntimeError)


def test_get_command_runs(tmp_path, monkeypatch):
    _seed(tmp_path)
    monkeypatch.chdir(tmp_path)

    monkeypatch.setattr(
        "my_extensions.gmail.cli.get_and_render",
        lambda client, msg_id: f"rendered-msg-{msg_id}",
    )

    result = runner.invoke(app, ["get", "0123456789abcdef"])
    assert result.exit_code == 0
    assert "rendered-msg-0123456789abcdef" in result.stdout


# ---------------------------------------------------------------------------
# auth — calls run_auth_flow; we just verify wiring without hitting the network
# ---------------------------------------------------------------------------


def test_auth_no_credentials_errors(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GMAIL_CLIENT_ID", raising=False)
    monkeypatch.delenv("GMAIL_CLIENT_SECRET", raising=False)

    result = runner.invoke(app, ["auth"])
    assert result.exit_code == 1
    assert "credentials not configured" in result.stderr


def test_auth_happy_path_runs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def fake_run_auth_flow(**kwargs):
        from my_extensions.gmail.oauth import AuthSuccess
        return AuthSuccess(message="Authorized. Tokens saved.", tokens=None)

    monkeypatch.setattr("my_extensions.gmail.cli.run_auth_flow", fake_run_auth_flow)

    result = runner.invoke(app, [
        "auth", "--client-id", "id", "--client-secret", "sec", "--timeout-ms", "100",
    ])
    assert result.exit_code == 0
    assert "Authorized" in result.stdout


# ---------------------------------------------------------------------------
# --help for every command (smoke-test the CLI surface)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cmd", [
    ["auth", "--help"],
    ["list", "--help"],
    ["get", "--help"],
    ["attach", "--help"],
    ["mark-read", "--help"],
    ["status", "--help"],
])
def test_help_for_each_command(cmd):
    result = runner.invoke(app, cmd)
    assert result.exit_code == 0
    assert "Usage:" in result.stdout or "Options:" in result.stdout


# ---------------------------------------------------------------------------
# typer's no-args behaviour: typer exits non-zero with help on stdout.
# ---------------------------------------------------------------------------


def test_no_args_shows_help():
    """No args → typer exits non-zero with help listing all commands."""
    result = runner.invoke(app, [])
    # typer prints help and exits non-zero when no args are given.
    assert result.exit_code != 0
    assert "Usage:" in result.output
    # All five commands must be advertised.
    for name in ("auth", "list", "get", "attach", "mark-read", "status"):
        assert name in result.output

# ---------------------------------------------------------------------------
# Invalid-ID rejection + clean error formatting (the bug from the user's
# report: a typo like ``1a0817a444fa4c9c]`` used to dump the full HTTP
# envelope. Now we catch it before the round trip and translate server-
# side rejections into one clean line.)
# ---------------------------------------------------------------------------


def test_get_rejects_invalid_id_before_api_call(tmp_path, monkeypatch):
    """Typos like trailing ``]`` fail fast with a friendly message."""
    monkeypatch.chdir(tmp_path)
    fetch_called = []

    def fake_make_client(cwd, **kw):
        class C:
            def get_full(self, msg_id):
                fetch_called.append(msg_id)
                return None
        return C()

    monkeypatch.setattr("my_extensions.gmail.cli.make_client", fake_make_client)
    # Need tokens so we get past the auth check and reach ID validation.
    _seed(tmp_path)

    result = runner.invoke(app, ["get", "1a0817a444fa4c9c]"])
    assert result.exit_code == 1
    assert "Invalid message ID" in result.stderr
    # The API must not have been called.
    assert fetch_called == []


def test_get_rejects_id_with_whitespace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _seed(tmp_path)

    result = runner.invoke(app, ["get", "0123456789 abc"])
    assert result.exit_code == 1
    assert "Invalid message ID" in result.stderr


def test_get_accepts_realistic_hex_id(tmp_path, monkeypatch):
    """A 16-char hex ID should pass the client-side check."""
    monkeypatch.chdir(tmp_path)
    _seed(tmp_path)

    monkeypatch.setattr(
        "my_extensions.gmail.cli.get_and_render",
        lambda client, msg_id: f"rendered-{msg_id}",
    )

    result = runner.invoke(app, ["get", "0123456789abcdef"])
    assert result.exit_code == 0
    assert "rendered-0123456789abcdef" in result.stdout


def test_get_translates_api_invalid_id_error(tmp_path, monkeypatch):
    """When the API rejects a *syntactically* valid ID with HTTP 400 +
    "Invalid id value", we surface a clean one-liner instead of the
    full envelope."""
    monkeypatch.chdir(tmp_path)
    _seed(tmp_path)

    def fake_make_client(cwd, **kw):
        from my_extensions.gmail.client import GmailAPIError

        class C:
            def get_full(self, msg_id):
                raise GmailAPIError(
                    status_code=400,
                    path=f"/gmail/v1/users/me/messages/{msg_id}?format=full",
                    api_message="Invalid id value",
                )
        return C()

    monkeypatch.setattr("my_extensions.gmail.cli.make_client", fake_make_client)

    result = runner.invoke(app, ["get", "0123456789abcdef"])
    assert result.exit_code == 1
    assert "Invalid message ID" in result.stderr
    # The HTTP envelope must NOT appear in the user-facing message.
    assert "HTTP 400" not in result.stderr
    assert "errors" not in result.stderr
    assert "domain" not in result.stderr


def test_get_translates_api_404_error(tmp_path, monkeypatch):
    """A 404 should say 'not found', not 'Invalid id'."""
    monkeypatch.chdir(tmp_path)
    _seed(tmp_path)

    def fake_make_client(cwd, **kw):
        from my_extensions.gmail.client import GmailAPIError

        class C:
            def get_full(self, msg_id):
                raise GmailAPIError(
                    status_code=404,
                    path=f"/gmail/v1/users/me/messages/{msg_id}?format=full",
                    api_message="Requested entity was not found.",
                )
        return C()

    monkeypatch.setattr("my_extensions.gmail.cli.make_client", fake_make_client)

    result = runner.invoke(app, ["get", "0123456789abcdef"])
    assert result.exit_code == 1
    assert "not found" in result.stderr.lower()


def test_mark_read_rejects_invalid_id_in_batch(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _seed(tmp_path)

    result = runner.invoke(
        app, ["mark-read", "--ids", "0123456789abcdef", "--ids", "bad!"],
    )
    assert result.exit_code == 1
    assert "Invalid message ID" in result.stderr
    assert "'bad!'" in result.stderr


# ---------------------------------------------------------------------------
# gmail list: default is:unread filter, --all override, pagination footer
# ---------------------------------------------------------------------------


def test_list_default_query_is_is_unread(tmp_path, monkeypatch):
    """Without --query or --all, gmail list should auto-filter to unread."""
    monkeypatch.chdir(tmp_path)
    _seed(tmp_path)

    captured = {}

    def fake_list_and_render(client, **kwargs):
        captured.update(kwargs)
        return _stub_list_result("1. Foo", limit=10, query=kwargs.get("query"))

    monkeypatch.setattr(
        "my_extensions.gmail.cli.list_and_render", fake_list_and_render,
    )

    result = runner.invoke(app, ["list"])
    assert result.exit_code == 0, result.output
    assert captured["query"] == "is:unread"


def test_list_all_disables_default_query(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _seed(tmp_path)

    captured = {}

    def fake_list_and_render(client, **kwargs):
        captured.update(kwargs)
        return _stub_list_result(
            "1. Foo", limit=10, query=kwargs.get("query"), shown=1,
        )

    monkeypatch.setattr(
        "my_extensions.gmail.cli.list_and_render", fake_list_and_render,
    )

    result = runner.invoke(app, ["list", "--all"])
    assert result.exit_code == 0, result.output
    # An empty query string is what disables Gmail's filter; pass
    # ``""`` rather than ``None`` so the API gets an explicit empty ``q=``.
    assert captured["query"] == ""


def test_list_explicit_query_overrides_default(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _seed(tmp_path)

    captured = {}

    def fake_list_and_render(client, **kwargs):
        captured.update(kwargs)
        return _stub_list_result(
            "1. Foo", limit=10, query=kwargs.get("query"), shown=1,
        )

    monkeypatch.setattr(
        "my_extensions.gmail.cli.list_and_render", fake_list_and_render,
    )

    result = runner.invoke(app, ["list", "--query", "from:alice"])
    assert result.exit_code == 0, result.output
    assert captured["query"] == "from:alice"


def test_list_all_and_query_are_mutually_exclusive(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _seed(tmp_path)

    result = runner.invoke(app, ["list", "--all", "--query", "from:alice"])
    assert result.exit_code == 1
    assert "mutually exclusive" in result.stderr


def test_list_renders_pagination_footer_when_more_pages_exist(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _seed(tmp_path)

    monkeypatch.setattr(
        "my_extensions.gmail.cli.list_and_render",
        lambda client, **kw: _stub_list_result(
            "1. From: alice@example.com Subject: hi Date: 2026-01-01 [id=0123456789abcdef]",
            shown=1,
            total=42,
            limit=1,
            next_page_token="PAGE_TOK_ABC",
            query="is:unread",
        ),
    )

    result = runner.invoke(app, ["list", "--max-results", "1"])
    assert result.exit_code == 0, result.output
    out = result.stdout
    # Pagination footer in genesis style. Gmail's resultSizeEstimate
    # is approximate, so the footer renders ``≈M`` (not ``M``) — see
    # pagination_footer(approximate=True). The estimate is a hint, not
    # a goal; agents must not paginate to match it.
    assert "_Showing 1 of ≈42 total" in out
    assert "limit=1" in out
    assert "has more=yes" in out
    assert "query=is:unread" in out
    # The next-page command is self-contained and copy-pasteable.
    assert "_next page:" in out
    assert "gmail list --page-token PAGE_TOK_ABC" in out


def test_list_pagination_footer_omitted_when_no_more_pages(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _seed(tmp_path)

    monkeypatch.setattr(
        "my_extensions.gmail.cli.list_and_render",
        lambda client, **kw: _stub_list_result(
            "1. From: ... [id=0123456789abcdef]",
            shown=1,
            total=1,
            limit=10,
            next_page_token=None,
            query="is:unread",
        ),
    )

    result = runner.invoke(app, ["list"])
    assert result.exit_code == 0, result.output
    out = result.stdout
    assert "_Showing 1 of ≈1 total" in out
    assert "has more=no" in out
    assert "_next page:" not in out


def test_list_pagination_footer_includes_user_query(tmp_path, monkeypatch):
    """When the user passes a custom query, the next-page command must
    echo it back so it remains self-contained."""
    monkeypatch.chdir(tmp_path)
    _seed(tmp_path)

    monkeypatch.setattr(
        "my_extensions.gmail.cli.list_and_render",
        lambda client, **kw: _stub_list_result(
            "1. ...",
            shown=1,
            total=42,
            limit=1,
            next_page_token="PAGE",
            query="from:alice is:starred",
        ),
    )

    result = runner.invoke(app, ["list", "--query", "from:alice is:starred", "--max-results", "1"])
    assert result.exit_code == 0, result.output
    assert 'gmail list --page-token PAGE --query "from:alice is:starred"' in result.stdout


def test_list_pagination_footer_handles_all_flag(tmp_path, monkeypatch):
    """When --all was used, the next-page command should also use --all."""
    monkeypatch.chdir(tmp_path)
    _seed(tmp_path)

    monkeypatch.setattr(
        "my_extensions.gmail.cli.list_and_render",
        lambda client, **kw: _stub_list_result(
            "1. ...",
            shown=1,
            total=42,
            limit=1,
            next_page_token="PAGE",
            query="",
        ),
    )

    result = runner.invoke(app, ["list", "--all", "--max-results", "1"])
    assert result.exit_code == 0, result.output
    assert "gmail list --page-token PAGE --all" in result.stdout


def test_list_pagination_footer_passes_label_ids(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _seed(tmp_path)

    monkeypatch.setattr(
        "my_extensions.gmail.cli.list_and_render",
        lambda client, **kw: _stub_list_result(
            "1. ...",
            shown=1,
            total=42,
            limit=1,
            next_page_token="PAGE",
            query="is:unread",
            label_ids=("INBOX", "STARRED"),
        ),
    )

    result = runner.invoke(app, ["list", "--label-id", "INBOX", "--label-id", "STARRED", "--max-results", "1"])
    assert result.exit_code == 0, result.output
    out = result.stdout
    assert "label=INBOX,STARRED" in out
    assert "--label-id INBOX" in out
    assert "--label-id STARRED" in out


def test_list_forwards_page_token_to_client(tmp_path, monkeypatch):
    """The --page-token CLI flag must round-trip into list_and_render."""
    monkeypatch.chdir(tmp_path)
    _seed(tmp_path)

    captured = {}

    def fake_list_and_render(client, **kw):
        captured.update(kw)
        return _stub_list_result("1. ...", shown=1, total=1, limit=10)

    monkeypatch.setattr(
        "my_extensions.gmail.cli.list_and_render", fake_list_and_render,
    )

    result = runner.invoke(app, ["list", "--page-token", "MY_TOKEN"])
    assert result.exit_code == 0, result.output
    assert captured["page_token"] == "MY_TOKEN"


def test_list_empty_page_still_renders_footer(tmp_path, monkeypatch):
    """An empty page must still render the pagination footer.

    Without the footer, the agent sees ``(no messages)`` and has no way
    to tell whether the tool ran successfully with no matches, errored
    silently, or hit some other edge case. The footer surfaces the
    active filter (``query=is:unread``), the empty counts (``shown=0``,
    ``total=0``), and ``has more=no`` so the agent immediately knows
    the tool worked as intended and there's nothing to paginate to.
    """
    monkeypatch.chdir(tmp_path)
    _seed(tmp_path)

    monkeypatch.setattr(
        "my_extensions.gmail.cli.list_and_render",
        lambda client, **kw: _stub_list_result(
            "(no messages)", shown=0, total=0, limit=10,
        ),
    )

    result = runner.invoke(app, ["list"])
    assert result.exit_code == 0, result.output
    assert "(no messages)" in result.stdout
    # Footer is ALWAYS rendered, even on empty pages.
    assert "_Showing 0 of ≈0 total" in result.stdout
    assert "has more=no" in result.stdout
    # And the active filter must be present so the agent knows which
    # query produced the empty result. We mirror the real production
    # flow: CLI applies DEFAULT_QUERY="is:unread" before constructing
    # the ListResult.
    monkeypatch.setattr(
        "my_extensions.gmail.cli.list_and_render",
        lambda client, **kw: _stub_list_result(
            "(no messages)", shown=0, total=0, limit=10,
            query=kw.get("query"),
        ),
    )
    result2 = runner.invoke(app, ["list"])
    assert "query=is:unread" in result2.stdout
    # No ``_next page:`` line when there's nothing more to fetch.
    assert "_next page:" not in result2.stdout


# ---------------------------------------------------------------------------
# attach — wired through gmail.cli.attach_cmd
# ---------------------------------------------------------------------------


def _attachment_payload(
    msg_id: str,
    *,
    attachments: list[dict],
    body_text: str | None = None,
):
    """Build a GmailMessage fixture with the given attachments.

    ``attachments`` is a list of dicts with keys ``filename``,
    ``mime_type``, ``attachment_id``, ``size``, and (optionally)
    ``inline_data`` for text attachments that have no attachmentId.
    """
    from my_extensions.gmail.format import GmailMessage, GmailMessagePart, GmailHeader
    import base64

    parts: list[GmailMessagePart] = []
    if body_text is not None:
        b64 = base64.urlsafe_b64encode(body_text.encode("utf-8")).rstrip(b"=").decode("ascii")
        parts.append(GmailMessagePart(
            mime_type="text/plain",
            body={"data": b64},
        ))

    for i, a in enumerate(attachments):
        body: dict = {}
        if "attachment_id" in a and a["attachment_id"] is not None:
            body["attachmentId"] = a["attachment_id"]
        if "size" in a:
            body["size"] = a["size"]
        if "inline_data" in a and a["inline_data"] is not None:
            body["data"] = a["inline_data"]
        parts.append(GmailMessagePart(
            mime_type=a["mime_type"],
            filename=a["filename"],
            body=body or None,
            part_id=f"1.{i}",
        ))

    return GmailMessage(
        id=msg_id,
        thread_id="t-1",
        label_ids=["INBOX"],
        snippet="",
        payload=GmailMessagePart(
            mime_type="multipart/mixed",
            headers=[
                GmailHeader(name="From", value="alice@example.com"),
                GmailHeader(name="Subject", value="with attachments"),
            ],
            parts=parts,
        ),
    )


def test_attach_command_downloads_binary_attachments(tmp_path, monkeypatch):
    """Happy path: two PDFs, each fetched via the dedicated endpoint."""
    import base64

    _seed(tmp_path)
    monkeypatch.chdir(tmp_path)

    raw1 = b"%PDF-1.4\nfirst\n"
    raw2 = b"%PDF-1.4\nsecond\n"
    b64_1 = base64.urlsafe_b64encode(raw1).rstrip(b"=").decode("ascii")
    b64_2 = base64.urlsafe_b64encode(raw2).rstrip(b"=").decode("ascii")

    msg = _attachment_payload(
        "msg-1",
        attachments=[
            {"filename": "invoice.pdf", "mime_type": "application/pdf",
             "attachment_id": "att-0", "size": len(raw1)},
            {"filename": "creditor.pdf", "mime_type": "application/pdf",
             "attachment_id": "att-1", "size": len(raw2)},
        ],
        body_text="see attached",
    )

    fetched: list[str] = []

    def fake_make_client(cwd, **kw):
        # Mimic the real GmailClient.get_attachment: decode base64url
        # to raw bytes (no UTF-8 step) so binary attachments land on
        # disk byte-for-byte.
        def decode(b64: str) -> bytes:
            padded = b64 + "=" * (-len(b64) % 4)
            return base64.urlsafe_b64decode(padded)
        class C:
            def get_full(self, msg_id):
                return msg
            def get_attachment(self, msg_id, attachment_id):
                fetched.append(attachment_id)
                return decode(b64_1 if attachment_id == "att-0" else b64_2)
        return C()

    monkeypatch.setattr("my_extensions.gmail.cli.make_client", fake_make_client)

    result = runner.invoke(app, ["attach", "0123456789abcdef"])
    assert result.exit_code == 0, result.output

    # The dedicated endpoint was called for both binary attachments.
    assert fetched == ["att-0", "att-1"]

    # Files landed on disk with the right bytes.
    outdir = tmp_path / ".attachments"
    assert (outdir / "invoice.pdf").read_bytes() == raw1
    assert (outdir / "creditor.pdf").read_bytes() == raw2

    # Manifest mentions both files and the next-step hint.
    assert "invoice.pdf" in result.stdout
    assert "creditor.pdf" in result.stdout
    assert "markitdown convert" in result.stdout


def test_attach_command_no_attachments_exits_cleanly(tmp_path, monkeypatch):
    """A message with no attachments must say so and exit 0 — no
    crash, no empty manifest.
    """
    _seed(tmp_path)
    monkeypatch.chdir(tmp_path)

    msg = _attachment_payload("msg-1", attachments=[], body_text="just a body")

    def fake_make_client(cwd, **kw):
        class C:
            def get_full(self, msg_id):
                return msg
        return C()

    monkeypatch.setattr("my_extensions.gmail.cli.make_client", fake_make_client)

    result = runner.invoke(app, ["attach", "0123456789abcdef"])
    assert result.exit_code == 0, result.output
    assert "No attachments found" in result.stdout
    # No markitdown hint when nothing downloaded.
    assert "markitdown" not in result.stdout
    # And no outdir was created.
    assert not (tmp_path / ".attachments").exists()


def test_attach_command_skips_attachments_over_max_bytes(tmp_path, monkeypatch):
    """Large attachments are skipped (not failed) and named in the
    manifest so the user can retry with a larger cap. Partial success
    is success.
    """
    _seed(tmp_path)
    monkeypatch.chdir(tmp_path)

    msg = _attachment_payload(
        "msg-1",
        attachments=[
            {"filename": "small.pdf", "mime_type": "application/pdf",
             "attachment_id": "att-0", "size": 1_000_000},
            {"filename": "huge.zip", "mime_type": "application/zip",
             "attachment_id": "att-1", "size": 50_000_000},
        ],
        body_text="see attached",
    )

    fetched: list[str] = []

    def fake_make_client(cwd, **kw):
        import base64
        raw = b"%PDF"
        b64 = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
        def decode():
            padded = b64 + "=" * (-len(b64) % 4)
            return base64.urlsafe_b64decode(padded)
        class C:
            def get_full(self, msg_id):
                return msg
            def get_attachment(self, msg_id, attachment_id):
                fetched.append(attachment_id)
                return decode()
        return C()

    monkeypatch.setattr("my_extensions.gmail.cli.make_client", fake_make_client)

    result = runner.invoke(app, ["attach", "0123456789abcdef", "--max-bytes", "10000000"])
    assert result.exit_code == 0, result.output

    # Only the small one was fetched; the large one was refused up-front.
    assert fetched == ["att-0"]

    outdir = tmp_path / ".attachments"
    assert (outdir / "small.pdf").exists()
    assert not (outdir / "huge.zip").exists()

    # The manifest calls out the skipped one with a useful hint.
    assert "huge.zip" in result.stdout
    assert "too large" in result.stdout.lower() or "skipped" in result.stdout.lower()
    # And it suggests a larger cap.
    assert "--max-bytes" in result.stdout


def test_attach_command_only_filter(tmp_path, monkeypatch):
    """``--only`` matches filenames case-insensitively. Multiple values
    OR-match: an attachment matching ANY of them is selected.
    """
    _seed(tmp_path)
    monkeypatch.chdir(tmp_path)

    msg = _attachment_payload(
        "msg-1",
        attachments=[
            {"filename": "invoice-300563.pdf", "mime_type": "application/pdf",
             "attachment_id": "att-0", "size": 1000},
            {"filename": "creditor-invoice.pdf", "mime_type": "application/pdf",
             "attachment_id": "att-1", "size": 2000},
            {"filename": "photo.jpg", "mime_type": "image/jpeg",
             "attachment_id": "att-2", "size": 3000},
        ],
        body_text="attachments",
    )

    fetched: list[str] = []

    def fake_make_client(cwd, **kw):
        import base64
        raw = b"x"
        b64 = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
        def decode():
            padded = b64 + "=" * (-len(b64) % 4)
            return base64.urlsafe_b64decode(padded)
        class C:
            def get_full(self, msg_id):
                return msg
            def get_attachment(self, msg_id, attachment_id):
                fetched.append(attachment_id)
                return decode()
        return C()

    monkeypatch.setattr("my_extensions.gmail.cli.make_client", fake_make_client)

    # Substring match — the photo is excluded.
    result = runner.invoke(app, ["attach", "0123456789abcdef", "--only", "invoice"])
    assert result.exit_code == 0, result.output
    assert set(fetched) == {"att-0", "att-1"}
    assert "photo.jpg" not in result.stdout
    assert "invoice-300563.pdf" in result.stdout


def test_attach_command_only_no_matches_prints_available(tmp_path, monkeypatch):
    """When --only excludes everything, show the user what was actually
    available so they can refine their filter.
    """
    _seed(tmp_path)
    monkeypatch.chdir(tmp_path)

    msg = _attachment_payload(
        "msg-1",
        attachments=[
            {"filename": "doc.pdf", "mime_type": "application/pdf",
             "attachment_id": "att-0", "size": 1000},
        ],
        body_text="x",
    )

    def fake_make_client(cwd, **kw):
        class C:
            def get_full(self, msg_id):
                return msg
        return C()

    monkeypatch.setattr("my_extensions.gmail.cli.make_client", fake_make_client)

    result = runner.invoke(app, ["attach", "0123456789abcdef", "--only", "nonexistent"])
    assert result.exit_code == 0, result.output
    assert "No attachments matched" in result.stdout
    assert "doc.pdf" in result.stdout  # listed as available


def test_attach_command_inline_text_attachment_no_attachment_id(tmp_path, monkeypatch):
    """A text/calendar invite with a filename but no attachmentId is
    decoded from the in-memory payload; no second API call.
    """
    import base64

    _seed(tmp_path)
    monkeypatch.chdir(tmp_path)

    inline_bytes = b"BEGIN:VCALENDAR\n...\nEND:VCALENDAR"
    inline_b64 = base64.urlsafe_b64encode(inline_bytes).rstrip(b"=").decode("ascii")

    msg = _attachment_payload(
        "msg-1",
        attachments=[
            {"filename": "invite.ics", "mime_type": "text/calendar",
             "inline_data": inline_b64, "size": len(inline_bytes)},
        ],
        body_text="see attached invite",
    )

    fetched: list[str] = []  # should remain empty — inline path used

    def fake_make_client(cwd, **kw):
        class C:
            def get_full(self, msg_id):
                return msg
            def get_attachment(self, msg_id, attachment_id):
                fetched.append(attachment_id)
                raise AssertionError("should not be called for inline attachments")
        return C()

    monkeypatch.setattr("my_extensions.gmail.cli.make_client", fake_make_client)

    result = runner.invoke(app, ["attach", "0123456789abcdef"])
    assert result.exit_code == 0, result.output
    assert fetched == []  # inline path, no API call

    # Bytes landed on disk byte-for-byte.
    outdir = tmp_path / ".attachments"
    assert (outdir / "invite.ics").read_bytes() == inline_bytes


def test_attach_command_invalid_id_errors_before_api(tmp_path, monkeypatch):
    """Typos fail fast with a friendly message; no API call is made."""
    _seed(tmp_path)
    monkeypatch.chdir(tmp_path)

    fetched: list = []

    def fake_make_client(cwd, **kw):
        class C:
            def get_full(self, msg_id):
                fetched.append(msg_id)
                return None
        return C()

    monkeypatch.setattr("my_extensions.gmail.cli.make_client", fake_make_client)

    result = runner.invoke(app, ["attach", "1a0817a444fa4c9c]"])
    assert result.exit_code == 1
    assert "Invalid message ID" in result.stderr
    assert fetched == []


def test_attach_command_no_tokens_errors_cleanly(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["attach", "0123456789abcdef"])
    assert result.exit_code == 1
    assert "Not configured" in result.stderr or "Run" in result.stderr


def test_attach_command_collision_suffix(tmp_path, monkeypatch):
    """If the outdir already has a file with the same name, the new
    download gets `` (1)``, `` (2)`` etc. — never silent overwrite.
    """
    import base64

    _seed(tmp_path)
    monkeypatch.chdir(tmp_path)

    # Pre-create a stale file at the target path.
    outdir = tmp_path / ".attachments"
    outdir.mkdir()
    (outdir / "doc.pdf").write_bytes(b"stale content")

    raw = b"%PDF-1.4\nfresh\n"
    b64 = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    msg = _attachment_payload(
        "msg-1",
        attachments=[
            {"filename": "doc.pdf", "mime_type": "application/pdf",
             "attachment_id": "att-0", "size": len(raw)},
        ],
        body_text="x",
    )

    def fake_make_client(cwd, **kw):
        import base64
        def decode():
            padded = b64 + "=" * (-len(b64) % 4)
            return base64.urlsafe_b64decode(padded)
        class C:
            def get_full(self, msg_id):
                return msg
            def get_attachment(self, msg_id, attachment_id):
                return decode()
        return C()

    monkeypatch.setattr("my_extensions.gmail.cli.make_client", fake_make_client)

    result = runner.invoke(app, ["attach", "0123456789abcdef"])
    assert result.exit_code == 0, result.output

    # The stale file was NOT overwritten.
    assert (outdir / "doc.pdf").read_bytes() == b"stale content"
    # The new download landed under ``doc (1).pdf``.
    assert (outdir / "doc (1).pdf").read_bytes() == raw


def test_attach_command_warns_for_dangerous_mime_types(tmp_path, monkeypatch):
    """text/html, application/xhtml+xml, image/svg+xml attachments
    get the ``⚠ do not open in browser`` hint so the agent doesn't
    pipe them through a markdown viewer or browser.
    """
    import base64

    _seed(tmp_path)
    monkeypatch.chdir(tmp_path)

    raw = b"<html><body>x</body></html>"
    b64 = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    msg = _attachment_payload(
        "msg-1",
        attachments=[
            {"filename": "page.html", "mime_type": "text/html",
             "attachment_id": "att-0", "size": len(raw)},
        ],
        body_text="x",
    )

    def fake_make_client(cwd, **kw):
        import base64
        def decode():
            padded = b64 + "=" * (-len(b64) % 4)
            return base64.urlsafe_b64decode(padded)
        class C:
            def get_full(self, msg_id):
                return msg
            def get_attachment(self, msg_id, attachment_id):
                return decode()
        return C()

    monkeypatch.setattr("my_extensions.gmail.cli.make_client", fake_make_client)

    result = runner.invoke(app, ["attach", "0123456789abcdef"])
    assert result.exit_code == 0, result.output
    assert "do not open in browser" in result.stdout


def test_attach_command_custom_outdir(tmp_path, monkeypatch):
    """``--outdir`` overrides the default. The custom dir is created
    if it doesn't exist.
    """
    import base64

    _seed(tmp_path)
    monkeypatch.chdir(tmp_path)

    raw = b"%PDF"
    b64 = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    msg = _attachment_payload(
        "msg-1",
        attachments=[
            {"filename": "a.pdf", "mime_type": "application/pdf",
             "attachment_id": "att-0", "size": len(raw)},
        ],
        body_text="x",
    )

    def fake_make_client(cwd, **kw):
        import base64
        def decode():
            padded = b64 + "=" * (-len(b64) % 4)
            return base64.urlsafe_b64decode(padded)
        class C:
            def get_full(self, msg_id):
                return msg
            def get_attachment(self, msg_id, attachment_id):
                return decode()
        return C()

    monkeypatch.setattr("my_extensions.gmail.cli.make_client", fake_make_client)

    custom = tmp_path / "my-pdfs"
    result = runner.invoke(app, ["attach", "0123456789abcdef", "--outdir", str(custom)])
    assert result.exit_code == 0, result.output
    assert (custom / "a.pdf").read_bytes() == raw
    # The default location was NOT created.
    assert not (tmp_path / ".attachments").exists()


# ---------------------------------------------------------------------------
# --help for every command (smoke-test the CLI surface)
# ---------------------------------------------------------------------------
