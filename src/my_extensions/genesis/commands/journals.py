"""Typer sub-app for ``genesis journals ...``.

Command surface:

    genesis journals list [--type ...] [--project-id ...] [--task-id ...]
                          [--search-query ...] [--date-start ...] [--date-end ...]
                          [--sort-by ...] [--order ...] [--offset N] [--limit N]
                          [--json]
    genesis journals read <uid> | --type TYPE --date YYYY-MM-DD [--json]
    genesis journals create [--type ...] [--date ...] [--content ... | --content-file ...]
                            [--title ...] [--project-id ...] [--task-id ...]
                            | --batch <file|->
    genesis journals patch <uid> --old-str ... | --old-str-file ...
                           --new-str ... | --new-str-file ...
    genesis journals overwrite <uid> --content ... | --content-file ...
    genesis journals update-meta <uid> [--title ...] [--project-id ...]
                               [--clear-project-id] [--task-id ...] [--clear-task-id]
    genesis journals delete <uid>

All subcommands share ``--cwd`` and ``--host``. Errors exit non-zero with
one line on stderr and never expose a traceback for an ordinary API or
input error.

The sub-app is grafted onto the root app by
:mod:`my_extensions.genesis.cli`.
"""

from __future__ import annotations

from datetime import date as _date
from pathlib import Path
from typing import Optional

import typer

from .._cli_helpers import (
    DEFAULT_PAGE_SIZE,
    _err,
    _print_or_json,
    _read_batch,
    _read_required,
    _resolve_client,
    _resolve_entry_type,
)
from ..api.client import GenesisAPIError
from ..dates import (
    format_local_date,
    format_period_label,
    normalize_journal_date,
    parse_assigned_date,
)
from ..formatters import format_journal_line, pagination_footer
from ..models import JournalEntryCreateIn, JournalEntryUpdateIn


app = typer.Typer(help="Journal commands.")


# ---------------------------------------------------------------------------
# journals
# ---------------------------------------------------------------------------


@app.command("list")
def journals_list(
    type: Optional[str] = typer.Option(None, "--type", help="daily|briefing|weekly|monthly|yearly|project|task|misc"),
    project_id: Optional[str] = typer.Option(None, "--project-id"),
    task_id: Optional[str] = typer.Option(
        None, "--task-id",
        help="Only journal entries linked to this task uid (the task-type entries "
             "whose task_id points at it).",
    ),
    search_query: Optional[str] = typer.Option(None, "--search-query"),
    date_start: Optional[str] = typer.Option(None, "--date-start"),
    date_end: Optional[str] = typer.Option(None, "--date-end"),
    sort_by: Optional[str] = typer.Option(None, "--sort-by"),
    order: Optional[str] = typer.Option(None, "--order"),
    offset: int = typer.Option(0, "--offset", help="Pagination offset (default: 0)."),
    limit: int = typer.Option(DEFAULT_PAGE_SIZE, "--limit", help=f"Page size (default: {DEFAULT_PAGE_SIZE})."),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List journal entries."""
    client = _resolve_client(cwd, host)
    try:
        out = client.list_journals(
            type=type, project_id=project_id, task_id=task_id,
            search_query=search_query,
            date_start=date_start, date_end=date_end,
            sort_by=sort_by, order=order,
            offset=offset, limit=limit,
        )
    except GenesisAPIError as e:
        _err(str(e))

    if as_json:
        _print_or_json(
            {
                "items": [j.model_dump(mode="json") for j in out.items],
                "total": out.total,
                "offset": out.offset,
                "limit": out.limit,
            },
            True,
        )
        return

    if not out.items:
        typer.echo("No journals found.")
        return
    for j in out.items:
        typer.echo(format_journal_line(j))
    typer.echo(
        pagination_footer(
            len(out.items),
            out.total,
            out.offset,
            out.limit,
            filters={
                "type": type,
                "project_id": project_id,
                "task_id": task_id,
                "search_query": search_query,
                "date_start": date_start,
                "date_end": date_end,
                "sort_by": sort_by,
                "order": order,
            },
        )
    )


@app.command("read")
def journals_read(
    uid: Optional[str] = typer.Argument(
        None,
        help="Journal UID. Omit when looking up by --type and --date.",
    ),
    type: Optional[str] = typer.Option(
        None,
        "--type",
        help="daily|briefing|weekly|monthly|yearly. Look up the entry for this period instead of by UID.",
    ),
    date: Optional[str] = typer.Option(
        None,
        "--date",
        help="Any date in the target period (YYYY-MM-DD). The CLI normalises "
             "to the period anchor (Monday / 1st / Jan 1) before lookup. "
             "Required when --type is set.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Read one journal entry by UID or by period anchor.

    Examples:

        genesis journals read abc-123                  # by UID
        genesis journals read --type weekly --date 2026-01-15
        genesis journals read --type daily  --date 2026-01-15

    The period form replaces the older "list weeklies, parse the UID,
    read it" dance. The agent picks any date in the period; the CLI
    resolves the anchor (Monday for weeklies, 1st for monthly, Jan 1
    for yearly) and surfaces the matching entry, or a clean error with
    a hint to create one.

    ``project``, ``task`` and ``misc`` entries have no period anchor;
    pass the UID for those, or use ``journals list``.
    """
    # Mutual-exclusion validation. Exactly one of the two lookup forms.
    if uid is not None and (type is not None or date is not None):
        _err("Pass either a UID argument or --type+--date, not both.")
    if uid is None and (type is None or date is None):
        _err(
            "Pass a UID argument, or --type daily|briefing|weekly|monthly|yearly "
            "with --date YYYY-MM-DD."
        )
    if type is not None and type not in ("daily", "briefing", "weekly", "monthly", "yearly"):
        _err(
            "Period lookup requires --type daily|briefing|weekly|monthly|yearly "
            f"(got {type!r}); project/task/misc have no anchor — pass a UID or "
            "use `journals list`."
        )

    client = _resolve_client(cwd, host)

    if uid is not None:
        try:
            j = client.read_journal(uid)
        except GenesisAPIError as e:
            _err(str(e))
        if j is None:
            _err(f"Journal {uid} not found.")
    else:
        # Period-anchor lookup. Normalise the user-supplied date first so
        # the agent can type any day in the period (e.g. Wednesday for a
        # weekly) and still land on the right Monday.
        anchor = normalize_journal_date(type, date)
        try:
            out = client.list_journals(
                type=type, date_start=anchor, date_end=anchor, limit=1
            )
        except GenesisAPIError as e:
            _err(str(e))
        if not out.items:
            label = format_period_label(type, _date.fromisoformat(anchor))
            _err(
                f"No {type} journal for {label} exists. "
                f"Run `genesis journals create --type {type} --date {date} "
                f"--content \"...\"` to make one."
            )
        j = out.items[0]

    if as_json:
        _print_or_json(j.model_dump(mode="json"), True)
        return
    label = format_period_label(j.type.value, j.reference_date, fallback_date=j.date)
    header = f"# Journal {j.uid} ({j.type.value}, {label})"
    if j.title:
        header += f": {j.title}"
    # One newline after the identity header: after stripping the single
    # header line, stdout must be byte-identical with the stored content
    # (no injected blank line, no trailer).
    body = f"{header}\n{j.content}"
    # The task link is carried by ``--json`` (``task_id``) and by the
    # ``[task: <uid>]`` suffix in ``journals list``; it is not re-printed
    # here, so the output stays byte-perfect after stripping the header.
    # nl=False: a trailing newline already in the content is the only one
    # (a second would not round-trip through ``patch --old-file``).
    typer.echo(body, nl=False)


@app.command("create")
def journals_create(
    type: Optional[str] = typer.Option(
        None, "--type",
        help="daily|briefing|weekly|monthly|yearly|project|task|misc. Required unless --batch is used.",
    ),
    date: Optional[str] = typer.Option(
        None, "--date",
        help="YYYY-MM-DD. Defaults to today (local time) when omitted. For periodic "
             "types the CLI normalises to the period anchor before sending.",
    ),
    content: Optional[str] = typer.Option(
        None, "--content",
        help="Markdown body. Required unless --batch is used. "
             "Conflicts with --content-file.",
    ),
    content_file: Optional[Path] = typer.Option(
        None, "--content-file",
        help="Path to a file holding the markdown body ('-' = stdin). "
             "Conflicts with --content.",
    ),
    title: Optional[str] = typer.Option(None, "--title"),
    project_id: Optional[str] = typer.Option(None, "--project-id"),
    task_id: Optional[str] = typer.Option(
        None, "--task-id",
        help="Link the entry to this task uid. Only accepted with --type task.",
    ),
    batch: Optional[str] = typer.Option(
        None, "--batch",
        help="JSON array of journal specs (file or '-'). Each spec is an object with "
             "type/date/content (and optional title, project_id, task_id). Useful for "
             "seeding a month of weekly anchors in one call.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Create one journal entry (or many via --batch).

    ``--date`` is optional on the single-item path: it defaults to today
    (local time), and periodic types are normalised to their period
    anchor (weekly → Monday, monthly → the 1st, yearly → Jan 1) before
    the entry is sent.

    **Task-linked journals.** A journal entry can belong to a task: it
    is the running record of work, notes, decisions and information
    attached to that task. Such an entry is a ``task``-type journal
    created with ``--task-id <uid>`` — the link is in the data, so the
    task's description does not have to carry the journal id by hand.
    ``--task-id`` is only accepted together with ``--type task``; the
    CLI rejects it otherwise instead of letting the server answer with
    a 422. Several task journals may hang off one task (each one adds
    a record); there is no duplicate check for the task type.

    Periodic types reject duplicates at the normalized date. The single
    call path runs the duplicate precheck upfront and aborts with a
    pointer to the existing entry. The batch path runs the check
    per-item so a single bad spec doesn't poison the whole call; the
    CLI stops on the first duplicate and prints the conflicting UID so
    the agent can resolve it before retrying.
    """
    client = _resolve_client(cwd, host)

    if batch is not None:
        if (
            type is not None
            or date is not None
            or content is not None
            or content_file is not None
        ):
            _err("Pass either --type/--date/--content OR --batch, not both.")
        specs = _read_batch(batch)
        created: list = []
        for idx, spec in enumerate(specs):
            if not isinstance(spec, dict):
                _err(f"Batch entry {idx} must be a JSON object, got {spec.__class__.__name__}.")
            try:
                body = _build_journal_create_in(spec)
            except ValueError as e:
                _err(f"Batch entry {idx}: {e}")
            # Per-item duplicate check. We abort on first hit so the
            # agent gets a single, actionable error per call.
            if body.type.value in ("daily", "weekly", "monthly", "yearly"):
                anchor = normalize_journal_date(body.type.value, body.date.isoformat())
                try:
                    existing = client.list_journals(
                        type=body.type.value, date_start=anchor, date_end=anchor
                    )
                except GenesisAPIError as e:
                    _err(f"Failed at item {idx}: {e}")
                if existing.items:
                    _err(
                        f"Batch item {idx}: a {body.type.value} journal for {anchor} "
                        f"already exists (ID: {existing.items[0].uid}). Resolve before retrying."
                    )
            try:
                j = client.create_journal(body)
            except GenesisAPIError as e:
                _err(f"Failed at item {idx}: {e}")
            created.append(j)
        if as_json:
            _print_or_json([j.model_dump(mode="json") for j in created], True)
        else:
            typer.echo(f"Created {len(created)} journals.")
            for j in created:
                label = format_period_label(
                    j.type.value, j.reference_date, fallback_date=j.date
                )
                typer.echo(f"  [{j.uid}] {j.type.value} for {label}")
        return

    if type is None or (content is None and content_file is None):
        _err(
            "--type and --content are required when not using --batch "
            "(--content-file is accepted in place of --content). "
            "--date defaults to today."
        )
    body_content = _read_required(
        content, content_file,
        flag_name="--content", file_name="--content-file",
    )

    entry_type = _resolve_entry_type(type)
    # The task link lives on a task-type journal. The wire would accept
    # ``task_id`` on any type, but the CLI is deliberately stricter: the
    # rule is the skill's rule, and an actionable message beats a 422.
    if task_id is not None and entry_type.value != "task":
        _err(
            f"--task-id requires --type task (got '{entry_type.value}'). "
            "A journal entry belongs to a task through a task-type journal."
        )
    # An omitted ``--date`` means today (local time). The normalisation
    # below turns it into today's anchor for the type: weekly → this
    # Monday, monthly → the 1st, yearly → Jan 1, the rest → today.
    if date is None:
        date = format_local_date()
    normalized = normalize_journal_date(entry_type.value, date)

    # Duplicate detection for periodic types.
    if entry_type.value in ("daily", "weekly", "monthly", "yearly"):
        try:
            existing = client.list_journals(type=entry_type.value, date_start=normalized, date_end=normalized)
        except GenesisAPIError as e:
            _err(str(e))
        if existing.items:
            existing_id = existing.items[0].uid
            _err(
                f"A {entry_type.value} journal for {normalized} already exists (ID: {existing_id}). "
                f"Edit it with `genesis journals patch {existing_id}` or "
                f"`genesis journals overwrite {existing_id}`, or update its metadata "
                f"with `genesis journals update-meta {existing_id}`. To relocate the "
                f"entry to a different period, delete it with "
                f"`genesis journals delete {existing_id}` and create a new one — "
                f"PATCH no longer accepts date changes."
            )

    body = JournalEntryCreateIn(
        type=entry_type,
        date=parse_assigned_date(normalized),
        content=body_content,
        title=title or f"{entry_type.value.capitalize()} - {normalized}",
        project_id=project_id,
        task_id=task_id,
    )
    try:
        j = client.create_journal(body)
    except GenesisAPIError as e:
        _err(str(e))
    if as_json:
        _print_or_json(j.model_dump(mode="json"), True)
    else:
        label = format_period_label(
            j.type.value, j.reference_date, fallback_date=j.date
        )
        typer.echo(f"Created {j.type.value} journal [{j.uid}] for {label}.")


def _build_journal_create_in(spec: dict) -> JournalEntryCreateIn:
    """Translate a JSON dict (from --batch) into a JournalEntryCreateIn.

    Mirrors :func:`_build_task_create_in` in shape so the agent sees a
    consistent batch contract across commands. ``type`` is required;
    ``date``, ``content``, ``title``, ``project_id``, and ``task_id``
    are optional in the spec but the per-item duplicate precheck will
    reject anything that lacks an anchor date for periodic types.

    A spec may carry ``task_id`` — the link to the task the entry
    belongs to. Same rule as the single-item path: ``task_id`` is only
    accepted on a ``task``-type spec. The violation raises
    ``ValueError``, which the caller reports as a per-item batch error.
    """
    if "type" not in spec:
        raise ValueError("Batch entry must include a 'type' field.")
    if "date" not in spec:
        raise ValueError("Batch entry must include a 'date' field (YYYY-MM-DD).")
    if "content" not in spec:
        raise ValueError("Batch entry must include a 'content' field.")
    entry_type = _resolve_entry_type(spec["type"])
    task_id = spec.get("task_id")
    if task_id is not None and entry_type.value != "task":
        raise ValueError(
            f"task_id requires type 'task' (got '{entry_type.value}'). "
            "A journal entry belongs to a task through a task-type journal."
        )
    return JournalEntryCreateIn(
        type=entry_type,
        date=parse_assigned_date(spec["date"]),
        content=spec["content"],
        title=spec.get("title"),
        project_id=spec.get("project_id"),
        task_id=task_id,
    )


@app.command("patch")
def journals_patch(
    uid: str = typer.Argument(...),
    old_str: Optional[str] = typer.Option(
        None, "--old-str", help="Text to replace. Conflicts with --old-str-file."
    ),
    old_str_file: Optional[Path] = typer.Option(
        None, "--old-str-file",
        help="Path to a file holding the text to replace ('-' = stdin). "
             "Conflicts with --old-str.",
    ),
    new_str: Optional[str] = typer.Option(
        None, "--new-str", help="Replacement text. Conflicts with --new-str-file."
    ),
    new_str_file: Optional[Path] = typer.Option(
        None, "--new-str-file",
        help="Path to a file holding the replacement text ('-' = stdin). "
             "Conflicts with --new-str.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Surgical edit: replace ``old_str`` with ``new_str`` (must appear exactly once)."""
    old_text = _read_required(
        old_str, old_str_file,
        flag_name="--old-str", file_name="--old-str-file",
    )
    new_text = _read_required(
        new_str, new_str_file,
        flag_name="--new-str", file_name="--new-str-file",
    )
    client = _resolve_client(cwd, host)
    try:
        j = client.read_journal(uid)
    except GenesisAPIError as e:
        _err(str(e))
    if j is None:
        _err(f"Journal {uid} not found.")

    occurrences = j.content.count(old_text)
    if occurrences == 0:
        _err(f"old_str not found in journal {uid}.")
    if occurrences > 1:
        _err(
            f"old_str appears {occurrences} times in journal {uid}; "
            "must be unique. Refine old_str or use `overwrite`."
        )

    new_content = j.content.replace(old_text, new_text, 1)
    updates = JournalEntryUpdateIn(content=new_content)
    try:
        client.update_journal(uid, updates)
    except GenesisAPIError as e:
        _err(str(e))
    typer.echo(f"Journal {uid} patched successfully.")


@app.command("overwrite")
def journals_overwrite(
    uid: str = typer.Argument(...),
    content: Optional[str] = typer.Option(
        None, "--content", help="New content. Conflicts with --content-file."
    ),
    content_file: Optional[Path] = typer.Option(
        None, "--content-file",
        help="Path to a file holding the new content ('-' = stdin). "
             "Conflicts with --content.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Overwrite a journal's full content."""
    body = _read_required(
        content, content_file,
        flag_name="--content", file_name="--content-file",
    )
    client = _resolve_client(cwd, host)
    updates = JournalEntryUpdateIn(content=body)
    try:
        client.update_journal(uid, updates)
    except GenesisAPIError as e:
        _err(str(e))
    typer.echo(f"Journal {uid} overwritten.")


@app.command("update-meta")
def journals_update_meta(
    uid: str = typer.Argument(...),
    title: Optional[str] = typer.Option(None, "--title"),
    project_id: Optional[str] = typer.Option(None, "--project-id"),
    clear_project_id: bool = typer.Option(False, "--clear-project-id"),
    task_id: Optional[str] = typer.Option(
        None, "--task-id",
        help="Link the entry to this task uid. Task-type entries only.",
    ),
    clear_task_id: bool = typer.Option(
        False, "--clear-task-id",
        help="Remove the task link. Task-type entries only.",
    ),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Update metadata fields (title, project, task) without touching content.

    The journal's ``date`` and ``reference_date`` are creation-time only —
    PATCH no longer accepts either. To relocate a periodic entry to a
    different period (e.g. a weekly filed under the wrong Monday),
    delete the entry and create a new one.

    ``--task-id`` / ``--clear-task-id`` re-point and remove the link to
    the task the entry belongs to. They apply to **task-type entries
    only** — the CLI checks the entry's type first and refuses the
    change on any other type.
    """
    if task_id is not None and clear_task_id:
        _err("Pass either --task-id or --clear-task-id, not both.")
    client = _resolve_client(cwd, host)
    # Only the fields the user supplied: under the API's patch
    # convention a null in the body CLEARS the field, so an unset field
    # must stay out of the body entirely. A deliberate clear is an
    # explicit null on the field.
    update_kwargs: dict = {}
    if title is not None:
        update_kwargs["title"] = title
    if project_id is not None:
        update_kwargs["project_id"] = project_id
    elif clear_project_id:
        update_kwargs["project_id"] = None
    if task_id is not None or clear_task_id:
        # Only a task-type entry carries a task link. The type check
        # needs one extra GET; it happens only when a task flag is
        # passed, so a plain --title update keeps its one-call shape.
        try:
            j = client.read_journal(uid)
        except GenesisAPIError as e:
            _err(str(e))
        if j is None:
            _err(f"Journal {uid} not found.")
        if j.type.value != "task":
            _err(
                f"Journal {uid} is a '{j.type.value}' entry; --task-id / "
                "--clear-task-id apply only to task-type journals."
            )
        if task_id is not None:
            update_kwargs["task_id"] = task_id
        else:
            update_kwargs["task_id"] = None
    updates = JournalEntryUpdateIn(**update_kwargs)
    try:
        client.update_journal(uid, updates)
    except GenesisAPIError as e:
        _err(str(e))
    typer.echo(f"Journal {uid} metadata updated.")


@app.command("delete")
def journals_delete(
    uid: str = typer.Argument(...),
    host: Optional[str] = typer.Option(None, "--host"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Delete a journal entry."""
    client = _resolve_client(cwd, host)
    try:
        ok = client.delete_journal(uid)
    except GenesisAPIError as e:
        _err(str(e))
    if not ok:
        _err(f"Journal {uid} not found.")
    typer.echo(f"Deleted journal {uid}.")


