"""HTTP client wrapping the GAC (genesis-agent-context) REST API.

Centralizes bearer-token injection, JSON encoding, response parsing and
error normalization. Methods map 1:1 to the REST operations.

The client takes an injected ``httpx.Client`` (default: a fresh one per
request) so tests can substitute an ``httpx.MockTransport``.

Two protocol details worth knowing:

- The ``protocol`` document has a pinned surface (``/protocol``) but
  older deployments only expose it as ``/profile/protocol``. The
  client tries the pinned path first and falls back to the
  ``/profile/{target}`` path on a 404.
- The journal API has no "get-or-create by day" endpoint. The CLI
  implements the auto-create behaviour on top of
  ``GET /journals`` + ``POST /journals`` + ``POST /journals/{uid}/append``
  (see :meth:`GacClient.ensure_day_entry`).
"""

from __future__ import annotations

from typing import Any, Optional

import httpx

from ..auth import AuthClient, StoredTokens
from ..models import (
    JournalEntryCreateIn,
    JournalEntryOut,
    JournalEntryUpdateIn,
    JournalListOut,
    JournalSearchOut,
    ProfileContentOut,
    ProfileEditIn,
    ProfileHistoryOut,
    ProfileRestoreIn,
    ProfileRestoreOut,
    ProfileWriteIn,
    ProfileWriteOut,
)


class GacAPIError(Exception):
    """Raised when the GAC API returns a 4xx or 5xx response."""

    def __init__(self, status: int, body: Any, message: str) -> None:
        self.status = status
        self.body = body
        super().__init__(message)

    def __str__(self) -> str:
        return f"HTTP {self.status}: {self._short_body()}"

    def _short_body(self) -> str:
        if isinstance(self.body, dict) and "detail" in self.body:
            d = self.body["detail"]
            return d if isinstance(d, str) else str(d)
        return str(self.body)[:200]


#: Candidate URL prefixes per profile-store target, most specific first.
#:
#: ``protocol`` has its own pinned router (``/protocol``) on current
#: GAC builds; deployments without that router still serve the document
#: under ``/profile/protocol``. The client tries them in order and
#: falls back on a 404.
TARGET_PATHS: dict[str, tuple[str, ...]] = {
    "profile": ("/profile/profile",),
    "protocol": ("/protocol", "/profile/protocol"),
}


class GacClient:
    """Thin wrapper around the GAC REST API.

    Auth is managed automatically: bearer tokens are injected on every
    request, expired tokens are refreshed, and the caller can pass a
    username/password as a fallback if no usable tokens exist.
    """

    def __init__(
        self,
        api_host: str,
        auth: AuthClient,
        *,
        client: Optional[httpx.Client] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
    ) -> None:
        self.api_host = api_host.rstrip("/")
        self.auth = auth
        self._external_client = client
        self._owns_client = client is None
        self._username = username
        self._password = password

    # ------------------------------------------------------------------
    # Low-level request handling
    # ------------------------------------------------------------------

    def _client(self) -> httpx.Client:
        if self._external_client is not None:
            return self._external_client
        return httpx.Client(timeout=30.0)

    def close(self) -> None:
        if self._external_client is not None:
            self._external_client.close()

    def __enter__(self) -> "GacClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _ensure_auth(self) -> StoredTokens:
        return self.auth.ensure_authenticated(
            self._username,
            self._password,
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        query: Optional[dict] = None,
        json: Any = None,
        allow_404: bool = False,
    ) -> httpx.Response:
        try:
            tokens = self._ensure_auth()
        except RuntimeError as e:
            # Surface expired-token / no-credentials failures as a clean
            # 401 with a hint to re-login, instead of letting a stack
            # trace bubble out of every CLI command.
            raise GacAPIError(
                401,
                {"detail": str(e)},
                "Authentication required",
            ) from e
        # Drop None values from query params.
        if query:
            query = {k: v for k, v in query.items() if v is not None}
        url = f"{self.api_host}{path}"
        headers = {"Authorization": f"Bearer {tokens.access_token}"}
        if json is not None:
            headers["Content-Type"] = "application/json"
        client = self._client()
        try:
            resp = client.request(
                method, url, params=query, json=json, headers=headers
            )
        except httpx.HTTPError as e:
            # Transport-level failures (connection refused, DNS, timeout)
            # would otherwise escape as an unhandled exception and print a
            # Rich traceback. Wrap them so the CLI can print a one-line
            # error like every other API failure. Status 0 marks
            # "never reached the server".
            raise GacAPIError(
                0,
                {"detail": str(e)},
                f"{method} {path} failed: {type(e).__name__}",
            ) from e
        finally:
            if self._owns_client:
                client.close()

        if resp.status_code == 404 and allow_404:
            return resp
        if resp.status_code >= 400:
            try:
                body = resp.json()
            except Exception:
                body = resp.text
            raise GacAPIError(resp.status_code, body, f"{method} {path} failed")
        return resp

    def _request_any(
        self,
        method: str,
        paths: tuple[str, ...],
        *,
        query: Optional[dict] = None,
        json: Any = None,
        allow_404: bool = False,
    ) -> httpx.Response:
        """Try ``paths`` in order, falling back to the next one on a 404.

        The last path's response is returned (or raised) — a 404 from
        the final candidate is a real "not found", not a routing
        problem.
        """
        for index, path in enumerate(paths):
            resp = self._request(
                method, path, query=query, json=json, allow_404=True
            )
            is_last = index == len(paths) - 1
            if resp.status_code == 404 and not is_last:
                # This route isn't deployed on this server; try the
                # next candidate.
                continue
            if resp.status_code == 404 and allow_404:
                return resp
            if resp.status_code >= 400:
                try:
                    body = resp.json()
                except Exception:
                    body = resp.text
                raise GacAPIError(
                    resp.status_code, body, f"{method} {path} failed"
                )
            return resp
        # Unreachable: the last candidate always returns or raises.
        raise GacAPIError(404, {"detail": "Not Found"}, f"{method} failed")

    # ------------------------------------------------------------------
    # Auth (passthrough for explicit setup flows)
    # ------------------------------------------------------------------

    def login(self, password: str) -> StoredTokens:
        """Force a fresh login. Use ``auth.login`` directly for setup flows."""
        if not self._username:
            raise RuntimeError("Username required to log in.")
        return self.auth.login(self._username, password)

    def logout(self) -> None:
        self.auth.logout()

    # ------------------------------------------------------------------
    # Journals
    # ------------------------------------------------------------------

    def list_journals(
        self,
        *,
        type: Optional[str] = None,
        date_start: Optional[str] = None,
        date_end: Optional[str] = None,
        search_query: Optional[str] = None,
        sort_by: Optional[str] = None,
        order: Optional[str] = None,
        offset: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> JournalListOut:
        """List journal entries (``GET /journals``).

        ``date_start`` / ``date_end`` filter on the day anchor
        (``reference_date``), which for the three day-anchored types
        equals the entry's ``date``.
        """
        query = {
            "type": type,
            "date_start": date_start,
            "date_end": date_end,
            "search_query": search_query,
            "sort_by": sort_by,
            "order": order,
            "offset": offset,
            "limit": limit,
        }
        resp = self._request("GET", "/journals", query=query)
        return JournalListOut(**resp.json())

    def read_journal(self, uid: str) -> Optional[JournalEntryOut]:
        """Read one entry by UID. Returns ``None`` when it doesn't exist."""
        resp = self._request("GET", f"/journals/{uid}", allow_404=True)
        if resp.status_code == 404:
            return None
        return JournalEntryOut(**resp.json())

    def create_journal(self, body: JournalEntryCreateIn) -> JournalEntryOut:
        """Create an entry (``POST /journals``).

        The server enforces one entry per (type, day) for all three
        day-anchored types and 400s on a duplicate. ``memory-synthesis``
        is the exception: it upserts (the old entry is deleted, the new
        one gets a fresh UID).
        """
        resp = self._request(
            "POST", "/journals", json=body.model_dump(mode="json")
        )
        return JournalEntryOut(**resp.json())

    def update_journal(
        self, uid: str, body: JournalEntryUpdateIn
    ) -> JournalEntryOut:
        """Update an entry's title / content (``PATCH /journals/{uid}``)."""
        resp = self._request(
            "PATCH",
            f"/journals/{uid}",
            json=body.model_dump(mode="json", exclude_unset=True),
        )
        return JournalEntryOut(**resp.json())

    def delete_journal(self, uid: str) -> bool:
        """Delete an entry. Returns True if deleted, False if not found."""
        resp = self._request(
            "DELETE", f"/journals/{uid}", allow_404=True
        )
        return resp.status_code != 404

    def append_journal(self, uid: str, content: str) -> JournalEntryOut:
        """Append a markdown block to an entry (``POST /journals/{uid}/append``).

        The server appends after a ``\\n\\n---\\n\\n`` separator. 404 when
        the entry doesn't exist; 400 for a ``memory-synthesis`` entry
        (append is not meaningful there — use write instead).
        """
        resp = self._request(
            "POST", f"/journals/{uid}/append", json={"content": content}
        )
        return JournalEntryOut(**resp.json())

    def search_journals(
        self,
        query: str,
        *,
        type: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> JournalSearchOut:
        """Full-text search (``GET /journals/search``).

        Token-scored: whole-word +2, suffix +1, substring +1; tokens
        shorter than three characters are ignored.
        """
        params = {
            "q": query,
            "type": type,
            "from": date_from,
            "to": date_to,
            "limit": limit,
        }
        resp = self._request("GET", "/journals/search", query=params)
        return JournalSearchOut(**resp.json())

    # ------------------------------------------------------------------
    # Day-anchored helpers
    # ------------------------------------------------------------------

    def find_day_entry(
        self, type: str, date: str
    ) -> Optional[JournalEntryOut]:
        """Return the (type, day) entry, or ``None`` when it doesn't exist.

        The API has no "resolve by (type, date)" endpoint for every
        type, so this filters the day-anchored list instead.
        """
        out = self.list_journals(
            type=type, date_start=date, date_end=date, limit=2
        )
        return out.items[0] if out.items else None

    def ensure_day_entry(
        self,
        type: str,
        date: str,
        *,
        content: str = "",
        title: Optional[str] = None,
    ) -> JournalEntryOut:
        """Return the (type, day) entry, creating it when missing.

        This is the auto-create half of the ``memory append`` /
        ``handover append`` fast path: the day may not have started
        yet, and the append must still work.

        ``content`` is the starter content for the new entry. The CLI
        passes the day's header template so the server's append
        separator lands under a heading instead of at the top of an
        empty document. An existing entry is returned untouched.
        """
        existing = self.find_day_entry(type, date)
        if existing is not None:
            return existing
        return self.create_journal(
            JournalEntryCreateIn(
                type=type,
                date=_as_date(date),
                content=content,
                title=title,
            )
        )

    # ------------------------------------------------------------------
    # Profile store (persona + protocol)
    # ------------------------------------------------------------------

    def read_target(self, target: str) -> Optional[ProfileContentOut]:
        """Read the canonical document for ``target``.

        Returns ``None`` when the document does not exist on the server
        (404). Pass ``allow_404=False`` to surface the 404 as a
        :class:`GacAPIError`.
        """
        resp = self._request_any(
            "GET", TARGET_PATHS[target], allow_404=True
        )
        if resp.status_code == 404:
            return None
        return ProfileContentOut(**resp.json())

    def write_target(
        self, target: str, body: ProfileWriteIn
    ) -> ProfileWriteOut:
        """Overwrite the canonical document (snapshots on write)."""
        resp = self._request_any(
            "PUT", TARGET_PATHS[target], json=body.model_dump(mode="json")
        )
        return ProfileWriteOut(**resp.json())

    def edit_target(
        self, target: str, body: ProfileEditIn
    ) -> ProfileWriteOut:
        """Surgical ``old_text`` → ``new_text`` replacement."""
        resp = self._request_any(
            "PATCH",
            TARGET_PATHS[target],
            json=body.model_dump(mode="json", exclude_unset=True),
        )
        return ProfileWriteOut(**resp.json())

    def target_history(
        self, target: str, *, limit: Optional[int] = None
    ) -> ProfileHistoryOut:
        """List snapshots for ``target`` (newest first)."""
        paths = tuple(f"{p}/history" for p in TARGET_PATHS[target])
        resp = self._request_any("GET", paths, query={"limit": limit})
        return ProfileHistoryOut(**resp.json())

    def restore_target(
        self, target: str, body: ProfileRestoreIn
    ) -> ProfileRestoreOut:
        """Apply a previous snapshot to the canonical document."""
        paths = tuple(f"{p}/restore" for p in TARGET_PATHS[target])
        resp = self._request_any(
            "POST", paths, json=body.model_dump(mode="json")
        )
        return ProfileRestoreOut(**resp.json())


def _as_date(value: str):
    """Parse a ``YYYY-MM-DD`` string into a ``datetime.date``."""
    from datetime import date as _date

    try:
        return _date.fromisoformat(value)
    except ValueError as e:
        raise ValueError(f"Invalid date {value!r}: {e}") from None


__all__ = ["GacAPIError", "GacClient", "TARGET_PATHS"]
