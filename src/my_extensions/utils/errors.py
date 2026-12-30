"""Common exception types shared between subpackages.

Several subpackages hit the same error conditions:

- "Not configured" — user hasn't run the auth flow yet
- "Auth required" — tokens are missing or expired and can't be refreshed
- "Rate limited" — the upstream service asked us to back off

Centralising the names lets the agent (and any future wrapper code)
catch one exception class per failure mode rather than re-implementing
per-subpackage exception hierarchies.
"""
from __future__ import annotations


class MyExtensionsError(Exception):
    """Base class for all my-extensions exceptions."""


class NotConfiguredError(MyExtensionsError):
    """Raised when a subpackage hasn't been set up yet.

    Example: gmail tokens missing, or arxiv still waiting on first
    request. The error message should tell the user which command to
    run to fix it (typically ``<subpackage> auth login``).
    """


class AuthRequiredError(MyExtensionsError):
    """Raised when tokens are missing or refresh failed.

    Distinct from ``NotConfiguredError`` because the subpackage *is*
    configured but the user must re-authenticate (e.g. revoked token,
    expired refresh token).
    """


class RateLimitError(MyExtensionsError):
    """Upstream service asked us to back off.

    Carries an optional ``retry_after`` hint in seconds so callers can
    surface "try again in 30s" without parsing the upstream's response
    shape themselves.
    """

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class InputValidationError(MyExtensionsError, ValueError):
    """Raised when user-supplied input fails validation.

    Inherits from ``ValueError`` too so it behaves correctly under
    generic ``except ValueError`` blocks (matching Python's standard
    input-validation idioms).
    """


class InputError(MyExtensionsError):
    """Raised when a CLI input value can't be resolved.

    Typical causes: a file flag points at a missing or unreadable
    path, or two mutually exclusive input flags were given at once
    (e.g. both ``--prompt`` and ``--prompt-file``). The message is
    written to be printed as-is on one stderr line.
    """
