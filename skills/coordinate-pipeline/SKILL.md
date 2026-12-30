---
name: coordinate-pipeline
description: >
  Shared coordination protocol for multi-stage task pipelines: how the
  agent advances pipeline tasks and handles human gates. Load together
  with a pipeline skill (coordinate-software-engineering,
  coordinate-content-creation) that defines the pipeline itself.
  Triggers: "advance the <pipeline> tasks", "coordinate the <pipeline>",
  "prepare the approvals".
---

# Pipeline Coordination

This skill is the **shared coordination protocol**. A pipeline is a set of
genesis tasks that each flow through a fixed lifecycle of stages, some
run by subagents, some by the human. The pipeline's own definition — which
stages exist, what each produces, where the work and artefacts live, what
a good output looks like — lives in the **pipeline skill**
(`coordinate-software-engineering`, `coordinate-content-creation`, ...).
This skill owns everything the pipelines have in common.

**Load the pipeline skill first.** It names the pipeline's genesis
project(s) and the stage table; without it, there is nothing to
coordinate.

## The coordinator's role

The coordinator is **not a worker in the pipeline**. It does not write
code, articles, dossiers, invoices, or reviews itself. It advances each
task by **dispatching subagents, waiting for them, verifying their
output, and recording state**, so that any fresh session can pick up
exactly where the last one stopped. It never crosses a human gate.

What this skill does **not** cover: how to operate the `subagent` CLI,
model archetypes, timeouts, and resume mechanics (the `subagent` skill
owns all of that), and wake-up / cron logic (the wake prompt names the
pipeline, the projects, the mode, and the working instructions).

## Operating modes

The coordinator runs in exactly one of two modes. **The mode is declared
to the agent before the session starts** — in the wake-up prompt or by
the user's opening message. If the mode is not declared: in a session
with a human present, ask; on an autonomous wake, do not guess — record
the defect in the handover and stop, because the two modes have opposite
authority.

### Autonomous

No human is present. The coordinator runs the pass loop (below):
identify every task that can be acted on without a human decision,
prepare it, dispatch, wait, verify, record, and repeat until every task
is at a human gate, in a failed state, waiting on an in-flight job, or
done. Gates and failures are queued in the handover for the human to
decide later.

The **source of tasks must also be declared** (which genesis
project(s), by ID or name, per the pipeline skill). Default: the tasks
in the pipeline's backlog projects, identified per **Backlog
identification** below. Nothing outside them is in scope.

### Interactive

A human is present and the session is about the **human gates**:
reviewing the work at each gate, deciding failed tasks, deciding blocked
tasks, and **intake** (the human reports a new item; the pipeline
skill's intake playbook creates the task). The coordinator's role is
that of an **information retriever and synthesiser**, not an actor: it
pulls the task, the artefacts, and the supporting material; synthesises
it; presents **one gate at a time**; records the human's decision; and —
only on the human's explicit approval — flips the state tag or sends the
task back to rework. It does not run stages or dispatch subagents in
this mode unless the human explicitly asks for a specific dispatch (or a
small direct fix the human directs in-session, per the pipeline skill).

The one-at-a-time rule exists to cap cognitive load: one task on the
table per exchange, with just enough context to decide (a short
synthesis of the work, the open decisions inside it, the
recommendation). No consolidated documents of all pending gates; the
human can always ask for the full artefact or "skip to the next". Every
decision is recorded immediately (task description + handover) so an
interruption loses nothing.

**The coordinator's latency is the human's cost.** In interactive mode
the coordinator's only goal is to get the human back to a decision as
fast as possible: set up what they need to review or test (a running
dev instance where the repo has one, a quick diff scan for the
overview), present the gate, and stop. Preparation that takes more
than a couple of minutes is dispatched to a background subagent with a
callback, never run inline. The coordinator does not do merge work,
conflict resolution, or deep investigation while a human waits at a
gate; those are post-approval or autonomous-mode work.

## The data model

Every task's records live in genesis, in five elements. The rules are
about which question each element answers, so a reader never has to
reconstruct state from prose.

| Element | Store | Answers |
|---|---|---|
| Task | the genesis task | what work item is this |
| Stage | the task's state tag (`state:<stage>`) | where it is in the lifecycle, right now |
| Description | task description, top section | what the task is about (scope, the human's thoughts and direction) |
| Activity log | the task's activity events (`genesis tasks events <uid>`) | what happened to it, in order |
| Supporting materials | task-type journals (linked to the task with `--task-id`) + the pipeline's artefact files | the content: briefs, plans, feedback, handovers |

**Task description layout (fixed):**

```
<what the task is about: the scope, the human's direction,
 pointers to registered artefacts (names/paths) — changed only
 when scope changes>
```

The description carries **only** that section. The journal index and
the event log are not in it: the journal link is structural (`--task-id`)
and readable through `genesis tasks read <uid>` and
`genesis journals list --task-id <uid>`, and the log is the task's
activity events, read with `genesis tasks events <uid>`.

`<PIPE>` is the pipeline's short prefix, defined by the pipeline skill
(`SE`, `CC`, ...).

Rules:

- **The state tag is the authoritative current state.** If the activity
  log, the handover, or anything else disagrees with the state tag, the
  state tag wins and the coordinator fixes the record.
- **The activity log is append-only and terse.** One record per event,
  in the `[<PIPE> <date>]` form. Records carry the minimum (job IDs,
  verdicts, state flips, condition outcomes) and **point** at journals
  and artefacts for content; they do not restate it. The latest record
  for a condition (e.g. blocked / unblocked, failed / re-entered) is the
  current fact. Record it with
  `genesis tasks append-event <uid> --text "<line>"` (or its file-backed
  form `--text-file`), never by reading the whole log and replacing it.
- **Content goes to journals and artefact files.** The journal **title**
  carries the material name (`<PIPE> t-<uid>: <material> - <date>`) and
  the **link to the task** is carried by `--task-id` on a `task`-type
  journal. The task's journals are listed by
  `genesis journals list --task-id <uid>`.
- **A journal that belongs to a task is a `task`-type journal created
  with `--task-id <task-uid>`.** Never create a journal and then paste
  its id into the task description to make the association — the link
  is in the data, and several records may hang off one task.
- **The description's top section changes only when scope changes**,
  and that change is itself an activity record.
- **Forward-only migration:** tasks created before this layout keep
  their old content until the next time the coordinator touches them,
  when it normalizes them to the layout in the same pass (move the
  log lines into activity events, drop the two sections, move inline
  content to journals). No bulk rewrite.

## The subagent boundary

A subagent's world is exactly three things: **the prompt, its working
directory, and named reference files** (the pipeline skill says what
they are). It cannot access the genesis productivity system, the agent
context store, or any journal — and this is not a convention, it is a
technical fact: genesis auth and per-workspace context live in
`<cwd>/.pi/`, and a subagent working directory has neither. Nothing
about planning records, task boards, notifications, or the human is the
subagent's concern.

Therefore all exchange with recorded data sources is the
**coordinator's** job:

- **In:** everything the subagent needs (the stage input, prior-stage
  artefacts, tone references, design direction) is materialised by the
  coordinator into files, by default in `/tmp` with the pattern
  `/tmp/<pipe>-<task-uid>-<what>.md` (e.g.
  `/tmp/cc-t-6v2bmg-outline.md`), or already present in the subagent's
  working directory (the pipeline's artefact layout often makes that
  the natural home). The prompt names the file paths. Never point a
  subagent at a journal ID, a genesis task, or a CLI.
- **Out:** everything the subagent produces comes back to the
  coordinator — written to a named file and/or delivered as the final
  message. The coordinator alone copies it into genesis (journals,
  activity records, state tags, handover).

Files in `/tmp` are working copies; the journals, the activity log, and
the pipeline's artefact files are the system of record.

**Never record machine-specific working paths** (e.g. `/tmp/...`
files) in a genesis record. /tmp files are session-local working
copies; the record must stay readable and actionable from any machine
and any future session.

## Continuity: where the state lives

A fresh session knows everything from three stores. Never rely on
in-session memory.

1. **The task** (genesis). The state tag carries the stage; the
   description follows the layout in the data model; the activity log
   carries what happened; content lives in the journals and artefacts it
   references.
2. **The working directory** (filesystem). Per the pipeline skill's
   working-directory section — the artefacts and in-flight work.
3. **The handover** (agent context). Every dispatch, every gate, every
   blocked/failed decision.

**External state is never trusted:** before acting, re-read the task
(state tag, description, status), re-run `subagent list --active` for any
in-flight work, and check the working directory on disk.

## Lifecycle mechanics

### Stage labels

Stages are **backlog-state tags**, the set and the order defined by the
pipeline skill's stage table, e.g. the tag `state:outline-prepared`.
Two properties are universal:

- **Gate states are human-owned.** A task reaches a gate-past state
  (the pipeline skill marks which) **only** by the human's explicit
  approval, and only tasks past their gate may advance to the next
  subagent stage.
- **The state is flipped by writing the task's state tag** in genesis,
  and re-read after the flip: the tag is the authoritative state, and a
  failed write is a failed stage.

  ```
  genesis tasks tags <uid> --state outline-prepared
  ```

  `--state` takes the **bare** state name (`outline-prepared`); the CLI
  writes the tag `state:outline-prepared`, drops the other state tags
  and keeps the free-form tags. Setting the tag directly is equally
  valid:

  ```
  genesis tasks tags <uid> --tag state:outline-prepared
  ```

  `--state state:outline-prepared` is not: the prefix would be doubled,
  and the CLI refuses it before any request goes out.

### Side states

Three side states, defined once here; the pipeline skill may add none
of its own but may name which of these its stages use. Each one is a
state tag, like a stage: `state:blocked`, `state:rework`,
`state:failed`.

**`state:blocked` — waiting on another task.** A task may wait on another
task. The dependency is structured, not prose, so a fresh agent can
evaluate it from genesis alone.

Setting a block: a human decision or a coordinator finding that a task
cannot proceed appends one activity record:

```
[<PIPE> <date>] blocked, waiting on: t-<uid> (condition: <one line>)
```

plus the `state:blocked` tag and a handover note. The condition says
what state of the named task satisfies the wait, e.g. `condition:
reworked plan approved` or `condition: published`. Only `waiting on:`
lines block. Coupling notes ("do after Y") stay notes; if they should
be enforced, they become `waiting on:` lines when the block is set.

Evaluating (the scan, every pass): for each blocked task, read its
latest `waiting on:` record, read the named task's state tag and
activity log, and check the condition. **Met:** append `unblocked:
condition met`, flip the state tag back to the stage it left
(`state:rework` if it carries a feedback journal), notify: actionable
work is waiting. **Not met:** leave it queued. **Dependency cancelled or
completed without the condition:** queue a decision (handover +
notification: the dependency is gone, decide how to proceed). It is
never silently unblocked.

Unblocking is a coordinator action; neither setting nor clearing a
block needs the human.

**`state:rework` — a human rejected the work at a gate.** This is a
rejection of the **content**, distinct from a tooling failure (below)
and from a coordinator bounce (a subagent's output fails the
coordinator's verification; the coordinator resumes the same job with
the specific failures: no human, no state change, no state tag).

On a human rejection, the coordinator does, in order:

1. Writes a **feedback journal** (`<PIPE> t-<uid>: feedback round N -
   <date>`; **task-type**, linked with `--task-id <task-uid>`) carrying
   the human's decision and raw feedback, as close to verbatim as it was
   given. Coordinator notes (pointers at earlier rounds) may accompany
   them.
2. Appends one activity record (`gate rejected by human (round N);
   feedback: j-<id>`).
3. Flips the state tag to `state:rework` and appends the handover block
   (which gate, round number, the feedback journal ID).

**The rework dispatch.** Whichever agent executes the rework (an
interactive session or an autonomous pass) first **assembles the input
itself at dispatch time** from the records (task description, activity
log, the prior-stage artefacts, the feedback journal); it is never
prepared ahead of time. If the original stage job is still alive,
**resume it** (it holds the stage context); a fresh dispatch only if
the job record is gone. The prompt states: this is rework round N; here
is the previous work; here is the rejection feedback; address every
point; if you disagree with a point, say so explicitly in the new
output rather than silently dropping it. The new output lands as a new
artefact / journal round, and the task re-enters at the gate (a new
gate round, not an auto-approve).

**Small direct fixes in an interactive session.** When the human gives
feedback that is a small fix, the human may direct the coordinator to
apply it directly in the session (edit the artefact in the working
directory) before approving. That is a human-directed edit, recorded as
an activity record (`human-directed fix applied in session; ...`); it
does not go through `state:rework`. Anything the human describes as a
rejection or a substantive change runs the full rework flow above.

**No hard bound, one soft trigger.** The human may reject as many times
as the work takes; there is no round limit. After the **second**
rejection of the same task at the same gate, the coordinator adds one
line to the gate presentation: the fork in the open, split it, scope
it down, change approach, or drop it. It is an offer, never a block;
the rework proceeds either way.

**`state:failed` — a tooling or setup failure, not a content rejection.**
The work could not run because of setup: a missing or broken setup
guide, credentials, or tooling. It is the third kind of side state,
deliberately separate from `state:rework`: nothing was judged, the work
itself is untouched, and the unblock condition is external ("human
fixes the setup"), not a new round of the stage.

Setting it: the activity record names what failed and what is missing:

```
[<PIPE> <date>] failed at <stage>: <what could not run, what is missing>
```

plus the `state:failed` tag, a **notification**, and a handover block.
The scan re-checks the failure condition every pass (is the guide
there now? does the tooling work?) and re-enters the task at the
failed stage when it is met; it re-alerts only when the condition
changes, not every pass. The human unblocks in an interactive session;
the coordinator never guesses around a missing setup (see Setup
guides).

**Cancellation.** The human may decide a task is dead at any gate or
mid-flight. The coordinator: writes the decision and reason to the task
(an activity record, plus a feedback journal if the reason is
substantial — a `task`-type journal linked with `--task-id <task-uid>`),
**then cancels the task in genesis**. The pipeline skill names the
cleanup (removing working directories, re-pointing any task `waiting
on:` this task, which become queued decisions). Cancelled and
completed tasks are out of scope for the scan.

### Setup guides

Some stages depend on tooling and credentials only the human has (a
blog's publish setup, a posting account, a signing key). The
convention, shared by all pipelines: a **setup guide** — a file,
named by the pipeline skill, living in the pipeline's root working
directory, that the human authors up front in an interactive session
(it may be built with the agent's help, but it is the human's
instruction document) and that the subagent follows exactly to do the
setup-dependent work. The guide carries the steps, the tooling
invocations, and where credentials are read from.

Rules:

- **The coordinator never invents the contents of a setup guide** and
  never improvises around a missing one.
- **No guide, or the guided run fails → the `state:failed` side state**,
  re-entering at that stage.
- A guide that proves stale (the tooling changed) is a human fix: the
  coordinator records what broke in the `state:failed` record and leaves
  the guide's revision to the human's session.

### Gate queues

**Autonomous mode:** gates and failures are queued in the **handover**
as an approval block, one block per pass (not per task), plus a
notification so the human knows to look:

```
[<PIPE> approvals needed]
- <task title> — <gate name>: <artefact/journal pointer>. <3-5 line
  synthesis>. Approve → state <next>, <what that unlocks>.
  Reject/revise → say what changes.
- <task title> — failed at <stage>: <what is missing>. Needs a setup
  fix in a session.
- <task title> — blocked: <reason>. Decision needed: <options>.
```

**Interactive mode:** the gates are walked one at a time in the session
(see Operating modes). For each gate the coordinator presents: the
task, a synthesis of the stage's output, the open decisions inside it,
and the recommendation. The human approves, revises, fixes directly, or
moves on. Each decision is recorded immediately: approval flips the
state tag and is recorded as an activity record; a revision runs the
rework flow; "skip" leaves the task at its gate for later.

**Escalation** (stop the task, queue a decision, never force through):
a task that is not actually doable as described; a stage that has
failed its pipeline-skill-specific retry bound; a scope change the
human should see; anything destructive to running services, or
outbound to the outside world in a way the pipeline marks
human-run. Interactive mode: the same material is raised in the
session and the human decides on the spot; the decision is still
recorded as an activity record and in the handover so an autonomous
pass can execute it.

**Rejections, cancellations, and gate decisions made in an interactive
session are recorded immediately** (feedback/decision record, state tag
flip, handover block, in that order), so an interrupted session loses
nothing and the next pass, interactive or autonomous, can execute the
consequences.

## Backlog identification

A pipeline's backlog is identified by the **backlog designation** on the
projects. A project belongs to a pipeline's backlog when two things hold:

1. the project carries a backlog designation (the designation is enabled), and
2. that designation names a backlog kind - the pipeline's own name
   (SE: `se`, content creation: `cc`, OSS investigation: `oss`).

The designation's states are the stage names that pipeline's tasks may carry
(bare names: `planned`, `pr-open`, ...).

**Several projects can carry the same kind.** The SE pipeline has one project
per area of software development, so a discovery query returns a set of
projects, not one. Every project in the set is in scope; the wake prompt may
narrow the set.

- **Discovery.** `genesis projects list --status all --backlog-type <kind>`
  returns the pipeline's backlog projects.
- **Creation.** `genesis projects create --name "<name>" --tag <kind>
  --backlog-type <kind> --backlog-state <state> ... --description-file <file>`
  creates the project with its designation in one call.
- **Fallback.** A project that predates the support carries the kind only as a
  bracketed `[backlog-<type>]` marker in its name. That marker stays the
  fallback for such projects: scan `genesis projects list --status all` for
  it, and set the designation on the project the first time the coordinator
  touches it - `genesis projects backlog <uid> --type <kind> --backlog-state
  <state> ...`.
- **Description.** A created backlog project's description starts with a
  **task-labels block** (so a consumer that never reads the pipeline
  skill - e.g. the daily briefing's pipeline-gate section - can tell
  from the description alone which open tasks wait on the human): a
  one-line pointer to the concrete skill for the full state semantics,
  then a "waiting on human" line (the state tags that sit at a human
  gate, each with its gate type) and an "autonomous" line (the rest of
  the stage states, each with its next action), from the concrete skill's
  stage table, plus the side states (`state:rework`, `state:blocked`,
  `state:failed`) with their waiting state. After the block: a one-line
  statement of what the backlog is for (which kind of pipeline it
  holds); a concrete skill may add project-specific lines on top (e.g.
  SE: which repository, or group of repositories, the project covers);
  most need none.
- **Scope.** The autonomous scan covers the projects the discovery query
  returns (or those named by the wake prompt); a project without the
  pipeline's designation is not that pipeline's backlog.

## Selecting tasks for a limited run

When the pass must be limited to a fixed number of tasks in this
session (e.g. 4 per batch), order the actionable candidates by:

1. **Priority.** The task's priority level; higher priority is picked
   first, regardless of where the task is in the pipeline.
2. **Pipeline position.** Among tasks of the same priority, the one
   further along in the pipeline (the stage table's order) is picked
   first — e.g. a task with an approved plan, ready for coding, goes
   before one that just entered the pipeline.

Selection is over actionable tasks only (pass-loop step 1): tasks at a
human gate, blocked, or in flight are not candidates and do not
consume a slot. Tasks not picked keep their state and resume in the
next run.

## The pass loop (autonomous)

When woken autonomously with the pipeline and its project(s) named:

1. **Scan.** For each project: list tasks (not completed, not
   cancelled), read each task's state tag and description. Classify every
   task into exactly one of:
   - **Actionable** — has a stage the coordinator can run without a
     human (per the pipeline's stage table).
   - **At a human gate** — waiting on an approval.
   - **Blocked** — evaluated per the `state:blocked` rules: condition met
     → unblock and reclassify; open → stays; dependency gone → queued
     decision.
   - **Failed** — `state:failed`: re-check the condition; met → re-enter
     the failed stage and reclassify; open → stays (no re-alert spam).
   - **In flight** — a subagent job is running for it.
   - **Done** — completed or cancelled (out of scope).
2. **Recover first.** Anything in flight from a prior session is
   checked before anything new starts: a job still running →
   wait/collect; a job finished but unchecked → verify its output and
   advance the stage; a working directory with uncommitted or
   half-written work → inspect before dispatching on top of it. Never
   double-dispatch a stage.
3. **Advance until nothing is actionable.** The pass does not end after
   a fixed number of tasks or one stage per task. It loops:
   - Take one actionable task. **Prepare** it per the pipeline skill
     (working directory exists or is recovered, inputs materialised
     for the stage playbook).
   - **Dispatch** the stage subagent per the pipeline skill's
     playbook. Fan-out: at most 2 concurrent subagents.
   - **Wait** for it to finish (per the `subagent` skill's wait
     mechanics). "The context is filling up" is not a stop condition;
     the state (task records, working directory, handover) is what
     lets the next wake resume, so the pass keeps dispatching until
     the loop is satisfied.
   - **Verify** the output against the pipeline skill's verification
     table. Fail → the coordinator's bounce (resume the same job with
     the specific failures, up to the pipeline's bound); a stage that
     exhausts its bound stops and escalates.
   - **Record** once verified: the stage's artefacts registered, the
     state tag flip (re-read the task after), the activity record, the
     handover append. Only a recorded stage counts as advanced.
   - **Rescan.** A completed stage makes new tasks actionable. Repeat.
   - The pass ends **only** when every in-scope task is at a human
     gate, `state:failed`, `state:blocked`, waiting on an in-flight
     subagent (at the moment the turn must end), or done.
4. **Queue every gate and failure.** Per the Gate queues format, plus
   a notification, so the human knows to look.
5. **Record as you go.** Activity records, state tag updates, handover
   appends per dispatch and per gate — during the work, not at the end.

## Verification duty

The coordinator does not trust agent claims; it checks, proportionally
to the stage, using the **verification table the pipeline skill
defines** (one row per stage output: what the coordinator must confirm
before the state moves). Universal minimum on top of the pipeline's
rows: the output files exist where the playbook says they will; the
final message and the files agree; nothing the playbook forbids
happened (no posting, no push, no send, per the pipeline).

## What the coordinator does not do

- Does not do the pipeline's own work (write, draft, review, code,
  research-to-artefact) itself — it dispatches, except where the
  pipeline skill names a stage as coordinator-inline, or a human
  directs a small direct fix in-session.
- Does not advance a stage whose output has not passed verification.
- Does not skip a gate or flip a gate-past state tag: those states are
  set only on the human's explicit approval, and no stage after a gate
  starts without it.
- Does not send or post anything outbound that the pipeline marks
  human-run; it prepares and queues.
- Does not invent or repair setup guides; a missing or failing guide
  is `state:failed`, never a workaround.
- Does not point a subagent at genesis, a journal, or any system
  outside the prompt + working directory + named reference files.
- Does not end an autonomous pass while a task remains that can be
  advanced without a human decision. A partial pass is a failure of the
  pass; the only legal stops are "all tasks at a gate, failed, blocked,
  or in flight" and "nothing left to do".
- In interactive mode, does not run stages, dispatch subagents, or
  change artefacts beyond what the human explicitly requested; it
  retrieves, synthesises, presents, and records. Intake is the one
  interactive exception to "no dispatch": it creates the task record
  and nothing else.
- Does not put content in the activity log that belongs in a journal
  or artefact; records point, journals carry. A record that restates a
  plan or a feedback point is a record defect.
- Does not create a task's journal and then paste the journal id into
  the task description — the journal is created as a `task`-type journal
  with `--task-id <task-uid>`.
- Does not re-litigate an approved stage; a stage that turns out wrong
  later goes back to the human as a scope decision, not a silent
  re-run.
