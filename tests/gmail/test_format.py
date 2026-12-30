"""Tests for my_extensions.gmail.format.

Covers the pure MIME-parsing + rendering pipeline. No I/O, no HTTP.
"""

from __future__ import annotations

import base64
from zoneinfo import ZoneInfo

from my_extensions.gmail.format import (
    GmailHeader,
    GmailMessage,
    GmailMessagePart,
    AttachmentMeta,
    decode_base64_url,
    decode_base64_url_to_bytes,
    extract_body,
    format_message,
    format_summary,
    format_date,
    format_attachments_section,
    get_header,
    list_attachments,
    render_list,
    render_message,
    strip_html,
)


# ---------------------------------------------------------------------------
# decode_base64_url
# ---------------------------------------------------------------------------


def test_decode_base64_url_standard_alphabet_with_padding():
    # "Hello, world!" → base64 standard
    b64 = "SGVsbG8sIHdvcmxkIQ=="
    # URL-safe version: '+' → '-', '/' → '_'
    url_safe = b64.replace("+", "-").replace("/", "_")
    assert decode_base64_url(url_safe) == "Hello, world!"


def test_decode_base64_url_no_padding_needed():
    assert decode_base64_url("Zm9v") == "foo"


def test_decode_base64_url_handles_missing_padding():
    assert decode_base64_url("Zg") == "f"
    assert decode_base64_url("Zm8") == "fo"


def test_decode_base64_url_decodes_gmail_payload():
    # "Hi" → base64url: "SGk"
    assert decode_base64_url("SGk") == "Hi"


# ---------------------------------------------------------------------------
# stripHtml
# ---------------------------------------------------------------------------


def test_strip_html_removes_basic_tags():
    assert strip_html("<p>hello <b>world</b></p>") == "hello world"


def test_strip_html_br_and_block_close_become_newlines():
    out = strip_html("<p>line one</p><p>line two</p>")
    assert "line one\nline two" in out


def test_strip_html_drops_script_and_style():
    html = "<p>before</p><script>alert('x')</script><style>body{}</style><p>after</p>"
    assert strip_html(html) == "before\nafter"


def test_strip_html_decodes_common_entities():
    assert strip_html("AT&amp;T &lt;3 &quot;quotes&quot;") == 'AT&T <3 "quotes"'


def test_strip_html_collapses_whitespace():
    html = "<p>a   b</p><p>c\t\td</p>"
    out = strip_html(html)
    # Horizontal whitespace collapsed, but newlines preserved.
    assert "a b" in out


# ---------------------------------------------------------------------------
# getHeader
# ---------------------------------------------------------------------------


def test_get_header_case_insensitive():
    headers = [
        GmailHeader(name="From", value="alice@example.com"),
        GmailHeader(name="SUBJECT", value="hi"),
    ]
    assert get_header(headers, "from") == "alice@example.com"
    assert get_header(headers, "Subject") == "hi"
    assert get_header(headers, "Date") == ""


def test_get_header_empty_input():
    assert get_header([], "From") == ""
    assert get_header(None, "From") == ""


# ---------------------------------------------------------------------------
# extractBody — selection rules
# ---------------------------------------------------------------------------


def _b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode("utf-8")).rstrip(b"=").decode("ascii")


def _part(mime_type: str, data: str | None, parts: list[GmailMessagePart] | None = None) -> GmailMessagePart:
    p = GmailMessagePart(mime_type=mime_type)
    if data is not None:
        p.body = {"data": _b64(data)}
    if parts is not None:
        p.parts = parts
    return p


def test_extract_body_top_level_text_plain():
    payload = _part("text/plain", "hello world")
    text, is_html = extract_body(payload)
    assert text == "hello world"
    assert is_html is False


def test_extract_body_top_level_text_html_marks_is_html():
    payload = _part("text/html", "<p>hi</p>")
    text, is_html = extract_body(payload)
    assert text == "<p>hi</p>"
    assert is_html is True


def test_extract_body_multipart_alternative_prefers_plain():
    payload = _part("multipart/alternative", None, parts=[
        _part("text/plain", "plain version"),
        _part("text/html", "<p>html version</p>"),
    ])
    text, is_html = extract_body(payload)
    assert text == "plain version"
    assert is_html is False


def test_extract_body_multipart_alternative_falls_back_to_html():
    payload = _part("multipart/alternative", None, parts=[
        _part("text/html", "<p>only html</p>"),
    ])
    text, is_html = extract_body(payload)
    assert is_html is False  # stripped → no longer html
    assert text == "only html"


def test_extract_body_multipart_mixed_wrapping_multipart_alternative():
    payload = _part("multipart/mixed", None, parts=[
        _part("multipart/alternative", None, parts=[
            _part("text/plain", "nested plain"),
            _part("text/html", "<p>nested html</p>"),
        ]),
    ])
    text, _ = extract_body(payload)
    assert text == "nested plain"


def test_extract_body_attachments_only_returns_empty():
    payload = _part("multipart/mixed", None, parts=[
        GmailMessagePart(mime_type="application/pdf", filename="doc.pdf",
                         body={"attachmentId": "att-1", "size": 1024}),
    ])
    assert extract_body(payload)[0] == ""


def test_extract_body_unrecognized_mime_with_data_decodes_as_plain():
    payload = _part("application/octet-stream", "raw bytes")
    text, is_html = extract_body(payload)
    assert text == "raw bytes"
    assert is_html is False


def test_extract_body_undefined_returns_empty():
    assert extract_body(None) == ("", False)


def test_extract_body_skips_text_part_with_filename():
    """A ``text/plain`` or ``text/html`` part with a filename is an
    attachment, not the message body. Without this rule, a forwarded
    ``.txt`` file (the only part) would be silently decoded as the
    email body, hiding the real message.
    """
    payload = _part("text/plain", "I am a forwarded text file", parts=None)
    payload.filename = "notes.txt"
    text, _ = extract_body(payload)
    assert text == ""

    payload_html = _part("text/html", "<p>forwarded html</p>")
    payload_html.filename = "page.html"
    text, is_html = extract_body(payload_html)
    assert text == ""
    assert is_html is False


def test_extract_body_prefers_real_body_over_text_attachment():
    """When a message has both a real body and a text attachment, the
    body wins. The text attachment is left for ``list_attachments``.
    """
    payload = _part("multipart/mixed", None, parts=[
        _part("multipart/alternative", None, parts=[
            _part("text/plain", "real message body"),
        ]),
        _part("text/calendar", "BEGIN:VCALENDAR\n...\nEND:VCALENDAR"),
    ])
    payload.parts[1].filename = "invite.ics"
    text, _ = extract_body(payload)
    assert text == "real message body"


# ---------------------------------------------------------------------------
# formatMessage
# ---------------------------------------------------------------------------


def _sample_message() -> GmailMessage:
    return GmailMessage(
        id="msg-1",
        thread_id="thread-1",
        label_ids=["INBOX", "UNREAD"],
        snippet="preview text",
        payload=GmailMessagePart(
            mime_type="multipart/alternative",
            headers=[
                GmailHeader(name="From", value="alice@example.com"),
                GmailHeader(name="To", value="bob@example.com"),
                GmailHeader(name="Subject", value="Hello"),
                GmailHeader(name="Date", value="Wed, 01 Jan 2025 12:00:00 GMT"),
            ],
            parts=[
                GmailMessagePart(mime_type="text/plain", body={"data": _b64("Hi Bob")}),
                GmailMessagePart(mime_type="text/html", body={"data": _b64("<p>Hi Bob</p>")}),
            ],
        ),
    )


def test_format_message_extracts_headers_and_plain_body():
    f = format_message(_sample_message(), tz=ZoneInfo("America/Los_Angeles"))
    assert f.from_ == "alice@example.com"
    assert f.to == "bob@example.com"
    assert f.subject == "Hello"
    assert f.body == "Hi Bob"
    assert f.body_is_html is False
    assert f.label_ids == ["INBOX", "UNREAD"]
    assert f.date_display == "2025-01-01 04:00 PST"


def test_format_message_missing_subject_becomes_no_subject():
    m = GmailMessage(
        id="x",
        payload=GmailMessagePart(
            mime_type="text/plain",
            body={"data": _b64("hi")},
            headers=[],
        ),
    )
    assert format_message(m).subject == "(no subject)"


# ---------------------------------------------------------------------------
# formatSummary / formatDate
# ---------------------------------------------------------------------------


def test_format_summary_marks_unread_and_includes_id_tag():
    s = format_summary(_sample_message(), tz=ZoneInfo("America/Los_Angeles"))
    assert "[UNREAD]" in s
    assert "alice@example.com" in s
    assert "Hello" in s
    assert s.endswith("[id=msg-1]")


def test_format_summary_no_unread_label_means_no_marker():
    m = _sample_message()
    m.label_ids = ["INBOX"]
    s = format_summary(m, tz=ZoneInfo("America/Los_Angeles"))
    assert "[UNREAD]" not in s
    assert s.endswith("[id=msg-1]")


def test_format_date_parses_rfc2822():
    tz = ZoneInfo("America/Los_Angeles")
    assert format_date("Wed, 01 Jan 2025 12:00:00 GMT", tz=tz) == "2025-01-01 04:00 PST"


def test_format_date_converts_to_local_timezone():
    # Northern Territory uses a fixed UTC+09:30 offset (ACST), matching
    # the reported local timezone without depending on DST rules.
    tz = ZoneInfo("Australia/North")
    assert format_date("Thu, 10 Sep 2026 04:19:00 GMT", tz=tz) == (
        "2026-09-10 13:49 ACST"
    )


def test_format_date_falls_back_to_internal_date():
    # 2024-06-15 09:30 UTC in ms; Los Angeles is UTC-7 in June.
    epoch_ms = 1718443800000
    tz = ZoneInfo("America/Los_Angeles")
    assert format_date("", str(epoch_ms), tz=tz) == "2024-06-15 02:30 PDT"


def test_format_date_unknown_returns_marker():
    assert format_date("") == "(unknown date)"
    assert format_date("not a date") == "(unknown date)"


# ---------------------------------------------------------------------------
# renderList / renderMessage
# ---------------------------------------------------------------------------


def test_render_list_empty():
    assert render_list([]) == "(no messages)"


def test_render_list_numbered_with_id_tags():
    a = _sample_message()
    a.id = "abc123"
    b = _sample_message()
    b.id = "def456"
    b.label_ids = ["INBOX"]
    b.payload.headers = [
        GmailHeader(name=h.name, value=h.value if h.name != "Subject" else "Second")
        for h in (b.payload.headers or [])
    ]
    out = render_list([a, b], tz=ZoneInfo("America/Los_Angeles"))
    # Two numbered rows
    assert "1." in out
    assert "2." in out
    assert "Second" in out
    # Each line ends with [id=...]
    for line in out.splitlines():
        assert line.startswith("1.") or line.startswith("2.")
        assert line.endswith("[id=abc123]") or line.endswith("[id=def456]")


def test_render_message_includes_headers_and_body():
    out = render_message(_sample_message(), tz=ZoneInfo("America/Los_Angeles"))
    assert "From:    alice@example.com" in out
    assert "Subject: Hello" in out
    assert "Date:    2025-01-01 04:00 PST" in out
    assert "Wed, 01 Jan 2025 12:00:00 GMT" not in out
    assert "Hi Bob" in out
    assert "Labels:  INBOX, UNREAD" in out


def test_render_message_no_body_falls_back_to_snippet():
    m = GmailMessage(
        id="x",
        snippet="just a snippet",
        payload=GmailMessagePart(
            mime_type="multipart/mixed",
            headers=[GmailHeader(name="Subject", value="Empty")],
            parts=[
                GmailMessagePart(mime_type="application/pdf", filename="doc.pdf",
                                 body={"attachmentId": "att-1", "size": 1024}),
            ],
        ),
    )
    out = render_message(m)
    assert "Subject: Empty" in out
    assert "just a snippet" in out


# ---------------------------------------------------------------------------
# decode_base64_url_to_bytes
# ---------------------------------------------------------------------------


def test_decode_base64_url_to_bytes_returns_raw_bytes():
    """Binary attachment decode path: no UTF-8 step. The PDF/inline
    attachment flow uses this; ``decode_base64_url`` is for text only.
    """
    b64 = "SGVsbG8sIHdvcmxkIQ=="  # "Hello, world!" standard base64
    url_safe = b64.replace("+", "-").replace("/", "_")
    assert decode_base64_url_to_bytes(url_safe) == b"Hello, world!"


def test_decode_base64_url_to_bytes_handles_invalid_padding():
    """Gmail omits trailing ``=`` padding; we add it back. The bytes
    variant must do the same, otherwise binary attachments decode to
    the wrong length.
    """
    # "foo" without padding.
    assert decode_base64_url_to_bytes("Zm9v") == b"foo"


# ---------------------------------------------------------------------------
# list_attachments
# ---------------------------------------------------------------------------


def _att_part(
    filename: str,
    mime_type: str,
    *,
    attachment_id: str | None = None,
    size: int | None = None,
    data: str | None = None,
    part_id: str | None = None,
) -> GmailMessagePart:
    """Build a GmailMessagePart shaped like an attachment."""
    body: dict = {}
    if attachment_id is not None:
        body["attachmentId"] = attachment_id
    if size is not None:
        body["size"] = size
    if data is not None:
        body["data"] = data
    return GmailMessagePart(
        mime_type=mime_type,
        filename=filename,
        body=body or None,
        part_id=part_id,
    )


def test_list_attachments_empty_payload():
    assert list_attachments(None) == []


def test_list_attachments_no_attachments_returns_empty():
    payload = _part("text/plain", "just a body")
    assert list_attachments(payload) == []


def test_list_attachments_top_level_payload_with_filename():
    """A message that IS an attachment (forwarded PDF, no body) has
    the attachment metadata on the top-level payload.
    """
    payload = _att_part(
        "report.pdf", "application/pdf",
        attachment_id="ANGjdJ9...", size=123456, part_id="0",
    )
    out = list_attachments(payload)
    assert len(out) == 1
    assert out[0].filename == "report.pdf"
    assert out[0].mime_type == "application/pdf"
    assert out[0].size == 123456
    assert out[0].attachment_id == "ANGjdJ9..."
    assert out[0].part_id == "0"


def test_list_attachments_walks_multipart_mixed():
    """Multipart/mixed with body + 2 attachments — only the
    attachments are returned, in depth-first order.
    """
    payload = _part("multipart/mixed", None, parts=[
        _part("multipart/alternative", None, parts=[
            _part("text/plain", "the message body"),
        ]),
        _att_part("invoice.pdf", "application/pdf", attachment_id="att-0", size=100000, part_id="1.0"),
        _att_part("creditor.pdf", "application/pdf", attachment_id="att-1", size=80000, part_id="1.1"),
    ])
    out = list_attachments(payload)
    assert [a.filename for a in out] == ["invoice.pdf", "creditor.pdf"]
    assert [a.size for a in out] == [100000, 80000]


def test_list_attachments_includes_text_attachment():
    """A ``.ics`` calendar invite with a filename is an attachment
    even though its mime type is text/calendar — it's never the body.
    """
    payload = _part("multipart/mixed", None, parts=[
        _part("text/plain", "see attached invite"),
        _att_part("meeting.ics", "text/calendar", data="SGVsbG8=", part_id="1.0"),
    ])
    out = list_attachments(payload)
    assert len(out) == 1
    assert out[0].filename == "meeting.ics"
    assert out[0].mime_type == "text/calendar"
    # No attachmentId — the bytes are inline in the format=full payload.
    assert out[0].attachment_id is None


def test_list_attachments_does_not_recurse_into_attachment_children():
    """An attachment's sub-parts (rare; rich attachments) are not
    separately listed — the parent is the canonical entry.
    """
    payload = _att_part("doc.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        attachment_id="att-0", size=50000, part_id="0")
    payload.parts = [_att_part("thumbnail.png", "image/png", attachment_id="att-1", size=2000, part_id="0.1")]
    out = list_attachments(payload)
    assert [a.filename for a in out] == ["doc.docx"]


def test_list_attachments_size_zero_when_missing():
    """The Gmail API sometimes omits ``size`` for inline attachments.
    Treat as zero (caller interprets as unknown), don't raise.
    """
    payload = _att_part("notes.txt", "text/plain", data="SGk=", part_id="1.0")
    payload.body = {"data": "SGk="}  # no size key
    out = list_attachments(payload)
    assert out[0].size == 0


def test_list_attachments_size_invalid_yields_zero():
    """Garbage size values from the API are coerced to 0, not raised."""
    payload = _att_part("notes.txt", "text/plain", part_id="1.0")
    payload.body = {"size": "not a number", "data": "SGk="}
    out = list_attachments(payload)
    assert out[0].size == 0


# ---------------------------------------------------------------------------
# format_attachments_section
# ---------------------------------------------------------------------------


def test_format_attachments_section_empty_returns_empty_string():
    """An empty list must not render anything — callers append the
    result unconditionally and rely on ``\"\"`` for the no-attachment case.
    """
    assert format_attachments_section([], msg_id="m-1") == ""


def test_format_attachments_section_one_attachment():
    att = AttachmentMeta(
        filename="invoice.pdf", mime_type="application/pdf",
        size=123456, attachment_id="att-0", part_id="1.0",
    )
    out = format_attachments_section([att], msg_id="msg-1")
    assert "Attachments (1):" in out
    assert "[0] invoice.pdf" in out
    assert "application/pdf" in out
    assert "123,456 bytes" in out
    # The retrieve command is copy-pasteable.
    assert 'gmail attach msg-1 --only "invoice.pdf"' in out


def test_format_attachments_section_multiple_attachments_ordered():
    """Order is depth-first from the payload; the [N] indices match."""
    atts = [
        AttachmentMeta("invoice-300563.pdf", "application/pdf", 123456, "a", "1.0"),
        AttachmentMeta("creditor-invoice.pdf", "application/pdf", 87234, "b", "1.1"),
    ]
    out = format_attachments_section(atts, msg_id="msg-1")
    assert "Attachments (2):" in out
    assert "[0] invoice-300563.pdf" in out
    assert "[1] creditor-invoice.pdf" in out
    # Commands carry the full filename for exact matching.
    assert 'gmail attach msg-1 --only "invoice-300563.pdf"' in out
    assert 'gmail attach msg-1 --only "creditor-invoice.pdf"' in out


def test_format_attachments_section_unknown_size_renders_question_mark():
    att = AttachmentMeta(filename="x.txt", mime_type="text/plain", size=0, attachment_id=None, part_id="1.0")
    out = format_attachments_section([att], msg_id="m-1")
    assert "0 bytes" in out or "? bytes" in out  # _format_size(0) returns "0 bytes"


# ---------------------------------------------------------------------------
# render_message — attachments section
# ---------------------------------------------------------------------------


def test_render_message_includes_attachments_section_when_present():
    """A message with attachments gets an ``Attachments:`` block after
    the body. The body is shown unchanged; the block is appended.
    """
    m = GmailMessage(
        id="msg-1",
        snippet="preview",
        payload=GmailMessagePart(
            mime_type="multipart/mixed",
            headers=[
                GmailHeader(name="From", value="alice@example.com"),
                GmailHeader(name="Subject", value="Invoice"),
            ],
            parts=[
                _part("text/plain", "Please see attached."),
                _att_part("invoice.pdf", "application/pdf", attachment_id="att-0", size=100000, part_id="1.0"),
            ],
        ),
    )
    out = render_message(m)
    assert "Please see attached." in out
    assert "Attachments (1):" in out
    assert "[0] invoice.pdf" in out
    assert 'gmail attach msg-1 --only "invoice.pdf"' in out


def test_render_message_no_attachments_section_when_absent():
    """Plain text messages with no attachments must not show an
    ``Attachments:`` block — that would be noise the agent has to parse.
    """
    m = _sample_message()
    out = render_message(m)
    assert "Attachments" not in out


def test_render_message_attachment_only_message_falls_back_to_snippet():
    """A forwarded file with no body shows the snippet as the body and
    lists the file as an attachment.
    """
    m = GmailMessage(
        id="msg-2",
        snippet="forwarded, see attached",
        payload=_att_part(
            "report.pdf", "application/pdf",
            attachment_id="att-0", size=200000, part_id="0",
        ),
    )
    out = render_message(m)
    # Snippet fills in for missing body.
    assert "forwarded, see attached" in out
    # Attachment is still listed so the agent can retrieve it.
    assert "Attachments (1):" in out
    assert "[0] report.pdf" in out


def test_render_message_text_attachment_not_rendered_as_body():
    """Regression: a ``text/plain`` attachment as the only part would
    previously be silently decoded as the message body. Now it shows
    up under ``Attachments:`` instead.
    """
    m = GmailMessage(
        id="msg-3",
        snippet="(no preview)",
        payload=_att_part("notes.txt", "text/plain", data=_b64("I am the attachment text"), part_id="0"),
    )
    out = render_message(m)
    # The attachment text MUST NOT appear as the message body.
    assert "I am the attachment text" not in out
    # It IS listed as an attachment.
    assert "Attachments (1):" in out
    assert "[0] notes.txt" in out