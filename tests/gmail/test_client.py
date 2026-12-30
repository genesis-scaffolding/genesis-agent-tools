"""Tests for my_extensions.gmail.client.

Covers:

- ``collect_ids`` validation + dedup.
- :class:`GmailClient` HTTP wrapping with an injected ``fetch_impl``:
  fresh-token use, refresh-on-stale, 401 → refresh → retry once.
- ``markRead`` POSTs ``{removeLabelIds:["UNREAD"]}``.
- ``batchMarkRead`` POSTs to ``/batchModify`` with the right body and
  enforces the 1000-ID limit.
- ``getMetadata`` requests ``format=metadata`` with the right headers.
"""

from __future__ import annotations

import json
import time
from typing import Callable

import httpx
import pytest

from my_extensions.gmail.client import (
    BATCH_MARK_READ_LIMIT,
    GmailAPIError,
    GmailAuthRequiredError,
    GmailClient,
    ListResult,
    collect_ids,
    list_and_render,
)
from my_extensions.gmail.storage import GmailConfig, GmailTokens


# ---------------------------------------------------------------------------
# Stubs
# ---------------------------------------------------------------------------


def _response(status: int, body: dict | str = "") -> httpx.Response:
    request = httpx.Request("GET", "https://gmail.googleapis.com/x")
    if isinstance(body, dict):
        return httpx.Response(status, json=body, request=request)
    return httpx.Response(status, text=body, request=request)


def _make_fetch(
    routes: dict[str, Callable[[str, dict], httpx.Response]],
) -> Callable[..., httpx.Response]:
    """Build a fetch_impl keyed by URL substring.

    ``routes`` maps a URL substring to a callable that takes
    ``(method, kwargs)`` and returns an ``httpx.Response``. If no route
    matches, the helper raises.
    """
    def fetch(method, url, **kwargs):
        for prefix, handler in routes.items():
            if prefix in url:
                return handler(method, kwargs)
        raise AssertionError(f"No stub for {method} {url}")

    return fetch


def _null_tokens() -> GmailTokens | None:
    return None


def _noop_save(_t: GmailTokens) -> None:
    return None


# ---------------------------------------------------------------------------
# collectIds
# ---------------------------------------------------------------------------


def test_collect_ids_single():
    assert collect_ids({"id": "abc"}) == ["abc"]


def test_collect_ids_array():
    assert collect_ids({"ids": ["a", "b", "c"]}) == ["a", "b", "c"]


def test_collect_ids_both_raises():
    with pytest.raises(ValueError, match="not both"):
        collect_ids({"id": "a", "ids": ["b"]})


def test_collect_ids_neither_raises():
    with pytest.raises(ValueError, match="must provide"):
        collect_ids({})
    with pytest.raises(ValueError, match="must provide"):
        collect_ids({"ids": []})


def test_collect_ids_empty_string_id_raises():
    with pytest.raises(ValueError, match="must provide"):
        collect_ids({"id": ""})


def test_collect_ids_empty_string_in_array_raises():
    with pytest.raises(ValueError, match="empty or non-string"):
        collect_ids({"ids": ["a", "", "b"]})


def test_collect_ids_dedupes_preserving_order():
    assert collect_ids({"ids": ["a", "b", "a", "c", "b"]}) == ["a", "b", "c"]


# ---------------------------------------------------------------------------
# GmailClient — token management
# ---------------------------------------------------------------------------


CONFIG = GmailConfig(client_id="id", client_secret="sec")


def test_client_throws_when_no_tokens():
    client = GmailClient(
        config=CONFIG,
        load_tokens_fn=_null_tokens,
        save_tokens_fn=_noop_save,
    )
    with pytest.raises(GmailAuthRequiredError):
        client.list_ids()


def test_client_uses_fresh_token_without_refresh():
    saved_called = False

    def save(t):
        nonlocal saved_called
        saved_called = True

    tokens = GmailTokens(
        access_token="ya29.fresh",
        refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )
    fetch_impl = _make_fetch({
        "/gmail/v1/users/me/messages": lambda method, kw: _response(200, {"messages": []}),
    })
    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=save,
    )

    result = client.list_ids()
    assert result["messages"] == []
    # save was never called — fresh tokens were used as-is.
    assert saved_called is False


def test_client_refreshes_stale_token():
    issued_at = 1_700_000_000_000
    tokens_at = {"tokens": GmailTokens(
        access_token="ya29.stale",
        refresh_token="1//r",
        expiry=int(time.time() * 1000) - 1000,
        refresh_obtained_at=issued_at,
    )}
    saved_tokens: list[GmailTokens] = []
    bearer_seen: list[str] = []

    def refresh_handler(method, kw):
        from urllib.parse import parse_qs
        body = parse_qs(kw["content"])
        assert body["grant_type"] == ["refresh_token"]
        assert body["refresh_token"] == ["1//r"]
        return _response(200, {
            "access_token": "ya29.fresh",
            "expires_in": 3600,
        })

    def list_handler(method, kw):
        bearer_seen.append(kw["headers"]["Authorization"])
        return _response(200, {"messages": []})

    fetch_impl = _make_fetch({
        "oauth2.googleapis.com/token": refresh_handler,
        "/gmail/v1/users/me/messages": list_handler,
    })

    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens_at["tokens"],
        save_tokens_fn=lambda t: saved_tokens.append(t),
    )
    client.list_ids()

    assert len(saved_tokens) == 1
    assert saved_tokens[0].access_token == "ya29.fresh"
    # Refresh response doesn't include refresh_token — original is preserved.
    assert saved_tokens[0].refresh_token == "1//r"
    # Refreshing the access token does not change when the refresh token
    # was issued.
    assert saved_tokens[0].refresh_obtained_at == issued_at
    # The list call used the fresh token.
    assert bearer_seen == ["Bearer ya29.fresh"]


def test_client_on_401_refreshes_and_retries_once():
    tokens = GmailTokens(
        access_token="ya29.server-revoked",
        refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )
    list_count = {"n": 0}

    def refresh_handler(method, kw):
        return _response(200, {"access_token": "ya29.new", "expires_in": 3600})

    def list_handler(method, kw):
        list_count["n"] += 1
        if list_count["n"] == 1:
            return _response(401, {"error": "invalid"})
        return _response(200, {"messages": []})

    fetch_impl = _make_fetch({
        "oauth2.googleapis.com/token": refresh_handler,
        "/gmail/v1/users/me/messages": list_handler,
    })

    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )
    client.list_ids()
    assert list_count["n"] == 2  # 401, then retry after refresh


def test_client_refresh_failure_raises_auth_required():
    tokens = GmailTokens(
        access_token="ya29.x",
        refresh_token="1//r",
        expiry=int(time.time() * 1000) - 1000,
    )

    def refresh_handler(method, kw):
        return _response(400, {"error": "invalid_grant"})

    fetch_impl = _make_fetch({
        "oauth2.googleapis.com/token": refresh_handler,
    })

    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )
    with pytest.raises(GmailAuthRequiredError, match="invalid_grant"):
        client.list_ids()


def test_client_refresh_retries_once_on_transient_network_error():
    """A transient network error (ConnectError, TimeoutException, etc.)
    on the first refresh attempt should be retried. If the second
    attempt succeeds, the caller sees a normal response — they should
    never know there was a hiccup.
    """
    tokens = GmailTokens(
        access_token="ya29.stale",
        refresh_token="1//r",
        expiry=int(time.time() * 1000) - 1000,
    )
    refresh_count = {"n": 0}

    def refresh_handler(method, kw):
        refresh_count["n"] += 1
        if refresh_count["n"] == 1:
            raise httpx.ConnectError("DNS hiccup")
        return _response(200, {"access_token": "ya29.recovered", "expires_in": 3600})

    def list_handler(method, kw):
        return _response(200, {"messages": []})

    fetch_impl = _make_fetch({
        "oauth2.googleapis.com/token": refresh_handler,
        "/gmail/v1/users/me/messages": list_handler,
    })

    saved: list[GmailTokens] = []
    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=lambda t: saved.append(t),
    )
    # Should succeed despite the first refresh attempt failing — retry
    # absorbs the transient error.
    client.list_ids()
    assert refresh_count["n"] == 2
    # The recovered access_token is what got persisted.
    assert saved[-1].access_token == "ya29.recovered"


def test_client_refresh_gives_up_after_repeated_transient_failure():
    """If both refresh attempts hit transient network errors, the
    caller sees :class:`GmailAuthRequiredError` with a message that
    distinguishes this case from a hard Google rejection.
    """
    tokens = GmailTokens(
        access_token="ya29.stale",
        refresh_token="1//r",
        expiry=int(time.time() * 1000) - 1000,
    )

    def refresh_handler(method, kw):
        raise httpx.ConnectError("network down")

    fetch_impl = _make_fetch({
        "oauth2.googleapis.com/token": refresh_handler,
    })

    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )
    with pytest.raises(GmailAuthRequiredError, match="transient"):
        client.list_ids()


def test_invalid_grant_is_not_retried_and_names_the_remedy():
    """A dead grant is permanent: retrying it cannot succeed."""
    tokens = GmailTokens(
        access_token="ya29.stale",
        refresh_token="1//r",
        expiry=int(time.time() * 1000) - 1000,
    )
    refresh_count = {"n": 0}

    def refresh_handler(method, kw):
        refresh_count["n"] += 1
        return _response(400, {
            "error": "invalid_grant",
            "error_description": "Token has been expired or revoked.",
        })

    fetch_impl = _make_fetch({
        "oauth2.googleapis.com/token": refresh_handler,
    })

    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
        cwd="/workspace/example",
    )
    with pytest.raises(GmailAuthRequiredError) as excinfo:
        client.list_ids()

    message = str(excinfo.value)
    assert refresh_count["n"] == 1
    assert "invalid_grant" in message
    assert "gmail auth --cwd /workspace/example" in message
    assert "7 days" in message
    assert "Testing" in message
    assert "after retry" not in message


def test_invalid_client_says_reauth_will_not_help():
    """Bad client credentials need a configuration fix, not another auth."""
    tokens = GmailTokens(
        access_token="ya29.stale",
        refresh_token="1//r",
        expiry=int(time.time() * 1000) - 1000,
    )
    refresh_count = {"n": 0}

    def refresh_handler(method, kw):
        refresh_count["n"] += 1
        return _response(400, {"error": "invalid_client"})

    client = GmailClient(
        config=CONFIG,
        fetch_impl=_make_fetch({
            "oauth2.googleapis.com/token": refresh_handler,
        }),
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
        cwd="/workspace/example",
    )

    with pytest.raises(GmailAuthRequiredError) as excinfo:
        client.list_ids()

    message = str(excinfo.value)
    assert refresh_count["n"] == 1
    assert "invalid_client" in message
    assert "Re-authorising will not help" in message
    assert "Re-authorise now" not in message


def test_refresh_retries_on_timeout():
    """A timeout is transient and must be retried once."""
    tokens = GmailTokens(
        access_token="ya29.stale",
        refresh_token="1//r",
        expiry=int(time.time() * 1000) - 1000,
    )
    refresh_count = {"n": 0}

    def refresh_handler(method, kw):
        refresh_count["n"] += 1
        if refresh_count["n"] == 1:
            raise httpx.ReadTimeout("token endpoint timed out")
        return _response(200, {"access_token": "ya29.recovered", "expires_in": 3600})

    client = GmailClient(
        config=CONFIG,
        fetch_impl=_make_fetch({
            "oauth2.googleapis.com/token": refresh_handler,
            "/gmail/v1/users/me/messages": lambda method, kw: _response(200, {"messages": []}),
        }),
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )

    client.list_ids()
    assert refresh_count["n"] == 2


def test_refresh_gives_up_after_two_timeouts_with_transient_message():
    """Two timeouts are reported as transient, not as a dead grant."""
    tokens = GmailTokens(
        access_token="ya29.stale",
        refresh_token="1//r",
        expiry=int(time.time() * 1000) - 1000,
    )
    refresh_count = {"n": 0}

    def refresh_handler(method, kw):
        refresh_count["n"] += 1
        raise httpx.ReadTimeout("token endpoint timed out")

    client = GmailClient(
        config=CONFIG,
        fetch_impl=_make_fetch({
            "oauth2.googleapis.com/token": refresh_handler,
        }),
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )

    with pytest.raises(GmailAuthRequiredError) as excinfo:
        client.list_ids()

    message = str(excinfo.value)
    assert refresh_count["n"] == 2
    assert "transient" in message
    assert "retry" in message.lower()
    assert "Run `gmail auth`" not in message


def test_refresh_retries_on_upstream_5xx():
    """A transient upstream status is retried once and then succeeds."""
    tokens = GmailTokens(
        access_token="ya29.stale",
        refresh_token="1//r",
        expiry=int(time.time() * 1000) - 1000,
    )
    refresh_count = {"n": 0}

    def refresh_handler(method, kw):
        refresh_count["n"] += 1
        if refresh_count["n"] == 1:
            return _response(503, {"error": "temporarily_unavailable"})
        return _response(200, {"access_token": "ya29.recovered", "expires_in": 3600})

    client = GmailClient(
        config=CONFIG,
        fetch_impl=_make_fetch({
            "oauth2.googleapis.com/token": refresh_handler,
            "/gmail/v1/users/me/messages": lambda method, kw: _response(200, {"messages": []}),
        }),
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )

    client.list_ids()
    assert refresh_count["n"] == 2


# ---------------------------------------------------------------------------
# markRead
# ---------------------------------------------------------------------------


def test_client_mark_read_posts_modify_with_remove_label_ids():
    captured: dict = {"method": "", "body": "", "auth": ""}

    def handler(method, kw):
        captured["method"] = method
        captured["body"] = json.loads(kw["content"])
        captured["auth"] = kw["headers"]["Authorization"]
        return _response(200, {"id": "abc", "labelIds": ["INBOX"]})

    tokens = GmailTokens(
        access_token="ya29.x", refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )
    fetch_impl = _make_fetch({
        "/gmail/v1/users/me/messages/abc/modify": handler,
    })
    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )
    result = client.mark_read("abc")
    assert result == {"id": "abc", "labelIds": ["INBOX"]}
    assert captured["method"] == "POST"
    assert captured["auth"] == "Bearer ya29.x"
    assert captured["body"]["removeLabelIds"] == ["UNREAD"]


def test_client_mark_read_with_status_unread_calls_modify():
    """When the message IS UNREAD, we call modify and return (True, id)."""
    modify_calls: list[str] = []

    def metadata_handler(method, kw):
        return _response(200, {
            "id": "msg-1",
            "payload": {"headers": []},
            "labelIds": ["INBOX", "UNREAD"],
        })

    def modify_handler(method, kw):
        modify_calls.append("modified")
        return _response(200, {"id": "msg-1", "labelIds": ["INBOX"]})

    fetch_impl = _make_fetch({
        "/gmail/v1/users/me/messages/msg-1?format=metadata": metadata_handler,
        "/gmail/v1/users/me/messages/msg-1/modify": modify_handler,
    })
    tokens = GmailTokens(
        access_token="ya29.x", refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )
    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )
    was_unread, msg_id = client.mark_read_with_status("msg-1")
    assert was_unread is True
    assert msg_id == "msg-1"
    assert modify_calls == ["modified"]


def test_client_mark_read_with_status_already_read_skips_modify():
    """When the message is NOT UNREAD, we skip the modify call."""
    def metadata_handler(method, kw):
        return _response(200, {
            "id": "msg-2",
            "payload": {"headers": []},
            "labelIds": ["INBOX"],  # no UNREAD
        })

    fetch_impl = _make_fetch({
        "/gmail/v1/users/me/messages/msg-2?format=metadata": metadata_handler,
    })
    tokens = GmailTokens(
        access_token="ya29.x", refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )
    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )
    was_unread, msg_id = client.mark_read_with_status("msg-2")
    assert was_unread is False
    assert msg_id == "msg-2"
    # No modify call was made — the fetch_impl would raise if it had.


# ---------------------------------------------------------------------------
# getMetadata
# ---------------------------------------------------------------------------


def test_client_get_metadata_requests_format_metadata():
    captured: dict = {"url": ""}

    def handler(method, kw):
        return _response(200, {
            "id": "x",
            "payload": {"headers": [{"name": "Subject", "value": "hi"}]},
        })

    tokens = GmailTokens(
        access_token="ya29.x", refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )

    def fetch(method, url, **kwargs):
        captured["url"] = url
        return handler(method, kwargs)

    fetch_impl = fetch
    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )
    client.get_metadata("msg-42")
    assert "format=metadata" in captured["url"]
    assert "metadataHeaders=From" in captured["url"]
    assert "metadataHeaders=Subject" in captured["url"]


# ---------------------------------------------------------------------------
# getAttachment
# ---------------------------------------------------------------------------


def test_client_get_attachment_returns_decoded_bytes():
    """Happy path: Gmail returns ``data`` as base64url; we decode and
    return raw bytes (no UTF-8 step) so binary attachments land on
    disk byte-for-byte identical to what Google stored.
    """
    import base64

    # Build the base64url form of "hello" (without padding).
    raw = b"binary\x00payload\xff"
    b64 = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    captured: dict = {"url": ""}

    def fetch(method, url, **kwargs):
        captured["url"] = url
        return _response(200, {"data": b64})

    tokens = GmailTokens(
        access_token="ya29.x", refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )

    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )

    data = client.get_attachment("msg-1", "ANGjdJ9...")
    assert data == raw
    # Path is /gmail/v1/users/me/messages/{id}/attachments/{att_id}.
    assert captured["url"].endswith("/gmail/v1/users/me/messages/msg-1/attachments/ANGjdJ9...")


def test_client_get_attachment_missing_data_raises():
    """A 2xx response without a ``data`` field is a contract violation;
    surface it as a GmailAPIError so the CLI can render a clean line.
    """
    def fetch(method, url, **kwargs):
        return _response(200, {})

    tokens = GmailTokens(
        access_token="ya29.x", refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )

    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )

    from my_extensions.gmail.client import GmailAPIError
    with pytest.raises(GmailAPIError, match="missing 'data' field"):
        client.get_attachment("msg-1", "att-1")


def test_client_get_attachment_invalid_base64_raises():
    """A 2xx response with malformed base64 in ``data`` raises a
    GmailAPIError so the user sees an actionable message instead of a
    raw binascii.Error traceback.
    """
    def fetch(method, url, **kwargs):
        return _response(200, {"data": "!!!not-base64!!!"})

    tokens = GmailTokens(
        access_token="ya29.x", refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )

    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )

    from my_extensions.gmail.client import GmailAPIError
    with pytest.raises(GmailAPIError, match="failed to decode"):
        client.get_attachment("msg-1", "att-1")


def test_client_get_attachment_http_error_propagates():
    """A 404 (message deleted between list and attach) bubbles up as
    GmailAPIError like every other API call.
    """
    def fetch(method, url, **kwargs):
        return _response(404, {"error": {"message": "Requested entity was not found."}})

    tokens = GmailTokens(
        access_token="ya29.x", refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )

    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )

    from my_extensions.gmail.client import GmailAPIError
    with pytest.raises(GmailAPIError, match="not found"):
        client.get_attachment("msg-1", "att-1")


# ---------------------------------------------------------------------------
# batchMarkRead
# ---------------------------------------------------------------------------


def test_client_batch_mark_read_posts_to_batch_modify():
    captured: dict = {"method": "", "body": None, "auth": ""}

    def handler(method, kw):
        captured["method"] = method
        captured["body"] = json.loads(kw["content"])
        captured["auth"] = kw["headers"]["Authorization"]
        # 204 No Content — no body
        return _response(204, "")

    tokens = GmailTokens(
        access_token="ya29.x", refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )
    fetch_impl = _make_fetch({
        "/gmail/v1/users/me/messages/batchModify": handler,
    })
    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )
    r = client.batch_mark_read(["m1", "m2", "m3"])
    assert r == {"count": 3}
    assert captured["method"] == "POST"
    assert captured["auth"] == "Bearer ya29.x"
    assert captured["body"]["ids"] == ["m1", "m2", "m3"]
    assert captured["body"]["removeLabelIds"] == ["UNREAD"]


def test_client_batch_mark_read_empty_is_noop():
    called = {"n": 0}

    def handler(method, kw):
        called["n"] += 1
        return _response(204, "")

    tokens = GmailTokens(
        access_token="ya29.x", refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )
    fetch_impl = _make_fetch({"/gmail/v1/users/me/messages/batchModify": handler})
    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )
    r = client.batch_mark_read([])
    assert r == {"count": 0}
    assert called["n"] == 0  # No HTTP call for empty batch.


def test_client_batch_mark_read_rejects_over_limit():
    tokens = GmailTokens(
        access_token="ya29.x", refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )
    fetch_impl = _make_fetch({})
    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )
    too_many = [f"id-{i}" for i in range(BATCH_MARK_READ_LIMIT + 1)]
    with pytest.raises(ValueError, match="exceeds limit"):
        client.batch_mark_read(too_many)


def test_client_batch_mark_read_surfaces_http_error():
    def handler(method, kw):
        return _response(429, {"error": {"message": "rate limit"}})

    tokens = GmailTokens(
        access_token="ya29.x", refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )
    fetch_impl = _make_fetch({"/gmail/v1/users/me/messages/batchModify": handler})
    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )
    with pytest.raises(GmailAPIError) as exc_info:
        client.batch_mark_read(["0123456789abcdef"])
    assert exc_info.value.status_code == 429
    assert exc_info.value.api_message == "rate limit"


# ---------------------------------------------------------------------------
# make_client
# ---------------------------------------------------------------------------


def test_make_client_requires_config(tmp_path):
    from my_extensions.gmail.client import make_client
    with pytest.raises(GmailAuthRequiredError, match="Not configured"):
        make_client(str(tmp_path))


def test_make_client_loads_config_and_tokens(tmp_path):
    from my_extensions.gmail.client import make_client
    from my_extensions.gmail.storage import save_config, save_tokens

    save_config(GmailConfig(client_id="id", client_secret="sec"), tmp_path)
    save_tokens(
        GmailTokens(access_token="a", refresh_token="r", expiry=int(time.time() * 1000) + 3600 * 1000),
        tmp_path,
    )
    client = make_client(str(tmp_path))
    assert client.config.client_id == "id"


# ---------------------------------------------------------------------------
# listIds params
# ---------------------------------------------------------------------------


def test_list_ids_passes_query_max_results_label_ids():
    captured: dict = {"url": ""}

    def fetch(method, url, **kwargs):
        captured["url"] = url
        return _response(200, {"messages": [{"id": "x", "threadId": "t"}]})

    tokens = GmailTokens(
        access_token="ya29.x", refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )
    client = GmailClient(
        config=CONFIG,
        fetch_impl=fetch,
        load_tokens_fn=lambda: tokens,
        save_tokens_fn=_noop_save,
    )
    result = client.list_ids(query="is:unread", max_results=5, label_ids=["INBOX"])
    assert "q=is%3Aunread" in captured["url"]
    assert "maxResults=5" in captured["url"]
    assert "labelIds=INBOX" in captured["url"]
    assert result["messages"] == [{"id": "x", "threadId": "t"}]

# ---------------------------------------------------------------------------
# GmailAPIError: how the client surfaces non-2xx responses to the CLI
# ---------------------------------------------------------------------------


def test_api_error_extracts_message_from_json_envelope():
    """The Gmail API wraps errors in ``{"error": {"message": "..."}}``."""
    from my_extensions.gmail.client import _api_error

    request = httpx.Request("GET", "http://gmail/x")
    resp = httpx.Response(
        400,
        json={"error": {"code": 400, "message": "Invalid id value", "errors": []}},
        request=request,
    )
    err = _api_error("/gmail/v1/users/me/messages/x?format=full", resp)
    assert isinstance(err, GmailAPIError)
    assert err.status_code == 400
    assert err.api_message == "Invalid id value"
    assert str(err) == "Invalid id value"


def test_api_error_falls_back_to_excerpt_when_no_json():
    """Non-JSON bodies still get rendered, but with the path + status."""
    from my_extensions.gmail.client import _api_error

    request = httpx.Request("GET", "http://gmail/x")
    resp = httpx.Response(503, text="upstream busy", request=request)
    err = _api_error("/gmail/v1/users/me/messages/x", resp)
    assert err.api_message is None
    assert err.raw_excerpt == "upstream busy"
    assert "HTTP 503" in str(err)
    assert "upstream busy" in str(err)


def test_api_error_handles_garbage_body_gracefully():
    """If the response body is neither valid JSON nor useful text, the
    error should still be informative."""
    from my_extensions.gmail.client import _api_error

    request = httpx.Request("GET", "http://gmail/x")
    resp = httpx.Response(500, text="", request=request)
    err = _api_error("/gmail/v1/users/me/messages/x", resp)
    assert err.status_code == 500
    assert "HTTP 500" in str(err)


# ---------------------------------------------------------------------------
# list_and_render returns a structured ListResult (the shape the CLI's
# pagination footer reads from).
# ---------------------------------------------------------------------------


def test_list_and_render_returns_list_result_with_next_page_token():
    """When Gmail returns nextPageToken, list_and_render must surface it
    so the CLI can print a next-page command."""
    fetch_impl = _make_fetch({
        # Order matters: longer / more-specific prefix must come first
        # so the metadata endpoint doesn't get matched by the list
        # route's prefix. ``_make_fetch`` uses substring matching.
        "/gmail/v1/users/me/messages/0123456789abcdef": lambda method, kw: _response(
            200,
            {
                "id": "0123456789abcdef",
                "threadId": "t-1",
                "labelIds": ["INBOX", "UNREAD"],
                "payload": {"headers": [
                    {"name": "From", "value": "a@b"},
                    {"name": "Subject", "value": "hi"},
                    {"name": "Date", "value": "Wed, 01 Jan 2026 12:00:00 +0000"},
                ]},
            },
        ),
        "/gmail/v1/users/me/messages": lambda method, kw: _response(
            200,
            {
                "messages": [{"id": "0123456789abcdef", "threadId": "t-1"}],
                "nextPageToken": "TOKEN_ABC",
                "resultSizeEstimate": 42,
            },
        ),
    })
    tokens = GmailTokens(
        access_token="ya29.x", refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )
    client = GmailClient(
        config=CONFIG, fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens, save_tokens_fn=_noop_save,
    )

    result = list_and_render(client, query="is:unread", max_results=10)

    assert isinstance(result, ListResult)
    assert result.shown == 1
    assert result.total == 42
    assert result.next_page_token == "TOKEN_ABC"
    assert result.query == "is:unread"
    assert result.label_ids == ()
    assert result.page_token is None  # first page
    # ``render_list`` produces a one-line summary (not the full message
    # block); check that the headers actually appear in the rendered text.
    assert "a@b" in result.body
    assert "hi" in result.body
    assert "[id=0123456789abcdef]" in result.body


def test_list_and_render_empty_page_returns_zero_shown():
    """No messages means shown=0 and no next page."""
    fetch_impl = _make_fetch({
        "/gmail/v1/users/me/messages": lambda method, kw: _response(
            200, {"messages": []},
        ),
    })
    tokens = GmailTokens(
        access_token="ya29.x", refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )
    client = GmailClient(
        config=CONFIG, fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens, save_tokens_fn=_noop_save,
    )
    result = list_and_render(client, query="is:unread")
    assert result.shown == 0
    assert result.next_page_token is None
    assert result.body == "(no messages)"


def test_list_and_render_threads_label_ids_through():
    """``label_ids`` should round-trip into the result so the CLI's
    footer can echo them back in the next-page command."""
    fetch_impl = _make_fetch({
        "/gmail/v1/users/me/messages": lambda method, kw: _response(
            200, {"messages": []},
        ),
    })
    tokens = GmailTokens(
        access_token="ya29.x", refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )
    client = GmailClient(
        config=CONFIG, fetch_impl=fetch_impl,
        load_tokens_fn=lambda: tokens, save_tokens_fn=_noop_save,
    )
    result = list_and_render(
        client, query="is:unread", label_ids=["INBOX", "STARRED"],
    )
    assert result.label_ids == ("INBOX", "STARRED")


def test_list_and_render_passes_page_token_to_gmail():
    """When the caller passes a page_token, it must hit Gmail's API."""
    captured: dict = {"url": ""}

    def handler(method, kw):
        return _response(200, {"messages": []})

    tokens = GmailTokens(
        access_token="ya29.x", refresh_token="1//r",
        expiry=int(time.time() * 1000) + 3600 * 1000,
    )

    def fetch(method, url, **kwargs):
        captured["url"] = url
        return handler(method, kwargs)

    client = GmailClient(
        config=CONFIG, fetch_impl=fetch,
        load_tokens_fn=lambda: tokens, save_tokens_fn=_noop_save,
    )
    list_and_render(client, query="is:unread", page_token="OPAK_TOKEN")
    assert "pageToken=OPAK_TOKEN" in captured["url"]
