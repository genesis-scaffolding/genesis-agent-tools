"""Pure URL validation and redirect-downgrade detection."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence
from urllib.parse import urlparse

_ALLOWED_PROTOCOLS = {"http", "https"}


class UrlValue(str):
    """String URL with the useful fields exposed by the JavaScript ``URL`` type."""

    @property
    def protocol(self) -> str:
        return urlparse(self).scheme

    @property
    def host(self) -> str:
        return urlparse(self).hostname or ""

    @property
    def hostname(self) -> str:
        return urlparse(self).hostname or ""


@dataclass(frozen=True)
class UrlOk:
    ok: bool
    url: UrlValue

    @property
    def protocol(self) -> str:
        """TS-compatible alias for :attr:`urllib.parse.ParseResult.scheme`."""
        return urlparse(self.url).scheme

    @property
    def host(self) -> str:
        """TS-compatible alias for the parsed hostname."""
        return urlparse(self.url).hostname or ""

    def __getattr__(self, name: str):
        """Expose additional parse fields for TS-style callers."""
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        return getattr(urlparse(self.url), name)


@dataclass(frozen=True)
class UrlError:
    ok: bool
    error: str
    error_type: str

    @property
    def errorType(self) -> str:  # noqa: N802 — mirrors the TS field name.
        return self.error_type


def validate_url(value: object) -> UrlOk | UrlError:
    """Validate a trimmed HTTP(S) URL and normalize it as a string."""
    if not isinstance(value, str) or not value.strip():
        return UrlError(False, "URL is empty", "invalid_url")
    candidate = value.strip()
    parsed = urlparse(candidate)
    if not parsed.scheme:
        return UrlError(False, f"Invalid URL: {value}", "invalid_url")
    if parsed.scheme.lower() not in _ALLOWED_PROTOCOLS:
        return UrlError(
            False,
            f"Unsupported URL protocol: {parsed.scheme or '(missing)'} "
            "(only http and https are allowed)",
            "invalid_url",
        )
    if not parsed.netloc:
        return UrlError(False, f"Invalid URL: {value}", "invalid_url")
    return UrlOk(True, UrlValue(candidate))


def is_downgrade(chain: Sequence[object]) -> bool:
    """Return true when a redirect chain starts at HTTPS and ends at HTTP."""
    if len(chain) < 2:
        return False
    try:
        first = urlparse(str(chain[0]))
        last = urlparse(str(chain[-1]))
    except ValueError:
        return False
    return first.scheme.lower() == "https" and last.scheme.lower() == "http"


isDowngrade = is_downgrade
validateUrl = validate_url

__all__ = [
    "UrlError",
    "UrlValue",
    "UrlOk",
    "isDowngrade",
    "is_downgrade",
    "validateUrl",
    "validate_url",
]
