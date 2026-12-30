"""Tests for :mod:`my_extensions.youtube_transcript.transcript`.

The orchestrating :func:`fetch_transcript` has three injectable seams
(``transcript_api``, ``subprocess_runner``, ``fetch_impl``), so we can
exercise every branch without hitting YouTube or yt-dlp.

Coverage:

- Invalid URL → :class:`InvalidURLError`.
- Happy path with the API stub.
- API failure → yt-dlp fallback succeeds.
- API failure → yt-dlp fallback missing → :class:`TranscriptError`.
- Metadata inclusion toggled by ``include_metadata``.
- yt-dlp fallback parses json3 subtitles correctly.
- :func:`render_result` output shape.
"""

from __future__ import annotations

import json
import subprocess
from typing import List
from unittest.mock import patch

import pytest

from my_extensions.youtube_transcript.format import TranscriptItem
from my_extensions.youtube_transcript.transcript import (
    InvalidURLError,
    TranscriptError,
    TranscriptResult,
    _parse_json3_subtitles,
    fetch_transcript,
    render_result,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _stub_api(items: List[TranscriptItem]):
    """Build a transcript_api stub that always returns ``items``."""
    def _api(video_id: str) -> List[TranscriptItem]:
        return list(items)
    return _api


def _failing_api(message: str = "API down"):
    def _api(video_id: str):
        raise RuntimeError(message)
    return _api


def _completed(args, stdout="", returncode=0):
    return subprocess.CompletedProcess(
        args=args, returncode=returncode, stdout=stdout, stderr="",
    )


SAMPLE_ITEMS = [
    TranscriptItem(text="Hello world", start_seconds=0.0),
    TranscriptItem(text="How are you?", start_seconds=4.5),
    TranscriptItem(text="Fine, thanks.", start_seconds=9.0),
]


# ---------------------------------------------------------------------------
# Invalid URL
# ---------------------------------------------------------------------------


def test_fetch_transcript_rejects_invalid_url():
    with pytest.raises(InvalidURLError):
        fetch_transcript(
            "https://example.com/not-youtube",
            transcript_api=_stub_api(SAMPLE_ITEMS),
        )


def test_fetch_transcript_rejects_empty_url():
    with pytest.raises(InvalidURLError):
        fetch_transcript("", transcript_api=_stub_api(SAMPLE_ITEMS))


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_fetch_transcript_returns_items_and_text():
    result = fetch_transcript(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        transcript_api=_stub_api(SAMPLE_ITEMS),
    )
    assert isinstance(result, TranscriptResult)
    assert result.video_id == "dQw4w9WgXcQ"
    assert result.url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert result.items == SAMPLE_ITEMS
    assert result.error is None
    assert result.transcript_text == (
        "[00:00] Hello world\n"
        "[00:04] How are you?\n"
        "[00:09] Fine, thanks."
    )
    assert result.plain_text == "Hello world How are you? Fine, thanks."


def test_fetch_transcript_works_with_bare_id():
    result = fetch_transcript(
        "dQw4w9WgXcQ",
        transcript_api=_stub_api(SAMPLE_ITEMS),
    )
    assert result.video_id == "dQw4w9WgXcQ"


def test_fetch_transcript_skips_metadata_when_disabled(monkeypatch):
    """When include_metadata=False, get_video_metadata must not run."""
    with patch(
        "my_extensions.youtube_transcript.transcript.get_video_metadata"
    ) as mock_meta:
        result = fetch_transcript(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            include_metadata=False,
            transcript_api=_stub_api(SAMPLE_ITEMS),
        )
    mock_meta.assert_not_called()
    assert result.title is None


def test_fetch_transcript_runs_metadata_when_enabled(monkeypatch):
    sample_meta = type("M", (), {"title": "Video Title", "description": None, "duration": None})()
    with patch(
        "my_extensions.youtube_transcript.transcript.get_video_metadata",
        return_value=sample_meta,
    ) as mock_meta:
        result = fetch_transcript(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            include_metadata=True,
            transcript_api=_stub_api(SAMPLE_ITEMS),
        )
    mock_meta.assert_called_once()
    assert result.title == "Video Title"


def test_fetch_transcript_metadata_failure_is_swallowed(monkeypatch):
    """If metadata fetch raises, we continue with title=None."""

    def bad_meta(*args, **kw):
        raise RuntimeError("oembed 500")

    with patch(
        "my_extensions.youtube_transcript.transcript.get_video_metadata",
        side_effect=bad_meta,
    ):
        result = fetch_transcript(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            include_metadata=True,
            transcript_api=_stub_api(SAMPLE_ITEMS),
        )
    assert result.title is None
    assert result.error is None
    assert len(result.items) == 3


# ---------------------------------------------------------------------------
# Fallback path
# ---------------------------------------------------------------------------


def test_fetch_transcript_falls_back_to_ytdlp_on_api_failure(monkeypatch, tmp_path):
    """When the API raises and yt-dlp returns a valid json3 file, we use it."""
    # Mark yt-dlp as installed so the fallback engages.
    monkeypatch.setattr(
        "my_extensions.youtube_transcript.metadata.shutil.which", lambda _: "/usr/bin/yt-dlp",
    )

    # Pre-stage the json3 file yt-dlp would have written, so the
    # fallback can read it from the temp dir without us having to
    # actually invoke yt-dlp. We achieve this by patching
    # tempfile.TemporaryDirectory to return our pre-populated dir.
    json3 = {
        "events": [
            {"tStartMs": 0, "dDurationMs": 4000, "segs": [{"utf8": "Hi"}]},
            {"tStartMs": 4000, "dDurationMs": 3000, "segs": [{"utf8": "There"}]},
        ],
    }
    target = tmp_path / "dQw4w9WgXcQ.en.json3"
    target.write_text(json.dumps(json3))

    def runner(args, timeout):
        # The fallback writes to a temp dir; we want to copy our
        # pre-staged file there. The simplest way is to override
        # TemporaryDirectory so the ``with`` block yields our tmp_path.
        return _completed(args=args, returncode=0)

    # Patch TemporaryDirectory so the fallback reads from our staged file.
    import contextlib

    @contextlib.contextmanager
    def fake_tempdir():
        yield str(tmp_path)

    monkeypatch.setattr(
        "my_extensions.youtube_transcript.transcript.tempfile.TemporaryDirectory",
        fake_tempdir,
    )

    result = fetch_transcript(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        transcript_api=_failing_api(),
        subprocess_runner=runner,
    )
    assert result.error is None
    assert len(result.items) == 2
    assert result.items[0].text == "Hi"
    assert result.items[0].start_seconds == 0.0
    assert result.items[1].text == "There"
    assert result.items[1].start_seconds == 4.0


def test_fetch_transcript_raises_when_both_paths_fail(monkeypatch):
    """API fails AND yt-dlp unavailable → TranscriptError."""
    monkeypatch.setattr("my_extensions.youtube_transcript.metadata.shutil.which", lambda _: None)

    with pytest.raises(TranscriptError) as excinfo:
        fetch_transcript(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            transcript_api=_failing_api(),
        )
    msg = str(excinfo.value)
    assert "No transcript available" in msg
    assert "youtube-transcript-api" in msg  # error details surfaced


# ---------------------------------------------------------------------------
# _parse_json3_subtitles
# ---------------------------------------------------------------------------


def test_parse_json3_subtitles_basic():
    data = {
        "events": [
            {"tStartMs": 0, "dDurationMs": 2000, "segs": [{"utf8": "Hello"}]},
            {"tStartMs": 2000, "dDurationMs": 3000, "segs": [{"utf8": "World"}]},
        ],
    }
    items = _parse_json3_subtitles(data)
    assert len(items) == 2
    assert items[0] == TranscriptItem(text="Hello", start_seconds=0.0)
    assert items[1] == TranscriptItem(text="World", start_seconds=2.0)


def test_parse_json3_subtitles_joins_segments_within_one_event():
    """Multiple ``segs`` in one event concatenate into a single caption."""
    data = {
        "events": [
            {
                "tStartMs": 1000,
                "dDurationMs": 2000,
                "segs": [{"utf8": "Hello "}, {"utf8": "world"}],
            },
        ],
    }
    items = _parse_json3_subtitles(data)
    assert items[0].text == "Hello world"
    assert items[0].start_seconds == 1.0


def test_parse_json3_subtitles_skips_empty_events():
    data = {
        "events": [
            {"tStartMs": 0, "dDurationMs": 1000, "segs": []},
            {"tStartMs": 1000, "dDurationMs": 1000, "segs": [{"utf8": "kept"}]},
        ],
    }
    items = _parse_json3_subtitles(data)
    assert len(items) == 1
    assert items[0].text == "kept"


def test_parse_json3_subtitles_handles_missing_events_key():
    assert _parse_json3_subtitles({}) == []
    assert _parse_json3_subtitles({"events": []}) == []


# ---------------------------------------------------------------------------
# render_result
# ---------------------------------------------------------------------------


def test_render_result_with_title():
    result = TranscriptResult(
        video_id="dQw4w9WgXcQ",
        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        title="Rick Astley - Never Gonna Give You Up",
        transcript_text="[00:00] line one\n[00:04] line two",
        plain_text="line one line two",
        items=[],
        error=None,
    )
    out = render_result(result)
    assert "Video: Rick Astley - Never Gonna Give You Up" in out
    assert "URL: https://www.youtube.com/watch?v=dQw4w9WgXcQ" in out
    assert "Video ID: dQw4w9WgXcQ" in out
    assert "\n\n---\n\n" in out
    assert "[00:00] line one" in out


def test_render_result_without_title():
    result = TranscriptResult(
        video_id="dQw4w9WgXcQ",
        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        title=None,
        transcript_text="[00:00] line",
        plain_text="line",
        items=[],
        error=None,
    )
    out = render_result(result)
    assert "Video:" not in out
    assert "URL:" not in out
    assert "Video ID: dQw4w9WgXcQ" in out
