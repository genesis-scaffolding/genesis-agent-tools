"""Fetch YouTube video metadata via ``yt-dlp`` or the oembed fallback.

The TS tool used ``child_process.exec`` to shell out to ``yt-dlp`` for
the rich metadata (``--dump-json``) and to ``curl`` for the lightweight
oembed endpoint. The Python port uses ``subprocess.run`` with
``capture_output=True`` for the same job.

Two design choices worth flagging:

1. The subprocess runner is **injected** so tests can stub it without
   monkey-patching ``subprocess.run``. The default wraps
   ``subprocess.run``; tests pass a callable that returns canned
   ``subprocess.CompletedProcess`` objects.

2. ``yt-dlp`` is detected at runtime. The TS code degraded silently
   when ``yt-dlp`` was missing (falling through to oembed); this port
   keeps that fallback but adds ``require_yt_dlp()`` for code paths
   that genuinely need ``yt-dlp`` (e.g. the transcript-subtitle
   fallback), so missing ``yt-dlp`` surfaces as a clear error instead
   of an opaque failure.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from typing import Callable, Optional

from my_extensions.utils.http import polite_fetch

from .extract import extract_video_id


# A subprocess runner takes an argv list and a timeout in seconds, and
# returns the result of ``subprocess.run``. Tests inject a stub.
SubprocessRunner = Callable[[list[str], float], subprocess.CompletedProcess]


def _default_subprocess_runner(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    """Default subprocess runner: ``subprocess.run`` with text mode."""
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


@dataclass(frozen=True)
class VideoMetadata:
    """Subset of YouTube metadata we bother to surface.

    The TS tool carried ``title``, ``description``, and ``duration``.
    Only ``title`` was ever rendered in the final output. We keep
    ``description`` and ``duration`` in the dataclass so the API is
    forward-compatible, but for now the CLI only prints the title.
    """

    title: Optional[str] = None
    description: Optional[str] = None
    duration: Optional[float] = None


def is_yt_dlp_available(
    *,
    subprocess_runner: Optional[SubprocessRunner] = None,
) -> bool:
    """Return True if ``yt-dlp`` is on PATH.

    We test by trying ``yt-dlp --version`` (which always exits 0 when
    the binary is runnable). Using ``shutil.which`` first is cheaper
    and avoids spawning a subprocess for the common "not installed"
    case, but we still back it with an actual invocation so a broken
    install (binary on PATH but exit non-zero) is detected.
    """
    if shutil.which("yt-dlp") is None:
        return False
    runner = subprocess_runner or _default_subprocess_runner
    try:
        result = runner(["yt-dlp", "--version"], timeout=5.0)
    except (subprocess.TimeoutExpired, OSError):
        return False
    return result.returncode == 0


def require_yt_dlp(
    *,
    subprocess_runner: Optional[SubprocessRunner] = None,
) -> None:
    """Raise ``YtDlpMissingError`` if ``yt-dlp`` isn't available.

    Use this at the top of code paths that genuinely need ``yt-dlp``
    (the subtitle-extraction fallback) so the failure mode is "you
    don't have yt-dlp installed" instead of "subprocess exited 127"
    leaking out of a deeper layer.
    """
    if not is_yt_dlp_available(subprocess_runner=subprocess_runner):
        raise YtDlpMissingError(
            "yt-dlp is not installed on this system. Install it with: "
            "brew install yt-dlp (macOS), apt install yt-dlp (Linux), or "
            "pip install yt-dlp."
        )


class YtDlpMissingError(RuntimeError):
    """Raised when a code path requires ``yt-dlp`` but it's not on PATH."""


def get_video_metadata(
    url: str,
    *,
    use_yt_dlp: bool = True,
    subprocess_runner: Optional[SubprocessRunner] = None,
    fetch_impl: Optional[Callable] = None,
) -> VideoMetadata:
    """Fetch metadata for ``url``; prefer ``yt-dlp`` when available.

    Returns an empty :class:`VideoMetadata` when both paths fail. This
    mirrors the TS behaviour (``return {};`` in the catch-all) — the
    caller treats "no metadata" as a non-fatal condition and renders
    the transcript without a title.
    """
    if use_yt_dlp and is_yt_dlp_available(subprocess_runner=subprocess_runner):
        runner = subprocess_runner or _default_subprocess_runner
        try:
            result = runner(
                [
                    "yt-dlp",
                    "--dump-json",
                    "--no-warnings",
                    "--no-check-certificate",
                    url,
                ],
                timeout=30.0,
            )
            if result.returncode == 0 and result.stdout:
                data = json.loads(result.stdout)
                return VideoMetadata(
                    title=data.get("title"),
                    description=data.get("description"),
                    duration=data.get("duration"),
                )
        except (subprocess.TimeoutExpired, OSError, json.JSONDecodeError):
            # Fall through to oembed.
            pass

    # Fallback: oembed (no API key, no auth). Uses the shared
    # ``polite_fetch`` helper so retries and User-Agent are
    # consistent with the rest of the codebase.
    video_id = extract_video_id(url)
    if video_id:
        try:
            result = polite_fetch(
                f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json",
                fetch_impl=fetch_impl,
                timeout=10.0,
            )
            if result.status_code == 200 and isinstance(result.body, dict):
                return VideoMetadata(title=result.body.get("title"))
        except Exception:
            # Oembed is best-effort. Fall through to the empty result.
            pass

    return VideoMetadata()


__all__ = [
    "VideoMetadata",
    "YtDlpMissingError",
    "is_yt_dlp_available",
    "require_yt_dlp",
    "get_video_metadata",
    "SubprocessRunner",
]
