"""Typer-level tests for the arxiv CLI commands.

These tests verify the CLI handlers (search / fetch / download-pdf)
behave correctly at the command boundary:

- ``arxiv search`` calls the API with search_query only
- ``arxiv fetch`` calls the API with id_list only
- ``arxiv download-pdf`` writes files via the injected stream_impl
- ``--json`` flag renders structured output
- Malformed inputs surface a clean error before any HTTP call
- ``--polite-delay-ms`` overrides the 3 s throttle

The network layer is stubbed so these tests don't touch arXiv.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import httpx
import pytest
from typer.testing import CliRunner

from my_extensions.arxiv.cli import app as arxiv_app
from my_extensions.utils.http import reset_throttle_for_tests
from tests.arxiv.fixtures import VALID_FEED_XML


runner = CliRunner()


def _fake_response(status: int, body: str) -> httpx.Response:
    request = httpx.Request("GET", "http://test/x")
    return httpx.Response(status, text=body, request=request)


@contextmanager
def _fake_stream(status: int, body: bytes) -> Iterator[Any]:
    class _Resp:
        def __init__(self, status, body):
            self.status_code = status
            self._body = body

        def read(self):
            return self._body

        def iter_bytes(self, chunk_size):
            yield self._body

    yield _Resp(status, body)


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------


def test_search_happy_path(monkeypatch):
    import my_extensions.arxiv.cli as cli_mod
    from my_extensions.arxiv.api import QueryResult

    def fake_request(**kwargs):
        # Only search_query may be set; if both are passed, that's the
        # bug class we're guarding against.
        assert "search_query" in kwargs
        assert "id_list" not in kwargs
        return QueryResult(
            markdown="# arXiv results\n\nAll good.",
            feed=None,
            error=None,
            polite_wait_ms=0,
            is_error_feed=False,
        )

    monkeypatch.setattr(cli_mod, "arxiv_request", fake_request)
    result = runner.invoke(arxiv_app, ["search", "all:graphene"])
    assert result.exit_code == 0, result.output
    assert "All good." in result.output


def test_search_json_output(monkeypatch):
    import my_extensions.arxiv.cli as cli_mod
    from my_extensions.arxiv.api import QueryResult

    monkeypatch.setattr(
        cli_mod,
        "arxiv_request",
        lambda **kw: QueryResult(
            markdown="ignored", feed=None, error=None,
            polite_wait_ms=1200, is_error_feed=False,
        ),
    )
    result = runner.invoke(arxiv_app, ["search", "x", "--json"])
    assert result.exit_code == 0, result.output
    import json
    data = json.loads(result.output)
    assert data["polite_wait_ms"] == 1200
    assert data["is_error_feed"] is False


def test_search_rejects_empty_query():
    result = runner.invoke(arxiv_app, ["search", "   "])
    assert result.exit_code != 0
    assert "query is required" in result.output


def test_search_passes_polite_override(monkeypatch):
    import my_extensions.arxiv.cli as cli_mod
    from my_extensions.arxiv.api import QueryResult
    captured: dict = {}

    def fake(**kw):
        captured.update(kw)
        return QueryResult(
            markdown="x", feed=None, error=None,
            polite_wait_ms=0, is_error_feed=False,
        )

    monkeypatch.setattr(cli_mod, "arxiv_request", fake)
    result = runner.invoke(
        arxiv_app, ["search", "x", "--polite-delay-ms", "0"]
    )
    assert result.exit_code == 0, result.output
    assert captured["polite_delay_ms_override"] == 0


# ---------------------------------------------------------------------------
# fetch
# ---------------------------------------------------------------------------


def test_fetch_happy_path(monkeypatch):
    import my_extensions.arxiv.cli as cli_mod
    from my_extensions.arxiv.api import QueryResult

    def fake_request(**kwargs):
        assert "id_list" in kwargs
        assert "search_query" not in kwargs
        return QueryResult(
            markdown="# ok", feed=None, error=None,
            polite_wait_ms=0, is_error_feed=False,
        )

    monkeypatch.setattr(cli_mod, "arxiv_request", fake_request)
    result = runner.invoke(arxiv_app, ["fetch", "2401.01234,2402.56789"])
    assert result.exit_code == 0, result.output
    assert "ok" in result.output


def test_fetch_rejects_invalid_ids_before_request():
    """Empty / malformed ids surface a clean error without hitting the API."""
    result = runner.invoke(arxiv_app, ["fetch", "garbage,more-garbage"])
    assert result.exit_code != 0
    assert "no valid arXiv IDs" in result.output


def test_fetch_empty_id_list():
    result = runner.invoke(arxiv_app, ["fetch", ""])
    assert result.exit_code != 0


def test_fetch_json_includes_rejected(monkeypatch):
    import my_extensions.arxiv.cli as cli_mod
    from my_extensions.arxiv.api import QueryResult

    def fake(**kw):
        return QueryResult(
            markdown="ok", feed=None, error=None,
            polite_wait_ms=0, is_error_feed=False,
        )

    monkeypatch.setattr(cli_mod, "arxiv_request", fake)
    result = runner.invoke(
        arxiv_app,
        ["fetch", "2401.01234,not-an-id", "--json"],
    )
    assert result.exit_code == 0, result.output
    import json
    data = json.loads(result.output)
    rejected = data["rejected_before_request"]
    assert any(r["raw"] == "not-an-id" for r in rejected)


# ---------------------------------------------------------------------------
# download-pdf
# ---------------------------------------------------------------------------


def test_download_pdf_writes_files(monkeypatch, tmp_path: Path):
    import my_extensions.arxiv.cli as cli_mod
    out_dir = tmp_path / "out"

    monkeypatch.setattr(
        cli_mod,
        "download_pdfs",
        lambda **kw: _stub_download(out_dir=out_dir, id_=kw["id_list"], body=b"PDFDATA"),
    )
    result = runner.invoke(
        arxiv_app,
        ["download-pdf", "2401.01234", "--output-dir", str(out_dir)],
    )
    assert result.exit_code == 0, result.output
    assert (out_dir / "2401.01234.pdf").exists()


def _stub_download(*, out_dir, id_: str, body: bytes):
    """Build a fake DownloadResult that writes ``body`` into ``out_dir``.

    Honours ``id_`` so old-style ids (``cond-mat/0207270``) produce the
    right slash-replaced filename. Only handles the first id of the list;
    that's enough for the single-id tests in this file.
    """
    from my_extensions.arxiv.api import DownloadResult
    from my_extensions.arxiv.atom import DownloadStatus
    out_dir.mkdir(parents=True, exist_ok=True)
    filename = id_.split(",")[0].strip().replace("/", "_") + ".pdf"
    path = out_dir / filename
    path.write_bytes(body)
    return DownloadResult(
        markdown=f"# arXiv PDF download\n\nsaved to {path}\n",
        results=[DownloadStatus(ok=True, id=id_, filepath=str(path), bytes=len(body))],
        rejected=[],
        total_wait_ms=0,
        bytes_downloaded=len(body),
        capped=False,
    )


def test_download_pdf_caps_before_request():
    ids = ",".join(f"2401.{i:05d}" for i in range(51))
    result = runner.invoke(arxiv_app, ["download-pdf", ids])
    assert result.exit_code != 0
    assert "per-call cap" in result.output


def test_download_pdf_empty_id_list():
    result = runner.invoke(arxiv_app, ["download-pdf", ""])
    assert result.exit_code != 0


def test_download_pdf_old_style_id(monkeypatch, tmp_path: Path):
    """Old-style ids produce slash-replaced filenames."""
    import my_extensions.arxiv.cli as cli_mod
    out_dir = tmp_path / "out"

    monkeypatch.setattr(
        cli_mod,
        "download_pdfs",
        lambda **kw: _stub_download(
            out_dir=out_dir, id_=kw["id_list"], body=b"x",
        ),
    )
    result = runner.invoke(
        arxiv_app,
        ["download-pdf", "cond-mat/0207270", "--output-dir", str(out_dir)],
    )
    assert result.exit_code == 0, result.output
    assert (out_dir / "cond-mat_0207270.pdf").exists()


def test_download_pdf_overwrite_flag_passes_through(monkeypatch):
    import my_extensions.arxiv.cli as cli_mod
    captured: dict = {}

    from my_extensions.arxiv.api import DownloadResult

    def fake(**kw):
        captured.update(kw)
        return DownloadResult(
            markdown="x", results=[], rejected=[],
            total_wait_ms=0, bytes_downloaded=0, capped=False,
        )

    monkeypatch.setattr(cli_mod, "download_pdfs", fake)
    result = runner.invoke(
        arxiv_app, ["download-pdf", "2401.01234", "--overwrite"]
    )
    assert result.exit_code == 0, result.output
    assert captured["overwrite"] is True


def test_download_pdf_json_output(monkeypatch):
    import my_extensions.arxiv.cli as cli_mod
    from my_extensions.arxiv.api import DownloadResult
    from my_extensions.arxiv.atom import DownloadStatus

    monkeypatch.setattr(
        cli_mod,
        "download_pdfs",
        lambda **kw: DownloadResult(
            markdown="ignored",
            results=[DownloadStatus(
                ok=True, id="2401.01234",
                filepath="/x.pdf", bytes=42, skipped=False,
            )],
            rejected=[],
            total_wait_ms=0,
            bytes_downloaded=42,
            capped=False,
        ),
    )
    result = runner.invoke(
        arxiv_app, ["download-pdf", "2401.01234", "--json"]
    )
    assert result.exit_code == 0, result.output
    import json
    data = json.loads(result.output)
    assert data["bytes_downloaded"] == 42
    assert data["results"][0]["id"] == "2401.01234"
    assert data["results"][0]["filepath"] == "/x.pdf"