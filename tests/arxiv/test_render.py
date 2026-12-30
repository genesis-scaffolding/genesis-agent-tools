"""Tests for arxiv markdown rendering (render.py).

Covers both flows:

- Query rendering: header, query echo, totals, entries with authors,
  affiliations, categories, PDF/DOI links, throttle footer, error feed
- Download rendering: header, rejected list, results, summary, throttle,
  partial-failure hint
"""

from __future__ import annotations

from my_extensions.arxiv.atom import (
    ArxivEntry,
    ArxivFeed,
    DownloadStatus,
    RejectedId,
    parse_atom_feed,
)
from my_extensions.arxiv.render import (
    render_download_markdown,
    render_query_markdown,
)
from tests.arxiv.fixtures import VALID_FEED_XML


def _feed() -> ArxivFeed:
    return parse_atom_feed(VALID_FEED_XML)


# ---------------------------------------------------------------------------
# Query markdown
# ---------------------------------------------------------------------------


def test_render_query_markdown_includes_header_and_echo():
    md = render_query_markdown(
        feed=_feed(),
        query={"search_query": "all:graphene", "start": 0, "max_results": 10},
        is_error=False,
        error_message=None,
        polite_wait_ms=0,
    )
    assert md.startswith("# arXiv results")
    assert "search_query=all:graphene" in md
    assert "**Total matching results:** 2" in md
    assert "**Showing:** 2" in md


def test_render_query_markdown_renders_entries():
    md = render_query_markdown(
        feed=_feed(),
        query={"search_query": "x", "start": 0, "max_results": 10},
        is_error=False,
        error_message=None,
        polite_wait_ms=0,
    )
    assert "## [1] Graphene under strain" in md
    assert "## [2] Checkerboard patterns" in md
    assert "**arXiv ID:** `2401.01234v1`" in md
    assert "Alice Author (MIT)" in md  # affiliations matched to authors
    assert "Stanford" in md
    assert "cond-mat.mes-hall (primary)" in md
    assert "Phys. Rev. B 109" in md


def test_render_query_markdown_error_branch():
    md = render_query_markdown(
        feed=_feed(),
        query={"search_query": "bad", "start": 0, "max_results": 10},
        is_error=True,
        error_message="bad query",
        polite_wait_ms=0,
    )
    assert "Error from arXiv" in md
    assert "bad query" in md


def test_render_query_markdown_empty_results_warns_about_dual_params():
    empty = ArxivFeed(total_results=0, start_index=0, items_per_page=10, entries=[])
    md = render_query_markdown(
        feed=empty,
        query={"search_query": "x", "id_list": "y", "start": 0, "max_results": 10},
        is_error=False,
        error_message=None,
        polite_wait_ms=0,
    )
    assert "No results" in md
    assert "BOTH" in md
    assert "search_query" in md and "id_list" in md


def test_render_query_markdown_throttle_footer():
    md = render_query_markdown(
        feed=_feed(),
        query={"search_query": "x", "start": 0, "max_results": 10},
        is_error=False,
        error_message=None,
        polite_wait_ms=3500,
    )
    assert "Throttled" in md
    assert "3.5 s" in md


def test_render_query_markdown_no_throttle_footer_when_zero():
    md = render_query_markdown(
        feed=_feed(),
        query={"search_query": "x", "start": 0, "max_results": 10},
        is_error=False,
        error_message=None,
        polite_wait_ms=0,
    )
    assert "Throttled" not in md


def test_render_query_markdown_old_style_id_in_url():
    md = render_query_markdown(
        feed=_feed(),
        query={"search_query": "x", "start": 0, "max_results": 10},
        is_error=False,
        error_message=None,
        polite_wait_ms=0,
    )
    # The second entry is an old-style id; its URL should preserve the slash.
    assert "http://arxiv.org/abs/cond-mat/0207270v2" in md


# ---------------------------------------------------------------------------
# Download markdown
# ---------------------------------------------------------------------------


def _ok(id_: str, path: str, *, skipped: bool = False) -> DownloadStatus:
    return DownloadStatus(
        ok=True, id=id_, filepath=path, bytes=1024, skipped=skipped,
    )


def _fail(id_: str, error: str) -> DownloadStatus:
    return DownloadStatus(ok=False, id=id_, error=error)


def test_render_download_markdown_success():
    results = [_ok("2401.01234", "/tmp/2401.01234.pdf")]
    md = render_download_markdown(
        output_dir="/tmp",
        overwrite=False,
        valid_ids=["2401.01234"],
        rejected=[],
        results=results,
        total_wait_ms=0,
        bytes_downloaded=1024,
        error_message=None,
    )
    assert md.startswith("# arXiv PDF download")
    assert "all valid" in md
    assert "2401.01234.pdf" in md
    assert "1.0 KB" in md
    assert "1 ok" in md


def test_render_download_markdown_lists_rejected():
    md = render_download_markdown(
        output_dir="/tmp",
        overwrite=False,
        valid_ids=["2401.01234"],
        rejected=[RejectedId(raw="garbage", reason="doesn't match arXiv ID pattern")],
        results=[],
        total_wait_ms=0,
        bytes_downloaded=0,
        error_message=None,
    )
    assert "rejected" in md.lower()
    assert "garbage" in md
    assert "doesn't match arXiv ID pattern" in md


def test_render_download_markdown_lists_failures():
    md = render_download_markdown(
        output_dir="/tmp",
        overwrite=False,
        valid_ids=["2401.01234"],
        rejected=[],
        results=[_fail("2401.01234", "HTTP 404")],
        total_wait_ms=0,
        bytes_downloaded=0,
        error_message=None,
    )
    assert "failed" in md
    assert "HTTP 404" in md
    assert "Retry just the failed" in md


def test_render_download_markdown_includes_skipped_tag():
    results = [_ok("2401.01234", "/tmp/2401.01234.pdf", skipped=True)]
    md = render_download_markdown(
        output_dir="/tmp",
        overwrite=False,
        valid_ids=["2401.01234"],
        rejected=[],
        results=results,
        total_wait_ms=0,
        bytes_downloaded=0,
        error_message=None,
    )
    assert "skipped (exists)" in md
    assert "1 skipped" in md


def test_render_download_markdown_includes_throttle_summary():
    md = render_download_markdown(
        output_dir="/tmp",
        overwrite=False,
        valid_ids=["2401.01234", "2402.56789"],
        rejected=[],
        results=[
            _ok("2401.01234", "/tmp/a.pdf"),
            _ok("2402.56789", "/tmp/b.pdf"),
        ],
        total_wait_ms=6000,
        bytes_downloaded=2048,
        error_message=None,
    )
    assert "Throttled" in md
    assert "6.0s" in md
    assert "across 2 downloads" in md


def test_render_download_markdown_error_message_path():
    md = render_download_markdown(
        output_dir="/tmp",
        overwrite=False,
        valid_ids=[],
        rejected=[],
        results=[],
        total_wait_ms=0,
        bytes_downloaded=0,
        error_message="id_list is empty.",
    )
    assert md.startswith("# arXiv PDF download")
    assert "Error:" in md
    assert "id_list is empty" in md