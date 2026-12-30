"""High-level transcript fetch: API first, yt-dlp as fallback.

The TS tool only used the npm ``youtube-transcript`` package. This
port adds a graceful fallback to ``yt-dlp`` subtitle extraction for
videos where the API path fails (age-restricted, region-locked, or
otherwise misbehaving), matching the user's standing preference for
robust error handling over silent failures.

The orchestrating ``fetch_transcript`` function is split into three
seams, each injectable:

- ``transcript_api``: a callable matching ``fetch_transcript_segments``'s
  signature. Default uses ``youtube_transcript_api.YouTubeTranscriptApi.fetch``.
- ``subprocess_runner``: a callable matching ``SubprocessRunner``'s
  signature. Default wraps ``subprocess.run``.
- ``fetch_impl``: a ``polite_fetch``-compatible callable for the
  yt-dlp post-download step (we don't currently download anything
  via HTTP, but the seam is there for future enhancements).

Returns a :class:`TranscriptResult` whose ``text`` is the formatted
markdown block ready to print, plus the structured fields the CLI
needs to build its header.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Callable, List, Optional

from .extract import extract_video_id
from .format import TranscriptItem, format_transcript
from .metadata import (
    SubprocessRunner,
    VideoMetadata,
    _default_subprocess_runner,
    get_video_metadata,
    is_yt_dlp_available,
    require_yt_dlp,
)


# A callable that returns a list of TranscriptItem given a video ID.
TranscriptFetcher = Callable[[str], List[TranscriptItem]]


def default_transcript_api(video_id: str) -> List[TranscriptItem]:
    """Fetch transcripts via the ``youtube-transcript-api`` package.

    The library's ``fetch`` method returns
    ``FetchedTranscript[FetchedTranscriptSnippet]`` whose snippets have
    ``text``, ``start`` (float seconds), and ``duration`` (float
    seconds). We translate to our own ``TranscriptItem`` so the rest of
    the pipeline doesn't depend on the library's types.
    """
    # Local import keeps the module importable even if the optional
    # dependency is missing — tests that don't exercise the default
    # path can stub ``transcript_api`` and never trigger this.
    from youtube_transcript_api import YouTubeTranscriptApi

    fetched = YouTubeTranscriptApi().fetch(video_id, languages=("en",))
    return [
        TranscriptItem(text=snippet.text, start_seconds=float(snippet.start))
        for snippet in fetched
    ]


class TranscriptError(RuntimeError):
    """Raised when neither the API nor the yt-dlp fallback yields a transcript."""


class InvalidURLError(ValueError):
    """Raised when the input isn't a recognisable YouTube URL."""


@dataclass(frozen=True)
class TranscriptResult:
    """What :func:`fetch_transcript` returns.

    Attributes:
        video_id: 11-char YouTube ID.
        url: original URL passed in (echoed for display).
        title: video title if we could fetch it, else ``None``.
        transcript_text: formatted markdown block (timestamps + lines).
            Empty string when no transcript was available.
        plain_text: concatenated caption text without timestamps, for
            downstream consumers that want a single string.
        items: structured list of segments (empty on failure).
        error: error description when the fetch failed; ``None`` on
            success.
    """

    video_id: str
    url: str
    title: Optional[str]
    transcript_text: str
    plain_text: str
    items: List[TranscriptItem]
    error: Optional[str]


def fetch_transcript(
    url: str,
    include_metadata: bool = True,
    *,
    transcript_api: Optional[TranscriptFetcher] = None,
    subprocess_runner: Optional[SubprocessRunner] = None,
) -> TranscriptResult:
    """Fetch a YouTube transcript end-to-end.

    Steps:
      1. Extract the video ID. Bail with :class:`InvalidURLError` if
         the URL is unrecognised.
      2. If ``include_metadata``, fetch the title via
         :func:`get_video_metadata`.
      3. Try ``youtube-transcript-api``. On any failure, fall back to
         ``yt-dlp`` subtitle extraction. If both fail, raise
         :class:`TranscriptError` so the CLI surfaces a clear message.
      4. Render the segments and return them.

    All I/O is injectable; the default impls shell out to the real
    services. Tests pass stubs for both ``transcript_api`` and
    ``subprocess_runner``.
    """
    video_id = extract_video_id(url)
    if not video_id:
        raise InvalidURLError(
            "Invalid YouTube URL. Please provide a valid YouTube video URL "
            "(e.g., https://www.youtube.com/watch?v=...)"
        )

    title: Optional[str] = None
    if include_metadata:
        try:
            meta: VideoMetadata = get_video_metadata(
                url, subprocess_runner=subprocess_runner,
            )
            title = meta.title
        except Exception:
            # Metadata is best-effort. Don't fail the transcript fetch
            # just because yt-dlp/oembed blipped.
            title = None

    items: List[TranscriptItem] = []
    fetch_error: Optional[str] = None

    api = transcript_api or default_transcript_api
    try:
        items = list(api(video_id))
    except Exception as exc:
        fetch_error = f"youtube-transcript-api: {exc}"

    if not items and is_yt_dlp_available(subprocess_runner=subprocess_runner):
        try:
            items = _fetch_via_yt_dlp(video_id, subprocess_runner=subprocess_runner)
            fetch_error = None
        except Exception as exc:
            fetch_error = (
                f"{fetch_error}; yt-dlp fallback: {exc}"
                if fetch_error
                else f"yt-dlp fallback: {exc}"
            )

    if not items:
        # Compose a user-friendly error message.
        msg = (
            "No transcript available for this video. The video may not "
            "have captions or they may be disabled by the creator."
        )
        if fetch_error:
            msg = f"{msg} (details: {fetch_error})"
        raise TranscriptError(msg)

    plain = " ".join(item.text for item in items)
    return TranscriptResult(
        video_id=video_id,
        url=url,
        title=title,
        transcript_text=format_transcript(items),
        plain_text=plain,
        items=items,
        error=None,
    )


def _fetch_via_yt_dlp(
    video_id: str,
    *,
    subprocess_runner: Optional[SubprocessRunner] = None,
) -> List[TranscriptItem]:
    """Fetch English subtitles via ``yt-dlp`` and parse the json3 output.

    Uses ``yt-dlp --write-auto-sub --write-subs --skip-download
    --sub-format json3 --sub-lang en`` against a temp directory so the
    downloaded ``<id>.en.json3`` file is cleaned up automatically.

    Raises whatever ``yt-dlp`` raises (typically
    ``subprocess.CalledProcessError`` or ``subprocess.TimeoutExpired``);
    the caller wraps this in a friendlier error.
    """
    require_yt_dlp(subprocess_runner=subprocess_runner)
    runner = subprocess_runner or _default_subprocess_runner

    with tempfile.TemporaryDirectory() as tmpdir:
        out_template = os.path.join(tmpdir, f"{video_id}.%(ext)s")
        cmd = [
            "yt-dlp",
            "--skip-download",
            "--write-auto-sub",
            "--write-subs",
            "--sub-format", "json3",
            "--sub-lang", "en",
            "--no-warnings",
            "--no-check-certificate",
            "-o", out_template,
            f"https://www.youtube.com/watch?v={video_id}",
        ]
        runner(cmd, timeout=60.0)

        # yt-dlp writes one file per language; we asked for ``en`` so
        # the file is ``<id>.en.json3`` (or just ``<id>.json3`` when
        # there's only one language track).
        candidate = os.path.join(tmpdir, f"{video_id}.en.json3")
        if not os.path.exists(candidate):
            candidate = os.path.join(tmpdir, f"{video_id}.json3")
        if not os.path.exists(candidate):
            raise TranscriptError("yt-dlp produced no subtitle file")

        with open(candidate, "r", encoding="utf-8") as fh:
            data = json.load(fh)

    return _parse_json3_subtitles(data)


def _parse_json3_subtitles(data: dict) -> List[TranscriptItem]:
    """Convert a yt-dlp json3 subtitle payload to a list of TranscriptItem.

    json3 schema (yt-dlp's default): top-level dict with a ``events``
    key holding a list. Each event is a dict with ``tStartMs`` (int
    milliseconds), ``dDurationMs`` (int milliseconds), and ``segs``
    (list of ``{"utf8": "text"}``). We join segments inside one event
    so the timestamp matches what a viewer would see on screen.
    """
    items: List[TranscriptItem] = []
    for event in data.get("events", []):
        start_ms = event.get("tStartMs", 0)
        segments = event.get("segs") or []
        text = "".join(seg.get("utf8", "") for seg in segments).strip()
        if not text:
            continue
        items.append(TranscriptItem(text=text, start_seconds=start_ms / 1000.0))
    return items


def render_result(result: TranscriptResult) -> str:
    """Build the human-readable output block for ``result``.

    Prepends a header line (``Video: <title>``, or ``Video ID: <id>``
    if no title was found) and a separator, then the formatted
    transcript block. Mirrors the TS output verbatim.
    """
    if result.title:
        header = (
            f"Video: {result.title}\n"
            f"URL: {result.url}\n"
            f"Video ID: {result.video_id}\n"
        )
    else:
        header = f"Video ID: {result.video_id}\n"
    return f"{header}\n---\n\n{result.transcript_text}"


__all__ = [
    "TranscriptError",
    "InvalidURLError",
    "TranscriptFetcher",
    "TranscriptResult",
    "default_transcript_api",
    "fetch_transcript",
    "render_result",
]
