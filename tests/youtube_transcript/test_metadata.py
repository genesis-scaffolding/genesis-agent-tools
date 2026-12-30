"""Tests for :mod:`my_extensions.youtube_transcript.metadata`.

Covers:

- :func:`is_yt_dlp_available` — feature detection via the injected
  subprocess runner (so no real binary is touched).
- :func:`require_yt_dlp` — the clear-error path.
- :func:`get_video_metadata` — the yt-dlp + oembed fallback chain.
"""

from __future__ import annotations

import json
import subprocess
from typing import List
from unittest.mock import patch

import httpx
import pytest

from my_extensions.youtube_transcript.metadata import (
    VideoMetadata,
    YtDlpMissingError,
    get_video_metadata,
    is_yt_dlp_available,
    require_yt_dlp,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _completed(
    args: List[str], stdout: str = "", stderr: str = "", returncode: int = 0
) -> subprocess.CompletedProcess:
    """Build a fake ``CompletedProcess`` for the stub runner."""
    return subprocess.CompletedProcess(
        args=args, returncode=returncode, stdout=stdout, stderr=stderr,
    )


# ---------------------------------------------------------------------------
# is_yt_dlp_available
# ---------------------------------------------------------------------------


def test_is_yt_dlp_available_uses_which_first(monkeypatch):
    """If ``shutil.which`` says no, we skip the subprocess call."""
    monkeypatch.setattr("my_extensions.youtube_transcript.metadata.shutil.which", lambda _: None)

    def runner(args, timeout):
        raise AssertionError("subprocess should not be called when shutil.which returns None")

    assert is_yt_dlp_available(subprocess_runner=runner) is False


def test_is_yt_dlp_available_runs_subprocess_when_which_finds_it(monkeypatch):
    monkeypatch.setattr(
        "my_extensions.youtube_transcript.metadata.shutil.which", lambda _: "/usr/bin/yt-dlp",
    )
    calls: list[List[str]] = []

    def runner(args, timeout):
        calls.append(args)
        return _completed(args=args, stdout="2026.08.19", returncode=0)

    assert is_yt_dlp_available(subprocess_runner=runner) is True
    assert calls == [["yt-dlp", "--version"]]


def test_is_yt_dlp_available_returns_false_on_nonzero_exit(monkeypatch):
    monkeypatch.setattr(
        "my_extensions.youtube_transcript.metadata.shutil.which", lambda _: "/usr/bin/yt-dlp",
    )
    runner = lambda args, timeout: _completed(args=args, returncode=1)
    assert is_yt_dlp_available(subprocess_runner=runner) is False


def test_is_yt_dlp_available_returns_false_on_timeout(monkeypatch):
    monkeypatch.setattr(
        "my_extensions.youtube_transcript.metadata.shutil.which", lambda _: "/usr/bin/yt-dlp",
    )

    def runner(args, timeout):
        raise subprocess.TimeoutExpired(cmd=args, timeout=timeout)

    assert is_yt_dlp_available(subprocess_runner=runner) is False


def test_is_yt_dlp_available_returns_false_on_oserror(monkeypatch):
    monkeypatch.setattr(
        "my_extensions.youtube_transcript.metadata.shutil.which", lambda _: "/usr/bin/yt-dlp",
    )

    def runner(args, timeout):
        raise OSError("permission denied")

    assert is_yt_dlp_available(subprocess_runner=runner) is False


# ---------------------------------------------------------------------------
# require_yt_dlp
# ---------------------------------------------------------------------------


def test_require_yt_dlp_silent_when_present(monkeypatch):
    monkeypatch.setattr(
        "my_extensions.youtube_transcript.metadata.shutil.which", lambda _: "/usr/bin/yt-dlp",
    )
    runner = lambda args, timeout: _completed(args=args, returncode=0)
    # Should NOT raise.
    require_yt_dlp(subprocess_runner=runner)


def test_require_yt_dlp_raises_with_install_instructions(monkeypatch):
    monkeypatch.setattr("my_extensions.youtube_transcript.metadata.shutil.which", lambda _: None)
    with pytest.raises(YtDlpMissingError) as excinfo:
        require_yt_dlp()
    msg = str(excinfo.value)
    assert "yt-dlp" in msg
    assert "brew install yt-dlp" in msg
    assert "apt install yt-dlp" in msg
    assert "pip install yt-dlp" in msg


# ---------------------------------------------------------------------------
# get_video_metadata — yt-dlp path
# ---------------------------------------------------------------------------


def test_get_video_metadata_yields_title_from_ytdlp(monkeypatch):
    monkeypatch.setattr(
        "my_extensions.youtube_transcript.metadata.shutil.which", lambda _: "/usr/bin/yt-dlp",
    )
    calls: list[List[str]] = []

    def runner(args, timeout):
        calls.append(args)
        # First call is the version probe; second is the dump-json.
        if args[1:] == ["--version"]:
            return _completed(args=args, returncode=0)
        payload = json.dumps({"title": "My Video", "description": "desc", "duration": 123})
        return _completed(args=args, stdout=payload, returncode=0)

    meta = get_video_metadata(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        subprocess_runner=runner,
    )
    assert meta == VideoMetadata(title="My Video", description="desc", duration=123)
    # We should NOT have fallen back to oembed (only the dump-json argv).
    assert any("--dump-json" in c for c in calls)


def test_get_video_metadata_falls_back_to_oembed_on_ytdlp_failure(monkeypatch):
    monkeypatch.setattr(
        "my_extensions.youtube_transcript.metadata.shutil.which", lambda _: "/usr/bin/yt-dlp",
    )

    def runner(args, timeout):
        if args[1:] == ["--version"]:
            return _completed(args=args, returncode=0)
        # dump-json fails.
        return _completed(args=args, returncode=1, stderr="error")

    def fake_fetch(method, url, **kw):
        request = httpx.Request(method, url)
        return httpx.Response(200, json={"title": "oembed title"}, request=request)

    meta = get_video_metadata(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        subprocess_runner=runner,
        fetch_impl=fake_fetch,
    )
    assert meta.title == "oembed title"


def test_get_video_metadata_skips_ytdlp_when_disabled(monkeypatch):
    """If use_yt_dlp=False, we go straight to oembed (no version probe)."""
    calls: list[List[str]] = []

    def runner(args, timeout):
        calls.append(args)
        return _completed(args=args, returncode=0)

    def fake_fetch(method, url, **kw):
        request = httpx.Request(method, url)
        return httpx.Response(200, json={"title": "oembed title"}, request=request)

    meta = get_video_metadata(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        use_yt_dlp=False,
        subprocess_runner=runner,
        fetch_impl=fake_fetch,
    )
    assert meta.title == "oembed title"
    # No yt-dlp invocations at all.
    assert calls == []


def test_get_video_metadata_returns_empty_when_both_fail(monkeypatch):
    """Both yt-dlp and oembed fail → empty VideoMetadata, no exception."""
    monkeypatch.setattr(
        "my_extensions.youtube_transcript.metadata.shutil.which", lambda _: "/usr/bin/yt-dlp",
    )

    def runner(args, timeout):
        return _completed(args=args, returncode=1, stderr="error")

    def fake_fetch(method, url, **kw):
        request = httpx.Request(method, url)
        return httpx.Response(500, text="boom", request=request)

    meta = get_video_metadata(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        subprocess_runner=runner,
        fetch_impl=fake_fetch,
    )
    assert meta == VideoMetadata()


def test_get_video_metadata_ytdlp_json_decode_error_falls_back(monkeypatch):
    """yt-dlp wrote garbage to stdout — treat as failure, fall back."""
    monkeypatch.setattr(
        "my_extensions.youtube_transcript.metadata.shutil.which", lambda _: "/usr/bin/yt-dlp",
    )

    def runner(args, timeout):
        if args[1:] == ["--version"]:
            return _completed(args=args, returncode=0)
        return _completed(args=args, stdout="not json", returncode=0)

    def fake_fetch(method, url, **kw):
        request = httpx.Request(method, url)
        return httpx.Response(200, json={"title": "from oembed"}, request=request)

    meta = get_video_metadata(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        subprocess_runner=runner,
        fetch_impl=fake_fetch,
    )
    assert meta.title == "from oembed"
