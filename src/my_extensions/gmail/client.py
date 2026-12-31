"""Gmail API wrapper.

Holds the OAuth config, current tokens, and an injected fetch impl. On
every API call:

1. If tokens missing → raise :class:`GmailAuthRequiredError` (the CLI
   prints "run ``gmail auth``" and exits 1).
2. If access token stale → refresh.
3. Try the request. On 401, refresh once and retry.
4. Persist refreshed tokens so the next call doesn't have to refresh.

Each tool (list / get / mark-read) is a thin wrapper that builds the
request and parses the response. The list / get / mark URL and body
building is pure enough that we expose it via helpers, but the heavy
response parsing lives in :mod:`.format`.
"""

from __future__ import annotations

import os
import shlex
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional, Sequence, Tuple

import httpx

from .format import GmailMessage, render_list, render_message
from .storage import (
    GMAIL_API_BASE,
    GmailConfig,
    GmailOAuthError,
    GmailTokens,
    is_token_fresh,
    load_tokens,
    refresh_access_token,
    save_tokens,
)


# Gmail's batchModify endpoint caps at 1000 IDs per call.
BATCH_MARK_READ_LIMIT = 1000


# OAuth errors that are temporary at the endpoint. These are worth one
# bounded retry; the refresh token itself has not been rejected.
TRANSIENT_OAUTH_STATUSES = frozenset({429, 500, 502, 503, 504})

# OAuth errors that require a configuration change, not another refresh
# attempt and not a plain re-authorisation.
OAUTH_CONFIG_ERROR_CODES = frozenset({
    "unauthorized_client",
    "invalid_scope",
    "access_denied",
})


# ---------------------------------------------------------------------------
# Error types
# ---------------------------------------------------------------------------


class GmailAuthRequiredError(RuntimeError):
    """Raised when the CLI needs the user to re-authorize.

    The CLI catches it and prints a "run ``gmail auth``" hint.

    Inherits from :class:`RuntimeError` so that callers wrapping API
    calls in a generic ``except RuntimeError`` still degrade gracefully
    to a clean error message instead of an uncaught traceback.
    Explicit ``except GmailAuthRequiredError`` handlers (in the CLI)
    fire first because Python checks except clauses in order, so the
    specific message still wins.
    """


class GmailAPIError(Exception):
    """Raised when the Gmail API returns a non-2xx response.

    Carries the parsed ``message`` from the API's error JSON body
    (e.g. ``"Invalid id value"``) so the CLI can surface a clean
    one-liner instead of the raw HTTP envelope. Falls back to the
    first 200 chars of the response text when the body isn't
    recognisable JSON.

    Attributes:
        status_code: HTTP status from the API.
        path: the URL path that was called (for diagnostics).
        api_message: the human-readable message from
            ``error.message`` if available, else None.
    """

    def __init__(
        self,
        *,
        status_code: int,
        path: str,
        api_message: Optional[str] = None,
        raw_excerpt: Optional[str] = None,
    ) -> None:
        super().__init__(self._format_message(status_code, path, api_message, raw_excerpt))
        self.status_code = status_code
        self.path = path
        self.api_message = api_message
        self.raw_excerpt = raw_excerpt

    @staticmethod
    def _format_message(
        status_code: int,
        path: str,
        api_message: Optional[str],
        raw_excerpt: Optional[str],
    ) -> str:
        # The most common case: a single ``message`` field from the
        # API's JSON error envelope. Surface it cleanly.
        if api_message:
            return api_message
        if raw_excerpt:
            return f"Gmail API {path} → HTTP {status_code}: {raw_excerpt}"
        return f"Gmail API {path} → HTTP {status_code}"


def _api_error(path: str, resp: httpx.Response) -> GmailAPIError:
    """Build a :class:`GmailAPIError` from a non-2xx response.

    Tries to extract ``error.message`` from the Gmail API's JSON
    envelope. Falls back to the raw text on malformed responses.
    """
    api_message: Optional[str] = None
    raw_excerpt: Optional[str] = None
    try:
        body = resp.json()
    except Exception:
        body = None
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and isinstance(err.get("message"), str):
            api_message = err["message"]
    if api_message is None:
        text = getattr(resp, "text", "") or ""
        if text:
            raw_excerpt = text[:200]
    return GmailAPIError(
        status_code=resp.status_code,
        path=path,
        api_message=api_message,
        raw_excerpt=raw_excerpt,
    )


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def _auth_command(cwd: str) -> str:
    """Return the copy-pasteable re-authorisation command for a workspace."""
    return f"gmail auth --cwd {shlex.quote(str(cwd))}"


def _transient_refresh_message() -> str:
    """Message for a refresh failure that another attempt may fix."""
    return (
        "Gmail token refresh failed after 2 attempts (timeout / upstream error). "
        "This looks transient — just retry the command. "
        "(Re-authorising will not help and is not needed.)"
    )


def format_refresh_failure(exc: BaseException, *, cwd: str) -> str:
    """Classify a token-refresh failure into an actionable message.

    The remedy depends on the class:

    - ``invalid_grant``: the grant is dead; re-authorise once.
    - ``invalid_client``: the client credentials are wrong; re-authorising
      with the same credentials will not help.
    - scope/permission errors: the OAuth client configuration must change.
    - transport errors and transient upstream statuses: retry the command.
    """
    auth_cmd = _auth_command(cwd)

    if isinstance(exc, GmailOAuthError):
        error_code = (exc.error_code or "").lower()
        description = exc.error_description

        if error_code == "invalid_grant":
            detail = f": {description}" if description else ""
            return (
                "Gmail refresh token is no longer valid "
                f"(invalid_grant{detail}).\n"
                f"Re-authorise now: {auth_cmd}\n"
                "If this keeps happening about every 7 days, the OAuth app is still in Testing\n"
                "publishing status — Google expires refresh tokens 7 days after consent.\n"
                "Fix once: Google Cloud Console → APIs & Services → OAuth consent screen → PUBLISH APP."
            )

        if error_code == "invalid_client":
            return (
                "Gmail OAuth client credentials were rejected (invalid_client). "
                "Re-authorising will not help — the stored client id/secret are wrong "
                "or the client was deleted/rotated. Check the OAuth client in the Cloud "
                "Console, then re-run: "
                f"`gmail auth --client-id <client-id> --client-secret <client-secret> "
                f"--cwd {shlex.quote(str(cwd))}`."
            )

        if error_code in OAUTH_CONFIG_ERROR_CODES:
            return (
                "The OAuth client is not allowed to request the gmail.modify scope "
                f"({error_code}). Check the client's type and the scopes in the OAuth "
                "consent screen."
            )

        if exc.http_status in TRANSIENT_OAUTH_STATUSES:
            return _transient_refresh_message()

        return f"Refresh failed: {exc}. Run `{auth_cmd}` to re-authorize."

    if isinstance(exc, httpx.TransportError):
        return _transient_refresh_message()

    return f"Refresh failed: {exc}. Run `{auth_cmd}` to re-authorize."


def _is_transient_refresh_error(exc: BaseException) -> bool:
    """True when one more refresh attempt is worthwhile."""
    if isinstance(exc, httpx.TransportError):
        return True
    return (
        isinstance(exc, GmailOAuthError)
        and exc.http_status in TRANSIENT_OAUTH_STATUSES
    )


def collect_ids(params: dict) -> list[str]:
    """Collapse the mark-read parameter shape into a flat array of IDs.

    Validates:

    - Exactly one of ``id`` / ``ids`` is provided (not both, not neither).
    - ``ids``, if provided, is non-empty.
    - Each item is a non-empty string.
    - Duplicates are deduped (preserving first-seen order).
    """
    has_id = bool(params.get("id"))
    has_ids = bool(params.get("ids"))

    if has_id and has_ids:
        raise ValueError(
            "gmail mark-read: provide either --id (single) or --ids (multiple), not both."
        )
    raw = [params["id"]] if has_id else list(params.get("ids") or [])
    if not raw:
        raise ValueError(
            "gmail mark-read: must provide either --id (single) or --ids (multiple)."
        )

    seen: set[str] = set()
    out: list[str] = []
    for id_ in raw:
        if not isinstance(id_, str) or not id_:
            raise ValueError("gmail mark-read: empty or non-string ID in --ids.")
        if id_ not in seen:
            seen.add(id_)
            out.append(id_)
    return out


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


# Type alias for the injected fetch. Same shape as httpx.request so
# callers can pass either.
FetchImpl = Callable[..., httpx.Response]


class GmailClient:
    """HTTP wrapper around the Gmail REST API.

    The CLI constructs one per command, injecting the workspace's
    config + a ``load_tokens_fn`` / ``save_tokens_fn`` pair bound to
    the resolved storage (``cwd=None`` walks up from the process cwd
    to the pi home; an explicit ``cwd`` pins to ``<cwd>/.pi/``).
    Network I/O is fully stubbable via ``fetch_impl``.
    """

    def __init__(
        self,
        *,
        config: GmailConfig,
        fetch_impl: Optional[FetchImpl] = None,
        now: Optional[Callable[[], int]] = None,
        load_tokens_fn: Callable[[], Optional[GmailTokens]],
        save_tokens_fn: Callable[[GmailTokens], None],
        cwd: Optional[str] = None,
    ) -> None:
        self.config = config
        self._fetch_impl: FetchImpl = fetch_impl or httpx.request
        self._now: Callable[[], int] = now or (lambda: int(time.time() * 1000))
        self._load = load_tokens_fn
        self._save = save_tokens_fn
        self.cwd = str(cwd or os.getcwd())

    # ---------------------------------------------------------------------
    # Token management
    # ---------------------------------------------------------------------

    def _get_fresh_tokens(self) -> GmailTokens:
        tokens = self._load()
        if tokens is None:
            raise GmailAuthRequiredError(
                f"No Gmail tokens found. Run `{_auth_command(self.cwd)}` to authorize."
            )
        if not is_token_fresh(tokens, self._now()):
            tokens = self._refresh(tokens)
        return tokens

    def _refresh(self, tokens: GmailTokens) -> GmailTokens:
        """Exchange the refresh token for a fresh access token.

        A transient transport failure or transient upstream status is
        retried once. Google's structured permanent rejections (such as
        ``invalid_grant``) are not retried: the grant cannot become
        valid by asking again. The failure is classified before it is
        raised so the CLI can name the right remedy.
        """
        for attempt in range(2):
            try:
                updated = refresh_access_token(
                    refresh_token=tokens.refresh_token,
                    client_id=self.config.client_id,
                    client_secret=self.config.client_secret,
                    fetch_impl=self._fetch_impl,
                    now_ms=self._now(),
                )
                merged = GmailTokens(
                    access_token=updated.access_token,
                    refresh_token=tokens.refresh_token,  # refresh response doesn't include one
                    expiry=updated.expiry,
                    # Google reuses the refresh token; its issue date does
                    # not change when the access token is refreshed.
                    refresh_obtained_at=tokens.refresh_obtained_at,
                )
                self._save(merged)
                return merged
            except Exception as exc:
                if _is_transient_refresh_error(exc) and attempt == 0:
                    continue
                raise GmailAuthRequiredError(
                    format_refresh_failure(exc, cwd=self.cwd)
                ) from exc
        # Unreachable — the loop either returns or raises.
        raise GmailAuthRequiredError(
            _transient_refresh_message()
        )

    # ---------------------------------------------------------------------
    # HTTP wrapper — handles 401 → refresh → retry
    # ---------------------------------------------------------------------

    def _authed_fetch(self, path: str, init: Optional[dict] = None) -> httpx.Response:
        init = dict(init or {})
        tokens = self._get_fresh_tokens()
        headers = dict(init.get("headers") or {})
        headers["Authorization"] = f"Bearer {tokens.access_token}"
        init["headers"] = headers

        url = f"https://gmail.googleapis.com{path}"
        method = init.get("method", "GET")
        kwargs = {k: v for k, v in init.items() if k != "method"}
        resp = self._fetch_impl(method, url, **kwargs)

        if resp.status_code == 401:
            # Token revoked server-side. Force a refresh and retry once.
            tokens = self._refresh(tokens)
            headers["Authorization"] = f"Bearer {tokens.access_token}"
            init["headers"] = headers
            kwargs = {k: v for k, v in init.items() if k != "method"}
            resp = self._fetch_impl(method, url, **kwargs)
        return resp

    def _authed_json(self, path: str, init: Optional[dict] = None) -> Any:
        resp = self._authed_fetch(path, init)
        if resp.status_code >= 400:
            raise _api_error(path, resp)
        return resp.json()

    # ---------------------------------------------------------------------
    # Operations
    # ---------------------------------------------------------------------

    def list_ids(
        self,
        *,
        query: Optional[str] = None,
        max_results: Optional[int] = None,
        label_ids: Optional[Iterable[str]] = None,
        page_token: Optional[str] = None,
    ) -> dict:
        """``GET /users/me/messages`` — return IDs + threadIds only.

        The CLI uses this to fetch metadata for each ID in parallel via
        :meth:`get_metadata`.
        """
        from urllib.parse import urlencode

        params: dict[str, str] = {}
        if query:
            params["q"] = query
        if max_results is not None:
            params["maxResults"] = str(max_results)
        if label_ids:
            params["labelIds"] = ",".join(label_ids)
        if page_token:
            params["pageToken"] = page_token

        qs = f"?{urlencode(params)}" if params else ""
        json_ = self._authed_json(f"/gmail/v1/users/me/messages{qs}")
        return {
            "messages": json_.get("messages") or [],
            "nextPageToken": json_.get("nextPageToken"),
            # Gmail returns this only when ``maxResults`` is set; treat
            # it as a soft hint of how many messages match the query.
            "resultSizeEstimate": json_.get("resultSizeEstimate"),
        }

    def get_metadata(self, msg_id: str) -> GmailMessage:
        """``GET /users/me/messages/{id}?format=metadata`` — headers + labels."""
        from urllib.parse import urlencode
        params = urlencode(
            [
                ("format", "metadata"),
                ("metadataHeaders", "From"),
                ("metadataHeaders", "To"),
                ("metadataHeaders", "Subject"),
                ("metadataHeaders", "Date"),
            ]
        )
        json_ = self._authed_json(f"/gmail/v1/users/me/messages/{msg_id}?{params}")
        return _message_from_api(json_)

    def get_full(self, msg_id: str) -> GmailMessage:
        """``GET /users/me/messages/{id}?format=full`` — body included."""
        json_ = self._authed_json(f"/gmail/v1/users/me/messages/{msg_id}?format=full")
        return _message_from_api(json_)

    def mark_read(self, msg_id: str) -> dict:
        """``POST /users/me/messages/{id}/modify`` — strip the UNREAD label."""
        json_ = self._authed_json(
            f"/gmail/v1/users/me/messages/{msg_id}/modify",
            {
                "method": "POST",
                "headers": {"Content-Type": "application/json"},
                "content": '{"removeLabelIds":["UNREAD"]}',
            },
        )
        return {"id": json_["id"], "labelIds": json_.get("labelIds", [])}

    def mark_read_with_status(self, msg_id: str) -> tuple[bool, str]:
        """Mark a message as read and report whether it was previously UNREAD.

        Returns ``(was_previously_unread, message_id)``. Does a
        pre-flight ``get_metadata`` so we can distinguish "we just
        removed the UNREAD label" from "the message was already not
        UNREAD" — the modify endpoint's response only shows the
        post-state, so we can't tell from that alone.
        """
        meta = self.get_metadata(msg_id)
        was_unread = "UNREAD" in meta.label_ids
        if was_unread:
            # Now actually remove the label.
            self.mark_read(msg_id)
        return (was_unread, msg_id)

    def get_attachment(self, msg_id: str, attachment_id: str) -> bytes:
        """``GET /users/me/messages/{id}/attachments/{attachmentId}`` — return decoded bytes.

        Gmail returns the attachment body as a base64url string under
        ``data``. We decode it to raw bytes (no UTF-8 step) so callers
        can write binary attachments (PDFs, images, archives) to disk
        byte-for-byte identical to what Google stored.

        Raises :class:`GmailAPIError` if the API returns a non-2xx
        response, or if the 2xx body is missing the ``data`` field
        (rare; would indicate a contract change on Google's side).
        """
        import base64

        path = f"/gmail/v1/users/me/messages/{msg_id}/attachments/{attachment_id}"
        json_ = self._authed_json(path)
        data = json_.get("data") if isinstance(json_, dict) else None
        if not isinstance(data, str) or not data:
            raise GmailAPIError(
                status_code=200,
                path=path,
                api_message="Attachment response missing 'data' field",
            )
        # Pad and decode. Gmail omits trailing '=' padding.
        padded = data + "=" * (-len(data) % 4)
        try:
            return base64.urlsafe_b64decode(padded)
        except (ValueError, TypeError) as exc:
            raise GmailAPIError(
                status_code=200,
                path=path,
                api_message=f"Attachment body failed to decode: {exc}",
            ) from exc

    def batch_mark_read(self, ids: list[str]) -> dict:
        """``POST /users/me/messages/batchModify`` — one round-trip for many.

        Gmail's batch endpoint returns 204 with no per-ID status, so we
        cannot tell the caller which specific messages changed state.
        All IDs are submitted; ones that were already not-UNREAD are
        no-ops on Google's side.
        """
        if not ids:
            return {"count": 0}
        if len(ids) > BATCH_MARK_READ_LIMIT:
            raise ValueError(
                f"batch_mark_read: {len(ids)} IDs exceeds limit of {BATCH_MARK_READ_LIMIT}"
            )
        # Use _authed_fetch so we can accept a 204 with no JSON body.
        resp = self._authed_fetch(
            "/gmail/v1/users/me/messages/batchModify",
            {
                "method": "POST",
                "headers": {"Content-Type": "application/json"},
                "content": _json_body({"ids": ids, "removeLabelIds": ["UNREAD"]}),
            },
        )
        if resp.status_code >= 400:
            raise _api_error("/gmail/v1/users/me/messages/batchModify", resp)
        return {"count": len(ids)}


# ---------------------------------------------------------------------------
# High-level rendering helpers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ListResult:
    """Structured result of a ``gmail list`` call.

    Replaces the old ``str`` return from ``list_and_render`` so the CLI
    can render the list body and the pagination footer from the same
    source of truth, in the same shape as :func:`utils.pagination_footer`.

    Fields:
        body: the rendered list text (one numbered line per message),
            or ``"(no messages)"`` when the page is empty.
        shown: how many messages were rendered on this page.
        total: Gmail's ``resultSizeEstimate`` (an estimate, not exact)
            when available, otherwise None.
        limit: the ``max_results`` the caller asked for. 0 means
            "no limit requested" (Gmail's default).
        next_page_token: Gmail's ``nextPageToken`` when there's at
            least one more page, else None.
        query: the ``q`` parameter that was sent to Gmail, or None.
        label_ids: tuple of label IDs the search was restricted to.
        page_token: the ``pageToken`` we passed IN to fetch this
            page (None for the first page). Useful for debugging
            and for footer hints like ``page=continuing``.
    """

    body: str
    shown: int
    total: Optional[int]
    limit: int
    next_page_token: Optional[str]
    query: Optional[str]
    label_ids: Tuple[str, ...]
    page_token: Optional[str] = None


def list_and_render(
    client: GmailClient,
    *,
    query: Optional[str] = None,
    max_results: Optional[int] = None,
    label_ids: Optional[Iterable[str]] = None,
    page_token: Optional[str] = None,
) -> "ListResult":
    """List messages and return a :class:`ListResult` for the CLI to render.

    Returns a structured result (not a pre-formatted string) so the
    caller — typically the CLI's ``gmail list`` command — can build
    a pagination footer that matches the genesis convention:
    ``shown``, ``total``, ``limit``, ``has more``, plus the active
    filters as ``query=...`` / ``label=...`` style key=value pairs.

    Pagination contract:

    - ``next_page_token`` is non-None iff Gmail returned
      ``nextPageToken`` (i.e. there is at least one more page).
    - ``total`` is ``resultSizeEstimate`` from Gmail when available;
      it's an estimate, not an exact count, but it's the closest
      thing the API offers.
    """
    raw = client.list_ids(
        query=query,
        max_results=max_results,
        label_ids=label_ids,
        page_token=page_token,
    )
    messages = raw.get("messages") or []
    if not messages:
        return ListResult(
            body="(no messages)",
            shown=0,
            total=raw.get("resultSizeEstimate"),
            limit=max_results or 0,
            next_page_token=None,
            query=query,
            label_ids=tuple(label_ids) if label_ids else (),
            page_token=page_token,
        )
    full = [client.get_metadata(m["id"]) for m in messages]
    return ListResult(
        body=render_list(full),
        shown=len(full),
        total=raw.get("resultSizeEstimate"),
        limit=max_results or 0,
        next_page_token=raw.get("nextPageToken"),
        query=query,
        label_ids=tuple(label_ids) if label_ids else (),
        page_token=page_token,
    )


def get_and_render(client: GmailClient, msg_id: str) -> str:
    """Fetch and render a single full message."""
    msg = client.get_full(msg_id)
    return render_message(msg)


# ---------------------------------------------------------------------------
# Factory: build a client bound to a workspace cwd
# ---------------------------------------------------------------------------


def make_client(
    cwd: Optional[str] = None,
    *,
    fetch_impl: Optional[FetchImpl] = None,
) -> GmailClient:
    """Build a :class:`GmailClient` for a workspace cwd.

    ``cwd=None`` (the implicit case) resolves storage by walking up
    from the process cwd to the pi home; an explicit ``cwd`` pins to
    ``<cwd>/.pi/``. The raw value is threaded through to
    :func:`.storage.load_config` / ``load_tokens`` / ``save_tokens``
    unchanged.

    Looks up the persisted config; raises :class:`GmailAuthRequiredError`
    if no config has ever been saved (so the CLI can print "run
    ``gmail auth`` first" instead of a raw KeyError).
    """
    from .storage import load_config

    config = load_config(cwd)
    if config is None:
        raise GmailAuthRequiredError(
            "Not configured. Run `gmail auth` to set up OAuth credentials."
        )

    def _load() -> Optional[GmailTokens]:
        return load_tokens(cwd)

    def _save(t: GmailTokens) -> None:
        save_tokens(t, cwd)

    return GmailClient(
        config=config,
        fetch_impl=fetch_impl,
        load_tokens_fn=_load,
        save_tokens_fn=_save,
        cwd=cwd,
    )


# ---------------------------------------------------------------------------
# Internal: API JSON → GmailMessage
# ---------------------------------------------------------------------------


def _message_from_api(json_: dict) -> GmailMessage:
    """Translate the Gmail API JSON shape into a :class:`GmailMessage`.

    Kept tiny because :mod:`.format` does the real rendering work.
    """
    payload = json_.get("payload")
    return GmailMessage(
        id=json_["id"],
        thread_id=json_.get("threadId"),
        label_ids=list(json_.get("labelIds") or []),
        snippet=json_.get("snippet"),
        internal_date=json_.get("internalDate"),
        payload=_part_from_api(payload) if payload else None,
        size_estimate=json_.get("sizeEstimate"),
    )


def _part_from_api(p: dict) -> Any:
    """Translate a payload / part JSON object into a GmailMessagePart."""
    from .format import GmailMessagePart, GmailHeader

    headers = [GmailHeader(name=h["name"], value=h["value"]) for h in (p.get("headers") or [])]
    parts = p.get("parts")
    return GmailMessagePart(
        mime_type=p.get("mimeType"),
        filename=p.get("filename"),
        headers=headers,
        body=p.get("body"),
        parts=[_part_from_api(part) for part in parts] if parts else None,
        part_id=p.get("partId"),
    )


def _json_body(d: dict) -> str:
    import json
    return json.dumps(d)


__all__ = [
    # Errors
    "GmailAuthRequiredError",
    "GmailAPIError",
    "BATCH_MARK_READ_LIMIT",
    # Pure helpers
    "collect_ids",
    "format_refresh_failure",
    # Client
    "GmailClient",
    "make_client",
    # High-level rendering
    "list_and_render",
    "get_and_render",
    "ListResult",
]