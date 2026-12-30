"""Typer CLI for the personalize subpackage.

Command surface (discoverable via ``personalize --help``):

    personalize read <target> [--scope cwd|project] [--filename FILE] [--json]
    personalize write <target> [--scope cwd|project] [--filename FILE]
                          [--content TEXT | --content-file PATH]
                          [--note TEXT | --note-file PATH] [--json]
    personalize edit <target> [--scope cwd|project] [--filename FILE]
                        [--old TEXT | --old-file PATH]
                        [--new TEXT | --new-file PATH]
                        [--global-replace/--no-global-replace]
                        [--note TEXT | --note-file PATH] [--json]
    personalize list [--json]
    personalize history <target> [--limit N] [--json]
    personalize restore <target> --version TS [--scope cwd|project]
                             [--filename FILE]
                             [--note TEXT | --note-file PATH] [--json]
    personalize version

Conventions:

- Two local targets only: ``persona`` and ``info_hierarchy``. The
  old ``profile`` / ``life_story`` targets moved to the genesis
  server (``genesis profile ...``) — the assistant extension
  injects them on every turn rather than reading local files.
- ``--scope`` defaults to "cwd". ``read`` (without --scope) picks
  the active file via the precedence rules in :mod:`paths`.
- The versioned target (``persona``) gets an automatic snapshot
  taken AFTER a successful write/edit, and BEFORE applying a
  restore. Snapshots dedup against the previous canonical content
  and the most-recent snapshot content. ``info_hierarchy`` is
  intentionally not versioned.
- Errors go to stderr with exit code 1. Tracebacks only for genuine
  bugs (i.e. never for "file missing", "empty file",
  "oldText not found", etc.).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

import typer

from .dates import to_human_ts_local
from .paths import (
    ALL_FILE_KINDS,
    FileKind,
    FileScope,
    ResolveOpts,
    ResolvedLocation,
    candidates_for,
    resolve_location,
    select_active_location,
)
from .storage import (
    DefaultFsOps,
    EditOpts,
    EditResult,
    FsOps,
    ReadResult,
    WriteResult,
    collect_cwd_files,
    collect_project_files,
    edit_location,
    list_targets,
    read_location,
    write_location,
)
from .versions import (
    SnapshotEntry,
    SnapshotResult,
    create_snapshot,
    is_versioned,
    list_snapshots,
    load_snapshot_content,
    sha256,
    versions_dir,
)
from my_extensions.utils.files import (
    resolve_required_text_input,
    resolve_text_input,
)

# Mirrors pyproject.toml — kept as a string literal here to avoid the
# circular import that ``from my_extensions import __version__`` would
# trigger (the umbrella __init__ imports every registered subpackage).
_VERSION = "0.1.0"


app = typer.Typer(
    help=(
        "Read/write/edit persona and info_hierarchy files in the workspace. "
        "Versioned target (persona) gets automatic snapshots. "
        "For profile and life_story, use `genesis profile ...` instead."
    ),
    no_args_is_help=True,
)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _err(msg: str) -> "typer.Exit":
    """Print ``msg`` to stderr and exit 1. Used for user-facing errors."""
    typer.echo(msg, err=True)
    raise typer.Exit(code=1)


def _read_input(
    flag_value: Optional[str],
    file_value: Optional[Path],
    *,
    flag_name: str,
    file_name: str,
) -> Optional[str]:
    """Resolve a text flag against its file counterpart.

    Thin wrapper over :func:`my_extensions.utils.files.resolve_text_input`
    that turns the shared failure into the personalize CLI's one-line
    error convention (message on stderr, exit 1). Returns ``None`` when
    neither side was given; required-ness is the caller's job.
    """
    return resolve_text_input(
        flag_value, file_value,
        flag_name=flag_name, file_name=file_name,
        on_error=_err,
    )


def _read_required(
    flag_value: Optional[str],
    file_value: Optional[Path],
    *,
    flag_name: str,
    file_name: str,
) -> str:
    """Resolve a text flag against its file counterpart; one is required.

    Thin wrapper over
    :func:`my_extensions.utils.files.resolve_required_text_input`
    that turns the shared failure into the personalize CLI's one-line
    error convention (message on stderr, exit 1).
    """
    return resolve_required_text_input(
        flag_value, file_value,
        flag_name=flag_name, file_name=file_name,
        on_error=_err,
    )


def _resolve_cwd(cwd: Optional[Path]) -> str:
    return str(cwd.resolve()) if cwd else str(Path.cwd())


def _resolve_home(homedir: Optional[Path]) -> str:
    if homedir is not None:
        return str(homedir)
    return str(Path.home())


def _resolve_target(value: str) -> FileKind:
    """Validate the ``<target>`` arg, returning a literal-typed string."""
    if value in ALL_FILE_KINDS:
        return value  # type: ignore[return-value]
    _err(
        f"Invalid target {value!r}. Valid targets: {', '.join(ALL_FILE_KINDS)}."
    )


def _resolve_scope(value: str, *, default: str = "cwd") -> str:
    if value in ("cwd", "project"):
        return value
    _err(f"Invalid --scope {value!r}. Use 'cwd' or 'project'.")


def _fs_default() -> FsOps:
    """Default fs adapter for the canonical files + snapshots.

    Same instance covers both — they share the same filesystem.
    """
    return DefaultFsOps()


def _read_existing_content_or_none(
    path: str, fs: FsOps
) -> str | None:
    """Read ``path`` from the fs adapter, returning None if missing."""
    if not fs.exists(path):
        return None
    try:
        return fs.read(path)
    except OSError:
        return None


def _print_or_json(data: object, *, json_flag: bool) -> None:
    if json_flag:
        typer.echo(json.dumps(data, indent=2, ensure_ascii=False))
        return
    if isinstance(data, str):
        typer.echo(data)


def _format_read_text(result: ReadResult) -> str:
    """Human-readable rendering of a read result."""
    assert result.ok
    assert result.location is not None
    loc = result.location
    return (
        f"# {loc.filename} ({loc.scope} scope)\n"
        f"path: {loc.path}\n\n"
        f"{result.content}"
    )


def _format_write_text(
    result: WriteResult,
    *,
    snapshot: SnapshotResult | None,
) -> str:
    """Human-readable rendering of a write result (with optional snapshot)."""
    assert result.ok
    assert result.location is not None
    loc = result.location
    lines = [
        f"Wrote {result.bytes_written} bytes to {loc.filename} ({loc.scope} scope)",
        f"path: {loc.path}",
    ]
    if snapshot is not None:
        if snapshot.ok:
            lines.append(
                f"snapshot: {snapshot.filename}  "
                f"(UTC storage name; local timestamp={to_human_ts_local(snapshot.ts)})"
            )
        elif snapshot.skipped_reason == "not-versioned":
            pass  # not an error, just not versioned
        elif snapshot.skipped_reason:
            lines.append(
                f"snapshot: skipped ({snapshot.skipped_reason})"
            )
    return "\n".join(lines)


def _format_edit_text(
    result: EditResult,
    *,
    snapshot: SnapshotResult | None,
) -> str:
    """Human-readable rendering of an edit result."""
    assert result.ok
    assert result.location is not None
    loc = result.location
    plural = "" if result.replacements == 1 else "s"
    lines = [
        f"Replaced {result.replacements} occurrence{plural} in "
        f"{loc.filename} ({loc.scope} scope); wrote "
        f"{result.bytes_written} bytes",
        f"path: {loc.path}",
    ]
    if snapshot is not None:
        if snapshot.ok:
            lines.append(
                f"snapshot: {snapshot.filename}  "
                f"(UTC storage name; local timestamp={to_human_ts_local(snapshot.ts)})"
            )
        elif snapshot.skipped_reason == "not-versioned":
            pass
        elif snapshot.skipped_reason:
            lines.append(
                f"snapshot: skipped ({snapshot.skipped_reason})"
            )
    return "\n".join(lines)


def _format_list_text(
    rows: list[tuple[FileKind, ResolvedLocation | None, bool, int]],
) -> str:
    """Human-readable rendering of the list command."""
    header = "Targets:"
    rendered = [header, ""]
    for kind, loc, exists, size in rows:
        if loc is None:
            rendered.append(f"  {kind:<16}  (none)")
        else:
            status = "exists" if exists else "missing"
            rendered.append(
                f"  {kind:<16}  [{status}]  "
                f"{size} bytes  {loc.scope}/{loc.filename}\n"
                f"  {'':<16}  {loc.path}"
            )
    rendered.append("")
    rendered.append(f"_Showing {len(rows)} of {len(rows)} total._")
    return "\n".join(rendered)


def _format_history_text(
    target: FileKind,
    entries: list[SnapshotEntry],
    *,
    limit: int | None,
    total: int,
) -> str:
    """Human-readable rendering of the history command."""
    if not entries:
        return f"No versions found for {target}."
    rows: list[str] = [f"Versions of {target} (newest first):", ""]
    for e in entries:
        ts_human = to_human_ts_local(e.ts)
        if e.meta is not None:
            sha_short = e.meta.this_sha[:12]
            note = f"  note={e.meta.note!r}" if e.meta.note else ""
            command = e.meta.command
        else:
            sha_short = "(missing meta)"
            note = ""
            command = "?"
        rows.append(
            f"  {ts_human}  size={e.size:>6}  "
            f"sha={sha_short}  cmd={command}{note}"
        )
    rows.append("")
    shown = len(entries)
    remaining = max(0, total - shown)
    has_more = remaining > 0
    limit_str = str(limit) if limit is not None else "all"
    rows.append(
        f"_Showing {shown} of {total} total "
        f"(limit={limit_str}, remaining={remaining}, has more="
        f"{'yes' if has_more else 'no'})._"
    )
    return "\n".join(rows)


def _format_restore_text(
    target: FileKind,
    applied: SnapshotEntry,
    pre_restore_snapshot: SnapshotResult | None,
) -> str:
    """Human-readable rendering of a restore result."""
    lines = [
        f"Restored {target} from version {to_human_ts_local(applied.ts)}",
        f"applied filename:  {applied.filename}  (UTC storage name)",
        f"applied size:      {applied.size} bytes",
    ]
    if pre_restore_snapshot is None:
        lines.append("pre-restore snapshot: (none — target not versioned)")
    elif pre_restore_snapshot.ok:
        lines.append(
            f"pre-restore snapshot: {pre_restore_snapshot.filename}  "
            f"(UTC storage name; local timestamp="
            f"{to_human_ts_local(pre_restore_snapshot.ts)})"
        )
    elif pre_restore_snapshot.skipped_reason:
        lines.append(
            f"pre-restore snapshot: skipped ({pre_restore_snapshot.skipped_reason})"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# personalize version
# ---------------------------------------------------------------------------


@app.command("version")
def version_cmd() -> None:
    """Print the personalize subpackage version and exit."""
    typer.echo(_VERSION)


# ---------------------------------------------------------------------------
# personalize read
# ---------------------------------------------------------------------------


@app.command("read")
def read_cmd(
    target: str = typer.Argument(
        ...,
        help="Which file to read (persona, profile, info_hierarchy, life_story).",
    ),
    scope: Optional[str] = typer.Option(
        None,
        "--scope",
        help="Pin a specific scope (cwd or project). "
             "Without this, picks the active file via cwd-wins-over-project precedence.",
    ),
    filename: Optional[str] = typer.Option(
        None,
        "--filename",
        help="Override the candidate filename for the target "
             "(e.g. 'PERSONA.md'). Must be a valid candidate for the target.",
    ),
    as_json: bool = typer.Option(
        False, "--json",
        help="Emit JSON instead of the default human-readable text.",
    ),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    homedir: Optional[Path] = typer.Option(None, "--homedir"),
) -> None:
    """Read the current content of a target file.

    With ``--scope`` and ``--filename`` the path is fully determined.
    Without them, the active file is picked by walking candidates in
    order with cwd-wins-over-project precedence (matches the rule
    documented in :mod:`paths.select_active_location`).

    Exits non-zero if the resolved file does not exist or is empty.
    """
    kind = _resolve_target(target)
    cwd_s = _resolve_cwd(cwd)
    home_s = _resolve_home(homedir)
    fs = _fs_default()

    if scope is None and filename is None:
        # No scope, no filename: select active file via cwd-then-project
        # precedence (matches select_active_location).
        cwd_files = collect_cwd_files(fs, cwd_s)
        project_files = collect_project_files(fs, cwd_s)
        active = select_active_location(
            kind, cwd_files, project_files, cwd=cwd_s, homedir=home_s
        )
        if active is None:
            cands = candidates_for(kind)
            _err(
                f"No {kind} file found. Create one at:\n"
                f"  {cwd_s}/{cands[0]}\n"
                f"  {cwd_s}/.pi/{cands[0]}"
            )
        result = read_location(
            kind, active.scope,
            ResolveOpts(cwd=cwd_s, homedir=home_s, filename=active.filename),
            fs,
        )
        if not result.ok:
            _err(result.error)
        if as_json:
            assert result.location is not None
            _print_or_json({
                "target": kind,
                "path": result.location.path,
                "scope": result.location.scope,
                "filename": result.location.filename,
                "content": result.content,
            }, json_flag=True)
            return
        _print_or_json(_format_read_text(result), json_flag=as_json)
        return

    # Pinned-scope branch.
    if scope is None:
        # filename was given without scope → default to cwd
        chosen_scope = "cwd"
    else:
        chosen_scope = _resolve_scope(scope)

    result = read_location(
        kind,
        chosen_scope,  # type: ignore[arg-type]
        ResolveOpts(cwd=cwd_s, homedir=home_s, filename=filename),
        fs,
    )
    if not result.ok:
        _err(result.error)
    if as_json:
        assert result.location is not None
        _print_or_json({
            "target": kind,
            "path": result.location.path,
            "scope": result.location.scope,
            "filename": result.location.filename,
            "content": result.content,
        }, json_flag=True)
    else:
        _print_or_json(_format_read_text(result), json_flag=as_json)


# ---------------------------------------------------------------------------
# personalize write
# ---------------------------------------------------------------------------


@app.command("write")
def write_cmd(
    target: str = typer.Argument(
        ...,
        help="Which file to write (persona, profile, info_hierarchy, life_story).",
    ),
    scope: str = typer.Option(
        "cwd", "--scope",
        help="Target scope for the write (cwd or project). Default: cwd.",
    ),
    filename: Optional[str] = typer.Option(
        None,
        "--filename",
        help="Override the candidate filename for the target.",
    ),
    content: Optional[str] = typer.Option(
        None, "--content",
        help="New file contents (verbatim). Conflicts with --content-file.",
    ),
    content_file: Optional[Path] = typer.Option(
        None, "--content-file",
        help="Path to a file whose contents are written verbatim ('-' = stdin). "
             "Conflicts with --content.",
    ),
    note: Optional[str] = typer.Option(
        None, "--note",
        help="Optional audit note recorded in the snapshot meta sidecar. "
             "Conflicts with --note-file.",
    ),
    note_file: Optional[Path] = typer.Option(
        None, "--note-file",
        help="Path to a file holding the audit note ('-' = stdin). "
             "Conflicts with --note.",
    ),
    as_json: bool = typer.Option(False, "--json"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    homedir: Optional[Path] = typer.Option(None, "--homedir"),
) -> None:
    """Write new content to a target file (creating parent dirs as needed).

    For versioned targets (``persona``) a snapshot is taken AFTER
    the write succeeds, unless the new content is byte-identical to
    either the previous file contents or the most recent snapshot
    (sha256 dedup).

    Exits non-zero if ``--content`` and ``--content-file`` are both
    set, or both omitted, or the explicit ``--filename`` is not a
    valid candidate for the target.
    """
    kind = _resolve_target(target)
    chosen_scope = _resolve_scope(scope)
    cwd_s = _resolve_cwd(cwd)
    home_s = _resolve_home(homedir)
    fs = _fs_default()

    note = _read_input(
        note, note_file,
        flag_name="--note", file_name="--note-file",
    )
    body = _read_required(
        content, content_file,
        flag_name="--content", file_name="--content-file",
    )

    opts = ResolveOpts(cwd=cwd_s, homedir=home_s, filename=filename)
    try:
        location = resolve_location(kind, chosen_scope, opts)
    except ValueError as e:
        _err(str(e))

    # Read previous content for snapshot prev_sha (None if file didn't exist).
    prev_content = _read_existing_content_or_none(location.path, fs)

    write_result = write_location(
        kind, chosen_scope, body, opts, fs,
    )  # type: ignore[arg-type]
    if not write_result.ok:
        _err(write_result.error)
    assert write_result.location is not None

    snapshot: SnapshotResult | None = None
    if is_versioned(kind):
        snapshot = create_snapshot(
            kind,
            chosen_scope,  # type: ignore[arg-type]
            filename=write_result.location.filename,
            canonical_path=write_result.location.path,
            new_content=body,  # type: ignore[arg-type]
            prev_content=prev_content,
            command="write",
            note=note,
            cwd=cwd_s,
            fs=fs,
        )

    if as_json:
        _print_or_json({
            "ok": True,
            "target": kind,
            "path": write_result.location.path,
            "scope": write_result.location.scope,
            "filename": write_result.location.filename,
            "bytes_written": write_result.bytes_written,
            "snapshot": (
                {
                    "ts": snapshot.ts,
                    "ts_human": to_human_ts_local(snapshot.ts),
                    "filename": snapshot.filename,
                }
                if snapshot is not None and snapshot.ok
                else None
            ),
        }, json_flag=True)
        return
    _print_or_json(
        _format_write_text(write_result, snapshot=snapshot),
        json_flag=as_json,
    )


# ---------------------------------------------------------------------------
# personalize edit
# ---------------------------------------------------------------------------


@app.command("edit")
def edit_cmd(
    target: str = typer.Argument(
        ...,
        help="Which file to edit (persona, profile, info_hierarchy, life_story).",
    ),
    old: Optional[str] = typer.Option(
        None, "--old",
        help="Text to find. Must be non-empty. Use --global-replace if it occurs multiple times. "
             "Conflicts with --old-file.",
    ),
    old_file: Optional[Path] = typer.Option(
        None, "--old-file",
        help="Path to a file holding the text to find ('-' = stdin). "
             "Conflicts with --old.",
    ),
    new: Optional[str] = typer.Option(
        None, "--new",
        help="Replacement text. May be empty (deletion). Conflicts with --new-file.",
    ),
    new_file: Optional[Path] = typer.Option(
        None, "--new-file",
        help="Path to a file holding the replacement text ('-' = stdin). "
             "Conflicts with --new.",
    ),
    scope: str = typer.Option(
        "cwd", "--scope",
        help="Target scope for the edit (cwd or project). Default: cwd.",
    ),
    filename: Optional[str] = typer.Option(
        None, "--filename",
        help="Override the candidate filename for the target.",
    ),
    global_replace: bool = typer.Option(
        False, "--global-replace/--no-global-replace",
        help="Replace every occurrence of --old (default: first only).",
    ),
    note: Optional[str] = typer.Option(
        None, "--note",
        help="Optional audit note recorded in the snapshot meta sidecar. "
             "Conflicts with --note-file.",
    ),
    note_file: Optional[Path] = typer.Option(
        None, "--note-file",
        help="Path to a file holding the audit note ('-' = stdin). "
             "Conflicts with --note.",
    ),
    as_json: bool = typer.Option(False, "--json"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    homedir: Optional[Path] = typer.Option(None, "--homedir"),
) -> None:
    """Replace ``--old`` with ``--new`` in a target file.

    Match-count errors are surfaced as user-friendly messages:
    "oldText not found" when it occurs 0 times; "oldText matches N
    places; pass --global-replace to replace all" when it occurs
    multiple times without ``--global-replace``.
    """
    kind = _resolve_target(target)
    chosen_scope = _resolve_scope(scope)
    cwd_s = _resolve_cwd(cwd)
    home_s = _resolve_home(homedir)
    fs = _fs_default()
    opts = ResolveOpts(cwd=cwd_s, homedir=home_s, filename=filename)

    note = _read_input(
        note, note_file,
        flag_name="--note", file_name="--note-file",
    )
    old_text = _read_required(
        old, old_file, flag_name="--old", file_name="--old-file",
    )
    new_text = _read_required(
        new, new_file, flag_name="--new", file_name="--new-file",
    )
    if old_text == "":
        _err("--old is empty; nothing to replace")

    try:
        location = resolve_location(kind, chosen_scope, opts)
    except ValueError as e:
        _err(str(e))
    prev_content = _read_existing_content_or_none(location.path, fs)

    edit_result = edit_location(
        kind,
        chosen_scope,  # type: ignore[arg-type]
        old_text, new_text,
        EditOpts(global_replace=global_replace),
        opts,
        fs,
    )
    if not edit_result.ok:
        _err(edit_result.error)
    assert edit_result.location is not None

    # Compute the new content for snapshot prev/this. The edit
    # operation changed bytes between prev_content and the updated
    # file; we can reconstruct the new content by re-reading.
    try:
        new_content = fs.read(edit_result.location.path)
    except OSError:
        new_content = None

    snapshot: SnapshotResult | None = None
    if is_versioned(kind) and new_content is not None:
        snapshot = create_snapshot(
            kind,
            chosen_scope,  # type: ignore[arg-type]
            filename=edit_result.location.filename,
            canonical_path=edit_result.location.path,
            new_content=new_content,
            prev_content=prev_content,
            command="edit",
            note=note,
            cwd=cwd_s,
            fs=fs,
        )

    if as_json:
        _print_or_json({
            "ok": True,
            "target": kind,
            "path": edit_result.location.path,
            "scope": edit_result.location.scope,
            "filename": edit_result.location.filename,
            "replacements": edit_result.replacements,
            "bytes_written": edit_result.bytes_written,
            "snapshot": (
                {
                    "ts": snapshot.ts,
                    "ts_human": to_human_ts_local(snapshot.ts),
                    "filename": snapshot.filename,
                }
                if snapshot is not None and snapshot.ok
                else None
            ),
        }, json_flag=True)
        return
    _print_or_json(
        _format_edit_text(edit_result, snapshot=snapshot),
        json_flag=as_json,
    )


# ---------------------------------------------------------------------------
# personalize list
# ---------------------------------------------------------------------------


@app.command("list")
def list_cmd(
    as_json: bool = typer.Option(False, "--json"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    homedir: Optional[Path] = typer.Option(None, "--homedir"),
) -> None:
    """List local targets (persona, info_hierarchy) with their active path + existence + size.

    "Active path" follows the cwd-wins-over-project precedence rule;
    a target with no file in either scope renders as "(none)".
    """
    cwd_s = _resolve_cwd(cwd)
    home_s = _resolve_home(homedir)
    fs = _fs_default()
    rows = list_targets(fs, cwd=cwd_s, homedir=home_s)

    if as_json:
        rendered = []
        for kind, loc, exists, size in rows:
            rendered.append({
                "target": kind,
                "active_path": loc.path if loc is not None else None,
                "scope": loc.scope if loc is not None else None,
                "filename": loc.filename if loc is not None else None,
                "exists": exists,
                "bytes": size,
                "versioned": is_versioned(kind),
            })
        _print_or_json({"rows": rendered, "count": len(rendered)},
                       json_flag=True)
        return
    _print_or_json(_format_list_text(rows), json_flag=as_json)


# ---------------------------------------------------------------------------
# personalize history
# ---------------------------------------------------------------------------


@app.command("history")
def history_cmd(
    target: str = typer.Argument(
        ...,
        help="Which target's snapshots to list (persona, profile, life_story).",
    ),
    limit: Optional[int] = typer.Option(
        None, "--limit",
        help="At most N snapshots (newest first). Default: no cap.",
    ),
    as_json: bool = typer.Option(False, "--json"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    homedir: Optional[Path] = typer.Option(None, "--homedir"),
) -> None:
    """List snapshots for a target (newest first).

    Note: ``info_hierarchy`` is not versioned and has no snapshots.
    """
    kind = _resolve_target(target)
    if not is_versioned(kind):
        _err(
            f"Target {kind!r} is not versioned; "
            "no snapshots exist. Versioned targets: persona."
        )
    cwd_s = _resolve_cwd(cwd)
    fs = _fs_default()

    # Get the full unfiltered list first so the total in the footer
    # is correct, then trim to limit for display.
    all_entries = list_snapshots(kind, cwd_s, fs)
    total = len(all_entries)
    if limit is not None and limit > 0:
        shown = all_entries[:limit]
    else:
        shown = all_entries

    if as_json:
        rendered = []
        for e in shown:
            rendered.append({
                "ts": e.ts,
                "ts_human": to_human_ts_local(e.ts),
                "filename": e.filename,
                "size": e.size,
                "sha": (
                    e.meta.this_sha[:12] if e.meta is not None else None
                ),
                "command": e.meta.command if e.meta is not None else None,
                "note": e.meta.note if e.meta is not None else None,
            })
        remaining = max(0, total - len(shown))
        _print_or_json({
            "rows": rendered,
            "count": len(shown),
            "total": total,
            "limit": limit,
            "remaining": remaining,
            "has_more": remaining > 0,
            "target": kind,
        }, json_flag=True)
        return
    _print_or_json(
        _format_history_text(kind, shown, limit=limit, total=total),
        json_flag=as_json,
    )


# ---------------------------------------------------------------------------
# personalize restore
# ---------------------------------------------------------------------------


@app.command("restore")
def restore_cmd(
    target: str = typer.Argument(
        ...,
        help="Which target to restore (persona, profile, life_story).",
    ),
    version: str = typer.Option(
        ..., "--version",
        help=(
            "Snapshot timestamp to restore. Accepts the raw UTC form "
            "(YYYY-MM-DDTHHMMSSfffZ), a prefix of it, or the bare .md "
            "filename. ``ts_human`` output is display-only and is not a restore "
            "argument. Errors on ambiguous prefix."
        ),
    ),
    scope: str = typer.Option(
        "cwd", "--scope",
        help="Target scope for the restore (cwd or project). Default: cwd.",
    ),
    filename: Optional[str] = typer.Option(
        None, "--filename",
        help="Override the candidate filename for the target.",
    ),
    note: Optional[str] = typer.Option(
        None, "--note",
        help="Optional audit note recorded in the pre-restore snapshot. "
             "Conflicts with --note-file.",
    ),
    note_file: Optional[Path] = typer.Option(
        None, "--note-file",
        help="Path to a file holding the audit note ('-' = stdin). "
             "Conflicts with --note.",
    ),
    as_json: bool = typer.Option(False, "--json"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    homedir: Optional[Path] = typer.Option(None, "--homedir"),
) -> None:
    """Restore a target's canonical file from a snapshot.

    For versioned targets, this ALSO snapshots the current canonical
    file before applying the restore — so any restore is itself
    reversible via ``history`` / ``restore``.

    Exits non-zero when:

    - the target is not versioned (``info_hierarchy``);
    - no snapshot matches the supplied ``--version`` prefix;
    - the prefix matches more than one snapshot.
    """
    kind = _resolve_target(target)
    if not is_versioned(kind):
        _err(
            f"Target {kind!r} is not versioned; nothing to restore."
        )
    chosen_scope = _resolve_scope(scope)
    cwd_s = _resolve_cwd(cwd)
    home_s = _resolve_home(homedir)
    fs = _fs_default()
    opts = ResolveOpts(cwd=cwd_s, homedir=home_s, filename=filename)

    note = _read_input(
        note, note_file,
        flag_name="--note", file_name="--note-file",
    )
    try:
        applied, snapshot_content = load_snapshot_content(
            kind, cwd_s, version, fs,
        )
    except ValueError as e:
        _err(f"Error: {e}")

    try:
        location = resolve_location(kind, chosen_scope, opts)
    except ValueError as e:
        _err(str(e))
    prev_content = _read_existing_content_or_none(location.path, fs)

    # Snapshot the current canonical file BEFORE applying the restore.
    pre_restore_snapshot: SnapshotResult | None = None
    if is_versioned(kind) and prev_content is not None:
        pre_restore_snapshot = create_snapshot(
            kind,
            chosen_scope,  # type: ignore[arg-type]
            filename=location.filename,
            canonical_path=location.path,
            new_content=prev_content,
            prev_content=prev_content,
            command="restore-pre",
            note=(note + " (pre-restore snapshot)") if note else "pre-restore snapshot",
            cwd=cwd_s,
            fs=fs,
            force=True,  # always snapshot before restore, even if identical
        )

    # Apply the restore.
    fs.mkdir(location.dir, recursive=True)
    fs.write(location.path, snapshot_content)

    if as_json:
        _print_or_json({
            "ok": True,
            "target": kind,
            "path": location.path,
            "scope": chosen_scope,
            "filename": location.filename,
            "applied_version": {
                "ts": applied.ts,
                "ts_human": to_human_ts_local(applied.ts),
                "filename": applied.filename,
                "size": applied.size,
            },
            "pre_restore_snapshot": (
                {
                    "ts": pre_restore_snapshot.ts,
                    "ts_human": to_human_ts_local(pre_restore_snapshot.ts),
                    "filename": pre_restore_snapshot.filename,
                }
                if pre_restore_snapshot is not None
                and pre_restore_snapshot.ok
                else None
            ),
        }, json_flag=True)
        return
    _print_or_json(
        _format_restore_text(kind, applied, pre_restore_snapshot),
        json_flag=as_json,
    )


def main() -> None:
    """Console entrypoint so ``pyproject.toml`` can wire ``personalize`` here."""
    app()


if __name__ == "__main__":
    main()


__all__ = ["app", "main"]
