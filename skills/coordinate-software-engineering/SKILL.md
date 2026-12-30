---
name: coordinate-software-engineering
description: >
  The software-engineering pipeline for bug fixes and features in the SE
  genesis projects. Runs on the coordinate-pipeline skill, which MUST be
  loaded first. Triggers: "advance the SE tasks", "coordinate the
  coding", "prepare the plan approvals".
---

# Software Engineering Pipeline

This skill defines the **SE pipeline** for the `coordinate-pipeline`
protocol. **Load that skill first**: it owns the operating modes, the
data model, the subagent boundary, the side states, the gate queues, and
the autonomous pass loop. This document names only what is specific to
software engineering.

## The coordinator's role (concrete)

The coordinator is **not a coder**: it never writes code, never writes
reviews, never edits a worktree's source, never pushes or merges in
place of a verified stage. It advances each task by dispatching,
waiting, checking, and recording, per the shared protocol.

## Scope and projects

An SE task is a bug fix or feature, held as a task in one of the SE
backlog projects: the set of genesis projects whose **backlog
designation** names the `se` backlog (a concrete skill's backlog kind,
per the base protocol's Backlog identification). Discovery:

```
genesis projects list --status all --backlog-type se
```

Each such project maps to one repository, or group of repositories.
**Several SE projects exist** — one per area of software development —
so the discovery query returns a set, not one project, and every project
in the set is in scope. The wake prompt or the user may narrow the set.
A project that still carries the `[backlog-se]` marker in its name is
the fallback for a project that predates the designation; the
coordinator sets the designation on it the first time it touches it
(`genesis projects backlog <uid> --type se --backlog-state <state> ...`).
The prefix for activity records and journal titles is `SE`.

## The SE task lifecycle

Seven stages per task, in order. Human gates are marked.

| # | Stage | Who | Output | Task state tag |
|---|-------|-----|--------|----------------|
| 1 | **Investigate** | subagent | findings: relevant architecture, docs, conventions; probable cause (bug) or fit point (feature) | *(none — initial)* |
| 2 | **Plan** (ADR if architecturally significant) | subagent | written plan, delivered to the coordinator | |
| 3 | **Plan journal + approval** | coordinator writes the journal; **human approves** | task-type journal with the plan (created with `--task-id`); task description updated | `state:planned` → `state:plan-approved` |
| 4 | **Implement** | subagent, in the task's worktree | committed branch, in-repo QA passing | `state:implemented` |
| 5 | **Code review** | separate subagent (fresh eyes) | review verdict; iteration if issues | |
| 6 | **Push + PR** | coordinator | remote branch + open PR, PR URL recorded | `state:pr-open` |
| 7 | **PR approval + acceptance** | **human reviews/tests**, then coordinator merges | PR merged to master; task completed | `state:pr-approved` → *(completed)* |

State diagram, with the two human gates boxed:

```
(none) ──▶ state:planned ══════════▶ state:plan-approved ──▶ state:implemented
   ▲              HUMAN GATE 1        (implement)        │
   │              plan approval             ▲            ▼
   │                                        │        (review)
   │              │  reject → state:rework ──▶ (replan)     │
   └──────────────┴─────────────────────────────────────┘
                                                         ▼
completed ◀── state:pr-approved ══════════  state:pr-open
            HUMAN GATE 2                      │  reject → state:rework
            PR approval                       ├── fix in place → state:pr-open again
                                              └── replan → state:planned

(state:blocked) — side state, any stage (shared protocol).
(state:rework) — side state after a human rejection at either gate (shared
           protocol); the SE dispositions below decide what rework does.
(state:failed) — side state for tooling failure (shared protocol): in SE this
           is rare (a broken QA toolchain, a missing remote); the
           unblock condition names what is missing.
```

The **state tag** is the task's stage marker, e.g.

```
genesis tasks tags <uid> --state planned
```

which writes the tag `state:planned` (the bare state name goes in;
the CLI adds the `state:` prefix, drops the other state tags and keeps
the free-form tags). The task's title carries no stage marker.

State set, in order: *(none)* → `planned` → `plan-approved` →
`implemented` → `pr-open` → `pr-approved` → task completed. The two
approval states are human-owned (shared protocol): a task reaches
`plan-approved` or `pr-approved` **only** by the user's explicit
approval, and only tasks in those states may advance (implementation
starts at `plan-approved`; merge happens at `pr-approved`).

## Data model (SE specifics)

The five-element layout, journal naming, and activity-record rules are
the shared protocol's. SE specifics:

- Activity records: `[SE <date>] ...`, appended with
  `genesis tasks append-event <uid> --text "[SE <date>] ..."`.
- Journals: `SE t-<uid>: <material> - <date>` — `plan round 1`,
  `feedback round 1`, `user design brief`, `plan round 2`.
- A journal for an SE task is a **task-type journal** created with
  `--task-id <task-uid>`: the task link is in the data, so the
  description no longer has to carry the journal id.
- The plan itself lives in its **plan journal** (the system of record);
  a `/tmp` copy is the working file later stages read.

## Working directories and worktrees

One **working directory per task** so tasks run in parallel, with **one
worktree per repo the task touches** inside it. A single-repo task is
just a working directory with one worktree, so there is one layout and
one dispatch rule for everything. A cross-repo task (below) is a
working directory with several.

- **Working directory:** `<cwd>/worktrees/<task-uid>-<short-slug>/`
- **Worktree path:** `<working dir>/<repo-name>/`
- **Branch:** `se/<task-uid>-<short-slug>` per repo, cut from that repo's
  default branch at dispatch time (re-cut if the task restarts from
  scratch).
- **Freshness is a precondition of every stage.** A branch cut from a
  stale default branch meets its conflicts at merge time. So:
  - the coordinator runs `git -C <repo-checkout> fetch origin` before
    cutting a branch, and cuts it from `origin/<default>`;
  - every subagent stage (investigate+plan, implement, review, and
    every rework or resume) begins with the sync in the worktree:
    `git fetch origin && git merge origin/<default>`, resolving any
    conflicts found; each conflict and its resolution are reported in
    the final message;
  - a sync that cannot be resolved is a blocked decision, not
    something to work around.
- The **coordinator creates the working directory and the worktree(s)
  before dispatching**; subagents work and commit inside the worktrees
  only. The subagent's `--cwd` is the **working directory**, and the
  prompt lists every worktree, marking which are write-scope and which
  are read-only references. The agent moves between them with `git -C`.
  For a cross-repo task, "the worktree(s)" is **one worktree per repo in
  the plan's Repo workstreams section**. Before dispatch, verify the
  worktree count equals the workstream count; a workstream whose repo
  has no worktree (or no local checkout) is a **blocked decision, not a
  silent skip** (Cross-repo tasks, item 4).
- **Read-only access to a repo's main checkout is permitted for
  investigation** (planners do this today); writes happen only in the
  task's worktrees.
- **Cleanup on completion or cancellation:** remove the worktrees
  (`git worktree remove` per repo) and the working directory, and note
  it as an activity event
  (`genesis tasks append-event <uid> --text "[SE <date>] worktrees removed"`).
  For a cancellation, also note any merge
  chore the task's branches owned (e.g. its ADR number claim falls out
  of the renumbering queue, shifting the other branches) — per the
  shared protocol's cancellation rules.

```bash
mkdir -p <cwd>/worktrees/<task-uid>-<slug>
git -C <repo-checkout> fetch origin
git -C <repo-checkout> worktree add <cwd>/worktrees/<task-uid>-<slug>/<repo-name> \
  -b se/<task-uid>-<slug> origin/<default-branch>
```

If a worktree from an earlier session already exists for the task,
**use it** (that is idempotent recovery, not a conflict). If a branch
exists but no worktree, re-add the worktree on the existing branch and
verify its state before continuing. A recovered worktree is precisely
the stale case: its branch has sat while the default branch moved. The
sync in the Freshness rule is the first thing the next stage does in
it, not an optional check.

**Legacy layout.** Worktrees created before this section
(`<cwd>/worktrees/<repo-name>/<task-uid>-<slug>`) stay where they are;
new and rework tasks use the task-first layout. No moves.

## Stage playbooks

### Investigate + plan (initial → `state:planned`)

One subagent does both, in one dispatch: investigate the codebase, then
write the plan. Cognitive-heavy work — allocate per the subagent skill's
archetype rules (strong tier unless the user overrides or the work is
sensitive). `--cwd` is the task's working directory (created first, as
above); the prompt lists every worktree, and for a cross-repo task the
planner investigates **all** of them, not just one.

The prompt is the task's title + description verbatim, plus the standard
envelope (below), plus:

```
1. Investigate: relevant architecture, existing docs and conventions,
   and (for a bug) the probable cause / (for a feature) where the change
   fits existing structure. Web research only if the repo cannot answer.
2. Write the plan: goal, approach, files/areas touched, QA plan (which
   in-repo checks must pass), and risks.
3. If — and only if — the decision is architecturally significant, write
   an ADR into the repo's ADR location (docs/adr/ or equivalent) as part
   of the plan.
Write the full plan to <plan file path, e.g. /tmp/se-t-xxxx-plan.md>.
Do NOT implement anything. Do NOT commit. Also deliver the plan as your
final message.
```

When the plan is back, the coordinator:

1. Reads the plan (the file, cross-checked against the final message);
   checks it against the task per the verification table (scope,
   conventions, QA plan present, and for a cross-repo task: the Repo
   workstreams section is present and the landing order is defensible).
   A plan that ignores the task or is a list of to-dos without an
   approach gets bounced back (resume with the specific gaps).
2. Writes it to a **task-type journal**:
   `genesis journals create --type task --task-id <task-uid> --title "SE t-<uid>: plan round N - <date>" --content-file <file>`.
   The journal is the system of record; the /tmp file is the working
   copy future stages read.
3. Appends the activity records (job ID, `plan landed: j-<id> (round
   N)`, branch(es), working directory):
   `genesis tasks append-event <uid> --text "[SE <date>] plan landed: j-<id> (round N)"`.
4. Sets the task's state tag (re-read the task after):
   `genesis tasks tags <uid> --state planned`.
5. Queues the approval gate (shared protocol's queue format): the
   journal ID, a three-to-five-line summary of the plan, and what
   approval unlocks. On the human's approval: `plan approved by Gen` as
   an activity record, and the state tag becomes `plan-approved` (that
   state is the gate's evidence for the coding stage):
   `genesis tasks tags <uid> --state plan-approved`. On the human's
   **rejection**: the shared protocol's rework flow, with the rework
   dispatch redoning the plan (a new plan journal, round N+1,
   re-entering the gate). **"Skip" leaves the task at its gate** for
   later; it is not a rejection and changes no state.

### Implement (`state:plan-approved` → `state:implemented`)

Precondition: the task's state tag is `state:plan-approved` (and it
carries the `plan approved by Gen` activity record). Anything earlier,
no dispatch — the task waits at the gate. The plan file
`/tmp/se-<task-uid>-plan.md` must exist (re-copy from the journal if
not).

Worker-class subagent (per archetype rules), `--cwd` the working
directory. For a cross-repo task, the coordinator first confirms a
worktree exists for **every** repo in the plan's Repo workstreams
section (a missing one is a blocked decision, not a silent skip); the
prompt then lists every worktree with write-scope and each repo's QA
gate. Every repo carries its own QA
(lint, tests, typecheck, or the equivalent) and **all of it, in every
write-scope worktree, must pass before the task counts as finished**:

```
Implement the approved plan for the task below. The full plan is in
<plan file path> — read it first and work from it.
<task title + description verbatim>
Work only on the branch in this worktree. Follow the repo's existing
conventions. Keep the change scoped to the plan; if the plan is wrong
or incomplete in a way that changes scope, stop and report — do not
improvise a bigger change.
When done: run the repo's full QA (lint, tests, typecheck, or the
equivalents — the QA plan in the plan file names them) and make them
pass. Paste the actual output of every check you ran. Commit your work
to the branch with a message naming the task. Report: what changed,
what QA ran, the exact output, and anything you could not finish.
```

Record the implementer's job ID as an activity event the moment it
starts (before the result is known) —
`genesis tasks append-event <uid> --text "[SE <date>] implement dispatched (job <job-id>)"` —
it is the key for the fix loop below and for any later resume.

**The QA gate is run by the coordinator, not the agent's word.** When
the implementer reports done, the coordinator re-runs the full QA
itself in the worktree:

- **Green** (plus diff matches plan scope, commits on the task branch):
  move the state tag from `plan-approved` to `implemented`
  (`genesis tasks tags <uid> --state implemented`) and record the QA
  summary as an activity event.
- **Red:** resume the **same** implementer session (`subagent resume
  <job-id>`) with the failing output and the instruction to fix until
  the QA is green. Resume, don't re-dispatch: the session already knows
  what it wrote. Only start a fresh dispatch if the job record is gone
  (TTL sweep, ~7 days) — then the fresh prompt carries the task, the
  plan file path, and the current failing output. A live job cannot be
  resumed (two writers corrupt the transcript); wait for it to finish.
  **Bound: three fix rounds without green QA stops the task** —
  handover block to the human (fix differently, scope down, or drop),
  task stays at its current state tag with the reason and the last
  failing output. (This is the pipeline-specific retry bound the shared
  protocol's escalation rule refers to.)

### Code review (`state:implemented` → `state:pr-open`)

The state tag stays `state:implemented` through review iterations;
review rounds do not change the state, they are recorded as activity
events.

A **fresh** subagent — never the one that wrote the code — reviews.
Cognitive-heavy: strong tier per archetype rules. Give it the worktree
path (or the diff), the branch name, and the plan file path:

```
Review the changes on branch <branch> against the plan in <plan file
path>. Check: correctness against the plan, adherence to repo
conventions, scope creep (changes the plan does not cover), and QA:
re-run the checks the implementer ran and report the actual output.
<cross-repo: and check the workstreams against each other — the
consumer matches the provider's contract, names, and shapes.>
Verdict: APPROVE or CHANGES REQUESTED with a specific, itemised list.
```

- **APPROVE** (after the coordinator confirms the verdict is sound per
  the verification table): the coordinator pushes the branch(es) and
  opens the PR(s) (it owns git, not the subagents), records the PR
  URL(s) as an activity event, sets the state tag to `pr-open`
  (`genesis tasks tags <uid> --state pr-open`), and queues
  the **PR approval gate**: PR URL, what changed, how to test it. For a
  cross-repo task each workstream gets its own PR and its own gate
  line, in the plan's landing order; the task completes only when the
  last workstream is merged (plus any deploy step confirmed, per
  Cross-repo tasks).
- **CHANGES REQUESTED**: dispatch fixes by resuming the implementer
  session (job ID from the task's activity log) with the itemised list,
  or a fresh dispatch only if that job record is gone; re-review. The QA
  gate applies after each fix round, as in the Implement stage.
  **Bound: three review rounds.** A third failure stops the task —
  handover block asking the human how to proceed (fix differently, scope
  down, or drop), and the task stays `state:implemented` with the
  reason.

### PR approval + merge (`state:pr-open` → `state:pr-approved` → completed)

The task stays `state:pr-open` until the human approves the PR
(reviewing the diff, testing it, or both).

#### Setting up a PR gate for interactive review (coordinator, before the human decides)

When the human asks to work a PR gate in an interactive session, the
coordinator's first move is to make the gate decidable as fast as
possible and get back to the human. The human's wait time is the
failure metric: any moment they wait for the coordinator's preparation
is a protocol failure. The steps, in order:

1. **A running dev instance, if the repo has one.** If the task's
   worktree carries a way to start a running dev instance for the
   human to check (the repo's AGENTS.md or dev-workflow doc names the
   command, e.g. `make dev-up`), start it and verify it answers
   (login, a seeded page). If the repo has no such way, skip this step:
   the information package below is what the human needs. Never merge
   master into the branch before this step: drift from master at
   review time is acceptable and the human knows it; the sync happens
   at merge time, after approval.
2. **A quick scan of the diff** for the overview: the diff stat
   against the default branch, then the key hunks of the changed
   files. Time-boxed: a few reads, not an exhaustive pass. Anything
   that would take more than a couple of minutes (deep investigation,
   conflict resolution, a full test run) is dispatched to a background
   subagent with a callback, never run inline while the human waits.
3. **Present and stop.** PR URL, where to test (the dev instance URL
   and credentials if the repo has dev ones, or the branch name and
   how to run it otherwise), the manual test steps, the change
   overview (what changed; data-flow, component-tree, and
   architectural notes where they exist), and the review verdict if
   one exists. Then wait for the human's decision.

On the human's approval:

1. Record `PR approved by Gen, <date>` as an activity event and set
   the state tag to `pr-approved`:
   `genesis tasks tags <uid> --state pr-approved`.
2. **Only tasks in `state:pr-approved` are merged.** In an interactive
   session the merge is **dispatched to a background agent** (sync,
   conflicts, QA, push, merge, cleanup), and the session moves to the
   next gate immediately. In autonomous mode the coordinator may do it
   directly. Either way, before merging, re-check that the PR is
   cleanly mergeable against the default branch: sync the branch with
   the default branch, resolving conflicts (resume the implementer
   session, fresh dispatch if the job record is gone, with the conflict
   output and the sync instruction from the envelope), re-run the QA
   gate, force-push, and re-check until clean. Then merge the PR to
   the default branch.
3. Complete the task in genesis; record `Merged <date>` as an activity
   event.
4. Remove the worktree (per Working directories and worktrees).
5. Handover: one line — task done, PR merged, PR URL.

### Rework dispositions (SE-specific)

The rework mechanics (feedback journal, state tag, rework dispatch that
assembles its own input, round counting, the second-rejection fork
offer) are the shared protocol's. What the SE rework dispatch **does**
is decided by the gate:

**At the plan gate**, rework redoes the plan: fresh input per the
shared protocol; if the original stage job is still alive, resume it
(it holds the investigation context). The new plan lands as a **new
plan journal** (`SE t-<uid>: plan round N+1` — a task-type journal
linked to the task with `--task-id <task-uid>`, same command shape as
the first round), the activity log gets `plan landed: j-<id> (round
N+1)`, and the state tag goes `state:rework` → `state:planned` (the
plan is new work and gets a fresh gate).

**At the PR gate**, the rejection records one of two **dispositions**
in the feedback journal and the activity record:

- **Fix in place** — the plan held, the implementation missed. Rework
  round at the implement stage: resume the implementer with the
  itemised feedback, re-review, re-PR. State path `state:pr-open` →
  `state:rework` → fix → `state:pr-open` again (force-push or a new
  PR, decided at push time).
- **Replan** — the plan itself was wrong. Fresh investigate+plan with
  the rejection brief as input; the task re-enters the plan-approval
  gate. State path `state:pr-open` → `state:rework` → new plan →
  `state:planned`.
  The old branch and worktree stay, tagged as superseded in an activity
  record, so the re-implementation can keep or discard them.

## Cross-repo tasks

Some tasks change more than one repository (a worker API field plus its
toolkit consumer; a worker service spec plus a toolkit deploy). The
protocol:

1. **One task, multiple workstreams.** Never split into per-repo tasks:
   the feature is one decision, one plan approval, one acceptance.
   Splitting would create several human gates for one change.
2. **The plan declares the workstreams.** A cross-repo plan carries a
   "Repo workstreams" section: for each repo, what changes, the branch,
   that repo's QA gate, and the landing order. Ordering rule:
   **contract-first** — the repo whose change the other consumes lands
   first (worker API field before the toolkit consumer; worker service
   spec before the toolkit deploy). A consumer may merge against the
   contract on master; it is not *live* until the provider is deployed.
3. **One agent per stage, `--cwd` the working directory.** The working
   directory holds a worktree per repo (Working directories and
   worktrees). One implement pass writes both workstreams, runs each
   repo's QA, commits each branch. The planner and the reviewer work
   across the worktrees too, which is what makes the cross-repo
   consistency check possible (consumer matches provider). The subagent
   never sees either repo's other checkout except read-only for
   investigation, and the plan file names the checkout paths.
4. **Local checkout required per workstream.** Every workstream's repo
   must have a local checkout on this machine, named in the plan. If
   one does not, that is a blocked decision, not a silent skip.
5. **Deployment is a named human step, not a stage.** When a
   workstream must run on the fleet, the landing order carries:
   `deploy: <repo> to <nodes> (human)`. The coordinator records it as a
   gate line in the handover, never executes it, and the consuming
   workstream's PR gate notes "merged; awaiting deploy of <repo> before
   it is live".
6. **PRs are per workstream; the task completes on all of them.** Each
   workstream opens its own PR (different repo, different review) with
   its own approval, in landing order. The genesis task completes only
   when the last workstream is merged and the deploy step (if any) is
   confirmed. A rejection at one workstream's PR gate runs the normal
   rework flow for that workstream only; the others stay where they
   are.
7. **Merge chores are declared, not discovered.** ADR renumbering and
   shared-contract doc updates are listed in the plan as "merge chore:
   <what>, at <which merge>" so the coordinator performs them in
   landing order instead of meeting them as surprises.

## Intake: bug reports and feature requests

Interactive-mode playbook for when the human reports a new bug or
requests a new feature. The output is a task ready for the pipeline,
not a plan. (Intake records; it never dispatches — shared protocol.)

1. **Locate the codebase.** Identify which repo / project the change
   belongs to (the project's AGENTS.md and the repo layout answer
   this). If it spans repos, say so now: the task will be a cross-repo
   one and the plan must declare the workstreams. If the choice between
   two projects is genuinely ambiguous, ask.
2. **Interview.** For a bug: what happened, what was expected, how to
   reproduce, when it started. For a feature: what it does, what uses
   it, what success looks like, the constraints. Ask only the questions
   that change the task; the plan stage owns the design questions.
3. **User design direction goes to a journal.** If the human gives any
   design direction (an approach, a mechanism, a reference example), the
   coordinator writes it **verbatim** to a **task-type journal** linked
   to the task with `--task-id <task-uid>`
   (`SE t-<uid>: user design brief - <date>`). The plan stage treats it
   as authoritative input and must address every point of it.
4. **Create the task.** Title (the what, no state tag yet), description
   (the *what* section only, from the interview), the design brief as a
   task-type journal linked with `--task-id <task-uid>` (if any), and
   one activity record
   `genesis tasks append-event <uid> --text "[SE <date>] intake: task created"`.
   The task enters the pipeline at
   the next pass or on the human's say-so.

## The standard prompt envelope

Every dispatch wraps the stage-specific instructions above in this
envelope:

- **Where:** the working directory (the subagent's `--cwd`), the
  worktree(s) inside it with write-scope marked, the branch name per
  repo, and the main checkout path(s) the subagent must not write to,
  and the default branch name per repo (for the sync).
- **Inputs:** the task title + description verbatim, file paths for
  every artefact the subagent must read (the plan file, extracted
  context), and the repos' own orientation files (AGENTS.md / README /
  docs) — pointers, not a repo dump. Never a journal ID or a genesis
  task reference.
- **Constraints:** stay on the branch, follow existing conventions, no
  scope growth, no touching unrelated files, nothing pushed to remote.
- **Sync before work:** before starting work, and again before resuming
  a paused stage, sync the branch in the worktree:
  `git fetch origin && git merge origin/<default>`. Resolve every
  conflict found and report each one with its resolution; if the sync
  cannot be resolved, stop and report — do not work on a branch whose
  base you could not bring current.
- **Verification duty:** run the in-repo QA, paste the **actual
  output**, and report failures honestly. "Tests pass" without output
  is a failure of the dispatch, not of the code.
- **Output:** write required artefacts to the named `/tmp` path(s) and
  report in the final message using the shape: what changed / what ran
  / exact output / what did not finish.

## Verification table

The coordinator runs these checks before any state moves (shared
protocol's verification duty, SE rows):

| Stage output | Coordinator check before the state moves |
|---|---|
| Plan | Addresses the task? Scope sane? QA plan present? No hidden scope growth? Plan file and journal content agree? (Cross-repo: Repo workstreams section present, landing order defensible.) |
| Implementation | Diff is in the branch (not the main checkout); diff matches plan scope; QA output present and passing; commits are on the task branch |
| Review verdict | Verdict is specific (itemised, not "looks good"); re-runs a sample of the QA claims when the verdict is APPROVE |
| PR open | PR URL responds; branch is the task branch; the diff matches what was reviewed |

## Gate presentation notes (SE)

What each gate block carries in the shared protocol's queue format:

- **Plan gate:** the plan journal ID, a 3–5 line summary (goal,
  approach, QA plan, the open decisions inside it), and what approval
  unlocks (implementation dispatch).
- **PR gate:** the PR URL, what changed, and how to test it.
  Cross-repo: one line per workstream in landing order.
- **Blocked / failed:** per the shared protocol; SE-specific
  conditions are usually another task (`waiting on: t-<uid>
  (condition: reworked plan approved)`) or a missing local checkout /
  broken toolchain.

## What the coordinator does not do (SE additions)

On top of the shared protocol's list:

- Does not touch a repo's main checkout; all code work happens in
  worktrees.
- Does not merge without `state:pr-approved`, and does not start
  implementation without `state:plan-approved`.
- Does not re-litigate an approved plan; a plan that turns out wrong
  mid-implementation goes back to the human as a scope decision, not a
  silent re-plan.
