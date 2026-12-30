"""Filesystem helpers shared between subpackages.

Centralises:

- Atomic JSON write with mode 0o600 (for token stores and config files)
- Read JSON with structured error handling (returns None on missing or
  malformed files instead of raising, so callers can decide whether
  "missing token" is fatal or expected)
- Path utilities
"""
from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any, Optional


def write_json(
    path: Path,
    data: Any,
    *,
    atomic: bool = True,
    mode: int = 0o600,
    indent: int = 2,
) -> None:
    """Write ``data`` as JSON to ``path``.

    Args:
        path: destination path. Parent dirs are created.
        data: JSON-serialisable value.
        atomic: when True (default), write to a sibling tempfile first
            then ``os.replace`` into place so a crash mid-write can't
            corrupt the existing file.
        mode: file mode to set after writing (default 0o600, suitable
            for secrets). Ignored if the file already existed with the
            desired mode.
        indent: JSON indent level.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=indent, sort_keys=False) + "\n"

    if atomic:
        # tempfile in the same directory so the final replace is atomic.
        with tempfile.NamedTemporaryFile(
            mode="w", dir=str(path.parent), prefix=f".{path.name}.", delete=False,
        ) as fh:
            fh.write(payload)
            tmp_path = Path(fh.name)
        try:
            os.replace(tmp_path, path)
        except OSError:
            tmp_path.unlink(missing_ok=True)
            raise
    else:
        path.write_text(payload)

    try:
        path.chmod(mode)
    except OSError:
        # chmod can fail on some filesystems (e.g. FAT) or on Windows.
        # The file is still written; we just can't tighten permissions.
        pass


def read_json(
    path: Path,
    *,
    default: Any = None,
) -> Any:
    """Read JSON from ``path``, returning ``default`` on any failure.

    Failures treated as "file is absent" rather than errors:

    - file doesn't exist
    - file isn't readable
    - file isn't valid JSON
    - file is JSON but not a dict/list (caller's job to validate shape)

    These are recoverable: callers decide whether to surface the error
    or treat "no file" as the default state (e.g. fresh install).
    """
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError, ValueError):
        return default


def chmod_600(path: Path) -> None:
    """Tighten file mode to 0o600. Best-effort, tolerates fs quirks."""
    try:
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def file_mode(path: Path) -> Optional[int]:
    """Return the file's mode bits, or None if stat fails."""
    try:
        return path.stat().st_mode
    except OSError:
        return None
