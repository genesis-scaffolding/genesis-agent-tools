"""Typer CLI for the arXiv subpackage.

Three top-level commands, each with disjoint parameters:

    arxiv search QUERY        — Lucene-style search (no id_list)
    arxiv fetch IDS           — Fetch by known arXiv IDs (no search_query)
    arxiv download-pdf IDS    — Download PDFs for known IDs (no search_query)

Why the split: the arXiv API accepts both ``search_query`` and
``id_list`` in a single call, and when both are present, ``search_query``
filters ``id_list`` — a silent correctness trap. Three disjoint
commands structurally eliminate the bug class.

The 3-second polite throttle is shared across all three commands (via
``utils.http.enforce_throttle``) and is bypassed only when
``ARXIV_NO_POLITE=1`` is set.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer

from .api import (
    MAX_IDS_PER_CALL,
    QueryResult,
    arxiv_request,
    download_pdfs,
)
from .atom import parse_id_list


app = typer.Typer(help="Search, fetch, and download from arXiv.")

PdfStateType = Optional[Path]


def _err(msg: str) -> "typer.Exit":
    typer.echo(msg, err=True)
    raise typer.Exit(code=1)


def _print(result: str, as_json: bool, json_payload: object) -> None:
    """Print ``result`` (markdown) unless ``as_json``, then ``json_payload``."""
    if as_json:
        typer.echo(json.dumps(json_payload, indent=2, default=str))
    else:
        typer.echo(result)


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------


@app.command("search")
def search(
    query: str = typer.Argument(
        ...,
        help="Lucene-style arXiv query. Examples: 'all:graphene', "
             "'au:del_maestro+AND+ti:checkerboard', "
             "'cat:cs.LG+AND+abs:\"language model\"', "
             "'au:hinton+AND+submittedDate:[202301010600+TO+202401010600]'.",
    ),
    max_results: int = typer.Option(
        10, "--max-results",
        help="Number of results to return. Hard-capped at 2000 per call.",
        min=1, max=2000,
    ),
    start: int = typer.Option(
        0, "--start",
        help="0-based index of the first result (for paging, increment by --max-results).",
        min=0,
    ),
    sort_by: Optional[str] = typer.Option(
        None, "--sort-by",
        help="Sort key: relevance | lastUpdatedDate | submittedDate. Default: relevance.",
    ),
    sort_order: Optional[str] = typer.Option(
        None, "--sort-order",
        help="Sort direction: ascending | descending. Default: descending.",
    ),
    polite_delay_ms: Optional[int] = typer.Option(
        None, "--polite-delay-ms",
        help="Override the 3-second polite throttle (ms). 0 disables. "
             "Defaults to ARXIV_NO_POLITE=1 → 0, else 3000.",
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit structured JSON."),
) -> None:
    """Search arXiv by free-text query and render results as markdown.

    Returns title, authors, abstract, PDF link, and categories for each
    result. For finding papers by topic, author, category, or date range.
    """
    if not query.strip():
        _err("query is required (or pass --help for examples)")

    result: QueryResult = arxiv_request(
        search_query=query.strip(),
        start=start,
        max_results=max_results,
        sort_by=sort_by,
        sort_order=sort_order,
        polite_delay_ms_override=polite_delay_ms,
    )
    _print(
        result.markdown,
        as_json,
        {
            "feed": _feed_to_dict(result.feed) if result.feed else None,
            "error": result.error,
            "is_error_feed": result.is_error_feed,
            "polite_wait_ms": result.polite_wait_ms,
        },
    )


# ---------------------------------------------------------------------------
# fetch
# ---------------------------------------------------------------------------


@app.command("fetch")
def fetch(
    id_list: str = typer.Argument(
        ...,
        help="Comma-separated arXiv IDs. Examples: '2401.01234', "
             "'2401.01234,2402.56789v1', 'hep-ex/0307015', "
             "'cond-mat/0207270v1'. Use 'vN' suffix for a specific "
             "version; omit for latest.",
    ),
    max_results: int = typer.Option(
        2000, "--max-results",
        help="Cap on results returned by the API. Hard-capped at 2000.",
        min=1, max=2000,
    ),
    polite_delay_ms: Optional[int] = typer.Option(
        None, "--polite-delay-ms",
        help="Override the 3-second polite throttle (ms). 0 disables.",
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit structured JSON."),
) -> None:
    """Fetch metadata for known arXiv IDs as readable markdown.

    Use this when you already KNOW the arXiv IDs. If you want to find
    papers by topic/author, use ``arxiv search`` instead — they have
    disjoint parameters to prevent the ``search_query``-filters-id_list
    trap.
    """
    if not id_list.strip():
        _err("id_list is required")

    # Pre-validate IDs so we can surface a clean error before hitting the
    # API. The arXiv API will accept any string in id_list; non-matching
    # inputs come back as zero entries, which is a silent failure.
    valid, rejected = parse_id_list(id_list)
    if not valid:
        if rejected:
            _err(
                "no valid arXiv IDs in input. Rejected: "
                + ", ".join(f"`{r.raw}` ({r.reason})" for r in rejected)
            )
        else:
            _err("id_list is empty")

    result: QueryResult = arxiv_request(
        id_list=id_list.strip(),
        max_results=max_results,
        polite_delay_ms_override=polite_delay_ms,
    )
    _print(
        result.markdown,
        as_json,
        {
            "feed": _feed_to_dict(result.feed) if result.feed else None,
            "error": result.error,
            "is_error_feed": result.is_error_feed,
            "polite_wait_ms": result.polite_wait_ms,
            "rejected_before_request": [
                {"raw": r.raw, "reason": r.reason} for r in rejected
            ],
        },
    )


# ---------------------------------------------------------------------------
# download-pdf
# ---------------------------------------------------------------------------


@app.command("download-pdf")
def download_pdf(
    id_list: str = typer.Argument(
        ...,
        help="Comma-separated arXiv IDs. Up to 50 IDs per call. "
             "Examples: '2401.01234', '2401.01234,2402.56789v1', "
             "'hep-ex/0307015', 'cond-mat/0207270v1'.",
    ),
    output_dir: Optional[Path] = typer.Option(
        None, "--output-dir",
        help="Directory to write PDFs into (default './arxiv-pdfs/'). "
             "Relative paths resolve against --cwd.",
    ),
    cwd: Optional[Path] = typer.Option(
        None, "--cwd",
        help="Override base directory for relative --output-dir paths.",
    ),
    overwrite: bool = typer.Option(
        False, "--overwrite/--no-overwrite",
        help="Re-download and overwrite existing files. Default: skip existing.",
    ),
    polite_delay_ms: Optional[int] = typer.Option(
        None, "--polite-delay-ms",
        help="Override the 3-second polite throttle (ms). 0 disables.",
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit structured JSON."),
) -> None:
    """Download arXiv PDFs by ID to a local directory.

    One or more comma-separated IDs. Existing files are skipped unless
    ``--overwrite`` is given. Output filenames are the arXiv ID with the
    slash replaced by an underscore (e.g. ``hep-ex_0307015v1.pdf``).
    """
    if not id_list.strip():
        _err("id_list is required")

    valid, _ = parse_id_list(id_list)
    if len(valid) > MAX_IDS_PER_CALL:
        _err(
            f"{len(valid)} IDs requested, but the per-call cap is "
            f"{MAX_IDS_PER_CALL}. Split into batches."
        )

    result = download_pdfs(
        id_list=id_list.strip(),
        output_dir=output_dir,
        overwrite=overwrite,
        cwd=cwd,
        polite_delay_ms_override=polite_delay_ms,
    )
    _print(
        result.markdown,
        as_json,
        {
            "results": [
                {
                    "ok": r.ok,
                    "id": r.id,
                    "filepath": r.filepath,
                    "bytes": r.bytes,
                    "skipped": r.skipped,
                    "error": r.error,
                }
                for r in result.results
            ],
            "rejected": [
                {"raw": r.raw, "reason": r.reason} for r in result.rejected
            ],
            "total_wait_ms": result.total_wait_ms,
            "bytes_downloaded": result.bytes_downloaded,
            "capped": result.capped,
        },
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _feed_to_dict(feed) -> Optional[dict]:
    """Convert an ArxivFeed (dataclass) to a JSON-safe dict."""
    if feed is None:
        return None
    return {
        "title": feed.title,
        "query_string": feed.query_string,
        "total_results": feed.total_results,
        "start_index": feed.start_index,
        "items_per_page": feed.items_per_page,
        "entries": [_entry_to_dict(e) for e in feed.entries],
    }


def _entry_to_dict(entry) -> dict:
    return {
        "id": entry.id,
        "url": entry.url,
        "title": entry.title,
        "summary": entry.summary,
        "published": entry.published,
        "updated": entry.updated,
        "authors": entry.authors,
        "affiliations": entry.affiliations,
        "categories": entry.categories,
        "primary_category": entry.primary_category,
        "pdf_url": entry.pdf_url,
        "doi_url": entry.doi_url,
        "doi": entry.doi,
        "comment": entry.comment,
        "journal_ref": entry.journal_ref,
        "version": entry.version,
    }


def main() -> None:
    app()


if __name__ == "__main__":
    main()