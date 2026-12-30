"""Tests for :mod:`my_extensions.youtube_transcript.format`.

Covers ``format_timestamp`` (the MM:SS formatter) and
``format_transcript`` (the markdown-block renderer). Both are pure —
no I/O, no fixtures.
"""

from __future__ import annotations

import pytest

from my_extensions.youtube_transcript.format import (
    TranscriptItem,
    format_timestamp,
    format_transcript,
)


# ---------------------------------------------------------------------------
# format_timestamp
# ---------------------------------------------------------------------------


def test_format_timestamp_zero():
    assert format_timestamp(0) == "00:00"


def test_format_timestamp_seconds_only():
    assert format_timestamp(7) == "00:07"


def test_format_timestamp_minutes_and_seconds():
    assert format_timestamp(65) == "01:05"


def test_format_timestamp_long_video_keeps_minutes_unbounded():
    """We don't cap minutes — for very long videos (e.g. lectures) the
    minutes slot just grows."""
    assert format_timestamp(3661) == "61:01"


def test_format_timestamp_floors_fractional_seconds():
    assert format_timestamp(4.9) == "00:04"
    assert format_timestamp(59.999) == "00:59"


def test_format_timestamp_clamps_negative_to_zero():
    """Negative inputs (shouldn't happen, but be defensive) clamp to 0."""
    assert format_timestamp(-5) == "00:00"


# ---------------------------------------------------------------------------
# format_transcript
# ---------------------------------------------------------------------------


def test_format_transcript_empty():
    assert format_transcript([]) == ""


def test_format_transcript_single_item():
    items = [TranscriptItem(text="Hello", start_seconds=0.0)]
    assert format_transcript(items) == "[00:00] Hello"


def test_format_transcript_multiple_items():
    items = [
        TranscriptItem(text="First line", start_seconds=0.0),
        TranscriptItem(text="Second line", start_seconds=4.0),
        TranscriptItem(text="Third line", start_seconds=12.5),
    ]
    assert format_transcript(items) == (
        "[00:00] First line\n"
        "[00:04] Second line\n"
        "[00:12] Third line"
    )


def test_format_transcript_preserves_text_exactly():
    """We don't strip whitespace, normalize case, or unescape HTML —
    the caller decides what to do with caption text. (The TS tool
    also passed text through verbatim.)"""
    items = [TranscriptItem(text="  hello  WORLD  ", start_seconds=0.0)]
    assert format_transcript(items) == "[00:00]   hello  WORLD  "


def test_format_transcript_uses_zero_padded_timestamps():
    """Timestamps should always be two digits, even when the video is
    only a few seconds long. Without padding, [0:1] would look weird
    next to [00:42]."""
    items = [
        TranscriptItem(text="a", start_seconds=0.0),
        TranscriptItem(text="b", start_seconds=9.0),
        TranscriptItem(text="c", start_seconds=10.0),
    ]
    out = format_transcript(items)
    assert "[00:00] a" in out
    assert "[00:09] b" in out
    assert "[00:10] c" in out


def test_transcript_item_is_hashable_for_set_membership():
    """TranscriptItem is a frozen dataclass — useful in tests that
    want to compare two lists without caring about order."""
    a = TranscriptItem(text="hi", start_seconds=1.0)
    b = TranscriptItem(text="hi", start_seconds=1.0)
    assert a == b
    assert hash(a) == hash(b)
