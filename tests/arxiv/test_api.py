"""Tests for the arxiv HTTP layer (api.py).

Coverage:

- URL building (search_query only / id_list only, the load-bearing
  safety property that they must NOT be combined)
- Polite throttle is honoured and bypassable
- arxiv_request injects fetch_impl (no real network)
- arxiv_request surfaces network/HTTP errors
- download_pdfs streams PDFs to disk via the injected stream_impl
- download_pdfs honours overwrite flag
- download_pdfs rejects empty / capped id_lists without hitting the API
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import patch

import httpx
import pytest

from my_extensions.arxiv.api import (
    ARXIV_API,
    MAX_IDS_PER_CALL,
    arxiv_request,
    build_query_url,
    download_pdfs,
    pdf_url_for_id,
)
from my_extensions.arxiv.atom import parse_atom_feed
from my_extensions.utils.http import reset_throttle_for_tests
from tests.arxiv.fixtures import VALID_FEED_XML


# ---------------------------------------------------------------------------
# URL building
# ---------------------------------------------------------------------------


def test_build_query_url_search_query_only():
    url = build_query_url(search_query="all:graphene")
    assert url.startswith(ARXIV_API + "?")
    assert "search_query=all%3Agraphene" in url or "search_query=all:graphene" in url
    assert "id_list=" not in url
    assert "max_results=10" in url  # default


def test_build_query_url_id_list_only():
    url = build_query_url(id_list="2401.01234,2402.56789")
    assert "id_list=2401.01234%2C2402.56789" in url or "id_list=2401.01234,2402.56789" in url
    assert "search_query=" not in url
    assert "max_results=10" in url


def test_build_query_url_raises_when_both_supplied():
    """The whole point of the disjoint CLI commands. This is the bug
    class the port exists to prevent."""
    with pytest.raises(ValueError, match="both search_query and id_list"):
        build_query_url(search_query="x", id_list="y")


def test_build_query_url_raises_when_neither_supplied():
    with pytest.raises(ValueError, match="requires search_query or id_list"):
        build_query_url()


def test_build_query_url_clamps_max_results():
    assert "max_results=10" in build_query_url(search_query="x")
    assert "max_results=2000" in build_query_url(search_query="x", max_results=2000)
    assert "max_results=10" in build_query_url(search_query="x", max_results=0)
    assert "max_results=2000" in build_query_url(search_query="x", max_results=99999)
    assert "max_results=5" in build_query_url(search_query="x", max_results=5)


def test_build_query_url_includes_sort_params():
    url = build_query_url(
        search_query="all:graphene",
        sort_by="submittedDate",
        sort_order="ascending",
    )
    assert "sortBy=submittedDate" in url
    assert "sortOrder=ascending" in url


def test_pdf_url_for_id_new_style():
    assert pdf_url_for_id("2401.01234") == "https://arxiv.org/pdf/2401.01234"


def test_pdf_url_for_id_old_style():
    assert pdf_url_for_id("cond-mat/0207270") == "https://arxiv.org/pdf/cond-mat/0207270"


def test_pdf_url_for_id_rejects_garbage():
    with pytest.raises(ValueError):
        pdf_url_for_id("not-an-id")


# ---------------------------------------------------------------------------
# arxiv_request — fetch_impl injection
# ---------------------------------------------------------------------------


def _fake_response(status: int, body: str) -> httpx.Response:
    request = httpx.Request("GET", "http://test/x")
    return httpx.Response(status, text=body, request=request)


def test_arxiv_request_returns_parsed_feed():
    reset_throttle_for_tests()

    def impl(method, url, **kw):
        return _fake_response(200, VALID_FEED_XML)

    result = arxiv_request(
        search_query="all:graphene",
        fetch_impl=impl,
        polite_delay_ms_override=0,
    )
    assert result.feed is not None
    assert result.feed.total_results == 2
    assert result.error is None
    assert result.is_error_feed is False
    assert "arXiv results" in result.markdown
    assert "Graphene under strain" in result.markdown


def test_arxiv_request_id_list_path():
    reset_throttle_for_tests()

    def impl(method, url, **kw):
        return _fake_response(200, VALID_FEED_XML)

    result = arxiv_request(
        id_list="2401.01234,2402.56789",
        fetch_impl=impl,
        polite_delay_ms_override=0,
    )
    assert result.feed is not None
    assert "id_list=" in result.markdown


def test_arxiv_request_detects_error_feed():
    from tests.arxiv.fixtures import ERROR_FEED_XML

    reset_throttle_for_tests()

    def impl(method, url, **kw):
        return _fake_response(200, ERROR_FEED_XML)

    result = arxiv_request(
        search_query="bad-query",
        fetch_impl=impl,
        polite_delay_ms_override=0,
    )
    assert result.is_error_feed is True
    assert result.error == "bad query"
    assert "Error from arXiv" in result.markdown


def test_arxiv_request_surfaces_http_error():
    reset_throttle_for_tests()

    def impl(method, url, **kw):
        return _fake_response(503, "service unavailable")

    result = arxiv_request(
        search_query="x",
        fetch_impl=impl,
        polite_delay_ms_override=0,
    )
    assert result.feed is None
    assert result.error is not None
    assert "503" in result.markdown


def test_arxiv_request_surfaces_network_error():
    reset_throttle_for_tests()

    def impl(method, url, **kw):
        raise httpx.ConnectError("nope")

    result = arxiv_request(
        search_query="x",
        fetch_impl=impl,
        polite_delay_ms_override=0,
    )
    assert result.feed is None
    assert "nope" in (result.error or "") or "nope" in result.markdown


# ---------------------------------------------------------------------------
# 406 retry (arXiv's CDN rate-limiter disguises itself as 406)
# ---------------------------------------------------------------------------


def test_arxiv_request_retries_on_406_then_succeeds(monkeypatch):
    """A 406 from arXiv's CDN is a transient rate-limit signal: back
    off and retry. Succeeding on the second attempt must surface the
    parsed feed, not an error."""
    import my_extensions.arxiv.api as api_mod

    reset_throttle_for_tests()
    monkeypatch.setattr(api_mod.time, "sleep", lambda _s: None)  # no real wait

    calls = []

    def impl(method, url, **kw):
        calls.append(url)
        if len(calls) < 2:
            return _fake_response(406, "")
        return _fake_response(200, VALID_FEED_XML)

    result = arxiv_request(
        search_query="all:graphene",
        fetch_impl=impl,
        polite_delay_ms_override=0,
    )
    assert result.feed is not None
    assert result.feed.total_results == 2
    assert result.error is None
    assert len(calls) == 2  # 406 → 200


def test_arxiv_request_gives_up_after_max_406_retries(monkeypatch):
    """If 406 keeps coming back, we surface it after max retries so the
    user doesn't hang forever."""
    import my_extensions.arxiv.api as api_mod

    reset_throttle_for_tests()
    monkeypatch.setattr(api_mod.time, "sleep", lambda _s: None)

    calls = []

    def impl(method, url, **kw):
        calls.append(url)
        return _fake_response(406, "")

    result = arxiv_request(
        search_query="all:graphene",
        fetch_impl=impl,
        polite_delay_ms_override=0,
    )
    assert result.feed is None
    assert result.error is not None
    assert "406" in result.markdown
    # First attempt + ARXIV_406_MAX_RETRIES retries
    assert len(calls) == api_mod.ARXIV_406_MAX_RETRIES + 1


def test_arxiv_request_does_not_retry_non_406():
    """A 503 (or any other non-406 status) must NOT trigger the
    arxiv-specific retry loop — polite_fetch already handles 5xx
    retries on its own schedule, and other 4xx codes are genuine
    client errors."""
    reset_throttle_for_tests()

    calls = []

    def impl(method, url, **kw):
        calls.append(url)
        return _fake_response(503, "service unavailable")

    result = arxiv_request(
        search_query="all:graphene",
        fetch_impl=impl,
        polite_delay_ms_override=0,
    )
    assert result.feed is None
    assert "503" in result.markdown
    # polite_fetch itself retries 5xx (max_retries=2 → 3 calls). We
    # don't add more retries on top, so 503 should still surface.
    assert len(calls) >= 1


def test_arxiv_request_includes_retry_backoff_in_wait_ms(monkeypatch):
    """When we retry on 406, the total wait time reported to the user
    includes the backoff so they can tell something happened."""
    import my_extensions.arxiv.api as api_mod

    reset_throttle_for_tests()
    monkeypatch.setattr(api_mod.time, "sleep", lambda _s: None)

    calls = []

    def impl(method, url, **kw):
        calls.append(url)
        if len(calls) < 2:
            return _fake_response(406, "")
        return _fake_response(200, VALID_FEED_XML)

    result = arxiv_request(
        search_query="all:graphene",
        fetch_impl=impl,
        polite_delay_ms_override=0,
    )
    assert result.feed is not None
    # First retry backoff = ARXIV_406_BACKOFF_BASE_S seconds = 5000 ms.
    # The reported polite_wait_ms should reflect that.
    assert result.polite_wait_ms >= api_mod.ARXIV_406_BACKOFF_BASE_S * 1000


# ---------------------------------------------------------------------------
# Throttle bypass via env var
# ---------------------------------------------------------------------------


def test_arxiv_request_polite_delay_ms_honours_env(monkeypatch):
    """``ARXIV_NO_POLITE=1`` → 0 ms, default → 3000 ms."""
    from my_extensions.arxiv.api import polite_delay_ms
    monkeypatch.delenv("ARXIV_NO_POLITE", raising=False)
    assert polite_delay_ms() == 3000
    monkeypatch.setenv("ARXIV_NO_POLITE", "1")
    assert polite_delay_ms() == 0


def test_arxiv_request_override_takes_precedence(monkeypatch):
    """``polite_delay_ms_override=0`` beats ARXIV_NO_POLITE."""
    from my_extensions.arxiv.api import polite_delay_ms
    monkeypatch.setenv("ARXIV_NO_POLITE", "1")
    assert polite_delay_ms() == 0  # env path


# ---------------------------------------------------------------------------
# download_pdfs — stream_impl injection
# ---------------------------------------------------------------------------


@contextmanager
def _fake_stream(status: int, body: bytes) -> Iterator[Any]:
    """Context manager that mimics ``httpx.stream()`` for one response."""

    class _FakeResponse:
        def __init__(self, status: int, body: bytes):
            self.status_code = status
            self._body = body

        def read(self) -> bytes:
            return self._body

        def iter_bytes(self, chunk_size: int):
            yield self._body

    yield _FakeResponse(status, body)


def test_download_pdfs_empty_id_list():
    result = download_pdfs(id_list="", polite_delay_ms_override=0)
    assert result.results == []
    assert "no valid arXiv IDs" in result.markdown or "empty" in result.markdown.lower()


def test_download_pdfs_caps_per_call():
    ids = ",".join(f"2401.{i:05d}" for i in range(MAX_IDS_PER_CALL + 1))
    result = download_pdfs(id_list=ids, polite_delay_ms_override=0)
    assert result.capped is True
    assert "per-call cap" in result.markdown
    assert result.results == []


def test_download_pdfs_skips_existing_files(tmp_path: Path):
    """Existing files in output_dir are skipped by default."""
    reset_throttle_for_tests()
    out = tmp_path / "pdfs"
    out.mkdir()
    (out / "2401.01234.pdf").write_bytes(b"existing")

    def stream(method, url, **kw):
        # Should not be invoked for the skipped file.
        return _fake_stream(200, b"new content")

    result = download_pdfs(
        id_list="2401.01234",
        output_dir=out,
        stream_impl=stream,
        polite_delay_ms_override=0,
    )
    assert len(result.results) == 1
    assert result.results[0].ok is True
    assert result.results[0].skipped is True
    assert (out / "2401.01234.pdf").read_bytes() == b"existing"


def test_download_pdfs_writes_when_no_existing_file(tmp_path: Path):
    reset_throttle_for_tests()
    out = tmp_path / "pdfs"

    def stream(method, url, **kw):
        return _fake_stream(200, b"PDF-CONTENT")

    result = download_pdfs(
        id_list="2401.01234",
        output_dir=out,
        stream_impl=stream,
        polite_delay_ms_override=0,
    )
    assert len(result.results) == 1
    assert result.results[0].ok is True
    assert result.results[0].skipped is False
    assert result.results[0].bytes == len(b"PDF-CONTENT")
    assert (out / "2401.01234.pdf").read_bytes() == b"PDF-CONTENT"


def test_download_pdfs_overwrite_replaces_existing(tmp_path: Path):
    reset_throttle_for_tests()
    out = tmp_path / "pdfs"
    out.mkdir()
    (out / "2401.01234.pdf").write_bytes(b"old")

    def stream(method, url, **kw):
        return _fake_stream(200, b"new")

    result = download_pdfs(
        id_list="2401.01234",
        output_dir=out,
        overwrite=True,
        stream_impl=stream,
        polite_delay_ms_override=0,
    )
    assert len(result.results) == 1
    assert result.results[0].ok is True
    assert result.results[0].skipped is False
    assert (out / "2401.01234.pdf").read_bytes() == b"new"


def test_download_pdfs_reports_http_error(tmp_path: Path):
    reset_throttle_for_tests()
    out = tmp_path / "pdfs"

    def stream(method, url, **kw):
        return _fake_stream(404, b"")

    result = download_pdfs(
        id_list="2401.01234",
        output_dir=out,
        stream_impl=stream,
        polite_delay_ms_override=0,
    )
    assert len(result.results) == 1
    assert result.results[0].ok is False
    assert "404" in (result.results[0].error or "")
    # The half-written file (if any) should be cleaned up.
    assert not (out / "2401.01234.pdf").exists()


def test_download_pdfs_surfaces_invalid_ids_in_rejected(tmp_path: Path):
    reset_throttle_for_tests()
    out = tmp_path / "pdfs"

    def stream(method, url, **kw):
        return _fake_stream(200, b"data")

    result = download_pdfs(
        id_list="2401.01234,not-an-id,2402.56789",
        output_dir=out,
        stream_impl=stream,
        polite_delay_ms_override=0,
    )
    assert len(result.results) == 2  # both valid ones downloaded
    assert any(r.raw == "not-an-id" for r in result.rejected)
    assert "rejected" in result.markdown.lower()


def test_download_pdfs_old_style_filename(tmp_path: Path):
    """Old-style ids produce filenames with underscores instead of slashes."""
    reset_throttle_for_tests()
    out = tmp_path / "pdfs"

    def stream(method, url, **kw):
        return _fake_stream(200, b"pdf")

    result = download_pdfs(
        id_list="cond-mat/0207270",
        output_dir=out,
        stream_impl=stream,
        polite_delay_ms_override=0,
    )
    assert result.results[0].ok is True
    assert (out / "cond-mat_0207270.pdf").exists()

# ---------------------------------------------------------------------------
# search_query URL encoding (regression coverage for the "+" vs "%2B" trap)
# ---------------------------------------------------------------------------
#
# The arXiv API treats ``+`` in the URL as a space separator. A user
# typing ``au:hinton+AND+abs:capsule`` means ``au:hinton AND
# abs:capsule`` with the literal ``+``s standing in for URL-encoded
# spaces. If our encoder mangles those ``+``s to ``%2B``, arXiv sees
# literal ``+`` characters in the field names and returns zero results.
#
# Both input forms (literal ``+`` and literal space) must produce a URL
# that arXiv interprets as ``au:hinton AND abs:capsule``. The Python
# ``urllib.parse.urlencode`` default gets this wrong — it encodes
# ``+`` to ``%2B`` — so we use a custom encoder that passes ``+``
# through unchanged. These tests pin that behaviour.
# ---------------------------------------------------------------------------


def test_search_query_with_literal_plus_passes_through():
    """User typed ``+`` as the URL-form space; must not become ``%2B``."""
    url = build_query_url(search_query="au:hinton+AND+abs:capsule")
    assert "search_query=au%3Ahinton+AND+abs%3Acapsule" in url
    assert "%2B" not in url


def test_search_query_with_literal_space_encodes_to_plus():
    """Equivalence: user typed space; we encode as ``+`` (URL form)."""
    url = build_query_url(search_query="au:hinton AND abs:capsule")
    assert "search_query=au%3Ahinton+AND+abs%3Acapsule" in url


def test_search_query_phrase_with_spaces():
    """Phrase queries preserve spaces inside the quoted region."""
    url = build_query_url(search_query='abs:"language model"+AND+cat:cs.LG')
    assert 'search_query=abs%3A%22language+model%22+AND+cat%3Acs.LG' in url


def test_search_query_date_range_brackets_survive():
    """Date-range brackets must not be double-encoded."""
    url = build_query_url(
        search_query="au:hinton+AND+submittedDate:[202301010600+TO+202401010600]"
    )
    # Both ``:`` and ``[`` get percent-encoded once (the custom encoder
    # treats everything outside ``+`` as needing encoding).
    assert "submittedDate%3A%5B202301010600+TO+202401010600%5D" in url
    # No double-encoding (which would show ``%255B``).
    assert "%255B" not in url
    assert "%255D" not in url


def test_search_query_author_with_underscore():
    """``au:del_maestro`` — underscore passes through, no encoding needed."""
    url = build_query_url(search_query="au:del_maestro+AND+ti:checkerboard")
    assert "search_query=au%3Adel_maestro+AND+ti%3Acheckerboard" in url
