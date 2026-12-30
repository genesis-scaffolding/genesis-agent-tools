"""crawl4ai screenshot client and PNG file handling."""
from __future__ import annotations

import base64
import binascii
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from .config import CrawlConfig
from .errors import (
    WebAuthError,
    WebConfigError,
    WebServerUnreachable,
    WebUnexpectedResponseShape,
    WebValidationError,
)
from .extract import FetcherFn, auth_headers
from ..utils.dates import resolve_local_timezone
from .paths import resolve_web_paths
from .url import validate_url


PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class Screenshot:
    url: str
    artifact_id: str
    mime: str
    size: int
    png: bytes
    elapsed: float
    viewport: str = "1080x600"
    wait: float = 2.0
    wait_for_images: bool = False


def capture_screenshot(
    url: str,
    *,
    wait: float = 2.0,
    wait_for_images: bool = False,
    output: str | Path | None = None,
    config: CrawlConfig | None = None,
    fetch: FetcherFn = httpx,
) -> Screenshot:
    """Capture a PNG from crawl4ai; ddgs is never used as a fallback."""
    checked = validate_url(url)
    if not checked.ok:
        raise WebValidationError(checked.error)
    if config is None:
        raise WebConfigError(
            "No crawl4ai config — `web screenshot` requires `web config set` "
            "or WEB_CRAWL_SERVER and WEB_CRAWL_API_KEY."
        )
    if wait < 0:
        raise WebValidationError("wait cannot be negative.")
    started = time.monotonic()
    server = config.server.rstrip("/")
    headers = auth_headers(config)
    try:
        response = fetch.post(
            f"{server}/screenshot",
            json={
                "url": checked.url,
                "screenshot_wait_for": wait,
                "wait_for_images": wait_for_images,
            },
            headers=headers,
            timeout=config.timeout,
        )
    except (httpx.HTTPError, ConnectionError, TimeoutError, OSError) as exc:
        raise WebServerUnreachable(f"Could not reach crawl4ai screenshot endpoint: {exc}") from exc

    if response.status_code in {401, 403}:
        raise WebAuthError("crawl4ai authentication failed (HTTP %d)." % response.status_code)
    if response.status_code == 422:
        raise WebValidationError("crawl4ai rejected screenshot request.")
    if response.status_code >= 500:
        detail = _error_detail(response)
        raise WebServerUnreachable(
            f"crawl4ai screenshot endpoint returned HTTP {response.status_code}: {detail}"
        )
    if response.status_code < 200 or response.status_code >= 300:
        raise WebUnexpectedResponseShape(
            "crawl4ai screenshot endpoint returned unexpected HTTP %d." % response.status_code
        )
    try:
        raw = response.json()
    except (ValueError, TypeError) as exc:
        raise WebUnexpectedResponseShape("crawl4ai screenshot endpoint returned invalid JSON.") from exc
    if not isinstance(raw, dict):
        raise WebUnexpectedResponseShape("crawl4ai screenshot response is not an object.")
    encoded = raw.get("screenshot")
    artifact_id = raw.get("artifact_id")
    mime = raw.get("mime")
    reported_size = raw.get("size")
    if not isinstance(encoded, str) or not encoded:
        raise WebUnexpectedResponseShape("crawl4ai screenshot response omitted PNG base64 data.")
    if not isinstance(artifact_id, str) or not artifact_id:
        raise WebUnexpectedResponseShape("crawl4ai screenshot response omitted artifact_id.")
    if mime not in {"image/png", "image/png; charset=binary"}:
        raise WebUnexpectedResponseShape(f"Unexpected screenshot MIME type: {mime!r}.")
    try:
        png = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise WebUnexpectedResponseShape("crawl4ai screenshot base64 data is invalid.") from exc
    if not png.startswith(PNG_MAGIC):
        raise WebUnexpectedResponseShape("crawl4ai screenshot data is not a PNG.")
    if isinstance(reported_size, int) and reported_size != len(png):
        raise WebUnexpectedResponseShape("crawl4ai screenshot size does not match decoded PNG bytes.")

    destination = Path(output) if output is not None else default_screenshot_path(checked.url)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(png)
    return Screenshot(
        url=checked.url,
        artifact_id=artifact_id,
        mime=mime,
        size=len(png),
        png=png,
        elapsed=time.monotonic() - started,
        wait=wait,
        wait_for_images=wait_for_images,
    )


def default_screenshot_path(
    url: str,
    *,
    cwd: str | Path = ".",
    now: datetime | None = None,
) -> Path:
    """Build the default sanitized-domain/local-time screenshot path.

    The compact filename omits the timezone abbreviation by design, but it is
    generated from the process's local clock rather than UTC.
    """
    parsed = urlparse(url)
    domain = parsed.hostname or "web"
    domain = re.sub(r"[^A-Za-z0-9._-]", "-", domain).strip(".-") or "web"
    target_tz = resolve_local_timezone()
    stamp = (now or datetime.now(target_tz)).astimezone(target_tz).strftime("%Y%m%d-%H%M%S")
    return resolve_web_paths(cwd).screenshot_dir / f"{domain}-{stamp}.png"


def screenshot_dict(screenshot: Screenshot) -> dict[str, Any]:
    """Return JSON-safe screenshot metadata."""
    return {
        "url": screenshot.url,
        "artifact_id": screenshot.artifact_id,
        "mime": screenshot.mime,
        "size": screenshot.size,
        "base64": base64.b64encode(screenshot.png).decode("ascii"),
        "viewport": screenshot.viewport,
        "wait": screenshot.wait,
        "wait_for_images": screenshot.wait_for_images,
        "elapsed": screenshot.elapsed,
    }


capture = capture_screenshot

__all__ = [
    "PNG_MAGIC",
    "Screenshot",
    "capture",
    "capture_screenshot",
    "default_screenshot_path",
    "screenshot_dict",
]
