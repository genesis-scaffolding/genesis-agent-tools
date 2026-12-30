"""Bounded raw HTTP GET for `web fetch`."""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from email.message import Message
from typing import Callable

import httpx

from .errors import WebValidationError
from .url import is_downgrade, validate_url

FetcherFn = Callable[..., httpx.Response]

DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_TIMEOUT = 30.0
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


@dataclass(frozen=True)
class FetchOk:
    ok: bool
    url: str
    status: int
    content_type: str
    body: bytes
    bytes: int
    truncated: bool
    downgraded: bool


@dataclass(frozen=True)
class FetchError:
    ok: bool
    error: str
    error_type: str
    status: int = 0
    content_type: str = ""


def fetch_url(
    url: str,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    timeout: float = DEFAULT_TIMEOUT,
    headers: dict[str, str] | None = None,
    fetch: FetcherFn = httpx,
    fetch_impl: FetcherFn | None = None,
) -> FetchOk | FetchError:
    """GET raw bytes with a streaming cap and HTTPS downgrade refusal.

    In production the default ``httpx`` is used with a streaming context.
    Tests can inject any callable accepting URL, headers, timeout, and
    follow_redirects keywords.
    """
    checked = validate_url(url)
    if not checked.ok:
        raise WebValidationError(checked.error)
    if max_bytes < 0:
        raise WebValidationError("max-bytes cannot be negative.")
    if timeout <= 0:
        raise WebValidationError("timeout must be greater than zero.")
    impl = fetch_impl or fetch
    default_headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    headers = {**default_headers, **(headers or {})}
    try:
        if impl is httpx:
            response_context = httpx.stream(
                "GET", checked.url, headers=headers, timeout=timeout, follow_redirects=True
            )
        else:
            response_context = nullcontext(
                _call(impl, "GET", checked.url, headers=headers, timeout=timeout, follow_redirects=True)
            )
        with response_context as response:
            status = response.status_code
            content_type = _content_type(response)
            if status >= 400:
                return FetchError(
                    ok=False,
                    error=f"HTTP {status} {response.reason_phrase}",
                    error_type="http_error",
                    status=status,
                    content_type=content_type,
                )
            final_url = _response_url(response) or checked.url
            if is_downgrade((checked.url, final_url)):
                return FetchError(
                    ok=False,
                    error="Refused: HTTPS to HTTP redirect detected",
                    error_type="downgrade",
                    status=status,
                    content_type=content_type,
                )
            if not is_html_content_type(content_type):
                return FetchError(
                    ok=False,
                    error=(
                        f"Non-HTML response (content-type: {content_type or '(missing)'}). "
                        "Use `markitdown convert` for PDF/DOCX/etc."
                    ),
                    error_type="invalid_content_type",
                    status=status,
                    content_type=content_type,
                )

            chunks: list[bytes] = []
            total = 0
            iterator_factory = getattr(response, "iter_bytes", None)
            if callable(iterator_factory):
                chunks_iter = iterator_factory()
                for chunk in chunks_iter:
                    total += len(chunk)
                    if max_bytes and total > max_bytes:
                        return FetchError(
                            ok=False,
                            error=f"Response body exceeded {max_bytes} bytes",
                            error_type="too_large",
                            status=status,
                            content_type=content_type,
                        )
                    chunks.append(chunk)
            else:
                content = bytes(getattr(response, "content", b""))
                total = len(content)
                if max_bytes and total > max_bytes:
                    return FetchError(
                        ok=False,
                        error=f"Response body exceeded {max_bytes} bytes",
                        error_type="too_large",
                        status=status,
                        content_type=content_type,
                    )
                chunks.append(content)
            body = b"".join(chunks)
            return FetchOk(
                ok=True,
                url=final_url,
                status=status,
                content_type=content_type,
                body=body,
                bytes=len(body),
                truncated=False,
                downgraded=False,
            )
    except httpx.TimeoutException as exc:
        return FetchError(ok=False, error=f"Request timed out: {exc}", error_type="timeout")
    except (httpx.HTTPError, ConnectionError, TimeoutError, OSError) as exc:
        return FetchError(ok=False, error=str(exc) or type(exc).__name__, error_type="network")


def is_html_content_type(content_type: str) -> bool:
    """Return true for HTML/XHTML media types (parameters are tolerated)."""
    media_type = _media_type(content_type).lower()
    return media_type in {"text/html", "application/xhtml+xml"}


def _content_type(response: httpx.Response) -> str:
    value = response.headers.get("content-type", "")
    return value if isinstance(value, str) else ""


def _media_type(content_type: str) -> str:
    message = Message()
    message["content-type"] = content_type
    return message.get_content_type().lower()


def _response_url(response: httpx.Response) -> str:
    value = getattr(response, "url", "")
    if isinstance(value, str) and value:
        return value
    request = getattr(response, "request", None)
    url = getattr(request, "url", None)
    return str(url) if url is not None else ""


def _call(impl, method: str, url: str, **kwargs) -> httpx.Response:
    operation = getattr(impl, method.lower(), None)
    if callable(operation):
        return operation(url, **kwargs)
    return impl(url, method=method, **kwargs)


fetch_raw = fetch_url
fetch_page = fetch_url
isHtmlContentType = is_html_content_type
FetchPageOk = FetchOk
FetchPageFail = FetchError
FetchPageResult = FetchOk | FetchError


__all__ = [
    "DEFAULT_MAX_BYTES",
    "DEFAULT_TIMEOUT",
    "FetchError",
    "FetchOk",
    "FetchPageFail",
    "FetchPageOk",
    "FetchPageResult",
    "FetcherFn",
    "fetch_page",
    "fetch_raw",
    "fetch_url",
    "isHtmlContentType",
    "is_html_content_type",
]
