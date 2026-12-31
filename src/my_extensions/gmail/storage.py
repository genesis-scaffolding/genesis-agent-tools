"""Persistent storage + OAuth token protocol for the Gmail subpackage.

Two layers live in this module:

1. **File I/O** — config and token JSON files under ``<cwd>/.pi/``
   when a workspace is addressed explicitly, else in the nearest
   ancestor whose ``.pi/`` already holds either file, else in the pi
   home (``$PI_CODING_AGENT_DIR``, else ``~/.pi/agent``).
   Both are written with mode 0o600 via
   :func:`my_extensions.utils.fs.write_json` so secrets don't leak
   into other-readable files.

2. **OAuth token protocol** — building the Google authorization URL,
   exchanging an authorization code for tokens, and refreshing
   access tokens. The Gmail API itself lives in :mod:`.client`; this
   module only handles the OAuth-server side of Google's token
   endpoints.

All HTTP-touching functions accept ``fetch_impl`` so unit tests can
stub the network without monkey-patching.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlencode

import httpx

from my_extensions.utils.fs import read_json, write_json
from my_extensions.utils.pi_paths import PI_DIR_NAME, resolve_pi_dir


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


CONFIG_FILENAME = "gmail-config.json"
TOKENS_FILENAME = "gmail-tokens.json"


@dataclass(frozen=True)
class StoragePaths:
    """Filesystem locations for config + tokens (one directory, pair-anchored)."""

    config_path: Path
    tokens_path: Path


def token_paths(cwd: Path | str | None = None) -> StoragePaths:
    """Return config + token paths for ``cwd``.

    ``cwd=None`` is the implicit case (no explicit ``--cwd``): the
    lookup walks up from the process working directory and the nearest
    ancestor whose ``.pi/`` already holds *either* file wins (so a
    half-configured workspace — config present, tokens deleted —
    re-authenticates locally instead of splitting config and tokens
    across two directories); when no ancestor has one, the pi home
    is used.

    An explicit ``cwd`` is a **hard pin**: both files live at
    ``<cwd>/.pi/`` and nowhere else — no walk up, no pi home.
    """
    if cwd is None:
        pi_dir = resolve_pi_dir(Path.cwd(), CONFIG_FILENAME, TOKENS_FILENAME)
    else:
        pi_dir = Path(cwd) / PI_DIR_NAME
    return StoragePaths(
        config_path=pi_dir / CONFIG_FILENAME,
        tokens_path=pi_dir / TOKENS_FILENAME,
    )


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GmailConfig:
    """OAuth client credentials. Persisted after the first successful
    auth so the user only has to enter them once per workspace.
    """

    client_id: str
    client_secret: str


class GmailOAuthError(RuntimeError):
    """Raised when Google's token endpoint rejects a request.

    Attributes:
        error_code: the OAuth ``error`` field (``invalid_grant``,
            ``invalid_client``, ``unauthorized_client``, …), or ``None``
            when the body carried no code.
        error_description: the human-readable ``error_description``.
        http_status: the HTTP status (400 for ``invalid_grant``).
        raw_body: the raw response text, truncated for diagnostics.
    """

    def __init__(
        self,
        message: str,
        *,
        error_code: Optional[str] = None,
        error_description: Optional[str] = None,
        http_status: int,
        raw_body: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.error_description = error_description
        self.http_status = http_status
        self.raw_body = raw_body


@dataclass(frozen=True)
class GmailTokens:
    """Access + refresh tokens plus absolute expiry time.

    ``expiry`` is a Unix epoch in **milliseconds** (matching Google's
    "expires_in seconds" multiplied by 1000).

    ``refresh_obtained_at`` records when the refresh token was issued.
    It is optional so token files written before this field existed
    still load, and it is carried forward unchanged when the access
    token is refreshed.
    """

    access_token: str
    refresh_token: str
    expiry: int  # Unix ms when the access token expires.
    refresh_obtained_at: Optional[int] = None  # Unix ms when issued.


# ---------------------------------------------------------------------------
# (De)serialization — pure
# ---------------------------------------------------------------------------


def serialize_config(cfg: GmailConfig) -> dict:
    return {"client_id": cfg.client_id, "client_secret": cfg.client_secret}


def parse_config(raw: Any) -> Optional[GmailConfig]:
    if not isinstance(raw, dict):
        return None
    cid = raw.get("client_id")
    sec = raw.get("client_secret")
    if not isinstance(cid, str) or not cid:
        return None
    if not isinstance(sec, str) or not sec:
        return None
    return GmailConfig(client_id=cid, client_secret=sec)


def serialize_tokens(t: GmailTokens) -> dict:
    payload = {
        "accessToken": t.access_token,
        "refreshToken": t.refresh_token,
        "expiry": t.expiry,
    }
    if t.refresh_obtained_at is not None:
        payload["refreshObtainedAt"] = int(t.refresh_obtained_at)
    return payload


def parse_tokens(raw: Any) -> Optional[GmailTokens]:
    if not isinstance(raw, dict):
        return None
    at = raw.get("accessToken")
    rt = raw.get("refreshToken")
    ex = raw.get("expiry")
    if not isinstance(at, str) or not isinstance(rt, str):
        return None
    if not isinstance(ex, (int, float)):
        return None
    issued_raw = raw.get("refreshObtainedAt")
    issued_at: Optional[int] = None
    if isinstance(issued_raw, (int, float)) and not isinstance(issued_raw, bool):
        try:
            candidate = int(issued_raw)
        except (OverflowError, ValueError):
            candidate = None
        # Keep timestamps inside the range datetime can render. A
        # hand-edited or corrupted value degrades to "issued: unknown"
        # instead of crashing a diagnostic command.
        if candidate is not None and (
            _MIN_RENDERABLE_EPOCH_MS <= candidate <= _MAX_RENDERABLE_EPOCH_MS
        ):
            issued_at = candidate
    return GmailTokens(
        access_token=at,
        refresh_token=rt,
        expiry=int(ex),
        refresh_obtained_at=issued_at,
    )


# UTC datetime boundaries, in Unix milliseconds. The upper bound leaves
# one second of headroom for float conversion in ``fromtimestamp``.
_MIN_RENDERABLE_EPOCH_MS = -62_135_596_800_000
_MAX_RENDERABLE_EPOCH_MS = 253_402_300_799_000


def format_utc_timestamp(epoch_ms: int) -> str:
    """Render an epoch-millisecond timestamp in readable UTC form."""
    return datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc).strftime(
        "%Y-%m-%d %H:%M UTC"
    )


def is_token_fresh(
    tokens: GmailTokens,
    now: Optional[float] = None,
    *,
    skew_ms: int = 60_000,
) -> bool:
    """True if the access token is still valid (with a 60s safety margin).

    ``now`` is in Unix **milliseconds** to match ``GmailTokens.expiry``.
    """
    if now is None:
        now = time.time() * 1000
    return tokens.expiry - skew_ms > now


# ---------------------------------------------------------------------------
# File I/O — uses utils.fs.write_json (atomic + chmod 600)
# ---------------------------------------------------------------------------


def load_config(cwd: Path | str | None = None) -> Optional[GmailConfig]:
    raw = read_json(token_paths(cwd).config_path)
    return parse_config(raw)


def save_config(cfg: GmailConfig, cwd: Path | str | None = None) -> None:
    write_json(token_paths(cwd).config_path, serialize_config(cfg))


def load_tokens(cwd: Path | str | None = None) -> Optional[GmailTokens]:
    raw = read_json(token_paths(cwd).tokens_path)
    return parse_tokens(raw)


def save_tokens(tokens: GmailTokens, cwd: Path | str | None = None) -> None:
    write_json(token_paths(cwd).tokens_path, serialize_tokens(tokens))


def has_tokens(cwd: Path | str | None = None) -> bool:
    """True if a tokens file exists on disk (regardless of parseability)."""
    return token_paths(cwd).tokens_path.is_file()


# ---------------------------------------------------------------------------
# OAuth token protocol
# ---------------------------------------------------------------------------


GOOGLE_AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_ENDPOINT = "https://oauth2.googleapis.com/revoke"
GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
GMAIL_SCOPE_MODIFY = "https://www.googleapis.com/auth/gmail.modify"

# Google expires refresh tokens issued to an OAuth app in ``Testing``
# publishing status seven days after consent. Production publishing
# status does not have this short lifetime.
REFRESH_TOKEN_TESTING_LIFETIME_MS = 7 * 24 * 60 * 60 * 1000


@dataclass(frozen=True)
class TokenSet:
    """Result of a token exchange / refresh.

    ``expiry`` is in Unix milliseconds; ``refresh_token`` is empty for
    refresh responses (Google only sends it on the initial exchange).
    """

    access_token: str
    refresh_token: str
    expiry: int
    scope: Optional[str] = None
    token_type: Optional[str] = None


@dataclass(frozen=True)
class AuthUrlRequest:
    client_id: str
    redirect_uri: str
    scope: str
    state: str
    code_challenge: str
    login_hint: Optional[str] = None


def build_auth_url(req: AuthUrlRequest) -> str:
    """Build the Google authorization URL.

    Two flags are non-obvious but critical for getting a refresh_token on
    the initial exchange:

    - ``access_type=offline`` — requests a refresh_token alongside the
      access_token.
    - ``prompt=consent`` — forces the consent screen even on repeat
      authorisations, so Google re-issues a refresh_token rather than
      assuming one already exists.
    """
    params: dict[str, str] = {
        "client_id": req.client_id,
        "redirect_uri": req.redirect_uri,
        "response_type": "code",
        "scope": req.scope,
        "access_type": "offline",
        "prompt": "consent",
        "state": req.state,
        "code_challenge": req.code_challenge,
        "code_challenge_method": "S256",
    }
    if req.login_hint:
        params["login_hint"] = req.login_hint
    return f"{GOOGLE_AUTH_ENDPOINT}?{urlencode(params)}"


def exchange_code_for_tokens(
    *,
    code: str,
    code_verifier: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    fetch_impl: Optional[Callable[..., httpx.Response]] = None,
    now_ms: Optional[int] = None,
) -> TokenSet:
    """Trade (auth_code, code_verifier) for an access + refresh token pair.

    Raises an error if the response does not include a refresh_token —
    which is a misconfiguration of the auth URL (missing
    ``access_type=offline`` / ``prompt=consent``).
    """
    form = {
        "code": code,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": code_verifier,
    }
    result = _post_token_form(form, fetch_impl=fetch_impl, now_ms=now_ms)
    if not result.refresh_token:
        raise RuntimeError(
            "Token endpoint did not return a refresh_token. "
            "Ensure the auth URL included access_type=offline and prompt=consent, "
            "and that no prior refresh_token exists for this client/user pair."
        )
    return result


def refresh_access_token(
    *,
    refresh_token: str,
    client_id: str,
    client_secret: str,
    fetch_impl: Optional[Callable[..., httpx.Response]] = None,
    now_ms: Optional[int] = None,
) -> TokenSet:
    """Exchange a refresh_token for a fresh access token.

    Google omits the refresh_token in the response (the same one is
    still valid), so we have to carry the old refresh_token forward if
    we want to use it again. :class:`.client.GmailClient` does this
    when persisting tokens.
    """
    form = {
        "refresh_token": refresh_token,
        "client_id": client_id,
        "client_secret": client_secret,
        "grant_type": "refresh_token",
    }
    return _post_token_form(form, fetch_impl=fetch_impl, now_ms=now_ms)


def revoke_token(
    token: str,
    *,
    fetch_impl: Optional[Callable[..., httpx.Response]] = None,
) -> None:
    """Revoke a token at Google's revoke endpoint. Best-effort; the
    CLI does not currently call this, but it's useful for re-auth flows.
    """
    impl = fetch_impl or httpx.request
    url = f"{GOOGLE_REVOKE_ENDPOINT}?token={token}"
    impl("POST", url, timeout=30.0)


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


def _post_token_form(
    body: dict,
    *,
    fetch_impl: Optional[Callable[..., httpx.Response]] = None,
    now_ms: Optional[int] = None,
) -> TokenSet:
    impl = fetch_impl or httpx.request
    if now_ms is None:
        now_ms = int(time.time() * 1000)

    resp = impl(
        "POST",
        GOOGLE_TOKEN_ENDPOINT,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        content=urlencode(body),
        timeout=30.0,
    )
    status = getattr(resp, "status_code", 200)
    body_text = (getattr(resp, "text", "") or "").strip()

    # Body parse is best-effort. A 4xx from a proxy in front of Google
    # can come back as HTML or have an unrecognised shape — keep the
    # raw text around for the error path so we don't lose it.
    try:
        parsed = resp.json()
    except (ValueError, json.JSONDecodeError):
        parsed = None
    raw = parsed if isinstance(parsed, dict) else {}

    if status >= 400 and not raw:
        text = body_text[:200]
        raise GmailOAuthError(
            f"Token endpoint error: HTTP {status}, non-JSON body: {text!r}",
            http_status=status,
            raw_body=text,
        )

    if status >= 400 or raw.get("error") or not raw.get("access_token"):
        error_code = raw.get("error")
        error_description = raw.get("error_description")
        if not isinstance(error_code, str) or not error_code:
            error_code = None
        if not isinstance(error_description, str) or not error_description:
            error_description = None

        if error_code and error_description:
            msg = f"{error_code} — {error_description}"
        else:
            msg = error_code or error_description or f"HTTP {status}"

        # Google's structured fields can be uninformative on their own
        # (e.g. the bare string "Bad Request"). Keep the raw body hint
        # for that opaque case; the OAuth code itself stays first in the
        # message so it is greppable and machine-readable.
        body_hint = ""
        if body_text and not (error_code and error_description):
            body_hint = f" [body: {body_text[:200]!r}]"

        raise GmailOAuthError(
            f"Token endpoint error: {msg}{body_hint}",
            error_code=error_code,
            error_description=error_description,
            http_status=status,
            raw_body=body_text[:200] or None,
        )

    return TokenSet(
        access_token=raw["access_token"],
        refresh_token=raw.get("refresh_token", "") or "",
        expiry=now_ms + int(raw.get("expires_in", 3600)) * 1000,
        scope=raw.get("scope"),
        token_type=raw.get("token_type"),
    )


__all__ = [
    # Path + dataclass layer
    "StoragePaths",
    "GmailConfig",
    "GmailOAuthError",
    "GmailTokens",
    "token_paths",
    # Serialization
    "serialize_config",
    "parse_config",
    "serialize_tokens",
    "parse_tokens",
    "format_utc_timestamp",
    "is_token_fresh",
    # File I/O
    "load_config",
    "save_config",
    "load_tokens",
    "save_tokens",
    "has_tokens",
    # OAuth token protocol
    "GOOGLE_AUTH_ENDPOINT",
    "GOOGLE_TOKEN_ENDPOINT",
    "GOOGLE_REVOKE_ENDPOINT",
    "GMAIL_API_BASE",
    "GMAIL_SCOPE_MODIFY",
    "REFRESH_TOKEN_TESTING_LIFETIME_MS",
    "TokenSet",
    "AuthUrlRequest",
    "build_auth_url",
    "exchange_code_for_tokens",
    "refresh_access_token",
    "revoke_token",
]