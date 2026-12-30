"""HTTP client wrapping the genesis REST API.

Centralizes the bearer-token injection, JSON encoding, response parsing,
and error normalization. Methods map 1:1 to the REST operations.

Every path is sent under the API version prefix (``/api/v1``) — see
:mod:`my_extensions.genesis.api_paths`.

The client takes an injected ``httpx.Client`` (default: a fresh one per
request) so tests can substitute a ``responses``-mocked transport.
"""

from __future__ import annotations

from typing import Any, Optional

import httpx

from ..api_paths import api_path, strip_api_prefix
from ..auth import AuthClient, StoredTokens
from ..models import (
    ActivityEvent,
    ActivityEventListOut,
    CancelSeriesOut,
    CharacterStateOut,
    ContactCreateIn,
    ContactListOut,
    ContactOut,
    ContactUpdateIn,
    JournalEntryCreateIn,
    JournalEntryOut,
    JournalEntryUpdateIn,
    JournalListOut,
    ProfileContentOut,
    ProfileEditIn,
    ProfileHistoryOut,
    ProfileListOut,
    ProfileRestoreIn,
    ProfileRestoreOut,
    ProfileWriteIn,
    ProfileWriteOut,
    ProjectCreateIn,
    ProjectListOut,
    ProjectOut,
    ProjectUpdateIn,
    RecurrenceSeriesListOut,
    RecurrenceSeriesOut,
    RecurrenceSeriesUpdateIn,
    RecurrenceSeriesUpdateOut,
    StatConfigOut,
    StatisticsOut,
    TaskBatchItemIn,
    TaskBatchUpdateOut,
    TaskCreateIn,
    TaskListOut,
    TaskOut,
    TaskUpdateIn,
    TimeLogEntryOut,
    TimeLogListOut,
    XpCurveOut,
    XpCurvePointOut,
    XpEventListOut,
    XpEventOut,
)


class GenesisAPIError(Exception):
    """Raised when the genesis API returns a 4xx or 5xx response."""

    def __init__(self, status: int, body: Any, message: str) -> None:
        self.status = status
        self.body = body
        super().__init__(message)

    def __str__(self) -> str:
        return f"HTTP {self.status}: {self._short_body()}"

    def _short_body(self) -> str:
        if isinstance(self.body, dict) and "detail" in self.body:
            d = self.body["detail"]
            return d if isinstance(d, str) else str(d)
        return str(self.body)[:200]


class GenesisClient:
    """Thin wrapper around the genesis REST API.

    Auth is managed automatically: bearer tokens are injected on every
    request, expired tokens are refreshed, and the caller can pass a
    username/password as a fallback if no usable tokens exist.
    """

    def __init__(
        self,
        api_host: str,
        auth: AuthClient,
        *,
        client: Optional[httpx.Client] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
    ) -> None:
        self.api_host = strip_api_prefix(api_host)
        self.auth = auth
        self._external_client = client
        self._owned_client: Optional[httpx.Client] = None
        self._username = username
        self._password = password

    def _client(self) -> httpx.Client:
        """Return the HTTP client, opening one on first use.

        One client per instance keeps the connection alive between
        requests: a new client per request meant a new TCP connect (and
        a new TLS handshake) for every call.
        """
        if self._external_client is not None:
            return self._external_client
        if self._owned_client is None:
            self._owned_client = httpx.Client(timeout=30.0)
        return self._owned_client

    def close(self) -> None:
        if self._external_client is not None:
            self._external_client.close()
        elif self._owned_client is not None:
            self._owned_client.close()
            self._owned_client = None

    def __enter__(self) -> "GenesisClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Low-level request handling
    # ------------------------------------------------------------------

    def _ensure_auth(self) -> StoredTokens:
        return self.auth.ensure_authenticated(
            self._username,
            self._password,
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        query: Optional[dict] = None,
        json: Any = None,
        allow_404: bool = False,
    ) -> httpx.Response:
        try:
            tokens = self._ensure_auth()
        except RuntimeError as e:
            # Surface expired-token / no-credentials failures as a clean
            # 401 with a hint to re-login, instead of letting a stack
            # trace bubble out of every CLI command. CLI handlers catch
            # ``GenesisAPIError`` uniformly; routing through that path
            # keeps the error handling consistent.
            raise GenesisAPIError(
                401,
                {"detail": str(e)},
                "Authentication required",
            ) from e
        # Drop None values from query params.
        if query:
            query = {k: v for k, v in query.items() if v is not None}
        # Every path goes through ``api_path``: the version prefix lives
        # in one place, so no literal can miss it.
        url = f"{self.api_host}{api_path(path)}"
        headers = {"Authorization": f"Bearer {tokens.access_token}"}
        if json is not None:
            headers["Content-Type"] = "application/json"
        client = self._client()
        resp = client.request(
            method, url, params=query, json=json, headers=headers
        )

        if resp.status_code == 404 and allow_404:
            return resp
        if resp.status_code >= 400:
            try:
                body = resp.json()
            except Exception:
                body = resp.text
            raise GenesisAPIError(resp.status_code, body, f"{method} {path} failed")
        return resp

    # ------------------------------------------------------------------
    # Auth (passthrough for explicit setup flows)
    # ------------------------------------------------------------------

    def login(self, password: str) -> StoredTokens:
        """Force a fresh login. Use ``auth.login`` directly for setup flows."""
        if not self._username:
            raise RuntimeError("Username required to log in.")
        return self.auth.login(self._username, password)

    def logout(self) -> None:
        self.auth.logout()

    # ------------------------------------------------------------------
    # Tasks
    # ------------------------------------------------------------------

    def list_tasks(
        self,
        *,
        status: Optional[str] = None,
        search_query: Optional[str] = None,
        project_id: Optional[str] = None,
        assigned_date_start: Optional[str] = None,
        assigned_date_end: Optional[str] = None,
        hard_deadline_start: Optional[str] = None,
        hard_deadline_end: Optional[str] = None,
        scheduled_start_start: Optional[str] = None,
        scheduled_start_end: Optional[str] = None,
        completed_at_start: Optional[str] = None,
        completed_at_end: Optional[str] = None,
        series_uid: Optional[str] = None,
        tag: Optional[str] = None,
        has_project: Optional[bool] = None,
        has_series: Optional[bool] = None,
        sort_by: Optional[str] = None,
        order: Optional[str] = None,
        offset: Optional[int] = None,
        limit: Optional[int] = None,
        include_completed: Optional[bool] = None,
        query_logic: Optional[str] = None,
    ) -> TaskListOut:
        query = {
            "status": status,
            "search_query": search_query,
            "project_id": project_id,
            "assigned_date_start": assigned_date_start,
            "assigned_date_end": assigned_date_end,
            "hard_deadline_start": hard_deadline_start,
            "hard_deadline_end": hard_deadline_end,
            "scheduled_start_start": scheduled_start_start,
            "scheduled_start_end": scheduled_start_end,
            "completed_at_start": completed_at_start,
            "completed_at_end": completed_at_end,
            "series_uid": series_uid,
            "tag": tag,
            "has_project": has_project,
            "has_series": has_series,
            "sort_by": sort_by,
            "order": order,
            "offset": offset,
            "limit": limit,
            "include_completed": include_completed,
            "query_logic": query_logic,
        }
        resp = self._request("GET", "/productivity/tasks", query=query)
        return TaskListOut(**resp.json())

    def read_task(self, uid: str) -> Optional[TaskOut]:
        resp = self._request(
            "GET", f"/productivity/tasks/{uid}", allow_404=True
        )
        if resp.status_code == 404:
            return None
        return TaskOut(**resp.json())

    def create_task(self, body: TaskCreateIn) -> TaskOut:
        resp = self._request(
            "POST", "/productivity/tasks", json=body.model_dump(mode="json")
        )
        return TaskOut(**resp.json())

    def update_task(self, uid: str, body: TaskUpdateIn) -> TaskOut:
        resp = self._request(
            "PATCH",
            f"/productivity/tasks/{uid}",
            json=body.model_dump(mode="json", exclude_unset=True),
        )
        return TaskOut(**resp.json())

    def batch_update_tasks(self, items: list[TaskBatchItemIn]) -> TaskBatchUpdateOut:
        """Apply a batch of task updates in one request.

        The items are applied in order; the first failing item stops
        the batch and is reported in ``errors``. A server without the
        batch endpoint answers 404 or 405: the caller falls back to
        the per-item loop then.
        """
        resp = self._request(
            "PATCH",
            "/productivity/tasks/batch",
            json={
                "items": [
                    # ``exclude_none`` is deliberately NOT set: a null in
                    # the body is how a deliberate clear is expressed.
                    item.model_dump(mode="json", exclude_unset=True)
                    for item in items
                ]
            },
        )
        return TaskBatchUpdateOut(**resp.json())

    def delete_task(self, uid: str, cancel_series: bool = False) -> bool:
        """Delete one task; optionally cancel its recurrence series too.

        Returns True if deleted, False if not found. The server accepts
        ``cancel_series=true`` as a query parameter on the task delete.
        """
        query = {"cancel_series": "true"} if cancel_series else None
        resp = self._request(
            "DELETE",
            f"/productivity/tasks/{uid}",
            query=query,
            allow_404=True,
        )
        return resp.status_code != 404

    # ------------------------------------------------------------------
    # Recurrence series
    # ------------------------------------------------------------------

    def list_recurrence_series(self) -> RecurrenceSeriesListOut:
        """List every recurrence series (the ADR-033 discovery path)."""
        resp = self._request("GET", "/productivity/recurrences")
        return RecurrenceSeriesListOut(**resp.json())

    def read_recurrence_series(
        self, series_uid: str
    ) -> RecurrenceSeriesOut | None:
        """Inspect one recurrence series; return ``None`` when it is absent."""
        resp = self._request(
            "GET",
            f"/productivity/recurrences/{series_uid}",
            allow_404=True,
        )
        if resp.status_code == 404:
            return None
        return RecurrenceSeriesOut(**resp.json())

    def update_recurrence_series(
        self,
        series_uid: str,
        body: RecurrenceSeriesUpdateIn,
    ) -> RecurrenceSeriesUpdateOut:
        """Apply one series edit and report the affected occurrence UIDs."""
        resp = self._request(
            "PATCH",
            f"/productivity/recurrences/{series_uid}",
            json=body.model_dump(mode="json", exclude_unset=True),
        )
        return RecurrenceSeriesUpdateOut(**resp.json())

    def cancel_recurrence_series(self, series_uid: str) -> CancelSeriesOut:
        """Cancel one series; the server operation is idempotent."""
        resp = self._request(
            "POST", f"/productivity/recurrences/{series_uid}/cancel"
        )
        return CancelSeriesOut(**resp.json())

    # ------------------------------------------------------------------
    # Projects
    # ------------------------------------------------------------------

    def list_projects(
        self,
        *,
        search_query: Optional[str] = None,
        status: Optional[str | list[str]] = None,
        tag: Optional[str] = None,
        is_backlog: Optional[bool] = None,
        backlog_type: Optional[str] = None,
        sort_by: Optional[str] = None,
        order: Optional[str] = None,
        offset: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> ProjectListOut:
        # ``status`` may be a single status or a list of statuses (the
        # server filters to the union). A list is sent as repeated
        # ``status`` query params, which the API's ``list[Status]``
        # parameter accepts.
        #
        # ``tag`` keeps the projects that carry the tag, ``is_backlog``
        # keeps the projects that do (or do not) carry a backlog
        # designation, and ``backlog_type`` keeps the projects whose
        # designation names that kind.
        query = {
            "search_query": search_query,
            "status": status,
            "tag": tag,
            "is_backlog": is_backlog,
            "backlog_type": backlog_type,
            "sort_by": sort_by,
            "order": order,
            "offset": offset,
            "limit": limit,
        }
        resp = self._request("GET", "/productivity/projects", query=query)
        return ProjectListOut(**resp.json())

    def read_project(self, uid: str) -> Optional[ProjectOut]:
        resp = self._request(
            "GET", f"/productivity/projects/{uid}", allow_404=True
        )
        if resp.status_code == 404:
            return None
        return ProjectOut(**resp.json())

    def list_project_tasks(
        self,
        project_id: str,
        *,
        status: Optional[str] = None,
        limit: Optional[int] = None,
        include_completed: Optional[bool] = None,
    ) -> TaskListOut:
        """Used by the project dashboard to fetch top tasks."""
        return self.list_tasks(
            project_id=project_id,
            status=status,
            limit=limit,
            include_completed=include_completed,
        )

    def create_project(self, body: ProjectCreateIn) -> ProjectOut:
        resp = self._request(
            "POST", "/productivity/projects", json=body.model_dump(mode="json")
        )
        return ProjectOut(**resp.json())

    def update_project(self, uid: str, body: ProjectUpdateIn) -> ProjectOut:
        resp = self._request(
            "PATCH",
            f"/productivity/projects/{uid}",
            json=body.model_dump(mode="json", exclude_unset=True),
        )
        return ProjectOut(**resp.json())

    def delete_project(self, uid: str) -> bool:
        resp = self._request(
            "DELETE", f"/productivity/projects/{uid}", allow_404=True
        )
        return resp.status_code != 404

    # ------------------------------------------------------------------
    # Activity events (ADR-048)
    # ------------------------------------------------------------------

    def list_task_events(
        self,
        uid: str,
        *,
        kind: Optional[list[str]] = None,
        limit: Optional[int] = None,
        offset: Optional[int] = None,
    ) -> ActivityEventListOut:
        """List the activity events of one task.

        ``kind`` is a filter on the event kind (a list is sent as
        repeated query params). The default order is newest first.
        """
        query = {"kind": kind, "limit": limit, "offset": offset}
        resp = self._request("GET", f"/productivity/tasks/{uid}/events", query=query)
        return ActivityEventListOut(**resp.json())

    def append_task_event(
        self,
        uid: str,
        *,
        text: str,
        kind: str = "progress",
    ) -> ActivityEvent:
        """Append one progress or note record to a task.

        The lifecycle kinds (``created``, ``status_changed``) are
        recorded by the system; only ``progress`` and ``note`` may be
        appended.
        """
        resp = self._request(
            "POST",
            f"/productivity/tasks/{uid}/events",
            json={"text": text, "kind": kind},
        )
        return ActivityEvent(**resp.json())

    def list_project_events(
        self,
        uid: str,
        *,
        kind: Optional[list[str]] = None,
        limit: Optional[int] = None,
        offset: Optional[int] = None,
    ) -> ActivityEventListOut:
        """List the activity events of one project."""
        query = {"kind": kind, "limit": limit, "offset": offset}
        resp = self._request("GET", f"/productivity/projects/{uid}/events", query=query)
        return ActivityEventListOut(**resp.json())

    def append_project_event(
        self,
        uid: str,
        *,
        text: str,
        kind: str = "progress",
    ) -> ActivityEvent:
        """Append one progress or note record to a project."""
        resp = self._request(
            "POST",
            f"/productivity/projects/{uid}/events",
            json={"text": text, "kind": kind},
        )
        return ActivityEvent(**resp.json())

    # ------------------------------------------------------------------
    # Contacts
    # ------------------------------------------------------------------

    def list_contacts(
        self,
        *,
        search_query: Optional[str] = None,
        sort_by: Optional[list[str]] = None,
        order: Optional[str] = None,
        offset: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> ContactListOut:
        resp = self._request(
            "GET",
            "/productivity/contacts",
            query={
                "q": search_query,
                "sort_by": sort_by,
                "order": order,
                "offset": offset,
                "limit": limit,
            },
        )
        return ContactListOut(**resp.json())

    def read_contact(self, uid: str) -> Optional[ContactOut]:
        resp = self._request(
            "GET", f"/productivity/contacts/{uid}", allow_404=True
        )
        if resp.status_code == 404:
            return None
        return ContactOut(**resp.json())

    def create_contact(self, body: ContactCreateIn) -> ContactOut:
        resp = self._request(
            "POST", "/productivity/contacts", json=body.model_dump(mode="json")
        )
        return ContactOut(**resp.json())

    def update_contact(self, uid: str, body: ContactUpdateIn) -> ContactOut:
        resp = self._request(
            "PATCH",
            f"/productivity/contacts/{uid}",
            json=body.model_dump(mode="json", exclude_unset=True),
        )
        return ContactOut(**resp.json())

    def delete_contact(self, uid: str) -> bool:
        resp = self._request(
            "DELETE", f"/productivity/contacts/{uid}", allow_404=True
        )
        return resp.status_code != 404

    # ------------------------------------------------------------------
    # Journals
    # ------------------------------------------------------------------

    def list_journals(
        self,
        *,
        type: Optional[str] = None,
        project_id: Optional[str] = None,
        task_id: Optional[str] = None,
        search_query: Optional[str] = None,
        date_start: Optional[str] = None,
        date_end: Optional[str] = None,
        sort_by: Optional[str] = None,
        order: Optional[str] = None,
        offset: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> JournalListOut:
        query = {
            "type": type,
            "project_id": project_id,
            "task_id": task_id,
            "search_query": search_query,
            "date_start": date_start,
            "date_end": date_end,
            "sort_by": sort_by,
            "order": order,
            "offset": offset,
            "limit": limit,
        }
        resp = self._request("GET", "/productivity/journals", query=query)
        return JournalListOut(**resp.json())

    def read_journal(self, uid: str) -> Optional[JournalEntryOut]:
        resp = self._request(
            "GET", f"/productivity/journals/{uid}", allow_404=True
        )
        if resp.status_code == 404:
            return None
        return JournalEntryOut(**resp.json())

    def create_journal(self, body: JournalEntryCreateIn) -> JournalEntryOut:
        resp = self._request(
            "POST", "/productivity/journals", json=body.model_dump(mode="json")
        )
        return JournalEntryOut(**resp.json())

    def update_journal(
        self, uid: str, body: JournalEntryUpdateIn
    ) -> JournalEntryOut:
        resp = self._request(
            "PATCH",
            f"/productivity/journals/{uid}",
            json=body.model_dump(mode="json", exclude_unset=True),
        )
        return JournalEntryOut(**resp.json())

    def delete_journal(self, uid: str) -> bool:
        resp = self._request(
            "DELETE", f"/productivity/journals/{uid}", allow_404=True
        )
        return resp.status_code != 404

    # ------------------------------------------------------------------
    # Time logs
    # ------------------------------------------------------------------

    def list_time_log(
        self,
        *,
        task_id: Optional[str] = None,
        status: Optional[str] = None,
        active_only: Optional[bool] = None,
        sort_by: Optional[str] = None,
        order: Optional[str] = None,
        offset: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> TimeLogListOut:
        query = {
            "task_id": task_id,
            "status": status,
            "active_only": active_only,
            "sort_by": sort_by,
            "order": order,
            "offset": offset,
            "limit": limit,
        }
        resp = self._request("GET", "/productivity/time_log", query=query)
        return TimeLogListOut(**resp.json())

    def read_time_log(self, uid: str) -> Optional[TimeLogEntryOut]:
        resp = self._request(
            "GET", f"/productivity/time_log/{uid}", allow_404=True
        )
        if resp.status_code == 404:
            return None
        return TimeLogEntryOut(**resp.json())

    def start_session(
        self,
        *,
        label: str,
        mode: str = "countup",
        duration_minutes: Optional[int] = None,
        category: Optional[str] = None,
        task_id: Optional[str] = None,
        description: Optional[str] = None,
    ) -> TimeLogEntryOut:
        """Start a focus session (POST /productivity/time_log).

        ``task_id`` is **omitted from the body** when None — the server
        400s on an empty string, and an omitted id is what names a
        task-less session (e.g. the gym).
        """
        body: dict = {"label": label, "mode": mode}
        if mode == "countdown":
            if duration_minutes is None:
                raise ValueError("duration_minutes is required for countdown mode")
            body["duration_minutes"] = duration_minutes
        if category is not None:
            body["category"] = category
        if task_id is not None:
            body["task_id"] = task_id
        if description is not None:
            body["description"] = description
        resp = self._request("POST", "/productivity/time_log", json=body)
        return TimeLogEntryOut(**resp.json())

    def stop_session(
        self,
        uid: str,
        *,
        completed_at: Optional[str] = None,
        category: Optional[str] = None,
    ) -> TimeLogEntryOut:
        """Stop a running session (POST /productivity/time_log/{uid}/stop).

        All fields optional; the server defaults ``completed_at`` to now.
        Raises :class:`GenesisAPIError` with status 409 when the session
        is already completed or was modified concurrently.
        """
        body: dict = {}
        if completed_at is not None:
            body["completed_at"] = completed_at
        if category is not None:
            body["category"] = category
        # The server declares the body as required (``FocusSessionStopIn | None``
        # with no default), so an empty object must still be sent — a
        # bodyless POST 422s.
        resp = self._request(
            "POST", f"/productivity/time_log/{uid}/stop", json=body
        )
        return TimeLogEntryOut(**resp.json())

    def lodge_completed_session(
        self,
        *,
        label: str,
        start: str,
        duration_minutes: int,
        category: Optional[str] = None,
        task_id: Optional[str] = None,
        description: Optional[str] = None,
    ) -> TimeLogEntryOut:
        """Lodge a completed session (POST /productivity/time_log/completed).

        ``start`` is a UTC ISO 8601 string. ``task_id`` is omitted from
        the body when None (same contract as :meth:`start_session`).
        """
        body: dict = {
            "label": label,
            "start": start,
            "duration_minutes": duration_minutes,
        }
        if category is not None:
            body["category"] = category
        if task_id is not None:
            body["task_id"] = task_id
        if description is not None:
            body["description"] = description
        resp = self._request(
            "POST", "/productivity/time_log/completed", json=body
        )
        return TimeLogEntryOut(**resp.json())

    def discard_session(self, uid: str) -> None:
        """Delete a running session without recording it.

        Raises :class:`GenesisAPIError` (404) when the session is
        unknown.
        """
        self._request("DELETE", f"/productivity/time_log/{uid}")

    # ------------------------------------------------------------------
    # Statistics (read-only; server-side rollup of completed sessions)
    # ------------------------------------------------------------------

    def get_statistics(
        self,
        *,
        period: Optional[str] = None,
        top_n: Optional[int] = None,
        recent_limit: Optional[int] = None,
    ) -> StatisticsOut:
        """Fetch the pre-aggregated focus-session rollup.

        ``period``, ``top_n``, ``recent_limit`` are all optional and
        forwarded verbatim — passing ``None`` lets the server apply its
        own defaults (``this-week`` / 10 / 20). The client never holds
        onto statistics across calls; the server is the source of
        truth.
        """
        query = {
            "period": period,
            "top_n": top_n,
            "recent_limit": recent_limit,
        }
        resp = self._request("GET", "/productivity/statistics", query=query)
        return StatisticsOut(**resp.json())

    # ------------------------------------------------------------------
    # Profile / life_story (genesis-side, server-stored + versioned)
    # ------------------------------------------------------------------

    # Allowed targets — the server's literal set. Kept as a tuple so
    # ``InvalidProfileTargetError`` below can mention the valid set.
    PROFILE_TARGETS: tuple[str, ...] = ("profile", "life_story")

    def list_profiles(self) -> ProfileListOut:
        """Return both profile targets with existence + size metadata.

        Always returns both rows (one per target); ``exists=False``
        means the server has no canonical file yet for that target.
        Use this when you need to know the full state (e.g. the CLI
        ``list`` command, or a status overview).
        """
        resp = self._request("GET", "/profile")
        return ProfileListOut(**resp.json())

    def read_profile(
        self, target: str, *, allow_404: bool = True
    ) -> ProfileContentOut | None:
        """Read the canonical file for ``target``.

        Returns ``None`` when the file does not exist on the server
        (404 with ``allow_404=True``, the default). Pass
        ``allow_404=False`` to surface the 404 as a
        :class:`GenesisAPIError` — usually only useful in tests.
        """
        resp = self._request(
            "GET", f"/profile/{target}", allow_404=allow_404
        )
        if resp.status_code == 404:
            return None
        return ProfileContentOut(**resp.json())

    def write_profile(
        self, target: str, body: ProfileWriteIn
    ) -> ProfileWriteOut:
        """Overwrite the canonical file for ``target``.

        The server snapshots the new bytes after a successful write
        (subject to its own dedup rules) and returns the snapshot
        filename in the response.
        """
        resp = self._request(
            "PUT", f"/profile/{target}", json=body.model_dump(mode="json")
        )
        return ProfileWriteOut(**resp.json())

    def edit_profile(
        self, target: str, body: ProfileEditIn
    ) -> ProfileWriteOut:
        """Surgical ``old_text`` → ``new_text`` replacement.

        Empty ``old_text`` is rejected by the storage layer with a
        400 (no surgery happens). Use :meth:`write_profile` to
        overwrite the whole file.
        """
        resp = self._request(
            "PATCH",
            f"/profile/{target}",
            json=body.model_dump(mode="json", exclude_unset=True),
        )
        return ProfileWriteOut(**resp.json())

    def profile_history(
        self, target: str, *, limit: Optional[int] = None
    ) -> ProfileHistoryOut:
        """List snapshots for ``target`` (newest first).

        ``limit`` is forwarded verbatim; the server applies its own
        default when ``None``.
        """
        query = {"limit": limit}
        resp = self._request(
            "GET", f"/profile/{target}/history", query=query
        )
        return ProfileHistoryOut(**resp.json())

    def restore_profile(
        self, target: str, body: ProfileRestoreIn
    ) -> ProfileRestoreOut:
        """Apply a previous snapshot to the canonical file.

        The server takes a snapshot of the current file BEFORE
        applying, so any restore is itself reversible via
        :meth:`profile_history` + another :meth:`restore_profile`.
        """
        resp = self._request(
            "POST",
            f"/profile/{target}/restore",
            json=body.model_dump(mode="json"),
        )
        return ProfileRestoreOut(**resp.json())

    # ------------------------------------------------------------------
    # Game layer (life-gamification: stats + XP events)
    # ------------------------------------------------------------------

    def list_stats(self) -> list[StatConfigOut]:
        """Return the character's stats in config order from ``GET /game/character``.

        The server returns the stats in ``CharacterStateOut.progress``;
        we extract the list. Used by the overview to know which stats
        to render in the ``<XP>`` block and in what order.

        Raises :class:`GenesisAPIError` (HTTP 403) when the game layer
        is disabled (``game.enabled = false`` in ``configs.yaml``).
        Callers should treat that 403 as "game absent" and skip the
        gamification block — not as a transport failure to surface to
        the user.
        """
        resp = self._request("GET", "/game/character")
        state = CharacterStateOut(**resp.json())
        return list(state.progress)

    def get_character(self) -> CharacterStateOut:
        """Return the full character state from ``GET /game/character``.

        Per-stat XP totals, levels, labels, and progress to the next
        level, computed server-side from all stored events. Used by
        ``genesis xp show``.

        Raises :class:`GenesisAPIError` (HTTP 403) when the game layer
        is disabled; the CLI maps that to a friendly message.
        """
        resp = self._request("GET", "/game/character")
        return CharacterStateOut(**resp.json())

    def get_curve(self) -> list[XpCurvePointOut]:
        """Return the XP level curve from ``GET /game/curve``.

        ``[(level, cumulative XP to reach it), ...]`` with level 1 at
        0 XP. The curve is a server-side constant; fetching it keeps
        the CLI (and anything built on it) free of a hardcoded copy.
        """
        resp = self._request("GET", "/game/curve")
        return list(XpCurveOut(**resp.json()).items)

    def list_xp_events(
        self,
        *,
        stat_id: Optional[str] = None,
        kind: Optional[str] = None,
        source_task_id: Optional[str] = None,
        source_session_id: Optional[str] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
        offset: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> XpEventListOut:
        """List XP events from ``GET /game/character/xp-events``.

        All filters are optional. ``since`` / ``until`` are inclusive /
        exclusive bounds on ``occurred_at`` (UTC). The CLI converts
        user-supplied dates and naive datetimes to UTC ISO 8601 with
        ``Z`` before sending (matches the convention ``tasks list``
        uses for its datetime filters), so the agent never has to
        compute UTC offsets.

        Default sort is newest first; default limit is whatever the
        caller passes — the CLI passes 500 for overviews so a
        one-week / one-month window fits in a single page.
        """
        query = {
            "stat_id": stat_id,
            "kind": kind,
            "source_task_id": source_task_id,
            "source_session_id": source_session_id,
            "since": since,
            "until": until,
            "offset": offset,
            "limit": limit,
        }
        resp = self._request("GET", "/game/character/xp-events", query=query)
        return XpEventListOut(**resp.json())

    def create_xp_event(
        self,
        *,
        task_id: Optional[str] = None,
        session_id: Optional[str] = None,
        reason: Optional[str] = None,
        stat_id: Optional[str] = None,
        delta: Optional[int] = None,
        idempotency_key: Optional[str] = None,
        occurred_at: Optional[str] = None,
    ) -> XpEventOut:
        """Create one XP event via ``POST /game/character/xp-events``.

        Exactly one of ``task_id``, ``session_id``, ``reason`` should
        be set — the CLI's ``xp create`` command enforces this at the
        flag level so a bad combination never reaches the wire.

        For ``task_id`` / ``session_id`` sources, ``stat_id`` and
        ``delta`` are optional (the backend infers them from the
        source). For ``reason`` sources (ad-hoc rewards / penalties),
        both are required. ``idempotency_key`` is required for ad-hoc
        events; for source-backed events the CLI auto-derives it as
        ``task:{uid}:completed`` / ``session:{uid}:stopped`` when not
        supplied.

        ``delta`` may be negative for losses.
        """
        body: dict[str, Any] = {
            "task_id": task_id,
            "session_id": session_id,
            "reason": reason,
            "stat_id": stat_id,
            "delta": delta,
            "idempotency_key": idempotency_key,
            "occurred_at": occurred_at,
        }
        resp = self._request("POST", "/game/character/xp-events", json=body)
        return XpEventOut(**resp.json())