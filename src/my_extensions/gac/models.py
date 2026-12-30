"""Pydantic models matching the GAC (genesis-agent-context) REST API.

The wire shapes come from the GAC FastAPI app
(``src/agent_context/api/schemas.py``). Two vocabularies matter and
they are deliberately different from the sibling ``genesis`` CLI:

- Journal entry types are ``memory | memory-synthesis | daily-handover``
  (three values, all day-anchored) instead of genesis's
  ``daily | briefing | weekly | ...``.
- Profile-store targets are ``profile | protocol`` (ADR-031 / ADR-034)
  instead of genesis's ``profile | life_story``.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class JournalType(str, Enum):
    """The three GAC journal entry types.

    All three are day-anchored: ``reference_date == date``. The CLI
    pins the type per command group (memory / synthesis / handover),
    so this enum is never exposed as a user-facing ``--type`` flag.
    """

    MEMORY = "memory"
    MEMORY_SYNTHESIS = "memory-synthesis"
    DAILY_HANDOVER = "daily-handover"


class ProfileTarget(str, Enum):
    """The two profile-store documents."""

    PROFILE = "profile"
    PROTOCOL = "protocol"


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TokenOut(BaseModel):
    """``POST /auth/login`` / ``POST /auth/refresh`` response."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


# ---------------------------------------------------------------------------
# Journals
# ---------------------------------------------------------------------------


class JournalEntryCreateIn(BaseModel):
    """Body for ``POST /journals``."""

    type: JournalType
    date: date
    reference_date: Optional[date] = None
    title: Optional[str] = None
    content: str


class JournalEntryUpdateIn(BaseModel):
    """Body for ``PATCH /journals/{uid}``.

    Only ``title`` and ``content`` are mutable — ``date``,
    ``reference_date`` and ``type`` are creation-time only.
    """

    title: Optional[str] = None
    content: Optional[str] = None


class JournalEntryOut(BaseModel):
    """A journal entry as returned by the API."""

    uid: str
    type: Optional[JournalType] = None
    date: date
    reference_date: Optional[date] = None
    title: Optional[str] = None
    content: str
    created: Optional[datetime] = None
    modified: Optional[datetime] = None


class JournalListOut(BaseModel):
    """``GET /journals`` response."""

    items: list[JournalEntryOut]
    total: int
    offset: int
    limit: int


class JournalSearchResultItemOut(BaseModel):
    """One hit from ``GET /journals/search``."""

    uid: str
    type: Optional[JournalType] = None
    date: date
    title: Optional[str] = None
    score: int
    snippet: str


class JournalSearchOut(BaseModel):
    """``GET /journals/search`` response."""

    items: list[JournalSearchResultItemOut]
    total: int
    query: str


# ---------------------------------------------------------------------------
# Profile store (persona + protocol)
# ---------------------------------------------------------------------------


class ProfileContentOut(BaseModel):
    """``GET /profile/{target}`` / ``GET /protocol`` response."""

    target: ProfileTarget
    path: str
    content: str


class ProfileWriteIn(BaseModel):
    """Body for ``PUT /profile/{target}`` / ``PUT /protocol``."""

    content: str
    note: Optional[str] = None


class ProfileEditIn(BaseModel):
    """Body for ``PATCH /profile/{target}`` / ``PATCH /protocol``.

    ``global_replace`` replaces every occurrence; the default is
    first-only. An empty ``old_text`` is rejected by the server.
    """

    old_text: str
    new_text: str
    global_replace: bool = False
    note: Optional[str] = None


class ProfileWriteOut(BaseModel):
    """``PUT`` / ``PATCH`` response on the profile store."""

    target: ProfileTarget
    path: str
    bytes_written: int
    replacements: int = 0
    snapshot: Optional[str] = None


class ProfileSnapshotOut(BaseModel):
    """One snapshot row in a history response."""

    ts: str
    filename: str
    sha: Optional[str] = None
    size: int
    command: Optional[str] = None
    note: Optional[str] = None


class ProfileHistoryOut(BaseModel):
    """``GET /profile/{target}/history`` response."""

    target: ProfileTarget
    rows: list[ProfileSnapshotOut]
    total: int


class ProfileRestoreIn(BaseModel):
    """Body for ``POST /profile/{target}/restore``."""

    version: str
    note: Optional[str] = None


class ProfileRestoreOut(BaseModel):
    """``POST /profile/{target}/restore`` response."""

    target: ProfileTarget
    applied_filename: str
    applied_size: int
    pre_restore_snapshot: Optional[str] = None


__all__ = [
    "JournalEntryCreateIn",
    "JournalEntryOut",
    "JournalEntryUpdateIn",
    "JournalListOut",
    "JournalSearchOut",
    "JournalSearchResultItemOut",
    "JournalType",
    "ProfileContentOut",
    "ProfileEditIn",
    "ProfileHistoryOut",
    "ProfileRestoreIn",
    "ProfileRestoreOut",
    "ProfileSnapshotOut",
    "ProfileTarget",
    "ProfileWriteIn",
    "ProfileWriteOut",
    "TokenOut",
]
