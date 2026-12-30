"""Typer commands for the tags, the backlog designation and the activity log.

Command surface (registered on both the ``projects`` and the ``tasks``
sub-apps):

    genesis projects tags <uid> [--tag TAG ...] [--add-tag TAG ...]
                                [--remove-tag TAG ...] [--clear-tags]
    genesis projects backlog <uid> [--type KIND] [--backlog-state STATE ...]
                                 [--clear-backlog]
    genesis projects events <uid> [--kind KIND ...] [--limit N] [--offset N]
    genesis projects append-event <uid> (--text TEXT | --text-file PATH)
                                      [--kind progress|note]
    genesis tasks tags <uid> [--tag TAG ...] [--add-tag TAG ...]
                             [--remove-tag TAG ...] [--clear-tags] [--state STATE]
    genesis tasks events <uid> [--kind KIND ...] [--limit N] [--offset N]
    genesis tasks append-event <uid> (--text TEXT | --text-file PATH)
                                    [--kind progress|note]

These are the commands the pipeline skills use instead of the manual
conventions they used before ADR-048: the bracket suffix on a task
title, the ``## Event log`` section in a description, and the
``[backlog-<kind>]`` prefix on a project name. The structured data
lives in the API; this module is the agent-facing way to write and
read it.

The rules the module holds to:

- **The tags are a whole-list replace on the wire.** ``--tag`` sends
  the list as it is; ``--add-tag`` / ``--remove-tag`` read the entity
  first, merge, and send the whole list; ``--clear-tags`` sends an
  empty list. The modes are mutually exclusive.
- **The state flip writes the backlog-state tag.** ``--state planned``
  writes ``state:planned``, drops the other state tags, and keeps the
  free-form tags. A task carries at most one state tag.
- **The backlog designation is ``{type, states}``.** The states are the
  bare names (``planned``), the same vocabulary the task's state tag
  is built from. ``--clear-backlog`` clears the designation.
- **The event text is prose, so it gets the file form** (ADR-001):
  ``--text`` and ``--text-file`` are mutually exclusive, ``-`` is
  stdin, and the file is read verbatim.
- **Every tag and state is validated before any request goes out**
  (see :mod:`my_extensions.genesis.tags`), so an invalid input costs
  no round trip.

All subcommands share ``--cwd`` and ``--host``. Errors exit non-zero
with one line on stderr and never expose a traceback for an ordinary
API or input error.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer

from .._cli_helpers import (
    DEFAULT_PAGE_SIZE,
    _err,
    _print_or_json,
    _read_required,
    _resolve_client,
)
from ..api.client import GenesisAPIError, GenesisClient
from ..formatters import format_activity_event_line, pagination_footer
from ..models import (
    ActivityEventAppendKind,
    ActivityEventKind,
    BacklogSpec,
    ProjectUpdateIn,
    TaskUpdateIn,
)
from ..tags import (
    is_state_tag,
    state_tag,
    validate_states,
    validate_tags,
)


#: The kinds a caller may append to an activity log.
#:
#: The lifecycle kinds (``created``, ``status_changed``) are the
#: system's, so the append body carries only the two a caller writes.
APPEND_KINDS: tuple[str, ...] = tuple(k.value for k in ActivityEventAppendKind)

#: Every kind an activity log can hold. The read side filters on them.
EVENT_KINDS: tuple[str, ...] = tuple(k.value for k in ActivityEventKind)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _validate_tags_or_die(tags: list[str]) -> None:
    """Refuse a tag list the CLI is about to write.

    The validation happens before the client is resolved, so an invalid
    tag costs no request.
    """
    try:
        validate_tags(tags)
    except ValueError as e:
        _err(str(e))


def _validate_states_or_die(states: list[str]) -> None:
    """Refuse a backlog state list the CLI is about to write."""
    try:
        validate_states(states)
    except ValueError as e:
        _err(str(e))


def _resolve_event_kind(kind: str) -> str:
    """Check one ``--kind`` value of an activity read."""
    if kind not in EVENT_KINDS:
        valid = ", ".join(EVENT_KINDS)
        _err(f"Invalid activity kind {kind!r}. Valid: {valid}")
    return kind


def _resolve_append_kind(kind: str) -> str:
    """Check one ``--kind`` value of an activity append."""
    if kind not in APPEND_KINDS:
        valid = ", ".join(APPEND_KINDS)
        _err(f"Invalid activity kind {kind!r}. Valid: {valid}")
    return kind


def _merge_tags(
    existing: list[str],
    add: list[str],
    remove: list[str],
) -> list[str]:
    """Merge the add and remove lists into the entity's current tags.

    The order is stable: the tags that stay keep their place, a removed
    tag is dropped, and an added tag that is not already there goes to
    the end.
    """
    dropped = set(remove)
    merged = [tag for tag in existing if tag not in dropped]
    for tag in add:
        if tag not in merged:
            merged.append(tag)
    return merged


def _state_flipped_tags(existing: list[str], new_state_tag: str) -> list[str]:
    """The task's tags after the state flip.

    The previous state tag is dropped (a task carries at most one
    state tag) and the new one goes to the end. The free-form tags
    stay exactly as they are.
    """
    kept = [tag for tag in existing if not is_state_tag(tag)]
    return [*kept, new_state_tag]


def _read_task_tags(client: GenesisClient, uid: str) -> list[str]:
    """Read one task's current tags."""
    task = client.read_task(uid)
    if task is None:
        _err(f"Task {uid} not found.")
    return list(task.tags or [])


def _read_project(client: GenesisClient, uid: str):
    """Read one project, or fail."""
    project = client.read_project(uid)
    if project is None:
        _err(f"Project {uid} not found.")
    return project


def _print_tags(entity, label: str) -> None:
    """Print the tags of an updated entity."""
    tags = list(getattr(entity, "tags", None) or [])
    typer.echo(f"Updated {label} {entity.uid}.")
    typer.echo(f"  tags: {', '.join(tags) if tags else '(none)'}")


# ---------------------------------------------------------------------------
# tasks tags
# ---------------------------------------------------------------------------


def tasks_tags(
    uid: str = typer.Argument(...),
    tag: Optional[list[str]] = typer.Option(
        None, "--tag",
        help="Replace the whole tag list with these tags.",
    ),
    add_tag: Optional[list[str]] = typer.Option(
        None, "--add-tag",
        help="Add these tags, keeping the tags the task already carries.",
    ),
    remove_tag: Optional[list[str]] = typer.Option(
        None, "--remove-tag",
        help="Remove these tags, keeping the rest.",
    ),
    clear_tags: bool = typer.Option(
        False, "--clear-tags",
        help="Clear every tag.",
    ),
    state: Optional[str] = typer.Option(
        None, "--state",
        help="Set the backlog state. The bare state name (planned), not the "
             "tag (state:planned): the CLI writes the tag state:<state>, drops "
             "the other state tags and keeps the free-form tags.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Set or clear a task's tags, or flip its backlog state."""
    _tags_command(
        uid=uid,
        tag=list(tag or []),
        add_tag=list(add_tag or []),
        remove_tag=list(remove_tag or []),
        clear_tags=clear_tags,
        state=state,
        host=host,
        cwd=cwd,
        as_json=as_json,
        entity="task",
    )


# ---------------------------------------------------------------------------
# projects tags
# ---------------------------------------------------------------------------


def projects_tags(
    uid: str = typer.Argument(...),
    tag: Optional[list[str]] = typer.Option(
        None, "--tag",
        help="Replace the whole tag list with these tags.",
    ),
    add_tag: Optional[list[str]] = typer.Option(
        None, "--add-tag",
        help="Add these tags, keeping the tags the project already carries.",
    ),
    remove_tag: Optional[list[str]] = typer.Option(
        None, "--remove-tag",
        help="Remove these tags, keeping the rest.",
    ),
    clear_tags: bool = typer.Option(
        False, "--clear-tags",
        help="Clear every tag.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Set or clear a project's tags."""
    _tags_command(
        uid=uid,
        tag=list(tag or []),
        add_tag=list(add_tag or []),
        remove_tag=list(remove_tag or []),
        clear_tags=clear_tags,
        state=None,
        host=host,
        cwd=cwd,
        as_json=as_json,
        entity="project",
    )


def _tags_command(
    *,
    uid: str,
    tag: list[str],
    add_tag: list[str],
    remove_tag: list[str],
    clear_tags: bool,
    state: Optional[str],
    host: Optional[str],
    cwd: Optional[Path],
    as_json: bool,
    entity: str,
) -> None:
    """The shared body of the tag commands.

    The modes are mutually exclusive: a replace, a merge, a clear and a
    state flip each say something different about the same list, and a
    call that mixes two of them has no single meaning.
    """
    modes: list[str] = []
    if tag:
        modes.append("--tag")
    if add_tag or remove_tag:
        modes.append("--add-tag/--remove-tag")
    if clear_tags:
        modes.append("--clear-tags")
    if state is not None:
        modes.append("--state")
    if len(modes) > 1:
        _err(
            "Pass one of --tag, --add-tag/--remove-tag, --clear-tags or "
            "--state, not more than one."
        )
    if not modes:
        _err(
            "Pass one of --tag, --add-tag/--remove-tag, --clear-tags or "
            "--state."
        )

    # The validation runs before the client is resolved: an invalid
    # tag costs no request.
    _validate_tags_or_die([*tag, *add_tag, *remove_tag])
    new_state_tag: Optional[str] = None
    if state is not None:
        try:
            new_state_tag = state_tag(state)
        except ValueError as e:
            _err(str(e))
        _validate_tags_or_die([new_state_tag])

    client = _resolve_client(cwd, host)
    if entity == "task":
        existing = _read_task_tags(client, uid)
        if new_state_tag is not None:
            new_tags = _state_flipped_tags(existing, new_state_tag)
        elif tag:
            new_tags = list(tag)
        elif clear_tags:
            new_tags = []
        else:
            new_tags = _merge_tags(existing, add_tag, remove_tag)
        try:
            updated = client.update_task(uid, TaskUpdateIn(tags=new_tags))
        except GenesisAPIError as e:
            _err(str(e))
        if as_json:
            _print_or_json(updated.model_dump(mode="json"), True)
            return
        _print_tags(updated, "task")
        return

    project = _read_project(client, uid)
    existing = list(project.tags or [])
    if tag:
        new_tags = list(tag)
    elif clear_tags:
        new_tags = []
    else:
        new_tags = _merge_tags(existing, add_tag, remove_tag)
    try:
        updated = client.update_project(uid, ProjectUpdateIn(tags=new_tags))
    except GenesisAPIError as e:
        _err(str(e))
    if as_json:
        _print_or_json(updated.model_dump(mode="json"), True)
        return
    _print_tags(updated, "project")


# ---------------------------------------------------------------------------
# projects backlog
# ---------------------------------------------------------------------------


def projects_backlog(
    uid: str = typer.Argument(...),
    type: Optional[str] = typer.Option(
        None, "--type",
        help="The kind of the backlog (se, cc, oss). The kind a pipeline's "
             "projects share.",
    ),
    backlog_state: Optional[list[str]] = typer.Option(
        None, "--backlog-state",
        help="The states (phases) the project's tasks may carry. The bare "
             "names (planned), not the tags (state:planned).",
    ),
    clear_backlog: bool = typer.Option(
        False, "--clear-backlog",
        help="Clear the backlog designation.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Set or clear a project's backlog designation."""
    if clear_backlog and (type is not None or backlog_state):
        _err("Pass either --clear-backlog or --type/--backlog-state, not both.")
    if not clear_backlog and type is None and not backlog_state:
        _err("Pass --type and/or --backlog-state, or --clear-backlog.")

    if type is not None and not type.strip():
        _err("The backlog kind must not be empty.")

    states = list(backlog_state or [])
    _validate_states_or_die(states)

    client = _resolve_client(cwd, host)
    project = _read_project(client, uid)
    current = project.backlog

    if clear_backlog:
        payload = ProjectUpdateIn(backlog=None)
    else:
        kind = type if type is not None else (current.type if current else None)
        if kind is None:
            _err(
                "The project has no backlog designation yet: pass --type "
                "<kind> to name the kind of its backlog."
            )
        if states:
            new_states = states
        else:
            new_states = list(current.states or []) if current else []
        payload = ProjectUpdateIn(backlog=BacklogSpec(type=kind, states=new_states))

    try:
        updated = client.update_project(uid, payload)
    except GenesisAPIError as e:
        _err(str(e))
    if as_json:
        _print_or_json(updated.model_dump(mode="json"), True)
        return
    typer.echo(f"Updated project {uid}.")
    backlog = updated.backlog
    if backlog is None:
        typer.echo("  backlog: (none)")
    else:
        states_text = ", ".join(backlog.states) if backlog.states else "(none)"
        typer.echo(f"  backlog: {backlog.type} · states: {states_text}")


# ---------------------------------------------------------------------------
# activity events
# ---------------------------------------------------------------------------


def _events_command(
    *,
    uid: str,
    kind: list[str],
    limit: int,
    offset: int,
    host: Optional[str],
    cwd: Optional[Path],
    as_json: bool,
    entity: str,
) -> None:
    """The shared body of the two event-list commands."""
    for one in kind:
        _resolve_event_kind(one)
    client = _resolve_client(cwd, host)
    try:
        if entity == "task":
            out = client.list_task_events(uid, kind=kind or None, limit=limit, offset=offset)
        else:
            out = client.list_project_events(uid, kind=kind or None, limit=limit, offset=offset)
    except GenesisAPIError as e:
        _err(str(e))

    if as_json:
        _print_or_json(
            {
                "items": [e.model_dump(mode="json") for e in out.items],
                "total": out.total,
                "offset": out.offset,
                "limit": out.limit,
            },
            True,
        )
        return

    if not out.items:
        typer.echo(f"No activity recorded on this {entity}.")
        return
    for e in out.items:
        typer.echo(format_activity_event_line(e))
    typer.echo(
        pagination_footer(
            len(out.items),
            out.total,
            out.offset,
            out.limit,
            filters={"kind": kind or None},
        )
    )


def tasks_events(
    uid: str = typer.Argument(...),
    kind: Optional[list[str]] = typer.Option(
        None, "--kind",
        help="Keep only the events of this kind. Repeatable. created, "
             "status_changed, progress, note.",
    ),
    limit: int = typer.Option(DEFAULT_PAGE_SIZE, "--limit", help=f"Page size (default: {DEFAULT_PAGE_SIZE})."),
    offset: int = typer.Option(0, "--offset", help="Pagination offset (default: 0)."),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List a task's activity events, newest first."""
    _events_command(
        uid=uid,
        kind=list(kind or []),
        limit=limit,
        offset=offset,
        host=host,
        cwd=cwd,
        as_json=as_json,
        entity="task",
    )


def projects_events(
    uid: str = typer.Argument(...),
    kind: Optional[list[str]] = typer.Option(
        None, "--kind",
        help="Keep only the events of this kind. Repeatable. created, "
             "status_changed, progress, note.",
    ),
    limit: int = typer.Option(DEFAULT_PAGE_SIZE, "--limit", help=f"Page size (default: {DEFAULT_PAGE_SIZE})."),
    offset: int = typer.Option(0, "--offset", help="Pagination offset (default: 0)."),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List a project's activity events, newest first."""
    _events_command(
        uid=uid,
        kind=list(kind or []),
        limit=limit,
        offset=offset,
        host=host,
        cwd=cwd,
        as_json=as_json,
        entity="project",
    )


def _append_event_command(
    *,
    uid: str,
    text: Optional[str],
    text_file: Optional[Path],
    kind: str,
    host: Optional[str],
    cwd: Optional[Path],
    as_json: bool,
    entity: str,
) -> None:
    """The shared body of the two append-event commands."""
    body = _read_required(
        text, text_file,
        flag_name="--text", file_name="--text-file",
    )
    resolved_kind = _resolve_append_kind(kind)
    client = _resolve_client(cwd, host)
    try:
        if entity == "task":
            event = client.append_task_event(uid, text=body, kind=resolved_kind)
        else:
            event = client.append_project_event(uid, text=body, kind=resolved_kind)
    except GenesisAPIError as e:
        _err(str(e))
    if as_json:
        _print_or_json(event.model_dump(mode="json"), True)
        return
    typer.echo(f"Recorded {resolved_kind} on {entity} {uid}.")
    typer.echo(format_activity_event_line(event))


def tasks_append_event(
    uid: str = typer.Argument(...),
    text: Optional[str] = typer.Option(
        None, "--text",
        help="The record to append. Conflicts with --text-file.",
    ),
    text_file: Optional[Path] = typer.Option(
        None, "--text-file",
        help="Path to a file holding the record ('-' = stdin). Conflicts "
             "with --text.",
    ),
    kind: str = typer.Option(
        "progress", "--kind",
        help="progress (default) or note.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Append a progress or note record to a task's activity log."""
    _append_event_command(
        uid=uid,
        text=text,
        text_file=text_file,
        kind=kind,
        host=host,
        cwd=cwd,
        as_json=as_json,
        entity="task",
    )


def projects_append_event(
    uid: str = typer.Argument(...),
    text: Optional[str] = typer.Option(
        None, "--text",
        help="The record to append. Conflicts with --text-file.",
    ),
    text_file: Optional[Path] = typer.Option(
        None, "--text-file",
        help="Path to a file holding the record ('-' = stdin). Conflicts "
             "with --text.",
    ),
    kind: str = typer.Option(
        "progress", "--kind",
        help="progress (default) or note.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Append a progress or note record to a project's activity log."""
    _append_event_command(
        uid=uid,
        text=text,
        text_file=text_file,
        kind=kind,
        host=host,
        cwd=cwd,
        as_json=as_json,
        entity="project",
    )
