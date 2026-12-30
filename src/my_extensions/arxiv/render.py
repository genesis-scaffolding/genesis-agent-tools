"""Markdown rendering for arXiv search/fetch and download results.

The TS implementation lived in two files (``search.ts`` rendered the
Atom result, ``pdf.ts`` rendered the download summary). We keep them
together here because they share three tiny helpers (``formatInt``,
``formatBytes``, ``formatDate``); bundling avoids three-line glue
modules and the file is still well under 400 lines.

Output is byte-identical in shape to the TS versions for the same
inputs, so the agent's downstream parsing doesn't shift. The display
helpers are shared with ``atom.py`` rather than reimplemented there.
"""

from __future__ import annotations

from typing import Any, Optional

from .atom import (
    ArxivEntry,
    ArxivFeed,
    DownloadStatus,
    RejectedId,
    format_bytes,
    format_date,
)


# ---------------------------------------------------------------------------
# Query echo helper (used by render_query_markdown)
# ---------------------------------------------------------------------------


def _query_echo(query: dict[str, Any]) -> str:
    """Render the ``Query:`` line — exact params sent, for reproducibility."""
    parts: list[str] = []
    if query.get("search_query"):
        parts.append(f"search_query={query['search_query']}")
    if query.get("id_list"):
        parts.append(f"id_list={query['id_list']}")
    parts.append(f"start={query.get('start', 0)}")
    parts.append(f"max_results={query.get('max_results', 10)}")
    if query.get("sort_by"):
        parts.append(f"sortBy={query['sort_by']}")
    if query.get("sort_order"):
        parts.append(f"sortOrder={query['sort_order']}")
    return f"**Query:** `{'&'.join(parts)}`"


def _format_int(n: int) -> str:
    """``en-US`` thousands separator (matches TS ``toLocaleString('en-US')``)."""
    return f"{n:,}"


# ---------------------------------------------------------------------------
# Search / fetch markdown
# ---------------------------------------------------------------------------


def render_query_markdown(
    *,
    feed: ArxivFeed,
    query: dict[str, Any],
    is_error: bool,
    error_message: Optional[str],
    polite_wait_ms: int,
) -> str:
    """Render a query result as markdown."""
    lines: list[str] = []

    lines.append("# arXiv results")
    lines.append("")

    lines.append(_query_echo(query))
    lines.append("")

    if is_error:
        lines.append(f"**Error from arXiv:** {error_message or 'unknown error'}")
        lines.append("")
        return "\n".join(lines)

    lines.append(f"**Total matching results:** {_format_int(feed.total_results)}")
    if feed.entries:
        last_index = feed.start_index + len(feed.entries) - 1
        lines.append(
            f"**Showing:** {len(feed.entries)} "
            f"(index {feed.start_index}–{last_index})"
        )
    else:
        lines.append(f"**Showing:** 0 (index {feed.start_index})")
    lines.append("")

    if not feed.entries:
        lines.append("_No results._")
        lines.append("")
        # Surface the search_query + id_list trap even though our CLI
        # structurally prevents it — protects against a future caller
        # who bypasses the CLI layer.
        if query.get("search_query") and query.get("id_list"):
            lines.append(
                "> **Heads up:** you supplied BOTH `search_query` and "
                "`id_list`. The API uses `search_query` as a *filter* on "
                "`id_list`, so an overly specific query against a specific "
                "id returns nothing. Try the query alone, or the id alone."
            )
            lines.append("")
        return "\n".join(lines)

    lines.append("---")
    lines.append("")

    for i, entry in enumerate(feed.entries, start=1):
        lines.extend(_render_entry(entry, i))
        lines.append("")

    if polite_wait_ms > 0:
        lines.append(
            f"_Throttled: waited {polite_wait_ms / 1000:.1f} s for "
            f"arXiv's 3-second polite-delay between calls._"
        )
        lines.append("")

    return "\n".join(lines)


def _render_entry(entry: ArxivEntry, n: int) -> list[str]:
    """Render one entry as a list of markdown lines (no trailing newline)."""
    out: list[str] = []
    out.append(f"## [{n}] {entry.title}")
    out.append("")

    out.append(f"- **arXiv ID:** `{entry.id}`")
    if entry.url:
        out.append(f"- **Abstract page:** {entry.url}")
    if entry.pdf_url:
        out.append(f"- **PDF:** {entry.pdf_url}")
    if entry.doi:
        if entry.doi_url:
            out.append(f"- **DOI:** [{entry.doi}]({entry.doi_url})")
        else:
            out.append(f"- **DOI:** {entry.doi}")

    if entry.authors:
        if entry.affiliations and len(entry.affiliations) == len(entry.authors):
            paired = [
                f"{a} ({af})" for a, af in zip(entry.authors, entry.affiliations)
            ]
            out.append(f"- **Authors:** {', '.join(paired)}")
        else:
            out.append(f"- **Authors:** {', '.join(entry.authors)}")
            if entry.affiliations:
                out.append(f"- **Affiliations:** {'; '.join(entry.affiliations)}")

    parts: list[str] = []
    if entry.published:
        parts.append(f"v1 submitted {format_date(entry.published)}")
    if entry.updated and entry.updated != entry.published:
        version_str = f" (v{entry.version})" if entry.version else ""
        parts.append(f"current version {format_date(entry.updated)}{version_str}")
    if parts:
        out.append(f"- **Dates:** {'; '.join(parts)}")

    if entry.primary_category or entry.categories:
        if entry.primary_category:
            others = [c for c in entry.categories if c != entry.primary_category]
            if others:
                cats = f"{entry.primary_category} (primary); {', '.join(others)}"
            else:
                cats = f"{entry.primary_category} (primary)"
            out.append(f"- **Categories:** {cats}")
        else:
            out.append(f"- **Categories:** {', '.join(entry.categories)}")

    if entry.summary:
        out.append("")
        out.append("**Abstract:**")
        out.append("")
        out.append("\n".join(f"> {p}" for p in entry.summary.split("\n+")))

    if entry.comment:
        out.append("")
        out.append(f"*Comment:* {entry.comment}")
    if entry.journal_ref:
        out.append("")
        out.append(f"*Journal reference:* {entry.journal_ref}")

    return out


# ---------------------------------------------------------------------------
# Download markdown
# ---------------------------------------------------------------------------


def render_download_markdown(
    *,
    output_dir: str,
    overwrite: bool,
    valid_ids: list[str],
    rejected: list[RejectedId],
    results: list[DownloadStatus],
    total_wait_ms: int,
    bytes_downloaded: int,
    error_message: Optional[str],
) -> str:
    """Render the download summary as markdown."""
    lines: list[str] = []

    if error_message:
        lines.append("# arXiv PDF download")
        lines.append("")
        lines.append(f"**Error:** {error_message}")
        lines.append("")
        return "\n".join(lines)

    success_count = sum(1 for r in results if r.ok)
    failure_count = len(results) - success_count
    skipped_count = sum(1 for r in results if r.ok and r.skipped)
    raw_count = len(valid_ids) + len(rejected)

    lines.append("# arXiv PDF download")
    lines.append("")
    if raw_count == len(valid_ids):
        ids_line = f"**IDs requested:** {raw_count} (all valid)"
    else:
        ids_line = (
            f"**IDs requested:** {raw_count} "
            f"({len(valid_ids)} valid, {len(rejected)} rejected)"
        )
    lines.append(ids_line)
    lines.append(f"**Output directory:** `{output_dir}`")
    lines.append(f"**Overwrite existing files:** {overwrite}")
    lines.append("")

    if rejected:
        lines.append("## Rejected before download")
        lines.append("")
        for r in rejected:
            lines.append(f"- ⚠️ `{r.raw}` — {r.reason}")
        lines.append("")

    lines.append("## Results")
    lines.append("")
    for r in results:
        if r.ok:
            tag = "⏭️ skipped (exists)" if r.skipped else "✅ downloaded"
            assert r.filepath is not None
            lines.append(f"- {tag}: `{r.id}` → `{r.filepath}` ({format_bytes(r.bytes)})")
        else:
            lines.append(f"- ❌ failed: `{r.id}` — {r.error}")
    lines.append("")

    lines.append(
        f"**Summary:** {success_count} ok, {failure_count} failed, "
        f"{skipped_count} skipped, {format_bytes(bytes_downloaded)} downloaded."
    )
    if total_wait_ms > 0:
        per_item = total_wait_ms / 1000 / max(len(results), 1)
        lines.append(
            f"**Throttled:** waited {total_wait_ms / 1000:.1f}s total "
            f"across {len(results)} downloads (~{per_item:.1f}s per item on average)."
        )
    lines.append("")

    if failure_count > 0:
        lines.append(
            "> Some downloads failed. Common causes: bad arXiv ID (HTTP 404), "
            "upstream rate limit, network glitch. Retry just the failed IDs — "
            "existing files in the output dir will be skipped on retry unless "
            "you pass `overwrite: true`."
        )
        lines.append("")

    return "\n".join(lines)