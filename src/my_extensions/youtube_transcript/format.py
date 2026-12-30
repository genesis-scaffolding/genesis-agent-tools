"""Render transcript segments as a markdown-friendly block.

The TS tool formatted segments as ``[MM:SS] text`` lines joined by
newlines. This module ports that exact shape, plus a small
``TranscriptItem`` dataclass so the rest of the subpackage can pass
normalised data around without leaking youtube-transcript-api's
snippets (which carry different field names than yt-dlp's json3
output).

The two helpers are pure — no I/O, no side effects, no globals — so
they're trivial to unit-test against fixed inputs.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TranscriptItem:
    """A single caption segment.

    Attributes:
        text: caption text for this segment (already normalised — no
            surrounding whitespace, no embedded newlines).
        start_seconds: offset from the start of the video, in seconds.
            Fractional values are allowed; we floor them for display.
    """

    text: str
    start_seconds: float


def format_timestamp(seconds: float) -> str:
    """Format ``seconds`` as zero-padded ``MM:SS``.

    Mirrors the TS ``formatTimestamp``: integer minutes, integer
    seconds (floored), both zero-padded to width 2. Long videos (>= 1
    hour) render as three or more digits in the minutes slot — that's
    fine, the agent can read it.
    """
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    return f"{mins:02d}:{secs:02d}"


def format_transcript(items: list[TranscriptItem]) -> str:
    """Render ``items`` as a block of ``[MM:SS] text`` lines.

    Returns an empty string when ``items`` is empty so callers can
    pass through without a special case. The block has no leading or
    trailing newline; the caller decides how to frame it (the CLI
    prefixes it with a header line and a ``---\\n\\n`` separator).
    """
    if not items:
        return ""
    return "\n".join(
        f"[{format_timestamp(item.start_seconds)}] {item.text}"
        for item in items
    )


__all__ = ["TranscriptItem", "format_timestamp", "format_transcript"]
