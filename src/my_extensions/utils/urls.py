"""URL helpers shared by the CLIs that build deep links.

The deep links the ``genesis`` and ``gac`` CLIs hand out are made of
two halves with different owners:

* the **network location** — a configured full URL (``ui_host``),
  owned by the deployment and stored in the CLI's token file;
* the **path convention** — ``/journal/j-1`` (the genesis SPA) or
  ``/journal?uid=j-1`` (the gac UI) — owned by the service
  and mirrored in each subpackage's ``links.py`` module.

This module owns the join between the two. There is deliberately **no
port arithmetic** here: the base is used verbatim (minus a trailing
slash), so a deployment that moves from ``host:port`` to a domain name
keeps working without touching the CLI.
"""
from __future__ import annotations

from typing import Mapping, Optional
from urllib.parse import urlencode, urlparse


class InvalidBaseUrl(ValueError):
    """Raised when a configured base URL is not a usable http(s) URL."""


def normalize_base(url: str) -> str:
    """Validate a full http/https URL and strip its trailing slash.

    ``http://p3:3000/`` becomes ``http://p3:3000``; a base without a
    trailing slash is returned unchanged. Anything that is not a full
    http(s) URL (``p3:3000``, ``ftp://x``, ``""``) is rejected — the
    CLI shows the message and exits 1 rather than building a link that
    cannot be opened.
    """
    candidate = (url or "").strip()
    if not candidate:
        raise InvalidBaseUrl("the URL is empty")
    parsed = urlparse(candidate)
    if parsed.scheme not in ("http", "https"):
        raise InvalidBaseUrl(
            f"{url!r} is not an http(s) URL (e.g. http://localhost:3000)"
        )
    if not parsed.netloc:
        raise InvalidBaseUrl(
            f"{url!r} has no host (e.g. http://localhost:3000)"
        )
    if candidate.endswith("/"):
        candidate = candidate[:-1]
    return candidate


def join_url(
    base: str,
    path: str,
    query: Optional[Mapping[str, str]] = None,
) -> str:
    """Assemble ``base + path + query`` — the whole deep-link construction.

    The base is normalized (validated, trailing slash stripped), the
    path is appended with exactly one separating slash, and the query is
    percent-encoded. An empty query adds no ``?``.
    """
    if not path:
        suffix = ""
    elif path.startswith("/"):
        suffix = path
    else:
        suffix = f"/{path}"
    url = normalize_base(base) + suffix
    if query:
        url = f"{url}?{urlencode(query)}"
    return url


__all__ = ["InvalidBaseUrl", "join_url", "normalize_base"]
