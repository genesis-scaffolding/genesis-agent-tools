"""Tests for parsing pi session files."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from my_extensions.pisess.models import (
    apply_context_edits,
    blocks_from_content,
    epoch_ms_to_datetime,
    iso_to_datetime,
    parse_session,
    read_header,
    read_records,
    select_leaf,
)

FIXTURES = Path(__file__).parent / "fixtures"
BASIC = FIXTURES / "2026-10-23T06-52-43-982Z_s-basic01.jsonl"
MULTI = FIXTURES / "2026-10-24T01-00-00-000Z_s-multi01.jsonl"
EDITED = FIXTURES / "2026-10-24T02-00-00-000Z_s-edit001.jsonl"


def test_read_header_returns_the_session_record():
    header = read_header(BASIC)
    assert header["type"] == "session"
    assert header["id"] == "s-basic01"
    assert header["cwd"] == "/home/gentran/Documents/my-agent-skills"  # recorded cwd of the raw fixture


def test_read_records_skips_blank_and_broken_lines(tmp_path):
    path = tmp_path / "broken.jsonl"
    path.write_text(
        '{"type":"session","id":"s-x","timestamp":"2026-10-23T06:52:43.982Z"}\n'
        "\n"
        "{not json}\n"
        '{"type":"message","id":"m1","parentId":null}\n',
        encoding="utf-8",
    )
    records = read_records(path)
    assert [r["type"] for r in records] == ["session", "message"]


def test_parse_session_reads_header_and_messages():
    session = parse_session(BASIC)
    assert session is not None
    assert session.id == "s-basic01"
    assert session.cwd == "/home/gentran/Documents/my-agent-skills"  # recorded cwd of the raw fixture
    assert session.start == datetime(2026, 10, 23, 6, 52, 43, 982000, tzinfo=timezone.utc)
    # The chain holds every message, system included.
    assert [m.role for m in session.messages] == [
        "system",
        "user",
        "assistant",
        "toolResult",
        "assistant",
        "user",
    ]
    assert session.total_messages == 6


def test_user_content_can_be_a_string_or_a_list():
    session = parse_session(BASIC)
    assert session is not None
    by_id = {m.id: m for m in session.messages}
    # List content.
    assert by_id["m0000002"].text == "Add a pisess CLI subpackage."
    # String content.
    assert by_id["m0000006"].text == "Thanks, now write the tests."
    assert by_id["m0000006"].blocks[0].type == "text"


def test_assistant_blocks_carry_text_thinking_and_tool_calls():
    session = parse_session(BASIC)
    assert session is not None
    by_id = {m.id: m for m in session.messages}
    assistant = by_id["m0000003"]
    assert [b.type for b in assistant.blocks] == ["text", "toolCall"]
    assert assistant.model == "MiniMax-M3.1-Flash"
    assert assistant.tool_calls[0].name == "read"
    assert assistant.tool_calls[0].arguments == {"path": "CLAUDE.md"}

    second = by_id["m0000005"]
    assert second.thinking.startswith("The repo convention")
    assert second.text == "Added the subpackage."


def test_tool_result_carries_its_name_and_status():
    session = parse_session(BASIC)
    assert session is not None
    result = next(m for m in session.messages if m.role == "toolResult")
    assert result.tool_name == "read"
    assert result.is_error is False
    assert result.text == "# Agent Skills and Extensions"


def test_select_leaf_prefers_the_latest_leaf():
    records = read_records(MULTI)
    leaf = select_leaf(records)
    assert leaf is not None
    assert leaf["id"] == "m0000013"


def test_multi_leaf_session_keeps_only_the_active_branch():
    session = parse_session(MULTI)
    assert session is not None
    ids = [m.id for m in session.messages]
    assert ids == ["m0000010", "m0000012", "m0000013"]
    # The abandoned branch is not part of the chain.
    assert "m0000011" not in ids


def test_context_edit_omits_its_target():
    session = parse_session(EDITED)
    assert session is not None
    ids = [m.id for m in session.messages]
    assert ids == ["e0000001", "e0000004"]
    # The raw file still holds the edited message.
    assert session.total_messages == 3


def test_apply_context_edit_leaves_a_chain_without_edits_alone():
    records = read_records(BASIC)
    assert apply_context_edits(records) == records


def test_blocks_from_content_handles_unknown_blocks():
    blocks = blocks_from_content([{"type": "image", "mimeType": "image/png"}])
    assert blocks[0].type == "image"
    assert blocks[0].mime_type == "image/png"
    assert blocks_from_content(None) == []
    assert blocks_from_content("plain")[0].text == "plain"


def test_timestamp_helpers():
    assert iso_to_datetime("2026-10-23T06:52:43.982Z") == datetime(
        2026, 10, 23, 6, 52, 43, 982000, tzinfo=timezone.utc
    )
    assert iso_to_datetime("not a date") is None
    assert epoch_ms_to_datetime(1792738364124) == datetime(
        2026, 10, 23, 6, 52, 44, 124000, tzinfo=timezone.utc
    )
    assert epoch_ms_to_datetime("nope") is None


def test_parse_session_of_a_non_session_file_is_none(tmp_path):
    path = tmp_path / "notasession.jsonl"
    path.write_text('{"type":"message","id":"m1"}\n', encoding="utf-8")
    assert parse_session(path) is None
