"""HTTP helpers shared between subpackages.

The original genesis code uses ``httpx`` directly with a hand-rolled
``_HttpPost`` callable. The arxiv and youtube-transcript extensions
needed the same wrapper. This module centralises the polite-fetch
behaviour so every subpackage that talks to a third-party service goes
through one tested surface.

Design points:

- The fetch function is **injectable** (``fetch_impl=httpx.get`` by
  default). Tests pass a stub that returns canned ``httpx.Response``
  objects — no monkey-patching, no real network.
- ``polite_fetch`` retries on transient errors (timeout, 5xx) and
  honours an optional inter-request delay (the arxiv throttle
  re-implemented the same idea inline; now everyone shares this one).
- ``DEFAULT_USER_AGENT`` carries the package name + version so we look
  like a real client when talking to e.g. arxiv's API (which asks
  polite clients to identify themselves).
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Optional

import httpx

DEFAULT_USER_AGENT = "my-extensions/0.1 (+https://github.com/genesis-scaffolding/genesis-agent-tools)"

# HTTP status codes we treat as transient and worth retrying.
_RETRYABLE_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})


@dataclass(frozen=True)
class FetchResult:
    """Light wrapper so callers don't need to depend on httpx.Response.

    Fields:
        status_code: HTTP status
        body: parsed JSON dict/list, or raw text if ``as_json`` was False
        raw: the original httpx.Response (for headers, request, etc.)
    """

    status_code: int
    body: Any
    raw: httpx.Response


def polite_fetch(
    url: str,
    *,
    method: str = "GET",
    fetch_impl: Optional[Callable[..., httpx.Response]] = None,
    headers: Optional[Mapping[str, str]] = None,
    params: Optional[Mapping[str, Any]] = None,
    json_body: Any = None,
    data: Any = None,
    timeout: float = 30.0,
    user_agent: str = DEFAULT_USER_AGENT,
    min_interval_ms: int = 0,
    max_retries: int = 2,
    backoff_base: float = 1.0,
    as_json: bool = True,
) -> FetchResult:
    """Fetch with retries, optional inter-request throttle, JSON parsing.

    Args:
        url: target URL.
        method: HTTP method (default GET).
        fetch_impl: test seam — defaults to ``httpx.request``. Must accept
            the same kwargs as ``httpx.request`` and return an
            ``httpx.Response``.
        headers: extra headers; ``User-Agent`` is merged in last so the
            caller can't accidentally drop it.
        params: query parameters.
        json_body: JSON body (sets Content-Type automatically).
        data: form-encoded body.
        timeout: per-request timeout in seconds.
        user_agent: UA header value. Defaults to the package UA.
        min_interval_ms: minimum gap between successive ``polite_fetch``
            calls in this process. arxiv sets 3000 ms here. 0 disables.
        max_retries: retries on retryable status codes (default 2).
        backoff_base: seconds for exponential backoff between retries
            (so backoff is ``backoff_base * 2**attempt``).
        as_json: when True (default), parse the response body as JSON
            and return it as ``body``. When False, ``body`` is the raw
            text.
    """
    impl = fetch_impl or httpx.request
    merged_headers = dict(headers or {})
    merged_headers.setdefault("User-Agent", user_agent)

    last_exc: Optional[Exception] = None
    last_resp: Optional[httpx.Response] = None

    for attempt in range(max_retries + 1):
        if min_interval_ms > 0:
            _enforce_interval(min_interval_ms)
        try:
            resp = impl(
                method,
                url,
                headers=merged_headers,
                params=params,
                json=json_body,
                data=data,
                timeout=timeout,
            )
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            last_exc = exc
            if attempt == max_retries:
                break
            time.sleep(backoff_base * (2 ** attempt))
            continue

        if resp.status_code in _RETRYABLE_STATUSES:
            last_resp = resp
            if attempt == max_retries:
                break
            time.sleep(backoff_base * (2 ** attempt))
            continue

        # Success path: status not retryable.
        body: Any
        if as_json:
            try:
                body = resp.json()
            except (ValueError, json.JSONDecodeError):
                body = resp.text
        else:
            body = resp.text
        return FetchResult(status_code=resp.status_code, body=body, raw=resp)

    # All retries exhausted.
    if last_resp is not None:
        return FetchResult(
            status_code=last_resp.status_code, body=last_resp.text, raw=last_resp,
        )
    assert last_exc is not None
    raise last_exc


# ---------------------------------------------------------------------------
# Internal throttle state (shared across polite_fetch callers)
# ---------------------------------------------------------------------------

_last_call_at = 0.0


def _enforce_interval(min_interval_ms: int) -> None:
    """Sleep until ``min_interval_ms`` have passed since the last call."""
    global _last_call_at
    now = time.monotonic()
    wait_ms = min_interval_ms - (now - _last_call_at) * 1000
    if wait_ms > 0:
        time.sleep(wait_ms / 1000)
    _last_call_at = time.monotonic()


def enforce_throttle(min_interval_ms: int) -> int:
    """Sleep until ``min_interval_ms`` have elapsed since the previous
    ``polite_fetch`` (or :func:`enforce_throttle`) call.

    Public version of :func:`_enforce_interval`. Use this when you need
    the throttle but want to handle the HTTP request yourself — for
    example, when streaming a large response body with
    ``httpx.stream()`` that :func:`polite_fetch` can't accommodate.

    Returns the number of milliseconds actually waited (0 on the first
    call, or when ``min_interval_ms <= 0``).
    """
    if min_interval_ms <= 0:
        return 0
    start = time.monotonic() * 1000
    _enforce_interval(min_interval_ms)
    end = time.monotonic() * 1000
    return int(end - start)


def reset_throttle_for_tests() -> None:
    """Clear the global throttle. Used by unit tests only."""
    global _last_call_at
    _last_call_at = 0.0


# ---------------------------------------------------------------------------
# Convenience for callers that want a simple "raise on non-2xx" path
# ---------------------------------------------------------------------------


def polite_fetch_json(
    url: str,
    *,
    method: str = "GET",
    fetch_impl: Optional[Callable[..., httpx.Response]] = None,
    expected_status: Iterable[int] = (200, 201, 204),
    **kwargs: Any,
) -> FetchResult:
    """Like ``polite_fetch`` but raises ``httpx.HTTPStatusError`` on a
    status not in ``expected_status``."""
    result = polite_fetch(url, method=method, fetch_impl=fetch_impl, **kwargs)
    if result.status_code not in expected_status:
        result.raw.raise_for_status()
    return result
