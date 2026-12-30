"""Human-readable and JSON formatters for web command results."""
from __future__ import annotations

import base64
import json
import textwrap
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .extract import ExtractedPage, build_spill_hint, build_wrapped_page, render_page_dict
from .fetch import FetchError, FetchOk
from .search import SearchPage, SearchResult, search_result_dict
from .screenshot import Screenshot, screenshot_dict
from .wrap import WrapOpts


def render_search_text(page: SearchPage) -> str:
    """Render the stable numbered human-readable search layout."""
    lines: list[str] = []
    for index, result in enumerate(page.results, start=1):
        lines.append(f"{index}.   {result.title}")
        lines.append(f"     {result.url}")
        if result.body:
            lines.append(f"     {textwrap.shorten(' '.join(result.body.split()), width=140, placeholder='…')}")
        if index != len(page.results):
            lines.append("")
    if page.results:
        lines.append("")
    shown = len(page.results)
    remaining = max(0, page.max_results - shown)
    has_more = shown == page.max_results
    lines.append(
        f"total={shown} (limit={page.max_results}, remaining={remaining}, "
        f"has_more={'yes' if has_more else 'no'}, engines={page.engines}, region={page.region})"
    )
    return "\n".join(lines)


def render_search_json(page: SearchPage) -> str:
    """Render search output with the frozen JSON shape."""
    data = {
        "results": [search_result_dict(result) for result in page.results],
        "total": len(page.results),
        "engines": page.engines,
        "region": page.region,
    }
    return _json(data)


def render_read_text(page: ExtractedPage, *, title: str | None = None) -> str:
    """Render wrapped markdown, the spill hint (if any), then provenance.

    Spilled pages skip the wrap entirely — nothing was retrieved into the
    agent's context, so there's nothing to fence. The output is just the
    trusted runtime hint and the provenance tail.
    """
    provenance = _provenance_lines(page)
    if page.spilled and page.spill_path:
        hint = build_spill_hint(
            spill_path=page.spill_path,
            spill_bytes=page.spill_bytes,
        )
        return hint + "\n\n" + "\n".join(provenance)
    wrapped = build_wrapped_page(page, title=title)
    fence_end = wrapped.rfind("</external_content>") + len("</external_content>")
    fence = wrapped[:fence_end]
    return fence + "\n\n" + "\n".join(provenance)


def render_read_json(page: ExtractedPage, *, title: str | None = None) -> str:
    """Render the frozen JSON shape for `web read`.

    Spilled pages omit ``render`` (there is no wrap payload) but keep
    ``content_markdown`` (the spill facts body) and ``spill_hint`` so JSON
    consumers can route on the same fields either way.
    """
    data: dict[str, Any] = {
        "ok": True,
        "url": page.url,
        "extractor": page.extractor,
        "title": title,
        "content_markdown": page.content,
        "truncated": page.truncated,
        "spilled": page.spilled,
        "spill_path": page.spill_path,
        "spill_bytes": page.spill_bytes,
        "original_bytes": page.original_bytes,
        "bytes": page.bytes,
    }
    if page.spilled and page.spill_path:
        data["spill_hint"] = build_spill_hint(
            spill_path=page.spill_path,
            spill_bytes=page.spill_bytes,
        )
    else:
        data["render"] = asdict(
            WrapOpts(
                url=page.url,
                renderer=page.extractor,
                fetched_at=page.fetched_at,
                bytes=_rendered_bytes(page),
                content=page.content,
                title=title,
            )
        )
    return _json(data)


def _provenance_lines(page: ExtractedPage) -> list[str]:
    """Build the trailing provenance key/value block."""
    lines = [
        f"extractor: {page.extractor}",
        f"status:    {page.status}",
        f"bytes:     {page.bytes}",
        f"original:  {page.original_bytes}",
        f"truncated: {'yes' if page.truncated else 'no'}",
        f"spilled:   {'yes' if page.spilled else 'no'}",
    ]
    if page.spilled:
        lines.append(f"spill_path: {page.spill_path}")
        lines.append(f"spill_bytes: {page.spill_bytes}")
    lines.append(f"url:       {page.url}")
    return lines


def _rendered_bytes(page: ExtractedPage) -> int:
    """Byte count to surface in the external_content fence / JSON render."""
    return page.spill_bytes if page.spilled else len(page.content.encode("utf-8"))


def render_fetch_result(result: FetchOk, *, output: str | Path | None) -> str:
    """Render one-line raw-fetch provenance."""
    if output is None:
        return (
            f"fetched {result.url} ({result.status}, {result.content_type}, "
            f"{result.bytes} bytes, truncated={'yes' if result.truncated else 'no'})"
        )
    return f"fetched {result.url} ({result.status}, {result.content_type}, {result.bytes} bytes) to {output}"


def render_fetch_json(result: FetchOk) -> str:
    """Render raw-fetch metadata without pretending the byte stream is text."""
    return _json(
        {
            "ok": True,
            "url": result.url,
            "status": result.status,
            "content_type": result.content_type,
            "body_base64": base64.b64encode(result.body).decode("ascii"),
            "bytes": result.bytes,
            "truncated": result.truncated,
            "downgraded": result.downgraded,
        }
    )


def render_fetch_suggestion(error: FetchError) -> str:
    """Return a non-error stderr suggestion for a refused non-HTML response."""
    if error.error_type == "invalid_content_type":
        return "Non-HTML content refused; use `markitdown convert` for PDF/DOCX/etc."
    return ""


def render_screenshot_text(screenshot: Screenshot, *, output: Path) -> str:
    """Render screenshot provenance and file path."""
    return "\n".join(
        [
            f"screenshot saved to {output}",
            f"url:          {screenshot.url}",
            "viewport:     1080x600 (crawl4ai default, not configurable)",
            f"wait:         {screenshot.wait:g}s",
            f"wait_images:  {'yes' if screenshot.wait_for_images else 'no'}",
            "extractor:    crawl4ai",
            f"artifact_id:  {screenshot.artifact_id}",
            f"bytes:        {screenshot.size}",
            f"elapsed:      {screenshot.elapsed:.1f}s",
        ]
    )


def render_screenshot_json(screenshot: Screenshot) -> str:
    """Render screenshot metadata and its base64 PNG."""
    return _json(screenshot_dict(screenshot))


def _json(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


__all__ = [
    "render_fetch_json",
    "render_fetch_result",
    "render_fetch_suggestion",
    "render_read_json",
    "render_read_text",
    "render_screenshot_json",
    "render_screenshot_text",
    "render_search_json",
    "render_search_text",
]
