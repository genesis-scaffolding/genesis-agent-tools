"""Shared helpers for the ``genesis`` CLI command tree.

Lives outside :mod:`genesis.cli` so the sub-package CLIs
(``genesis.profile.*`` in particular) can import these helpers
without creating a circular import. :mod:`genesis.cli`,
:mod:`genesis.profile.cli`, :mod:`genesis.recurrences.cli` and every
command module under :mod:`genesis.commands` pull from here.

This is the **single** shared-helper module of the genesis CLI: the
text-input resolution, the JSON printing, the enum resolvers, the
datetime parsing and the token-store lookup all live here, so no two
command modules define the same helper twice.

Keep this module dependency-light — no typer-specific logic beyond
what's needed to print an error and exit, and no top-level imports
of anything that imports the rest of the CLI.
"""

from __future__ import annotations

import json
import sys
from datetime import timezone
from pathlib import Path
from typing import Any, Callable, NoReturn, Optional

import typer
from pydantic import ValidationError

from .. import _context_cache as context_cache
from ..utils.pi_paths import pi_cache_root
from ..utils.files import (
    resolve_required_text_input,
    resolve_text_input,
)
from ..utils.urls import InvalidBaseUrl, normalize_base
from .api.client import GenesisClient
from .auth import AuthClient, TokenStore, token_paths
from .dates import (
    format_for_display,
    parse_user_datetime,
    resolve_timezone,
)
from .models import (
    STAT_IDS,
    EntryType,
    StatisticsPeriod,
    Status,
    XpEventKind,
)


#: Cache sub-directory under the token file's ``.pi/`` for the genesis profile
#: documents (``profile`` / ``life_story``).
CACHE_DIR = "genesis-cache"

#: Default page size when the user doesn't pass --limit. Keeps list output
#: readable in the agent's context window and predictable across endpoints
#: (the server-side defaults vary by endpoint: tasks=100, journals=50,
#: projects=20, time_log=100). 30 is a conservative default that still
#: fits comfortably in most agent turns.
DEFAULT_PAGE_SIZE: int = 30


# ---------------------------------------------------------------------------
# Error / exit
# ---------------------------------------------------------------------------


def _err(msg: str) -> NoReturn:
    """Print ``msg`` to stderr and exit 1.

    Shared by every command in the genesis CLI tree — the convention
    is "one-line friendly message on stderr, exit 1, never a
    traceback" for user-input problems. Infrastructure errors
    (network down, malformed JSON, etc.) surface as
    :class:`genesis.api.client.GenesisAPIError` instead.

    Annotated ``NoReturn`` (it always raises) so the resolver helpers
    below are understood to never fall through, and so this function
    satisfies the ``Callable[[str], NoReturn]`` error callback that
    :mod:`my_extensions.utils.files` expects.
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
    and an explicit ``cwd`` is a hard pin at ``<cwd>/.pi/``. Every
    command that needs the tokens file goes through here.
    """
    return TokenStore(token_paths(cwd).tokens_path)


def _resolve_api_host(
    *,
    cwd: Optional[Path],
    flag_host: Optional[str],
    prompt: bool = True,
) -> str:
    """Resolve the genesis API host.

    Precedence:
      1. ``--host`` flag (explicit)
      2. ``api_host`` persisted in the resolved tokens file (the
         nearest ancestor ``.pi/genesis-tokens.json``, or the pi
         home's when no ancestor has one; a legacy ``host`` key is
         accepted — it is migrated on load)
      3. Interactive prompt (when ``prompt=True``; login flow only)
      4. Error — every command must either know the host or have
         already logged in successfully once.

    Single source of truth: the host lives inside the tokens file,
    set at login time. No TOML config, no XDG fallback — the previous
    layering could drift (and did, in practice), so it's gone. The
    pi home is the only shared location, and a project-local tokens
    file always wins over it.
    """
    if flag_host:
        return flag_host
    store = _token_store(cwd)
    saved = store.load()
    if saved and saved.api_host:
        return saved.api_host
    if prompt:
        return typer.prompt("Genesis API host (e.g. https://genesis.example.com)")
    _err(
        "Not authenticated. Run `genesis auth login --host <URL>` to set up."
    )


def _resolve_ui_host(
    *,
    cwd: Optional[Path],
    flag_ui_host: Optional[str],
    prompt: bool = False,
) -> str:
    """Resolve the genesis UI host (a full URL).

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
            typer.prompt("Genesis UI host (e.g. http://localhost:3000)")
        )
    _err(
        "No UI host configured for this workspace. Run `genesis config "
        "set-ui-host <url>` (a full URL, e.g. http://localhost:3000) or "
        "re-run `genesis auth login`."
    )


def _normalize_ui_host(url: str) -> str:
    """Validate a UI base URL and strip its trailing slash."""
    try:
        return normalize_base(url)
    except InvalidBaseUrl as e:
        _err(f"Invalid UI host: {e}")


#: The client opened by the running command. The CLI runs one command
#: per process, so the client is closed when the command returns (see
#: :func:`close_clients`). The client keeps one keep-alive HTTP
#: connection, so it has to be closed explicitly.
_open_client: Optional[GenesisClient] = None


def _resolve_client(
    cwd: Optional[Path],
    host: Optional[str],
) -> GenesisClient:
    """Build a :class:`GenesisClient` from CLI flags + tokens.

    Username and password are not stored — the access token alone
    authenticates as the right user. Login (the only command that
    needs username + password) reads them from ``--user`` /
    ``--password`` flags or interactive prompts at call time.

    The client is registered so :func:`close_clients` can close its
    keep-alive connection when the command is done.
    """
    global _open_client
    final_host = _resolve_api_host(
        cwd=cwd,
        flag_host=host,
        prompt=False,
    )
    store = _token_store(cwd)
    auth = AuthClient(final_host, store=store)
    if _open_client is not None:
        # A previous command in this process left a client behind.
        _open_client.close()
    _open_client = GenesisClient(final_host, auth)
    return _open_client


def close_clients() -> None:
    """Close the client this CLI invocation opened.

    The genesis client keeps one keep-alive HTTP connection for the
    lifetime of the instance, so the CLI closes it when the command
    returns instead of leaving the socket dangling.
    """
    global _open_client
    if _open_client is not None:
        _open_client.close()
        _open_client = None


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
    risking another server's profile being served as your own.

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
    exactly like a cold one, ``path`` included), or ``None`` when the
    target does not exist server-side. The result is parsed into ``model``;
    ``None`` in, ``None`` out.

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


# ---------------------------------------------------------------------------
# Text input (flag / file pairs)
# ---------------------------------------------------------------------------


def _read_input(
    flag_value: Optional[str],
    file_value: Optional[Path],
    *,
    flag_name: str,
    file_name: str,
) -> Optional[str]:
    """Resolve a text flag against its file counterpart.

    Thin wrapper over :func:`my_extensions.utils.files.resolve_text_input`
    that turns the shared failure into the genesis CLI's one-line error
    convention (message on stderr, exit 1). Returns ``None`` when
    neither side was given; required-ness is the caller's job.
    """
    return resolve_text_input(
        flag_value, file_value,
        flag_name=flag_name, file_name=file_name,
        on_error=_err,
    )


def _read_required(
    flag_value: Optional[str],
    file_value: Optional[Path],
    *,
    flag_name: str,
    file_name: str,
) -> str:
    """Resolve a text flag against its file counterpart; one is required."""
    return resolve_required_text_input(
        flag_value, file_value,
        flag_name=flag_name, file_name=file_name,
        on_error=_err,
    )


def _read_batch(batch: Optional[str]) -> list[Any]:
    """Parse a --batch argument as a JSON array.

    ``-`` reads the full stdin. A path reads from disk. ``None`` returns [].

    A missing / unreadable file and a malformed JSON payload are both
    reported through :func:`_err` — one line on stderr, exit 1 — so a
    bad ``--batch`` never reaches the user as a Python traceback.
    """
    if batch is None:
        return []
    if batch == "-":
        try:
            raw = sys.stdin.read()
        except (OSError, UnicodeDecodeError) as e:
            _err(f"Cannot read --batch input from stdin: {e}")
    else:
        try:
            raw = Path(batch).read_text()
        except OSError as e:
            _err(f"Cannot read --batch file {batch!r}: {e.strerror or e}")
        except UnicodeDecodeError:
            _err(f"Cannot read --batch file {batch!r}: not valid UTF-8 text.")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        _err(f"Invalid JSON in --batch input: {e}")
    if not isinstance(data, list):
        _err(f"--batch expects a JSON array, got {type(data).__name__}")
    return data


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


def _print_or_json(text_or_obj, as_json: bool) -> None:
    """Print ``text_or_obj`` as JSON if ``as_json``, else echo ``str``."""
    if as_json:
        typer.echo(json.dumps(text_or_obj, indent=2, default=str))
    else:
        typer.echo(str(text_or_obj))


# ---------------------------------------------------------------------------
# Enum / id resolution
# ---------------------------------------------------------------------------


def _resolve_status(s: str) -> Status:
    """Convert a kebab-case status string to the enum, with friendly errors."""
    try:
        return Status(s)
    except ValueError:
        valid = ", ".join(x.value for x in Status)
        _err(f"Invalid status {s!r}. Valid: {valid}")


def _resolve_entry_type(s: str) -> EntryType:
    try:
        return EntryType(s)
    except ValueError:
        valid = ", ".join(x.value for x in EntryType)
        _err(f"Invalid entry type {s!r}. Valid: {valid}")


def _resolve_statistics_period(s: str) -> StatisticsPeriod:
    try:
        return StatisticsPeriod(s)
    except ValueError:
        valid = ", ".join(x.value for x in StatisticsPeriod)
        _err(f"Invalid stats period {s!r}. Valid: {valid}")


def _resolve_stat_id(s: str) -> str:
    """Validate a --stat-id against the five stat ids in the game config.

    The set is fixed (``STAT_IDS``) — the game layer doesn't accept
    custom stat ids. Failing fast at the CLI layer keeps a typo from
    turning into an HTTP 400 round trip.
    """
    if s not in STAT_IDS:
        valid = ", ".join(STAT_IDS)
        _err(f"Invalid stat id {s!r}. Valid: {valid}")


def _resolve_xp_kind(s: str) -> XpEventKind:
    try:
        return XpEventKind(s)
    except ValueError:
        valid = ", ".join(x.value for x in XpEventKind)
        _err(f"Invalid XP kind {s!r}. Valid: {valid}")


# ---------------------------------------------------------------------------
# Datetime parsing
# ---------------------------------------------------------------------------


def _utc_iso(dt) -> str:
    """Serialize a datetime to UTC ISO 8601 for the wire."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=resolve_timezone())
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_filter_dt(
    value: Optional[str], *, end_of_day: bool
) -> Optional[tuple[str, str]]:
    """Parse a user-supplied datetime filter.

    Returns a ``(wire_str, display_str)`` tuple, or ``None`` when
    ``value`` is ``None``. Errors out via ``_err`` on unparseable
    input so the agent sees a clean message instead of a 422 from
    the server.

    - ``wire_str`` — UTC ISO 8601 with the trailing ``Z``, what the
      API expects on the wire.
    - ``display_str`` — local-tz formatted string with the TZ label
      (e.g. ``2026-09-11 00:00 ACST``), what the pagination footer
      shows so the agent reads in local terms, never UTC.

    Accepted input forms (matching :func:`parse_user_datetime`):

    - ``YYYY-MM-DD`` (date only) — end-of-day or start-of-day in the
      user's local TZ, depending on ``end_of_day``.
    - ``YYYY-MM-DDTHH:MM:SS`` (naive ISO) — assumed local TZ.
    - ``YYYY-MM-DDTHH:MM:SS+HH:MM`` or ``...Z`` (TZ-aware) — used as-is.
    """
    if value is None:
        return None
    try:
        dt = parse_user_datetime(value, end_of_day=end_of_day)
    except ValueError as e:
        _err(f"Invalid datetime {value!r}: {e}")
    return _utc_iso(dt), format_for_display(dt)


def _parse_dt_to_wire(value: str, *, end_of_day: bool = False) -> str:
    """Parse a user datetime into a UTC ISO 8601 wire string.

    Same conventions as the rest of the CLI: naive inputs are assumed
    local TZ (``GENESIS_TIMEZONE`` / system), explicit offsets honored
    as-is, date-only inputs are start-of-day (or end-of-day) local.
    """
    parsed = _parse_filter_dt(value, end_of_day=end_of_day)
    if parsed is None:  # unreachable: ``value`` is never None here
        _err(f"Invalid datetime {value!r}")
    return parsed[0]


__all__ = [
    "CACHE_DIR",
    "DEFAULT_PAGE_SIZE",
    "_cached_read",
    "_err",
    "_invalidate_cache",
    "_parse_dt_to_wire",
    "_parse_filter_dt",
    "_print_or_json",
    "_read_batch",
    "_read_input",
    "_read_required",
    "_resolve_api_host",
    "_resolve_client",
    "_resolve_entry_type",
    "_resolve_stat_id",
    "_resolve_status",
    "_resolve_statistics_period",
    "_resolve_ui_host",
    "_resolve_xp_kind",
    "_token_store",
    "_utc_iso",
    "close_clients",
]
