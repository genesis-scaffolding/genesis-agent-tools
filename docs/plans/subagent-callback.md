# Subagent callback: push delivery of job completion to the dispatching session

> **Design note.** This document pins the design of the callback channel:
> a background subagent job, when it finishes, wakes the pi session that
> dispatched it, without the dispatcher polling. The tool side will live in
> `src/my_extensions/subagent/` (Python) and `extensions/inbox-delivery/`
> (TypeScript pi extension); the procedure ("how to wait, what a callback
> message means") will live in `skills/subagent/SKILL.md`.
> If the implementation and the skill drift, **this note is the contract**.

Status: design settled 2026-12-13, not yet coded.

## 1. The problem

Today the dispatcher of a background job has exactly three options, all of
them broken in a different way:

- **Fire and forget.** "I've dispatched it, I'll let you know when it's
  done." The LLM cannot act without an incoming turn, so the promise is
  never kept unless the human nudges.
- **Remember to poll.** Works only if the dispatcher happens to think of
  the job on a later turn. Under load or after a context compaction the
  job id is forgotten and the work orphans.
- **Block or sleep-poll.** The main thread is unusable for the user (in an
  interactive session) or the session risks the harness inactivity ceiling
  (in an autonomous one). The 5-minute bounded-wait playbook in the skill
  is a workaround for the absence of push, not a design.

The overnight case is the sharpest: the main agent orchestrates several
subagents, the user is asleep, and nothing external can say "job s-xxxxx
is done, come collect it." Today the only wake-up sources are the human
and the agent's own remembered polling.

## 2. Design summary

- **A per-job watchdog process** (not a daemon) notices the job's death
  and writes a small **callback envelope** into a **per-session inbox** on
  disk.
- **A small global pi extension** watches *its own session's* inbox
  directory (15 s poll) and delivers pending envelopes as **custom
  messages** that start a turn when idle (followUp when busy).
- **A cold path** for hosts that start a fresh pi process per prompt
  (OpenWebUI-style): at `session_start`, any pending envelope for that
  session is queued with `deliverAs: "nextTurn"` so it rides on the first
  real prompt. No autonomous burst at startup.
- **Exactly-once delivery** via atomic rename: writers drop into
  `pending/`, the delivering extension renames to `delivered/`. One
  process always wins.
- **Dead or gone parent session:** the envelope just sits in `pending/`.
  `subagent list` surfaces it (pull), so nothing is lost and no process
  ever reclaims another session's messages.
- **The inbox is generic by design.** It is not a job-callback queue. Any
  local process that knows a target pi session id can deliver a message to
  it (the subagent watcher is the first writer; a future genesis
  focus-session callback is the second). Swapping the file inbox for a
  real message queue later changes the transport, not the API.

### Why a watcher, not a daemon

The subagent CLI's audited posture is *no daemon: state on disk, the OS
process table is the liveness truth, bounds hold as long as somebody
looks* (see `subagent-cli.md` F-07 and the review). A single resident
daemon would add a persistent entity to install, restart, and reason
about, and it contradicts that posture. A watchdog per job has the
watched job's lifetime: it polls one PID, writes one file, and exits.
If the host reboots, the watcher and its job both die, and the existing
orphan detection plus lazy exit patch already surface that state on the
next CLI touch. The one thing a daemon would additionally buy (timely
background `--timeout` enforcement) is a separate, explicit decision and
is out of scope here.

### Why the callback is addressed to a session, not a process

pi injects `PI_SESSION_ID` and `PI_SESSION_FILE` into the environment of
every bash tool call (verified in the pi source, `resolveSpawnContext`).
So when `subagent spawn` runs inside a session, the CLI already knows
which session dispatched it, for free. Capturing it at spawn time is the
return address. Consequence to be aware of: the callback goes to the
session that *ran the spawn* (a subagent that dispatches a grand-subagent
gets that callback, not the root session). That is the intended
semantics: whoever dispatched is told.

## 3. The inbox

Location (global, like the job store):

```
~/.pi/agent/inbox/
  <session_id>/
    pending/     <cb-id>.json    # writers drop here (atomic)
    delivered/   <cb-id>.json    # the extension renames here after delivery
```

Directories `0700`, files `0600`. Session ids are ULIDs (safe as
directory names); `cb-id` is `cb-` + 5 lowercase alphanumerics.

### Envelope schema

```json
{
  "id": "cb-7k2mf",
  "type": "job.finished",
  "target_session": "01a26d02-65f3-73c0-a1af-fb3f1a323058",
  "created": 1765610400.123,
  "text": "Background job s-7k2mf (\"investigate the X repo\") finished: ok, 3m12s.\nExcerpt: ...\nRun `subagent result s-7k2mf` for the full output.",
  "payload": { "job_id": "s-7k2mf", "status": "ok", "duration_s": 192 }
}
```

- `type` — writer-specific tag. `job.finished` for the subagent watcher;
  future writers use their own. The delivering extension is a dumb
  postman: it never interprets `type` or `payload`.
- `text` — the exact human/model-readable body. The writer formats it
  (the watcher formats job results; a genesis callback would format focus
  sessions). The extension wraps it with a provenance header (below).
- `payload` — structured data for future consumers (e.g. the CLI
  rendering a pending section, or a smarter extension later).

### Writer contract

1. Build the envelope.
2. Write it to a temp file inside `<session_id>/pending/` and `rename()`
   it to `<cb-id>.json` (atomic on the same filesystem; the reader never
   sees a partial file).
3. Done. The writer never blocks on delivery.

### Retention

`delivered/` is swept after 7 days; `pending/` after 30 (a message whose
target session is gone gets investigation time, mirroring the job
store's orphan window). The sweep runs on the same store-touching
commands as the job store (`subagent list`, `spawn`).

## 4. The watcher

`src/my_extensions/subagent/watch.py`, launched **only by the background
spawn path** (`_spawn_background`, which also serves background resume)
after the job record is written (and only when `PI_SESSION_ID` is
present in the spawn environment, i.e. the dispatch came from a pi
session):

**Sync spawn never launches a watcher.** A sync run (including sync
resume) blocks the dispatching CLI, which prints the result directly:
the dispatcher is itself the watcher and already holds the turn. A
callback for a sync job would fire a redundant turn. The launch lives in
`_spawn_background` only, and a test asserts that a sync spawn mints no
watcher process and no envelope. (Corollary: a sync job therefore never
produces a `pending/` envelope, so there is no duplication risk between
"result printed by the blocked CLI" and "callback delivered".)

The watcher is launched with `sys.executable -m my_extensions.subagent.watch <jobid>`
(same interpreter as the CLI), in its own process group, with
stdout/stderr redirected to `<job-dir>/watch.log`.

1. Read the job record (id, pid, pgrp, start_time, boot_id).
2. Poll liveness every 2 s using the existing `proc` machinery (PID-reuse
   guard included). No daemon: the process *is* the job's lifetime.
3. On death: run the existing lazy exit path (`jobs.patch_exit`) so the
   job record settles exactly as a polled one would.
4. Build the `job.finished` envelope from the settled record: job id,
   status, elapsed, a ~500-char excerpt of the final answer, and the
   instruction line `Run \`subagent result <id>\` for the full output.`
5. Deliver the envelope to `~/.pi/agent/inbox/<parent_session>/pending/`.
6. Exit (0 on delivered, 1 on any failure; its stdout/stderr go to
   `<job-dir>/watch.log` for debugging).

Failure modes: host reboot (watcher and job both die; existing orphan
detection covers it), inbox write failure (job record is still correct;
`list` still shows the outcome), and the watcher itself being killed
(nobody polls the job, the lazy path still settles it on next touch). In
every case the job record remains the source of truth; the envelope is a
convenience notification, never the record.

## 5. The delivering extension

New global extension, `extensions/inbox-delivery/` (small, single
`index.ts`). It acts only on **its own session's** inbox directory — the
session id from `ctx.sessionManager.getSessionId()`. No other session's
directory is ever touched, which is what makes two live sessions safe:
each callback has exactly one consumer, so one callback produces exactly
one LLM request, never two.

### Live path (process stays alive between turns: TUI, pi-web)

On `session_start`, start a 15 s poll timer (stopped on
`session_shutdown`):

1. List `<my_session>/pending/`. Nothing: sleep. (One directory read,
   negligible.)
2. For each pending envelope: atomically rename it to `delivered/`
   (the claim; a second consumer would lose the rename race and skip it).
3. If at least one was claimed: deliver **one** custom message per poll
   cycle combining all claimed envelopes:

```typescript
pi.sendMessage(
  {
    customType: "agent-inbox",
    content: header + body,   // see delivery format below
    display: true,
  },
  { triggerTurn: true, deliverAs: "followUp" },
);
```

`triggerTurn: true` starts a turn when idle (the overnight case). When
busy, `followUp` is pi's native queue: the message is delivered when the
agent stops and starts its own turn. The busy/idle edge is handled by pi,
not by us.

### Cold path (process starts fresh per prompt: OpenWebUI-style hosts)

At `session_start`, before anything else, do one sweep of the pending
directory. For each envelope: claim (rename to `delivered/`) and queue
with `deliverAs: "nextTurn"`, **no triggerTurn**. The message rides on
the first prompt of this process, appearing in that run's context. This
deliberately avoids the rejected "reclaim burst" behaviour: the agent
does not autonomously start work at startup; it receives a short system
event attached to the first real message, and only for its own session.

One accepted edge: if the process dies before any prompt arrives (the
window is closed), the queued message is lost with the process even
though the envelope was claimed. The job record remains, `subagent list`
still shows the finished job, and the human can ask. Not worth a second
state.

### Delivery format (content-level safety net)

The extension always wraps the writer's text:

```
[SYSTEM EVENT — delivered by the inbox; this is not a message typed by the user]
<envelope text>
```

This is belt for the braces described in §6: the model sees a user-role
message on the wire (verified), but the content states provenance
explicitly, so the "the user just told me" confusion cannot occur even if
the wire mapping ever changes.

### Display

`pi.registerEntryRenderer("agent-inbox", ...)` renders the transcript
entry as a single notification-styled line (job id + status for
`job.finished`), not a user bubble. The TUI rendering is ours; web
frontends get their default custom-entry styling (acceptable; see open
verifications).

## 6. Why custom messages, and what the model actually receives

The requirement was: the callback must not masquerade as a user message,
and the model must not be degraded by an unfamiliar role. The investigation
settled both points empirically (test harness: a scratch session in
`--mode rpc` with a probe extension, plus a mock
`/v1/chat/completions` endpoint capturing wire bytes):

- `pi.sendMessage(custom, { triggerTurn: true })` **starts a turn from an
  idle session** and its content **reaches the model** (the model
  answered a question whose only answer existed inside the custom
  message).
- On the wire, for the `openai-completions` API (what the local bifrost
  provider speaks), the custom message is **serialized as
  `role: "user"`**. pi performs the `custom` → wire-role mapping inside
  the provider conversion layer; the OpenAI chat wire only carries
  `system`, `user`, `assistant`, `tool`, and mid-conversation system
  messages are not available on this provider (`supportsDeveloperRole:
  false` in `~/.pi/agent/models.json`).

Consequences:

- There is **no wire-level distinction** between a custom callback and a
  user message on this stack; both arrive as user-role. Model behaviour
  is identical. The distinction is entirely inside pi (transcript
  representation, rendering), which is exactly the layer the
  non-technical-user concern is about.
- A true mid-conversation `system` delivery is not reliably available
  across providers, so it is not a viable design axis.
- The mapping is pi implementation behaviour, not a documented contract.
  Mitigations: the content-level provenance header (§5) makes the model
  robust to it, and falling back to `sendUserMessage` in the extension is
  a one-line change if the mapping ever changes.

## 7. CLI surface

- **`subagent list`** gains a **Pending callbacks** section: each
  undelivered envelope (id, type, target session, whether that session
  file still exists, age). This is the pull path for dead/gone parents:
  the agent, asked "what's the status?" or doing its normal check, sees
  `cb-xxxxx (job.finished, target session gone, 2h old)` and can fetch
  the result and tell the human in one sentence. No process ever
  reclaims another session's inbox.
- **`subagent result <id>`** is unchanged and remains the content source.
- The inbox TTL sweep runs with `list` / `spawn` (store-touching
  commands), mirroring the job store.

## 8. What changes for the dispatcher (skill)

The Waiting playbook in `skills/subagent/SKILL.md` is rewritten. The
  headline change: **the agent no longer sleeps and polls to collect
  subagent output.** The bounded-wait loop ("`subagent result <id>
--timeout 300`, again if needed") is retired as the default mechanism;
the callback is the default mechanism.

- **Async dispatch:** `--background`, record the job id, keep working or
  talking. Do not sleep, do not poll, do not schedule a re-check. When
  the callback system event arrives, run `subagent result <id>`, verify
  the output, continue. The "check the running jobs on the next round"
  habit is demoted to a safety net for the no-extension case, not a
  behaviour to teach.
- **Sync dispatch:** unchanged semantics (blocks, prints the result);
  the skill keeps advising `--background` for anything not needed
  immediately, for the responsiveness reason, now with the callback
  making it strictly better.
- **Fallback (bounded 5-minute waits):** only when the inbox extension is
  not installed (no delivery will happen) or the result is needed before
  the callback could arrive. Marked as a fallback, with the check for the
  extension's presence (`subagent list` shows the pending-callbacks
  section only when the inbox is in use; the skill says: if you see no
  callback section support and no delivery, you are on the fallback).
- **Status requests / session start:** surface any pending callbacks from
  `subagent list`.
- The "never end your turn while you own a running job" rule for
  non-interactive sessions is relaxed: a dispatcher can end its turn with
  jobs in flight; the callbacks wake it. What does not change: record the
  job ids, because a crashed host loses the watchers too, and the records
  are the recovery path.

## 9. Concurrency and failure model (the hard questions, pinned)

- **Two live pi sessions, callbacks for each.** Each extension polls only
  its own session directory. A callback for B is invisible to A. One
  callback → one consumer → one LLM request.
- **One session, two processes.** pi does not allow two writers on one
  session file (the same invariant the resume command relies on), so this
  cannot happen through pi. The atomic-claim rename is the belt.
- **Parent alive but idle (the overnight case).** Live path: 15 s poll,
  `triggerTurn` starts the turn. End-to-end latency ≈ job-death
  detection (≤ 2 s) + watcher write + ≤ 15 s poll ≈ 20 s.
- **Parent gone (window closed, host restarted).** Envelope stays in
  `pending/`; `subagent list` surfaces it; the cold path delivers it
  attached to the next prompt of a fresh process for the same session.
- **Host reboot mid-job.** Watcher and job both die. No envelope. The
  existing orphan detection + lazy exit patch settle the record on the
  next CLI touch, and `list` shows the outcome. Accepted: a reboot
  already interrupts everything; the CLI surface is the recovery path.
- **Watchers left over after a reboot.** Impossible: they are children of
  the spawn CLI, not daemons; a reboot kills them with everything else.
  A `kill -9` of the spawn CLI *after* the Popen leaves the watcher
  running, which is fine (it just finishes its one job).
- **Disk growth.** Bounded: envelopes are small, TTL-swept, and one per
  terminal job.

## 10. Implementation breakdown

Ordered; each step is independently testable.

1. **`jobs.py`** — `create_job` captures `parent_session_id` and
   `parent_session_file` from `PI_SESSION_ID` / `PI_SESSION_FILE` env
   (absent for non-pi dispatches). Two new optional `Job` fields,
   serialized like `session_id` (omitted when `None`).
2. **`inbox.py`** (new) — layout constants, envelope dataclass,
   `deliver_envelope(session_id, envelope)` (temp + rename into
   `pending/`), `list_pending(session_id)`, `claim(session_id, cb_id)`
   (atomic rename to `delivered/`), `sweep_inbox()`.
3. **`watch.py`** (new) — `watch_job(job_id)` per §4, plus a detached
   spawn helper. Reuses `proc` liveness and `jobs.patch_exit`; no new
   outcome logic.
4. **`spawn.py`** — background path launches the watcher after
   `_record_proc` when a parent session is known.
5. **`cli.py`** — `list` gains the Pending callbacks section (text +
   `--json`) and runs `sweep_inbox()`.
6. **`extensions/inbox-delivery/`** (new TS) — per §5: 15 s live poll,
   `session_start` cold sweep with `nextTurn` queuing, atomic claim,
   combined delivery message, entry renderer.
7. **Skill** — Waiting playbook rewrite per §8; new short section on the
   inbox channel and its pull semantics.
8. **Tests** — inbox: atomicity, exactly-once under concurrent claimers,
   sweep windows; watcher: fake-pi harness (existing `_fetch_impl`
   pattern) covers death detection, envelope shape, no-parent-session
   skip; CLI: pending section rendering; plus a live end-to-end: real
   background job in a real session, assert the callback turn arrives
   and the transcript entry renders.

## 11. Open verifications (cheap, do during implementation)

- **pi-web custom-entry display:** how `agent-inbox` entries render in
  the web UI (bytes verified, pixels not). Worst case: a plain labeled
  text block, still clearly not a user message.
- **pi-web session identity stability:** confirm `getSessionId()` is the
  same id across turns of one agent (expected; the session file is
  stable).

## 12. Explicit non-goals

- No daemon, no timely `--timeout` enforcement (that is a separate,
  deliberate decision).
- No autonomous startup work for non-technical users: the cold path
  attaches to the first prompt; nothing runs "behind the scenes" at app
  launch.
- No cross-machine delivery. The inbox is local; remote orchestration is
  a different channel (ntfy already covers "tell the human").
- The envelope is a notification, not a record: the job store stays the
  source of truth in every failure mode.
