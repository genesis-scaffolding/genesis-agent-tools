"""Pure batch-spec → model translators for the task commands.

The functions here turn a JSON dict (from ``--batch``) into the pydantic
models the API client expects, and validate the recurrence payload. They
are pure: no client, no network, no printing — a bad spec raises
``ValueError`` and the command module turns that into the CLI's one-line
error.

Keeping them out of :mod:`my_extensions.genesis.commands.tasks` gives
the task group two small files instead of one 1100-line one, and makes
the payload rules testable on their own.
"""

from __future__ import annotations

from datetime import date as _date
from typing import Optional

from ..dates import parse_assigned_date, parse_user_datetime
from ..models import (
    RecurrenceAnchor,
    RecurrenceFrequency,
    RecurrenceIn,
    Status,
    TaskCreateIn,
    TaskUpdateIn,
)
from ..tags import validate_tags


#: The task field that must exist for each recurrence anchor.
RECURRENCE_ANCHOR_FLAGS: dict[str, str] = {
    "assigned_date": "--assigned-date",
    "hard_deadline": "--hard-deadline",
    "scheduled_start": "--scheduled-start",
}


def _build_recurrence_in(
    *,
    frequency: Optional[str],
    interval: Optional[int],
    anchor: Optional[str],
    count: Optional[int],
    end_date: Optional[_date],
) -> Optional[RecurrenceIn]:
    """Build the create-side recurrence payload and validate its values.

    Raises :class:`ValueError` with an agent-facing message. The single
    task path renders it through ``_err``; the batch path prefixes it
    with the failing item index.
    """
    requested = any(
        value is not None for value in (frequency, interval, anchor, count, end_date)
    )
    if not requested:
        return None
    if frequency is None or anchor is None:
        raise ValueError(
            "--recurrence-frequency and --recurrence-anchor must be given together."
        )
    if interval is not None and (
        not isinstance(interval, int) or isinstance(interval, bool) or interval < 1
    ):
        raise ValueError("--recurrence-interval must be an integer of at least 1.")
    if count is not None and (
        not isinstance(count, int)
        or isinstance(count, bool)
        or not 1 <= count <= 100
    ):
        raise ValueError("--recurrence-count must be an integer between 1 and 100.")
    if not isinstance(frequency, str):
        valid = ", ".join(item.value for item in RecurrenceFrequency)
        raise ValueError(
            f"Invalid recurrence frequency {frequency!r}. Valid: {valid}."
        )
    try:
        resolved_frequency = RecurrenceFrequency(frequency.lower())
    except ValueError:
        valid = ", ".join(item.value for item in RecurrenceFrequency)
        raise ValueError(
            f"Invalid recurrence frequency {frequency!r}. Valid: {valid}."
        ) from None
    if not isinstance(anchor, str):
        valid = ", ".join(item.value for item in RecurrenceAnchor)
        raise ValueError(
            f"Invalid recurrence anchor {anchor!r}. Valid: {valid}."
        )
    try:
        resolved_anchor = RecurrenceAnchor(anchor.lower())
    except ValueError:
        valid = ", ".join(item.value for item in RecurrenceAnchor)
        raise ValueError(
            f"Invalid recurrence anchor {anchor!r}. Valid: {valid}."
        ) from None
    return RecurrenceIn(
        frequency=resolved_frequency,
        interval=interval if interval is not None else 1,
        anchor=resolved_anchor,
        materialized_future_count=count,
        end_date=end_date,
    )


def _validate_recurrence_anchor(
    recurrence: RecurrenceIn,
    *,
    assigned_date: Optional[_date],
    hard_deadline,
    scheduled_start,
) -> None:
    """Require the selected anchor field to exist on the task."""
    anchor = recurrence.anchor.value
    present = {
        "assigned_date": assigned_date is not None,
        "hard_deadline": hard_deadline is not None,
        "scheduled_start": scheduled_start is not None,
    }
    if not present[anchor]:
        flag = RECURRENCE_ANCHOR_FLAGS[anchor]
        raise ValueError(
            f"--recurrence-anchor {anchor} needs {flag} on the task."
        )


def _parse_recurrence_end_date(value: str) -> _date:
    try:
        return _date.fromisoformat(value)
    except ValueError:
        raise ValueError(
            f"Invalid recurrence end date {value!r}; expected YYYY-MM-DD."
        ) from None


def _build_task_create_in(spec: dict) -> TaskCreateIn:
    """Translate a JSON dict (from --batch) into a TaskCreateIn.

    A batch spec carries recurrence in the nested wire shape::

        {"recurrence": {"frequency": "monthly", "interval": 1,
                        "anchor": "assigned_date", ...}}

    The anchor-field precondition is checked per item before any
    request is made for that item.
    """
    parsed_assigned_date = (
        parse_assigned_date(spec["assigned_date"])
        if spec.get("assigned_date")
        else None
    )
    parsed_hard_deadline = (
        parse_user_datetime(spec["hard_deadline"], end_of_day=True)
        if spec.get("hard_deadline")
        else None
    )
    parsed_scheduled_start = (
        parse_user_datetime(spec["scheduled_start"], end_of_day=False)
        if spec.get("scheduled_start")
        else None
    )
    # The tags are validated with the same rules the flag path uses, so
    # a batch cannot write a corrupt tag either.
    tags = list(spec.get("tags") or [])
    try:
        validate_tags(tags)
    except ValueError as e:
        raise ValueError(str(e)) from None
    recurrence_spec = spec.get("recurrence")
    recurrence = None
    if recurrence_spec is not None:
        if not isinstance(recurrence_spec, dict):
            raise ValueError("recurrence must be an object.")
        end_date = recurrence_spec.get("end_date")
        if isinstance(end_date, str):
            end_date = _parse_recurrence_end_date(end_date)
        elif end_date is not None and not isinstance(end_date, _date):
            raise ValueError("recurrence.end_date must be YYYY-MM-DD.")
        recurrence = _build_recurrence_in(
            frequency=recurrence_spec.get("frequency"),
            interval=recurrence_spec.get("interval"),
            anchor=recurrence_spec.get("anchor"),
            count=recurrence_spec.get("materialized_future_count"),
            end_date=end_date,
        )
        if recurrence is not None:
            _validate_recurrence_anchor(
                recurrence,
                assigned_date=parsed_assigned_date,
                hard_deadline=parsed_hard_deadline,
                scheduled_start=parsed_scheduled_start,
            )
    return TaskCreateIn(
        title=spec["title"],
        description=spec.get("description"),
        status=Status(spec["status"]) if "status" in spec else Status.NEEDS_ACTION,
        assigned_date=parsed_assigned_date,
        hard_deadline=parsed_hard_deadline,
        scheduled_start=parsed_scheduled_start,
        duration_minutes=spec.get("duration_minutes"),
        priority=spec.get("priority"),
        project_id=spec.get("project_id"),
        tags=tags,
        recurrence=recurrence,
    )


def _build_task_update_in(spec: dict) -> TaskUpdateIn:
    """Translate a JSON dict (from --batch) into a TaskUpdateIn.

    Only the keys the spec actually carries end up in the body: under
    the API's patch convention a null CLEARS the field, so an absent
    key must stay out of the body entirely.

    A ``null`` value in the spec means **not supplied**: it is skipped,
    exactly like an absent key. The spec's ``clear_*`` keys are the
    only way to clear a field — they are translated into an explicit
    null on the field they clear. A key that carries both a value and
    its clear key is rejected.

    ``tags`` is the whole tag list (a replace), and it is validated
    with the same rules the flag path uses.
    """
    for value_key, clear_key in (
        ("assigned_date", "clear_assigned_date"),
        ("scheduled_start", "clear_scheduled_start"),
        ("project_id", "clear_project_id"),
    ):
        if spec.get(clear_key) and spec.get(value_key) is not None:
            raise ValueError(
                f"{value_key} and {clear_key} cannot both be set."
            )

    payload: dict = {}

    title = spec.get("title")
    if title is not None:
        payload["title"] = title
    description = spec.get("description")
    if description is not None:
        payload["description"] = description
    status = spec.get("status")
    if status is not None:
        payload["status"] = Status(status)

    assigned_date = spec.get("assigned_date")
    if assigned_date is not None:
        payload["assigned_date"] = parse_assigned_date(assigned_date)
    elif spec.get("clear_assigned_date"):
        payload["assigned_date"] = None

    hard_deadline = spec.get("hard_deadline")
    if hard_deadline is not None:
        payload["hard_deadline"] = parse_user_datetime(
            hard_deadline, end_of_day=True
        )

    scheduled_start = spec.get("scheduled_start")
    if scheduled_start is not None:
        payload["scheduled_start"] = parse_user_datetime(
            scheduled_start, end_of_day=False
        )
    elif spec.get("clear_scheduled_start"):
        payload["scheduled_start"] = None

    duration_minutes = spec.get("duration_minutes")
    if duration_minutes is not None:
        payload["duration_minutes"] = duration_minutes
    priority = spec.get("priority")
    if priority is not None:
        payload["priority"] = priority
    project_id = spec.get("project_id")
    if project_id is not None:
        payload["project_id"] = project_id
    elif spec.get("clear_project_id"):
        payload["project_id"] = None

    # The tags are validated with the same rules the flag path uses, so
    # a batch cannot write a corrupt tag either.
    tags = spec.get("tags")
    if tags is not None:
        if not isinstance(tags, list):
            raise ValueError("tags must be a list of strings.")
        try:
            validate_tags(tags)
        except ValueError as e:
            raise ValueError(str(e)) from None
        payload["tags"] = list(tags)

    return TaskUpdateIn(**payload)
