"""Tests for the shared URL helpers (``my_extensions.utils.urls``)."""

from __future__ import annotations

import pytest

from my_extensions.utils.urls import (
    InvalidBaseUrl,
    join_url,
    normalize_base,
)


# ---------------------------------------------------------------------------
# normalize_base
# ---------------------------------------------------------------------------


def test_normalize_base_strips_one_trailing_slash():
    assert normalize_base("http://p3:3000/") == "http://p3:3000"


def test_normalize_base_leaves_a_clean_url_alone():
    assert normalize_base("https://genesis.example.com") == (
        "https://genesis.example.com"
    )


def test_normalize_base_keeps_the_port():
    assert normalize_base("http://p3:3000") == "http://p3:3000"


def test_normalize_base_rejects_a_bare_host_port():
    """``p3:3000`` is not a URL — the scheme is missing."""
    with pytest.raises(InvalidBaseUrl):
        normalize_base("p3:3000")


def test_normalize_base_rejects_a_non_http_scheme():
    with pytest.raises(InvalidBaseUrl):
        normalize_base("ftp://x")


def test_normalize_base_rejects_an_empty_url():
    with pytest.raises(InvalidBaseUrl):
        normalize_base("")


def test_normalize_base_rejects_a_url_without_a_host():
    with pytest.raises(InvalidBaseUrl):
        normalize_base("http://")


def test_normalize_base_trims_surrounding_whitespace():
    assert normalize_base("  http://p3:3000  ") == "http://p3:3000"


# ---------------------------------------------------------------------------
# join_url
# ---------------------------------------------------------------------------


def test_join_url_builds_base_path_and_query():
    assert join_url("http://p3:3000", "/journal", {"uid": "j-1"}) == (
        "http://p3:3000/journal?uid=j-1"
    )


def test_join_url_without_a_query_has_no_question_mark():
    assert join_url("http://p3:3000", "/journal") == "http://p3:3000/journal"


def test_join_url_with_an_empty_query_has_no_question_mark():
    assert join_url("http://p3:3000", "/journal", {}) == "http://p3:3000/journal"


def test_join_url_strips_the_base_trailing_slash():
    assert join_url("http://p3:3000/", "/journal", {"uid": "j-1"}) == (
        "http://p3:3000/journal?uid=j-1"
    )


def test_join_url_percent_encodes_the_query():
    assert join_url("http://p3:3000", "/search", {"q": "a b&c"}) == (
        "http://p3:3000/search?q=a+b%26c"
    )


def test_join_url_keeps_a_domain_style_base_verbatim():
    """The forward-migration case: no port is invented for a domain."""
    assert join_url("https://genesis.example.com", "/journal", {"uid": "j-1"}) == (
        "https://genesis.example.com/journal?uid=j-1"
    )


def test_join_url_adds_the_separating_slash_when_the_path_lacks_one():
    assert join_url("http://p3:3000", "journal") == "http://p3:3000/journal"
