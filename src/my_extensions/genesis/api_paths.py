"""The API version prefix for the genesis REST API.

One constant, one helper. Every path the extension sends goes through
:func:`api_path`, so the version lives in exactly one place and a
literal edit can never miss a call site.

The prefix is **not** folded into the configured ``api_host``: the stored
host is also the UI host base and is printed by ``genesis auth status``
/ ``genesis config``, so it stays a bare ``http://host:port``.
"""

from __future__ import annotations


#: The version prefix every genesis REST path carries.
API_PREFIX = "/api/v1"


def api_path(path: str) -> str:
    """Return ``path`` under the API version prefix.

    Idempotent: a path that already carries the prefix is returned
    unchanged, so the prefix can never be doubled.
    """
    if path == API_PREFIX or path.startswith(API_PREFIX + "/"):
        return path
    return f"{API_PREFIX}{path}"


def strip_api_prefix(host: str) -> str:
    """Return ``host`` without a trailing API version prefix.

    Defensive: a hand-edited token file may carry the prefix inside the
    configured host (``http://p3:8765/api/v1``). Stripping it keeps the
    prefix applied exactly once.
    """
    cleaned = host.rstrip("/")
    if cleaned.endswith(API_PREFIX):
        return cleaned[: -len(API_PREFIX)]
    return cleaned
