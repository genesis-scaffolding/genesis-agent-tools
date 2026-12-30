"""Typed, user-facing exceptions raised by the web subpackage."""
from __future__ import annotations

from my_extensions.utils.errors import MyExtensionsError


class WebError(MyExtensionsError):
    """Base class for all expected web-command failures."""


class WebConfigError(WebError):
    """Crawl4ai configuration is absent or invalid."""


class WebValidationError(WebError, ValueError):
    """A URL or other command value failed validation."""


class WebAuthError(WebError):
    """Crawl4ai rejected the configured credentials."""


class WebServerUnreachable(WebError):
    """Crawl4ai could not be reached and a fallback may be attempted."""


class WebUnexpectedResponseShape(WebError):
    """An upstream response was successful but did not match the expected API."""


class WebSearchError(WebError):
    """The ddgs search backend failed."""


__all__ = [
    "WebAuthError",
    "WebConfigError",
    "WebError",
    "WebSearchError",
    "WebServerUnreachable",
    "WebUnexpectedResponseShape",
    "WebValidationError",
]
