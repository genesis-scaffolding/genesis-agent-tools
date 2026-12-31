"""Typer sub-app for ``genesis profile ...``.

Command surface:

    genesis profile list [--json]
    genesis profile read <profile|life_story> [--json]
    genesis profile write <target> --content TEXT | --content-file PATH
                                  [--note TEXT | --note-file PATH] [--json]
    genesis profile edit <target> --old TEXT --new TEXT
                                [--global-replace]
                                [--note TEXT | --note-file PATH] [--json]
    genesis profile history <target> [--limit N] [--json]
    genesis profile restore <target> --version TS
                                 [--note TEXT | --note-file PATH] [--json]

All subcommands share ``--cwd`` and ``--host`` so the user can route
the call to a non-default workspace / server without leaving the
command line. Auth is read from the resolved tokens file (``<cwd>/.pi/
genesis-tokens.json`` when ``--cwd`` is given, otherwise the nearest
ancestor's tokens file, or the pi home's);
``read`` / ``list`` will exit non-zero if no tokens are present.

Output conventions (matches the rest of the genesis CLI):

- ``--json`` emits machine-readable JSON for ``list`` / ``read`` /
  ``write`` / ``edit`` / ``history`` / ``restore``.
- Without ``--json``, the output is human-readable text suitable for
  interactive use.
- ``read`` is served from the local context cache next to the
  resolved token file (``.pi/genesis-cache/`` in a workspace, or the
  pi home's when no workspace holds a token file) while it is fresh (``--fresh`` forces a
  re-fetch); every mutating command drops the entry it changed. ``list``
  is never cached: the assistant extension uses it as its reachability
  probe, so it must stay a real network call.

Errors exit non-zero with a single-line message on stderr; tracebacks
only surface for genuine bugs (i.e. never for "not authenticated",
"no content yet", "oldText not found", etc.).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import typer

from .._cli_helpers import (
    _cached_read,
    _err,
    _invalidate_cache,
    _read_input,
    _read_required,
    _resolve_client,
)
from ..api.client import GenesisAPIError, GenesisClient
from ..dates import format_for_display
from ..models import (
    ProfileContentOut,
    ProfileEditIn,
    ProfileRestoreIn,
    ProfileWriteIn,
)


# ---------------------------------------------------------------------------
# Sub-app
# ---------------------------------------------------------------------------


app = typer.Typer(
    help=(
        "Read / write / edit / restore the user's profile and life_story on "
        "the genesis server. Snapshots are taken automatically by the server "
        "on every write/edit; use `history` + `restore` to roll back."
    ),
    no_args_is_help=True,
)


PROFILE_TARGETS: tuple[str, ...] = ("profile", "life_story")


#: ``--fresh`` help text for the cached ``read`` command.
FRESH_HELP: str = (
    "Bypass the local context cache and re-fetch from the server. "
    "The cache is updated when the fetch succeeds; a failed fetch fails "
    "the command (stale content is never served in its place)."
)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _resolve_target(value: str) -> str:
    """Validate the ``<target>`` arg against the server's literal set."""
    if value in PROFILE_TARGETS:
        return value
    _err(
        f"Invalid target {value!r}. Valid targets: "
        f"{', '.join(PROFILE_TARGETS)}."
    )


def _print_or_json(data: object, *, json_flag: bool) -> None:
    if json_flag:
        typer.echo(json.dumps(data, indent=2, ensure_ascii=False))
        return
    if isinstance(data, str):
        typer.echo(data)


def _format_list_text(out) -> str:
    """Human-readable rendering of a list_profiles response."""
    lines = ["Profile targets on genesis:", ""]
    for row in out.rows:
        status = "exists" if row.exists else "missing"
        lines.append(
            f"  {row.target:<12}  [{status}]  {row.bytes} bytes"
        )
        lines.append(f"  {'':<12}  server-path: {row.path}")
    lines.append("")
    lines.append(f"profile root: {out.profile_root}")
    return "\n".join(lines)


def _format_write_text(out, *, note: Optional[str]) -> str:
    """Human-readable rendering of a write/edit response."""
    plural = "" if out.replacements == 1 else "s"
    lines = [
        f"Wrote {out.bytes_written} bytes to {out.target} on genesis"
        + (f" (replaced {out.replacements} occurrence{plural})"
           if out.replacements else ""),
        f"server-path: {out.path}",
    ]
    if out.snapshot:
        lines.append(f"snapshot: {out.snapshot}")
    if note:
        lines.append(f"note: {note}")
    return "\n".join(lines)


def _format_history_text(out, *, limit: Optional[int]) -> str:
    """Human-readable rendering of a profile_history response."""
    if not out.rows:
        return f"No versions found for {out.target}."
    lines = [f"Versions of {out.target} on genesis (newest first):", ""]
    for r in out.rows:
        try:
            ts_human = format_for_display(
                datetime.strptime(r.ts, "%Y-%m-%dT%H%M%S%fZ").replace(
                    tzinfo=timezone.utc
                )
            )
        except ValueError:
            ts_human = r.ts
        note = f"  note={r.note!r}" if r.note else ""
        lines.append(
            f"  {ts_human}  size={r.size:>6}  "
            f"sha={r.sha[:12]}  cmd={r.command}{note}"
        )
    shown = len(out.rows)
    remaining = max(0, out.total - shown)
    lines.append("")
    lines.append(
        f"_Showing {shown} of {out.total} total "
        f"(limit={limit if limit is not None else 'all'}, "
        f"remaining={remaining}, has more={'yes' if remaining else 'no'})._"
    )
    return "\n".join(lines)


def _format_restore_text(out) -> str:
    """Human-readable rendering of a restore response."""
    lines = [
        f"Restored {out.target} from snapshot {out.applied_filename}",
        f"applied size: {out.applied_size} bytes",
    ]
    if out.pre_restore_snapshot:
        lines.append(
            f"pre-restore snapshot: {out.pre_restore_snapshot}"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# genesis profile list
# ---------------------------------------------------------------------------


@app.command("list")
def list_cmd(
    as_json: bool = typer.Option(False, "--json"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    host: Optional[str] = typer.Option(None, "--host"),
) -> None:
    """List both profile targets with existence + size metadata."""
    client = _resolve_client(cwd, host)
    try:
        out = client.list_profiles()
    except GenesisAPIError as e:
        _err(str(e))

    if as_json:
        _print_or_json(
            {
                "rows": [r.model_dump(mode="json") for r in out.rows],
                "profile_root": out.profile_root,
            },
            json_flag=True,
        )
        return
    _print_or_json(_format_list_text(out), json_flag=as_json)


# ---------------------------------------------------------------------------
# genesis profile read
# ---------------------------------------------------------------------------


@app.command("read")
def read_cmd(
    target: str = typer.Argument(
        ...,
        help="Which target to read (profile | life_story).",
    ),
    as_json: bool = typer.Option(False, "--json"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    host: Optional[str] = typer.Option(None, "--host"),
    fresh: bool = typer.Option(False, "--fresh", help=FRESH_HELP),
) -> None:
    """Read the canonical content of a target (served from the local cache).

    Exits non-zero (with a friendly message) when the server has no
    file yet for ``target`` — distinct from "exists but is empty".
    """
    chosen = _resolve_target(target)
    client = _resolve_client(cwd, host)

    def fetch() -> Optional[str]:
        try:
            out = client.read_profile(chosen)
        except GenesisAPIError as e:
            _err(str(e))
        if out is None:
            return None
        # The whole response body is cached, not just the text, so a warm
        # read renders exactly like a cold one (same `path`).
        return out.model_dump_json()

    out = _cached_read(
        cwd, host, chosen, fetch, model=ProfileContentOut, fresh=fresh
    )
    if out is None:
        _err(
            f"No {chosen} on genesis yet. "
            f"Create it with `genesis profile write {chosen} --content ...`."
        )

    if as_json:
        _print_or_json(
            {
                "target": out.target,
                "path": out.path,
                "content": out.content,
            },
            json_flag=True,
        )
        return
    # Raw body only: byte-for-byte the stored content, no header.
    # nl=False so a trailing newline already in the content is the only
    # one (a second would not round-trip through ``edit --old-file``).
    typer.echo(out.content, nl=False)


# ---------------------------------------------------------------------------
# genesis profile write
# ---------------------------------------------------------------------------


@app.command("write")
def write_cmd(
    target: str = typer.Argument(
        ...,
        help="Which target to write (profile | life_story).",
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
        help="Optional audit note recorded alongside the snapshot. "
             "Conflicts with --note-file.",
    ),
    note_file: Optional[Path] = typer.Option(
        None, "--note-file",
        help="Path to a file holding the audit note ('-' = stdin). "
             "Conflicts with --note.",
    ),
    as_json: bool = typer.Option(False, "--json"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    host: Optional[str] = typer.Option(None, "--host"),
) -> None:
    """Overwrite the canonical file on genesis (creates if absent)."""
    chosen = _resolve_target(target)
    note = _read_input(
        note, note_file,
        flag_name="--note", file_name="--note-file",
    )
    body = _read_required(
        content, content_file,
        flag_name="--content", file_name="--content-file",
    )

    client = _resolve_client(cwd, host)
    try:
        out = client.write_profile(
            chosen,
            ProfileWriteIn(content=body, note=note),
        )
    except GenesisAPIError as e:
        _err(str(e))
    _invalidate_cache(cwd, chosen)

    if as_json:
        _print_or_json(out.model_dump(mode="json"), json_flag=True)
        return
    _print_or_json(_format_write_text(out, note=note), json_flag=as_json)


# ---------------------------------------------------------------------------
# genesis profile edit
# ---------------------------------------------------------------------------


@app.command("edit")
def edit_cmd(
    target: str = typer.Argument(
        ...,
        help="Which target to edit (profile | life_story).",
    ),
    old: Optional[str] = typer.Option(
        None, "--old",
        help="Text to find. Must be non-empty. Use --global-replace "
             "if it occurs multiple times. Conflicts with --old-file.",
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
    global_replace: bool = typer.Option(
        False, "--global-replace/--no-global-replace",
        help="Replace every occurrence of --old (default: first only).",
    ),
    note: Optional[str] = typer.Option(
        None, "--note",
        help="Optional audit note recorded alongside the snapshot. "
             "Conflicts with --note-file.",
    ),
    note_file: Optional[Path] = typer.Option(
        None, "--note-file",
        help="Path to a file holding the audit note ('-' = stdin). "
             "Conflicts with --note.",
    ),
    as_json: bool = typer.Option(False, "--json"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    host: Optional[str] = typer.Option(None, "--host"),
) -> None:
    """Replace --old with --new in the canonical file.

    Match-count errors (zero matches, multiple matches without
    --global-replace) come back as 400s from the server and are
    surfaced as friendly stderr messages.
    """
    chosen = _resolve_target(target)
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

    client = _resolve_client(cwd, host)
    try:
        out = client.edit_profile(
            chosen,
            ProfileEditIn(
                old_text=old_text,
                new_text=new_text,
                global_replace=global_replace,
                # The note is only sent when the user supplied one: a
                # null in the body would clear the audit annotation.
                **({"note": note} if note is not None else {}),
            ),
        )
    except GenesisAPIError as e:
        _err(str(e))
    _invalidate_cache(cwd, chosen)

    if as_json:
        _print_or_json(out.model_dump(mode="json"), json_flag=True)
        return
    _print_or_json(_format_write_text(out, note=note), json_flag=as_json)


# ---------------------------------------------------------------------------
# genesis profile history
# ---------------------------------------------------------------------------


@app.command("history")
def history_cmd(
    target: str = typer.Argument(
        ...,
        help="Which target's snapshots to list (profile | life_story).",
    ),
    limit: Optional[int] = typer.Option(
        None, "--limit",
        help="At most N snapshots (newest first). Default: no cap.",
    ),
    as_json: bool = typer.Option(False, "--json"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    host: Optional[str] = typer.Option(None, "--host"),
) -> None:
    """List snapshots for --target (newest first)."""
    chosen = _resolve_target(target)
    client = _resolve_client(cwd, host)
    try:
        out = client.profile_history(chosen, limit=limit)
    except GenesisAPIError as e:
        _err(str(e))

    if as_json:
        _print_or_json(out.model_dump(mode="json"), json_flag=True)
        return
    _print_or_json(_format_history_text(out, limit=limit), json_flag=as_json)


# ---------------------------------------------------------------------------
# genesis profile restore
# ---------------------------------------------------------------------------


@app.command("restore")
def restore_cmd(
    target: str = typer.Argument(
        ...,
        help="Which target to restore (profile | life_story).",
    ),
    version: str = typer.Option(
        ..., "--version",
        help=(
            "Snapshot ts to restore. Accepts the raw UTC form "
            "(YYYY-MM-DDTHHMMSSfffZ), a prefix of it, or the bare "
            ".md filename. Errors on ambiguous prefix."
        ),
    ),
    note: Optional[str] = typer.Option(
        None, "--note",
        help="Optional audit note recorded on the pre-restore snapshot. "
             "Conflicts with --note-file.",
    ),
    note_file: Optional[Path] = typer.Option(
        None, "--note-file",
        help="Path to a file holding the audit note ('-' = stdin). "
             "Conflicts with --note.",
    ),
    as_json: bool = typer.Option(False, "--json"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    host: Optional[str] = typer.Option(None, "--host"),
) -> None:
    """Apply a previous snapshot to the canonical file.

    The server snapshots the current file BEFORE applying, so any
    restore is itself reversible via ``history`` + ``restore``.
    """
    chosen = _resolve_target(target)
    note = _read_input(
        note, note_file,
        flag_name="--note", file_name="--note-file",
    )
    client = _resolve_client(cwd, host)
    try:
        out = client.restore_profile(
            chosen,
            ProfileRestoreIn(version=version),
        )
    except GenesisAPIError as e:
        _err(str(e))
    _invalidate_cache(cwd, chosen)

    if as_json:
        _print_or_json(out.model_dump(mode="json"), json_flag=True)
        return
    _print_or_json(_format_restore_text(out), json_flag=as_json)


__all__ = ["app", "FRESH_HELP", "PROFILE_TARGETS"]
