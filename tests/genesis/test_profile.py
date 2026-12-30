"""Tests for ``genesis profile ...`` CLI subcommand.

Two layers:

1. :class:`GenesisClient` profile methods against an ``httpx``
   :class:`~httpx.MockTransport` (covers request shape + response
   parsing + 404 handling).
2. The typer CLI itself via :class:`typer.testing.CliRunner`,
   building a real :class:`GenesisClient` that points at the mock
   transport. Covers the ``genesis profile ...`` surface end-to-end
   without hitting the network.

The autouse ``seed_tokens`` fixture in ``tests/genesis/conftest.py``
gives every test a synthetic but valid auth state so the CLI's host
+ token plumbing runs without prompting.
"""

from __future__ import annotations

import json

import httpx
import pytest
from typer.testing import CliRunner

from my_extensions.genesis._cli_helpers import _resolve_client as _real_resolve_client
from my_extensions.genesis.api.client import GenesisAPIError, GenesisClient
from my_extensions.genesis.models import (
    ProfileContentOut,
    ProfileEditIn,
    ProfileListOut,
    ProfileRestoreIn,
    ProfileRestoreOut,
    ProfileRow,
    ProfileWriteIn,
    ProfileWriteOut,
)
from my_extensions.genesis.profile import cli as profile_mod


runner = CliRunner()


# ---------------------------------------------------------------------------
# Mock transport helper — wraps httpx.MockTransport in a pytest fixture
# ---------------------------------------------------------------------------


class _RecordingMockTransport(httpx.MockTransport):
    """``httpx.MockTransport`` that also records every request it sees.

    Tests assert on the sent request (method, URL, body, headers) via
    ``transport.calls``. To swap the response handler per-test, assign
    a new callable to ``transport.handler`` — the original httpx
    contract — and the recording wrapper will still capture every
    incoming request first.
    """

    def __init__(self) -> None:
        def default(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, json={"detail": "unhandled"})

        super().__init__(default)
        self.calls: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """Record every request before delegating to the swap-in handler."""
        self.calls.append(request)
        return self.handler(request)


@pytest.fixture
def mock_transport() -> _RecordingMockTransport:
    return _RecordingMockTransport()


@pytest.fixture
def mock_client(monkeypatch, mock_transport):
    """Return a ``GenesisClient`` wired to ``mock_transport``.

    The shared ``httpx.Client`` closes at fixture teardown. Tests can
    inspect ``client._transport.calls`` to see every request the
    client made, and register handlers via ``mock_transport.add_callback``
    or by replacing ``mock_transport._handle`` for the duration of the test.
    """
    client = _real_resolve_client(cwd=None, host=None)
    shared = httpx.Client(
        transport=mock_transport, timeout=30.0, base_url="http://test-host:8765",
    )
    # Force the client to use OUR shared httpx.Client for every request.
    monkeypatch.setattr(client, "_client", lambda: shared)
    # ``close`` becomes a no-op (pytest fixture handles teardown).
    monkeypatch.setattr(client, "close", lambda: None)

    # Stash for tests that want to introspect the transport.
    client._transport = mock_transport
    yield client
    shared.close()


# ---------------------------------------------------------------------------
# GenesisClient methods — request shape + parsing + 404 handling
# ---------------------------------------------------------------------------


def test_list_profiles_parses_response(mock_client, mock_transport):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "rows": [
                    {
                        "target": "profile",
                        "path": "/srv/profile.md",
                        "exists": True,
                        "bytes": 42,
                    },
                    {
                        "target": "life_story",
                        "path": "/srv/life-story.md",
                        "exists": False,
                        "bytes": 0,
                    },
                ],
                "profile_root": "/srv",
            },
        )

    mock_transport.handler = handler
    out = mock_client.list_profiles()
    assert isinstance(out, ProfileListOut)
    assert out.profile_root == "/srv"
    assert len(out.rows) == 2
    assert out.rows[0] == ProfileRow(
        target="profile", path="/srv/profile.md", exists=True, bytes=42
    )
    assert out.rows[1].exists is False


def test_read_profile_parses_response(mock_client, mock_transport):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "target": "profile",
                "path": "/srv/profile.md",
                "content": "# Profile\n\nHello.",
            },
        )

    mock_transport.handler = handler
    out = mock_client.read_profile("profile")
    assert isinstance(out, ProfileContentOut)
    assert out.target == "profile"
    assert out.content.startswith("# Profile")


def test_read_profile_returns_none_on_404(mock_client, mock_transport):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "missing"})

    mock_transport.handler = handler
    assert mock_client.read_profile("life_story") is None


def test_write_profile_sends_put_body(mock_client, mock_transport):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "target": "profile",
                "path": "/srv/profile.md",
                "bytes_written": 12,
                "replacements": 0,
                "snapshot": "2026-09-21T000000000Z.md",
            },
        )

    mock_transport.handler = handler
    out = mock_client.write_profile(
        "profile",
        ProfileWriteIn(content="# Profile\n", note="seed"),
    )
    assert isinstance(out, ProfileWriteOut)
    assert out.bytes_written == 12
    assert out.snapshot.endswith(".md")
    sent = mock_transport.calls[0]
    assert sent.method == "PUT"
    body = json.loads(sent.content)
    assert body == {"content": "# Profile\n", "note": "seed"}


def test_edit_profile_sends_patch_body(mock_client, mock_transport):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "target": "profile",
                "path": "/srv/profile.md",
                "bytes_written": 12,
                "replacements": 1,
                "snapshot": "2026-09-21T000000000Z.md",
            },
        )

    mock_transport.handler = handler
    out = mock_client.edit_profile(
        "profile",
        ProfileEditIn(
            old_text="foo", new_text="bar",
            global_replace=False, note=None,
        ),
    )
    assert out.replacements == 1
    sent = mock_transport.calls[0]
    assert sent.method == "PATCH"
    body = json.loads(sent.content)
    assert body["old_text"] == "foo"
    assert body["new_text"] == "bar"
    assert body["global_replace"] is False


def test_profile_history_forwards_limit(mock_client, mock_transport):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"target": "profile", "rows": [], "total": 0},
        )

    mock_transport.handler = handler
    mock_client.profile_history("profile", limit=5)
    sent = mock_transport.calls[0]
    assert "limit=5" in str(sent.url)


def test_restore_profile_sends_version(mock_client, mock_transport):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "target": "profile",
                "applied_filename": "2026-09-20T000000000Z.md",
                "applied_size": 42,
                "pre_restore_snapshot": "2026-09-21T000000000Z.md",
            },
        )

    mock_transport.handler = handler
    out = mock_client.restore_profile(
        "profile", ProfileRestoreIn(version="2026-09-20T000000000Z"),
    )
    assert isinstance(out, ProfileRestoreOut)
    assert out.applied_filename.endswith(".md")
    sent = mock_transport.calls[0]
    body = json.loads(sent.content)
    assert body == {"version": "2026-09-20T000000000Z"}


# ---------------------------------------------------------------------------
# CLI surface — ``genesis profile ...`` end-to-end against the mock
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_client_for_cli(monkeypatch, mock_client, mock_transport):
    """Wire the CLI's ``_resolve_client`` to return the mock client."""
    client = mock_client

    def fake_resolve(cwd, host):
        return client

    monkeypatch.setattr(profile_mod, "_resolve_client", fake_resolve)
    return client, mock_transport


def test_cli_list_human(mock_client_for_cli):
    _client, mock_transport = mock_client_for_cli
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "rows": [
                    {
                        "target": "profile",
                        "path": "/srv/profile.md",
                        "exists": True,
                        "bytes": 42,
                    },
                    {
                        "target": "life_story",
                        "path": "/srv/life-story.md",
                        "exists": False,
                        "bytes": 0,
                    },
                ],
                "profile_root": "/srv",
            },
        )

    mock_transport.handler = handler
    r = runner.invoke(profile_mod.app, ["list"])
    assert r.exit_code == 0, r.output
    assert "profile" in r.output
    assert "life_story" in r.output
    assert "[exists]" in r.output
    assert "[missing]" in r.output


def test_cli_list_json(mock_client_for_cli):
    _client, mock_transport = mock_client_for_cli
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "rows": [
                    {
                        "target": "profile",
                        "path": "/srv/profile.md",
                        "exists": True,
                        "bytes": 42,
                    },
                ],
                "profile_root": "/srv",
            },
        )

    mock_transport.handler = handler
    r = runner.invoke(profile_mod.app, ["list", "--json"])
    assert r.exit_code == 0, r.output
    data = json.loads(r.output)
    assert data["profile_root"] == "/srv"
    assert data["rows"][0]["target"] == "profile"


def test_cli_read_existing(mock_client_for_cli):
    _client, mock_transport = mock_client_for_cli
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "target": "profile",
                "path": "/srv/profile.md",
                "content": "# Profile\n\nHello.",
            },
        )

    mock_transport.handler = handler
    r = runner.invoke(profile_mod.app, ["read", "profile"])
    assert r.exit_code == 0, r.output
    assert "# Profile" in r.output


def test_cli_read_missing_returns_friendly_error(mock_client_for_cli):
    _client, mock_transport = mock_client_for_cli
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "missing"})

    mock_transport.handler = handler
    r = runner.invoke(profile_mod.app, ["read", "life_story"])
    assert r.exit_code != 0
    assert "No life_story" in r.output


def test_cli_read_rejects_unknown_target(mock_client_for_cli):
    r = runner.invoke(profile_mod.app, ["read", "persona"])
    assert r.exit_code != 0
    assert "Invalid target" in r.output


def test_cli_write_uses_content_flag(mock_client_for_cli):
    _client, mock_transport = mock_client_for_cli
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "target": "profile",
                "path": "/srv/profile.md",
                "bytes_written": 8,
                "replacements": 0,
                "snapshot": "2026-09-21T000000000Z.md",
            },
        )

    mock_transport.handler = handler
    r = runner.invoke(profile_mod.app, [
        "write", "profile", "--content", "hello!!!",
    ])
    assert r.exit_code == 0, r.output
    assert "Wrote 8 bytes" in r.output


def test_cli_write_requires_content_or_file(mock_client_for_cli):
    r = runner.invoke(profile_mod.app, ["write", "profile"])
    assert r.exit_code != 0
    assert "--content" in r.output


def test_cli_write_reads_content_file_dash_from_stdin(mock_client_for_cli):
    """`--content-file -` should read from stdin so callers can pipe
    file contents through the CLI without them touching the agent's
    context window.
    """
    _client, mock_transport = mock_client_for_cli
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "target": "profile",
                "path": "/srv/profile.md",
                "bytes_written": 12,
                "replacements": 0,
                "snapshot": "2026-09-21T000000000Z.md",
            },
        )

    mock_transport.handler = handler
    r = runner.invoke(
        profile_mod.app,
        ["write", "profile", "--content-file", "-"],
        input="piped from stdin",
    )
    assert r.exit_code == 0, r.output
    # Verify the body sent to the server is the stdin content.
    sent = mock_transport.calls[0]
    body = json.loads(sent.content)
    assert body["content"] == "piped from stdin"


def test_cli_edit_basic(mock_client_for_cli):
    _client, mock_transport = mock_client_for_cli
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "target": "profile",
                "path": "/srv/profile.md",
                "bytes_written": 9,
                "replacements": 1,
                "snapshot": "2026-09-21T000000000Z.md",
            },
        )

    mock_transport.handler = handler
    r = runner.invoke(
        profile_mod.app,
        ["edit", "profile", "--old", "foo", "--new", "bar"],
    )
    assert r.exit_code == 0, r.output
    assert "replaced 1 occurrence" in r.output


def test_cli_edit_rejects_empty_old(mock_client_for_cli):
    r = runner.invoke(
        profile_mod.app,
        ["edit", "profile", "--old", "", "--new", "x"],
    )
    assert r.exit_code != 0
    assert "empty" in r.output.lower()


def test_cli_history_with_limit(mock_client_for_cli):
    _client, mock_transport = mock_client_for_cli
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "target": "profile",
                "rows": [
                    {
                        "ts": "2026-09-21T000000000Z",
                        "filename": "2026-09-21T000000000Z.md",
                        "sha": "deadbeefcafe",
                        "size": 12,
                        "command": "write",
                        "note": None,
                    },
                ],
                "total": 1,
            },
        )

    mock_transport.handler = handler
    r = runner.invoke(
        profile_mod.app, ["history", "profile", "--limit", "5"],
    )
    assert r.exit_code == 0, r.output
    assert "Versions of profile" in r.output
    sent = mock_transport.calls[0]
    assert "limit=5" in str(sent.url)


def test_cli_restore(mock_client_for_cli):
    _client, mock_transport = mock_client_for_cli
    def handler(request: httpx.Request) -> httpx.Response:
        # echo back whatever version the client asked for
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "target": "profile",
                "applied_filename": body["version"] + ".md",
                "applied_size": 42,
                "pre_restore_snapshot": "2026-09-21T000000000Z.md",
            },
        )

    mock_transport.handler = handler
    r = runner.invoke(
        profile_mod.app,
        ["restore", "profile", "--version", "2026-09-20T000000000Z"],
    )
    assert r.exit_code == 0, r.output
    assert "Restored profile" in r.output
    assert "2026-09-20T000000000Z.md" in r.output


# ---------------------------------------------------------------------------
# file-backed --note
# ---------------------------------------------------------------------------


def _write_response():
    return {
        "target": "profile",
        "path": "/srv/profile.md",
        "bytes_written": 8,
        "replacements": 0,
        "snapshot": "2026-09-21T000000000Z.md",
    }


def test_cli_write_accepts_a_note_file(mock_client_for_cli, tmp_path):
    """``--note-file`` reaches the same code path as ``--note``."""
    _client, mock_transport = mock_client_for_cli
    mock_transport.handler = lambda request: httpx.Response(200, json=_write_response())
    src = tmp_path / "note.md"
    src.write_text("audit note from a file", encoding="utf-8")
    r = runner.invoke(
        profile_mod.app,
        ["write", "profile", "--content", "x", "--note-file", str(src)],
    )
    assert r.exit_code == 0, r.output
    body = json.loads(mock_transport.calls[0].content)
    assert body["note"] == "audit note from a file"


def test_cli_write_rejects_both_note_sources(mock_client_for_cli, tmp_path):
    _client, mock_transport = mock_client_for_cli
    src = tmp_path / "note.md"
    src.write_text("from a file", encoding="utf-8")
    r = runner.invoke(
        profile_mod.app,
        [
            "write", "profile", "--content", "x",
            "--note", "inline", "--note-file", str(src),
        ],
    )
    assert r.exit_code == 1
    assert "Exactly one of --note or --note-file" in r.output
    assert mock_transport.calls == []


def test_cli_edit_accepts_a_note_file(mock_client_for_cli, tmp_path):
    _client, mock_transport = mock_client_for_cli
    mock_transport.handler = lambda request: httpx.Response(200, json=_write_response())
    src = tmp_path / "note.md"
    src.write_text("audit note from a file", encoding="utf-8")
    r = runner.invoke(
        profile_mod.app,
        [
            "edit", "profile", "--old", "foo", "--new", "bar",
            "--note-file", str(src),
        ],
    )
    assert r.exit_code == 0, r.output
    body = json.loads(mock_transport.calls[0].content)
    assert body["note"] == "audit note from a file"


def test_cli_edit_rejects_both_note_sources(mock_client_for_cli, tmp_path):
    _client, mock_transport = mock_client_for_cli
    src = tmp_path / "note.md"
    src.write_text("from a file", encoding="utf-8")
    r = runner.invoke(
        profile_mod.app,
        [
            "edit", "profile", "--old", "foo", "--new", "bar",
            "--note", "inline", "--note-file", str(src),
        ],
    )
    assert r.exit_code == 1
    assert "Exactly one of --note or --note-file" in r.output
    assert mock_transport.calls == []


def test_cli_restore_accepts_a_note_file(mock_client_for_cli, tmp_path):
    """``restore`` takes a note too; the file form resolves like the
    inline form (the wire body carries the version only)."""
    _client, mock_transport = mock_client_for_cli
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "target": "profile",
                "applied_filename": body["version"] + ".md",
                "applied_size": 42,
                "pre_restore_snapshot": "2026-09-21T000000000Z.md",
            },
        )

    mock_transport.handler = handler
    src = tmp_path / "note.md"
    src.write_text("audit note from a file", encoding="utf-8")
    r = runner.invoke(
        profile_mod.app,
        [
            "restore", "profile", "--version", "2026-09-20T000000000Z",
            "--note-file", str(src),
        ],
    )
    assert r.exit_code == 0, r.output
    assert "Restored profile" in r.output


def test_cli_restore_rejects_both_note_sources(mock_client_for_cli, tmp_path):
    _client, mock_transport = mock_client_for_cli
    src = tmp_path / "note.md"
    src.write_text("from a file", encoding="utf-8")
    r = runner.invoke(
        profile_mod.app,
        [
            "restore", "profile", "--version", "2026-09-20T000000000Z",
            "--note", "inline", "--note-file", str(src),
        ],
    )
    assert r.exit_code == 1
    assert "Exactly one of --note or --note-file" in r.output
    assert mock_transport.calls == []
