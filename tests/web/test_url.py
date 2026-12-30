"""Pure URL behavior ported from the TS web-fetch extension."""
from __future__ import annotations

from my_extensions.web.url import validate_url


def test_url_rejects_empty() -> None:
    result = validate_url("   ")
    assert result.ok is False
    assert result.error_type == "invalid_url"


def test_url_rejects_non_string() -> None:
    result = validate_url(123)  # type: ignore[arg-type]
    assert result.ok is False
    assert result.error == "URL is empty"


def test_url_rejects_unparseable() -> None:
    result = validate_url("not a url at all")
    assert result.ok is False
    assert "Invalid URL" in result.error


def test_url_rejects_wrong_protocol() -> None:
    result = validate_url("file:///etc/passwd")
    assert result.ok is False
    assert "Unsupported URL protocol" in result.error


def test_url_accepts_http() -> None:
    result = validate_url("  http://example.com/path?q=1  ")
    assert result.ok is True
    assert result.url == "http://example.com/path?q=1"


def test_url_accepts_https() -> None:
    result = validate_url("https://Example.COM/docs")
    assert result.ok is True
    assert result.url == "https://Example.COM/docs"
