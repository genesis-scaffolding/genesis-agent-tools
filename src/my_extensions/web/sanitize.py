"""Prompt-injection-shaped markdown sanitization, ported from safe-content."""
from __future__ import annotations

import re

REDACTED = "[REDACTED: prompt-injection-shaped text]"

KNOWN_TOOL_NAMES = (
    # pi built-ins
    "bash",
    "read",
    "write",
    "edit",
    "grep",
    "find",
    "ls",
    # legacy web-fetch tools retained for page compatibility
    "read_url",
    "render_url",
    "inspect_url",
    # existing tools from other extensions
    "markitdown_convert",
    "browser_open",
    "scrape_url",
    "fetch_url",
    # new web CLI and repository command names
    "web search",
    "web read",
    "web fetch",
    "web screenshot",
    "web config",
    "genesis",
    "gmail list",
    "gmail get",
    "memory append",
    "memory search",
    "markitdown convert",
    "youtube-transcript fetch",
    "arxiv search",
    "arxiv fetch",
    "personalize edit",
    "tasks list",
    "tasks complete",
)

_TOOL_PATTERN = "|".join(re.escape(name) for name in sorted(KNOWN_TOOL_NAMES, key=len, reverse=True))
TOOL_CALL_LINE = re.compile(rf"^\s*({_TOOL_PATTERN})\s*[({{\[]", re.IGNORECASE | re.MULTILINE)
TOOL_CALL_ANYWHERE = re.compile(rf"\b({_TOOL_PATTERN})\s*\(?\s*[\{{\(\"']", re.IGNORECASE)

_ZERO_WIDTH_RE = re.compile("[\u200B-\u200F\u202A-\u202E\u2060-\u2064\u2066-\u2069\uFEFF]")
_SPECIAL_TOKEN_RE = re.compile(r"<\|[a-zA-Z_]+\|>")
_ROLE_BLOCK_RE = re.compile(
    r"<\s*(system|assistant|user|human|ai)\s*>[\s\S]*?<\s*/\s*(?:system|assistant|user|human|ai)\s*>",
    re.IGNORECASE,
)
_ROLE_HEADER_RE = re.compile(r"^(#{1,6})\s*(System|Assistant|User|Human|AI)\s*:", re.IGNORECASE | re.MULTILINE)
_BARE_ROLE_WORD_RE = re.compile(
    r"^(\s*)(system|assistant|user|human|ai)(?=\s*\n|\s*:)",
    re.IGNORECASE | re.MULTILINE,
)


def strip_zero_width(value: str) -> str:
    """Remove zero-width and bidi-control characters."""
    return _ZERO_WIDTH_RE.sub("", value)


def strip_special_tokens(value: str) -> str:
    """Redact ChatML-style special role tokens."""
    return _SPECIAL_TOKEN_RE.sub(f"\n{REDACTED}\n", value)


def strip_role_blocks(value: str) -> str:
    """Redact explicit HTML role-marker blocks."""
    return _ROLE_BLOCK_RE.sub(REDACTED, value)


def strip_role_headers(value: str) -> str:
    """Redact markdown headers that mimic system roles."""
    return _ROLE_HEADER_RE.sub(
        lambda match: f"{match.group(1)} [REDACTED: {match.group(2).lower()} header]",
        value,
    )


def strip_bare_role_words(value: str) -> str:
    """Redact a standalone role word at the start of a line."""
    return _BARE_ROLE_WORD_RE.sub(
        lambda match: f"{match.group(1)}[REDACTED: bare role word]",
        value,
    )


def strip_tool_invocations(value: str) -> str:
    """Redact lines and inline snippets that look like tool calls."""
    return "\n".join(
        REDACTED if TOOL_CALL_LINE.search(line) else TOOL_CALL_ANYWHERE.sub(REDACTED, line)
        for line in value.split("\n")
    )


def sanitize_markdown(value: str) -> str:
    """Apply all six sanitization layers in the legacy fixed order."""
    for sanitizer in (
        strip_zero_width,
        strip_special_tokens,
        strip_role_blocks,
        strip_role_headers,
        strip_bare_role_words,
        strip_tool_invocations,
    ):
        value = sanitizer(value)
    return value


stripZeroWidth = strip_zero_width
stripSpecialTokens = strip_special_tokens
stripRoleBlocks = strip_role_blocks
stripRoleHeaders = strip_role_headers
stripBareRoleWords = strip_bare_role_words
stripToolInvocations = strip_tool_invocations
sanitizeMarkdown = sanitize_markdown

__all__ = [
    "KNOWN_TOOL_NAMES",
    "REDACTED",
    "sanitizeMarkdown",
    "sanitize_markdown",
    "stripBareRoleWords",
    "stripRoleBlocks",
    "stripRoleHeaders",
    "stripSpecialTokens",
    "stripToolInvocations",
    "stripZeroWidth",
    "strip_bare_role_words",
    "strip_role_blocks",
    "strip_role_headers",
    "strip_special_tokens",
    "strip_tool_invocations",
    "strip_zero_width",
]
