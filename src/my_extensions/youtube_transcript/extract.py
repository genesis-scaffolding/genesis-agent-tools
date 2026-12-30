"""Extract YouTube video IDs from URLs (or raw 11-char IDs).

The TS implementation recognised four URL shapes plus the bare-ID form.
This is a direct port of that regex set:

    https://www.youtube.com/watch?v=<id>
    https://youtu.be/<id>
    https://www.youtube.com/embed/<id>
    https://www.youtube.com/v/<id>
    <id> alone (11 chars, [a-zA-Z0-9_-])

Returns ``None`` when no pattern matches. Pure function: no I/O, no
globals. Easy to unit-test with a handful of URL shapes.
"""

from __future__ import annotations

import re
from typing import Final

# Combined alternation. Group 1 captures the 11-char ID. Pattern 0 is
# searched (unanchored) anywhere in the URL; pattern 1 has ``^...$`` to
# match a bare ID where the whole input is the ID. Both capture into
# group 1 so the extraction code is uniform.
_VIDEO_ID_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(
        r"(?:youtube\.com/watch\?v=|youtu\.be/|youtube\.com/embed/|youtube\.com/v/)"
        r"([a-zA-Z0-9_-]{11})"
    ),
    re.compile(r"^([a-zA-Z0-9_-]{11})$"),
)


def extract_video_id(url: str) -> str | None:
    """Return the 11-char YouTube video ID from ``url``, or ``None``.

    Accepts any of the standard YouTube URL forms, plus a bare
    11-character ID. The function does NOT validate that the ID
    corresponds to a real video; that's the API caller's job.

    Examples:
        >>> extract_video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        'dQw4w9WgXcQ'
        >>> extract_video_id("https://youtu.be/dQw4w9WgXcQ")
        'dQw4w9WgXcQ'
        >>> extract_video_id("dQw4w9WgXcQ")
        'dQw4w9WgXcQ'
        >>> extract_video_id("https://example.com/")
        None
    """
    # Pattern 0 is unanchored — it must match a substring of the URL
    # anywhere (this matches the TS ``url.match(pattern)`` semantics,
    # which also searches the whole string for the first hit). Pattern 1
    # is anchored (``^...$``) because a bare ID is the whole input.
    head_match = _VIDEO_ID_PATTERNS[0].search(url)
    if head_match and head_match.group(1):
        return head_match.group(1)
    bare_match = _VIDEO_ID_PATTERNS[1].match(url)
    if bare_match and bare_match.group(1):
        return bare_match.group(1)
    return None


__all__ = ["extract_video_id"]
