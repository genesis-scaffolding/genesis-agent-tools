"""Tests for the crawl4ai screenshot client."""
from __future__ import annotations

import base64
from datetime import datetime
from zoneinfo import ZoneInfo
import binascii

import httpx

import my_extensions.utils.dates as dates_module
from my_extensions.web.config import CrawlConfig
from my_extensions.web.errors import WebAuthError, WebConfigError, WebServerUnreachable, WebUnexpectedResponseShape
from my_extensions.web.screenshot import PNG_MAGIC, capture_screenshot, default_screenshot_path


class Stub:
    def __init__(self, response: httpx.Response | None = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.requests: list[dict] = []

    def post(self, url: str, **kwargs):
        self.requests.append({"url": url, **kwargs})
        if self.error is not None:
            raise self.error
        assert self.response is not None
        return self.response


def screenshot_response(
    status: int = 200,
    screenshot: str | None = base64.b64encode(b"\x89PNG\r\n\x1a\nsmall").decode(),
) -> httpx.Response:
    try:
        size = len(base64.b64decode(screenshot or "invalid", validate=True))
    except (binascii.Error, ValueError):
        size = 0
    return httpx.Response(
        status,
        json={
            "success": True,
            "screenshot": screenshot,
            "artifact_id": "artifact-1",
            "url": "/artifacts/artifact-1",
            "mime": "image/png",
            "size": size,
        },
    )


def test_screenshot_200_writes_png(tmp_path) -> None:
    stub = Stub(screenshot_response())
    screenshot = capture_screenshot(
        "https://example.com",
        output=tmp_path / "page.png",
        config=CrawlConfig("http://crawl", "key"),
        fetch=stub,
    )
    assert screenshot.png == b"\x89PNG\r\n\x1a\nsmall"
    assert screenshot.viewport == "1080x600"
    assert stub.requests[0]["json"]["wait_for_images"] is False


def test_screenshot_no_config_hard_errors() -> None:
    try:
        capture_screenshot("https://example.com", config=None, fetch=Stub())
    except WebConfigError as exc:
        assert "config" in str(exc).lower()
    else:
        raise AssertionError("screenshot without config must fail")


def test_screenshot_server_down_hard_errors() -> None:
    request = httpx.Request("POST", "http://crawl/screenshot")
    stub = Stub(error=httpx.ConnectError("refused", request=request))
    try:
        capture_screenshot(
            "https://example.com",
            config=CrawlConfig("http://crawl", "key"),
            fetch=stub,
        )
    except WebServerUnreachable:
        pass
    else:
        raise AssertionError("server-down screenshot must hard-fail")


def test_screenshot_401_hard_errors() -> None:
    stub = Stub(screenshot_response(401, ""))
    try:
        capture_screenshot(
            "https://example.com",
            config=CrawlConfig("http://crawl", "bad"),
            fetch=stub,
        )
    except WebAuthError:
        pass
    else:
        raise AssertionError("401 screenshot must raise WebAuthError")


def test_screenshot_png_magic_validation() -> None:
    stub = Stub(screenshot_response(200, base64.b64encode(b"not png").decode()))
    try:
        capture_screenshot(
            "https://example.com",
            config=CrawlConfig("http://crawl", "key"),
            fetch=stub,
        )
    except WebUnexpectedResponseShape as exc:
        assert "PNG" in str(exc)
    else:
        raise AssertionError("invalid PNG magic must fail")


def test_default_screenshot_path_uses_local_time(tmp_path, monkeypatch) -> None:
    """The stamp is the local wall-clock reading of the instant.

    ``TZ`` is pinned so the expectation does not depend on the machine's
    own timezone.
    """
    monkeypatch.setenv("TZ", "Australia/Adelaide")
    path = default_screenshot_path(
        "https://example.com/path",
        cwd=tmp_path,
        now=datetime(2026, 9, 10, 14, 49, tzinfo=ZoneInfo("Australia/Adelaide")),
    )
    assert path.name == "example.com-20260910-144900.png"


def test_default_screenshot_path_uses_dst_rules_for_other_period(tmp_path, monkeypatch) -> None:
    """Regression: a July instant (ACST) must not be shifted by an hour.

    July and September sit in different DST periods of the same zone; a
    resolver that snapshots the current offset would add or drop an hour
    for one of them.
    """
    monkeypatch.setenv("TZ", "Australia/Adelaide")
    july = default_screenshot_path(
        "https://example.com/path",
        cwd=tmp_path,
        now=datetime(2026, 7, 10, 14, 49, tzinfo=ZoneInfo("Australia/Adelaide")),
    )
    assert july.name == "example.com-20260710-144900.png"

    february = default_screenshot_path(
        "https://example.com/path",
        cwd=tmp_path,
        now=datetime(2026, 2, 10, 14, 49, tzinfo=ZoneInfo("Australia/Adelaide")),
    )
    assert february.name == "example.com-20260210-144900.png"


def test_default_screenshot_path_uses_system_zone_without_tz_env(tmp_path, monkeypatch) -> None:
    """With no ``TZ`` set, the system zone must still carry DST rules."""
    zone_root = tmp_path / "zoneinfo" / "Australia" / "Adelaide"
    zone_root.parent.mkdir(parents=True, exist_ok=True)
    zone_root.write_text("fake zone data")
    localtime = tmp_path / "localtime"
    localtime.symlink_to(zone_root)

    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(dates_module, "_LOCALTIME_PATH", str(localtime))
    monkeypatch.setattr(dates_module, "_TIMEZONE_PATH", str(tmp_path / "no-timezone"))

    path = default_screenshot_path(
        "https://example.com/path",
        cwd=tmp_path,
        now=datetime(2026, 7, 10, 14, 49, tzinfo=ZoneInfo("Australia/Adelaide")),
    )
    assert path.name == "example.com-20260710-144900.png"


def test_screenshot_explicit_output_writes_bytes(tmp_path) -> None:
    output = tmp_path / "out" / "page.png"
    capture_screenshot(
        "https://example.com",
        output=output,
        config=CrawlConfig("http://crawl", "key"),
        fetch=Stub(screenshot_response()),
    )
    assert output.read_bytes().startswith(PNG_MAGIC)
