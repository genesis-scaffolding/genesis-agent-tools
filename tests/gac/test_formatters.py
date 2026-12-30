"""Tests for the ``gac`` CLI output formatters."""

from __future__ import annotations

from my_extensions.gac.formatters import (
    day_entry_template,
    first_line,
    format_entry_line,
    format_search_line,
    pagination_footer,
)


# ---------------------------------------------------------------------------
# Pagination footer
# ---------------------------------------------------------------------------


def test_pagination_footer_shape():
    out = pagination_footer(20, 401, 0, 20)
    assert out == "\n_Showing 20 of 401 total (limit=20, offset=0, has more=yes)._"


def test_pagination_footer_has_more_no():
    out = pagination_footer(5, 5, 0, 30)
    assert "has more=no" in out
    assert "_Showing 5 of 5 total" in out


def test_pagination_footer_skips_empty_filters():
    out = pagination_footer(1, 1, 0, 30, filters={"type": "memory", "q": "", "x": None})
    assert "type=memory" in out
    assert "q=" not in out
    assert "x=" not in out


def test_pagination_footer_includes_offset():
    out = pagination_footer(10, 100, 10, 10)
    assert "offset=10" in out
    assert "has more=yes" in out


# ---------------------------------------------------------------------------
# Day entry template
# ---------------------------------------------------------------------------


def test_day_entry_template_memory_has_an_h1_and_one_sentence():
    out = day_entry_template("2026-10-22", kind="memory")
    assert out == (
        "# Thursday, 2026/10/22\n\n"
        "Raw observations for the day. Appended as they happen."
    )


def test_day_entry_template_handover_has_an_h1_and_one_sentence():
    out = day_entry_template("2026-10-22", kind="handover")
    assert out == (
        "# Thursday, 2026/10/22\n\n"
        "Log of agent passes and inbound items for the day."
    )


def test_day_entry_template_uses_the_right_weekday():
    # 2026-10-19 is a Monday, 2026-10-25 is a Sunday.
    assert day_entry_template("2026-10-19", kind="memory").startswith(
        "# Monday, 2026/10/19"
    )
    assert day_entry_template("2026-10-25", kind="memory").startswith(
        "# Sunday, 2026/10/25"
    )


def test_day_entry_template_is_one_plain_paragraph():
    out = day_entry_template("2026-01-01", kind="memory")
    body = out.split("\n\n", 1)[1]
    assert "\n" not in body
    assert not body.startswith("#")
    assert not body.startswith("-")
    assert not body.startswith("*")


def test_day_entry_template_rejects_an_unknown_kind():
    import pytest

    with pytest.raises(ValueError):
        day_entry_template("2026-10-22", kind="synthesis")


def test_day_entry_template_rejects_a_bad_date():
    import pytest

    with pytest.raises(ValueError):
        day_entry_template("not-a-date", kind="memory")


# ---------------------------------------------------------------------------
# Entry summaries
# ---------------------------------------------------------------------------


def test_first_line_skips_blank_lines():
    assert first_line("\n\n  hello world  \nsecond") == "hello world"


def test_first_line_truncates_long_lines():
    out = first_line("x" * 200, limit=20)
    assert len(out) == 20
    assert out.endswith("…")


def test_first_line_of_empty_content():
    assert first_line("") == ""


def test_format_entry_line_labels_the_id():
    class _Entry:
        uid = "j-abc123"
        type = type("T", (), {"value": "memory"})()
        date = "2026-10-22"
        reference_date = "2026-10-22"
        content = "the first line\nsecond line"

    out = format_entry_line(_Entry(), kind="memory")
    assert out.startswith("[Memory ID: j-abc123]")
    assert "memory" in out
    assert "2026-10-22" in out
    assert out.endswith("the first line")


def test_format_search_line_includes_the_score():
    class _Hit:
        uid = "j-abc123"
        type = type("T", (), {"value": "memory"})()
        date = "2026-10-22"
        title = None
        score = 3
        snippet = "a snippet"

    out = format_search_line(_Hit())
    assert "j-abc123" in out
    assert "score=3" in out
    assert "a snippet" in out
