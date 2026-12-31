---
name: genesis-productivity
description: >
  The data model and CLI usage for the genesis productivity system
  (tasks, recurring task series, projects, journals, focus sessions,
  profile, life story, and the opt-in gamification layer: stats and
  XP). Load when the user's work touches any of these, or when they
  ask for a status overview, an agenda, time tracking, or XP /
  character stats. Pairs with the `genesis` CLI (on PATH). Workflow
  routines (daily planning, daily review, monthly / yearly
  transitions, start-of-day / end-of-day) live in the
  `productivity-routines` skill.
---

# Genesis Productivity

Genesis is the user's personal productivity backend: tasks, projects,
journals, time logs (focus sessions), the user profile, the life
story, and an opt-in gamification layer (character stats and XP
events). The agent interacts with it through the `genesis` CLI.

The gamification layer is opt-in per user. A 403 from a game endpoint
means `game.enabled: false` in the server's config: the layer is
absent for this user. Treat it as a config gap (name the knob when
surfacing), skip the game sections, and move on; it is not a
transport failure.

This skill is the data model plus the CLI mechanics that `--help`
does not explain: file-backed text flags, batch input, output
conventions, journal shapes, and the common status / stats / XP
routines. For the full flag set of any command, run
`genesis <command> <subcommand> --help`. The workflow routines on top
of this data (daily planning, daily review, monthly / yearly
transitions, start-of-day / end-of-day briefings) are in the
`productivity-routines` skill.

## Setup

### Auth

`genesis auth login --api-host <url> --ui-host <url> --user <name>` (password prompted; `--host` is an alias for `--api-host`). Tokens persist to the resolved token file (chmod 600): `<cwd>/.pi/genesis-tokens.json` when `--cwd` is given, otherwise the nearest ancestor's `.pi/genesis-tokens.json`, or `$PI_CODING_AGENT_DIR/genesis-tokens.json` (else `~/.pi/agent/genesis-tokens.json`) when no ancestor has one. The token file is also the config: it records **two** full URLs —

- `api_host` — the genesis API the tokens were issued against,
- `ui_host` — the browser GUI base (the Streamlit app).

Both are recorded in the tokens file, so subsequent commands don't need `--api-host` / `--ui-host`. `genesis auth login` asks for both when they are not set yet. Subsequent commands refresh silently while the access token is valid; when the refresh token expires, run `genesis auth login --api-host <url> --ui-host <url>` again. The CLI never prompts for password mid-session. Tokens are workspace-scoped: each workspace carries its own file, so you and a collaborator can run different accounts in different workspaces. To switch servers, `genesis auth logout` then `genesis auth login --api-host <new-url> --ui-host <new-url>`.

The UI host is only an address the browser opens; it is not bound to the tokens, so it can be changed without logging in again: `genesis config set-ui-host http://p3:3000`. A token minted by one API is only valid against that API, so changing the API host means `genesis auth login`.

`genesis auth status` reports the current auth state (both hosts + the token expiry).

### Deep links

When you present a journal entry, task, project or contact in chat, hand the user the GUI link as well. The link comes from the CLI, never from memory: `genesis url journal <uid>` prints the deep link for that entry (output shape: `<ui_host>/journal/<uid>`). The `ui_host` is workspace-specific and changes; an example URL in this document (or in any other document) is a format sample, not a value to reuse. If the workspace has no `ui_host` yet, the command says so and names `genesis config set-ui-host <url>`. The chat summary stays orientation; the link is the document.

- `genesis url <kind> [<id>]` — kinds: `journal`, `task`, `project`, `contact`, `profile`, `life_story`, `character`, `dashboard`, `focus`, `calendar`, `statistics`, `settings`. Without an id the link opens the page; with an id it opens the entity (e.g. `genesis url task t-7js6hw` → `…/tasks/t-7js6hw`). A bare tail is prefixed where the kind's ids are typed.
- The link is the configured `ui_host` verbatim plus the UI's path convention; `--ui-host <url>` overrides the configured value for one call.
- `--json` gives `kind`, `id`, `url`, `ui_host`, `note`. Read the `note` when it is present: it flags a case where a page cannot carry the id.

### Datetime conventions

Three time fields, three conventions:

| Field             | Format                  | Use when                                 |
| ----------------- | ----------------------- | ---------------------------------------- |
| `assigned_date`   | `YYYY-MM-DD` (floating) | user plans to work on it that day        |
| `hard_deadline`   | ISO 8601 UTC            | firm external delivery date              |
| `scheduled_start` | ISO 8601 UTC            | appointment / meeting at a specific time |

Naive inputs (no timezone) are assumed local timezone (override with `GENESIS_TIMEZONE` env var). Date-only `hard_deadline` is end-of-day local TZ; date-only `scheduled_start` is start-of-day. Explicit offsets honored as-is. Outputs convert UTC back to local TZ and label the timestamp (e.g. `2026-01-15 17:00 PST`).

The same convention applies to every datetime filter the CLI takes (`--since` / `--until` on `xp list`, the date bounds on `tasks list` and `journals list`): pass a date, a naive ISO datetime, or an offset-aware datetime; the CLI converts to UTC for the wire.

## Data models

### Task

A unit of work, typically completable in one session. Either a **todo** or a **calendar appointment**.

**Fields:** `title`, `description` (markdown), `assigned_date` (floating), `hard_deadline` (UTC), `scheduled_start` (UTC), `duration_minutes`, `priority`, `project_id` (single link), `tags` (free-form), `completed_at` (UTC). `completed_at` is server-stamped when the status transitions to `completed` and cleared on reopen; it is set through `tasks complete` or `tasks update --status completed`.

**Status lifecycle:** `needs-action → in-progress → completed`, plus `canceled`.

**Listing:** `genesis tasks list` filters by `--status <s>`, project, search query, the date bounds above, `--tag <tag>`, and the two presence filters `--has-project` / `--no-project` and `--has-series` / `--no-series`. `--status open` is a convenience filter that fans out to `needs-action` and `in-progress`; `--status all` disables the status filter. Default pagination: `--offset 0 --limit 30`.

`genesis tasks read <uid>` has three output shapes:

- default — the full markdown block: the header, a labelled `**description:**` block, the metadata trailer, a `## Linked journals` section (one line per entry; `_No journals linked to this task._` when there are none), and an `## Activity` section (one line per activity event). An occurrence also has a `**recurrence:**` line (series UID, rule, anchor, role, horizon, occurrence date/index, series start).
- `--description` — the description body only, verbatim, byte-exact (zero bytes when the task has no description). This is the machine read: `genesis tasks read <uid> --description > f && genesis tasks update <uid> --description-file f` is an exact, idempotent round-trip.
- `--json` — the raw payload plus two extra keys, `journals` (the linked journal objects) and `events` (the activity events).

**Description update modes.** `--description` / `--description-file` replace the complete description. `--append-description` / `--append-description-file` preserve the current description and append the supplied text; append mode adds exactly one newline between a non-empty existing description and the new text, and both sides are preserved verbatim, trailing newlines included. Replace and append cannot be combined in one call; append can be combined with metadata changes such as `--status`.

### Recurrence series

A recurrent task is a **series** plus ordinary task records called **materialized occurrences**.

**The series record** (`uid` starts with `r-`) owns:

- the rule: `frequency` (`daily | weekly | monthly | yearly`) × `interval` (at least 1);
- the `anchor`: `assigned_date | hard_deadline | scheduled_start`;
- the start date and optional end date;
- the content template: title, description, project, priority, duration;
- the materialized horizon `N` (1..100): how many open future occurrences are kept ready (the server's per-user global default applies when a new series omits a count; a series can override it);
- the active state and stop reason;
- the current and next occurrence pointers.

**The occurrence `recurrence` block** describes one ordinary task's place in its series: series UID, occurrence date, zero-based recurrence index, effective horizon count, and role (`current | future | history`). An ordinary task has no recurrence block.

**Two editing surfaces — never mix them:**

- An **occurrence edit** (`genesis tasks update`) may change content (`title`, `description`, `priority`) and lifecycle (`status`) only. The five **series-owned** fields — `assigned_date`, `hard_deadline`, `scheduled_start`, `duration_minutes`, `project_id` — are refused with a 409 that names the series.
- A **series edit** (`genesis recurrences update`) is the only way to change a schedule. It re-derives every **open** occurrence from the new rule and template. Completed or cancelled history is never touched. A content-only edit to an open occurrence is overwritten by the next series edit.

**Renewal and the horizon:** renewal is facade-driven. When the current occurrence becomes terminal (completed or cancelled), the earliest open future is promoted and the tail is re-materialized to `N` open futures. Growing `N` materializes the tail; shrinking `N` cancels the farthest futures (it does not delete them). Deleting the current occurrence counts as a skipped occurrence. Monthly/yearly arithmetic clamps an invalid day to the last day of the target month, and a scheduled time keeps its local wall-clock time across daylight-saving changes.

**Series states:** `Active`, `Finished`, `Cancelled`, and `Inactive`. **Finished is not cancelled.** A finished series can be reactivated by extending/removing its end date or changing its rule; a content-only change leaves it finished. A cancelled series is **final**: updates return 409, and a new series must be created instead.

**Creation pattern:** the selected anchor field must already exist on the task. An appointed task (one with `scheduled_start`) anchors on `scheduled_start`; use `assigned_date` for a floating work day and `hard_deadline` for a firm delivery date.

### Recurring tasks — handling rules

- A 409 from `genesis tasks update` means **edit the series, not the occurrence**. Use `genesis recurrences update <series-uid>`; do not retry the occurrence with a different spelling and do not silently drop the refused field.
- **Finished ≠ cancelled.** A finished series can be reactivated by extending/removing its end date or changing its rule. A cancelled series is final and cannot be revived.
- Deleting an occurrence is **permanent** and does **not** stop the series. Its index is not reused, and the horizon is one smaller until the window is restored. Use `genesis tasks delete <uid> --cancel-series` or `genesis recurrences cancel <series-uid>` to stop the series.
- Cancelling a series leaves completed history and the current occurrence intact; it cancels the open futures after the current occurrence.
- A series content edit overwrites content-only edits made to open occurrences. Make schedule and template changes on the series.
- Renewal happens in the backend when an occurrence becomes terminal; the CLI never promotes or re-materializes occurrences itself.

### Project

An outcome-level goal spanning multiple sessions. A project has zero or more tasks; a task belongs to at most one project. A project can be created before tasks to capture the intended commitment.

**Fields:** `name`, `description`, `status`, `start_date` (floating), `deadline` (floating), `tags` (free-form), `backlog` (the designation: `{type, states}`, or absent).

**Listing:** `genesis projects list` defaults to the `open` view (`needs-action` + `in-progress`); completed and cancelled projects are hidden. Pass `--status all` to disable the status filter, or a specific status to narrow to one. `--status open` is a convenience filter, not a status. The backlog filters: `--tag <tag>` (the projects that carry the tag), `--is-backlog` / `--no-is-backlog` (the projects that do, or do not, carry a designation), and `--backlog-type <kind>` (the projects whose designation names that kind). Default pagination: `--offset 0 --limit 50`.

### Tags, the backlog designation, and the activity log

Three structured fields carry the workflow state. They are data, not
prose: the CLI writes them, the API stores them, and the SPA reads them.

#### Tags

A tag is a free-form string. Both tasks and projects carry a list of
them, and the list is a **whole-list replace** on the wire.

```bash
genesis tasks tags <uid> --tag se --tag urgent        # replace the list
genesis tasks tags <uid> --add-tag urgent            # read, merge, write back
genesis tasks tags <uid> --remove-tag urgent
genesis tasks tags <uid> --clear-tags
genesis projects tags <uid> --add-tag se
```

The four modes are mutually exclusive: one call, one mode. `--add-tag`
and `--remove-tag` may be combined (they are one merge mode); the CLI
reads the entity first, merges, and writes the whole list back.

A tag may not be empty, may not carry a comma (the comma separates the
tags in the storage encoding), and may not repeat the `state:` prefix.
The CLI refuses a bad tag **before any request goes out** — one line on
stderr, exit 1, nothing on the wire.

**At creation** the tags ride on the create command:

```bash
genesis tasks create --title "Ship it" --tag se --tag state:planned
genesis projects create --name "SE backlog" --tag se
```

`--tag` is repeatable and it is the whole list the new record starts
with. On a task it may not be combined with `--batch` (the batch mode
carries the tags in the spec instead — see Batch input format).

#### The `state:` tag (a task's stage)

A task's backlog state is one of its tags, written `state:<state>`:

```
state:planned
```

The **bare** state name (`planned`) is what the CLI takes; the tag
carries the prefix. The project's designation lists the bare names, so
the two line up.

```bash
genesis tasks tags <uid> --state planned     # writes the tag state:planned
genesis tasks tags <uid> --tag state:planned # the same, written directly
```

The state flip drops the task's other state tags (a task carries at
most one) and keeps the free-form tags. `--state state:planned` is
refused: the prefix would be doubled.

#### The backlog designation (a project)

A project may carry a **backlog designation**: a free-form kind
(`se`, `cc`, `oss`) and the list of states its tasks may carry.

```bash
genesis projects create --name "SE backlog" --tag se \
  --backlog-type se --backlog-state planned --backlog-state pr-open
genesis projects backlog <uid> --type se --backlog-state planned --backlog-state pr-open
genesis projects backlog <uid> --clear-backlog
```

The states are the **bare** names (`planned`), never the tags
(`state:planned`); the CLI refuses the prefixed form. `--clear-backlog`
removes the designation. `--type` alone keeps the current states;
`--backlog-state` alone keeps the current kind.

Discovery by kind:

```bash
genesis projects list --status all --backlog-type se
```

Several projects can carry the same kind (the SE pipeline has one per
area of software development), so the query returns a set.

#### The activity log

Every task and project carries an append-only log of activity events:
what happened to it, in order. The system writes the lifecycle records
(`created`, `status_changed`); a caller appends `progress` and `note`
records.

```bash
genesis tasks append-event <uid> --text "[SE 2026-11-02] stage landed: j-<id>"
genesis tasks append-event <uid> --text-file note.md --kind note
genesis tasks events <uid> --kind progress
genesis projects append-event <uid> --text "..."
genesis projects events <uid>
```

`--text` and `--text-file` are mutually exclusive, `-` is stdin, and the
file is read verbatim. `--kind` is `progress` (the default) or `note`;
the lifecycle kinds are the system's and are refused.

This is the record of progress — the thing an agent appends instead of
a bullet in the task description.

### Journal

A markdown note for planning, daily logs, weekly / monthly / yearly reviews, project breakdowns, or general-purpose notes.

**Fields:** `type` (`briefing | daily | weekly | monthly | yearly | project | task | misc`), `date` (creation day), `reference_date` (server-computed period anchor; empty for `project` / `task` / `misc`), `title`, `content` (markdown), `project_id` (only meaningful for `project` type), `task_id` (the linked task uid; set only on `task`-type entries).

**Entry types:**

- `briefing`: morning briefing for the day — long-to-short horizon summary plus the day's DM theme + challenges. Written by the autonomous start-of-day routine; one per day (server-enforced via periodic uniqueness). Anchored to the day itself.
- `daily`: daily journal entry for personal daily goals, time table, records, reflections. The user's day container.
- `weekly`: legacy type; the current planning layers are daily, monthly, and yearly.
- `monthly`: monthly journal entry.
- `yearly`: yearly journal entry.
- `project`: journal entries attached to a project, such as to provide notes and additional info.
- `task`: a journal entry that belongs to a specific task — the running record of work, notes, decisions and information attached to that task. Created with `--task-id <uid>`; the link is in the data, not in the task's description.
- `misc`: general purpose journal entry that does not align with any other type.

**Date normalization for periodic types:** weekly snaps to Monday of that ISO week; monthly to the 1st; yearly to Jan 1. `daily`, `project`, `task`, `misc` are as-is. A `task` entry has no period anchor and no duplicate check — several task journals may hang off one task, and each one adds a record to it. `--date` is optional on `genesis journals create`: omitted, it defaults to today (local time) and is then normalised to the period anchor for the type. Periodic types reject duplicates at the normalized date; `genesis journals create` then errors with the existing UID and a one-line recovery recipe (edit with `journals patch`, overwrite with `journals overwrite`, update metadata with `journals update-meta`, or relocate with `journals delete` + new `journals create`). `date` and `reference_date` are creation-time only.

The CLI renders period entries with a human-friendly label computed from `reference_date`: weekly as `Week of Jan 12 – Jan 18, 2026`, monthly as `January 2026`, yearly as `2026`. The label appears in `journals read` headers, `journals list` summaries, `journals create` confirmation, and missing-slot lines in the `genesis overview` journal index.

### Task-linked journals

**A journal entry can belong to a task.** The `task` entry type carries a `task_id` link, so a task's running record — the notes, decisions, plans and extra information that accumulate while the work happens — lives in journal entries that are *structurally* attached to the task.

**Create it linked, in one call:**

```bash
genesis journals create --type task --task-id t-abc \
  --title "SE t-abc: plan round 1 - 2026-11-10" --content-file plan.md
```

- `--task-id` is accepted **only** with `--type task`; the CLI rejects any other combination with an actionable message.
- The link is in the data: a task's journals are reached through the task, not through a pasted id in the task description.
- Several task journals may hang off one task: each new entry adds another record.

**Read the linked journals back:**

```bash
genesis tasks read t-abc            # the "## Linked journals" section
genesis tasks read t-abc --json     # the payload's "journals" key
genesis journals list --task-id t-abc
```

**Re-point or remove the link** (task-type entries only — the CLI checks the entry's type):

```bash
genesis journals update-meta j-abc --task-id t-new     # link to another task
genesis journals update-meta j-abc --clear-task-id     # remove the link
```

`--task-id` and `--clear-task-id` are mutually exclusive.

### Time Log (focus sessions)

Time-log entries are **focus sessions** — the unit of tracked work. The agent creates and closes them on the user's behalf: `time-log start` when the user begins working, `time-log stop` when they finish, `time-log lodge` to backfill sessions that already happened, `time-log discard` to throw away a bad start.

**Working cadence:** 25 minutes of work, 5-minute break, four work cycles, then a 15-minute break.

Each entry has:

- `start`, `due` (countdown only), `completed_at`, `status` (`needs-action | in-progress | completed | canceled`)
- `mode`: `countup` (unbounded — default) or `countdown` (bounded by `duration_minutes`; auto-stops server-side when the due time passes)
- `category`: `work | play | workout | personal | other` (default `other`)
- `task_id` (optional) — the aligned task; the flag is omitted for task-less sessions (gym, errands, calls). Starting a session with a `task_id` flips that task to IN\_PROGRESS.
- XP fires when a session is **stopped** or **lodged**.

**When to use which command:**

| User intent                                             | Command                                                                                                                          |
| ------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| "Start a session" / "I'm starting to work on X"         | `time-log start --label "..."` (add `--task-id` if there's a task; `--mode countdown --duration-minutes 50` for a bounded block) |
| "I'm done" / "stop the session"                         | `time-log stop <uid>` — bare form; `--completed-at` only if the user says they finished earlier, `--category` only to re-tag     |
| Daily review: "I worked on X from 9 to 10:30 yesterday" | `time-log lodge --label "..." --start "..." --duration-minutes 90`                                                               |
| "That start was a mistake, scrap it"                    | `time-log discard <uid>`                                                                                                         |

`time-log list` with no filter flags lists ALL entries (completed and in-progress), newest first; `--active-only` shows only running sessions; `--status <s>` exact-matches one status value. `--active-only` and `--status` are mutually exclusive. `time-log read <uid>` gives full detail (the uid in every command's output header is what `stop`/`discard` take).

**Real-time semantics — read before operating:**

- A time-log entry IS what the user calls a "session" or "focus session". "Break" is a normal session (typically `--category other`).
- Sessions are **live state, not a snapshot**. Countdown sessions auto-stop server-side when `due` passes. The user may also start/stop sessions from the GUI at any moment, in parallel with the agent.
- Re-run `time-log list --active-only` **immediately before** every `start`/`stop`/`discard`. An earlier `list` result in the conversation is stale by default.
- `stop`/`discard` on a session that already completed returns `HTTP 409`. The state moved (auto-stop or user action) — re-check `--active-only` and move on; it is not an error to fix.
- Managing sessions is the agent's job when the user asks: "start a session", "start a break", "stop it" — do it directly.
- **A running session ends only when** (a) the user asks, (b) a countdown auto-stops server-side at `due`, or (c) the user is in full autonomous mode and not around. Finishing a work item mid-session is not a reason to stop — leave it running and say so. An early stop truncates the logged time and fires XP on an incomplete block.

### Profile

The user's self-description on genesis — name, timezone, who they are and what they do, personal context. Edit via `genesis profile write/edit`; the `assistant` extension auto-loads it into the system prompt on every turn, so the agent does not re-read it on demand. Small (\~3 KB). The server takes a snapshot on every write / edit; `genesis profile history <target>` lists the snapshots and `genesis profile restore <target> --version TS` rolls one back.

`genesis profile read` serves from a local cache next to the resolved token file (`.pi/genesis-cache/`, 24 h TTL, bound to the configured API host), so a warm cache is the normal case. `--fresh` re-fetches and refreshes the cache; `write` / `edit` / `restore` drop the entry they changed. A read that is past its TTL and then fails fails the command rather than serving the stale copy.

### Life Story

The user's longer-form personal history — significant experiences, relationships, context that helps the agent handle sensitive conversations with care. Edit via `genesis profile write/edit` for `life_story`. Large (\~40 KB currently); read on demand via `genesis profile read life_story --json` when context requires it. The `assistant` extension surfaces a presence flag for `life_story` in the system prompt.

### Stat

The 5 fixed behavioral axes (gamification layer):

| Stat id      | Definition                                                                  | Exercise hints                                                   |
| ------------ | --------------------------------------------------------------------------- | ---------------------------------------------------------------- |
| `courage`    | Doing the avoided thing; starting before ready; facing discomfort           | Hard conversations, first steps on stuck work, vulnerability     |
| `discipline` | Showing up consistently; following the schedule; finishing what was started | Pomodoro sessions, deadline adherence, scheduled-task completion |
| `charisma`   | Quality time with people; real presence; deep conversation                  | 1:1s, social commitments, presence (not parallel screen time)    |
| `knowledge`  | Book learning; deliberate skill building; writing; study                    | Reading, writing, study sessions, learning a new tool            |
| `vitality`   | Gym; sleep; proper eating; recovery                                         | Workout sessions, sleep window, nutrition, rest                  |

### XP Event

The unit of book-keeping in the gamification layer. The backend fires events automatically on task completion and focus-session stop. The user / agent fires additional events ad-hoc for outcomes that don't fit the auto-fire pattern (missed objectives, surprise bonuses).

**Fields:** `uid`, `stat_id`, `delta` (signed int), `kind` (`gain` or `loss`; server-computed from `delta` sign), `source_task_id` (set iff fired by task completion), `source_session_id` (set iff fired by session stop), `reason` (set iff fired ad-hoc), `occurred_at` (UTC), `idempotency_key` (dedupes retries — auto-derived as `task:{uid}:completed` or `session:{uid}:stopped` for source-backed events; the agent supplies it for `--reason` events).

Exactly one source attribution is set: `source_task_id`, `source_session_id`, or a non-empty `reason`.

## File-backed text flags

Every flag that takes free-form prose has a `-file` counterpart:
`--description` / `--description-file`,
`--append-description` / `--append-description-file`,
`--note` / `--note-file`, `--reason` / `--reason-file`,
`--content` / `--content-file`,
`--text` / `--text-file` (the activity-event record),
`--old-str` / `--old-str-file`, `--new-str` / `--new-str-file`,
`--old` / `--old-file`, `--new` / `--new-file`.

- `-` reads stdin, so a pipe works: `cat body.md | genesis journals create --content-file - …`
- Exactly one of each pair is required; passing both is an error.
- The file is read verbatim as UTF-8, trailing newline included.
- A missing file, an unreadable file, or a file that is not valid UTF-8 is a one-line error naming the flag and the path.

Use the file form whenever the text contains quotes, backticks, `$`, `!`, globs, or newlines. It keeps the shell out of the quoting business; `$VAR`, `$(…)` and backticks expand before the CLI ever sees the text.

## Batch input format

Several commands accept `--batch <file|->` for many-at-once operations. The value is a file path or `-` to read from stdin. The file (or stdin) must contain a **JSON array**. Each entry is one item to act on.

Two shapes:

- **List of strings** — just the value you'd pass positionally (used by `tasks delete`, `tasks complete`):
  ```json
  ["uid-1", "uid-2", "uid-3"]
  ```
- **List of objects** — full spec for commands that set multiple fields (used by `tasks create --batch`, `tasks update --batch`, `journals create --batch`). For `journals create`, each spec must carry `type`, `date`, `content`; `title` and `project_id` are optional, and a `task`-type spec may also carry `task_id` (the link to the task the entry belongs to):
  ```json
  [
    {"type": "weekly",  "date": "2026-01-05", "content": "Week 1"},
    {"type": "monthly", "date": "2026-01-01", "content": "January theme"},
    {"type": "task",    "date": "2026-11-10", "content": "Worked on the thing.",
     "title": "SE t-abc: plan round 1 - 2026-11-10", "task_id": "t-abc"}
  ]
  ```

  A `task_id` on a non-`task` spec is rejected per item (the same rule as the single-item path).

A `tasks create --batch` spec may create a recurrent task by carrying the **nested wire-shape** `recurrence` object:

```json
[
  {
    "title": "Pay rent",
    "assigned_date": "2026-11-21",
    "recurrence": {
      "frequency": "monthly",
      "interval": 1,
      "anchor": "assigned_date",
      "materialized_future_count": 4,
      "end_date": "2027-11-21"
    }
  }
]
```

The anchor field named by the recurrence must exist on that item (`assigned_date` above). The same precondition is checked per item, and an error names the failing batch item.

A `tasks create --batch` spec may also carry a **`tags`** key: the whole
tag list the new task starts with (the same whole-list replace the
`--tag` flag means).

```json
[
  {"title": "Ship it", "tags": ["se", "state:planned"]}
]
```

The CLI normalises the date to the period anchor for periodic types and runs the duplicate precheck per item, aborting on the first conflict with a pointer to the existing UID.

For `tasks update --batch`, each object carries `uid` and may use either
`description` (replace) or one append key (`append_description` for
inline text or `append_description_file` for a file path):

```json
[
  {"uid": "t-4f25er", "append_description": "[SE 2026-11-09] implement landed"},
  {"uid": "t-zh9duh", "append_description_file": "/tmp/t-zh9duh-event.md"}
]
```

The replace and append keys in one item are a conflict. All batch items
are checked before any item is written. `append_description_file` follows
the same file convention as the command-line flag: the file is read
verbatim as UTF-8 and `-` means stdin. A batch that itself reads from
stdin (`--batch -`) cannot also use `append_description_file: "-"`.

An update spec may also carry a **`tags`** key: the whole tag list that
replaces the task's tags (an empty list clears them). It follows the
patch convention below like every other key — an absent `tags` key
changes nothing.

```json
[
  {"uid": "t-4f25er", "tags": ["se", "state:planned"]}
]
```

The tags are validated with the same rules the `--tag` flag uses (no
empty tag, no comma, no doubled `state:` prefix), so a batch cannot
write a corrupt tag either.

**What a field value means in an update spec.** The API's patch
convention is that a `null` in the body CLEARS the field. So the batch
spec draws a hard line between "not supplied" and "clear":

- A key that is **absent** — or present with a **`null` value** — means
  *not supplied*. The field is left exactly as it is. `"project_id": null`
  does **not** unlink the task from its project; it changes nothing.
- A **`clear_*` key set to `true`** is the only way to clear a field.
  The supported clear keys are `clear_assigned_date`,
  `clear_scheduled_start` and `clear_project_id`; each one clears its
  field and nothing else.

```json
[
  {"uid": "t-1", "title": "Renamed", "project_id": null},
  {"uid": "t-2", "title": "Detached", "clear_project_id": true}
]
```

The first item only renames the task — the `null` is ignored. The second
item clears the project link. Giving a field both a value and its clear
key (`"project_id": "p-1"` together with `"clear_project_id": true`) is
an error and names the item.

`tasks update` and `tasks delete` take the UID as an **optional**
positional argument: exactly one of a UID argument and `--batch` is
required. Passing both, or neither, is an error. `tasks complete`
follows the same rule.

```bash
echo '["uid-1", "uid-2"]' | genesis tasks complete --batch -
cat updates.json | genesis tasks update --batch -
cat uids.json | genesis tasks delete --batch -
cat weeks.json | genesis journals create --batch -
```

**Batch errors.** `tasks update --batch` and `tasks complete --batch`
send the whole batch as one request. The items are applied in order; the
first failing item stops the batch and is reported as
`Failed at item <uid>: <detail>`. The items applied before it stay
applied — a batch is not atomic. A series-owned field on an occurrence
fails the same way it fails in the single-item path, and the message
points at `genesis recurrences update <series-uid>`.

A batch file that is not valid JSON, or that does not hold a JSON array,
is a one-line error naming the flag — not a stack trace.

## Output conventions

- **Default**: markdown. If the state may have changed between your read and your write, re-read before mutating.
- **`--json`**: machine-readable JSON — the raw payload, nothing else.

**Pagination footer.** List output ends with `_Showing N of M total (limit=L, offset=O, has more=yes|no, <filter>=<value>, ...)._` so the agent always knows which page it's on, whether more pages are available, and which filters are currently narrowing the result set. The footer still appears on an empty result set (with `N=0` and the filter values).

**Filter header (`genesis tasks list`).** The markdown output starts with `_Filters: status=…, project_id=…, search_query=…, …._` — the conditions that were actually applied, so you can see what was searched for without parsing the footer. `--status open` shows as `status=open (needs-action|in-progress)`; `--status all` shows as `status=all`. Date and datetime bounds are shown in local time. With `--json` the same conditions are in the `filters` object.

**Empty results (`genesis tasks list`).** An empty result set says plainly *why* it is empty:

| Wording                                                                                 | Means                                                                                           |
| --------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------- |
| `No task matches these filter conditions.`                                              | The filters excluded everything — the tasks may exist, but not under these conditions.          |
| `No tasks on this page — N task(s) match the filter conditions; retry with --offset 0.` | You are past the end of a non-empty result set — re-run with `--offset 0`.                      |
| `No task found — the task list is empty.`                                               | Nothing narrowed the list at all (e.g. `--status all` on its own) — there is genuinely nothing. |

The other list commands emit `No <type> found.`

**Task blocks.** `genesis tasks read <uid>` renders a `## Linked journals` section after the metadata trailer — one line per linked journal entry, with the journal id — and an `## Activity` section, one line per activity event (kind, timestamp, text).

## Commonly used routines

**Current status — `genesis overview`.** The workhorse for "where do things stand":

```bash
genesis overview --period day|week|month|year [--offset N] [--reference-date YYYY-MM-DD]
```

It returns a composite markdown report: a `<JOURNALS>` slot index (one labelled line per expected journal, `[uid] (N KB)` or `[missing]`; journal content is never in the overview), the task buckets (day: past deadlines / upcoming deadlines / upcoming appointments / assigned; other horizons: a flat list), a `<COMPLETED_IN_PERIOD>` block, a `<STATISTICS>` block (the focus-session rollup; its period defaults to `this-week` for day/week, `this-month` for month, `all-time` for year, override with `--stats-period`), and an `<XP>` block when the game layer is active (the per-stat XP rollup for the overview window). Direction is automatic: past windows read in review mode (completed tasks included), current or future windows in plan mode. Journal content is read with `genesis journals read <uid>`.

**Focus-session rollup — `genesis stats`.**

```bash
genesis stats [--period this-week|this-month|last-30-days|all-time] [--top-n N] [--recent-limit N]
```

KPIs, daily activity, top tasks by time, per-category, recent sessions. When the game layer is active, the output carries a `## XP` section: the per-stat XP delta (net, loss, event count) for the stats period's window, plus a dig-in pointer naming the exact `genesis xp list --since <start> --until <last-day>` command for the individual events of that period.

**Current XP levels — `genesis xp show`.**

Per-stat XP totals, levels, labels, and progress to the next level, computed server-side from all stored events, plus a trailing line that states the next level's cumulative threshold (fetched from the server's level curve). This is the command for level-up detection between runs and for "where do I stand on each stat."

**XP events for a period — `genesis xp list`.**

```bash
genesis xp list [--stat-id <id>] [--kind gain|loss] [--source-task-id <uid>] [--source-session-id <uid>] [--since <d>] [--until <d>]
```

Newest first; `--since` / `--until` accept local dates or ISO datetimes (the CLI converts to UTC). Use the bounds the `## XP` section of `genesis stats` prints, or the overview window's dates.

## Journal shapes

Daily, monthly, and yearly journals have a defined section structure. The agent patches / creates these sections by name using `journals patch` (with the section heading as `--old-str`).

### Briefing

The morning-briefing journal entry — one per day, anchored to the day itself. Written by the autonomous start-of-day routine.

```
## Briefing          (written by start-of-day routine)
## DM Objectives     (written by start-of-day; patched by daily planning if user overrides)
```

The briefing is the autonomous morning output: long-to-short horizon summary plus the day's DM theme + challenges. The briefing's `## DM Objectives` is the baseline that end-of-day's `## DM Review` evaluates. Daily planning may patch the briefing's `## DM Objectives` in place to override the theme / challenges.

The briefing entry is fetched by the day overview and rendered under `<BRIEFING_JOURNAL>`. Briefings are not part of the week / month / year horizons.

### Daily journal

```
## Plan                (written by daily planning — pinned commitments + ordered task list)
## Notes               (user writes throughout the day — the user's freeform content)
## Day Summary         (written by daily review; if missing, end-of-day writes a lean auto-summary)
## Reflection          (written by daily review only — user's verbatim words; absent if daily review didn't run)
## DM Review           (written by end-of-day routine, always)
```

The daily journal is the user's day container — what they planned, what they did, the day's reflection. `## Plan` (5 time slots) is written by interactive daily planning; `## Day Summary`, `## Reflection`, `## DM Review` are written by end-of-day routines. `## Notes` is the user's freeform content.

Daily planning is the routine the user runs interactively to set the day's plan. End-of-day (autonomous) writes the closing bookends unless the interactive daily review already wrote them (soft-merge).

### Monthly journal

```
## Themes              (3–5 broad outcomes, written during monthly transition planning)
## Focus Areas         (3–5 project-level focuses, written during monthly transition planning)
## Closing Notes       (written during monthly transition close-out)
```

### Yearly journal

```
## Themes              (3–5 broad outcomes, written during yearly transition planning)
## Closing Notes       (written during yearly transition close-out)
```

## Game layer (life gamification)

### Auto-fire

The backend fires XP events automatically on:

- **Task completion** — `source_task_id` set on the event; `reason` empty.
- **Focus session stop** — `source_session_id` set on the event; `reason` empty.

The agent does not fire a second event for an outcome the auto-firer already covered. The agent fires for outcomes the auto-firer can't see: missed objectives (penalties) and surprise bonuses. The operational rules for that are in the `productivity-routines` skill's end-of-day routine.

### Current XP and levels

Per-stat XP totals, levels, labels, and progress to the next level are computed server-side from all stored events; fetch them with `genesis xp show`. The trailing line of the report states the level thresholds from the server's level curve, so level-up detection between runs is a comparison of two `xp show` outputs, not a sum of events.

The period views of XP:

- a period's individual events: `genesis xp list --since <date> --until <date>`
- the stats period's per-stat delta: the `## XP` section of `genesis stats`
- the overview window's per-stat rollup: the `<XP>` block of `genesis overview`

The level curve is a server-side constant, fetched via `GET /api/v1/game/curve` (inside `xp show`); it is not a value to carry in a document.

### Per-stat labels

Each stat has its own vocabulary, level 1 → 10. `genesis xp show` carries the current level's label on each stat line; the table below is the reference for the rest of the vocabulary.

| Level | courage    | discipline   | charisma    | knowledge | vitality    |
| ----- | ---------- | ------------ | ----------- | --------- | ----------- |
| 1     | Cowardly   | Chaotic      | Withdrawn   | Unaware   | Fragile     |
| 2     | Hesitant   | Erratic      | Awkward     | Curious   | Weakening   |
| 3     | Cautious   | Inconsistent | Approaching | Learning  | Recovering  |
| 4     | Responsive | Steady       | Personable  | Informed  | Stable      |
| 5     | Brave      | Consistent   | Charming    | Educated  | Healthy     |
| 6     | Bold       | Disciplined  | Magnetic    | Learned   | Robust      |
| 7     | Valiant    | Focused      | Captivating | Scholarly | Thriving    |
| 8     | Heroic     | Masterful    | Influential | Erudite   | Resilient   |
| 9     | Intrepid   | Exemplary    | Iconic      | Sage      | Unstoppable |
| 10    | Legendary  | Legendary    | Legendary   | Legendary | Legendary   |
