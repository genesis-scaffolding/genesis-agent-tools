"""Where the pi state of a CLI lives: the pi home and the workspace pi dir.

Two directories matter for the CLIs in this package:

* the **workspace pi dir** — ``<workspace>/.pi/`` — the project-local
  convention every CLI here already follows (tokens, caches, the
  ``gmail-config.json``).
* the **pi home** — ``$PI_CODING_AGENT_DIR`` when that variable is set
  and non-empty, otherwise ``$HOME/.pi/agent`` — the box-wide pi
  directory. The CLI state files sit *directly* under it, mirroring the
  workspace layout (``<workspace>/.pi/<name>-tokens.json`` versus
  ``<pi-home>/<name>-tokens.json``).

The resolution rule the three CLIs share:

* an **explicit workspace** (``--cwd <dir>``) is a *hard pin*: the files
  live at ``<dir>/.pi/`` and nowhere else — no walk up, no pi home.
* the **implicit workspace** (the process working directory) *escalates*:
  the nearest ancestor whose ``.pi/`` already holds one of the wanted
  files wins, and when no ancestor holds one the pi home is used. That
  makes one ``auth login`` cover every directory on the box while a
  project-local file keeps winning over the shared one.

The module is deliberately dependency-light (``os`` / ``pathlib`` only)
so it can be imported from anywhere in the package.
"""

from __future__ import annotations

import os
from pathlib import Path


#: Name of the per-workspace pi directory.
PI_DIR_NAME = ".pi"

#: Environment variable that overrides the pi home directory.
PI_HOME_ENV_VAR = "PI_CODING_AGENT_DIR"


def pi_home_dir(home: Path | str | None = None) -> Path:
    """Return the pi home directory.

    ``$PI_CODING_AGENT_DIR`` wins when it is set and non-empty (the
    guest exports it as ``$HOME/.pi/agent``); otherwise the home is
    ``<home>/.pi/agent`` (``~/.pi/agent`` by default).

    The ``home`` argument replaces ``Path.home()`` so tests do not have
    to touch the real environment; the environment override still wins
    over it, so a test that injects a home must unset the override.
    """
    override = os.environ.get(PI_HOME_ENV_VAR, "")
    if override.strip():
        return Path(override.strip()).expanduser()
    base = Path(home).expanduser() if home is not None else Path.home()
    return base / PI_DIR_NAME / "agent"


def resolve_pi_dir(
    start: Path | str,
    *filenames: str,
    home: Path | str | None = None,
) -> Path:
    """Return the directory that holds the pi files for ``start``.

    Walk up from ``start`` (inclusive) towards the filesystem root; the
    first ancestor whose ``.pi/`` contains any of ``filenames`` wins,
    and that ancestor's ``.pi/`` directory is returned. When no
    ancestor holds one of them, the pi home is returned — the shared
    location a single login writes to.

    Existence is the anchor, not parseability: a file that exists but
    cannot be parsed still anchors the directory (the caller then
    reports the unreadable file rather than silently escalating).

    With several ``filenames`` the first ancestor holding *any* of them
    wins, which is how the gmail config/token pair stays together.
    """
    current = Path(start).expanduser()
    if not current.is_absolute():
        current = Path.cwd() / current
    for candidate in (current, *current.parents):
        pi_dir = candidate / PI_DIR_NAME
        for name in filenames:
            if (pi_dir / name).is_file():
                return pi_dir
    return pi_home_dir(home)


def pi_cache_root(token_path: Path | str) -> Path:
    """Return the workspace root that owns the cache of ``token_path``.

    The cache follows the token file: it lives in the ``.pi/``
    directory next to the token file, so a workspace keeps its cache
    and a shared pi home keeps a shared cache. The root is the parent
    of the ``.pi/`` directory the token file lives in — the workspace
    for a project-local token, the home directory for a token in
    ``~/.pi/agent/``.

    A token path without a ``.pi/`` component (a pi home outside
    ``~/.pi/``) falls back to the directory holding the token file.
    """
    path = Path(token_path)
    for candidate in path.parents:
        if candidate.name == PI_DIR_NAME:
            return candidate.parent
    return path.parent


__all__ = [
    "PI_DIR_NAME",
    "PI_HOME_ENV_VAR",
    "pi_cache_root",
    "pi_home_dir",
    "resolve_pi_dir",
]
