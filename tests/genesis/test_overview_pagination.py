"""Tests for the overview's list pagination.

The overview fetches every page of a list endpoint explicitly, because
the API's collection endpoints default to a page size of 50 and a
single fetch would silently truncate the report. Two things make that
hard to get right:

- The server may clamp ``limit`` below the requested page size. A
  short page is then NOT the end of the set.
- The fetch must not run forever: the "overdue" task query has no
  lower bound, so a heavy workspace would cost one request per page.

So: the loop ends on an empty page or on ``total``, a short page only
ends the loop when the response carries no ``total`` at all, and a page
cap makes the truncation visible instead of silent.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from my_extensions.genesis.api.client import GenesisClient
from my_extensions.genesis.api_paths import API_PREFIX
from my_extensions.genesis.auth import AuthClient, TokenStore
from my_extensions.genesis.overview import (
    OVERVIEW_MAX_PAGES,
    OVERVIEW_PAGE_SIZE,
    _fetch_all_pages,
    build_overview,
)


# ---------------------------------------------------------------------------
# A fake server
# ---------------------------------------------------------------------------


class _Page:
    """The shape ``_fetch_all_pages`` expects from a page response."""

    def __init__(self, items: list, total: int | None) -> None:
        self.items = items
        self.total = total


def _server(
    total: int,
    *,
    clamp: int | None = None,
    with_total: bool = True,
) -> tuple:
    """A fake page server.

    ``clamp`` is the largest page the server will serve, whatever the
    client asks for (a server that caps the page size). ``with_total``
    turns the ``total`` field off, the case where a short page is the
    only end signal there is.
    """
    calls: list[tuple[int, int]] = []

    def fetch_page(offset: int, limit: int) -> _Page:
        calls.append((offset, limit))
        effective = limit if clamp is None else min(limit, clamp)
        items = list(range(offset, min(offset + effective, total)))
        return _Page(items, total if with_total else None)

    return fetch_page, calls


# ---------------------------------------------------------------------------
# The unit under test
# ---------------------------------------------------------------------------


def test_a_server_that_clamps_the_page_size_does_not_truncate_the_set():
    """The regression guard: a short page is not the end of the set.

    The server clamps every request to 100 items while the client asks
    for 200. Breaking on the short page would fetch 100 of 250 items.
    """
    fetch_page, calls = _server(250, clamp=100)

    items, truncated = _fetch_all_pages(fetch_page, page_size=200)

    assert len(items) == 250
    assert truncated is False
    # Three pages: 100 + 100 + 50.
    assert len(calls) == 3
    assert calls[0] == (0, 200)
    assert calls[1] == (100, 200)
    assert calls[2] == (200, 200)


def test_the_pagination_stops_once_the_total_is_reached():
    fetch_page, calls = _server(30, clamp=200)

    items, truncated = _fetch_all_pages(fetch_page, page_size=200)

    assert len(items) == 30
    assert truncated is False
    assert len(calls) == 1


def test_an_empty_page_ends_the_pagination():
    fetch_page, calls = _server(0)

    items, truncated = _fetch_all_pages(fetch_page, page_size=200)

    assert items == []
    assert truncated is False
    assert len(calls) == 1


def test_a_short_page_without_a_total_ends_the_pagination():
    """Without a total, a short page is the only end signal there is."""
    fetch_page, calls = _server(10, with_total=False)

    items, truncated = _fetch_all_pages(fetch_page, page_size=200)

    assert len(items) == 10
    assert truncated is False
    assert len(calls) == 1


def test_the_page_cap_truncates_and_says_so():
    """The cap is the backstop against an unbounded fetch."""
    fetch_page, calls = _server(100_000, clamp=200)

    items, truncated = _fetch_all_pages(fetch_page, page_size=200, max_pages=3)

    assert len(items) == 600
    assert truncated is True
    assert len(calls) == 3


def test_the_default_page_cap_is_bounded():
    assert OVERVIEW_MAX_PAGES > 0
    assert OVERVIEW_PAGE_SIZE > 0


# ---------------------------------------------------------------------------
# End to end: every task must reach the report
# ---------------------------------------------------------------------------


def _task_payload(uid: str) -> dict:
    return {
        "uid": uid,
        "title": f"Task {uid}",
        "description": None,
        "status": "needs-action",
        "assigned_date": None,
        "hard_deadline": None,
        "scheduled_start": None,
        "duration_minutes": None,
        "priority": None,
        "project_id": None,
        "completed_at": None,
        "created": None,
        "modified": None,
    }


@pytest.fixture
def stored_token(tmp_path: Path) -> Path:
    path = tmp_path / "tokens.json"
    path.write_text(json.dumps({
        "access_token": "test",
        "refresh_token": "test-r",
        "token_type": "bearer",
        "expires_at": 9_999_999_999.0,
    }))
    return path


def _clamping_client(
    stored_token: Path, base_url: str, total: int, clamp: int
) -> GenesisClient:
    """A client whose server clamps the page size to ``clamp``."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if not path.startswith(f"{API_PREFIX}/"):
            return httpx.Response(
                500,
                json={"detail": f"missing API prefix: {path}"},
                request=request,
            )
        if path.endswith("/journals"):
            body = {"items": [], "total": 0, "offset": 0, "limit": 30}
            return httpx.Response(200, json=body, request=request)
        if path.endswith("/game/character"):
            return httpx.Response(
                200, json={"progress": []}, request=request
            )
        if path.endswith("/statistics"):
            # The statistics block is optional; a failure is tolerated.
            return httpx.Response(
                404, json={"detail": "no statistics"}, request=request
            )
        # The task list.
        offset = int(request.url.params.get("offset", 0))
        limit = min(int(request.url.params.get("limit", 50)), clamp)
        items = [
            _task_payload(f"t{index}")
            for index in range(offset, min(offset + limit, total))
        ]
        body = {
            "items": items,
            "total": total,
            "offset": offset,
            "limit": limit,
        }
        return httpx.Response(200, json=body, request=request)

    auth = AuthClient(base_url, store=TokenStore(stored_token))
    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    return GenesisClient(base_url, auth, client=http_client, username="alice")


def test_every_task_reaches_the_report_when_the_server_clamps_the_page_size(
    stored_token, tmp_path
):
    """The report's counts must not be silently short."""
    base_url = "http://genesis.test"
    client = _clamping_client(stored_token, base_url, total=250, clamp=100)

    result = build_overview(client, "week", today="2026-01-15")

    assert len(result.tasks) == 250
    assert "250 total in window" in result.markdown
    assert "Truncated" not in result.markdown
    assert result.truncated_queries == []


def test_a_truncated_fetch_is_visible_in_the_report(stored_token):
    """When the page cap truncates the set, the report says so."""
    base_url = "http://genesis.test"
    client = _clamping_client(stored_token, base_url, total=100_000, clamp=200)

    result = build_overview(client, "week", today="2026-01-15")

    assert result.truncated_queries
    assert "Truncated" in result.markdown
