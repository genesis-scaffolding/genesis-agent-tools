"""OAuth2 password-grant authentication and token persistence.

Ported wholesale from the sibling ``genesis`` subpackage's
:mod:`my_extensions.genesis.auth` — same protocol (OAuth2 password
grant), same persistence model, same failure semantics. Only the
token filename and the user-facing command names differ.

The GAC API uses standard OAuth2 password grant. Tokens are persisted
to ``<cwd>/.pi/gac-tokens.json`` (chmod 600) when a workspace is
addressed explicitly, and otherwise to the nearest ancestor workspace
that already holds a tokens file — falling back to the pi home
(``$PI_CODING_AGENT_DIR``, else ``~/.pi/agent``) when no workspace on
the way up has one. A project-local file always wins over the shared
pi home, so a workspace can still authenticate as a different user.
The CLI prompts for the password only when no usable tokens are
available.

This module is split into a pure ``TokenStore`` (file I/O only, no HTTP)
and an ``AuthClient`` that wraps the HTTP ``POST /auth/login`` and
``POST /auth/refresh`` endpoints. ``AuthClient`` takes an ``httpx.Client``
via dependency injection so tests can mock the network.

The token file is also the CLI's configuration (there is no separate
config file). It carries **two** full URLs:

* ``api_host`` — the GAC API the tokens were issued against. The token
  is bound to it, so changing it means re-authenticating.
* ``ui_host`` — the Streamlit UI the browser opens. It is only an
  address, so it has its own credential-free setter
  (``gac config set-ui-host``).

``api_host`` supersedes the legacy ``host`` key: a token file written
before the rename still loads (the legacy value is carried over
verbatim, no re-login) and the file heals itself on the next write.
"""

from __future__ import annotations

import json
import stat
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Optional, Protocol

import httpx

from .models import TokenOut
from ..utils.pi_paths import PI_DIR_NAME, resolve_pi_dir


# ---------------------------------------------------------------------------
# Token storage paths (walk-up + pi-home fallback, mirrors genesis)
# ---------------------------------------------------------------------------


TOKEN_FILENAME = "gac-tokens.json"


@dataclass(frozen=True)
class StoragePaths:
    """Filesystem locations for the GAC token store.

    Multi-user support: a workspace that carries its own
    ``.pi/gac-tokens.json`` keeps using it — the file always wins over
    the shared pi home — so you and your partner can each run a
    different account in their respective workspaces. Everything else
    falls back to the pi home, so one login covers the whole box.
    """

    tokens_path: Path


def token_paths(cwd: Path | str | None = None) -> StoragePaths:
    """Return the token path for ``cwd``.

    ``cwd=None`` is the implicit case (no explicit ``--cwd``): the
    lookup walks up from the process working directory and the nearest
    ancestor whose ``.pi/`` already holds a tokens file wins; when no
    ancestor has one, the pi home is used.

    An explicit ``cwd`` is a **hard pin**: the tokens live at
    ``<cwd>/.pi/gac-tokens.json`` and nowhere else — no walk up, no pi
    home.

    Single source of truth — the tokens file is the only thing that
    holds auth state. The API host and the UI host are persisted inside
    the tokens file itself (set at login time), so there is no separate
    config layer to drift out of sync.
    """
    if cwd is None:
        pi_dir = resolve_pi_dir(Path.cwd(), TOKEN_FILENAME)
    else:
        pi_dir = Path(cwd) / PI_DIR_NAME
    return StoragePaths(
        tokens_path=pi_dir / TOKEN_FILENAME,
    )


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass
class StoredTokens:
    """On-disk representation of a token pair plus the hosts they belong to.

    Username and password are deliberately NOT persisted here — the
    token alone is enough to authenticate as the right user on the
    backend. The hosts are persisted so subsequent commands don't have
    to be told them again and so refresh works even if the caller
    constructs an :class:`AuthClient` with a different API host.

    ``api_host`` supersedes the legacy ``host`` field; a legacy file is
    migrated on load (see :meth:`TokenStore.load`).
    """

    access_token: str
    refresh_token: str
    token_type: str
    expires_at: float  # Unix epoch seconds.
    api_host: Optional[str] = None
    ui_host: Optional[str] = None

    def is_expired(self, *, skew_seconds: int = 30) -> bool:
        """Consider the token expired if it expires within ``skew_seconds``."""
        return time.time() >= (self.expires_at - skew_seconds)

    @classmethod
    def from_token(
        cls,
        tok: TokenOut,
        *,
        api_host: str,
        ui_host: Optional[str] = None,
        now: float | None = None,
    ) -> "StoredTokens":
        if now is None:
            now = time.time()
        return cls(
            access_token=tok.access_token,
            refresh_token=tok.refresh_token,
            token_type=tok.token_type,
            expires_at=now + tok.expires_in,
            api_host=api_host,
            ui_host=ui_host,
        )


class TokenRefreshRejectedError(RuntimeError):
    """Raised when the backend explicitly rejects a refresh token.

    The status and backend detail are retained so the caller can decide
    whether the grant is dead (clear it and re-login) or the backend
    failure is transient (keep it and retry).
    """

    def __init__(
        self,
        *,
        host: str,
        http_status: int,
        detail: Optional[str] = None,
    ) -> None:
        message = f"Token refresh rejected by {host}/auth/refresh: HTTP {http_status}"
        if detail:
            message += f" {detail}"
        super().__init__(message)
        self.host = host
        self.http_status = http_status
        self.detail = detail


# A refresh grant rejected with one of these statuses is dead. Other
# statuses (for example 429 or 5xx) are transient upstream failures.
PERMANENT_REFRESH_STATUSES = frozenset({400, 401, 403})


def _response_detail(resp: httpx.Response) -> Optional[str]:
    """Extract a short backend error detail from a failed response."""
    try:
        body = resp.json()
    except Exception:
        body = None
    if isinstance(body, dict):
        for key in ("detail", "message", "error"):
            value = body.get(key)
            if isinstance(value, str) and value:
                return value[:200]
            if value is not None and not isinstance(value, str):
                return json.dumps(value)[:200]
    text = (getattr(resp, "text", "") or "").strip()
    return text[:200] if text else None


class TokenStore:
    """File-backed token persistence under a resolved tokens path.

    The path is required at construction time — the store never
    resolves one itself. Callers (the CLI, in particular) resolve the
    path from the active workspace via :func:`token_paths`.
    """

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> StoredTokens | None:
        """Read tokens from disk. Returns ``None`` if no file or unreadable."""
        if not self.path.is_file():
            return None
        try:
            data = json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            return None
        try:
            return StoredTokens(
                access_token=data["access_token"],
                refresh_token=data["refresh_token"],
                token_type=data.get("token_type", "bearer"),
                expires_at=float(data["expires_at"]),
                # ``api_host`` supersedes the legacy ``host`` key. A
                # token file written before the rename still loads — the
                # legacy value is carried over verbatim, so no re-login
                # is needed. ``.get`` returns None for both missing
                # keys and explicit nulls, which is exactly what we
                # want for an unset host.
                api_host=data.get("api_host") or data.get("host"),
                # ``ui_host`` is new — absent from every pre-existing
                # file. It is supplied once by the operator
                # (``gac config set-ui-host``) or at the next login.
                ui_host=data.get("ui_host"),
            )
        except (KeyError, ValueError):
            return None

    def save(self, tokens: StoredTokens) -> None:
        """Persist tokens to disk. Creates parent dirs, sets chmod 600."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(asdict(tokens), indent=2) + "\n")
        try:
            self.path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            # chmod can fail on some filesystems / platforms. Not fatal —
            # the file still exists with default umask permissions.
            pass

    def clear(self) -> None:
        """Delete the token file if it exists."""
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


# ---------------------------------------------------------------------------
# HTTP client protocol (for dependency injection in tests)
# ---------------------------------------------------------------------------


class _HttpPost(Protocol):
    def __call__(
        self,
        url: str,
        *,
        data: dict | None = None,
        json: dict | None = None,
        headers: dict | None = None,
    ) -> httpx.Response: ...


# ---------------------------------------------------------------------------
# Auth client
# ---------------------------------------------------------------------------


class AuthClient:
    """Handles password-grant login and refresh-token rotation.

    The ``store`` is required at construction — callers must explicitly
    bind the token path they resolved for the active workspace. If you
    forgot to construct the client with a store, you get an error at
    the call site, not silent use of a stale file.
    """

    def __init__(
        self,
        api_host: str,
        store: TokenStore,
        *,
        http_post: Optional[_HttpPost] = None,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self.api_host = api_host.rstrip("/")
        self.store = store
        self._http_post = http_post or _default_http_post
        self._now = now_fn

    @property
    def token_path(self) -> Path:
        return self.store.path

    def current(self) -> StoredTokens | None:
        """Return the stored tokens, or ``None`` if no file or unreadable."""
        return self.store.load()

    def is_authenticated(self) -> bool:
        tok = self.current()
        return tok is not None and not tok.is_expired()

    def needs_refresh(self) -> bool:
        """True if a stored token is expired or missing — caller should refresh."""
        tok = self.current()
        return tok is None or tok.is_expired()

    def saved_api_host(self) -> Optional[str]:
        """Return the API host the stored tokens were issued against, if any."""
        tok = self.store.load()
        return tok.api_host if tok else None

    def login(
        self,
        username: str,
        password: str,
        *,
        api_host: Optional[str] = None,
        ui_host: Optional[str] = None,
    ) -> StoredTokens:
        """OAuth2 password grant. Returns the new tokens.

        The API host travels with the client; ``api_host`` overrides it
        for this call — the re-login path after a failed refresh posts
        to the host the tokens were issued against, the same rule
        :meth:`refresh` follows. The host we log into is the host we
        persist: the tokens are bound to it.

        The UI host is passed in by the caller (the CLI resolves it:
        flag → token file → prompt). A ``ui_host`` of ``None`` keeps
        whatever the token file already had, so a login never silently
        wipes a configured UI host.
        """
        target_api_host = (api_host or self.api_host).rstrip("/")
        resp = self._http_post(
            f"{target_api_host}/auth/login",
            data={
                "grant_type": "password",
                "username": username,
                "password": password,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        resp.raise_for_status()
        current = self.current()
        stored_ui_host = current.ui_host if current else None
        tokens = StoredTokens.from_token(
            TokenOut(**resp.json()),
            api_host=target_api_host,
            ui_host=ui_host if ui_host is not None else stored_ui_host,
            now=self._now(),
        )
        self.store.save(tokens)
        return tokens

    def refresh(self) -> StoredTokens:
        """Exchange the refresh token for a fresh pair. Raises on failure."""
        current = self.current()
        if current is None:
            raise RuntimeError("No tokens to refresh; call login() first.")
        # Use the host persisted on the original tokens so refresh works
        # even if the AuthClient was constructed with a different host
        # (e.g. via a CLI --host override). The UI host is carried over
        # too — a refresh rebuilds the stored tokens from scratch, so a
        # host that is not threaded through here would be wiped by the
        # first silent refresh.
        api_host_for_refresh = current.api_host or self.api_host
        resp = self._http_post(
            f"{api_host_for_refresh}/auth/refresh",
            json={"refresh_token": current.refresh_token},
        )
        if resp.status_code >= 400:
            detail = _response_detail(resp)
            raise TokenRefreshRejectedError(
                host=api_host_for_refresh,
                http_status=resp.status_code,
                detail=detail,
            )
        tokens = StoredTokens.from_token(
            TokenOut(**resp.json()),
            api_host=api_host_for_refresh,
            ui_host=current.ui_host,
            now=self._now(),
        )
        self.store.save(tokens)
        return tokens

    def ensure_authenticated(
        self,
        username: Optional[str],
        password: Optional[str] = None,
        password_prompt: Optional[Callable[[], str]] = None,
    ) -> StoredTokens:
        """Return a valid token pair, logging in or refreshing as needed.

        If ``password`` is given, use it for a fresh login. Otherwise, if
        a ``password_prompt`` callable is supplied, call it to ask the
        user. Raises ``RuntimeError`` if no credentials are available.
        """
        current = self.current()
        if current is not None and not current.is_expired():
            return current
        # Capture the configured hosts *before* anything can clear the
        # token file. An explicitly rejected refresh grant means the
        # file is about to go (the refresh token is dead), and the UI
        # host in particular cannot be restored from the credentials —
        # if it were read after the clear, the re-login would silently
        # wipe it.
        stored_api_host = current.api_host if current else None
        stored_ui_host = current.ui_host if current else None
        if current is not None:
            last_error: Optional[BaseException] = None
            for attempt in range(2):
                try:
                    return self.refresh()
                except TokenRefreshRejectedError as exc:
                    if exc.http_status in PERMANENT_REFRESH_STATUSES:
                        # The grant itself was rejected. Clear it and fall
                        # through to the password grant.
                        self.store.clear()
                        break
                    last_error = exc
                except httpx.RequestError as exc:
                    # A transport failure does not prove that the grant is
                    # dead. Keep the file and retry once.
                    last_error = exc

                if attempt == 0:
                    continue
                last_failure = f" Last failure: {last_error}" if last_error else ""
                raise RuntimeError(
                    "Backend unreachable or temporarily unavailable — the stored "
                    "token was not cleared; retry later." + last_failure
                ) from last_error
        if password is None and password_prompt is not None:
            password = password_prompt()
        if password is None or username is None:
            raise RuntimeError(
                "No valid tokens and no credentials available. "
                "Run `gac auth login` or provide username/password."
            )
        return self.login(
            username,
            password,
            api_host=stored_api_host,
            ui_host=stored_ui_host,
        )

    def logout(self) -> None:
        """Clear the stored tokens."""
        self.store.clear()


# ---------------------------------------------------------------------------
# Default HTTP poster
# ---------------------------------------------------------------------------


def _default_http_post(
    url: str,
    *,
    data: dict | None = None,
    json: dict | None = None,
    headers: dict | None = None,
) -> httpx.Response:
    """Default ``POST`` implementation. Uses a fresh httpx.Client per call."""
    with httpx.Client(timeout=30.0) as client:
        return client.post(url, data=data, json=json, headers=headers or {})


__all__ = [
    "AuthClient",
    "TokenRefreshRejectedError",
    "StoragePaths",
    "StoredTokens",
    "TOKEN_FILENAME",
    "TokenStore",
    "token_paths",
]
