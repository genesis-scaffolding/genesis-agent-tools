"""Pydantic models matching the genesis productivity REST API.

The wire shape is taken from the FastAPI ``/api/v1/openapi.json``
endpoint. Two
intentional differences from the old TS extension:

1. Identifiers are string ``uid`` (UUID-style), not integer ``id``.
2. The status enum has 4 values (``needs-action``, ``in-progress``,
   ``completed``, ``canceled``) instead of the old 5 — ``backlog`` and
   ``todo`` collapsed into ``needs-action``.
3. Journal entry types use ``misc`` instead of ``general``.
4. Journal entries carry an optional ``task_id`` link, and the entry type
   enum has a ``task`` value: a ``task``-type entry is a record attached
   to one task (the running record of work attached to it), and
   ``task_id`` is the structural link to that task.
"""

from datetime import date, datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class Status(str, Enum):
    """Task / project / time_log status."""

    NEEDS_ACTION = "needs-action"
    IN_PROGRESS = "in-progress"
    COMPLETED = "completed"
    CANCELED = "canceled"


class EntryType(str, Enum):
    """Journal entry type."""

    DAILY = "daily"
    BRIEFING = "briefing"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    YEARLY = "yearly"
    PROJECT = "project"
    TASK = "task"
    MISC = "misc"


class TimeLogMode(str, Enum):
    """Time log mode (countdown vs countup)."""

    COUNTDOWN = "countdown"
    COUNTUP = "countup"


class TimeLogCategory(str, Enum):
    """Coarse tag for what kind of time a session represents.

    Wire-stable: values appear in iCal as ``X-CATEGORY`` and in the API
    as JSON strings. Adding a new category is a breaking change to both
    surfaces.

    ``OTHER`` is the explicit default for sessions the user hasn't
    bothered to classify — it's a tag, not a "missing data" marker.
    Sessions tagged ``other`` should be displayed normally; never
    silently dropped or hidden.

    Ten values: the scorecard feature (server PR #20, 2026-12-11)
    widened the set from the original five. Keep in sync with the
    server's ``TimeLogCategory``.
    """

    WORK = "work"
    LEARNING = "learning"
    WORKOUT = "workout"
    FAMILY = "family"
    PERSONAL = "personal"
    HOUSEWORK = "housework"
    BREAK = "break"
    SLEEP = "sleep"
    PLAY = "play"
    OTHER = "other"


# ---------------------------------------------------------------------------
# Tasks / recurrence series
# ---------------------------------------------------------------------------


class RecurrenceFrequency(str, Enum):
    """How often a recurrence series repeats."""

    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    YEARLY = "yearly"


class RecurrenceAnchor(str, Enum):
    """The task field whose value anchors a recurrence series."""

    ASSIGNED_DATE = "assigned_date"
    HARD_DEADLINE = "hard_deadline"
    SCHEDULED_START = "scheduled_start"


class RecurrenceIn(BaseModel):
    """Recurrence payload accepted by ``POST /productivity/tasks``.

    The selected anchor field must exist on the task. When
    ``materialized_future_count`` is omitted the server resolves the
    per-user global default.
    """

    frequency: RecurrenceFrequency
    interval: int = Field(default=1, ge=1)
    anchor: RecurrenceAnchor
    materialized_future_count: Optional[int] = Field(default=None, ge=1, le=100)
    end_date: Optional[date] = None


class TaskRecurrenceOut(BaseModel):
    """Recurrence metadata carried by one materialized occurrence."""

    series_uid: str
    frequency: RecurrenceFrequency
    interval: int
    anchor: RecurrenceAnchor
    start_date: date
    end_date: Optional[date] = None
    occurrence_date: Optional[date] = None
    recurrence_index: Optional[int] = None
    materialized_future_count: int
    active: bool
    role: str


class _TaskFields(BaseModel):
    """Common task fields shared by create / out shapes."""

    title: str = Field(..., description="Short label for the task.")
    description: Optional[str] = Field(default=None, description="Markdown body.")
    status: Status = Field(
        default=Status.NEEDS_ACTION,
        description="One of needs-action (default), in-progress, completed, canceled.",
    )
    assigned_date: Optional[date] = Field(
        default=None,
        description="Floating YYYY-MM-DD. The day planned to work on it.",
    )
    hard_deadline: Optional[datetime] = Field(
        default=None,
        description="UTC ISO 8601. Firm delivery date. Accepts date-only as end-of-day in local TZ.",
    )
    scheduled_start: Optional[datetime] = Field(
        default=None,
        description="UTC ISO 8601. Appointment time. Accepts date-only as start-of-day in local TZ.",
    )
    duration_minutes: Optional[int] = Field(default=None, ge=0)
    priority: Optional[int] = None
    project_id: Optional[str] = Field(default=None, description="Single project link.")
    tags: list[str] = Field(
        default_factory=list,
        description="Free-form tags. A backlog state rides as the tag 'state:<state>'.",
    )


class TaskCreateIn(_TaskFields):
    """Body for ``POST /productivity/tasks``."""

    recurrence: Optional[RecurrenceIn] = None


class TaskUpdateIn(BaseModel):
    """Body for ``PATCH /productivity/tasks/{uid}``. All fields optional.

    Only the fields the user supplied are set, so ``exclude_unset``
    keeps "not supplied" distinct from "supplied as null". A ``null``
    on a field is a deliberate clear (the API's patch convention:
    a null in the body clears the field).

    ``tags`` is a whole-list replace: the list in the body replaces
    the task's tags. An empty list clears them.
    """

    model_config = ConfigDict(extra="forbid")

    title: Optional[str] = None
    description: Optional[str] = None
    status: Status | None = None
    assigned_date: Optional[date] = None
    hard_deadline: Optional[datetime] = None
    scheduled_start: Optional[datetime] = None
    duration_minutes: Optional[int] = None
    priority: Optional[int] = None
    project_id: Optional[str] = None
    tags: Optional[list[str]] = Field(
        default=None,
        description="The whole tag list (a replace). An empty list clears the tags.",
    )


class TaskOut(_TaskFields):
    """Response from ``GET /productivity/tasks/{uid}`` and list endpoints."""

    uid: str
    completed_at: Optional[datetime] = None
    created: Optional[datetime] = None
    modified: Optional[datetime] = None
    recurrence: Optional[TaskRecurrenceOut] = None


class TaskBatchItemIn(TaskUpdateIn):
    """One task update inside a batch request.

    The fields are the ones of a single task update; ``uid`` names the
    task to update.
    """

    uid: str


class TaskBatchErrorOut(BaseModel):
    """One failed item of a batch request."""

    uid: str
    detail: str


class TaskBatchUpdateOut(BaseModel):
    """The outcome of a batch of task updates.

    ``items`` holds the tasks that were updated; ``errors`` holds the
    item that stopped the batch (at most one).
    """

    items: list[TaskOut]
    errors: list[TaskBatchErrorOut]


class TaskListOut(BaseModel):
    items: list[TaskOut]
    total: int
    offset: int
    limit: int


# ---------------------------------------------------------------------------
# Recurrence series
# ---------------------------------------------------------------------------


class SeriesFutureOccurrenceOut(BaseModel):
    """One materialized future occurrence of a series."""

    uid: str
    index: int
    occurrence_date: Optional[date] = None


class RecurrenceTemplateOut(BaseModel):
    """The content/schedule template of a recurrence series."""

    title: str
    description: Optional[str] = None
    project_id: Optional[str] = None
    priority: Optional[int] = None
    scheduled_duration: Optional[int] = None
    deadline_local_time: Optional[str] = None
    scheduled_local_time: Optional[str] = None
    assigned_offset_days: Optional[int] = None
    deadline_offset_days: Optional[int] = None
    scheduled_offset_days: Optional[int] = None


class RecurrenceSeriesOut(BaseModel):
    """Inspection state returned by ``GET /productivity/recurrences/{uid}``."""

    uid: str
    frequency: RecurrenceFrequency
    interval: int
    anchor: RecurrenceAnchor
    start_date: date
    end_date: Optional[date] = None
    materialized_future_count: int
    active: bool
    stop_reason: Optional[str] = None
    current_task_uid: Optional[str] = None
    next_occurrence_date: Optional[date] = None
    future_occurrences: list[SeriesFutureOccurrenceOut]
    template: RecurrenceTemplateOut


class RecurrenceSeriesSummaryOut(BaseModel):
    """One row of ``GET /productivity/recurrences``."""

    uid: str
    title: str
    project_id: Optional[str] = None
    frequency: RecurrenceFrequency
    interval: int
    anchor: RecurrenceAnchor
    start_date: date
    end_date: Optional[date] = None
    materialized_future_count: int
    active: bool
    stop_reason: Optional[str] = None
    status: str
    current_task_uid: Optional[str] = None
    current_occurrence_date: Optional[date] = None
    next_occurrence_date: Optional[date] = None
    open_occurrence_count: int
    history_count: int
    created: Optional[datetime] = None
    modified: Optional[datetime] = None


class RecurrenceSeriesListOut(BaseModel):
    """The complete recurrence-series discovery response."""

    items: list[RecurrenceSeriesSummaryOut]
    total: int


class RecurrenceSeriesUpdateIn(BaseModel):
    """Body of ``PATCH /productivity/recurrences/{series_uid}``.

    Every field is optional. The CLI builds this model with only the
    fields the user supplied so ``exclude_unset`` preserves the
    distinction between "not supplied" and an explicit clear.

    A deliberate clear is an explicit ``None``: ``end_date=None``
    clears the series end date.
    """

    model_config = ConfigDict(extra="forbid")

    frequency: Optional[RecurrenceFrequency] = None
    interval: Optional[int] = Field(default=None, ge=1)
    anchor: Optional[RecurrenceAnchor] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    title: Optional[str] = None
    description: Optional[str] = None
    project_id: Optional[str] = None
    priority: Optional[int] = None
    duration_minutes: Optional[int] = None
    materialized_future_count: Optional[int] = Field(default=None, ge=1, le=100)


class RecurrenceSeriesUpdateOut(BaseModel):
    """Result of a recurrence-series edit."""

    series_uid: str
    active: bool
    end_date: Optional[date] = None
    materialized_future_count: int
    current_task_uid: Optional[str] = None
    next_occurrence_date: Optional[date] = None
    updated_task_uids: list[str]
    created_task_uids: list[str]
    canceled_task_uids: list[str]


class CancelSeriesOut(BaseModel):
    """Result of cancelling a recurrence series."""

    series_uid: str
    canceled_uids: list[str]
    active: bool


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------


class _ProjectFields(BaseModel):
    name: str
    description: Optional[str] = None
    status: Status = Status.NEEDS_ACTION
    start_date: Optional[date] = Field(default=None, description="Floating YYYY-MM-DD.")
    deadline: Optional[date] = Field(default=None, description="Floating YYYY-MM-DD.")
    tags: list[str] = Field(
        default_factory=list,
        description="Free-form tags. A backlog kind rides as the tag of the same name.",
    )


class BacklogSpec(BaseModel):
    """The backlog designation of a project (ADR-048).

    ``type`` is the free-form kind of the backlog (``se``, ``cc``,
    ``oss``). ``states`` are the bare state names the pipeline's tasks
    may carry: a task's state rides as the tag ``state:<state>``, and
    the project's list holds the bare name (``planned``).
    """

    type: str = Field(..., description="The free-form kind of backlog, e.g. 'se'.")
    states: list[str] = Field(
        default_factory=list,
        description="The allowed states (phases), bare names.",
    )


class ProjectCreateIn(_ProjectFields):
    backlog: Optional[BacklogSpec] = Field(
        default=None,
        description="The backlog designation. Absent means no designation.",
    )


class ProjectUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = None
    description: Optional[str] = None
    status: Status | None = None
    start_date: Optional[date] = None
    deadline: Optional[date] = None
    tags: Optional[list[str]] = Field(
        default=None,
        description="The whole tag list (a replace). An empty list clears the tags.",
    )
    backlog: Optional[BacklogSpec] = Field(
        default=None,
        description="The backlog designation. An explicit null clears it.",
    )


class ProjectOut(_ProjectFields):
    uid: str
    backlog: Optional[BacklogSpec] = None
    created: Optional[datetime] = None
    modified: Optional[datetime] = None


class ProjectListOut(BaseModel):
    items: list[ProjectOut]
    total: int
    offset: int
    limit: int


# ---------------------------------------------------------------------------
# Activity events (ADR-048)
# ---------------------------------------------------------------------------


class ActivityEventKind(str, Enum):
    """The kind of one activity event.

    ``created`` and ``status_changed`` are recorded by the system; a
    caller appends ``progress`` and ``note`` records.
    """

    CREATED = "created"
    STATUS_CHANGED = "status_changed"
    PROGRESS = "progress"
    NOTE = "note"


class ActivityEventAppendKind(str, Enum):
    """The kinds a caller may append.

    The lifecycle kinds are the system's, so the CLI offers only the
    two a caller writes.
    """

    PROGRESS = "progress"
    NOTE = "note"


class ActivityEvent(BaseModel):
    """One activity event.

    The event log of a task or a project: what happened to it, in
    order. Append-only — there is no update and no delete.
    """

    uid: str
    kind: ActivityEventKind
    text: str
    task_id: Optional[str] = None
    project_id: Optional[str] = None
    occurred_at: datetime
    created: Optional[datetime] = None


class ActivityEventListOut(BaseModel):
    """The collection envelope of the activity event list."""

    items: list[ActivityEvent]
    total: int
    offset: int
    limit: int


# ---------------------------------------------------------------------------
# Contacts
# ---------------------------------------------------------------------------


class ContactCreateIn(BaseModel):
    """Body for POST /productivity/contacts. ``name`` is the only required
    field; multi-value fields default to empty lists."""

    name: str
    given_name: Optional[str] = None
    family_name: Optional[str] = None
    additional_names: list[str] = Field(default_factory=list)
    name_prefix: Optional[str] = None
    name_suffix: Optional[str] = None
    nickname: Optional[str] = None
    organization: Optional[str] = None
    title: Optional[str] = None
    emails: list[str] = Field(default_factory=list)
    phones: list[str] = Field(default_factory=list)
    urls: list[str] = Field(default_factory=list)
    addresses: list[str] = Field(default_factory=list)
    note: Optional[str] = None
    birthday: Optional[date] = None


class ContactUpdateIn(BaseModel):
    """Body for PATCH /productivity/contacts/{uid}. All fields optional.

    Multi-value fields are replaced wholesale when supplied. A nullable
    scalar is cleared by an explicit ``None`` (the API's patch
    convention: a null in the body clears the field).
    """

    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = None
    given_name: Optional[str] = None
    family_name: Optional[str] = None
    additional_names: Optional[list[str]] = None
    name_prefix: Optional[str] = None
    name_suffix: Optional[str] = None
    nickname: Optional[str] = None
    organization: Optional[str] = None
    title: Optional[str] = None
    emails: Optional[list[str]] = None
    phones: Optional[list[str]] = None
    urls: Optional[list[str]] = None
    addresses: Optional[list[str]] = None
    note: Optional[str] = None
    birthday: Optional[date] = None


class ContactOut(BaseModel):
    """Wire model for a contact. Field names match the entity."""

    uid: str
    name: str
    given_name: Optional[str] = None
    family_name: Optional[str] = None
    additional_names: list[str] = Field(default_factory=list)
    name_prefix: Optional[str] = None
    name_suffix: Optional[str] = None
    nickname: Optional[str] = None
    organization: Optional[str] = None
    title: Optional[str] = None
    emails: list[str] = Field(default_factory=list)
    phones: list[str] = Field(default_factory=list)
    urls: list[str] = Field(default_factory=list)
    addresses: list[str] = Field(default_factory=list)
    note: Optional[str] = None
    birthday: Optional[date] = None
    created: Optional[datetime] = None
    modified: Optional[datetime] = None


class ContactListOut(BaseModel):
    items: list[ContactOut]
    total: int
    offset: int
    limit: int


# ---------------------------------------------------------------------------
# Journals
# ---------------------------------------------------------------------------


class JournalEntryCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: EntryType
    date: date
    title: Optional[str] = None
    content: str
    project_id: Optional[str] = None
    task_id: Optional[str] = None


class JournalEntryUpdateIn(BaseModel):
    """Body of ``PATCH /productivity/journals/{uid}``.

    Only the fields the user supplied are set. A ``null`` on
    ``project_id`` / ``task_id`` is a deliberate clear (the API's patch
    convention: a null in the body clears the field).
    """

    model_config = ConfigDict(extra="forbid")

    title: Optional[str] = None
    content: Optional[str] = None
    project_id: Optional[str] = None
    task_id: Optional[str] = None


class JournalEntryOut(BaseModel):
    uid: str
    type: EntryType
    date: date
    reference_date: Optional[date] = None
    title: Optional[str] = None
    content: str
    project_id: Optional[str] = None
    task_id: Optional[str] = None
    created: Optional[datetime] = None
    modified: Optional[datetime] = None


class JournalListOut(BaseModel):
    items: list[JournalEntryOut]
    total: int
    offset: int
    limit: int


# ---------------------------------------------------------------------------
# Time logs (read-only; system-tracked)
# ---------------------------------------------------------------------------


class TimeLogEntryOut(BaseModel):
    uid: str
    label: str
    start: datetime
    due: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    status: Status
    mode: TimeLogMode
    task_id: Optional[str] = None
    description: Optional[str] = None
    created: Optional[datetime] = None
    modified: Optional[datetime] = None
    category: TimeLogCategory = TimeLogCategory.OTHER


class TimeLogListOut(BaseModel):
    items: list[TimeLogEntryOut]
    total: int
    offset: int
    limit: int


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------


class StatisticsPeriod(str, Enum):
    """Period selector for the statistics rollup.

    Mirrors the wire-side enum on ``GET /productivity/statistics``. The
    endpoint exposes four named windows; ``all-time`` is unbounded and
    the others are anchored on the current week/month/30 days. Keeping
    the same names on the wire and in the CLI means an agent can pass
    any of these through ``--period`` on either ``genesis stats`` or
    ``genesis overview --stats-period`` and they reach the server
    unchanged.
    """

    THIS_WEEK = "this-week"
    THIS_MONTH = "this-month"
    LAST_30_DAYS = "last-30-days"
    ALL_TIME = "all-time"


class Kpis(BaseModel):
    """Headline metrics for the period.

    ``total_minutes`` / ``avg_minutes`` are in minutes (server-side swap
    from the previous seconds-based fields). ``avg_minutes`` is
    per-session (total / session_count), not per-day.

    ``tasks_touched`` counts distinct tasks linked to at least one
    completed session in the window — it can be 0 when sessions are
    free-form (no task_id on the time_log entry).

    ``minutes_by_category`` always carries all ten category keys
    (server returns the full set even when some are zero). Use this
    dict for the per-category KPI breakdown; use ``by_category`` (the
    top-level array) for the by-category table.

    Note: the per-task and per-category rollups elsewhere in this
    response (``ByTask.total_seconds``, ``ByCategory.total_seconds``)
    are still in seconds; only the KPI block swapped to minutes.
    """

    total_minutes: float
    session_count: int
    avg_minutes: float
    tasks_touched: int
    minutes_by_category: dict[TimeLogCategory, float] = Field(default_factory=dict)


class DailyPoint(BaseModel):
    """One day's focus minutes.

    ``day`` is a floating date (no timezone). ``minutes`` is a float so
    the server can include sub-minute precision; we render as integers.

    ``minutes_by_category`` always carries all ten category keys (one
    entry per :class:`TimeLogCategory`) so a daily breakdown line can
    show every category without a missing-key check.
    """

    day: date
    minutes: float
    minutes_by_category: dict[TimeLogCategory, float] = Field(default_factory=dict)


class ByTask(BaseModel):
    """Aggregate time per task within the period.

    Sorted server-side by total_seconds descending. ``title`` is the
    task title at the time the rollup ran; task renames don't update
    historical rows.
    """

    title: str
    count: int
    total_seconds: float
    avg_seconds: float


class ByCategory(BaseModel):
    """Aggregate time per category within the period.

    The server returns one entry per :class:`TimeLogCategory` (always
    the full set, including zero rows) so the client can render a
    complete table without sorting or filling in gaps.
    """

    category: TimeLogCategory
    count: int
    total_seconds: float


class RecentSession(BaseModel):
    """One recent completed focus session."""

    uid: str
    start: datetime
    label: str
    task_title: str
    mode: TimeLogMode
    duration_seconds: float


class StatisticsOut(BaseModel):
    """Full rollup from ``GET /productivity/statistics``.

    ``period`` echoes the period the server actually used (helpful when
    the client omits the param and the server falls back to the
    ``this-week`` default).
    """

    period: StatisticsPeriod
    kpis: Kpis
    daily: list[DailyPoint]
    by_task: list[ByTask]
    by_category: list[ByCategory]
    recent: list[RecentSession]


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class RefreshIn(BaseModel):
    refresh_token: str


# ---------------------------------------------------------------------------
# Profile / life_story (genesis-side, server-stored + versioned)
# ---------------------------------------------------------------------------


class ProfileRow(BaseModel):
    """One row in the GET /profile listing."""

    target: str  # "profile" | "life_story"
    path: str  # Server-side absolute path; not exposed to the user.
    exists: bool
    bytes: int


class ProfileListOut(BaseModel):
    """Response of GET /profile (both targets)."""

    rows: list[ProfileRow]
    profile_root: str


class ProfileContentOut(BaseModel):
    """Response of GET /profile/{target}.

    ``content`` is the file body verbatim (may be empty string when
    the file exists but is empty). 404 is returned by the server when
    the file does not exist — clients handle that as a separate case
    (no content yet) rather than treating the missing-file state as
    "content is empty string".
    """

    target: str
    path: str
    content: str


class ProfileWriteIn(BaseModel):
    """PUT /profile/{target} body — overwrite the canonical file."""

    content: str
    note: str | None = None


class ProfileEditIn(BaseModel):
    """PATCH /profile/{target} body — surgical text replacement."""

    old_text: str
    new_text: str
    global_replace: bool = False
    note: str | None = None


class ProfileWriteOut(BaseModel):
    """Response of PUT / PATCH /profile/{target}.

    ``snapshot`` is the storage-side filename of the new snapshot
    (``YYYY-MM-DDTHHMMSSfffZ.md``) when one was taken; empty string
    when the snapshot was deduped (same content as previous or last).
    """

    target: str
    path: str
    bytes_written: int
    replacements: int
    snapshot: str


class ProfileHistoryRow(BaseModel):
    """One snapshot row in GET /profile/{target}/history."""

    ts: str
    filename: str
    sha: str
    size: int
    command: str
    note: str | None = None


class ProfileHistoryOut(BaseModel):
    """Response of GET /profile/{target}/history."""

    target: str
    rows: list[ProfileHistoryRow]
    total: int


class ProfileRestoreIn(BaseModel):
    """POST /profile/{target}/restore body — version to apply."""

    version: str


class ProfileRestoreOut(BaseModel):
    """Response of POST /profile/{target}/restore.

    ``pre_restore_snapshot`` is the storage-side filename of the
    snapshot taken of the current file BEFORE applying the restore;
    empty when no pre-snapshot was needed.
    """

    target: str
    applied_filename: str
    applied_size: int
    pre_restore_snapshot: str


# ---------------------------------------------------------------------------
# Game / XP events (life-gamification layer)
# ---------------------------------------------------------------------------


class XpEventKind(str, Enum):
    """Whether the event added or removed XP from a stat.

    Mirrors the wire-side ``kind`` field on ``GET /game/character/xp-events``.
    ``GAIN`` is the default for events with a positive ``delta``,
    ``LOSS`` for negative; the backend computes this from the delta at
    insert time, the CLI does not need to send it.
    """

    GAIN = "gain"
    LOSS = "loss"


# Five character stats the game layer tracks. Order is significant: the
# stat config order from ``GET /game/character`` is the order the
# overview renders them in, not event frequency. Adding a sixth stat
# is a schema change — the backend will need a new key here.
STAT_IDS: tuple[str, ...] = (
    "courage",
    "discipline",
    "charisma",
    "knowledge",
    "vitality",
)


class StatConfigOut(BaseModel):
    """One stat in the character's progress config.

    Returned in config order from ``GET /game/character``. The CLI only
    needs ``id`` (the wire-stable slug used as a query filter and
    stored on every XP event) and ``label`` (the display name); other
    fields the server carries (``xp``, ``xp_to_next``, ``description``,
    ...) are silently dropped via ``extra="ignore"`` so a backend that
    adds new fields doesn't break the CLI.

    The wire shape uses ``stat_id`` as the field name — we accept
    both ``stat_id`` (current) and ``id`` (legacy / future-proof)
    via ``populate_by_name=True`` + an alias, so a backend rename
    doesn't break parsing. Python code accesses the identifier as
    ``stat.id`` regardless of which key the wire sent.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    id: str = Field(alias="stat_id")
    label: Optional[str] = None


class StatProgressOut(StatConfigOut):
    """One stat's current progress from ``GET /game/character``.

    Extends :class:`StatConfigOut` with the level state the server
    computes from all stored events: total ``xp``, ``level`` (1..max),
    ``label`` (the level's per-stat vocabulary word, e.g. ``Steady``),
    and ``xp_to_next`` (cumulative XP needed to reach the next level,
    ``None`` at the maximum level).

    ``extra="ignore"`` is inherited: a backend that adds fields to the
    wire shape doesn't break parsing.
    """

    name: Optional[str] = None
    xp: int = 0
    level: int = 1
    xp_to_next: Optional[int] = None


class CharacterStateOut(BaseModel):
    """Response from ``GET /game/character``.

    ``progress`` is the list of stats in config order, each carrying
    its current XP total, level, label, and progress to the next
    level — computed server-side from all stored events, so the CLI
    never sums events by hand. ``recent_events`` is the last 20 events
    (newest first).

    The CLI uses ``progress`` to render ``genesis xp show``, to know
    which stats to render in the overview's ``<XP>`` block, and to
    detect whether the game layer is enabled at all (a 403 from this
    endpoint means ``game.enabled = false`` in ``configs.yaml`` and the
    CLI should treat the game layer as absent).
    """

    progress: list[StatProgressOut] = Field(default_factory=list)
    recent_events: list["XpEventOut"] = Field(default_factory=list)


class XpCurvePointOut(BaseModel):
    """One row of the level curve: the cumulative XP needed to reach
    ``level`` (level 1 → 0). The curve is a server-side constant;
    fetch it via ``GET /game/curve`` rather than hardcoding it.
    """

    level: int
    cumulative_xp: int


class XpCurveOut(BaseModel):
    """Response of ``GET /game/curve``."""

    items: list[XpCurvePointOut]


class XpEventOut(BaseModel):
    """One XP event from ``GET /game/character/xp-events``.

    Source attribution is exactly one of ``source_task_id`` /
    ``source_session_id`` / a non-empty ``reason``. The backend fires
    the task / session events automatically; the CLI's ``xp create
    --reason`` path is for ad-hoc rewards and penalties that don't
    fit the auto-fire pattern.

    ``delta`` is signed: positive for gains, negative for losses.
    ``kind`` mirrors the sign (``GAIN`` / ``LOSS``) and is computed
    server-side, so the CLI does not send it.
    """

    uid: str
    stat_id: str
    delta: int
    kind: XpEventKind
    source_task_id: Optional[str] = None
    source_session_id: Optional[str] = None
    reason: str = ""
    occurred_at: datetime
    idempotency_key: str


class XpEventListOut(BaseModel):
    """Response of ``GET /game/character/xp-events``."""

    items: list[XpEventOut]
    total: int
    offset: int
    limit: int