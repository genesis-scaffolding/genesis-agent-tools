"""Tests for crawl4ai /md and ddgs fallback behavior."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from my_extensions.web.config import CrawlConfig, resolve_config
from my_extensions.web.errors import WebAuthError, WebServerUnreachable, WebUnexpectedResponseShape, WebValidationError
from my_extensions.web.extract import (
    build_spill_hint,
    build_spill_notice,
    build_wrapped_page,
    extract_page,
    make_crawl_client,
    make_spill_filename,
    spill_markdown,
)


class FakeDDGS:
    def __init__(self, content: str = "# Example\n\nHello world") -> None:
        self.content = content
        self.urls: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def extract(self, url: str, *, fmt: str):
        self.urls.append(url)
        return {"url": url, "content": self.content}


class FakeCrawl:
    def __init__(self, content: str = "# Example\n\nHello") -> None:
        self.requests: list[tuple[str, dict]] = []
        self._content = content

    def post(self, url: str, **kwargs):
        self.requests.append((url, kwargs))
        payload = {
            "url": "https://example.com",
            "filter": "fit",
            "query": None,
            "cache": "0",
            "markdown": self._content,
        }
        return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    def get(self, url: str, **kwargs):
        self.requests.append((url, kwargs))
        return httpx.Response(200, json={"status": "ok"}, request=httpx.Request("GET", url))


def fixed_spill_now() -> datetime:
    return datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def fixed_now() -> datetime:
    return datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


fixed_spill_now = fixed_now


def test_extract_crawl4ai_200_happy() -> None:
    fake = FakeCrawl()
    result = extract_page(
        "https://example.com",
        config=CrawlConfig("http://crawl", "key"),
        fetch=fake,
        now=fixed_now,
    )
    assert result.extractor == "crawl4ai"
    assert result.content == "# Example\n\nHello"
    tz = ZoneInfo("Australia/Adelaide")
    result_with_local = extract_page(
        "https://example.com",
        config=CrawlConfig("http://crawl", "key"),
        fetch=FakeCrawl(),
        now=fixed_now,
        tz=tz,
    )
    assert result_with_local.fetched_at == "2026-01-02T13:34:05+10:30 ACDT"
    assert "fetched_at=\"2026-01-02T13:34:05+10:30 ACDT\"" in build_wrapped_page(result_with_local)
    assert "BEGIN UNTRUSTED CONTENT" in build_wrapped_page(result)


def test_extract_cache_flag_is_c_body_revision() -> None:
    fake = FakeCrawl()
    extract_page("https://example.com", config=CrawlConfig("http://crawl", "key"), fetch=fake, cache=True)
    assert fake.requests[0][1]["json"]["c"] == "1"


def test_make_crawl_client_health_uses_public_health_endpoint() -> None:
    fake = FakeCrawl()
    crawl, health = make_crawl_client(CrawlConfig("http://crawl", "key"), fetch=fake)
    assert crawl("https://example.com").filter == "fit"
    assert health() is True
    assert fake.requests[-1][0] == "http://crawl/health"


def test_extract_401_is_auth_error() -> None:
    class Unauthorized(FakeCrawl):
        def post(self, url: str, **kwargs):
            return httpx.Response(401, request=httpx.Request("POST", url))

    try:
        extract_page("https://example.com", config=CrawlConfig("http://crawl", "bad"), fetch=Unauthorized())
    except WebAuthError:
        pass
    else:
        raise AssertionError("401 must raise WebAuthError")


def test_extract_422_is_validation_error() -> None:
    class BadBody(FakeCrawl):
        def post(self, url: str, **kwargs):
            return httpx.Response(422, json={"detail": "bad body"}, request=httpx.Request("POST", url))

    try:
        extract_page("https://example.com", config=CrawlConfig("http://crawl", "key"), fetch=BadBody())
    except WebValidationError as exc:
        assert "bad body" in str(exc)
    else:
        raise AssertionError("422 must raise WebValidationError")


def test_extract_5xx_falls_back_to_ddgs() -> None:
    class Down(FakeCrawl):
        def post(self, url: str, **kwargs):
            return httpx.Response(503, json={"detail": "down"}, request=httpx.Request("POST", url))

    ddgs = FakeDDGS()
    result = extract_page(
        "https://example.com",
        config=CrawlConfig("http://crawl", "key"),
        fetch=Down(),
        ddgs_factory=lambda: ddgs,
    )
    assert result.extractor == "ddgs"
    assert result.fallback is True
    assert ddgs.urls == ["https://example.com"]


def test_extract_connection_error_falls_back_to_ddgs() -> None:
    class Unreachable(FakeCrawl):
        def post(self, url: str, **kwargs):
            raise httpx.ConnectError("refused", request=httpx.Request("POST", url))

    result = extract_page(
        "https://example.com",
        config=CrawlConfig("http://crawl", "key"),
        fetch=Unreachable(),
        ddgs_factory=lambda: FakeDDGS(),
    )
    assert result.extractor == "ddgs"


def test_extract_ddgs_fallback_empty_content_errors() -> None:
    ddgs = FakeDDGS("")
    try:
        extract_page("https://example.com", ddgs_factory=lambda: ddgs)
    except WebUnexpectedResponseShape as exc:
        assert "empty" in str(exc)
    else:
        raise AssertionError("empty ddgs content must error")


def test_extract_no_config_goes_straight_to_ddgs(monkeypatch) -> None:
    monkeypatch.delenv("WEB_CRAWL_SERVER", raising=False)
    monkeypatch.delenv("WEB_CRAWL_API_KEY", raising=False)
    assert resolve_config(".") is None
    ddgs = FakeDDGS()
    result = extract_page("https://example.com", ddgs_factory=lambda: ddgs)
    assert result.extractor == "ddgs"
    assert result.fallback is False


# ---------------------------------------------------------------------------
# Spillover
# ---------------------------------------------------------------------------


def test_make_spill_filename_is_hash_only_and_deterministic() -> None:
    a = make_spill_filename("https://example.com/a", now=fixed_spill_now)
    b = make_spill_filename("https://example.com/a", now=fixed_spill_now)
    c = make_spill_filename("https://example.com/b", now=fixed_spill_now)
    assert a == b
    assert a != c
    # Hash-only — no timestamp prefix.
    assert a == "2dce0a4c.md"  # sha256("https://example.com/a")[:8] + ".md"
    assert a.endswith(".md")
    assert len(a) == len("abcdef12.md")
    # The timestamp argument is now ignored; same URL → same name.
    assert make_spill_filename("https://example.com/a") == a


def test_spill_markdown_writes_file_with_header_and_mode(tmp_path) -> None:
    target = spill_markdown(
        "Hello\n",
        url="https://example.com/x",
        fmt="fit",
        extractor="crawl4ai",
        spill_dir=tmp_path,
        now=fixed_spill_now,
    )
    assert target.parent == tmp_path
    # Filename is hash-only — no timestamp.
    assert target.name == "54cef8f4.md"
    assert target.exists()
    assert target.stat().st_mode & 0o777 == 0o600
    body = target.read_text(encoding="utf-8")
    assert "<!-- web read spill file" in body
    assert "source_url: https://example.com/x" in body
    assert "extractor:  crawl4ai" in body
    assert body.endswith("Hello\n")
    # Directory mode (best-effort; tmpfs supports chmod on Linux).
    assert (tmp_path.stat().st_mode & 0o777) == 0o700


def test_spill_markdown_creates_missing_dir(tmp_path) -> None:
    nested = tmp_path / "deep" / "spill"
    target = spill_markdown(
        "x",
        url="https://example.com",
        fmt="fit",
        extractor="crawl4ai",
        spill_dir=nested,
        now=fixed_spill_now,
    )
    assert nested.is_dir()
    assert target.exists()


def test_build_spill_notice_is_data_only_no_instructions() -> None:
    """The notice sits inside <external_content> trust=untrusted — facts only."""
    notice = build_spill_notice(
        spill_path="/tmp/crawl/abc.md",
        spill_bytes=12345,
        spill_threshold=300_000,
        original_bytes=269_419,
        url="https://example.com",
        extractor="crawl4ai",
        fmt="fit",
    )
    # Facts that must be present.
    assert "sanitized bytes: 269419" in notice
    assert "spill threshold: 300000" in notice
    assert "file size:       12345" in notice
    assert "/tmp/crawl/abc.md" in notice
    assert "extractor: crawl4ai" in notice
    assert "format:    fit" in notice
    # Instructions must NOT be in the fence body — they'd be ignored.
    forbidden = [
        "grep",
        "sed -n",
        "do not paste",
        "read this file",
        "use `",
    ]
    for token in forbidden:
        assert token.lower() not in notice.lower(), (
            f"build_spill_notice contains instructions ({token!r}); "
            "those belong in build_spill_hint, outside the fence."
        )


def test_build_spill_hint_lives_outside_the_fence() -> None:
    """The hint carries the how-to-read guidance as a trusted instruction."""
    hint = build_spill_hint(
        spill_path="/tmp/crawl/abc.md",
        spill_bytes=12345,
    )
    assert "/tmp/crawl/abc.md" in hint
    assert "12345 bytes" in hint
    # These are the runtime's instructions to the agent.
    assert "do not paste" in hint.lower()
    assert "grep" in hint
    assert "sed -n" in hint
    # Marked as a trusted runtime instruction so an attentive agent treats it as such.
    assert "trusted" in hint.lower()


def test_extract_spills_when_over_threshold(tmp_path) -> None:
    big = "x" * 400_000
    fake = FakeCrawl(content=big)
    result = extract_page(
        "https://example.com/long",
        config=CrawlConfig("http://crawl", "key"),
        fetch=fake,
        spill_dir=tmp_path,
        spill_now=fixed_spill_now,
    )
    assert result.spilled is True
    assert result.truncated is False
    assert result.spill_path is not None
    spill_file = Path(result.spill_path)
    assert spill_file.exists()
    assert spill_file.parent == tmp_path
    # Spill file content equals the sanitized markdown.
    assert "x" * 100 in spill_file.read_text(encoding="utf-8")
    # Rendered content is the in-fence data body — facts only, no instructions.
    assert "[content spilled to file" in result.content
    assert "400000" in result.content
    # The fence body must NOT carry how-to instructions (those live outside).
    for token in ("grep", "sed -n", "do not paste"):
        assert token not in result.content.lower(), (
            f"fence body contains {token!r}; instructions belong outside the fence"
        )
    # The fence's bytes attribute reflects the file size, not the notice length.
    wrapped = build_wrapped_page(result)
    assert "bytes=" in wrapped
    # The wrap should report the actual file size.
    import re as _re
    match = _re.search(r'bytes="(\d+)"', wrapped)
    assert match is not None
    assert int(match.group(1)) == result.spill_bytes


def test_extract_inline_when_under_spill_threshold(tmp_path) -> None:
    fake = FakeCrawl(content="short content")
    result = extract_page(
        "https://example.com/short",
        config=CrawlConfig("http://crawl", "key"),
        fetch=fake,
        spill_dir=tmp_path,
    )
    assert result.spilled is False
    assert result.spill_path is None
    assert result.spill_bytes == 0
    # No spill files should have been written.
    assert list(tmp_path.iterdir()) == []
    # Original content is inlined.
    assert result.content == "short content"


def test_extract_spill_threshold_zero_never_spills(tmp_path) -> None:
    """With --spill-threshold 0 the cap (max_bytes) is the only limit."""
    big = "y" * 5_000
    fake = FakeCrawl(content=big)
    result = extract_page(
        "https://example.com/mid",
        config=CrawlConfig("http://crawl", "key"),
        fetch=fake,
        max_bytes=2_000,
        spill_threshold=0,
        spill_dir=tmp_path,
    )
    assert result.spilled is False
    assert result.truncated is True
    assert list(tmp_path.iterdir()) == []
    assert "[... truncated at 2000 bytes" in result.content


def test_extract_max_bytes_zero_does_not_suppress_spill(tmp_path) -> None:
    """--max-bytes 0 is the user opt-out from the cap; spillover still fires."""
    big = "z" * 400_000
    fake = FakeCrawl(content=big)
    result = extract_page(
        "https://example.com/big",
        config=CrawlConfig("http://crawl", "key"),
        fetch=fake,
        max_bytes=0,
        spill_dir=tmp_path,
        spill_now=fixed_spill_now,
    )
    assert result.spilled is True
    assert result.truncated is False
    assert Path(result.spill_path).exists()


def test_extract_spill_threshold_negative_is_validation_error() -> None:
    try:
        extract_page(
            "https://example.com",
            config=CrawlConfig("http://crawl", "key"),
            fetch=FakeCrawl(),
            spill_threshold=-1,
        )
    except WebValidationError as exc:
        assert "spill-threshold" in str(exc)
    else:
        raise AssertionError("negative spill threshold must error")


def test_extract_original_bytes_is_always_populated(tmp_path) -> None:
    fake = FakeCrawl(content="a" * 1000)
    result = extract_page(
        "https://example.com/sized",
        config=CrawlConfig("http://crawl", "key"),
        fetch=fake,
        spill_dir=tmp_path,
    )
    assert result.original_bytes == len(b"a" * 1000)
    assert result.bytes == result.original_bytes
