"""Snapshot lifecycle for the versioned personalisation targets.

Versioned targets: ``persona`` (only).
NOT versioned: ``info_hierarchy``.

``profile`` and ``life_story`` are no longer managed by the
personalize CLI — they live on the genesis server, where the
server itself takes snapshots on every write/edit. The assistant
extension injects them from genesis on session_start.

Snapshot location: ``<cwd>/.pi/personalize-versions/<target>/``

Naming: each snapshot is a pair of files:

- ``<UTC-ISO>.md``        the file's bytes at that instant
- ``<UTC-ISO>.meta.json`` metadata (command, scope, sha pair, note, ...)

UTC-ISO filename format: ``YYYY-MM-DDTHHMMSSfffZ`` (no colons, no
period — keeps every snapshot lexically sortable). On the rare
millisecond collision, a ``-N`` counter (1-based) is appended before
the ``.md`` / ``.meta.json`` suffix.

Dedup rule (matches the task contract): skip the snapshot when

- the target is not in ``VERSIONED_TARGETS`` (handled by caller); OR
- the new content's sha256 matches the **previous canonical-file**
  sha256 (no-op write); OR
- the new content's sha256 matches the sha256 of the **most recent
  snapshot** content (same content twice in a row).

The sha pair is recorded in the meta sidecar (see spec). Restoring a
snapshot writes that snapshot's bytes to the canonical file path;
before doing so, it snapshots the current canonical file (when the
target is versioned) so restore is itself reversible.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Protocol

from .dates import now_iso_utc_millis, parse_iso_filename
from .paths import FileKind, FileScope
from .storage import DefaultFsOps, FsOps


# ---------------------------------------------------------------------------
# Versioned targets
# ---------------------------------------------------------------------------

VERSIONED_TARGETS: frozenset[str] = frozenset({"persona"})

VERSIONS_DIR_NAME = ".pi/personalize-versions"


def is_versioned(target: FileKind) -> bool:
    """True iff the target gets snapshot side effects on writes/edits."""
    return target in VERSIONED_TARGETS


def versions_dir(cwd: str, target: FileKind) -> str:
    """Return ``<cwd>/.pi/personalize-versions/<target>``.

    Absolute path or relative; the actual fs adapter decides how to
    interpret it. Tests tend to use absolute paths.
    """
    return f"{cwd.rstrip('/')}/{VERSIONS_DIR_NAME}/{target}"


# ---------------------------------------------------------------------------
# Filesystem protocol — re-uses storage.FsOps for test fakes.
# ---------------------------------------------------------------------------


class VersionsFs(FsOps, Protocol):
    """Same shape as :class:`my_extensions.personalize.storage.FsOps`."""


# ---------------------------------------------------------------------------
# Result + meta types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SnapshotResult:
    """Outcome of :func:`create_snapshot`."""

    ok: bool
    ts: str = ""  # Filename-form timestamp (YYYY-MM-DDTHHMMSSfffZ).
    filename: str = ""  # Bare filename with extension, e.g. "2025-...Z.md".
    meta_path: str = ""  # Full path to the meta.json sidecar.
    canonical_path: str = ""
    skipped_reason: str = ""  # "dedup-previous" | "dedup-last-snapshot" | "not-versioned" | ""


@dataclass(frozen=True)
class SnapshotMeta:
    """Decoded meta sidecar payload.

    Schema matches ``docs/plans/subpackage-spec.md``. ``prev_sha`` is
    None when the canonical file did not exist before this op.
    """

    ts: str
    command: str  # "write" | "edit" | "restore"
    scope: str  # "cwd" | "project"
    filename: str
    canonical_path: str
    prev_sha: str | None
    this_sha: str
    note: Optional[str] = None

    def to_json(self) -> str:
        """Serialise to a stable JSON string for the sidecar.

        Keys sorted, indent=2 for diffability. ``ensure_ascii=False``
        so non-ASCII notes round-trip cleanly when written by humans
        later.
        """
        return json.dumps(
            {
                "ts": self.ts,
                "command": self.command,
                "scope": self.scope,
                "filename": self.filename,
                "canonical_path": self.canonical_path,
                "prev_sha": self.prev_sha,
                "this_sha": self.this_sha,
                "note": self.note,
            },
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
        )

    @classmethod
    def from_json(cls, raw: str) -> "SnapshotMeta":
        """Decode a meta sidecar JSON document.

        Raises :class:`ValueError` on missing fields; the CLI treats
        any decode failure as "skip this snapshot" but still lists
        the underlying .md file.
        """
        data = json.loads(raw)
        return cls(
            ts=data["ts"],
            command=data["command"],
            scope=data["scope"],
            filename=data["filename"],
            canonical_path=data["canonical_path"],
            prev_sha=data.get("prev_sha"),
            this_sha=data["this_sha"],
            note=data.get("note"),
        )


@dataclass(frozen=True)
class SnapshotEntry:
    """One row in the listing returned by :func:`list_snapshots`."""

    ts: str  # Filename-form timestamp.
    filename: str  # Bare filename of the .md file.
    meta_filename: str  # Bare filename of the .meta.json sidecar.
    meta: SnapshotMeta | None  # Decoded sidecar; None if missing or corrupt.
    size: int  # Size of the .md file in bytes.


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def sha256(content: str) -> str:
    """sha256-hex digest of UTF-8 encoded ``content``."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _allocate_filename(
    ts: str,
    target_dir: str,
    fs: FsOps,
) -> str:
    """Pick a unique snapshot ts+counter, returning the bare filename.

    Starts with the bare timestamp. If ``<target_dir>/<ts>.md`` already
    exists, increments a ``-N`` suffix until a free slot is found.
    """
    if not fs.exists(f"{target_dir}/{ts}.md"):
        return f"{ts}.md"
    n = 1
    while True:
        candidate = f"{ts}-{n}.md"
        if not fs.exists(f"{target_dir}/{candidate}"):
            return candidate
        n += 1


# ---------------------------------------------------------------------------
# Snapshot creation
# ---------------------------------------------------------------------------


def _last_snapshot_content_sha(
    target: FileKind,
    cwd: str,
    fs: FsOps,
) -> str | None:
    """sha256 of the most recent snapshot's content (None if none)."""
    target_dir = versions_dir(cwd, target)
    if not fs.exists(target_dir):
        return None
    entries: list[str] = []
    for name in fs.list_dir(target_dir):
        if name.endswith(".md") and not name.endswith(".meta.json"):
            entries.append(name)
    if not entries:
        return None
    entries.sort(reverse=True)  # Newest first (lex-sortable filenames).
    newest = entries[0]
    try:
        content = fs.read(f"{target_dir}/{newest}")
    except OSError:
        return None
    return sha256(content)


def create_snapshot(
    target: FileKind,
    scope: FileScope,
    *,
    filename: str,
    canonical_path: str,
    new_content: str,
    prev_content: str | None,
    command: str,
    note: str | None,
    cwd: str,
    fs: FsOps | None = None,
    now: datetime | None = None,
    force: bool = False,
) -> SnapshotResult:
    """Snapshot ``new_content`` after a successful write/edit/restore.

    Returns :class:`SnapshotResult` with ``ok=False`` when the
    snapshot was skipped (dedup or not-versioned), and ``ok=True``
    when a new snapshot file + meta were written.

    Parameters:
      ``prev_content`` — content of the canonical file BEFORE the
        operation (None if the file did not exist). Used to compute
        ``prev_sha``. Pass ``""`` to mean "file existed but was
        empty"; pass ``None`` to mean "no file".

    Dedup: skip the snapshot when

    1. the new sha matches ``prev_content``'s sha (no-op edit), OR
    2. the new sha matches the most-recent snapshot's sha (same
       content twice in a row).
    """
    fs = fs or DefaultFsOps()
    if not is_versioned(target):
        return SnapshotResult(
            ok=False,
            skipped_reason="not-versioned",
            canonical_path=canonical_path,
        )

    this_sha = sha256(new_content)
    if prev_content is not None:
        prev_sha: str | None = sha256(prev_content)
        if not force and prev_sha == this_sha:
            return SnapshotResult(
                ok=False,
                skipped_reason="dedup-previous",
                canonical_path=canonical_path,
            )
    else:
        prev_sha = None

    last = _last_snapshot_content_sha(target, cwd, fs)
    if not force and last is not None and last == this_sha:
        return SnapshotResult(
            ok=False,
            skipped_reason="dedup-last-snapshot",
            canonical_path=canonical_path,
        )

    target_dir = versions_dir(cwd, target)
    fs.mkdir(target_dir, recursive=True)
    ts = now_iso_utc_millis(now)
    bare_filename = _allocate_filename(ts, target_dir, fs)
    full_path = f"{target_dir}/{bare_filename}"
    meta_path = full_path[: -len(".md")] + ".meta.json"

    fs.write(full_path, new_content)
    meta = SnapshotMeta(
        ts=ts,
        command=command,
        scope=scope,
        filename=filename,
        canonical_path=canonical_path,
        prev_sha=prev_sha,
        this_sha=this_sha,
        note=note,
    )
    fs.write(meta_path, meta.to_json())

    return SnapshotResult(
        ok=True,
        ts=ts,
        filename=bare_filename,
        meta_path=meta_path,
        canonical_path=canonical_path,
    )


# ---------------------------------------------------------------------------
# Snapshot listing
# ---------------------------------------------------------------------------


def list_snapshots(
    target: FileKind,
    cwd: str,
    fs: FsOps | None = None,
    limit: int | None = None,
) -> list[SnapshotEntry]:
    """Return every snapshot for ``target`` (newest first).

    Entries whose meta.json sidecar is missing or corrupt are still
    returned, with ``meta=None``, so the listing never silently hides
    a snapshot because of a sidecar mishap.
    """
    fs = fs or DefaultFsOps()
    target_dir = versions_dir(cwd, target)
    if not fs.exists(target_dir):
        return []
    md_files: list[str] = []
    for name in fs.list_dir(target_dir):
        if not name.endswith(".md"):
            continue
        if name.endswith(".meta.json"):
            continue
        md_files.append(name)
    # Sort by parsed instant (newest first). Lex sort would put a counter
    # suffix (``Z-1.md``) before the bare timestamp (``Z.md``) because
    # ``-`` (0x2D) lex-lt ``Z`` (0x5A); parse the ts directly so we
    # get a chronologically-correct order regardless of the counter
    # suffix the snapshot landed at.
    def _sort_key(name: str) -> tuple[datetime, int]:
        bare = name[: -len(".md")]
        counter = 0
        if "-" in bare:
            base, suffix = bare.rsplit("-", 1)
            if suffix.isdigit():
                bare = base
                counter = int(suffix)
        try:
            instant = parse_iso_filename(bare)
        except ValueError:
            # Unparseable files land at the bottom (oldest).
            instant = datetime.min.replace(tzinfo=timezone.utc)
        return (instant, counter)

    md_files.sort(key=_sort_key, reverse=True)
    if limit is not None and limit >= 0:
        md_files = md_files[:limit]

    out: list[SnapshotEntry] = []
    for filename in md_files:
        full_path = f"{target_dir}/{filename}"
        meta_filename = filename[: -len(".md")] + ".meta.json"
        meta_path = f"{target_dir}/{meta_filename}"
        meta: SnapshotMeta | None = None
        if fs.exists(meta_path):
            try:
                meta = SnapshotMeta.from_json(fs.read(meta_path))
            except (OSError, ValueError, KeyError, json.JSONDecodeError):
                meta = None
        try:
            size = fs.stat_size(full_path)
        except OSError:
            size = 0
        ts = filename[: -len(".md")]
        out.append(
            SnapshotEntry(
                ts=ts,
                filename=filename,
                meta_filename=meta_filename,
                meta=meta,
                size=size,
            )
        )
    return out


# ---------------------------------------------------------------------------
# Snapshot restoration
# ---------------------------------------------------------------------------


def _match_snapshot_prefix(
    entries: list[SnapshotEntry],
    prefix: str,
    target: FileKind,
) -> SnapshotEntry:
    """Find a unique snapshot whose ts starts with ``prefix``.

    Raises :class:`ValueError` (matching the spec's expected errors):

    - no match → ``VersionNotFoundError``-equivalent message
    - multiple matches → ``AmbiguousVersionError``-equivalent message
    """
    matches = [e for e in entries if e.ts.startswith(prefix)]
    if not matches:
        raise ValueError(f"No version of {target} matches prefix {prefix!r}")
    if len(matches) > 1:
        names = [e.filename for e in matches]
        raise ValueError(
            f"Version prefix {prefix!r} matches {len(matches)} "
            f"{target} snapshots: {', '.join(names)}"
        )
    return matches[0]


def load_snapshot_content(
    target: FileKind,
    cwd: str,
    ts_or_prefix: str,
    fs: FsOps | None = None,
) -> tuple[SnapshotEntry, str]:
    """Return ``(entry, content)`` for the snapshot matching ``ts_or_prefix``.

    Accepts the full filename ts (``YYYY-MM-DDTHHMMSSfffZ``), a prefix
    of it, the bare ``.md`` filename, OR the bare ``.meta.json``
    sidecar filename. The matching is by exact equality OR lexical
    prefix on the ts component.

    Errors are matched here; the :func:`ValueError` messages align with
    the spec's error names so the CLI can choose what to print.

    Returns a tuple ``(entry, content)``. ``entry`` is the canonical
    SnapshotEntry from the listing (so the caller can report size,
    sha, note); ``content`` is the raw bytes written by
    :func:`create_snapshot`.
    """
    fs = fs or DefaultFsOps()
    entries = list_snapshots(target, cwd, fs)
    if not entries:
        raise ValueError(f"No snapshots exist for {target!r}")

    # Normalise the input — strip ".md" / ".meta.json" if present.
    cleaned = ts_or_prefix
    for suffix in (".meta.json", ".md"):
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)]
            break

    # Try exact match first (fastest path).
    for e in entries:
        if e.ts == cleaned:
            return e, fs.read(f"{versions_dir(cwd, target)}/{e.filename}")

    # Fall back to prefix match — ambiguous or not found raises.
    selected = _match_snapshot_prefix(entries, cleaned, target)
    return selected, fs.read(f"{versions_dir(cwd, target)}/{selected.filename}")


# ---------------------------------------------------------------------------
# Convenience: build a default real-fs adapter that wraps the canonical one.
# ---------------------------------------------------------------------------


def default_versions_fs() -> FsOps:
    """Return the default :class:`FsOps` (same as storage.DefaultFsOps)."""
    return DefaultFsOps()


__all__ = [
    "VERSIONED_TARGETS",
    "VERSIONS_DIR_NAME",
    "SnapshotEntry",
    "SnapshotMeta",
    "SnapshotResult",
    "VersionsFs",
    "create_snapshot",
    "default_versions_fs",
    "is_versioned",
    "list_snapshots",
    "load_snapshot_content",
    "sha256",
    "versions_dir",
]
