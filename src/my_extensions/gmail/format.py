"""MIME body extraction + message rendering for Gmail messages.

Gmail's message payload is a recursive structure:

    {
        mimeType: "multipart/alternative",
        parts: [
            { mimeType: "text/plain", body: { data: "base64url..." } },
            { mimeType: "text/html",  body: { data: "base64url..." } },
        ],
    }

For ``multipart/*`` we walk parts recursively, preferring ``text/plain``.
If only ``text/html`` is present we fall back to that after stripping
tags. For a non-multipart top-level payload with ``body.data`` we decode
that directly.

Headers (``From``, ``To``, ``Subject``, ``Date``) are extracted from
``payload.headers``.

All functions are pure — no I/O — so the recursion and selection rules
are easy to unit test against fixture payloads.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone, tzinfo
from typing import Iterable, Optional, Sequence

from ..utils.dates import format_for_display


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GmailHeader:
    name: str
    value: str


@dataclass
class GmailMessagePart:
    """One node in the Gmail payload tree.

    Either ``body`` is set (leaf) or ``parts`` is set (container). The
    Gmail API lets both be present in theory; ``extract_body`` handles
    either case.
    """

    mime_type: Optional[str] = None
    filename: Optional[str] = None
    headers: list[GmailHeader] = field(default_factory=list)
    body: Optional[dict] = None  # {attachmentId?, size?, data?}
    parts: Optional[list["GmailMessagePart"]] = None
    part_id: Optional[str] = None


@dataclass(frozen=True)
class AttachmentMeta:
    """Metadata for one attachment in a Gmail message payload.

    ``attachment_id`` is the opaque token Gmail uses to fetch the
    actual bytes via ``GET /messages/{id}/attachments/{attachmentId}``.
    It may be ``None`` for inline text attachments (a ``text/plain``
    or ``text/calendar`` part with a filename but no attachmentId);
    those have their bytes inlined as base64 in the ``format=full``
    payload and can be decoded without a second API call.

    ``size`` is in bytes per the Gmail API. Zero means the API did not
    report a size for this part (rare; treat as unknown rather than
    "actually zero bytes").
    """

    filename: str
    mime_type: str
    size: int
    attachment_id: Optional[str]
    part_id: Optional[str]


@dataclass
class GmailMessage:
    """The slice of the Gmail API message shape that we care about."""

    id: str
    thread_id: Optional[str] = None
    label_ids: list[str] = field(default_factory=list)
    snippet: Optional[str] = None
    internal_date: Optional[str] = None  # str(ms epoch) per the Gmail API
    payload: Optional[GmailMessagePart] = None
    size_estimate: Optional[int] = None


@dataclass
class FormattedMessage:
    id: str
    thread_id: Optional[str]
    from_: str
    to: str
    subject: str
    date: str  # Raw RFC 2822 Date header.
    date_display: str  # Local-time rendering used by list/get.
    snippet: str
    body: str
    body_is_html: bool
    label_ids: list[str]


# ---------------------------------------------------------------------------
# Header extraction
# ---------------------------------------------------------------------------


def get_header(headers: Optional[Iterable[GmailHeader]], name: str) -> str:
    """Case-insensitive header lookup. Returns ``""`` if not present."""
    if not headers:
        return ""
    target = name.lower()
    for h in headers:
        if h.name.lower() == target:
            return h.value
    return ""


# ---------------------------------------------------------------------------
# Body extraction — walk the parts tree
# ---------------------------------------------------------------------------


def extract_body(payload: Optional[GmailMessagePart]) -> tuple[str, bool]:
    """Find the preferred text body for a message payload.

    Returns ``(text, is_html)`` where ``is_html`` is True only if the
    returned text came straight out of a ``text/html`` part (no
    stripping applied). When we fall back to HTML and strip it, the
    ``is_html`` flag is False.

    Selection:

    1. ``text/plain`` at the top level → decode and return.
    2. ``text/html`` at the top level → decode and return (HTML).
    3. ``multipart/*`` → recurse. Prefer the first ``text/plain`` part
       encountered depth-first. If none, fall back to the first
       ``text/html`` part (stripped).
    4. Top-level ``body.data`` with no recognised mimeType → decode as
       plain text.

    A part with a non-empty ``filename`` is treated as an attachment,
    not a body candidate — even when its mime type is ``text/plain``
    or ``text/html``. Email forwards of ``.txt`` files and ``.ics``
    calendar invites use this shape, and treating them as the message
    body would silently discard the actual message body while
    surfacing an attachment as if it were the email text. Such parts
    are listed by :func:`list_attachments` and retrieved via the
    ``gmail attach`` command.
    """
    if payload is None:
        return ("", False)

    mt = (payload.mime_type or "").lower()

    # Single-part text — but only when this part isn't an attachment.
    if not payload.filename:
        if mt == "text/plain" and payload.body and payload.body.get("data"):
            return (decode_base64_url(payload.body["data"]), False)
        if mt == "text/html" and payload.body and payload.body.get("data"):
            return (decode_base64_url(payload.body["data"]), True)

    # Multipart (or unknown with parts) — walk parts, prefer plain
    if payload.parts:
        html_fallback: Optional[str] = None
        for part in payload.parts:
            # Skip parts that are attachments — they have a filename
            # and should be retrieved via `gmail attach`, not silently
            # decoded as the message body.
            if part.filename:
                continue

            child_mt = (part.mime_type or "").lower()

            # Nested multipart — recurse.
            if child_mt.startswith("multipart/") and part.parts:
                text, is_html = extract_body(part)
                if text:
                    if not is_html:
                        return (text, False)
                    if html_fallback is None:
                        html_fallback = text
                continue

            if child_mt == "text/plain" and part.body and part.body.get("data"):
                return (decode_base64_url(part.body["data"]), False)
            if child_mt == "text/html" and part.body and part.body.get("data"):
                text = decode_base64_url(part.body["data"])
                if html_fallback is None:
                    html_fallback = text

        if html_fallback is not None:
            return (strip_html(html_fallback), False)

    # Top-level body.data with no recognised mimeType — try as plain.
    # Skip if this part is itself an attachment (filename set).
    if not payload.filename and payload.body and payload.body.get("data"):
        return (decode_base64_url(payload.body["data"]), False)

    return ("", False)


# ---------------------------------------------------------------------------
# Helpers — base64url + html strip
# ---------------------------------------------------------------------------


def decode_base64_url(data: str) -> str:
    """Gmail uses standard base64 but with URL-safe alphabet and no padding.

    Python's ``base64.urlsafe_b64decode`` handles the alphabet but is
    strict about padding — Gmail never includes it, so we add the
    right number of ``=`` chars back.
    """
    return decode_base64_url_to_bytes(data).decode("utf-8", errors="replace")


def decode_base64_url_to_bytes(data: str) -> bytes:
    """Same decoding as :func:`decode_base64_url` but returns raw bytes.

    Used by the ``gmail attach`` command for attachments that are
    inline in the ``format=full`` payload (text attachments with no
    ``attachmentId``) — we don't want UTF-8 decoding for binary
    attachments.
    """
    padded = data + "=" * (-len(data) % 4)
    try:
        return base64.urlsafe_b64decode(padded)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Invalid base64url data: {exc}") from exc


# ---------------------------------------------------------------------------
# Attachment discovery + listing
# ---------------------------------------------------------------------------


def list_attachments(payload: Optional[GmailMessagePart]) -> list[AttachmentMeta]:
    """Walk the payload tree and collect attachment metadata.

    An attachment is any part with a non-empty ``filename``. The
    function recurses into multipart parts and into the top-level
    payload, but stops descending once it hits an attachment — an
    attachment's sub-parts (rare; sometimes used for inline images in
    rich attachments) are not separately listed; the parent is the
    canonical entry.

    The order returned is depth-first, matching the order parts appear
    in the message. That order is what :func:`render_message` and the
    ``gmail attach`` command use to assign ``[0]``, ``[1]`` indices
    in their output.

    Returns an empty list for messages with no attachments.
    """
    out: list[AttachmentMeta] = []
    if payload is None:
        return out

    def _walk(part: GmailMessagePart) -> None:
        if part.filename:
            body = part.body or {}
            size_raw = body.get("size")
            try:
                size = int(size_raw) if size_raw is not None else 0
            except (TypeError, ValueError):
                size = 0
            out.append(
                AttachmentMeta(
                    filename=part.filename,
                    mime_type=part.mime_type or "",
                    size=size,
                    attachment_id=body.get("attachmentId"),
                    part_id=part.part_id,
                )
            )
            return  # don't recurse into an attachment's children
        if part.parts:
            for sub in part.parts:
                _walk(sub)

    _walk(payload)
    return out


def format_attachments_section(
    attachments: Sequence["AttachmentMeta"],
    *,
    msg_id: str,
) -> str:
    """Render the ``Attachments (N):`` block for ``gmail get`` output.

    Each attachment gets two lines: a header (filename, mime type,
    size) and a ready-to-paste ``gmail attach`` invocation. The
    command uses ``--only "<full filename>"`` for an exact match —
    substring matches work too but exact is unambiguous when the user
    copy-pastes it.

    Returns an empty string for ``attachments=[]`` so callers can
    unconditionally append the result.
    """
    if not attachments:
        return ""

    lines = [f"Attachments ({len(attachments)}):"]
    for i, att in enumerate(attachments):
        size_str = _format_size(att.size)
        cmd = f'gmail attach {msg_id} --only "{att.filename}"'
        lines.append(f"  [{i}] {att.filename}  {att.mime_type}  {size_str}")
        lines.append(f"        →  {cmd}")
    return "\n".join(lines)


def _format_size(n: int) -> str:
    """Render a byte count with thousands separators; ``0`` for unknown."""
    if not n:
        return "0 bytes"
    return f"{n:,} bytes"


_SCRIPT_STYLE_RE = re.compile(
    r"<(script|style)\b[^<]*(?:(?!</\1>)<[^<]*)*</\1>", re.IGNORECASE | re.DOTALL,
)
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_BLOCK_END_RE = re.compile(r"</(p|div|tr|li|h[1-6])>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
# Common named entities. Numeric ones get decoded by Python's html.unescape.
_NAMED_ENTITIES = [
    ("&nbsp;", " "),
    ("&amp;", "&"),
    ("&lt;", "<"),
    ("&gt;", ">"),
    ("&quot;", '"'),
    ("&#39;", "'"),
    ("&#x27;", "'"),
]


def strip_html(html: str) -> str:
    """Strip HTML tags and decode common entities.

    NOT a full HTML parser — good enough for a readable plaintext preview
    when only ``text/html`` is available. For long HTML bodies the
    output is approximate.
    """
    s = html
    s = _SCRIPT_STYLE_RE.sub(" ", s)
    s = _BR_RE.sub("\n", s)
    s = _BLOCK_END_RE.sub("\n", s)
    s = _TAG_RE.sub("", s)
    for entity, replacement in _NAMED_ENTITIES:
        s = s.replace(entity, replacement)
    # Collapse runs of horizontal whitespace (preserve newlines)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n[ \t]+", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


# ---------------------------------------------------------------------------
# Full message formatting
# ---------------------------------------------------------------------------


def format_message(
    msg: GmailMessage,
    *,
    tz: tzinfo | None = None,
) -> FormattedMessage:
    """Pull out the headers + body we want to display."""
    headers = msg.payload.headers if msg.payload else None
    body, is_html = extract_body(msg.payload)
    return FormattedMessage(
        id=msg.id,
        thread_id=msg.thread_id,
        from_=get_header(headers, "From"),
        to=get_header(headers, "To"),
        subject=get_header(headers, "Subject") or "(no subject)",
        date=get_header(headers, "Date"),
        date_display=format_date(
            get_header(headers, "Date"), msg.internal_date, tz=tz
        ),
        snippet=msg.snippet or "",
        body=body,
        body_is_html=is_html,
        label_ids=list(msg.label_ids or []),
    )


def format_summary(msg: GmailMessage, *, tz: tzinfo | None = None) -> str:
    """Compact one-line summary suitable for list rendering.

    Includes ``[id=<message_id>]`` at the end so the calling agent can
    extract it reliably for follow-up calls. Brackets rarely appear in
    subject lines, making the tag unambiguous to parse.
    """
    f = format_message(msg, tz=tz)
    marker = "[UNREAD] " if "UNREAD" in f.label_ids else ""
    return f"{marker}{f.date_display}  {f.from_}  —  {f.subject}  [id={f.id}]"


def format_date(
    date_header: str,
    internal_date_ms: Optional[str] = None,
    *,
    tz: tzinfo | None = None,
) -> str:
    """Render a Gmail timestamp in the local timezone with a TZ label.

    Prefers the RFC 2822 ``Date`` header and falls back to ``internalDate``
    (Gmail's ms-epoch string) when the header is missing.  The output is a
    human-readable local time, not the wire timestamp.
    """
    if date_header:
        try:
            parsed = _parse_rfc2822(date_header)
            if parsed is not None:
                return format_for_display(parsed, tz)
        except (ValueError, TypeError):
            pass
    if internal_date_ms:
        try:
            ms = int(internal_date_ms)
            dt = datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
            return format_for_display(dt, tz)
        except (ValueError, TypeError):
            pass
    return "(unknown date)"


def _parse_rfc2822(s: str) -> Optional[datetime]:
    """Parse an RFC 2822 date header using email.utils.parsedate_to_datetime.

    Returns a timezone-aware datetime in UTC.
    """
    from email.utils import parsedate_to_datetime

    try:
        dt = parsedate_to_datetime(s)
    except (TypeError, ValueError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_iso_short(dt: datetime) -> str:
    """Compatibility helper for callers of the former private formatter."""
    return format_for_display(dt)


# ---------------------------------------------------------------------------
# List rendering
# ---------------------------------------------------------------------------


def render_list(
    messages: Sequence[GmailMessage],
    *,
    tz: tzinfo | None = None,
) -> str:
    """Render a numbered list of one-line summaries."""
    if not messages:
        return "(no messages)"
    return "\n".join(
        f"{i + 1}. {format_summary(m, tz=tz)}"
        for i, m in enumerate(messages)
    )


def render_message(msg: GmailMessage, *, tz: tzinfo | None = None) -> str:
    """Render a single full message: header block + separator + body.

    When the message has attachments, an ``Attachments (N):`` section
    is appended after the body. The section lists each attachment's
    filename, mime type, size, and the ``gmail attach`` command to
    retrieve it — so the agent knows attachments exist without a
    second API call, and the retrieval is one copy-paste away.
    """
    f = format_message(msg, tz=tz)
    header_lines = [
        f"From:    {f.from_}",
        f"To:      {f.to}",
        f"Subject: {f.subject}",
        f"Date:    {f.date_display}",
        f"ID:      {f.id}",
        (f"Labels:  {', '.join(f.label_ids)}" if f.label_ids else None),
    ]
    header_block = "\n".join(line for line in header_lines if line is not None)
    sep = "-" * 60
    body = f.body or f.snippet or "(no body)"

    parts = [header_block, sep, body]

    attachments = list_attachments(msg.payload)
    if attachments:
        parts.append("")
        parts.append(format_attachments_section(attachments, msg_id=msg.id))

    return "\n".join(parts)


__all__ = [
    "GmailHeader",
    "GmailMessagePart",
    "GmailMessage",
    "FormattedMessage",
    "AttachmentMeta",
    "get_header",
    "extract_body",
    "decode_base64_url",
    "decode_base64_url_to_bytes",
    "strip_html",
    "list_attachments",
    "format_attachments_section",
    "format_message",
    "format_summary",
    "format_date",
    "render_list",
    "render_message",
]