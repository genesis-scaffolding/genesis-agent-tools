# Life-gamification layer integration (ADR-026)

A life-gamification layer lives in the genesis backend. Five character
stats (Courage, Discipline, Charisma, Knowledge, Vitality) gain and lose
XP from task completions, pomodoro session stops, and ad-hoc rewards.
This doc covers what the CLI needs to add so the agent can read and
write XP events and surface per-period XP totals in the overview.

Background: `docs/adr/adr-026-game-module.md` (in the genesis repo).
This doc is a feature spec for the `my-agent-skills` side; it does not
modify the genesis repo.

---

## 1. What already works (no CLI changes needed)

The genesis backend already fires XP events automatically:

- Task completion via `PATCH /api/v1/productivity/tasks/{uid}` with
  `status=completed`, OR via the tasks table inline edit, OR via
  the focus-page completion dialog → fires XP for that task.
- Session stop (focus auto-stop, focus manual stop, retrospective
  session log on the Statistics page) → fires XP for that session.
- The facade (`facade.complete_task`, `facade.stop_session`,
  `Facade.record_xp_event`) handles the wiring. The CLI does NOT
  need to call anything extra when completing tasks or stopping
  sessions through the existing endpoints — XP fires automatically.

The CLI only needs to add XP-specific commands for:

- Reading XP events in a time window (overview-style aggregation).
- Creating ad-hoc XP events (manual reward or penalty, e.g. "−10
  discipline for missing a deadline").
- Surfacing per-stat XP gain/loss in the overview output.

---

## 2. New CLI subcommand: `xp`

Add a new subcommand group `xp` to `src/my_extensions/genesis/commands/`
(one module per command group — see `commands/tasks.py` for the
pattern), mirroring the existing `tasks`, `projects`, `journals`,
`time_log` groups.

### `xp list`

List XP events, filterable by stat / source / time window.

```bash
genesis xp list [--stat-id courage|discipline|charisma|knowledge|vitality]
                [--kind gain|loss]
                [--source-task-id <uid>]
                [--source-session-id <uid>]
                [--since <YYYY-MM-DD or ISO datetime>]
                [--until <YYYY-MM-DD or ISO datetime>]
                [--offset N] [--limit N]
                [--json]
```

- `since` / `until` are inclusive / exclusive bounds on
  `occurred_at` (UTC). Same input format as `tasks list`'s date
  filters: pass a date (`YYYY-MM-DD`), a naive ISO datetime
  (assumed local TZ), or an offset-aware datetime — the CLI
  converts to UTC for the wire.
- Default sort: newest first.
- Default limit: 500 (vs. 30 elsewhere) so a one-week or one-month
  overview fits in one page.
- Default JSON: `--json` for machine-readable output (matches the
  rest of the CLI).

Maps to API: `GET /api/v1/game/character/xp-events` with the same params.
Reuse the same auth and pagination footer convention as `tasks list` /
`journals list`.

Example:
```
$ genesis xp list --since 2026-01-13 --until 2026-01-20

XP events (this week, newest first)
  Discipline  +10    task: Finish RS8II review          2026-01-19 17:42
  Discipline  +10    task: Reply to Alice                2026-01-19 14:03
  Vitality    +2     session (workout): Push day        2026-01-18 09:15
  Discipline  −1     session (play): Gaming             2026-01-17 22:30
  Knowledge   +10    task: Read Atomic Habits ch3       2026-01-16 21:00
_Showing 5 of 5 total (limit=500, offset=0, has more=no, since=2026-01-13, until=2026-01-20)._
```

### `xp create`

Create an XP event. Use for manual rewards and penalties that do not
fit the auto-fire pattern (e.g. "−10 discipline for a missed
deadline", "+5 courage for a hard conversation the agent wants to
reward").

```bash
genesis xp create --reason "manual reward" --stat-id courage --delta 5 \
                  --idempotency-key "reward-2026-01-19-1" [--occurred-at ...]
```

Or for a source-backed XP event (the agent computes the stat / delta
itself, overriding inference):

```bash
genesis xp create --task-id t-abc123 --stat-id vitality --delta 15 \
                  --idempotency-key "task:t-abc123:override"
genesis xp create --session-id l-xyz789 --stat-id discipline --delta 5 \
                  --idempotency-key "session:l-xyz789:override"
```

Rules to enforce at the CLI layer (the backend also enforces these
with HTTP 400, but the CLI should fail fast before the round trip):

- Exactly one of `--reason`, `--task-id`, `--session-id`.
- For `--reason`, both `--stat-id` and `--delta` are required, and
  `--idempotency-key` is required (no auto-derivation for ad-hoc).
- For `--task-id` / `--session-id`, `--stat-id` and `--delta` are
  optional (the backend will infer from the source if omitted);
  `--idempotency-key` is auto-derived as
  `task:{uid}:completed` / `session:{uid}:stopped` if not supplied.
- `--delta` may be negative for losses.

Maps to API: `POST /api/v1/game/character/xp-events` with the same
payload shape.

Errors:
- `400` — missing source, reason without stat/delta/key, classification
  error (PERSONAL/OTHER session where keyword matching fails).
- `403` — `game.enabled = False` in `configs.yaml`. The CLI should
  detect this and surface a clear message: "Game layer is disabled in
  configs.yaml. Set `game.enabled: true` and retry."
- `404` — task_id / session_id references a non-existent source.

### `xp summary` (optional, v2)

Aggregation helper that groups events by stat and returns net gained
vs lost. **Defer to v2** unless the per-period overview output
becomes too verbose. v1 should aggregate client-side from `xp list`,
matching how `genesis overview` aggregates tasks and journals.

---

## 3. Wire models

Add to `src/my_extensions/genesis/models.py` (or wherever the other
wire models live):

```python
class XpEventOut(BaseModel):
    uid: str
    stat_id: str
    delta: int
    kind: str  # "gain" | "loss"
    source_task_id: str | None
    source_session_id: str | None
    reason: str
    occurred_at: datetime
    idempotency_key: str
```

---

## 4. API client methods

Add to `src/my_extensions/genesis/api/client.py`:

```python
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
    return XpEventListOut(**self._request(
        "GET", "/api/v1/game/character/xp-events",
        query={
            "stat_id": stat_id, "kind": kind,
            "source_task_id": source_task_id,
            "source_session_id": source_session_id,
            "since": since, "until": until,
            "offset": offset, "limit": limit,
        },
    ).json())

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
    body = {
        "task_id": task_id, "session_id": session_id, "reason": reason,
        "stat_id": stat_id, "delta": delta,
        "idempotency_key": idempotency_key, "occurred_at": occurred_at,
    }
    return XpEventOut(**self._request(
        "POST", "/api/v1/game/character/xp-events", json=body
    ).json())
```

The `since` / `until` strings are the same ISO-8601 format the
genesis CLI already uses for task date filters (UTC ISO with `Z`
suffix, or a date-only `YYYY-MM-DD`, or a naive datetime assumed
local TZ). The API expects UTC ISO with `Z`; convert in the CLI
layer using the same `to_utc` helper the other commands use.

---

## 5. Overview output: add an `<XP>` block

Currently `genesis overview --period day|week|month|year` emits a
`<STATISTICS>` block (focus-session rollup) and a `<COMPLETED_IN_PERIOD>`
block (tasks completed in the window). Add a third block
`<XP>` that summarises XP gained and lost per stat for the same
window.

### Where to wire it

In `src/my_extensions/genesis/overview.py`:

- The overview already computes a `(start, end)` window for its
  period. Reuse the same window for the XP query — no need for a
  separate `overview_xp_queries(...)` helper.
- Add a call to `client.list_xp_events(since=<iso>, until=<iso>,
  limit=500)` after the existing statistics fetch.
- If the call fails (e.g. game layer disabled, network error), render
  a single-line note like `XP unavailable for this run: <reason>` and
  continue. **XP failures must not kill the overview.**

### Render shape

```
<XP period="{period_label}">
- Discipline: +30 (−0 loss, 3 events)
- Vitality: +12 (−0 loss, 2 sessions)
- Knowledge: +10 (−0 loss, 1 task)
- Charisma: +0
- Courage: +0
</XP>
```

Rules:

- List all five stats from `client.list_stats()`, even if no events
  fired (zero is a valid display).
- Order: match the stat config order, not event frequency.
- `+N` is the net XP (gains minus losses). Trailing `−X loss` shows
  the loss total so the user can see if the stat went into
  deficit. `Y events` or `Y sessions` is the event count, with
  the noun matching whether most events came from tasks or
  sessions (or `events` for mixed).
- For a stat with only gains and no losses: `+N (+0 loss, M events)`.
- For a stat with only losses: `−N (−N loss, M events)`.
- Negative XP is allowed in the underlying events (the system does
  not clamp), so the net can be negative. Render with a leading
  `−` and the absolute value, e.g. `−5 (−5 loss, M events)`.
- Omit any line whose XP total is zero AND has no events, only if
  you want a compact view. Default: show every stat so the user
  can see "no movement" rather than missing data.

### Aggregation

Pure-Python, in the same module. From the event list:

```python
by_stat: dict[str, dict[str, int]] = {
    s.id: {"gained": 0, "lost": 0, "events": 0}
    for s in stats_config
}
for event in xp_events:
    bucket = by_stat.setdefault(event.stat_id,
        {"gained": 0, "lost": 0, "events": 0})
    if event.kind == "gain":
        bucket["gained"] += event.delta
    else:
        bucket["lost"] += event.delta
    bucket["events"] += 1
```

Negative XP from many small losses can drive `gained - |lost|` below
zero. That is fine; display it as `−N`. No clamping at the CLI
layer.

### Placement in the overview

Insert the `<XP>` block after `<STATISTICS>` and before
`<COMPLETED_IN_PERIOD>`. The order is "summary metrics →
gamification metrics → task details". If the user has the game
layer disabled (`game.enabled = false` in `configs.yaml`), skip
the block entirely. The list_xp_events call will return the empty
list (the backend filters at game.enabled), and the block should
not render.

How to detect `game.enabled`: include it in the
`GET /api/v1/game/character` response (already exposed via
`/api/v1/game/character` → `CharacterStateOut.progress`). If the response
is reachable and has stats, the game is enabled. If it returns 403
or similar, the game is disabled and the overview should skip the
`<XP>` block.

---

## 6. Tests

Add to `tests/genesis/test_xp_cli.py` (new file):

- `xp list` with no filters returns events newest first.
- `xp list --since ... --until ...` filters correctly.
- `xp list --stat-id discipline` returns only discipline events.
- `xp list --source-task-id <uid>` returns only that task's events.
- `xp create --reason ...` succeeds with all required flags.
- `xp create --reason ...` without `--idempotency-key` fails with
  a clear error (CLI-side validation).
- `xp create --task-id <uid>` succeeds with idempotency-key
  auto-derivation (`task:{uid}:completed`).
- `xp create --session-id <uid>` succeeds with idempotency-key
  auto-derivation (`session:{uid}:stopped`).
- `xp create` with `--reason` + `--task-id` errors (must be
  exactly one of the three sources).
- `xp create --delta -10 --reason ...` succeeds and the API
  records a `kind=loss` event.

Add to `tests/test_overview_xp.py` (new file):

- `overview --period week` emits a `<XP>` block when there are XP
  events in the window.
- `overview --period week` omits the `<XP>` block when the game
  layer is disabled.
- `<XP>` block lists all five stats from config, in config order.
- `<XP>` block correctly sums gains minus losses per stat.
- `<XP>` block renders negative net XP for a stat with only losses.
- Overview completes successfully even if `list_xp_events` raises
  (failure surfaces as a one-line note, not a fatal error).

Run with `uv run pytest -q` from the repo root.

---

## 7. Skill docs update

Update `skills/productivity/SKILL.md`:

- Add `xp list` and `xp create` rows to the CLI surface table.
- Add a short note in the universal guidance: "XP events fire
  automatically on task completion and session stop. Use `xp
  create --reason` for ad-hoc rewards and penalties that don't
  fit the auto-fire pattern."
- Reference this doc (`docs/game-layer-integration.md`) for the
  overview's `<XP>` block format.

No changes needed to the agent's other skills.

---

## 8. End-to-end manual smoke test

Once the CLI changes land:

1. Start a focus session via the UI, complete a task tied to it.
2. Confirm both `genesis tasks complete <uid>` and the focus stop
   wrote XP events (visible via `genesis xp list`).
3. Run `genesis overview --period day`. Confirm the `<XP>` block
   shows the day's XP movements.
4. `genesis xp create --reason "manual -10 discipline for missed
   deadline" --stat-id discipline --delta -10 --idempotency-key
   "missed-deadline-2026-01-19"`. Confirm the event appears.
5. Re-run `genesis overview --period day`. Confirm the `<XP>` block
   shows discipline at −10.
6. Run `genesis overview --period week`. Confirm both events are
   included in the weekly window.
7. Set `game.enabled = false` in `configs.yaml`. Re-run overview.
   Confirm the `<XP>` block is absent, and the rest of the overview
   is unchanged.
---

## 9. Backfilling historical XP

Users who completed tasks and ran sessions **before** this layer shipped
have no XP events for that work. A one-time migration script populates
`xp_events` from the existing CalDAV state. The script lives in the
genesis repo (`scripts/backfill_xp.py`), not in `my-agent-skills`.

Run from the genesis repo:

```bash
uv run python scripts/backfill_xp.py --user default --dry-run
uv run python scripts/backfill_xp.py --user default
```

Flags: `--from YYYY-MM-DD`, `--to YYYY-MM-DD` (UTC window on
`completed_at`), `--tasks-only`, `--sessions-only`, `--json`. The
script uses the same idempotency keys as live events
(`task:{uid}:completed`, `session:{uid}:stopped`) so re-runs are
safe and live events aren't duplicated.

The agent does **not** need to wrap this script — it's a one-shot
user-invoked tool, not an automated workflow. The skill doc tells
the user to run it once after upgrading.

When to mention it: only on the user's first interaction with the
new game layer, or when the user notices missing XP for old work.
Don't bring it up unsolicited.
