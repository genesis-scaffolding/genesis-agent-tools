"""Tests for :mod:`my_extensions.youtube_transcript.extract`.

Pure-function tests — no subprocess, no network, no fixtures beyond
the input strings. Mirrors the URL shapes the TS implementation
recognised (watch, short, embed, v, bare ID) plus a few negative
cases to lock down the rejection behaviour.
"""

from __future__ import annotations

import pytest

from my_extensions.youtube_transcript.extract import extract_video_id


# (url, expected_id) pairs. Each shape the TS tool supported has at
# least one positive case here.
POSITIVE_CASES = [
    pytest.param(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "dQw4w9WgXcQ",
        id="watch",
    ),
    pytest.param(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s",
        "dQw4w9WgXcQ",
        id="watch-with-query",
    ),
    pytest.param(
        "https://youtu.be/dQw4w9WgXcQ",
        "dQw4w9WgXcQ",
        id="short",
    ),
    pytest.param(
        "https://youtu.be/dQw4w9WgXcQ?t=10",
        "dQw4w9WgXcQ",
        id="short-with-query",
    ),
    pytest.param(
        "https://www.youtube.com/embed/dQw4w9WgXcQ",
        "dQw4w9WgXcQ",
        id="embed",
    ),
    pytest.param(
        "https://www.youtube.com/v/dQw4w9WgXcQ",
        "dQw4w9WgXcQ",
        id="v",
    ),
    pytest.param(
        "dQw4w9WgXcQ",
        "dQw4w9WgXcQ",
        id="bare-id",
    ),
    pytest.param(
        "aBcD_-12345",
        "aBcD_-12345",
        id="bare-id-with-special-chars",
    ),
    pytest.param(
        "http://youtube.com/watch?v=dQw4w9WgXcQ",  # http, not https
        "dQw4w9WgXcQ",
        id="http-not-https",
    ),
]


NEGATIVE_CASES = [
    pytest.param("https://example.com/", id="non-youtube"),
    pytest.param("", id="empty"),
    pytest.param("https://www.youtube.com/", id="youtube-root"),
    pytest.param("https://www.youtube.com/watch", id="watch-no-v"),
    pytest.param("https://www.youtube.com/watch?v=short", id="watch-short-id"),
    pytest.param("not-a-url", id="random-string"),
    pytest.param("dQw4w9WgXc", id="10-char-id"),
    pytest.param("dQw4w9WgXcQQ", id="12-char-id"),
]


@pytest.mark.parametrize("url,expected", POSITIVE_CASES)
def test_extract_video_id_positive(url: str, expected: str) -> None:
    assert extract_video_id(url) == expected


@pytest.mark.parametrize("url", NEGATIVE_CASES)
def test_extract_video_id_negative(url: str) -> None:
    assert extract_video_id(url) is None


def test_extract_video_id_with_underscore_and_dash() -> None:
    """YouTube IDs may include ``_`` and ``-``. Make sure the charset
    round-trips both characters."""
    # 11 chars: _abcd-ef-12 (underscore, dashes, alphanumerics).
    assert extract_video_id("_abcd-ef-12") == "_abcd-ef-12"
    assert extract_video_id("https://youtu.be/_abcd-ef-12") == "_abcd-ef-12"
