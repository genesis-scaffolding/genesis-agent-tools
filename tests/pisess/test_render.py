"""Tests for the transcript and search rendering."""

from __future__ import annotations

from pathlib import Path

from my_extensions.pisess.models import parse_session
from my_extensions.pisess.render import (
    excerpt,
    render_find_session,
    render_list_row,
    render_transcript,
    truncate,
)
from my_extensions.pisess.search import find_hits, parse_roles

FIXTURES = Path(__file__).parent / "fixtures"
BASIC = FIXTURES / "2026-10-23T06-52-43-982Z_s-basic01.jsonl"
MULTI = FIXTURES / "2026-10-24T01-00-00-000Z_s-multi01.jsonl"


def _session(name=BASIC):
    session = parse_session(name)
    assert session is not None
    return session


def test_short_transcript_keeps_only_the_conversation():
    session = _session()
    body = render_transcript(session, session.messages)
    assert body.startswith("=== session s-basic01 (")
    assert f"cwd {session.cwd}" in body  # recorded cwd of the raw fixture
    assert "USER" in body
    assert "ASSISTANT (MiniMax-M3.1-Flash)" in body
    assert "Add a pisess CLI subpackage." in body
    # System messages, thinking, tool calls and tool results are out.
    assert "You are an expert coding assistant." not in body
    assert "[thinking]" not in body
    assert "[tool]" not in body
    assert "[toolResult" not in body


def test_full_transcript_adds_thinking_tool_calls_and_results():
    session = _session()
    body = render_transcript(session, session.messages, full=True)
    assert "[thinking] The repo convention says METADATA plus cli_app." in body
    assert '[tool] read({"path": "CLAUDE.md"})' in body
    assert "[toolResult read ok] # Agent Skills and Extensions" in body


def test_transcript_uses_local_time():
    session = _session()
    body = render_transcript(session, session.messages)
    # The fixture is 2026-10-23T06:52 UTC; the local wall clock differs
    # from it, but the rendered stamp must never be the UTC one.
    assert "2026-10-23 06:52" not in body


def test_render_list_row():
    session = _session()
    from my_extensions.pisess.store import SessionSummary

    summary = SessionSummary(
        id=session.id,
        cwd=session.cwd,
        start=session.start,
        path=session.path,
        messages=len(session.messages),
        first_user_text="Add a pisess CLI subpackage.",
    )
    row = render_list_row(summary)
    assert "s-basic01" in row
    assert "msgs" in row
    assert "Add a pisess CLI subpackage." in row


def test_truncate_marks_the_cut():
    assert truncate("hello", 20) == "hello"
    assert truncate("x" * 100, 10).endswith("…")
    assert len(truncate("x" * 100, 10)) == 10


def test_excerpt_keeps_the_match_centre():
    text = "a" * 400 + "needle" + "b" * 400
    index = text.lower().find("needle")
    piece = excerpt(text, index, index + 6)
    assert "needle" in piece
    assert piece.startswith("…")
    assert piece.endswith("…")
    assert len(piece) <= 202


def test_excerpt_of_a_short_text_is_the_text():
    assert excerpt("needle", 0, 6) == "needle"


def test_find_hits_covers_user_and_assistant_text():
    session = _session()
    hits = find_hits(session.messages, "subpackage")
    assert hits
    assert {h["role"] for h in hits} == {"user", "assistant"}
    assert "subpackage" in hits[0]["excerpt"].lower()


def test_find_hits_skip_thinking_and_tool_payloads():
    session = _session()
    # The thinking block and the tool arguments are not searched.
    assert find_hits(session.messages, "METADATA plus") == []
    assert find_hits(session.messages, "CLAUDE.md") == []


def test_find_hits_respect_the_role_filter():
    session = _session()
    user_hits = find_hits(session.messages, "pisess", ["user"])
    assert user_hits
    assert all(h["role"] == "user" for h in user_hits)


def test_find_hits_are_case_insensitive():
    session = _session()
    assert find_hits(session.messages, "PISESS")
    assert find_hits(session.messages, "pisess")


def test_parse_roles():
    assert parse_roles(None) == ["user", "assistant"]
    assert parse_roles("user") == ["user"]
    assert parse_roles("user,assistant") == ["user", "assistant"]
    assert parse_roles(" Assistant , user ") == ["assistant", "user"]
    try:
        parse_roles("system")
    except ValueError as exc:
        assert "system" in str(exc)
    else:  # pragma: no cover - the call must raise
        raise AssertionError("unknown role must raise")


def test_render_find_session_reports_truncated_hits():
    session = _session(MULTI)
    hits = find_hits(session.messages, "branch")
    body = render_find_session(session, hits[:1], truncated=2)
    assert "=== session s-multi01 (" in body
    assert "[2026-" in body
    assert "2 more hit(s) in this session not shown." in body
