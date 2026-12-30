"""Typer sub-app for ``genesis tasks ...``.

Command surface:

    genesis tasks list [--status ...] [--search-query ...] [--project-id ...]
                       [--series-uid ...] [--assigned-date-start ...]
                       [--assigned-date-end ...] [--hard-deadline-start ...]
                       [--hard-deadline-end ...] [--scheduled-start-start ...]
                       [--scheduled-start-end ...] [--completed-at-start ...]
                       [--completed-at-end ...] [--sort-by ...] [--order ...]
                       [--offset N] [--limit N] [--include-completed]
                       [--query-logic ...] [--tag TAG]
                       [--has-project/--no-project] [--has-series/--no-series]
                       [--json]
    genesis tasks read <uid> [--description] [--json]
    genesis tasks create [--title ...] [--description ... | --description-file ...]
                         [--tag TAG ...] [...] [--batch <file|->] [--json]
    genesis tasks update <uid> [...] [--batch <file|->] [--json]
    genesis tasks delete <uid> [--batch <file|->] [--cancel-series]
    genesis tasks complete [<uid>] [--batch <file|->] [--json]
    genesis tasks tags <uid> [--tag TAG ...] [--add-tag TAG ...]
                             [--remove-tag TAG ...] [--clear-tags] [--state STATE]
    genesis tasks events <uid> [--kind KIND ...] [--limit N] [--offset N]
    genesis tasks append-event <uid> (--text TEXT | --text-file PATH)
                                    [--kind progress|note]

All subcommands share ``--cwd`` and ``--host``. Errors exit non-zero with
one line on stderr and never expose a traceback for an ordinary API or
input error.

The pure batch-spec → model translators live in
:mod:`my_extensions.genesis.commands.task_bodies`; this module owns the
commands themselves.

The sub-app is grafted onto the root app by
:mod:`my_extensions.genesis.cli`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

import typer

from .._cli_helpers import (
    DEFAULT_PAGE_SIZE,
    _err,
    _parse_filter_dt,
    _print_or_json,
    _read_batch,
    _read_input,
    _resolve_client,
    _resolve_status,
)
from ..api.client import GenesisAPIError, GenesisClient
from ..dates import parse_assigned_date, parse_user_datetime
from ..formatters import (
    empty_result_message,
    filter_conditions,
    filter_header,
    format_task_detail,
    format_task_lines,
    pagination_footer,
    sort_tasks_by_field,
    sort_tasks_by_priority,
)
from ..models import Status, TaskBatchItemIn, TaskCreateIn, TaskOut, TaskUpdateIn
from ..tags import validate_tags
from . import activity as _activity
from .task_bodies import (
    _build_recurrence_in,
    _build_task_create_in,
    _build_task_update_in,
    _parse_recurrence_end_date,
    _validate_recurrence_anchor,
)


app = typer.Typer(help="Task commands.")

# The tag and activity commands live in
# :mod:`my_extensions.genesis.commands.activity` — one group per module
# — and are registered on this sub-app here.
app.command("tags")(_activity.tasks_tags)
app.command("events")(_activity.tasks_events)
app.command("append-event")(_activity.tasks_append_event)


# The statuses that make up the ``open`` pseudo-status. ``--status open``
# is a CLI-only convenience filter — the API takes a single status enum,
# so the CLI fans out two wire calls, merges them, and re-paginates
# client-side. It is NOT a status a task can be created with or set to.
OPEN_STATUSES: tuple[str, ...] = ("needs-action", "in-progress")


@app.command("list")
def tasks_list(
    ctx: typer.Context,
    status: str = typer.Option(
        "open",
        "--status",
        help="needs-action|in-progress|completed|canceled. 'open' is a "
             "convenience filter for needs-action + in-progress (not a real "
             "status) and the default. Pass 'all' to disable the status "
             "filter.",
    ),
    search_query: Optional[str] = typer.Option(None, "--search-query"),
    project_id: Optional[str] = typer.Option(None, "--project-id"),
    series_uid: Optional[str] = typer.Option(
        None,
        "--series-uid",
        help="Show every occurrence of one recurrence series, including "
             "history. Unless --status is explicit, this implies --status all.",
    ),
    assigned_date_start: Optional[str] = typer.Option(
        None, "--assigned-date-start",
        help="Floating date YYYY-MM-DD. Inclusive lower bound on the task's "
             "assigned_date (the day planned to work on it).",
    ),
    assigned_date_end: Optional[str] = typer.Option(
        None, "--assigned-date-end",
        help="Floating date YYYY-MM-DD. Exclusive upper bound on assigned_date.",
    ),
    hard_deadline_start: Optional[str] = typer.Option(
        None, "--hard-deadline-start",
        help="Date or ISO 8601 datetime. Inclusive lower bound on the task's "
             "hard_deadline. Accepts YYYY-MM-DD (end-of-day in local TZ), "
             "naive ISO datetime (assumed local TZ), or with explicit offset "
             "(e.g. '2026-01-15T17:00:00-08:00'). The CLI converts to UTC for "
             "the wire; the agent does not need to compute UTC offsets.",
    ),
    hard_deadline_end: Optional[str] = typer.Option(
        None, "--hard-deadline-end",
        help="Date or ISO 8601 datetime. Exclusive upper bound on hard_deadline. "
             "Same accepted forms and parsing rules as --hard-deadline-start.",
    ),
    scheduled_start_start: Optional[str] = typer.Option(
        None, "--scheduled-start-start",
        help="Date or ISO 8601 datetime. Inclusive lower bound on the task's "
             "scheduled_start. Accepts YYYY-MM-DD (start-of-day in local TZ), "
             "naive ISO datetime (assumed local TZ), or with explicit offset. "
             "The CLI converts to UTC for the wire.",
    ),
    scheduled_start_end: Optional[str] = typer.Option(
        None, "--scheduled-start-end",
        help="Date or ISO 8601 datetime. Exclusive upper bound on scheduled_start. "
             "Same accepted forms and parsing rules as --scheduled-start-start.",
    ),
    completed_at_start: Optional[str] = typer.Option(
        None, "--completed-at-start",
        help="Date or ISO 8601 datetime. Inclusive lower bound on the task's "
             "completed_at (server-stamped when status flips to completed; "
             "cleared on reopen). Accepts YYYY-MM-DD (start-of-day in local "
             "TZ), naive ISO datetime (assumed local TZ), or with explicit "
             "offset. Pairs naturally with --status completed.",
    ),
    completed_at_end: Optional[str] = typer.Option(
        None, "--completed-at-end",
        help="Date or ISO 8601 datetime. Exclusive upper bound on completed_at. "
             "Same accepted forms and parsing rules as --completed-at-start.",
    ),
    sort_by: Optional[str] = typer.Option(None, "--sort-by"),
    order: Optional[str] = typer.Option(None, "--order"),
    tag: Optional[str] = typer.Option(
        None, "--tag",
        help="Keep only the tasks that carry this tag (a backlog state is a "
             "tag too: state:planned).",
    ),
    has_project: Optional[bool] = typer.Option(
        None, "--has-project/--no-project",
        help="Keep only the tasks that are linked to a project (--has-project) "
             "or that are not (--no-project).",
    ),
    has_series: Optional[bool] = typer.Option(
        None, "--has-series/--no-series",
        help="Keep only the occurrences of a recurrence series (--has-series) "
             "or the tasks that belong to no series (--no-series).",
    ),
    offset: int = typer.Option(0, "--offset", help="Pagination offset (default: 0)."),
    limit: int = typer.Option(DEFAULT_PAGE_SIZE, "--limit", help=f"Page size (default: {DEFAULT_PAGE_SIZE})."),
    include_completed: bool = typer.Option(False, "--include-completed"),
    query_logic: Optional[str] = typer.Option(None, "--query-logic", help="AND|OR"),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Search/list tasks.

    By default, the ``open`` view is shown: tasks whose status is
    ``needs-action`` **or** ``in-progress`` (the same view the dashboard's
    open-task count uses). Pass ``--status all`` to disable the status
    filter and see every status; pass a specific status to narrow to one.

    ``--status open`` is a convenience filter, not a status (the CLI fans
    out two requests and merges them, because the API filters on a single
    status). You cannot create a task with status ``open`` or set one —
    it is a read-side filter only.

    Date/datetime filter flags (all optional, all pair as start/end):

    | Flag pair                  | Field           | Format                       |
    |----------------------------|-----------------|------------------------------|
    | --assigned-date-start/end   | assigned_date   | YYYY-MM-DD (floating date)   |
    | --hard-deadline-start/end   | hard_deadline   | YYYY-MM-DD or ISO 8601 datetime |
    | --scheduled-start-start/end | scheduled_start | YYYY-MM-DD or ISO 8601 datetime |
    | --completed-at-start/end    | completed_at    | YYYY-MM-DD or ISO 8601 datetime |

    Each ``*_start`` is inclusive, each ``*_end`` is exclusive. Either
    bound may be omitted (open-ended on that side).

    Datetime flags accept three forms without forcing the agent to convert
    to UTC:

    - ``YYYY-MM-DD`` — date only; treated as end-of-day for deadline-style
      fields (``hard_deadline_*``) or start-of-day for appointment-style
      fields (``scheduled_start_*``, ``completed_at_*``) in the local TZ.
    - ``YYYY-MM-DDTHH:MM:SS`` — naive ISO; assumed to be in the local TZ.
    - ``YYYY-MM-DDTHH:MM:SS+HH:MM`` or ``...Z`` — with offset; used as-is.

    The CLI converts all of these to UTC ISO 8601 for the wire; the agent
    only ever thinks in local terms.

    ``completed_at`` is server-stamped — the agent cannot set it directly;
    it appears when status transitions to ``completed`` via
    ``tasks complete`` or ``tasks update --status completed``, and is
    cleared on reopen.

    ``--series-uid`` returns the current occurrence, every materialized
    future, and the retained history as one set. Unless ``--status`` is
    explicitly supplied, it implies ``--status all``.
    Output shape: the markdown output starts with a
    ``_Filters: status=…, project_id=…, …._`` line stating the
    conditions that were actually applied, then the task lines (or a
    plain reason when there are none), then the pagination footer.
    When nothing matches, the reason says so in words: ``No task
    matches these filter conditions.`` (the filters excluded
    everything), ``No tasks on this page — N task(s) match the filter
    conditions; retry with --offset 0.`` (the page is past the end of
    a non-empty result set), or ``No task found — the task list is
    empty.`` (nothing narrowed the list at all). ``--json`` carries the
    same information in the ``filters`` object, plus a ``message`` key
    when the page is empty.
    """
    # A series filter is a request for the whole series: the current
    # occurrence, every materialized future, and the retained history.
    # The normal default (needs-action) would hide that history, so an
    # omitted --status becomes ``all``. An explicitly supplied status
    # always wins, including ``--status needs-action``.
    status_source = ctx.get_parameter_source("status")
    if series_uid is not None and (
        status_source is None or status_source.name == "DEFAULT"
    ):
        status = "all"

    client = _resolve_client(cwd, host)
    # ``--status all`` is a CLI-only sentinel that disables the status
    # filter on the wire (the API only accepts a single status enum,
    # not "all").
    status_filter: Optional[str] = None if status == "all" else status

    # Parse datetime inputs so the agent can pass naive / date-only /
    # offset-aware strings without computing UTC themselves. The server
    # expects UTC ISO 8601; we do the local→UTC conversion here, exactly
    # like ``tasks create`` / ``tasks update`` do for ``hard_deadline``
    # and ``scheduled_start``. The footer echoes the *local-tz* display
    # value (so the agent sees ``2026-09-11 00:00 ACST`` rather than the
    # wire ``2026-09-10T14:30:00Z``) — same convention as every other
    # CLI surface that prints a datetime.
    hard_deadline_start_p = _parse_filter_dt(hard_deadline_start, end_of_day=True)
    hard_deadline_end_p = _parse_filter_dt(hard_deadline_end, end_of_day=True)
    scheduled_start_start_p = _parse_filter_dt(scheduled_start_start, end_of_day=False)
    scheduled_start_end_p = _parse_filter_dt(scheduled_start_end, end_of_day=False)
    completed_at_start_p = _parse_filter_dt(completed_at_start, end_of_day=False)
    completed_at_end_p = _parse_filter_dt(completed_at_end, end_of_day=False)

    hard_deadline_start = hard_deadline_start_p[0] if hard_deadline_start_p else None
    hard_deadline_end = hard_deadline_end_p[0] if hard_deadline_end_p else None
    scheduled_start_start = scheduled_start_start_p[0] if scheduled_start_start_p else None
    scheduled_start_end = scheduled_start_end_p[0] if scheduled_start_end_p else None
    completed_at_start = completed_at_start_p[0] if completed_at_start_p else None
    completed_at_end = completed_at_end_p[0] if completed_at_end_p else None

    # The shared filter set for the wire. Built once so the single-status
    # path and the ``open`` fan-out cannot drift apart.
    list_kwargs: dict = dict(
        search_query=search_query,
        project_id=project_id,
        series_uid=series_uid,
        assigned_date_start=assigned_date_start,
        assigned_date_end=assigned_date_end,
        hard_deadline_start=hard_deadline_start,
        hard_deadline_end=hard_deadline_end,
        scheduled_start_start=scheduled_start_start,
        scheduled_start_end=scheduled_start_end,
        completed_at_start=completed_at_start,
        completed_at_end=completed_at_end,
        sort_by=sort_by,
        order=order,
        include_completed=include_completed,
        query_logic=query_logic,
        tag=tag,
        has_project=has_project,
        has_series=has_series,
    )

    try:
        if status == "open":
            # ``open`` is a CLI-side expansion: the API filters on a single
            # status, so we ask for each open status separately, merge the
            # two result sets, and re-paginate client-side. Each call
            # fetches ``offset + limit`` rows so the merged page can be
            # filled even when one status is much larger than the other.
            merged: list = []
            total = 0
            for open_status in OPEN_STATUSES:
                out = client.list_tasks(
                    status=open_status,
                    offset=0,
                    limit=offset + limit,
                    **list_kwargs,
                )
                merged.extend(out.items)
                total += out.total
            raw_items = merged
            page_offset = offset
            page_limit = limit
        else:
            out = client.list_tasks(
                status=status_filter,
                offset=offset,
                limit=limit,
                **list_kwargs,
            )
            raw_items = out.items
            total = out.total
            page_offset = out.offset
            page_limit = out.limit
    except GenesisAPIError as e:
        _err(str(e))

    items = sort_tasks_by_priority(raw_items) if not sort_by else sort_tasks_by_field(
        raw_items, sort_by, order or "asc"
    )
    if status == "open":
        # The single-status path gets its page from the server; the
        # merged path has to slice the page out itself.
        items = items[offset : offset + limit]

    # The filter conditions actually used for this query. Built once
    # so the header, the JSON payload and the footer cannot drift
    # apart. The footer keeps the user's literal values (``open``,
    # ``all``); the header states the *effective* status (the ``open``
    # fan-out spelled out) so a reader can see what was searched for.
    footer_filters: dict = {
        "status": status,  # show the user's literal value, not the translated filter
        "project_id": project_id,
        "series_uid": series_uid,
        "search_query": search_query,
        "include_completed": include_completed,
        "sort_by": sort_by,
        "order": order,
        "assigned_date_start": assigned_date_start,
        "assigned_date_end": assigned_date_end,
        # Datetime filters: show the local-tz formatted string in the
        # footer (matches the rest of the CLI's display convention).
        # The wire sent to the server is still UTC ISO 8601.
        "hard_deadline_start": hard_deadline_start_p[1] if hard_deadline_start_p else None,
        "hard_deadline_end": hard_deadline_end_p[1] if hard_deadline_end_p else None,
        "scheduled_start_start": scheduled_start_start_p[1] if scheduled_start_start_p else None,
        "scheduled_start_end": scheduled_start_end_p[1] if scheduled_start_end_p else None,
        "completed_at_start": completed_at_start_p[1] if completed_at_start_p else None,
        "completed_at_end": completed_at_end_p[1] if completed_at_end_p else None,
        "query_logic": query_logic,
        "tag": tag,
        "has_project": has_project,
        "has_series": has_series,
    }
    # The narrowing conditions (the ones that shape the result set).
    # Sort / order / page state stay in the footer.
    conditions = filter_conditions(footer_filters)
    # The header's view of the conditions: same values, except that the
    # ``open`` pseudo-status is spelled out (it fans out to two real
    # statuses on the wire, so the reader should not have to guess).
    header_conditions = dict(conditions)
    if status == "open":
        header_conditions["status"] = f"open ({'|'.join(OPEN_STATUSES)})"

    if as_json:
        payload: dict = {
            "items": [t.model_dump(mode="json") for t in items],
            "total": total,
            "offset": page_offset,
            "limit": page_limit,
            "status": status_filter,
            # Additive: the keys above keep their meaning and value.
            # ``filters`` states the conditions that shaped this result
            # set, so a JSON consumer does not have to guess them.
            "filters": conditions,
        }
        if not items:
            payload["message"] = empty_result_message(
                "task", total=total, conditions=conditions
            )
        _print_or_json(payload, True)
        return

    body = ""
    # State the filter conditions up front: a reader who gets an empty
    # list must be able to see what was searched for.
    header = filter_header(header_conditions)
    if header:
        body += header + "\n\n"
    if items:
        body += format_task_lines(items) + "\n"
    else:
        # Say plainly *why* the result set is empty: the filters
        # excluded everything, the page is past the end, or the list
        # itself is empty.
        body += empty_result_message("task", total=total, conditions=conditions) + "\n"
    body += pagination_footer(
        len(items),
        total,
        page_offset,
        page_limit,
        filters=footer_filters,
    )
    typer.echo(body)


@app.command("read")
def tasks_read(
    uid: str = typer.Argument(...),
    description: bool = typer.Option(
        False, "--description",
        help="Print only the task description body — no title header, no metadata "
             "trailer. Use it to round-trip into `tasks update --description-file`.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Fetch a single task by uid.

    Three output shapes:

    - default — the full markdown block (title, ``**description:**``,
      metadata trailer, a ``## Linked journals`` section listing the
      journal entries linked to this task, and an ``## Activity``
      section listing the task's activity events).
    - ``--description`` — the description body only, verbatim and with no
      trailing newline, so ``tasks read <uid> --description > f`` followed
      by ``tasks update <uid> --description-file f`` is an exact,
      idempotent round-trip.
    - ``--json`` — the raw task payload (uid, title, description, status,
      priority, project, dates, tags) plus a ``journals`` key holding the
      linked journal entries and an ``events`` key holding the activity
      events, for machine consumers.
    """
    if description and as_json:
        _err("Pass either --description or --json, not both.")
    client = _resolve_client(cwd, host)
    try:
        task = client.read_task(uid)
    except GenesisAPIError as e:
        _err(str(e))
    if task is None:
        _err(f"Task {uid} not found.")
    if description:
        # Verbatim, no trailing newline: the body is written back with
        # ``tasks update --description-file``, which reads the file
        # verbatim. Adding a newline here would grow the stored
        # description by one byte on every round-trip. The linked-journals
        # fetch is skipped entirely on this path — no extra round trip.
        typer.echo(task.description or "", nl=False)
        return

    # The linked journals (the task-type entries whose task_id points at
    # this task). This is an enrichment, not the payload: a failure here
    # degrades the section instead of failing the read.
    journals: list = []
    journals_total: Optional[int] = None
    journals_error: Optional[str] = None
    try:
        jout = client.list_journals(task_id=uid, limit=DEFAULT_PAGE_SIZE)
        journals = list(jout.items)
        journals_total = jout.total
    except GenesisAPIError as e:
        journals_error = str(e)

    # The activity log (ADR-048): what happened to the task, in order.
    # An enrichment too — a failure degrades the section.
    events: list = []
    events_total: Optional[int] = None
    events_error: Optional[str] = None
    try:
        eout = client.list_task_events(uid, limit=DEFAULT_PAGE_SIZE)
        events = list(eout.items)
        events_total = eout.total
    except GenesisAPIError as e:
        events_error = str(e)

    if as_json:
        payload = task.model_dump(mode="json")
        payload["journals"] = [j.model_dump(mode="json") for j in journals]
        payload["events"] = [e.model_dump(mode="json") for e in events]
        _print_or_json(payload, True)
        return
    typer.echo(
        format_task_detail(
            task,
            journals=journals,
            journals_error=journals_error,
            journals_total=journals_total,
            events=events,
            events_error=events_error,
            events_total=events_total,
        )
    )


def _task_recurrence_suffix(task: TaskOut) -> str:
    """Render the compact series marker used after a task creation."""
    if task.recurrence is None:
        return ""
    recurrence = task.recurrence
    return (
        f" (series {recurrence.series_uid}, "
        f"{recurrence.frequency.value}/{recurrence.interval}, "
        f"horizon {recurrence.materialized_future_count})"
    )


@app.command("create")
def tasks_create(
    title: Optional[str] = typer.Option(None, "--title", help="Required unless --batch is used."),
    description: Optional[str] = typer.Option(
        None, "--description",
        help="Task description (free text). Conflicts with --description-file.",
    ),
    description_file: Optional[Path] = typer.Option(
        None, "--description-file",
        help="Path to a file holding the task description ('-' = stdin). "
             "Conflicts with --description.",
    ),
    status: Optional[str] = typer.Option(None, "--status"),
    assigned_date: Optional[str] = typer.Option(None, "--assigned-date"),
    hard_deadline: Optional[str] = typer.Option(None, "--hard-deadline"),
    scheduled_start: Optional[str] = typer.Option(None, "--scheduled-start"),
    duration_minutes: Optional[int] = typer.Option(None, "--duration-minutes"),
    priority: Optional[int] = typer.Option(None, "--priority"),
    project_id: Optional[str] = typer.Option(None, "--project-id"),
    tag: Optional[list[str]] = typer.Option(
        None, "--tag",
        help="A free-form tag on the task. Repeatable. A backlog state rides "
             "as the tag state:<state>.",
    ),
    recurrence_frequency: Optional[str] = typer.Option(
        None,
        "--recurrence-frequency",
        help="Create a recurrence series: daily, weekly, monthly, or yearly.",
    ),
    recurrence_interval: Optional[int] = typer.Option(
        None,
        "--recurrence-interval",
        help="Repeat every N frequency units (N >= 1).",
    ),
    recurrence_anchor: Optional[str] = typer.Option(
        None,
        "--recurrence-anchor",
        help="Anchor field: assigned_date, hard_deadline, or scheduled_start.",
    ),
    recurrence_count: Optional[int] = typer.Option(
        None,
        "--recurrence-count",
        help="Materialized horizon: open future occurrences to keep (1..100).",
    ),
    recurrence_end_date: Optional[str] = typer.Option(
        None,
        "--recurrence-end-date",
        help="Last allowed occurrence date for the series (YYYY-MM-DD).",
    ),
    batch: Optional[str] = typer.Option(None, "--batch", help="JSON array of task specs (file or '-')."),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Create one task (or a batch via ``--batch``), optionally as a recurrence series."""
    # Detect the batch conflict from raw option presence, before the
    # file is resolved: an explicitly empty --description still counts
    # as a supplied mode. Same rule ``tasks update`` applies.
    replace_mode = description is not None or description_file is not None

    # Resolve the description before the batch branch: a missing or
    # unreadable --description-file must fail loudly even when the
    # caller also passed --batch.
    description = _read_input(
        description, description_file,
        flag_name="--description", file_name="--description-file",
    )
    # The tags are validated before the client is resolved: an invalid
    # tag costs no request.
    tags = list(tag or [])
    try:
        validate_tags(tags)
    except ValueError as e:
        _err(str(e))
    client = _resolve_client(cwd, host)
    if batch is not None:
        if replace_mode or tags:
            _err("Pass either the single-item flags or --batch, not both.")
        specs = _read_batch(batch)
        created = []
        for index, spec in enumerate(specs):
            try:
                body = _build_task_create_in(spec)
            except ValueError as e:
                _err(f"Failed at item {index}: {e}")
            try:
                t = client.create_task(body)
            except GenesisAPIError as e:
                _err(f"Failed at item {index}: {e}")
            created.append(t)
        if as_json:
            _print_or_json([t.model_dump(mode="json") for t in created], True)
        else:
            typer.echo(f"Created {len(created)} tasks.")
            for t in created:
                typer.echo(f"  [{t.uid}] {t.title}{_task_recurrence_suffix(t)}")
        return

    if not title:
        _err("--title is required when not using --batch.")
    parsed_assigned_date = (
        parse_assigned_date(assigned_date) if assigned_date else None
    )
    parsed_hard_deadline = (
        parse_user_datetime(hard_deadline, end_of_day=True)
        if hard_deadline
        else None
    )
    parsed_scheduled_start = (
        parse_user_datetime(scheduled_start, end_of_day=False)
        if scheduled_start
        else None
    )
    try:
        recurrence = _build_recurrence_in(
            frequency=recurrence_frequency,
            interval=recurrence_interval,
            anchor=recurrence_anchor,
            count=recurrence_count,
            end_date=(
                _parse_recurrence_end_date(recurrence_end_date)
                if recurrence_end_date
                else None
            ),
        )
        if recurrence is not None:
            _validate_recurrence_anchor(
                recurrence,
                assigned_date=parsed_assigned_date,
                hard_deadline=parsed_hard_deadline,
                scheduled_start=parsed_scheduled_start,
            )
    except ValueError as e:
        _err(str(e))
    body = TaskCreateIn(
        title=title,
        description=description,
        status=_resolve_status(status) if status else Status.NEEDS_ACTION,
        assigned_date=parsed_assigned_date,
        hard_deadline=parsed_hard_deadline,
        scheduled_start=parsed_scheduled_start,
        duration_minutes=duration_minutes,
        priority=priority,
        project_id=project_id,
        tags=tags,
        recurrence=recurrence,
    )
    try:
        t = client.create_task(body)
    except GenesisAPIError as e:
        _err(str(e))
    if as_json:
        _print_or_json(t.model_dump(mode="json"), True)
    else:
        typer.echo(
            f"Created task [{t.uid}]: {t.title}{_task_recurrence_suffix(t)}"
        )


#: The backend's series-owned-field refusal names the series in its detail.
_SERIES_REFUSAL_RE = re.compile(
    r"recurrence series\s+(r-[A-Za-z0-9]+)",
    re.IGNORECASE,
)


def _series_refusal_detail(
    client,
    task_uid: str,
    detail: str,
) -> Optional[str]:
    """Translate a series-owned-field refusal into CLI guidance.

    The server's detail names the series but points at the raw HTTP
    endpoint. The CLI points at the equivalent series command instead.
    If the wording ever changes, the task's own recurrence block is the
    fallback source for the series UID. Returns ``None`` when the
    detail is not a series refusal.
    """
    match = _SERIES_REFUSAL_RE.search(detail)
    series_uid = match.group(1) if match else None
    if series_uid is None:
        try:
            task = client.read_task(task_uid)
        except GenesisAPIError:
            task = None
        if task is not None and task.recurrence is not None:
            series_uid = task.recurrence.series_uid
    if series_uid is None:
        return None
    return (
        f"Task {task_uid} is an occurrence of recurrence series {series_uid}; "
        "its schedule fields are owned by the series. Edit the series with "
        f"`genesis recurrences update {series_uid}` instead."
    )


def _series_refusal_message(
    client: GenesisClient,
    task_uid: str,
    error: GenesisAPIError,
) -> str:
    """Translate the occurrence-vs-series 409 into CLI guidance.

    A 409 we cannot identify as a series refusal is returned verbatim
    rather than being swallowed.
    """
    detail = ""
    if isinstance(error.body, dict):
        raw_detail = error.body.get("detail")
        if isinstance(raw_detail, str):
            detail = raw_detail
    message = _series_refusal_detail(client, task_uid, detail)
    if message is None:
        return str(error)
    return message


def _compose_task_description(existing: Optional[str], addition: str) -> str:
    """Append text to a description with one separating newline."""
    if not existing:
        return addition
    return f"{existing}\n{addition}"


def _append_task_description(
    client: GenesisClient,
    uid: str,
    updates: TaskUpdateIn,
    addition: str,
    *,
    missing_task_prefix: str = "",
) -> None:
    """Read a task and append text to its description in one update body."""
    task = client.read_task(uid)
    if task is None:
        _err(f"{missing_task_prefix}Task {uid} not found.")
    updates.description = _compose_task_description(task.description, addition)


def _prepare_task_update_batch(
    specs: list[dict],
    *,
    batch_source: Optional[str],
) -> list[Optional[str]]:
    """Validate batch update modes and resolve each item's append text.

    All mode conflicts are checked before any task is read or written, so
    a conflict in a later item cannot leave earlier items partially
    updated.
    """
    for index, spec in enumerate(specs, start=1):
        if not isinstance(spec, dict):
            _err(f"Batch item {index} must be an object.")

        has_description = "description" in spec
        has_append = "append_description" in spec
        has_append_file = "append_description_file" in spec

        if has_description and (has_append or has_append_file):
            _err(
                f"Batch item {index} must use either description or "
                "append_description/append_description_file, not both."
            )
        if has_append and has_append_file:
            _err(
                f"Batch item {index} must use either append_description or "
                "append_description_file, not both."
            )
        if (
            has_append_file
            and batch_source == "-"
            and str(spec["append_description_file"]) == "-"
        ):
            _err(
                "Cannot read append_description_file from stdin when the "
                "batch JSON also reads from stdin."
            )
        if has_append and not isinstance(spec["append_description"], str):
            _err(f"Batch item {index} append_description must be a string.")
        if has_append_file and not isinstance(spec["append_description_file"], str):
            _err(f"Batch item {index} append_description_file must be a string.")

    additions: list[Optional[str]] = []
    for spec in specs:
        if "append_description" in spec:
            addition = _read_input(
                spec["append_description"], None,
                flag_name="append_description",
                file_name="append_description_file",
            )
        elif "append_description_file" in spec:
            addition = _read_input(
                None, Path(spec["append_description_file"]),
                flag_name="append_description",
                file_name="append_description_file",
            )
        else:
            addition = None
        additions.append(addition)
    return additions


@app.command("update")
def tasks_update(
    uid: Optional[str] = typer.Argument(
        None,
        help="Task UID to update. Omit when using --batch.",
    ),
    title: Optional[str] = typer.Option(None, "--title"),
    description: Optional[str] = typer.Option(
        None, "--description",
        help="Task description (free text). Conflicts with --description-file.",
    ),
    description_file: Optional[Path] = typer.Option(
        None, "--description-file",
        help="Path to a file holding the task description ('-' = stdin). "
             "Conflicts with --description.",
    ),
    append_description: Optional[str] = typer.Option(
        None, "--append-description",
        help="Text to append to the current task description, separated by a "
             "newline. Conflicts with --description, --description-file, and "
             "--append-description-file.",
    ),
    append_description_file: Optional[Path] = typer.Option(
        None, "--append-description-file",
        help="Path to a file holding text to append to the current task "
             "description ('-' = stdin). Conflicts with --description, "
             "--description-file, and --append-description.",
    ),
    status: Optional[str] = typer.Option(None, "--status"),
    assigned_date: Optional[str] = typer.Option(None, "--assigned-date"),
    clear_assigned_date: bool = typer.Option(False, "--clear-assigned-date"),
    hard_deadline: Optional[str] = typer.Option(None, "--hard-deadline"),
    scheduled_start: Optional[str] = typer.Option(None, "--scheduled-start"),
    duration_minutes: Optional[int] = typer.Option(None, "--duration-minutes"),
    priority: Optional[int] = typer.Option(None, "--priority"),
    project_id: Optional[str] = typer.Option(None, "--project-id"),
    clear_project_id: bool = typer.Option(False, "--clear-project-id"),
    clear_scheduled_start: bool = typer.Option(False, "--clear-scheduled-start"),
    batch: Optional[str] = typer.Option(None, "--batch"),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Update one task (or a batch via ``--batch``).

    On a recurrence occurrence, a refused series-owned schedule field
    returns a clean error that points to ``genesis recurrences update``.
    """
    if batch is not None and uid is not None:
        _err("Pass either a UID argument or --batch, not both.")
    if batch is None and uid is None:
        _err("Pass a UID argument, or --batch <file|-> for multiple tasks.")

    # A value and its clear flag are mutually exclusive: the clear would
    # silently lose the value (or the other way round), so the conflict is
    # reported instead. Checked before the client is resolved, so the
    # message is about the conflict and not about authentication. The
    # single-item path only — the batch path ignores these flags.
    if batch is None:
        if assigned_date and clear_assigned_date:
            _err("Pass either --assigned-date or --clear-assigned-date, not both.")
        if scheduled_start and clear_scheduled_start:
            _err(
                "Pass either --scheduled-start or --clear-scheduled-start, "
                "not both."
            )
        if project_id and clear_project_id:
            _err("Pass either --project-id or --clear-project-id, not both.")

    # Replace and append are distinct modes. Detect a conflict from raw
    # option presence before resolving files or making any API call, so an
    # explicitly empty value still counts as a supplied mode.
    replace_mode = description is not None or description_file is not None
    append_mode = (
        append_description is not None
        or append_description_file is not None
    )
    if replace_mode and append_mode:
        _err(
            "Pass either --description/--description-file or "
            "--append-description/--append-description-file, not both."
        )

    # Resolve text inputs before the batch branch: a missing or unreadable
    # input file must fail loudly even when the caller also passed --batch.
    description = _read_input(
        description, description_file,
        flag_name="--description", file_name="--description-file",
    )
    append_description = _read_input(
        append_description, append_description_file,
        flag_name="--append-description", file_name="--append-description-file",
    )
    client = _resolve_client(cwd, host)
    if batch is not None:
        if replace_mode or append_mode:
            _err("Pass either the single-item flags or --batch, not both.")
        specs = _read_batch(batch)
        additions = _prepare_task_update_batch(
            specs, batch_source=batch
        )
        items = []
        for spec, addition in zip(specs, additions):
            try:
                updates = _build_task_update_in(spec)
            except ValueError as e:
                _err(f"Failed at item {spec.get('uid')}: {e}")
            if addition is not None:
                _append_task_description(
                    client,
                    spec["uid"],
                    updates,
                    addition,
                    missing_task_prefix=f"Failed at item {spec['uid']}: ",
                )
            items.append(
                TaskBatchItemIn(uid=spec["uid"], **updates.model_dump(exclude_unset=True))
            )
        updated = _apply_task_batch(client, items)
        if as_json:
            _print_or_json([t.model_dump(mode="json") for t in updated], True)
        else:
            typer.echo(f"Updated {len(updated)} tasks.")
        return

    # The batch branch returns above; a single-item update needs the UID.
    if uid is None:
        _err("Pass a UID argument, or --batch <file|-> for multiple tasks.")

    # Build the body from the fields the user supplied only: under the
    # API's patch convention a null in the body CLEARS the field, so an
    # unset field must stay out of the body entirely. A deliberate
    # clear is an explicit null on the field.
    payload: dict = {}
    if title is not None:
        payload["title"] = title
    if description is not None:
        # An explicitly empty description is a deliberate clear.
        payload["description"] = description or None
    if status:
        payload["status"] = _resolve_status(status)
    if assigned_date:
        payload["assigned_date"] = parse_assigned_date(assigned_date)
    elif clear_assigned_date:
        payload["assigned_date"] = None
    if hard_deadline:
        payload["hard_deadline"] = parse_user_datetime(hard_deadline, end_of_day=True)
    if scheduled_start:
        payload["scheduled_start"] = parse_user_datetime(scheduled_start, end_of_day=False)
    elif clear_scheduled_start:
        payload["scheduled_start"] = None
    if duration_minutes is not None:
        payload["duration_minutes"] = duration_minutes
    if priority is not None:
        payload["priority"] = priority
    if project_id:
        payload["project_id"] = project_id
    elif clear_project_id:
        payload["project_id"] = None
    updates = TaskUpdateIn(**payload)
    try:
        if append_description is not None:
            _append_task_description(
                client, uid, updates, append_description
            )
        t = client.update_task(uid, updates)
    except GenesisAPIError as e:
        message = (
            _series_refusal_message(client, uid, e)
            if e.status == 409
            else str(e)
        )
        _err(message)
    if as_json:
        _print_or_json(t.model_dump(mode="json"), True)
    else:
        typer.echo(f"Updated task {uid}.")


def _build_task_batch_item(spec: dict) -> TaskBatchItemIn:
    """Build one batch item from a batch spec."""
    updates = _build_task_update_in(spec)
    return TaskBatchItemIn(uid=spec["uid"], **updates.model_dump(exclude_unset=True))


def _apply_task_batch(client: GenesisClient, items: list[TaskBatchItemIn]) -> list:
    """Apply a batch of task updates and return the updated tasks.

    The whole batch goes out as one request. A server that does not
    have the batch endpoint answers 404 or 405; the CLI then falls
    back to the per-item loop, so it keeps working against a backend
    that was not redeployed yet.
    """
    try:
        out = client.batch_update_tasks(items)
    except GenesisAPIError as e:
        if e.status not in (404, 405):
            raise
        return _apply_task_batch_one_by_one(client, items)
    if out.errors:
        failure = out.errors[0]
        message = _series_refusal_detail(client, failure.uid, failure.detail)
        _err(f"Failed at item {failure.uid}: {message or failure.detail}")
    return list(out.items)


def _apply_task_batch_one_by_one(client: GenesisClient, items: list[TaskBatchItemIn]) -> list:
    """Apply a batch of task updates one item at a time.

    The fallback for a backend without the batch endpoint. The first
    failing item stops the batch and is reported the same way the
    batch endpoint reports it.
    """
    updated = []
    for item in items:
        body = TaskUpdateIn(**item.model_dump(exclude_unset=True, exclude={"uid"}))
        try:
            updated.append(client.update_task(item.uid, body))
        except GenesisAPIError as e:
            message = (
                _series_refusal_message(client, item.uid, e)
                if e.status == 409
                else str(e)
            )
            _err(f"Failed at item {item.uid}: {message}")
    return updated


@app.command("delete")
def tasks_delete(
    uid: Optional[str] = typer.Argument(
        None,
        help="Task UID to delete. Omit when using --batch.",
    ),
    batch: Optional[str] = typer.Option(None, "--batch"),
    cancel_series: bool = typer.Option(
        False,
        "--cancel-series",
        help="Also cancel the task's recurrence series. The current "
             "occurrence and completed history remain.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Delete one task (or many via ``--batch``); optionally cancel its series."""
    if batch is not None and uid is not None:
        _err("Pass either a UID argument or --batch, not both.")
    if batch is None and uid is None:
        _err("Pass a UID argument, or --batch <file|-> for multiple tasks.")

    client = _resolve_client(cwd, host)
    if batch is not None:
        uids = _read_batch(batch)
        deleted = 0
        cancelled_series: list[str] = []
        for u in uids:
            series_uid = None
            if cancel_series:
                try:
                    existing = client.read_task(u)
                except GenesisAPIError as e:
                    _err(f"Failed at {u}: {e}")
                if existing is not None and existing.recurrence is not None:
                    series_uid = existing.recurrence.series_uid
            try:
                if cancel_series:
                    ok = client.delete_task(u, cancel_series=True)
                else:
                    ok = client.delete_task(u)
                if ok:
                    deleted += 1
                    if series_uid is not None:
                        cancelled_series.append(series_uid)
            except GenesisAPIError as e:
                _err(f"Failed at {u}: {e}")
        typer.echo(f"Deleted {deleted} of {len(uids)} tasks.")
        for series_uid in cancelled_series:
            typer.echo(f"Cancelled series {series_uid}.")
        return

    # The batch branch returns above; a single-item delete needs the UID.
    if uid is None:
        _err("Pass a UID argument, or --batch <file|-> for multiple tasks.")

    series_uid = None
    if cancel_series:
        try:
            existing = client.read_task(uid)
        except GenesisAPIError as e:
            _err(str(e))
        if existing is not None and existing.recurrence is not None:
            series_uid = existing.recurrence.series_uid
    try:
        if cancel_series:
            ok = client.delete_task(uid, cancel_series=True)
        else:
            ok = client.delete_task(uid)
    except GenesisAPIError as e:
        _err(str(e))
    if not ok:
        _err(f"Task {uid} not found.")
    if series_uid is not None:
        typer.echo(f"Deleted task {uid} and cancelled series {series_uid}.")
    else:
        typer.echo(f"Deleted task {uid}.")


@app.command("complete")
def tasks_complete(
    uid: Optional[str] = typer.Argument(
        None,
        help="Task UID to mark complete. Omit when using --batch.",
    ),
    batch: Optional[str] = typer.Option(
        None,
        "--batch",
        help=(
            "JSON file path, or '-' to read from stdin. The file/stdin "
            "must contain a JSON array. Each entry is either a UID "
            "string (e.g. [\"uid1\", \"uid2\"]) or an object with a "
            "'uid' field (e.g. [{\"uid\": \"uid1\"}]). "
            "Examples: --batch uids.json | --batch -"
        ),
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Mark a task (or batch of tasks) as completed.

    Shortcut for: tasks update <uid> --status completed

    Saves the agent a couple of turns: no need to look up the status
    enum or confirm the exact flag spelling. Equivalent in every other
    way (same auth, same output format, same error handling).

    Pass either a UID argument for one task, or --batch for many.
    The batch input accepts a JSON array of UID strings (preferred)
    or a JSON array of dicts each carrying a uid field (for
    consistency with `tasks update --batch`).
    """
    client = _resolve_client(cwd, host)

    if batch is not None and uid is not None:
        _err("Pass either a UID argument or --batch, not both.")
    if batch is None and uid is None:
        _err("Pass a UID argument, or --batch <file|-> for multiple tasks.")

    if batch is not None:
        items = _read_batch(batch)
        uids: list[str] = []
        for item in items:
            if isinstance(item, str):
                uids.append(item)
            elif isinstance(item, dict) and isinstance(item.get("uid"), str):
                uids.append(item["uid"])
            else:
                _err(
                    "Batch entry must be a UID string or a dict with a "
                    f"string 'uid' field; got {item!r}"
                )
        completed: list = []
        items = [TaskBatchItemIn(uid=u, status=Status.COMPLETED) for u in uids]
        completed = _apply_task_batch(client, items)
        if as_json:
            _print_or_json([t.model_dump(mode="json") for t in completed], True)
        else:
            typer.echo(f"Marked {len(completed)} of {len(uids)} tasks as completed.")
        return

    # Single-UID path.
    try:
        t = client.update_task(uid, TaskUpdateIn(status=Status.COMPLETED))
    except GenesisAPIError as e:
        _err(str(e))
    if as_json:
        _print_or_json(t.model_dump(mode="json"), True)
    else:
        typer.echo(f"Marked task {uid} as completed.")
