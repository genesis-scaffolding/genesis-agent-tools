---
name: subagent
description: >
  Spawn and manage pi subagents from the CLI. Use when the user asks to
  delegate work to a subagent, run a task in the background, fan out a
  batch of independent tasks, resume an earlier agent session, check on a
  running job's progress, or inspect what a subagent produced. Triggers on:
  "spawn an agent", "run this in the background", "fan out X tasks",
  "resume job s-xxxxx", "continue that agent's session", "check job s-xxxxx",
  "what did the background agent do?", "subagent", "delegate",
  "background job".
---

# Subagent CLI

Spawn and manage pi subagents from the CLI. The `subagent` CLI ships via
the my-extensions Python package and is invoked through the bash tool.

## The model

**Main agent vs subagent.** The caller of this CLI — the pi session you
are in — is the **main agent**. `subagent spawn` starts a separate pi
process in a working directory of your choice; that process is the
**subagent**. It is a fresh session with none of your memory: its world
is the prompt you give it plus whatever its working directory provides
(AGENTS.md, project skills, local config). Choosing the working
directory is choosing what the subagent knows.

**Jobs.** Every spawn — and every resume — is a **job**: a record in a
local job store that tracks status, model, working directory, elapsed
time, exit code, and final answer. The CLI is a job manager: start
(`spawn`), continue (`resume`), inspect (`list`, `status`, `peek`), wait
(`result`), stop (`kill`). Sync and background runs both mint records,
so every run is addressable afterwards by its job id.

**Sync vs background.** Sync (the default) **blocks your turn** until
the job finishes and prints the result. Background (`--background`)
prints the job id immediately and exits; the job keeps running and you
inspect it later. The choice is about whether you intend to hold your
turn to collect the result — see the Waiting playbook.

**Resuming.** A job id is the subagent's pi **session id**, so a
finished job can be continued: `subagent resume <id> --message "..."`
appends a new message to the *same* session file, and the agent keeps
its full prior context without re-exploring. A resume is a light fork of
a spawn (sync or background, mints a new job chained to the original).
Two guards: a **live job cannot be resumed** (two writers on one
transcript corrupt it — wait for it to finish or `kill` it first), and a
resume runs in the **original job's working directory** (there is
deliberately no `--cwd` override: sessions are per-project).

**The job's files.** Under `~/.pi/agent/subagent-jobs/<job-id>/`:
`job.json` (the record) and `events.jsonl` (pi's JSON event stream,
written live, truncated on completion to the last 500 boundary events /
2 MB — use `peek` to read it). The subagent's full conversation is in
pi's own session file, replayable with `pi --resume <job-id>`. A TTL
sweep runs on every CLI call: terminal jobs older than 7 days are
deleted (orphans get 30).

## The callback channel

A background job that finishes **wakes the session that dispatched it**.
You do not have to poll for it.

**How it works.** `subagent spawn --background` captures the dispatching
pi session (`PI_SESSION_ID`) and launches a small per-job watchdog next
to the job. The watchdog waits for the job's death, settles the job
record through the usual lazy exit path, and drops a small `job.finished`
envelope into that session's inbox
(`~/.pi/agent/inbox/<session-id>/pending/`). A global pi extension
(`inbox-delivery`) polls **its own** session's inbox every 15 seconds,
claims what it finds (an atomic rename, so a callback is delivered
exactly once), and hands it to you as a system event:

```
[SYSTEM EVENT — delivered by the inbox; this is not a message typed by the user]
Background job s-7k2mf ("investigate the X repo") finished: ok, 3m12s.
Excerpt: ...
Run `subagent result s-7k2mf` for the full output.
```

**What you do with it.** Run `subagent result <id>`, check the output,
carry on. That is the whole cycle — no polling, no sleeping.

**The pull path.** The envelope lives on disk, so nothing is lost when
the dispatching session is gone (window closed, host restarted).
`subagent list` shows a **Pending callbacks** section with every
undelivered envelope (id, type, target session, whether that session
still exists, age) — that is how a callback is collected when nobody
was there to receive it. Delivered envelopes are swept after 7 days,
undelivered ones after 30.

**Sync spawns get no callback.** A sync run blocks the CLI, which prints
the result directly; a callback there would be a duplicate. Only
`--background` runs produce envelopes.

## CLI overview

| Command | Purpose | Use when |
|---------|---------|----------|
| `subagent spawn` | Run one or more pi subagents | Delegating work, blocking or background |
| `subagent resume` | Continue an existing job's session | Iterating on what that agent already did |
| `subagent list` | Show running, recent, and orphaned jobs, plus pending callbacks | Checking what's active |
| `subagent status` | One-line status for a job | Quick pulse check |
| `subagent peek` | Boundary-event digest of a job | Inspecting what a job has done so far |
| `subagent check` | ACTIVE / NO-PROGRESS verdict for a job | Deciding whether a running job is looping |
| `subagent tail` | Live follow of the event stream | **Human** watching a job in real time (blocks) |
| `subagent result` | Final output + exit code (waits on request) | Getting the finished product |
| `subagent kill` | SIGTERM → grace → SIGKILL the process group | Stopping a runaway job |
| `subagent models` | Show the configured model catalog | Checking or setting model preferences |

`--json` is implemented for `spawn`, `list`, `status`, `result`, and
`check`. The other commands render text only.

**Key flags:**

| Flag | Default | Meaning |
|------|---------|---------|
| `--cwd DIR` | the CLI's own cwd | Working directory the subagent starts in. It is the subagent's world: its project, its AGENTS.md/skills, and where its bash commands and relative paths land. |
| `--model NAME` | pi default | Catalog archetype name (preferred) or a raw model string passed to pi. See [Choosing a model](#choosing-a-model-archetypes-and-the-spawn-time-protocol). |
| `--provider P` / `--thinking L` | — | Override the catalog entry's provider / thinking level. |
| `--timeout S` | none (unbounded) | Per-task timeout in seconds, honoured exactly. No default: a bound is a deliberate choice. |
| `--yolo/--no-yolo` | yolo | Inject `PI_PERMISSION_AUTO=1` (bypass the permission gate). `--no-yolo` for read-only delegation. |
| `--background` | false | Return the job id immediately; don't block. |
| `--parallelism N` / `--on-failure` | 1 / continue | Batch only: concurrent subagents (max 16); `abort` cancels not-started and best-effort kills running on first failure. |
| `--message TEXT` / `--verify` | required / off | resume: the new message; `--verify` prepends a stale-context warning. |

**Setup (one-time):** the CLI ships via `uv tool install -e .` from the
my-extensions repo. Pre-flight: every `spawn` checks that `pi` is on
PATH; if it isn't, you get a clear install message — do not install pi
yourself, tell the user.

**What the CLI does not do:**

- **No push from the CLI itself.** The CLI never interrupts you; the
  *callback channel* does (see The callback channel): a background job
  that finishes wakes the session that dispatched it. Without that
  extension installed, you poll (`result`, `peek`, `list --active`) or
  hold the turn (sync).
- **`check` never kills because of the verdict.** It reports a verdict
  (ACTIVE / NO-PROGRESS); acting on it is your decision, not the CLI's.
  It does share `peek`'s lazy exit patch, so a job that is already past
  its `--timeout` is stopped at that point — the pre-existing lazy path,
  not the verdict.
- `tail` is a human tool (it blocks); agents use `peek`.
- A sync **batch** does not mint a job record per task, so its tasks are
  not individually addressable.
- Real-time cross-machine watching: the events file is the structured
  source of truth; `pi --resume <job-id>` is the interactive view.

### spawn

```
subagent spawn --prompt "task description"
subagent spawn --prompt "task" --background
subagent spawn --prompts tasks.json --parallelism 4 --on-failure continue
```

Exactly one of `--prompt` (single) or `--prompts` (JSON array, batch) is
required. Sync mode blocks until all tasks finish, prints the result
markdown, and **exits non-zero when no task succeeded**. Both modes mint
job records; the job id(s) are printed and addressable afterwards.

### resume

```
subagent resume s-7k2mf --message "also rename the helper"
subagent resume s-7k2mf --message "..." --verify
subagent resume s-7k2mf --message "..." --background
```

Continues the session of an existing job (see The model). A resumed job
shows `Resumed session of: s-xxxxx` in `status` / `result`.

### list / status / peek / tail

```
subagent list [--active] [--limit 10]
subagent status s-7k2mf
subagent peek s-7k2mf [--lines 10] [--full]
subagent tail s-7k2mf [--timeout 60] [--timeout 0]
```

`list` shows running first, then recent; orphaned jobs (recorded process
verified gone, outcome undetermined) are surfaced with a warning — they
are *not* still running, so don't `kill` them, inspect with `result` /
`peek`. `status` gives one-line state, elapsed, PID, and (if finished)
the answer snippet, plus the last 40 lines of stderr if any. `peek` is
the structured digest of the last N **boundary events** (`message_start`
/ `message_end`, `tool_execution_start` / `tool_execution_end`,
`turn_start` / `turn_end`; the ~90% transient deltas are excluded), and
it *heals* the record (lazy exit patch, lazy timeout enforcement), so it
is the safe poll. `tail` live-renders the stream for a human;
`--timeout 0` reads once.

`list` also ends with a **Pending callbacks** section when the inbox
holds undelivered envelopes — the pull path for a callback whose
dispatching session was not there to receive it.

### check

```
subagent check s-7k2mf [--results 5] [--windows 3] [--json]
```

`check` answers one question about a job: *is it still producing output,
or is it repeating itself?* It reads the job's event stream, compares the
last M windows of tool results (M = `--windows`, default 3; only the last
K results per window take part, K = `--results`, default 5), and prints
one of two verdicts:

- **ACTIVE** — new tool output, or new turn content.
- **NO-PROGRESS** — the same tool result repeats across all M windows
  and no new turn content appeared in them.

The verdict is the **first word** of the output; the lines below it are
the evidence (the repeated result, the window span, the last turn
timestamp):

```
NO-PROGRESS  s-7k2mf  (job RUNNING, 12m04s elapsed)
  3 windows compared, 3 tool results, 1 result repeated in 3/3 windows
  repeated:  bash  "562 /tmp/plan.md"
  window span: 2026-11-17 13:12:03 → 13:42:11 ACST (30m08s)
  last turn:   2026-11-17 13:42:11 ACST (2m03s ago)
```

**`check` reports; you decide.** It never kills a job *because of the
verdict*, never waits, and never polls in a loop — one call, one
verdict, exit code 0 for both verdicts. It does share `peek`'s lazy exit
patch, so a job that is already past its `--timeout` is stopped at that
point (the pre-existing lazy path, not the verdict — the record is
patched to `killed` with reason `timeout`). When there are fewer than M
comparable windows the verdict is ACTIVE: not enough evidence to call a
job looping. The exact rule is pinned in the my-agent-skills repo note
`docs/plans/subagent-progress-check.md`.

### result / kill / models

```
subagent result s-7k2mf [--timeout 300]
subagent kill s-7k2mf
subagent models [--all]
```

`result` prints the final output and exit code; if the job is still
running it waits up to `--timeout` seconds (default: **indefinite**).
When the timeout is exceeded it exits with an error — **the job is still
running**, try again or kill it. `kill` signals the job's whole process
group and verifies the death before reporting. `models` shows the
resolved catalog (and `--all` runs `pi --list-models`); it takes a
`--cwd` to inspect a specific workspace's catalog.

### Status values

| Status | Meaning |
|--------|---------|
| `PENDING` | Record written, child not started yet |
| `RUNNING` | Child is alive |
| `OK` | The run emitted the completion marker (`agent_settled`) |
| `INCOMPLETE` | The run died **without** the completion marker. Any text shown is the agent's last message, **not** a finished answer |
| `FAILED` | Error event, non-zero exit, or no usable output |
| `KILLED` | Terminated (timeout / kill) |
| `ORPHANED` | Process vanished with no determinable outcome |

`INCOMPLETE` is deliberately conservative: absence of the completion
marker is never reported as success.

## Playbook

### Where to spawn: choose the subagent's world

- **Same working directory — a copy of yourself.** Spawn without `--cwd`
  (or in your own directory) to make a subagent that has the same
  AGENTS.md, skills, and tools you have: essentially a second you. Use
  it for parallel work you could do yourself — e.g. clone and
  investigate a repository while you keep working in this session.
- **`--cwd` into a directory — a specialist in that directory.** The
  subagent picks up whatever that directory defines (its AGENTS.md, its
  skills, its conventions) but does **not** have this session's tools
  and instructions. Use it to "summon an expert": e.g. spawn a
  subagent inside a knowledge-base directory to do the recon — it
  returns the answer **with the source file paths**, so you can check
  the sources yourself, and your own context stays clean.
- A subagent's world is exactly the prompt, the working directory, and
  the repository(s) inside it. Anything it needs that lives outside
  that world (notes from other systems, plans stored elsewhere) must be
  written by **you** into files it can read, with the paths named in
  the prompt.

### Which mode: sync or background

- **Interactive session, don't want to block the conversation:**
  `--background`. Dispatch, keep talking to the user; the callback
  tells you when the job is done (see The callback channel).
- **Non-interactive / automated session:** fan out with `--background`
  (single dispatches or `--prompts` + `--parallelism`) and let the
  callbacks wake you — you may end your turn with jobs in flight (see
  the Waiting playbook).
- **Sync is the simplest correct choice when you are going to wait for
  the result right away anyway** and the job is short.

### Waiting in non-interactive sessions

**The default is the callback, not a wait.** Dispatch with
`--background`, record the job id, and keep working. When the callback
system event arrives, run `subagent result <id>`, verify the output, and
carry on. Do not sleep, do not poll in a loop, do not schedule a
re-check — the callback *is* the mechanism; a poll is a second,
competing mechanism.

Because the callback wakes the session, **you may end your turn with
jobs in flight**. What does not change: **record the job ids** (in the
task, the handover, wherever the next session will look). A crashed host
loses the watchers too, and the job records are the recovery path.

**Fallback: bounded waits, at most 5 minutes each.** Use the bounded-wait
loop only when

- the inbox extension is not installed (no callback will arrive), or
- you need the result *now*, before a callback could have come.

`subagent result <id> --timeout 300` blocks until the job finishes or 5
minutes pass; on timeout it errors out and the job is still running —
just call it again. `peek` is the cheap in-between check. A 5-minute
wait followed by the next tool call is *activity*, which keeps your turn
alive well inside the harness's inactivity ceiling; one long sleep or
one long unbounded block risks the harness killing the turn mid-job. It
is better to poll every 5 minutes than to wait long and be interrupted.

How to tell which case you are in: `subagent list` shows a **Pending
callbacks** section only when the inbox is in use. If no callback ever
arrives and no pending-callback section shows up, you are running
without the delivery extension — use the fallback.

- **Fan-out limit: at most 2 concurrent subagents** unless told
  otherwise. Wait for a result before dispatching the next wave.
- **When a result comes back as a failure** (`FAILED`, `INCOMPLETE`, or
  an empty/incomplete answer): treat it as a failed dispatch. Fix the
  cause and re-dispatch (resume with the specific failure, or fresh if
  the session's context is the problem).

### Resume or re-dispatch

**Resume** when you are iterating on what the session just built (small
changes, follow-up fixes) or continuing an investigation whose findings
are still worth having — the session already knows what it wrote.

**Re-dispatch** when the session's view may be stale (the repo moved
on, another agent committed since, it died mid-change — use `--verify`
if you resume anyway), when the accumulated context is now baggage, or
when you want a fresh perspective.

### Failure modes to expect

- **`pi` not on PATH:** clear install message. Tell the user.
- **Catalog name not found:** warning on stderr; the raw string is
  passed to pi anyway, so pi's error is the definitive one.
- **Job orphaned:** the process is *not* running — inspect, don't kill.
- **`result --timeout` exceeded:** the job is still running — try again
  or kill it.
- **`INCOMPLETE`:** the text is the agent's *last* message, not a
  finished answer — treat as failure, re-dispatch if the answer
  matters.
- **Background `--timeout` is lazy, not timely:** it is enforced the
  next time a store-touching command walks the record. With nobody
  looking, an over-time job keeps running — re-check, or kill
  explicitly.
- **No callback arrived:** either the delivery extension is not
  installed, or the dispatching session is gone (its envelope is still
  on disk). Check `subagent list` for the **Pending callbacks** section,
  then fall back to bounded waits.

## Choosing a model: archetypes and the spawn-time protocol

Model selection is an explicit part of dispatch. Before every `subagent
spawn`, the agent classifies the task, picks an archetype, and only
then spawns.

### Archetypes

Four canonical roles. The catalog (below) binds a real provider/model to
each name. Spawn with the archetype name (`--model cloud-strong`), never
with a raw model string, so re-pointing a role never changes how
dispatch works.

| Archetype | Where | Capability | Typical speed / context | Use for |
|-----------|-------|------------|-------------------------|---------|
| `cloud-strong` | Cloud | Strongest reasoning | Fast, large context | Cognitive-heavy work: reviews, plans, architecture, hard diagnosis |
| `cloud-weak` | Cloud | Good reasoning (roughly local-strong) | Fast, large context | Non-sensitive multi-step work: implementing code, investigating codebases, web research, information gathering |
| `local-strong` | Local | Good reasoning | Moderate to slow, moderate context | Cognitive-heavy work that is sensitive and cannot go to the cloud |
| `local-weak` | Local | Decent to moderate reasoning | Reasonable, small but workable context | Worker tasks that must stay local and need little reasoning |

**Privacy boundary.** Cloud archetypes transmit the prompt, tool output,
and file contents to an external service. A task that touches the
user's private data or contacts is local-only. When a task's scope could
drift into sensitive material mid-run (e.g. "investigate my KB"), treat
it as sensitive.

**Cognitive-heavy vs worker.** Cognitive-heavy means quality depends on
deep reasoning: design, review, planning, cross-system diagnosis. Worker
means the work is mechanical once direction is set: edits, tests,
research, file operations.

### Allocation defaults

1. Sensitive task → local tier: `local-strong` if cognitive-heavy,
   `local-weak` if worker.
2. Non-sensitive task → cloud tier: `cloud-strong` if cognitive-heavy,
   `cloud-weak` if worker.
3. A user override always wins: if the user names a model or archetype,
   or says "use local", follow that even against the defaults.
4. Fallback: no catalog, the user declined to configure, or the named
   model does not resolve → spawn with **no `--model` flag**, so pi's
   own default applies. Never block a task on model configuration.

### Pre-spawn protocol

1. Run `subagent models` (reads the local catalog; `--all` also runs
   `pi --list-models`). The catalog is resolved against the
   **dispatching** working directory (where the spawn command runs),
   not against the spawn's `--cwd`: the subagent never reads the
   catalog, so a worktree without its own
   `.pi/subagent/models.yaml` loses nothing. Keep one catalog in the
   workspace you dispatch from.
2. If the needed archetype is in the catalog: allocate per the defaults
   and spawn.
3. If the catalog is missing or the archetype is absent, ask the user
   once, offering three options: **configure it** (bootstrap the
   catalog, below); **skip, use default** (spawn without `--model`);
   **use this model** (spawn with the given name). A "skip" answer is
   remembered for the session; do not re-ask.

### Bootstrapping the catalog

When the user chooses to configure:

1. Ask which archetypes they want (minimum: the two they will actually
   use) and, for each, the provider and model. Local models usually
   inherit pi's default provider, so they often need only `model:`.
   Suggest candidates from `subagent models --all`.
2. Draft the YAML, show it, get confirmation.
3. Write it to `<cwd>/.pi/subagent/models.yaml` (per-workspace).
4. Verify with `subagent models`.

Starter shape:

```yaml
# No `default:` on purpose: an unflagged spawn falls through
# to pi's own default model.
models:
  cloud-strong:
    provider: <provider>
    model: <model>
  cloud-weak:
    provider: <provider>
    model: <model>
  local-strong:
    model: <local model>
  local-weak:
    model: <local model>
```

## Model catalog

A YAML file at one of two fixed locations (first found wins):

```
<cwd>/.pi/subagent/models.yaml       # workspace
~/.pi/agent/subagent/models.yaml     # global
```

For **spawn**, `<cwd>` is the process's working directory (see the
pre-spawn protocol); the `subagent models` command's `--cwd` inspects a
named workspace.

Resolution chain:

1. `--model` given, name in catalog → use that entry's
   provider/model/thinking.
2. `--model` given, not in catalog → pass the raw string to pi, warn on
   stderr.
3. `--model` omitted, catalog has `default:` → use the default entry.
4. No catalog, or no `default:` → pass nothing; pi uses its own default.

Do not set a `default:` entry unless the user explicitly wants unflagged
spawns to land on a specific model rather than pi's own default.

## Timeout semantics

**There is no default timeout.** `--timeout` is opt-in: without it a run
is *unbounded* — a deliberate choice (a silent ceiling once killed a
legitimate long-running build).

| Mode | Timeout behaviour |
|------|-------------------|
| No `--timeout` (the default) | **Unbounded.** Sync blocks until the child exits; a background job is never killed by the timeout path. |
| Sync | With `--timeout S`: a hard cap. On expiry the whole process group is signalled (SIGTERM → grace → SIGKILL), so no grandchild survives. |
| Background | With `--timeout S`: enforced **lazily** by the next store-touching command (`list`, `status`, `result`, `peek`, `check`, `tail`). There is no daemon, so the bound holds only *as long as somebody looks* — it is **not timely**. |

## Event model

pi is spawned with `--mode json`. Its stdout is redirected to
`~/.pi/agent/subagent-jobs/<jobid>/events.jsonl` directly (an fd, not a
pipe), in **both** modes:

- **Live peek works** — the events file is written as pi runs.
- **No pipe deadlock** — pipes block when the buffer fills; fd
  redirection avoids it.
- **The job id is the pi session id** — the full conversation is in a
  known session file, resumable via `subagent resume` or
  `pi --resume <jobid>`.

On completion the events file is truncated to the last 500 boundary
events, capped at 2 MB (dropped from the front; the completion marker is
never dropped). The full replay is in the session file.

## Machine-readable output (`--json`)

```bash
subagent spawn --prompt "..." --json
# {"job_id": "s-7k2mf", "status": "ok", "exit_code": 0,
#  "final_answer": "...", "duration_ms": 1234, "stderr": "", "error_message": null}

subagent list --json
# {"jobs": [ {"id": ..., "status": ..., "model": ..., "prompt": ...,
#              "elapsed_s": ..., "pid": ..., "exit_code": ...,
#              "final_answer": ..., "reason": ..., "boot_id": ...} ],
#  "orphaned": ["s-xxxxx"], "quarantined": ["s-yyyyy"],
#  "pending_callbacks": [ {"id": "cb-xxxxx", "type": "job.finished",
#                          "target_session": "01a26d02-...",
#                          "target_session_alive": false,
#                          "age_s": 7200.0, "text": "...",
#                          "payload": {...}} ]}

subagent status s-7k2mf --json   # the job fields plus "stderr"
subagent result s-7k2mf --json
# {"id": ..., "status": ..., "exit_code": ..., "final_answer": ...,
#  "reason": ..., "waited_s": 0.0, "stderr": "..."}

subagent check s-7k2mf --json
# {"id": ..., "verdict": "ACTIVE", "active": true, "reason": "...",
#  "job_status": "running", "elapsed_s": 12.1, "windows_compared": 3,
#  "results_per_window": [1, 1, 1], "total_results": 3,
#  "repeated": {...}, "new_turn_content": false,
#  "window_span": {"start": "...", "end": "...", "seconds": 120.0},
#  "last_turn_at": "...", "last_turn_age_s": 12.0, "call_hint": null}
```

`spawn --json` in `--background` mode prints `{"job_id": "s-xxxxx"}`
(a batch prints `{"job_ids": [...]}`); `resume --json` prints the new
job id plus `session_id` and `resumed_from`.

## Limitations

- **No default timeout.** Without `--timeout` a run is unbounded in
  both modes. Pass `--timeout` explicitly when you want a bound.
- **Background `--timeout` is lazy, not timely.**
- **The callback needs the delivery extension.** Without the
  `inbox-delivery` extension installed, a background job still runs and
  its record is still correct, but nothing wakes you: use the
  bounded-wait fallback.
- **A callback is a notification, not a record.** The job store stays
  the source of truth in every failure mode — a lost, undelivered, or
  never-written envelope never changes what the job record says.
- The job store grows to at most ~7 days of completed jobs (30 for
  orphans) before TTL sweep removes them. The full conversation is
  preserved in the session file (pi's own storage).
- Orphan detection depends on the job record having been written before
  the process died. A process that dies before `job.json` is written is
  not detectable.
