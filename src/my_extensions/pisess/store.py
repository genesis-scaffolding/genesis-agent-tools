"""Filesystem access to pi's session store.

The store is the only part of the subpackage that touches disk. It is
built around an injectable root so tests never read the real
``~/.pi`` tree::

    store = SessionStore(root=tmp_path)
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from .models import Session, iso_to_datetime, parse_session, read_header
from .paths import (
    absolute_path,
    default_session_root,
    session_dir,
    session_dirs,
    session_files,
    session_id_from_filename,
)


@dataclass
class SessionSummary:
    """One row of ``pisess list``."""

    id: str
    cwd: str
    start: Optional[datetime]
    path: Path
    messages: int = 0
    first_user_text: str = ""


class SessionStore:
    """Read-only access to a pi session store."""

    def __init__(self, root: Optional[os.PathLike[str] | str] = None) -> None:
        self.root = Path(root).expanduser() if root is not None else default_session_root()

    # -- directories ----------------------------------------------------

    def cwd_dir(self, cwd: str | os.PathLike[str]) -> Path:
        """Return the session directory for a working directory."""
        return session_dir(self.root, cwd)

    def all_dirs(self) -> list[Path]:
        """Return every session directory in the store."""
        return session_dirs(self.root)

    def files_for_cwd(self, cwd: str | os.PathLike[str]) -> list[Path]:
        """Return the session files recorded for a working directory."""
        return session_files(self.cwd_dir(cwd))

    # -- session lookup -------------------------------------------------

    def header(self, path: Path) -> dict:
        """Return the session header of a session file."""
        return read_header(path)

    def parse(self, path: Path) -> Optional[Session]:
        """Parse a session file."""
        return parse_session(path)

    def find_session_file(self, session_id: str, cwd: str | os.PathLike[str]) -> Optional[Path]:
        """Find the file holding ``session_id``.

        The current working directory's session directory is searched
        first; if the session is not there, every other session
        directory in the store is searched. A session matches either by
        its id in the file name or by the id in its header.
        """
        candidates = self.files_for_cwd(cwd)
        candidates += [
            f
            for directory in self.all_dirs()
            for f in session_files(directory)
            if directory != self.cwd_dir(cwd)
        ]

        for path in candidates:
            if session_id_from_filename(path) == session_id:
                return path

        # Fall back to the header id: pi names files after the session
        # id, but a session written by an older pi may differ.
        for path in candidates:
            header = read_header(path)
            if header.get("id") == session_id:
                return path
        return None

    def sessions_for_cwd(self, cwd: str | os.PathLike[str]) -> list[tuple[Path, dict]]:
        """Return ``(path, header)`` for every session of a directory."""
        out: list[tuple[Path, dict]] = []
        for path in self.files_for_cwd(cwd):
            header = read_header(path)
            if not header:
                continue
            out.append((path, header))
        return out

    def summary(self, path: Path, header: Optional[dict] = None) -> Optional[SessionSummary]:
        """Build the list-row summary of a session file."""
        if header is None:
            header = read_header(path)
        session = self.parse(path)
        if session is None:
            return None
        first_user = ""
        for message in session.messages:
            if message.role == "user":
                first_user = message.text
                break
        return SessionSummary(
            id=session.id,
            cwd=session.cwd,
            start=session.start or iso_to_datetime(header.get("timestamp")),
            path=path,
            messages=len(session.messages),
            first_user_text=first_user,
        )


def resolve_cwd(cwd: Optional[str | os.PathLike[str]]) -> Path:
    """Return the absolute working directory a command should act on."""
    if cwd is None:
        return absolute_path(os.getcwd())
    return absolute_path(cwd)


__all__ = ["SessionStore", "SessionSummary", "resolve_cwd"]
