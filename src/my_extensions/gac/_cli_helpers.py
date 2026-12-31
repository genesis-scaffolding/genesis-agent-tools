"""Shared helpers for the ``gac`` CLI command tree.

Lives outside :mod:`gac.cli` so sub-modules can import these helpers
without creating a circular import.

Keep this module dependency-light — no typer-specific logic beyond
what's needed to print an error and exit, and no top-level imports of
anything that imports the rest of the CLI.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional

import typer
from pydantic import ValidationError

from .. import _context_cache as context_cache
from ..utils.pi_paths import pi_cache_root
from ..utils.urls import InvalidBaseUrl, normalize_base
from .api.client import GacClient
from .auth import AuthClient, TokenStore, token_paths


#: Cache sub-directory under the token file's ``.pi/`` for the GAC context
#: documents (persona, protocol, memory, synthesis).
CACHE_DIR = "gac-cache"


# ---------------------------------------------------------------------------
# Error / exit
# ---------------------------------------------------------------------------


def _err(msg: str) -> "typer.Exit":
    """Print ``msg`` to stderr and exit 1.

    Shared by every command in the gac CLI tree — the convention is
    "one-line friendly message on stderr, exit 1, never a traceback"
    for user-input problems. Infrastructure errors (network down,
    malformed JSON, etc.) surface as
    :class:`gac.api.client.GacAPIError` instead.
    """
    typer.echo(msg, err=True)
    raise typer.Exit(code=1)


# ---------------------------------------------------------------------------
# Host + client resolution
# ---------------------------------------------------------------------------


def _token_store(cwd: Optional[Path]) -> TokenStore:
    """The token store for ``cwd``.

    Single place that resolves ``token_paths(cwd)`` — ``cwd`` is
    passed through unchanged: ``None`` (no explicit ``--cwd``) is the
    implicit case, walking up from the process cwd to the pi home,
    and an explicit ``cwd`` is a hard pin at ``<cwd>/.pi/``.
    """
    return TokenStore(token_paths(cwd).tokens_path)


def _resolve_api_host(
    *,
    cwd: Optional[Path],
    flag_host: Optional[str],
    prompt: bool = True,
) -> str:
    """Resolve the GAC API host.

    Precedence:
      1. ``--host`` flag (explicit)
      2. ``api_host`` persisted in the resolved tokens file (the
         nearest ancestor ``.pi/gac-tokens.json``, or the pi home's
         when no ancestor has one; a legacy ``host`` key is accepted
         — it is migrated on load)
      3. Interactive prompt (when ``prompt=True``; login flow only)
      4. Error — every command must either know the host or have
         already logged in successfully once.
    """
    if flag_host:
        return flag_host
    store = _token_store(cwd)
    saved = store.load()
    if saved and saved.api_host:
        return saved.api_host
    if prompt:
        return typer.prompt("GAC API host (e.g. http://localhost:8765)")
    _err(
        "Not authenticated. Run `gac auth login --host <URL>` to set up."
    )


def _resolve_ui_host(
    *,
    cwd: Optional[Path],
    flag_ui_host: Optional[str],
    prompt: bool = False,
) -> str:
    """Resolve the GAC UI host (a full URL).

    Precedence:
      1. ``--ui-host`` flag (explicit)
      2. ``ui_host`` persisted in the resolved tokens file
      3. Interactive prompt (when ``prompt=True``; login flow only)
      4. Error — one line, naming the command that sets it.

    There is **no** port arithmetic and no default: the UI base is a
    deployment fact, configured once. The CLI never derives it from the
    API host.
    """
    if flag_ui_host:
        return _normalize_ui_host(flag_ui_host)
    store = _token_store(cwd)
    saved = store.load()
    if saved and saved.ui_host:
        return _normalize_ui_host(saved.ui_host)
    if prompt:
        return _normalize_ui_host(
            typer.prompt("GAC UI host (e.g. http://localhost:3001)")
        )
    _err(
        "No UI host configured for this workspace. Run `gac config "
        "set-ui-host <url>` (a full URL, e.g. http://localhost:3001) or "
        "re-run `gac auth login`."
    )


def _normalize_ui_host(url: str) -> str:
    """Validate a UI base URL and strip its trailing slash."""
    try:
        return normalize_base(url)
    except InvalidBaseUrl as e:
        _err(f"Invalid UI host: {e}")


def _resolve_client(
    cwd: Optional[Path],
    host: Optional[str],
) -> GacClient:
    """Build a :class:`GacClient` from CLI flags + tokens.

    Username and password are not stored — the access token alone
    authenticates as the right user. Login (the only command that
    needs username + password) reads them from ``--user`` /
    ``--password`` flags or interactive prompts at call time.
    """
    final_host = _resolve_api_host(
        cwd=cwd,
        flag_host=host,
        prompt=False,
    )
    store = _token_store(cwd)
    auth = AuthClient(final_host, store=store)
    return GacClient(final_host, auth)


# ---------------------------------------------------------------------------
# Local context cache
# ---------------------------------------------------------------------------


def _cache_root(cwd: Optional[Path]) -> Path:
    """The root that owns the cache directory: the token file's home.

    Derived from :func:`token_paths` — the parent of the ``.pi/``
    directory holding the resolved tokens file — so the cache lives
    next to the token file: project-local when a local token file
    exists, the pi home otherwise. Cache entries are host-bound, so a
    shared home cache cannot serve another server's documents.
    """
    return pi_cache_root(token_paths(cwd).tokens_path)


def _cache_api_host(
    cwd: Optional[Path], flag_host: Optional[str]
) -> Optional[str]:
    """Return the API host a cached payload belongs to, or ``None``.

    The token file is the only record of which backend this workspace
    talks to, so it is also the only thing that can bind a cache entry to
    a server. When it is missing or unreadable there is nothing to bind
    to: the cache is bypassed entirely (every read fetches) rather than
    risking another server's persona being served as your own.

    An explicit ``--host`` wins over the stored host — that is the host
    the read will actually hit, so that is what the entry must match.
    """
    store = _token_store(cwd)
    saved = store.load()
    if saved is None or not saved.api_host:
        return None
    return flag_host or saved.api_host


def _cached_read(
    cwd: Optional[Path],
    host: Optional[str],
    key: str,
    fetch: Callable[[], Any],
    *,
    model: Any,
    fresh: bool = False,
) -> Any:
    """Read ``key`` through the local context cache, parsed as ``model``.

    Warm (within :data:`my_extensions._context_cache.CACHE_TTL`, bound to
    the same host) costs no network at all; otherwise ``fetch`` runs and
    its result is cached. A failing fetch propagates — stale content is
    never served in its place, because "the fetch failed" is exactly the
    signal the caller needs to see.

    ``fetch`` returns the serialised response body (so a warm read renders
    exactly like a cold one, ``path`` / ``uid`` included), or ``None`` when
    the target does not exist server-side. The result is parsed into
    ``model``; ``None`` in, ``None`` out.

    A cached payload that no longer matches the model — written by a
    different CLI version, or hand-edited — would otherwise raise on every
    read and poison the entry forever. It is dropped and refetched once;
    if the server's own answer doesn't parse, that error is real and is
    raised.
    """
    payload = context_cache.read(
        _cache_root(cwd),
        CACHE_DIR,
        key,
        fetch,
        host=_cache_api_host(cwd, host),
        fresh=fresh,
    )
    if payload is None:
        return None
    try:
        return model.model_validate_json(payload)
    except ValidationError:
        pass
    # Drop the entry and take the server's answer, caching *that* so the
    # next read is warm again instead of permanently broken.
    context_cache.invalidate(_cache_root(cwd), CACHE_DIR, key)
    payload = context_cache.read(
        _cache_root(cwd),
        CACHE_DIR,
        key,
        fetch,
        host=_cache_api_host(cwd, host),
        fresh=True,
    )
    if payload is None:
        return None
    return model.model_validate_json(payload)


def _invalidate_cache(cwd: Optional[Path], key: str) -> bool:
    """Drop ``key``'s cache entry after a successful mutation."""
    return context_cache.invalidate(_cache_root(cwd), CACHE_DIR, key)


__all__ = [
    "CACHE_DIR",
    "_cached_read",
    "_err",
    "_invalidate_cache",
    "_resolve_api_host",
    "_resolve_client",
    "_resolve_ui_host",
    "_token_store",
]
