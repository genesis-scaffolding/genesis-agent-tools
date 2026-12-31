"""TTL'd local cache for the context documents the CLIs read at session start.

Why this exists
---------------
The ``assistant`` pi extension shells out to the ``gac`` and ``genesis``
CLIs on every session start, and cptr resumes pi once per user message.
Persona / protocol / profile / memory are therefore re-fetched from their
backends on *every* user message. One network blip flips the rendered
system prompt to its "unavailable" variant, which invalidates the LLM's
prefix cache and re-prices the whole conversation.

Caching the fetched payloads next to the token file (the ``.pi/``
directory holding it — a workspace's, or the pi home's when no workspace
holds one) takes the network off the hot path: a warm read is a file
read.

Layout
------
``<root>/.pi/<cache_dir>/<key>.json`` — one file per target, where
``<root>`` is the workspace (or the home directory, for a pi-home token)::

    <workspace>/.pi/gac-cache/persona.json
    <workspace>/.pi/gac-cache/protocol.json
    <workspace>/.pi/gac-cache/memory-2026-10-22.json
    <workspace>/.pi/gac-cache/synthesis-2026-10-22.json
    <workspace>/.pi/genesis-cache/profile.json
    <workspace>/.pi/genesis-cache/life_story.json
    ~/.pi/gac-cache/persona.json  (pi-home token)

Each file holds ``{"host": ..., "fetched_at": <ISO 8601>, "content": <str>}``.

``content`` is an **opaque payload string** — this module never
interprets it. The calling CLI decides what a payload is. Both CLIs cache
the *serialised response body* rather than just the document text, so a
warm read renders byte-identically to a cold one (the ``path`` / ``uid``
fields the renderers emit are part of the response, not an afterthought).

``host`` binds the file to the backend it came from. Callers pass the
host their token store is pointed at; when the token file is missing or
unreadable they pass ``None``, which makes the cache unusable (every
read fetches) rather than serving content that may belong to a different
server.

Read semantics
--------------
:meth:`read` is a three-way decision:

1. cache file present **and** its ``host`` matches **and** age < TTL →
   return the payload with **zero network**.
2. otherwise (missing / expired / host mismatch) → call ``fetch``:
   - success → store it (atomically) and return it. If the stored payload
     is byte-identical to what we just fetched, the file is left untouched
     — nothing changed, and an out-of-band remote mutation shows up as an
     update;
   - failure → propagate, unchanged.
3. ``fresh=True`` skips the cache read entirely: always fetch, update the
   cache on success, fail hard otherwise.

The no-stale-fallback rule in (2) is deliberate, not an oversight. An
expired-TTL fetch failure is the signal that the backend is down; masking
it with day-old content hides an outage behind a healthy-looking prompt.
Mutating commands call :meth:`invalidate` on success so the cache never
serves content the caller has just changed.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional, Union

from .utils.fs import read_json, write_json


#: How long a cached payload stays fresh. One day: long enough to cover a
#: working day of session starts (the whole point — the prefix cache must
#: survive), short enough that a persona edit made outside this CLI shows
#: up tomorrow without anyone thinking about it.
CACHE_TTL: timedelta = timedelta(hours=24)

#: Sub-directory names under the cache root's ``.pi/`` owned by each CLI. They are
#: separate so the two backends never share a namespace.
GAC_CACHE_DIR = "gac-cache"
GENESIS_CACHE_DIR = "genesis-cache"


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


def cache_dir(cwd: Union[Path, str], name: str) -> Path:
    """Return ``<cwd>/.pi/<name>`` — the cache directory for one CLI."""
    return Path(cwd) / ".pi" / name


def cache_path(cwd: Union[Path, str], name: str, key: str) -> Path:
    """Return the cache file for ``key``.

    ``key`` becomes a filename, so it is validated: no separators, no
    dot-files, nothing that could escape the cache directory. Keys are
    built by the CLIs from validated inputs (a command group name plus a
    ``YYYY-MM-DD`` day, or a validated profile target), so this is a
    backstop rather than a gate.
    """
    return cache_dir(cwd, name) / f"{_safe_key(key)}.json"


def _safe_key(key: str) -> str:
    if not key or key in (".", "..") or key.startswith("."):
        raise ValueError(f"Unusable cache key: {key!r}")
    if "/" in key or "\\" in key or "\x00" in key:
        raise ValueError(f"Unusable cache key: {key!r}")
    return key


# ---------------------------------------------------------------------------
# Read / write
# ---------------------------------------------------------------------------


def read(
    cwd: Union[Path, str],
    name: str,
    key: str,
    fetch: Callable[[], Optional[str]],
    *,
    host: Optional[str] = None,
    fresh: bool = False,
) -> Optional[str]:
    """Return the payload for ``key``, fetching it only when the cache misses.

    Args:
        cwd: workspace root; the cache lives under ``<cwd>/.pi/``.
        name: cache directory name (see :data:`GAC_CACHE_DIR`).
        key: target key, e.g. ``"persona"`` or ``"memory-2026-10-22"``.
        fetch: called with no arguments on a miss. Returns the payload
            string, or ``None`` when there is nothing to cache (a
            document that does not exist yet). May raise — the
            exception propagates untouched, with no stale fallback.
        host: the backend the payload belongs to. ``None`` means "unknown
            host" and disables the cache entirely (every read fetches).
        fresh: bypass the cache read; always fetch, still update on
            success.

    Returns:
        The cached or freshly fetched payload, or ``None`` when the fetch
        reported nothing to cache.
    """
    path = cache_path(cwd, name, key)
    if not fresh:
        payload = _hit(path, host=host)
        if payload is not None:
            return payload
    content = fetch()
    if content is None:
        return None
    _store(path, host=host, content=content)
    return content


def invalidate(
    cwd: Union[Path, str],
    name: str,
    key: str,
) -> bool:
    """Drop the cache file for ``key``. Returns True when a file was removed.

    A missing file is not an error — invalidating something that was
    never cached is the common case. Any other ``OSError`` propagates: a
    cache entry we failed to delete would be served as stale content for
    up to a TTL, which is worse than a loud failure on a command that has
    already changed the document.
    """
    path = cache_path(cwd, name, key)
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


def _now() -> datetime:
    """Current UTC time. Indirection so tests can freeze the clock."""
    return datetime.now(timezone.utc)


def _hit(path: Path, *, host: Optional[str]) -> Optional[str]:
    """Return the cached payload when it is fresh and bound to ``host``."""
    if host is None:
        # No usable token store → we cannot tell whose content this is.
        return None
    data = read_json(path)
    if not isinstance(data, dict):
        return None
    if data.get("host") != host:
        return None
    content = data.get("content")
    if not isinstance(content, str):
        return None
    fetched_at = _parse_timestamp(data.get("fetched_at"))
    if fetched_at is None:
        return None
    if _now() - fetched_at >= CACHE_TTL:
        return None
    return content


def _store(path: Path, *, host: Optional[str], content: str) -> bool:
    """Write the payload to the cache. Returns True when the file changed.

    An identical payload leaves the file (and its ``fetched_at``) alone —
    the content is what callers render, so churning the file on every
    expiry would add noise for nothing. A *different* payload means the
    remote was mutated out of band (by another CLI, another machine, or
    the server itself); it is written silently, because the caller asked
    for this key's current content and that is what it got.
    """
    existing = read_json(path)
    if (
        isinstance(existing, dict)
        and existing.get("host") == host
        and existing.get("content") == content
    ):
        return False
    write_json(
        path,
        {
            "host": host,
            "fetched_at": _now().isoformat(),
            "content": content,
        },
    )
    return True


def _parse_timestamp(raw: object) -> Optional[datetime]:
    """Parse an ISO 8601 timestamp; ``None`` when absent or unparseable."""
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


__all__ = [
    "CACHE_TTL",
    "GAC_CACHE_DIR",
    "GENESIS_CACHE_DIR",
    "cache_dir",
    "cache_path",
    "invalidate",
    "read",
]