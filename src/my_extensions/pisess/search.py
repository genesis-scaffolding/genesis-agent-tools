"""Text search over pi session transcripts.

Search covers user and assistant **text** blocks only. Thinking blocks,
tool-call arguments and tool results are deliberately out of scope: they
are model plumbing, not what the user said or the assistant answered.
"""

from __future__ import annotations

from typing import Iterable, Optional, Sequence

from .models import Message
from .render import FIND_EXCERPT_WIDTH, excerpt, one_line


def find_hits(
    messages: Iterable[Message],
    query: str,
    roles: Sequence[str] = ("user", "assistant"),
) -> list[dict]:
    """Return the search hits in a list of messages.

    Each hit is ``{"role", "ts", "excerpt"}``. One hit is recorded per
    matching text block, anchored on the block's first match.
    """
    needle = (query or "").lower()
    if not needle:
        return []

    hits: list[dict] = []
    for message in messages:
        if message.role not in roles:
            continue
        for block in message.blocks:
            if block.type != "text" or not block.text:
                continue
            index = block.text.lower().find(needle)
            if index < 0:
                continue
            hits.append(
                {
                    "role": message.role,
                    "ts": message.ts,
                    # One line per hit: the excerpt keeps the text around
                    # the match, with its line breaks collapsed.
                    "excerpt": one_line(
                        excerpt(
                            block.text,
                            index,
                            index + len(needle),
                            width=FIND_EXCERPT_WIDTH,
                        )
                    ),
                }
            )
    return hits


def parse_roles(value: Optional[str]) -> list[str]:
    """Parse a ``--roles`` flag value.

    ``user,assistant`` selects both; ``user`` or ``assistant`` select
    one. An unknown role raises ``ValueError``.
    """
    if value is None or not value.strip():
        return ["user", "assistant"]
    roles: list[str] = []
    for raw in value.split(","):
        role = raw.strip().lower()
        if not role:
            continue
        if role not in ("user", "assistant"):
            raise ValueError(f"Unknown role '{role}'. Use user, assistant.")
        if role not in roles:
            roles.append(role)
    if not roles:
        return ["user", "assistant"]
    return roles


__all__ = ["find_hits", "parse_roles"]
