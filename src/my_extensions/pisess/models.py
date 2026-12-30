"""Parsing of pi session files (JSONL) into structured messages.

A session file is one JSON object per line. The first line is the
session header (``type: "session"``); every later line is an *entry* in
the session tree, linked by ``id`` / ``parentId``:

- ``message`` — a conversation message (user / assistant / toolResult / system)
- ``model_change``, ``thinking_level_change`` — session settings
- ``context_edit`` — an edit that removes or rewrites an earlier entry
- ``compaction``, ``branch_summary``, ``custom``, ``label``, ``usage`` — other
  entry kinds; they carry no user/assistant text and are skipped when
  rendering.

The active conversation is the chain of entries that ends at the *leaf*
(the entry no other entry points at). Sessions can branch, so there may
be more than one leaf; the one with the latest message timestamp wins.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

#: Roles that carry user/assistant prose.
TEXT_ROLES = ("user", "assistant")


@dataclass
class Block:
    """One content block inside a message."""

    type: str
    text: str = ""
    name: str = ""
    arguments: Any = None
    mime_type: str = ""


@dataclass
class Message:
    """One message in a session."""

    id: str
    role: str
    ts: Optional[datetime] = None
    model: Optional[str] = None
    provider: Optional[str] = None
    blocks: list[Block] = field(default_factory=list)
    tool_name: str = ""
    is_error: bool = False
    stop_reason: Optional[str] = None

    @property
    def text(self) -> str:
        """The message's text blocks joined with newlines."""
        return "\n".join(b.text for b in self.blocks if b.type == "text" and b.text)

    @property
    def thinking(self) -> str:
        """The message's thinking blocks joined with newlines."""
        return "\n".join(b.text for b in self.blocks if b.type == "thinking" and b.text)

    @property
    def tool_calls(self) -> list[Block]:
        return [b for b in self.blocks if b.type == "toolCall"]


@dataclass
class Session:
    """A parsed session: header metadata plus the active message chain."""

    id: str
    cwd: str
    start: Optional[datetime]
    path: Path
    messages: list[Message] = field(default_factory=list)
    total_messages: int = 0
    version: Optional[int] = None


def iso_to_datetime(value: Any) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp into an aware UTC datetime."""
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def epoch_ms_to_datetime(value: Any) -> Optional[datetime]:
    """Parse an epoch-millisecond timestamp into an aware UTC datetime."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value / 1000.0, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def blocks_from_content(content: Any) -> list[Block]:
    """Normalise a message ``content`` value into a list of blocks.

    ``content`` is either a string (system messages) or a list of
    content blocks. Unknown block types are kept with their type so
    nothing is silently dropped.
    """
    if content is None:
        return []
    if isinstance(content, str):
        return [Block(type="text", text=content)]
    if not isinstance(content, list):
        return []

    blocks: list[Block] = []
    for raw in content:
        if isinstance(raw, str):
            blocks.append(Block(type="text", text=raw))
            continue
        if not isinstance(raw, dict):
            continue
        block_type = raw.get("type") or "text"
        if block_type == "text":
            blocks.append(Block(type="text", text=raw.get("text") or ""))
        elif block_type == "thinking":
            blocks.append(Block(type="thinking", text=raw.get("thinking") or ""))
        elif block_type == "toolCall":
            blocks.append(
                Block(
                    type="toolCall",
                    name=raw.get("name") or "",
                    arguments=raw.get("arguments"),
                )
            )
        elif block_type == "image":
            blocks.append(Block(type="image", mime_type=raw.get("mimeType") or ""))
        else:
            blocks.append(Block(type=block_type, text=raw.get("text") or ""))
    return blocks


def read_records(path: Path) -> list[dict]:
    """Read a session file into a list of entry dicts.

    Blank lines and lines that are not valid JSON are skipped: a
    half-written session file should still yield whatever was readable.
    """
    records: list[dict] = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(record, dict):
                    records.append(record)
    except OSError:
        return []
    return records


def read_header(path: Path) -> dict:
    """Return the session header record of a session file.

    The header is the first line. Reading it alone is cheap, which is
    what ``pisess list`` uses to order sessions before it parses the
    (much larger) body of the files it actually shows.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(record, dict) and record.get("type") == "session":
                    return record
                return {}
    except OSError:
        return {}
    return {}


def _message_sort_key(record: dict) -> float:
    message = record.get("message") or {}
    ts = epoch_ms_to_datetime(message.get("timestamp"))
    if ts is not None:
        return ts.timestamp()
    entry_ts = iso_to_datetime(record.get("timestamp"))
    return entry_ts.timestamp() if entry_ts is not None else float("-inf")


def select_leaf(records: list[dict]) -> Optional[dict]:
    """Return the leaf entry of a session tree.

    The leaf is the message whose id no other entry points at. When a
    session has several leaves (the user branched the conversation),
    the one with the latest message timestamp wins. When no message is
    a leaf (a session whose last entry is a ``compaction``, for
    instance) the last message in file order is used.
    """
    messages = [r for r in records if r.get("type") == "message" and r.get("id")]
    if not messages:
        return None
    referenced = {r.get("parentId") for r in records if r.get("parentId")}
    leaves = [m for m in messages if m.get("id") not in referenced]
    if not leaves:
        return messages[-1]
    return max(leaves, key=_message_sort_key)


def build_chain(records: list[dict], leaf_id: str) -> list[dict]:
    """Return the entries from the root down to ``leaf_id``.

    The walk follows ``parentId`` backwards and is guarded against
    cycles and dangling parents.
    """
    by_id = {r["id"]: r for r in records if isinstance(r.get("id"), str)}
    chain: list[dict] = []
    seen: set[str] = set()
    current = by_id.get(leaf_id)
    while current is not None:
        entry_id = current.get("id")
        if not isinstance(entry_id, str) or entry_id in seen:
            break
        seen.add(entry_id)
        chain.append(current)
        parent_id = current.get("parentId")
        current = by_id.get(parent_id) if parent_id else None
    chain.reverse()
    return chain


def apply_context_edits(chain: list[dict]) -> list[dict]:
    """Apply ``context_edit`` entries to a chain.

    A ``context_edit`` rewrites one earlier entry for future model
    context only: ``replacement: null`` omits the target entirely, a
    non-null replacement swaps the target's content. The latest edit on
    the branch wins. The raw file keeps the original entry, so this is
    applied on the way to the rendered conversation.
    """
    edits: dict[str, dict] = {}
    for record in chain:
        if record.get("type") != "context_edit":
            continue
        target_id = record.get("targetId")
        if isinstance(target_id, str):
            edits[target_id] = record
    if not edits:
        return chain

    out: list[dict] = []
    for record in chain:
        if record.get("type") != "message":
            out.append(record)
            continue
        edit = edits.get(record.get("id"))
        if edit is None:
            out.append(record)
            continue
        replacement = edit.get("replacement")
        if replacement is None:
            continue  # omitted from the model's context
        patched = dict(record)
        message = dict(record.get("message") or {})
        message["content"] = replacement
        patched["message"] = message
        out.append(patched)
    return out


def to_message(record: dict) -> Message:
    """Convert a ``message`` entry into a :class:`Message`."""
    raw = record.get("message") or {}
    if not isinstance(raw, dict):
        raw = {}
    role = raw.get("role") or "unknown"
    ts = epoch_ms_to_datetime(raw.get("timestamp")) or iso_to_datetime(record.get("timestamp"))
    return Message(
        id=record.get("id") or "",
        role=role,
        ts=ts,
        model=raw.get("model"),
        provider=raw.get("provider"),
        blocks=blocks_from_content(raw.get("content")),
        tool_name=raw.get("toolName") or "",
        is_error=bool(raw.get("isError")),
        stop_reason=raw.get("stopReason"),
    )


def parse_session(path: Path) -> Optional[Session]:
    """Parse a session file into a :class:`Session`.

    Returns ``None`` when the file holds no session header (it is not a
    pi session file).
    """
    records = read_records(path)
    header = next((r for r in records if r.get("type") == "session"), None)
    if header is None:
        return None

    leaf = select_leaf(records)
    chain = build_chain(records, leaf["id"]) if leaf is not None else []
    chain = apply_context_edits(chain)
    messages = [to_message(r) for r in chain if r.get("type") == "message"]

    total = sum(1 for r in records if r.get("type") == "message")
    return Session(
        id=header.get("id") or path.stem,
        cwd=header.get("cwd") or "",
        start=iso_to_datetime(header.get("timestamp")),
        path=path,
        messages=messages,
        total_messages=total,
        version=header.get("version"),
    )


__all__ = [
    "Block",
    "Message",
    "Session",
    "TEXT_ROLES",
    "apply_context_edits",
    "blocks_from_content",
    "build_chain",
    "epoch_ms_to_datetime",
    "iso_to_datetime",
    "parse_session",
    "read_header",
    "read_records",
    "select_leaf",
    "to_message",
]
