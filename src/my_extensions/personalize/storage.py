"""File I/O for the personalize subpackage.

Read / write / edit over the four canonical files (persona, profile,
info_hierarchy, life_story). Pure path resolution lives in
:mod:`paths`; this module owns the actual filesystem actions and
returns structured result objects rather than raising for *expected*
failures (file missing, empty file, edit match-zero, edit match-many).

Errors are surfaced via ``ok=False`` result variants. Genuine
infrastructure errors (encoding failures, permission errors) bubble
up as exceptions because the caller can't usefully recover from
them — they're bugs, not user input mistakes.

Snapshotting (the side effect on versioned targets) is NOT done here.
That's the CLI's job: it calls into :mod:`versions` after a successful
write/edit. See ``docs/plans/subpackage-spec.md`` for the side-effect
contract.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .paths import (
    FileKind,
    FileScope,
    ResolveOpts,
    ResolvedLocation,
    candidates_for,
    resolve_location,
)


# ---------------------------------------------------------------------------
# Filesystem protocol
# ---------------------------------------------------------------------------


class FsOps(Protocol):
    """Filesystem surface storage operations depend on.

    The shape mirrors the TS ``FsOps`` interface in ``file-ops.ts``
    (exists / read / write / mkdir). Both the canonical-file storage
    here and the snapshot layer in :mod:`versions` use the same
    surface so a single in-memory fake covers both.
    """

    def exists(self, path: str) -> bool: ...
    def read(self, path: str) -> str: ...
    def write(self, path: str, content: str) -> None: ...
    def mkdir(self, path: str, recursive: bool) -> None: ...
    def list_dir(self, path: str) -> list[str]: ...
    def stat_size(self, path: str) -> int: ...


class DefaultFsOps:
    """Real-fs adapter wiring :mod:`pathlib` and :mod:`os`.

    Production code uses this; tests pass their own impl. ``mkdir``
    is a no-op if the directory already exists (``exist_ok=True``)
    to mirror the TS default.
    """

    def exists(self, path: str) -> bool:
        return os.path.exists(path)

    def read(self, path: str) -> str:
        return Path(path).read_text(encoding="utf-8")

    def write(self, path: str, content: str) -> None:
        Path(path).write_text(content, encoding="utf-8")

    def mkdir(self, path: str, recursive: bool) -> None:
        if recursive:
            os.makedirs(path, exist_ok=True)
        elif not os.path.exists(path):
            os.makedirs(path)

    def list_dir(self, path: str) -> list[str]:
        if not os.path.exists(path):
            return []
        return sorted(os.listdir(path))

    def stat_size(self, path: str) -> int:
        return os.path.getsize(path)


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReadResult:
    """Outcome of :func:`read_location`."""

    ok: bool
    content: str = ""
    location: ResolvedLocation | None = None
    error: str = ""


@dataclass(frozen=True)
class WriteResult:
    """Outcome of :func:`write_location`."""

    ok: bool
    location: ResolvedLocation | None = None
    bytes_written: int = 0
    error: str = ""


@dataclass(frozen=True)
class EditResult:
    """Outcome of :func:`edit_location`."""

    ok: bool
    location: ResolvedLocation | None = None
    replacements: int = 0
    bytes_written: int = 0
    error: str = ""


@dataclass(frozen=True)
class EditOpts:
    """Options for :func:`edit_location`."""

    global_replace: bool = False


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------


def read_location(
    kind: FileKind,
    scope: FileScope,
    opts: ResolveOpts,
    fs: FsOps | None = None,
) -> ReadResult:
    """Read the canonical file for ``kind`` at ``scope``.

    Returns the **trimmed** content (matches the TS implementation —
    leading/trailing whitespace is stripped because most downstream
    consumers are LLM prompts that don't care about the bytes
    around the content).

    Errors (returned as ``ok=False``):

    - File does not exist → ``FileMissingError`` equivalent message
    - File exists but is empty (after trim) → ``FileEmptyError``
      equivalent message
    - ``opts.filename`` was set but is not a candidate for the kind
      → ``InvalidFilenameError`` equivalent message
    """
    fs = fs or DefaultFsOps()
    try:
        location = resolve_location(kind, scope, opts)
    except ValueError as e:
        return ReadResult(ok=False, error=str(e))

    if not fs.exists(location.path):
        return ReadResult(
            ok=False,
            location=location,
            error=f"No {kind} file at {location.path} (file does not exist)",
        )
    try:
        raw = fs.read(location.path)
    except OSError as e:
        return ReadResult(
            ok=False,
            location=location,
            error=f"Failed to read {kind} file at {location.path}: {e}",
        )
    trimmed = raw.strip()
    if not trimmed:
        return ReadResult(
            ok=False,
            location=location,
            error=f"{kind} file at {location.path} is empty",
        )
    return ReadResult(ok=True, content=trimmed, location=location)


def write_location(
    kind: FileKind,
    scope: FileScope,
    content: str,
    opts: ResolveOpts,
    fs: FsOps | None = None,
) -> WriteResult:
    """Write ``content`` to the canonical file, creating parent dirs.

    ``content`` is written verbatim — no trimming, no trailing
    newline added. The caller decides what's in the file.

    Errors returned as ``ok=False``:
    - Invalid ``opts.filename`` for the kind
    - Filesystem failure (permission, encoding) → exception bubbles
    """
    fs = fs or DefaultFsOps()
    try:
        location = resolve_location(kind, scope, opts)
    except ValueError as e:
        return WriteResult(ok=False, error=str(e))

    try:
        fs.mkdir(location.dir, recursive=True)
        fs.write(location.path, content)
    except OSError as e:
        return WriteResult(
            ok=False,
            location=location,
            error=f"Failed to write {kind} file at {location.path}: {e}",
        )
    return WriteResult(
        ok=True,
        location=location,
        bytes_written=len(content.encode("utf-8")),
    )


def edit_location(
    kind: FileKind,
    scope: FileScope,
    old_text: str,
    new_text: str,
    edit_opts: EditOpts,
    opts: ResolveOpts,
    fs: FsOps | None = None,
) -> EditResult:
    """Edit the canonical file: replace ``old_text`` with ``new_text``.

    Match-count behaviour (mirrors the TS implementation):

    - ``old_text`` empty → error ("nothing to replace"). Caught BEFORE
      we touch the disk so a stale empty-arg can't wipe a file.
    - ``old_text`` occurs 0 times → error ("oldText not found").
    - ``old_text`` occurs >1 time and ``global_replace`` is False →
      error listing the count and suggesting ``--global-replace``.
    - Otherwise: first-occurrence replace (or all-occurrence replace).
    """
    fs = fs or DefaultFsOps()
    try:
        location = resolve_location(kind, scope, opts)
    except ValueError as e:
        return EditResult(ok=False, error=str(e))

    if old_text == "":
        return EditResult(
            ok=False,
            location=location,
            error="oldText is empty; nothing to replace",
        )

    try:
        current = fs.read(location.path)
    except FileNotFoundError:
        return EditResult(
            ok=False,
            location=location,
            error=f"No {kind} file at {location.path} (file does not exist)",
        )
    except OSError as e:
        return EditResult(
            ok=False,
            location=location,
            error=f"Failed to read {kind} file at {location.path}: {e}",
        )

    occurrences = current.count(old_text)
    if occurrences == 0:
        return EditResult(
            ok=False,
            location=location,
            error=f"oldText not found in {kind} file at {location.path}",
        )
    if occurrences > 1 and not edit_opts.global_replace:
        return EditResult(
            ok=False,
            location=location,
            error=(
                f"oldText matches {occurrences} places in {kind} file; "
                "pass --global-replace to replace all"
            ),
        )

    if edit_opts.global_replace:
        updated = current.replace(old_text, new_text)
    else:
        idx = current.find(old_text)
        updated = current[:idx] + new_text + current[idx + len(old_text):]

    try:
        fs.mkdir(location.dir, recursive=True)
        fs.write(location.path, updated)
    except OSError as e:
        return EditResult(
            ok=False,
            location=location,
            error=f"Failed to write {kind} file at {location.path}: {e}",
        )

    return EditResult(
        ok=True,
        location=location,
        replacements=occurrences,
        bytes_written=len(updated.encode("utf-8")),
    )


def collect_cwd_files(fs: FsOps, cwd: str) -> set[str]:
    """Return the set of files in ``cwd`` (top-level only).

    Used by :func:`select_active_location` callers that want to
    discover the active file for a kind without scanning the
    project-scope dir.
    """
    return set(fs.list_dir(cwd))


def collect_project_files(fs: FsOps, cwd: str) -> set[str]:
    """Return the set of files in ``<cwd>/.pi`` (top-level only).

    Returns an empty set if the project dir doesn't exist — the
    selector treats "no project dir" the same way as "empty project
    dir".
    """
    project_dir = f"{cwd.rstrip('/')}/.pi"
    if not fs.exists(project_dir):
        return set()
    return set(fs.list_dir(project_dir))


def list_targets(
    fs: FsOps,
    *,
    cwd: str,
    homedir: str,
) -> list[tuple[FileKind, ResolvedLocation | None, bool, int]]:
    """Enumerate every local target: active path + existence + size.

    Returns a list of ``(kind, location_or_none, exists, bytes)``
    tuples in canonical order (``persona, info_hierarchy``). The
    location is the active resolved location if one exists,
    otherwise ``None`` — so the caller can render a row even when
    no file is present.

    ``profile`` and ``life_story`` are intentionally NOT in this
    list — they live on the genesis server now and are managed via
    the ``genesis profile ...`` commands.

    The ``bytes`` field is 0 when the file doesn't exist (so the
    CLI can render ``0`` consistently without conditional logic).
    """
    cwd_files = collect_cwd_files(fs, cwd)
    project_files = collect_project_files(fs, cwd)

    from .paths import select_active_location  # local import to avoid cycle

    out: list[tuple[FileKind, ResolvedLocation | None, bool, int]] = []
    for kind in ("persona", "info_hierarchy"):
        location = select_active_location(
            kind, cwd_files, project_files, cwd=cwd, homedir=homedir
        )
        if location is None:
            out.append((kind, None, False, 0))
            continue
        if fs.exists(location.path):
            try:
                size = fs.stat_size(location.path)
            except OSError:
                size = 0
            out.append((kind, location, True, size))
        else:
            out.append((kind, location, False, 0))
    return out


__all__ = [
    "DefaultFsOps",
    "EditOpts",
    "EditResult",
    "FsOps",
    "ReadResult",
    "WriteResult",
    "collect_cwd_files",
    "collect_project_files",
    "edit_location",
    "list_targets",
    "read_location",
    "write_location",
]
