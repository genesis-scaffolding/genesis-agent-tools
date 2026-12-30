"""Rendering of pi session data for the terminal and for JSON.

All times are shown in the machine's local timezone. The timezone is
resolved once per call and passed down, so a transcript never mixes
timezones.
"""

from __future__ import annotations

import json
from datetime import datetime, tzinfo
from typing import Any, Optional

from my_extensions.utils.dates import resolve_local_timezone

from .models import Message, Session

#: Width of the excerpt shown around a search hit.
FIND_EXCERPT_WIDTH = 200

#: Truncation limits used by the ``--full`` rendering.
TOOL_ARGS_LIMIT = 200
TOOL_RESULT_LIMIT = 500

#: Width of the first-user-message preview in ``pisess list``.
LIST_PREVIEW_WIDTH = 80

ELLIPSIS = "…"


def local(dt: Optional[datetime], tz: Optional[tzinfo] = None) -> Optional[datetime]:
    """Convert an aware datetime to local time."""
    if dt is None:
        return None
    zone = tz or resolve_local_timezone()
    return dt.astimezone(zone)


def format_local(dt: Optional[datetime], tz: Optional[tzinfo] = None) -> str:
    """Format a datetime as local ``YYYY-MM-DD HH:MM``."""
    value = local(dt, tz)
    if value is None:
        return "unknown"
    return value.strftime("%Y-%m-%d %H:%M")


def format_local_iso(dt: Optional[datetime], tz: Optional[tzinfo] = None) -> Optional[str]:
    """Format a datetime as a local ISO-8601 timestamp."""
    value = local(dt, tz)
    if value is None:
        return None
    return value.isoformat(timespec="seconds")


def truncate(text: str, limit: int) -> str:
    """Shorten ``text`` to ``limit`` characters, marking the cut."""
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + ELLIPSIS


def one_line(text: str) -> str:
    """Collapse whitespace so a preview stays on one line."""
    return " ".join(text.split())


def _model_suffix(message: Message) -> str:
    if not message.model:
        return ""
    return f" ({message.model})"


def render_transcript(
    session: Session,
    messages: list[Message],
    tz: Optional[tzinfo] = None,
    *,
    full: bool = False,
) -> str:
    """Render a session transcript.

    The short form keeps only the conversation: user text and assistant
    text. The full form adds assistant thinking, tool calls and tool
    results.
    """
    zone = tz or resolve_local_timezone()
    header = (
        f"=== session {session.id} "
        f"({format_local(session.start, zone)}, cwd {session.cwd}) ==="
    )
    lines: list[str] = [header, ""]

    for message in messages:
        stamp = f"[{format_local(message.ts, zone)}]"
        if message.role == "user":
            text = message.text.strip()
            if not text:
                continue
            lines.append(f"{stamp} USER")
            lines.append(text)
            lines.append("")
        elif message.role == "assistant":
            body = _render_assistant(message, full=full)
            if not body:
                continue
            lines.append(f"{stamp} ASSISTANT{_model_suffix(message)}")
            lines.extend(body)
            lines.append("")
        elif message.role == "toolResult" and full:
            text = truncate(one_line(message.text), TOOL_RESULT_LIMIT)
            status = "error" if message.is_error else "ok"
            lines.append(f"{stamp} [toolResult {message.tool_name} {status}] {text}")
            lines.append("")

    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines) + "\n"


def _render_assistant(message: Message, *, full: bool) -> list[str]:
    body: list[str] = []
    if full:
        for block in message.blocks:
            if block.type == "text" and block.text.strip():
                body.append(block.text.rstrip())
            elif block.type == "thinking" and block.text.strip():
                body.append(f"[thinking] {one_line(block.text)}")
            elif block.type == "toolCall":
                body.append(f"[tool] {_tool_call(block.name, block.arguments)}")
    else:
        text = message.text.strip()
        if text:
            body.append(text)
    return body


def _tool_call(name: str, arguments: Any) -> str:
    try:
        rendered = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        rendered = str(arguments)
    return f"{name}({truncate(rendered, TOOL_ARGS_LIMIT)})"


def render_list_row(summary: Any, tz: Optional[tzinfo] = None) -> str:
    """Render one row of ``pisess list``."""
    zone = tz or resolve_local_timezone()
    session_id = summary.id or "?"
    start = format_local(summary.start, zone)
    count = summary.messages
    preview = truncate(one_line(summary.first_user_text), LIST_PREVIEW_WIDTH)
    return f"{session_id:<38} {start}  {count:>5} msgs  {preview}"


def excerpt(text: str, start: int, end: int, width: int = FIND_EXCERPT_WIDTH) -> str:
    """Return the text around a match, with ellipses marking the cut."""
    if len(text) <= width:
        return text
    margin = max(0, (width - (end - start)) // 2)
    left = max(0, start - margin)
    right = min(len(text), left + width)
    left = max(0, right - width)
    piece = text[left:right]
    prefix = ELLIPSIS if left > 0 else ""
    suffix = ELLIPSIS if right < len(text) else ""
    return f"{prefix}{piece}{suffix}"


def render_find_session(
    session: Session,
    hits: list[dict],
    tz: Optional[tzinfo] = None,
    *,
    truncated: int = 0,
) -> str:
    """Render the search hits of one session."""
    zone = tz or resolve_local_timezone()
    lines = [
        f"=== session {session.id} "
        f"({format_local(session.start, zone)}, cwd {session.cwd}) ==="
    ]
    for hit in hits:
        stamp = format_local(hit.get("ts"), zone)
        lines.append(f"[{stamp}] {hit.get('role')}: {hit.get('excerpt')}")
    if truncated:
        lines.append(f"{ELLIPSIS} {truncated} more hit(s) in this session not shown.")
    return "\n".join(lines)


def render_no_matches() -> str:
    """The empty-state line of ``pisess find``."""
    return "No matches."


__all__ = [
    "ELLIPSIS",
    "FIND_EXCERPT_WIDTH",
    "LIST_PREVIEW_WIDTH",
    "TOOL_ARGS_LIMIT",
    "TOOL_RESULT_LIMIT",
    "excerpt",
    "format_local",
    "format_local_iso",
    "local",
    "one_line",
    "render_find_session",
    "render_list_row",
    "render_no_matches",
    "render_transcript",
    "truncate",
]
