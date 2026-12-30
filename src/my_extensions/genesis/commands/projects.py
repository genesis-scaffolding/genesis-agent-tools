"""Typer sub-app for ``genesis projects ...``.

Command surface:

    genesis projects list [--status ...] [--search-query ...] [--sort-by ...]
                          [--order ...] [--offset N] [--limit N] [--tag TAG]
                          [--is-backlog/--no-is-backlog] [--backlog-type KIND]
                          [--json]
    genesis projects read <uid> [--json]
    genesis projects create --name NAME [--description ... | --description-file ...]
                            [--status ...] [--start-date ...] [--deadline ...]
                            [--tag TAG ...] [--backlog-type KIND]
                            [--backlog-state STATE ...] [--json]
    genesis projects update <uid> [--name ...] [--description ... | --description-file ...]
                             [--status ...] [--start-date ...] [--deadline ...] [--json]
    genesis projects delete <uid>
    genesis projects tags <uid> [--tag TAG ...] [--add-tag TAG ...]
                                [--remove-tag TAG ...] [--clear-tags]
    genesis projects backlog <uid> [--type KIND] [--backlog-state STATE ...]
                                 [--clear-backlog]
    genesis projects events <uid> [--kind KIND ...] [--limit N] [--offset N]
    genesis projects append-event <uid> (--text TEXT | --text-file PATH)
                                      [--kind progress|note]

All subcommands share ``--cwd`` and ``--host``. Errors exit non-zero with
one line on stderr and never expose a traceback for an ordinary API or
input error.

The sub-app is grafted onto the root app by
:mod:`my_extensions.genesis.cli` (``app.add_typer(app, name="projects")``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer

from .._cli_helpers import (
    _err,
    _print_or_json,
    _read_input,
    _resolve_client,
    _resolve_status,
)
from ..api.client import GenesisAPIError
from ..dates import parse_project_date
from ..formatters import (
    format_project_line,
    format_status_counts,
    format_task_lines,
    pagination_footer,
    sort_tasks_by_priority,
    status_counts,
)
from ..models import BacklogSpec, ProjectCreateIn, ProjectUpdateIn, Status
from ..tags import validate_states, validate_tags
from . import activity as _activity


app = typer.Typer(help="Project commands.")

# The tag, backlog and activity commands live in
# :mod:`my_extensions.genesis.commands.activity` — one group per module
# — and are registered on this sub-app here.
app.command("tags")(_activity.projects_tags)
app.command("backlog")(_activity.projects_backlog)
app.command("events")(_activity.projects_events)
app.command("append-event")(_activity.projects_append_event)

#: The statuses that make up the ``open`` pseudo-status, the default view
#: for ``projects list``. ``--status open`` shows projects whose status is
#: ``needs-action`` or ``in-progress`` (completed and cancelled are
#: hidden). ``--status all`` disables the status filter and shows every
#: project. It is NOT a status a project can be created with or set to.
OPEN_PROJECT_STATUSES: tuple[str, ...] = ("needs-action", "in-progress")

#: Default page size for ``projects list`` (wider than the shared 30 so a
#: normal open-project scan fits one page).
PROJECTS_PAGE_SIZE: int = 50


# ---------------------------------------------------------------------------
# projects
# ---------------------------------------------------------------------------


@app.command("list")
def projects_list(
    status: str = typer.Option(
        "open",
        "--status",
        help="needs-action|in-progress|completed|canceled. 'open' is a "
             "convenience filter for needs-action + in-progress (not a real "
             "status) and the default. Pass 'all' to disable the status "
             "filter.",
    ),
    search_query: Optional[str] = typer.Option(None, "--search-query"),
    sort_by: Optional[str] = typer.Option(None, "--sort-by", help="name|deadline|status|start_date"),
    order: Optional[str] = typer.Option(None, "--order", help="asc|desc"),
    tag: Optional[str] = typer.Option(
        None, "--tag",
        help="Keep only the projects that carry this tag.",
    ),
    is_backlog: Optional[bool] = typer.Option(
        None, "--is-backlog/--no-is-backlog",
        help="Keep only the projects that do (--is-backlog) or do not "
             "(--no-is-backlog) carry a backlog designation.",
    ),
    backlog_type: Optional[str] = typer.Option(
        None, "--backlog-type",
        help="Keep only the projects whose backlog designation names this kind "
             "(the backlog kind: se, cc, oss).",
    ),
    offset: int = typer.Option(0, "--offset", help="Pagination offset (default: 0)."),
    limit: int = typer.Option(PROJECTS_PAGE_SIZE, "--limit", help=f"Page size (default: {PROJECTS_PAGE_SIZE})."),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List projects.

    By default, the ``open`` view is shown: projects whose status is
    ``needs-action`` **or** ``in-progress`` (completed and cancelled
    projects are hidden). Pass ``--status all`` to see every project;
    pass a specific status to narrow to one.

    ``--status open`` is a convenience filter, not a status (the API
    filters on a list of statuses, so the CLI sends both open statuses
    in one request). You cannot create a project with status ``open``
    or set one — it is a read-side filter only.
    """
    # ``--status all`` is a CLI-only sentinel that disables the status
    # filter on the wire. ``--status open`` expands to the two open
    # statuses; the projects API accepts a list, so this is one wire
    # call (unlike ``tasks list``, which fans out and re-paginates).
    if status == "all":
        wire_status: Optional[str | list[str]] = None
    elif status == "open":
        wire_status = list(OPEN_PROJECT_STATUSES)
    else:
        wire_status = status

    client = _resolve_client(cwd, host)
    try:
        out = client.list_projects(
            search_query=search_query, status=wire_status, sort_by=sort_by, order=order,
            offset=offset, limit=limit,
            tag=tag, is_backlog=is_backlog, backlog_type=backlog_type,
        )
    except GenesisAPIError as e:
        _err(str(e))

    if as_json:
        _print_or_json(
            {
                "items": [p.model_dump(mode="json") for p in out.items],
                "total": out.total,
                "offset": out.offset,
                "limit": out.limit,
                "filters": {
                    "status": status,
                    "search_query": search_query,
                    "sort_by": sort_by,
                    "order": order,
                    "tag": tag,
                    "is_backlog": is_backlog,
                    "backlog_type": backlog_type,
                },
            },
            True,
        )
        return

    if not out.items:
        typer.echo("No projects found.")
        return
    for p in out.items:
        typer.echo(format_project_line(p))
    typer.echo(
        pagination_footer(
            len(out.items),
            out.total,
            out.offset,
            out.limit,
            filters={
                "status": status,
                "search_query": search_query,
                "sort_by": sort_by,
                "order": order,
                "tag": tag,
                "is_backlog": is_backlog,
                "backlog_type": backlog_type,
            },
        )
    )


@app.command("read")
def projects_read(
    uid: str = typer.Argument(...),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Read one project with a TL;DR of its open tasks."""
    client = _resolve_client(cwd, host)
    try:
        project = client.read_project(uid)
    except GenesisAPIError as e:
        _err(str(e))
    if project is None:
        _err(f"Project {uid} not found.")

    # Fetch top 20 open tasks for the dashboard.
    try:
        tasks_out = client.list_project_tasks(uid, status="needs-action", limit=20)
        tasks = tasks_out.items
    except GenesisAPIError as e:
        _err(str(e))

    if as_json:
        _print_or_json(
            {"project": project.model_dump(mode="json"), "tasks": [t.model_dump(mode="json") for t in tasks]},
            True,
        )
        return

    body = ""
    body += f"# Project {project.uid}: {project.name}\n"
    if project.description:
        body += f"\n{project.description}\n"
    meta = []
    if project.status:
        meta.append(f"**status:** {project.status.value}")
    if project.start_date:
        meta.append(f"**start:** {project.start_date}")
    if project.deadline:
        meta.append(f"**deadline:** {project.deadline}")
    if project.tags:
        meta.append(f"**tags:** {', '.join(project.tags)}")
    if project.backlog is not None:
        states = ", ".join(project.backlog.states) if project.backlog.states else "(none)"
        meta.append(f"**backlog:** {project.backlog.type} · states: {states}")
    if meta:
        body += "\n" + "  \n".join(meta) + "\n"

    if tasks:
        counts = status_counts(tasks)
        body += f"\nTL;DR: {format_status_counts(counts)}\n"
        body += f"\n## Top {len(tasks)} task(s)\n"
        body += format_task_lines(sort_tasks_by_priority(tasks)) + "\n"
    else:
        body += "\n_No tasks found for this project._\n"

    typer.echo(body)


@app.command("create")
def projects_create(
    name: str = typer.Option(..., "--name"),
    description: Optional[str] = typer.Option(
        None, "--description",
        help="Project description (free text). Conflicts with --description-file.",
    ),
    description_file: Optional[Path] = typer.Option(
        None, "--description-file",
        help="Path to a file holding the project description ('-' = stdin). "
             "Conflicts with --description.",
    ),
    status: Optional[str] = typer.Option(None, "--status"),
    start_date: Optional[str] = typer.Option(None, "--start-date"),
    deadline: Optional[str] = typer.Option(None, "--deadline"),
    tag: Optional[list[str]] = typer.Option(
        None, "--tag",
        help="A free-form tag on the project. Repeatable.",
    ),
    backlog_type: Optional[str] = typer.Option(
        None, "--backlog-type",
        help="Name the kind of the project's backlog (se, cc, oss) and give "
             "it a designation.",
    ),
    backlog_state: Optional[list[str]] = typer.Option(
        None, "--backlog-state",
        help="A state (phase) the project's tasks may carry. The bare name "
             "(planned), not the tag (state:planned). Repeatable.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Create a project."""
    description = _read_input(
        description, description_file,
        flag_name="--description", file_name="--description-file",
    )
    tags = list(tag or [])
    states = list(backlog_state or [])
    # The validation runs before the client is resolved: an invalid tag
    # costs no request.
    try:
        validate_tags(tags)
        validate_states(states)
    except ValueError as e:
        _err(str(e))
    if states and backlog_type is None:
        # The states belong to a designation, and a designation is a
        # kind plus its states. Without the kind there is nothing to
        # hang them on, and dropping them silently would be a lie.
        _err(
            "Pass --backlog-type with --backlog-state: the states belong "
            "to a backlog kind."
        )
    backlog: Optional[BacklogSpec] = None
    if backlog_type is not None:
        if not backlog_type.strip():
            _err("The backlog kind must not be empty.")
        backlog = BacklogSpec(type=backlog_type, states=states)
    body = ProjectCreateIn(
        name=name,
        description=description,
        status=_resolve_status(status) if status else Status.NEEDS_ACTION,
        start_date=parse_project_date(start_date) if start_date else None,
        deadline=parse_project_date(deadline) if deadline else None,
        tags=tags,
        backlog=backlog,
    )
    client = _resolve_client(cwd, host)
    try:
        proj = client.create_project(body)
    except GenesisAPIError as e:
        _err(str(e))
    if as_json:
        _print_or_json(proj.model_dump(mode="json"), True)
    else:
        typer.echo(f"Created project [{proj.uid}]: {proj.name}")


@app.command("update")
def projects_update(
    uid: str = typer.Argument(...),
    name: Optional[str] = typer.Option(None, "--name"),
    description: Optional[str] = typer.Option(
        None, "--description",
        help="Project description (free text). Conflicts with --description-file.",
    ),
    description_file: Optional[Path] = typer.Option(
        None, "--description-file",
        help="Path to a file holding the project description ('-' = stdin). "
             "Conflicts with --description.",
    ),
    status: Optional[str] = typer.Option(None, "--status"),
    start_date: Optional[str] = typer.Option(None, "--start-date"),
    deadline: Optional[str] = typer.Option(None, "--deadline"),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Update a project."""
    description = _read_input(
        description, description_file,
        flag_name="--description", file_name="--description-file",
    )
    # Only the fields the user supplied: under the API's patch
    # convention a null in the body CLEARS the field, so an unset field
    # must stay out of the body entirely.
    payload: dict = {}
    if name is not None:
        payload["name"] = name
    if description is not None:
        # An explicitly empty description is a deliberate clear.
        payload["description"] = description or None
    if status:
        payload["status"] = _resolve_status(status)
    if start_date:
        payload["start_date"] = parse_project_date(start_date)
    if deadline:
        payload["deadline"] = parse_project_date(deadline)
    updates = ProjectUpdateIn(**payload)
    client = _resolve_client(cwd, host)
    try:
        proj = client.update_project(uid, updates)
    except GenesisAPIError as e:
        _err(str(e))
    if as_json:
        _print_or_json(proj.model_dump(mode="json"), True)
    else:
        typer.echo(f"Updated project {uid}.")


@app.command("delete")
def projects_delete(
    uid: str = typer.Argument(...),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Delete a project."""
    client = _resolve_client(cwd, host)
    try:
        ok = client.delete_project(uid)
    except GenesisAPIError as e:
        _err(str(e))
    if not ok:
        _err(f"Project {uid} not found.")
    typer.echo(f"Deleted project {uid}.")


