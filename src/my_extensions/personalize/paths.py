"""Pure path resolution for the personalize subpackage.

Mirrors ``extensions/assistant/tools/personalize.ts``: a candidate list
per file kind, two lookup scopes (``cwd`` direct, ``project`` inside
``.pi/``), and a selector that walks candidates in order with
cwd-wins-over-project precedence. Lowercase wins over uppercase within
a scope — that's the reason candidates list ``persona.md`` BEFORE
``PERSONA.md``.

All I/O-free so the logic is unit-testable with a hand-built file set.

Scope (post-genesis-integration):

The personalize CLI is now responsible only for **persona** and
**info_hierarchy**. ``profile`` and ``life_story`` moved to the
genesis server (see ``genesis profile ...`` and the assistant
extension's system-prompt injection). This module only knows about
the two local-only targets — anything that still references the
old four-target vocabulary will fail with a clear error rather than
silently writing to the wrong place.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

FileKind = Literal["persona", "info_hierarchy"]
FileScope = Literal["cwd", "project"]

ALL_FILE_KINDS: tuple[FileKind, ...] = (
    "persona",
    "info_hierarchy",
)

# Candidate lists — order matters: lowercase wins over uppercase
# within the same scope because ``select_file`` returns the first
# match per scope.
PERSONA_CANDIDATES: tuple[str, ...] = ("persona.md", "PERSONA.md")
INFO_HIERARCHY_CANDIDATES: tuple[str, ...] = (
    "info_hierarchy.md",
    "INFO_HIERARCHY.md",
)


@dataclass(frozen=True)
class FileSource:
    """A selected (filename, scope) pair — where a file was found or
    where a new file would land."""

    filename: str
    scope: FileScope


@dataclass(frozen=True)
class ResolvedLocation:
    """A fully-resolved canonical file location on disk."""

    path: str  # Absolute path to the file.
    dir: str  # Absolute path to the file's containing directory.
    filename: str
    scope: FileScope


@dataclass(frozen=True)
class ResolveOpts:
    """Inputs to :func:`resolve_location`.

    ``homedir`` is intentionally accepted (matches the TS surface) so
    a future global-fallback mode can be added without changing the
    signature, but is unused in the cwd/project-only resolution.
    """

    cwd: str
    homedir: str
    filename: str | None = None


def candidates_for(kind: FileKind) -> tuple[str, ...]:
    """Return the ordered candidate list for a file kind.

    Mirrors ``candidatesFor`` in the TS source. Each list is a tuple
    (not a list) so it round-trips through :func:`dataclasses.astuple`
    if anyone wants that, and so callers can't accidentally mutate
    the canonical lists.
    """
    if kind == "persona":
        return PERSONA_CANDIDATES
    if kind == "info_hierarchy":
        return INFO_HIERARCHY_CANDIDATES
    raise ValueError(f"Unknown file kind: {kind!r}")


def select_file(
    cwd_files: "set[str]",
    project_files: "set[str]",
    candidates: tuple[str, ...] | list[str],
) -> FileSource | None:
    """Pick which file to use, given the files each scope contains.

    Precedence:

    1. For each candidate in order, check ``cwd_files``. First hit wins.
    2. If no hit in cwd, repeat for ``project_files``.
    3. If still no hit, return ``None``.

    The two sets are disjoint in normal use (because cwd is one
    directory and project is ``<cwd>/.pi/``), but the function makes
    no assumption about that and lets ``cwd`` win by design even if
    the same filename appears in both sets.
    """
    for filename in candidates:
        if filename in cwd_files:
            return FileSource(filename=filename, scope="cwd")
    for filename in candidates:
        if filename in project_files:
            return FileSource(filename=filename, scope="project")
    return None


def resolve_location(
    kind: FileKind,
    scope: FileScope,
    opts: ResolveOpts,
) -> ResolvedLocation:
    """Resolve the absolute path for ``kind`` at ``scope``.

    If ``opts.filename`` is given, it MUST be one of the candidates
    for the kind — raises :class:`ValueError` otherwise (the CLI
    converts that into a friendly error message). If no filename is
    given, defaults to the first candidate (lowercase).
    """
    cands = candidates_for(kind)
    filename = opts.filename if opts.filename is not None else cands[0]
    if filename not in cands:
        raise ValueError(
            f'Invalid filename "{filename}" for {kind}; '
            f"expected one of: {', '.join(cands)}"
        )
    base_dir = opts.cwd if scope == "cwd" else _join(opts.cwd, ".pi")
    return ResolvedLocation(
        path=_join(base_dir, filename),
        dir=base_dir,
        filename=filename,
        scope=scope,
    )


def source_path(cwd: str, source: FileSource) -> str:
    """Format the absolute path for a previously-selected source."""
    base_dir = cwd if source.scope == "cwd" else _join(cwd, ".pi")
    return _join(base_dir, source.filename)


def select_active_location(
    kind: FileKind,
    cwd_files: "set[str]",
    project_files: "set[str]",
    *,
    cwd: str,
    homedir: str,
) -> ResolvedLocation | None:
    """Resolve the active file for ``kind`` (or None if no candidate exists).

    Convenience wrapper that runs :func:`select_file` and then
    :func:`resolve_location`. Used by the ``read`` / ``list`` /
    ``edit`` commands when the caller doesn't pin a scope.
    """
    source = select_file(cwd_files, project_files, candidates_for(kind))
    if source is None:
        return None
    return resolve_location(
        kind,
        source.scope,
        ResolveOpts(cwd=cwd, homedir=homedir, filename=source.filename),
    )


# ---------------------------------------------------------------------------
# Tiny POSIX join helper (mirrors memory/location.join_paths).
# ---------------------------------------------------------------------------


def _join(*parts: str) -> str:
    cleaned: list[str] = []
    for p in parts:
        if not p:
            continue
        cleaned.append(p.rstrip("/"))
    if not cleaned:
        return ""
    out = cleaned[0]
    for p in cleaned[1:]:
        if p.startswith("/"):
            out = p
        elif out.endswith("/"):
            out = out + p
        else:
            out = out + "/" + p
    return out


__all__ = [
    "ALL_FILE_KINDS",
    "FileKind",
    "FileScope",
    "INFO_HIERARCHY_CANDIDATES",
    "PERSONA_CANDIDATES",
    "FileSource",
    "ResolvedLocation",
    "ResolveOpts",
    "candidates_for",
    "resolve_location",
    "select_active_location",
    "select_file",
    "source_path",
]
