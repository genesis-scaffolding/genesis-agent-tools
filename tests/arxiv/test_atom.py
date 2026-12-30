"""Tests for the pure parsing, validation, and formatting helpers in
``my_extensions.arxiv.atom``.

These tests don't touch the network or the filesystem. They cover:

- ID validation (new-style and old-style)
- ID list parsing (dedup, reject reasons)
- Filename generation (slash replacement)
- Display helpers (bytes, date, abs prefix, whitespace collapse)
- Atom feed parsing (full happy path, error shape, malformed input)
"""

from __future__ import annotations

from zoneinfo import ZoneInfo

from my_extensions.arxiv.atom import (
    ArxivEntry,
    collapse_whitespace,
    filename_for_id,
    format_bytes,
    format_date,
    is_plausible_arxiv_id,
    parse_atom_feed,
    parse_id_list,
    strip_abs_prefix,
)
from tests.arxiv.fixtures import (
    ERROR_FEED_XML,
    MALFORMED_XML,
    VALID_FEED_XML,
)


# ---------------------------------------------------------------------------
# ID validation
# ---------------------------------------------------------------------------


def test_is_plausible_arxiv_id_accepts_new_style():
    assert is_plausible_arxiv_id("2401.01234") is True
    assert is_plausible_arxiv_id("2401.01234v1") is True
    assert is_plausible_arxiv_id("2401.01234v12") is True


def test_is_plausible_arxiv_id_accepts_old_style():
    assert is_plausible_arxiv_id("cond-mat/0207270") is True
    assert is_plausible_arxiv_id("cond-mat/0207270v1") is True
    assert is_plausible_arxiv_id("hep-ex/0307015") is True
    assert is_plausible_arxiv_id("hep-ex/0307015v2") is True


def test_is_plausible_arxiv_id_rejects_garbage():
    assert is_plausible_arxiv_id("") is False
    assert is_plausible_arxiv_id("not-an-id") is False
    assert is_plausible_arxiv_id("2401.01234extra") is False
    assert is_plausible_arxiv_id("2401.123") is False  # too few digits
    assert is_plausible_arxiv_id("2401.0123456") is False  # too many digits
    assert is_plausible_arxiv_id("cond-mat/0207270extra") is False


# ---------------------------------------------------------------------------
# parse_id_list
# ---------------------------------------------------------------------------


def test_parse_id_list_basic():
    valid, rejected = parse_id_list("2401.01234,2402.56789v1")
    assert valid == ["2401.01234", "2402.56789v1"]
    assert rejected == []


def test_parse_id_list_dedupes_preserving_order():
    valid, rejected = parse_id_list("2401.01234,2402.56789,2401.01234,2403.11111")
    assert valid == ["2401.01234", "2402.56789", "2403.11111"]
    rejected_raws = [r.raw for r in rejected]
    assert "2401.01234" in rejected_raws
    assert all(r.reason == "duplicate" for r in rejected if r.raw == "2401.01234")


def test_parse_id_list_classifies_rejected():
    valid, rejected = parse_id_list("2401.01234,garbage,2402.56789")
    assert valid == ["2401.01234", "2402.56789"]
    assert len(rejected) == 1
    assert rejected[0].raw == "garbage"
    assert "doesn't match arXiv ID pattern" in rejected[0].reason


def test_parse_id_list_handles_empty_input():
    assert parse_id_list("") == ([], [])
    valid, rejected = parse_id_list("   , , ")
    assert valid == []
    assert rejected == []


def test_parse_id_list_trims_whitespace():
    valid, _ = parse_id_list("  2401.01234 , 2402.56789 ")
    assert valid == ["2401.01234", "2402.56789"]


def test_parse_id_list_mixed_styles():
    valid, _ = parse_id_list("2401.01234,cond-mat/0207270v1")
    assert valid == ["2401.01234", "cond-mat/0207270v1"]


# ---------------------------------------------------------------------------
# filename_for_id
# ---------------------------------------------------------------------------


def test_filename_for_id_new_style():
    assert filename_for_id("2401.01234") == "2401.01234.pdf"


def test_filename_for_id_old_style_replaces_slash():
    assert filename_for_id("cond-mat/0207270") == "cond-mat_0207270.pdf"
    assert filename_for_id("hep-ex/0307015v1") == "hep-ex_0307015v1.pdf"


# ---------------------------------------------------------------------------
# Display helpers
# ---------------------------------------------------------------------------


def test_format_bytes():
    assert format_bytes(0) == "0 B"
    assert format_bytes(500) == "500 B"
    assert format_bytes(1024) == "1.0 KB"
    assert format_bytes(1500) == "1.5 KB"
    assert format_bytes(1024 * 1024) == "1.00 MB"
    assert format_bytes(5 * 1024 * 1024) == "5.00 MB"


def test_format_date_iso_to_ymd(monkeypatch):
    # Pin the local zone so the expectation does not depend on the host's
    # timezone (the machine's zone can shift the calendar day).
    monkeypatch.setenv("TZ", "UTC")
    assert format_date("2024-01-15T00:00:00Z") == "2024-01-15"
    assert format_date("2007-10-08T00:00:00-04:00") == "2007-10-08"


def test_format_date_converts_to_local_calendar_day():
    tz = ZoneInfo("America/Los_Angeles")
    assert format_date("2026-01-15T00:30:00Z", tz) == "2026-01-14"


def test_format_date_garbage_passes_through():
    assert format_date("not a date") == "not a date"
    assert format_date("") == ""


def test_strip_abs_prefix():
    assert strip_abs_prefix("http://arxiv.org/abs/2401.01234v1") == "2401.01234v1"
    assert strip_abs_prefix("https://arxiv.org/abs/cond-mat/0207270") == "cond-mat/0207270"
    assert strip_abs_prefix("https://example.com/other") == "https://example.com/other"


def test_collapse_whitespace():
    assert collapse_whitespace("hello   world") == "hello world"
    assert collapse_whitespace("  hello\n\nworld  ") == "hello world"
    assert collapse_whitespace("") == ""


# ---------------------------------------------------------------------------
# Atom parsing — happy path
# ---------------------------------------------------------------------------


def test_parse_atom_feed_extracts_opensearch_counts():
    feed = parse_atom_feed(VALID_FEED_XML)
    assert feed.total_results == 2
    assert feed.start_index == 0
    assert feed.items_per_page == 10
    assert len(feed.entries) == 2


def test_parse_atom_feed_extracts_query_string():
    feed = parse_atom_feed(VALID_FEED_XML)
    assert feed.query_string.startswith("search_query=all:graphene")


def test_parse_atom_feed_first_entry():
    feed = parse_atom_feed(VALID_FEED_XML)
    e0 = feed.entries[0]
    assert isinstance(e0, ArxivEntry)
    assert e0.id == "2401.01234v1"
    assert e0.url == "http://arxiv.org/abs/2401.01234v1"
    assert e0.title == "Graphene under strain: a first-principles study"
    assert "DFT" in e0.summary
    assert e0.authors == ["Alice Author", "Bob Author"]
    assert e0.affiliations == ["MIT", "Stanford"]
    assert e0.primary_category == "cond-mat.mes-hall"
    assert e0.categories == ["cond-mat.mes-hall", "cond-mat.mtrl-sci"]
    assert e0.pdf_url == "http://arxiv.org/pdf/2401.01234v1"
    assert e0.doi_url == "https://doi.org/10.1103/PhysRevB.109.024101"
    assert e0.doi == "10.1103/PhysRevB.109.024101"
    assert e0.comment == "12 pages, 4 figures"
    assert e0.journal_ref == "Phys. Rev. B 109, 024101 (2024)"
    assert e0.version == 1


def test_parse_atom_feed_old_style_id_preserves_slash():
    feed = parse_atom_feed(VALID_FEED_XML)
    e1 = feed.entries[1]
    assert e1.id == "cond-mat/0207270v2"
    assert e1.version == 2
    assert e1.authors == ["Charlie Author"]
    assert e1.affiliations is None  # no affiliations in XML
    assert e1.primary_category == "cond-mat.str-el"
    assert e1.pdf_url == "http://arxiv.org/pdf/cond-mat/0207270v2"


# ---------------------------------------------------------------------------
# Atom parsing — edge cases
# ---------------------------------------------------------------------------


def test_parse_atom_feed_error_shape():
    feed = parse_atom_feed(ERROR_FEED_XML)
    assert len(feed.entries) == 1
    assert feed.entries[0].title.lower() == "error"


def test_parse_atom_feed_malformed_returns_empty():
    feed = parse_atom_feed(MALFORMED_XML)
    assert feed.entries == []


def test_parse_atom_feed_garbage_returns_empty():
    feed = parse_atom_feed("not xml at all <<<")
    assert feed.entries == []


def test_parse_atom_feed_non_feed_root_returns_empty():
    feed = parse_atom_feed('<root xmlns="http://example.com"><entry/></root>')
    assert feed.entries == []


def test_parse_atom_feed_collapses_whitespace_in_title_and_summary():
    feed = parse_atom_feed(VALID_FEED_XML)
    # The first entry's title has extra whitespace in the fixture;
    # parse_atom_feed should collapse it.
    assert "  " not in feed.entries[0].title