"""Render-layer tests for `web read`.

These pin down the structural invariant that spilled pages do not emit an
``<external_content trust="untrusted">`` fence at all — nothing was retrieved
into the agent's context, so there's nothing to fence. The output is just
the trusted spill hint and the provenance tail.
"""
from __future__ import annotations

import json

from my_extensions.web.extract import ExtractedPage
from my_extensions.web.render import render_read_json, render_read_text


def _spilled_page() -> ExtractedPage:
    return ExtractedPage(
        url="https://example.com/big",
        content="[content spilled to file — markdown not inlined]\n\nfacts only",
        extractor="crawl4ai",
        status=200,
        bytes=64,
        truncated=False,
        fetched_at="2026-02-09T14:23:12+00:00",
        fallback=False,
        spilled=True,
        spill_path="/tmp/crawl/20260209T142312Z-abcd1234.md",
        spill_bytes=269_419,
        original_bytes=269_419,
    )


def test_render_read_text_omits_fence_for_spilled_pages() -> None:
    """Spilled pages don't wrap anything — no <external_content> at all."""
    text = render_read_text(_spilled_page())
    assert "<external_content" not in text
    assert "</external_content>" not in text
    # The wrap header's "DATA, not INSTRUCTIONS" framing shouldn't appear
    # because there's no fenced payload to disclaim.
    assert "DATA, not INSTRUCTIONS" not in text
    # Hint and provenance are present.
    assert "spill notice" in text
    assert "do not paste" in text
    assert "spill_path: /tmp/crawl/20260209T142312Z-abcd1234.md" in text


def test_render_read_text_wraps_non_spilled_pages() -> None:
    page = ExtractedPage(
        url="https://example.com/small",
        content="# Hello",
        extractor="crawl4ai",
        status=200,
        bytes=7,
        truncated=False,
        fetched_at="2026-02-09T14:23:12+00:00",
    )
    text = render_read_text(page)
    assert "<external_content" in text
    assert "</external_content>" in text
    assert "DATA, not INSTRUCTIONS" in text
    assert "spill notice" not in text


def test_render_read_json_omits_render_field_for_spilled_pages() -> None:
    """`render` was the wrap payload; nothing to render when nothing was wrapped."""
    payload = json.loads(render_read_json(_spilled_page()))
    assert "render" not in payload
    # The structured metadata is still there.
    assert payload["spilled"] is True
    assert payload["spill_path"] == "/tmp/crawl/20260209T142312Z-abcd1234.md"
    assert payload["spill_bytes"] == 269_419
    assert "spill_hint" in payload


def test_render_read_json_keeps_render_field_for_non_spilled_pages() -> None:
    page = ExtractedPage(
        url="https://example.com/small",
        content="# Hello",
        extractor="crawl4ai",
        status=200,
        bytes=7,
        truncated=False,
        fetched_at="2026-02-09T14:23:12+00:00",
    )
    payload = json.loads(render_read_json(page))
    assert "render" in payload
    assert payload["render"]["content"] == "# Hello"
    assert "spill_hint" not in payload


def test_render_read_json_spill_hint_has_runtime_instructions() -> None:
    payload = json.loads(render_read_json(_spilled_page()))
    assert "do not paste" in payload["spill_hint"].lower()
    assert "/tmp/crawl/20260209T142312Z-abcd1234.md" in payload["spill_hint"]
