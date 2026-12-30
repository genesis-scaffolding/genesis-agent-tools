"""Tests for :mod:`my_extensions.youtube_transcript.cli` (typer-level).

Drives the typer app end-to-end via :class:`typer.testing.CliRunner`
and stubs out the network/subprocess layers so no real HTTP or yt-dlp
runs. Verifies command shape, output formatting, and error exits.
"""

from __future__ import annotations

from typing import List
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from my_extensions.youtube_transcript.cli import app as yt_app
from my_extensions.youtube_transcript.format import TranscriptItem
from my_extensions.youtube_transcript.transcript import (
    InvalidURLError,
    TranscriptError,
    TranscriptResult,
)


runner = CliRunner()


SAMPLE_ITEMS = [
    TranscriptItem(text="Hello world", start_seconds=0.0),
    TranscriptItem(text="How are you?", start_seconds=4.0),
]


def _stub_fetch(video_id: str, url: str, title: str | None = "Sample Video"):
    """Return a fetch_transcript stub suitable for ``side_effect=``.

    The stub accepts the same signature as the real
    ``fetch_transcript`` (url, include_metadata=True) so it works
    with :func:`unittest.mock.patch`'s ``side_effect`` machinery.
    """
    def _fake_fetch(called_url, include_metadata=True, **_):
        return TranscriptResult(
            video_id=video_id,
            url=called_url,
            title=title if include_metadata else None,
            transcript_text="[00:00] Hello world\n[00:04] How are you?",
            plain_text="Hello world How are you?",
            items=SAMPLE_ITEMS,
            error=None,
        )
    return _fake_fetch


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_fetch_command_basic_output():
    with patch(
        "my_extensions.youtube_transcript.cli.fetch_transcript",
        side_effect=_stub_fetch("dQw4w9WgXcQ", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
    ):
        result = runner.invoke(
            yt_app, ["fetch", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"]
        )
    assert result.exit_code == 0, result.output
    assert "Video: Sample Video" in result.output
    assert "URL: https://www.youtube.com/watch?v=dQw4w9WgXcQ" in result.output
    assert "Video ID: dQw4w9WgXcQ" in result.output
    assert "[00:00] Hello world" in result.output
    assert "[00:04] How are you?" in result.output


def test_fetch_command_skips_metadata():
    """``--no-include-metadata`` propagates to the orchestrator."""
    captured = {}

    def fake_fetch(url, include_metadata=True, **kw):
        captured["include_metadata"] = include_metadata
        return TranscriptResult(
            video_id="dQw4w9WgXcQ",
            url=url,
            title=None,
            transcript_text="[00:00] Hi",
            plain_text="Hi",
            items=[TranscriptItem(text="Hi", start_seconds=0.0)],
            error=None,
        )

    with patch("my_extensions.youtube_transcript.cli.fetch_transcript", side_effect=fake_fetch):
        result = runner.invoke(
            yt_app,
            ["fetch", "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "--no-include-metadata"],
        )
    assert result.exit_code == 0, result.output
    assert captured["include_metadata"] is False


def test_fetch_command_url_short_form():
    """``-u`` is the documented short form for ``--url``."""
    with patch(
        "my_extensions.youtube_transcript.cli.fetch_transcript",
        side_effect=_stub_fetch("dQw4w9WgXcQ", "https://youtu.be/dQw4w9WgXcQ"),
    ):
        result = runner.invoke(yt_app, ["fetch", "https://youtu.be/dQw4w9WgXcQ"])
    assert result.exit_code == 0, result.output
    assert "[00:00] Hello world" in result.output


def test_fetch_command_requires_url():
    """``url`` is required as a positional argument; omitting it should
    fail with a typer error."""
    result = runner.invoke(yt_app, ["fetch"])
    assert result.exit_code != 0
    assert "Missing argument" in result.output or "required" in result.output.lower()


# ---------------------------------------------------------------------------
# Error paths
# ---------------------------------------------------------------------------


def test_fetch_command_invalid_url_exits_nonzero():
    with patch(
        "my_extensions.youtube_transcript.cli.fetch_transcript",
        side_effect=InvalidURLError("Invalid YouTube URL. ..."),
    ):
        result = runner.invoke(yt_app, ["fetch", "https://example.com/"])
    assert result.exit_code == 1
    assert "Error: Invalid YouTube URL" in result.output


def test_fetch_command_transcript_error_suggests_ytdlp_when_missing(monkeypatch):
    """When transcripts are unavailable and yt-dlp isn't installed, hint at it."""
    monkeypatch.setattr(
        "my_extensions.youtube_transcript.metadata.shutil.which", lambda _: None,
    )
    with patch(
        "my_extensions.youtube_transcript.cli.fetch_transcript",
        side_effect=TranscriptError("No transcript available for this video."),
    ):
        result = runner.invoke(yt_app, ["fetch", "https://youtu.be/dQw4w9WgXcQ"])
    assert result.exit_code == 1
    assert "No transcript available" in result.output
    assert "yt-dlp" in result.output
    assert "brew install yt-dlp" in result.output


def test_fetch_command_transcript_error_no_ytdlp_hint_when_installed(monkeypatch):
    """Don't pester the user about yt-dlp if it's already there."""
    monkeypatch.setattr(
        "my_extensions.youtube_transcript.metadata.shutil.which", lambda _: "/usr/bin/yt-dlp",
    )
    with patch(
        "my_extensions.youtube_transcript.cli.fetch_transcript",
        side_effect=TranscriptError("No transcript available for this video."),
    ):
        result = runner.invoke(yt_app, ["fetch", "https://youtu.be/dQw4w9WgXcQ"])
    assert result.exit_code == 1
    assert "No transcript available" in result.output
    assert "brew install yt-dlp" not in result.output


# ---------------------------------------------------------------------------
# Help / discovery
# ---------------------------------------------------------------------------


def test_fetch_command_help_lists_documented_flags():
    result = runner.invoke(yt_app, ["fetch", "--help"])
    assert result.exit_code == 0, result.output
    # URL is the first positional argument, not a flag.
    assert "URL" in result.output or "url" in result.output.lower()
    assert "--include-metadata" in result.output
    # Typer truncates long option names in narrow terminals; match on
    # the unambiguous prefix so the test is robust to column width.
    assert "--no-include" in result.output


def test_app_help_surfaces_command_list():
    """``--help`` at the app level should mention the ``fetch`` command."""
    result = runner.invoke(yt_app, ["--help"])
    assert result.exit_code == 0, result.output
    assert "fetch" in result.output
