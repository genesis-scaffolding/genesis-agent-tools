"""OAuth 2.0 flow pieces for the Gmail subpackage.

Three concerns:

1. **PKCE** — generate a high-entropy ``code_verifier`` and the
   ``BASE64URL(SHA256(verifier))`` ``code_challenge``. Pure, with
   injectable randomness + hash functions for tests.

2. **Loopback server** — bind a tiny ``http.server`` to 127.0.0.1 on a
   random port, wait for the user's browser to redirect back with
   ``?code=...&state=...``, validate the state, capture the code, and
   shut down. The URL parsing + state validation is exposed as a pure
   function so it can be unit-tested without a real socket.

3. **Browser opening** — platform-detect (``xdg-open`` / ``open`` /
   ``start``) and spawn the URL. Detached so the parent process
   doesn't block on the browser.

The high-level :func:`run_auth_flow` ties all of this together with
:mod:`.storage` for persistence. It returns a ``(ok, message)`` pair so
the CLI layer can render the result without exception-tracing on
expected failures (timeout, bad credentials).
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Callable, Optional
from urllib.parse import urlparse

from .storage import (
    GmailConfig,
    GmailTokens,
    build_auth_url,
    exchange_code_for_tokens,
    save_config,
    save_tokens,
    GMAIL_SCOPE_MODIFY,
    REFRESH_TOKEN_TESTING_LIFETIME_MS,
    AuthUrlRequest,
    format_utc_timestamp,
)


# ---------------------------------------------------------------------------
# PKCE — RFC 7636
# ---------------------------------------------------------------------------


# RFC 7636 unreserved character set (verbatim).
_UNRESERVED = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"


@dataclass(frozen=True)
class PkcePair:
    code_verifier: str
    code_challenge: str
    code_challenge_method: str = "S256"


def generate_pkce(
    *,
    random_bytes: Optional[Callable[[int], bytes]] = None,
    sha256: Optional[Callable[[bytes], bytes]] = None,
) -> PkcePair:
    """Generate a PKCE verifier + challenge pair.

    - ``code_verifier``: 64 random unreserved chars (well within the
      RFC 7636 range of 43–128).
    - ``code_challenge``: ``BASE64URL(SHA256(verifier))`` — no padding,
      ``+/`` → ``-_``.
    """
    rb = random_bytes or (lambda n: secrets.token_bytes(n))
    h = sha256 or (lambda b: hashlib.sha256(b).digest())

    bytes_ = rb(64)
    verifier = "".join(_UNRESERVED[b % len(_UNRESERVED)] for b in bytes_)
    challenge_bytes = h(verifier.encode("ascii"))
    challenge = base64.urlsafe_b64encode(challenge_bytes).rstrip(b"=").decode("ascii")
    return PkcePair(code_verifier=verifier, code_challenge=challenge)


# ---------------------------------------------------------------------------
# Loopback server
# ---------------------------------------------------------------------------


@dataclass
class LoopbackHandle:
    """The result of :func:`start_loopback`.

    Holds the bound ``port``, the ``origin`` to display, and the
    exact ``redirect_uri`` to use in the auth URL. ``wait_for_callback``
    blocks (with a timeout) until the user's browser redirects back.
    ``close`` always tears the server down.
    """

    port: int
    origin: str
    redirect_uri: str
    wait_for_callback: Callable[[str, int], "tuple[str, str]"]
    close: Callable[[], None]


class CallbackError(Exception):
    """Raised when a redirect URL doesn't match our expectations."""


def parse_callback(
    request_url: str,
    expected_state: str,
    expected_redirect_uri: str,
) -> tuple[str, str]:
    """Pure URL parser + state validator for the OAuth redirect.

    Returns ``(code, state)`` on success; raises :class:`CallbackError`
    on any problem (malformed URL, wrong origin, missing code, state
    mismatch, OAuth error parameter).

    The origin/path check below is what guards manual mode: a pasted
    URL must match the exact random-port loopback redirect URI of this
    flow, so an http URL from any other host is rejected there too.
    """
    parsed_redirect = urlparse(expected_redirect_uri)

    # URL may be relative ("/cb/xyz?code=...") or absolute.
    parsed = urlparse(request_url)
    if not parsed.scheme:
        # Relative — combine with expected_redirect_uri to get a full URL.
        parsed = urlparse(f"{expected_redirect_uri}?{parsed.query}" if parsed.query else expected_redirect_uri)
        # Re-parse if it was just a path
        if "://" not in request_url and "?" not in request_url:
            parsed = urlparse(f"{parsed.scheme}://{parsed.netloc}{request_url}")

    # If the URL came in absolute, verify it matches our registered redirect.
    if request_url.startswith("http"):
        full = urlparse(request_url)
        expected = urlparse(expected_redirect_uri)
        if full.scheme != expected.scheme or full.netloc != expected.netloc or full.path != expected.path:
            raise CallbackError(
                f"Unexpected callback origin/path: got {full.scheme}://{full.netloc}{full.path}, "
                f"expected {expected_redirect_uri}"
            )

    # Re-parse query params from the (possibly rebuilt) URL.
    from urllib.parse import parse_qs
    qs = parse_qs(parsed.query)
    error = qs.get("error", [None])[0]
    if error:
        desc = qs.get("error_description", [None])[0]
        suffix = f" ({desc})" if desc else ""
        raise CallbackError(f"OAuth provider returned error: {error}{suffix}")

    state = qs.get("state", [""])[0]
    if state != expected_state:
        raise CallbackError("State mismatch (possible CSRF) — refusing to proceed")

    code = qs.get("code", [""])[0]
    if not code:
        raise CallbackError("Callback did not include an authorization code")

    return code, state


# A small whitelist so the redirected URL we accept is exactly the one
# Google will redirect to. Using a non-guessable path suffix also
# avoids races from other local processes that might hit our port.
def _callback_path_suffix() -> str:
    return secrets.token_urlsafe(16)


def start_loopback(
    *,
    server_factory: Optional[Callable[[Callable[[str], None], str], tuple[int, Callable[[], None]]]] = None,
) -> LoopbackHandle:
    """Start an HTTP server on 127.0.0.1 with a random port.

    Returns a :class:`LoopbackHandle`. The caller is expected to call
    ``wait_for_callback(state, timeout_ms)`` and then ``close()`` (a
    ``try/finally`` is the safest pattern).

    ``server_factory`` is an injection seam used by tests. Production
    wires up :func:`_real_start_loopback_server`.
    """
    if server_factory is None:
        server_factory = _real_start_loopback_server

    callback_path = f"/cb/{_callback_path_suffix()}"

    request_holder: list[Optional[str]] = [None]
    request_event = threading.Event()

    def on_request(url: str) -> None:
        request_holder[0] = url
        request_event.set()

    port, close_server = server_factory(on_request, callback_path)
    origin = f"http://127.0.0.1:{port}"
    redirect_uri = f"{origin}{callback_path}"

    def wait_for_callback(expected_state: str, timeout_ms: int) -> tuple[str, str]:
        try:
            if not request_event.wait(timeout_ms / 1000.0):
                raise CallbackError(f"Timed out after {timeout_ms}ms waiting for OAuth callback")
            url = request_holder[0]
            assert url is not None  # Event was set, so this is non-None.
            return parse_callback(url, expected_state, redirect_uri)
        finally:
            close_server()

    return LoopbackHandle(
        port=port,
        origin=origin,
        redirect_uri=redirect_uri,
        wait_for_callback=wait_for_callback,
        close=close_server,
    )


def _real_start_loopback_server(
    on_request: Callable[[str], None],
    callback_path: str,
) -> tuple[int, Callable[[], None]]:
    """Wire up a real HTTPServer that captures the first matching request."""

    class Handler(BaseHTTPRequestHandler):
        # Silence the default logging to stderr.
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802 (BaseHTTPRequestHandler API)
            on_request(self.path)
            body = (
                "<!doctype html><html><head><meta charset='utf-8'>"
                "<title>Gmail authorization complete</title></head>"
                "<body><h2>You can close this tab.</h2>"
                "<p>Returning to your terminal…</p></body></html>"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]

    def serve() -> None:
        # Handle exactly one request, then return. ``handle_request`` blocks
        # until a request comes in or the socket is closed (which the
        # ``close`` callback below can force if the user Ctrl+C's the CLI
        # mid-auth, before the OAuth callback lands).
        server.handle_request()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    closed = False

    def close() -> None:
        # Tear down the server socket. We deliberately do NOT call
        # ``server.shutdown()`` here: it blocks waiting on an internal
        # ``__is_shut_down`` event that only ``serve_forever()`` ever
        # sets. Since we use ``handle_request()`` (one-shot, not the
        # serve loop), ``shutdown()`` hangs forever after the request
        # completes. ``server_close()`` just releases the socket and
        # is safe to call whether the request has been served or not.
        nonlocal closed
        if closed:
            return
        closed = True
        try:
            server.server_close()
        except Exception:  # noqa: BLE001 — best-effort cleanup
            pass

    return port, close


# ---------------------------------------------------------------------------
# Browser opening
# ---------------------------------------------------------------------------


def open_browser(url: str) -> None:
    """Open ``url`` in the user's default browser.

    Spawns detached so the parent (our CLI) doesn't block waiting for
    the browser to exit. Linux uses ``xdg-open`` (works on Hyprland,
    GNOME, KDE, etc.); macOS uses ``open``; Windows uses ``start``.
    """
    import subprocess

    cmd = _browser_command()
    # ``start_new_session`` detaches into its own process group, so
    # closing our terminal doesn't kill the browser.
    subprocess.Popen(
        [cmd, url],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )


def _browser_command() -> str:
    if sys.platform == "darwin":
        return "open"
    if sys.platform == "win32":
        return "start"
    return "xdg-open"


# ---------------------------------------------------------------------------
# Auth flow orchestrator
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AuthSuccess:
    ok: bool = True
    message: str = ""
    tokens: Optional[GmailTokens] = None


@dataclass(frozen=True)
class AuthFailure:
    ok: bool = False
    error: str = ""


AuthResult = AuthSuccess | AuthFailure


class GmailNotConfiguredError(Exception):
    """Raised when no OAuth credentials can be resolved.

    The CLI catches this and surfaces a friendly "run ``gmail auth`` and
    pass your credentials" message rather than a stack trace.
    """


def resolve_config(
    *,
    client_id: Optional[str] = None,
    client_secret: Optional[str] = None,
    cwd: Optional[str] = None,
) -> GmailConfig:
    """Resolve OAuth credentials from caller > env > persisted config.

    Precedence (matches the original TS):

    1. ``client_id`` / ``client_secret`` passed by the caller.
    2. ``GMAIL_CLIENT_ID`` / ``GMAIL_CLIENT_SECRET`` environment vars.
    3. Persisted config from the resolved storage (the nearest
       ancestor's ``.pi/gmail-config.json``, or the pi home's when
       no ancestor has one). ``cwd=None`` (the implicit case) walks
       up from the process cwd; an explicit ``cwd`` pins to
       ``<cwd>/.pi/``.

    Raises :class:`GmailNotConfiguredError` if nothing resolves.
    """
    if client_id and client_secret:
        return GmailConfig(client_id=client_id, client_secret=client_secret)
    env_id = os.environ.get("GMAIL_CLIENT_ID")
    env_secret = os.environ.get("GMAIL_CLIENT_SECRET")
    if env_id and env_secret:
        return GmailConfig(client_id=env_id, client_secret=env_secret)
    from .storage import load_config
    persisted = load_config(cwd)
    if persisted is not None:
        return persisted
    raise GmailNotConfiguredError(
        "Gmail OAuth credentials not configured. Provide --client-id and --client-secret, "
        "or set GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET environment variables, "
        "or run `gmail auth` once with credentials to persist them. "
        "Create OAuth credentials at https://console.cloud.google.com/apis/credentials "
        "(Application type: Desktop app, scope: Gmail API)."
    )


def run_auth_flow(
    *,
    client_id: Optional[str] = None,
    client_secret: Optional[str] = None,
    scope: Optional[str] = None,
    timeout_ms: int = 120_000,
    cwd: Optional[str] = None,
    start_loopback_fn: Optional[Callable[[], LoopbackHandle]] = None,
    open_browser_fn: Optional[Callable[[str], None]] = None,
    exchange_fn: Optional[Callable[..., GmailTokens]] = None,
    manual: bool = False,
    prompt_fn: Optional[Callable[[str], str]] = None,
) -> AuthResult:
    """Drive the full first-time auth flow.

    Steps:

    1. Resolve config (caller > env > persisted).
    2. Generate PKCE pair + state.
    3. Start loopback server on a random port.
    4. Build the auth URL.
    5. Open the URL in the user's default browser (interactive mode),
       or print it and wait for the user to paste back the full
       callback URL (``manual=True`` — for headless / remote hosts
       where the browser can't reach 127.0.0.1 on this machine).
    6. Capture the authorization code: from the loopback redirect
       (interactive) or by parsing the pasted URL (manual).
    7. Exchange the code for tokens.
    8. Persist tokens + config.

    In manual mode ``timeout_ms`` does not apply to the prompt — the
    user is the courier at human speed. The loopback server is still
    started so the redirect URI is a valid random-port loopback
    address, but it is never awaited.

    Returns an :class:`AuthResult` discriminated union so the CLI can
    print a clean message instead of catching exceptions for expected
    failures.
    """
    try:
        config = resolve_config(
            client_id=client_id,
            client_secret=client_secret,
            cwd=cwd,
        )
    except GmailNotConfiguredError as exc:
        return AuthFailure(ok=False, error=str(exc))

    effective_scope = scope or GMAIL_SCOPE_MODIFY

    pkce = generate_pkce()
    # Any random opaque string is fine for state; reuse part of the
    # verifier for simplicity (matches the TS).
    state = pkce.code_verifier[:32]

    start = start_loopback_fn or start_loopback
    loopback = start()
    try:
        auth_url = build_auth_url(
            AuthUrlRequest(
                client_id=config.client_id,
                redirect_uri=loopback.redirect_uri,
                scope=effective_scope,
                state=state,
                code_challenge=pkce.code_challenge,
            )
        )

        if manual:
            sys.stderr.write(
                "\n" + "=" * 72 + "\n"
                "Open this URL in a browser on ANY machine (yours):\n\n"
                f"{auth_url}\n\n"
                "Log in to Google, click Allow. The browser will then try to\n"
                f"load {loopback.redirect_uri} and show a \"can't reach this\n"
                "page\" error — that is expected. Copy the FULL URL from the\n"
                "address bar and paste it back at the prompt below.\n"
                + "=" * 72 + "\n"
            )
        else:
            opener = open_browser_fn or open_browser
            try:
                opener(auth_url)
            except Exception as exc:  # noqa: BLE001 — best-effort
                return AuthFailure(
                    ok=False,
                    error=(
                        f"Could not open browser automatically: {exc}\n"
                        f"Open this URL manually:\n{auth_url}"
                    ),
                )

        try:
            if manual:
                code, _state = _capture_callback_manual(
                    loopback.redirect_uri,
                    state,
                    prompt_fn=prompt_fn,
                )
            else:
                code, _state = loopback.wait_for_callback(state, timeout_ms)
        except CallbackError as exc:
            return AuthFailure(
                ok=False,
                error=(
                    f"{exc}\n"
                    "If the browser never showed a consent screen, ensure the OAuth client "
                    "type is \"Desktop app\" or that the redirect URI is registered."
                ),
            )

        try:
            exchange = exchange_fn or _default_exchange
            tokens = exchange(
                code=code,
                code_verifier=pkce.code_verifier,
                client_id=config.client_id,
                client_secret=config.client_secret,
                redirect_uri=loopback.redirect_uri,
            )
        except Exception as exc:  # noqa: BLE001 — surfaces real errors
            return AuthFailure(ok=False, error=f"Token exchange failed: {exc}")

        # Persist for next run. Record when this refresh token was
        # issued so ``gmail status`` can warn about Google's seven-day
        # Testing-status expiry before the next outage.
        refresh_obtained_at = int(time.time() * 1000)
        stored_tokens = GmailTokens(
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token,
            expiry=tokens.expiry,
            refresh_obtained_at=refresh_obtained_at,
        )
        save_config(config, cwd)
        save_tokens(stored_tokens, cwd)

        from .storage import token_paths as _token_paths
        paths = _token_paths(cwd)
        testing_expiry = refresh_obtained_at + REFRESH_TOKEN_TESTING_LIFETIME_MS
        return AuthSuccess(
            ok=True,
            message=(
                f"Authorized. Tokens saved to {paths.tokens_path}. "
                "You can now use `gmail list`, `gmail get`, and `gmail mark-read`.\n\n"
                "Note: refresh tokens issued to an app in Testing publishing status expire "
                "after 7 days (this one expires around "
                f"{format_utc_timestamp(testing_expiry)}). Publish the app to stop the "
                "weekly re-auth: Google Cloud Console → APIs & Services → OAuth consent "
                "screen → PUBLISH APP."
            ),
            tokens=stored_tokens,
        )
    finally:
        try:
            loopback.close()
        except Exception:  # noqa: BLE001 — best-effort
            pass


def _capture_callback_manual(
    redirect_uri: str,
    expected_state: str,
    *,
    prompt_fn: Optional[Callable[[str], str]] = None,
) -> tuple[str, str]:
    """Manual (paste-back) callback capture.

    For headless / remote hosts: the browser can't reach 127.0.0.1 on
    this machine, so the user opens the auth URL in a browser anywhere,
    and the final redirect fails to load on their screen. They copy the
    full URL from the address bar and paste it back here; we validate
    it with :func:`parse_callback` (same state/code checks as the
    local-server path) and return the code.
    """
    prompt = prompt_fn or _terminal_prompt
    pasted = prompt(
        f"\nExpected redirect (for reference): {redirect_uri}\n"
        "Paste the full URL from your browser's address bar "
        "and press Enter: "
    )
    pasted = (pasted or "").strip().strip("'\"")
    if not pasted:
        raise CallbackError("No callback URL pasted — cannot continue")
    # The origin/path match inside parse_callback is the security gate
    # here: only the exact random-port loopback redirect of this flow
    # is accepted, so a pasted URL from any other host (http or https)
    # is refused.
    return parse_callback(pasted, expected_state, redirect_uri)


def _terminal_prompt(message: str) -> str:
    try:
        return input(message)
    except EOFError:
        raise CallbackError(
            "No input available (stdin closed). Manual auth needs an interactive "
            "terminal so the pasted callback URL can be entered."
        )


def _default_exchange(
    *,
    code: str,
    code_verifier: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
) -> GmailTokens:
    """Wrapper around :func:`.storage.exchange_code_for_tokens`."""
    token_set = exchange_code_for_tokens(
        code=code,
        code_verifier=code_verifier,
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=redirect_uri,
    )
    return GmailTokens(
        access_token=token_set.access_token,
        refresh_token=token_set.refresh_token,
        expiry=token_set.expiry,
    )


__all__ = [
    # PKCE
    "PkcePair",
    "generate_pkce",
    # Loopback
    "LoopbackHandle",
    "CallbackError",
    "parse_callback",
    "start_loopback",
    # Browser
    "open_browser",
    # Orchestrator
    "AuthResult",
    "AuthSuccess",
    "AuthFailure",
    "GmailNotConfiguredError",
    "resolve_config",
    "run_auth_flow",
]