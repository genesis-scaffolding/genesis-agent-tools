"""Path helpers for pi's session store.

pi stores one JSONL file per session::

    ~/.pi/agent/sessions/--<slug>--/<timestamp>_<session-id>.jsonl

``<slug>`` is the session's working directory with the leading path
separator removed and ``/``, ``\\`` and ``:`` replaced by ``-``. So
``/home/gentran/Documents/my-agent-skills`` becomes
``--home-gentran-Documents-my-agent-skills--``.

The store root is injectable: :func:`default_session_root` honours the
``PI_SESSIONS_ROOT`` environment variable before falling back to
``~/.pi/agent/sessions``. Tests point it at a temporary directory and
never touch the real store.
"""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_SESSION_ROOT = "~/.pi/agent/sessions"
SESSION_ROOT_ENV = "PI_SESSIONS_ROOT"

#: Characters pi replaces with ``-`` when building the slug.
_SLUG_SEPARATORS = ("/", "\\", ":")


def default_session_root() -> Path:
    """Return the session store root.

    ``PI_SESSIONS_ROOT`` wins when set (used by tests and by anyone
    running pi against a non-default store); otherwise
    ``~/.pi/agent/sessions``.
    """
    env = os.environ.get(SESSION_ROOT_ENV)
    if env:
        return Path(env).expanduser()
    return Path(DEFAULT_SESSION_ROOT).expanduser()


def absolute_path(path: str | os.PathLike[str]) -> Path:
    """Return ``path`` as an absolute path without resolving symlinks.

    Symlinks are deliberately *not* resolved: pi slugs the path the
    process was started in, so ``/tmp/x`` slugs to ``--tmp-x--`` and
    not to whatever ``/tmp`` happens to point at.
    """
    return Path(os.path.abspath(os.path.expanduser(str(path))))


def slug_for_path(path: str | os.PathLike[str]) -> str:
    """Return the pi session-directory slug for a working directory.

    >>> slug_for_path("/home/gentran/Documents/my-agent-skills")
    '--home-gentran-Documents-my-agent-skills--'
    >>> slug_for_path("/tmp")
    '--tmp--'
    """
    absolute = absolute_path(path)
    text = str(absolute)
    if text.startswith("/"):
        text = text[1:]
    for sep in _SLUG_SEPARATORS:
        text = text.replace(sep, "-")
    return f"--{text}--"


def session_dir(root: Path, cwd: str | os.PathLike[str]) -> Path:
    """Return the session directory holding sessions for ``cwd``."""
    return root / slug_for_path(cwd)


def session_files(directory: Path) -> list[Path]:
    """Return the session files in ``directory``, newest filename first.

    pi names session files ``<timestamp>_<session-id>.jsonl`` where the
    timestamp is an ISO-8601 instant with ``:`` replaced by ``-``. The
    fixed-width format means lexicographic order is chronological order.
    """
    if not directory.is_dir():
        return []
    files = [p for p in directory.iterdir() if p.is_file() and p.name.endswith(".jsonl")]
    files.sort(key=lambda p: p.name, reverse=True)
    return files


def session_dirs(root: Path) -> list[Path]:
    """Return every session directory under ``root``."""
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir())


def session_id_from_filename(path: Path) -> str:
    """Return the session id encoded in a session file name.

    ``2026-10-23T06-52-43-982Z_s-gqhuy.jsonl`` -> ``s-gqhuy``.
    """
    name = path.name
    if name.endswith(".jsonl"):
        name = name[: -len(".jsonl")]
    _, _, session_id = name.rpartition("_")
    return session_id or name


__all__ = [
    "DEFAULT_SESSION_ROOT",
    "SESSION_ROOT_ENV",
    "absolute_path",
    "default_session_root",
    "session_dir",
    "session_dirs",
    "session_files",
    "session_id_from_filename",
    "slug_for_path",
]
