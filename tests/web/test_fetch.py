"""Tests for bounded raw HTTP fetching."""
from __future__ import annotations

import httpx

from my_extensions.web.fetch import fetch_url, is_html_content_type


class FetchStub:
    def __init__(
        self,
        response: httpx.Response | None = None,
        error: Exception | None = None,
    ) -> None:
        self.response = response
        self.error = error
        self.calls: list[dict] = []

    def __call__(self, url: str, **kwargs):
        self.calls.append({"url": url, **kwargs})
        if self.error is not None:
            raise self.error
        assert self.response is not None
        return self.response


def response(status: int, content: bytes, content_type: str, final_url: str = "") -> httpx.Response:
    request_url = final_url or "https://example.com/"
    return httpx.Response(
        status,
        content=content,
        headers={"content-type": content_type},
        request=httpx.Request("GET", request_url),
    )


def test_fetch_happy_html_checks_headers() -> None:
    fake = FetchStub(response(200, b"<h1>Hello</h1>", "text/html; charset=utf-8"))
    result = fetch_url(
        "https://example.com/",
        headers={"X-Custom": "value"},
        fetch_impl=fake,
    )
    assert result.ok is True
    assert result.body == b"<h1>Hello</h1>"
    assert "Mozilla" in fake.calls[0]["headers"]["User-Agent"]
    assert fake.calls[0]["headers"]["X-Custom"] == "value"


def test_fetch_body_cap_reports_too_large() -> None:
    fake = FetchStub(response(200, b"0123456789", "text/html"))
    result = fetch_url("https://example.com/", max_bytes=4, fetch_impl=fake)
    assert result.ok is False
    assert result.error_type == "too_large"
    assert "4 bytes" in result.error


def test_fetch_timeout_is_distinct_from_network() -> None:
    request = httpx.Request("GET", "https://example.com/")
    fake = FetchStub(error=httpx.ReadTimeout("slow", request=request))
    result = fetch_url("https://example.com/", fetch_impl=fake)
    assert result.ok is False
    assert result.error_type == "timeout"


def test_fetch_refuses_https_to_http_downgrade() -> None:
    fake = FetchStub(response(200, b"html", "text/html", "http://example.com/"))
    result = fetch_url("https://example.com/", fetch_impl=fake)
    assert result.ok is False
    assert result.error_type == "downgrade"
    assert "HTTP" in result.error


def test_fetch_content_sniff_and_markitdown_suggestion() -> None:
    assert is_html_content_type("application/xhtml+xml; charset=utf-8") is True
    assert is_html_content_type("application/pdf") is False
    fake = FetchStub(response(200, b"%PDF", "application/pdf"))
    result = fetch_url("https://example.com/doc.pdf", fetch_impl=fake)
    assert result.ok is False
    assert result.error_type == "invalid_content_type"
    assert "markitdown" in result.error
