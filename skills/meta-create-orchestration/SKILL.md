---
name: meta-create-orchestration
description: >
  Create a new pipeline-orchestration skill by working through the design
  with the user and writing the skill file. Use when the user wants to
  create a new pipeline or orchestration skill, or add a new kind of work
  item that flows through stages with human gates. Triggers: "create a new
  orchestration skill", "design a new pipeline skill", "I want a new kind
  of pipeline", "meta-create".
---

# Meta-Create Orchestration

**Purpose:** help the user create a skill that instructs the agent to
orchestrate a new kind of pipeline. The output is one new skill file,
`coordinate-<domain>`, that runs on the existing shared protocol.

## Background

**Pipelines and pipeline orchestration.** A pipeline is a set of work
items — tasks on the genesis task list — that flow through a fixed
sequence of stages. Some stages run on a subagent: the agent dispatches
the subagent, waits, verifies the output, records state, and advances to
the next stage. Some stages are human gates: the agent presents the work,
the human decides (approve, reject, or cancel). A pipeline-orchestration
skill is the skill that teaches the agent how to run this.

**The two-layer structure of orchestration skills.**

- `coordinate-pipeline` is the **shared protocol**. It owns everything that
  is the same for every pipeline: the operating modes (autonomous and
  interactive), the data model (the task, its stage state tag, the
  description layout, the activity log, the supporting journals), the
  subagent boundary (a subagent sees only its prompt, its working
  directory, and named reference files), the side states
  (`state:blocked`, `state:rework`, `state:failed`), setup guides, the
  gate queues, the autonomous pass loop, the verification duty, and the
  base "what the coordinator does not do" list.
- A **concrete skill** (for example `coordinate-software-engineering` for
  software work, `coordinate-content-creation` for content) declares only
  what is specific to one pipeline type: what the work item is and which
  project holds it, the stage sequence and where the human gates sit, the
  working directories, the per-stage dispatch prompts and coordinator
  steps, the verification checks, intake, and the additions to "what the
  coordinator does not do". Every concrete skill opens with "runs on the
  `coordinate-pipeline` protocol, which MUST be loaded first".

**So this skill does:** work with the user to design a new concrete
skill, then write it. The generated skill runs on the existing shared
protocol. It must not re-derive the shared mechanics, and it must not
invent its own side-state or gate semantics. If the user wants a
standalone pipeline that does not run on the protocol, say so: this skill
does not cover that, and stop.

## The process

### 1. Understand the goal

Get to the point where the user can state in two or three sentences what
they want: the domain, what a work item arrives as (the input), and what
"done" means (the output). Ask only the questions that sharpen those
sentences. Do not ask about stages yet.

### 2. The unit of work and the project

Work out, with the user: what one work item is (one sentence); which
genesis project holds items of this kind (the user names it, or you
suggest one from the existing projects; create a new project only with
the user's assent). The project carries a **backlog designation** whose
kind is the pipeline's own name (`se`, `cc`, `oss`, ...), and the
coordinator finds it with
`genesis projects list --status all --backlog-type <kind>`; a project
that predates the designation carries the kind only as a bracketed
`[backlog-<kind>]` marker in its name, and the coordinator sets the
designation on it the first time it touches it
(`genesis projects backlog <uid> --type <kind> --backlog-state <state> ...`).
Also agree the two-letter activity-record prefix (you propose, the user
confirms, e.g. `SE`, `CC`); and what the task title and description
carry (title = the item's name in one line; description = the freeform
input material).

### 3. Design the state machine

The user sketches the states and the flow, or says they do not know yet.
If they do not know, offer the reference shapes (below) as starting
points to pick from and adjust. Audit the state set against the checklist
below; name what fails and propose a fix for each failure. When the user
is happy, write the state machine down as a table (state, who runs it,
entry condition, exits, attached side states) and get their explicit
confirmation.

Checklist:

1. Every state is reachable, and every non-terminal state has an exit.
2. Each state is clearly subagent-run or a human gate.
3. Each gate names its rejection path (rework to which state?), its
   small-direct-fix-in-session allowance (allowed or not), and its
   cancellation path.
4. Side states attach to named stages, not floating.
5. One state + one condition → exactly one transition.
6. The state list is the state-tag set, in lifecycle order.
7. `completed` and `cancelled` both exist and both are reachable.

Once confirmed, the state set is fixed. If the user wants to change a
state later, go back to this step, re-audit, and re-confirm. The details
step (4) must not change states.

### 4. Details per stage

For each stage, work out with the user: who runs it (the subagent
archetype per the `subagent` skill's rules); the working directory
(the subagent's `--cwd`: a per-task dir, a per-item dir, or none); the
named input files; the dispatch prompt (write it in the standard
envelope: where / inputs / constraints / verification duty / output
shape); the coordinator's steps (the verification check, the activity
record, the state-tag flip, the gate-queue block — name which shared
mechanic each one uses, so the generated skill references the protocol
instead of re-deriving it); and the verification-table row for the
stage's output.

Also fix here: intake (how an item enters — the user directly, or another
agent or routine; the interview questions when the user enters it; intake
records, it never dispatches); setup-guide stages if any (the guide's
name, where it lives, `state:failed` when it is missing or the run
fails); retry bounds (fix / rework rounds); cleanup on completion and
cancellation (keep or remove the artefacts); and the additions to "what
the coordinator does not do".

### 5. Write the draft, show it in full

Write the complete SKILL.md in the nine-section shape (below) and show it
to the user in full. Then walk the draft against the rules in the
Background and say what you found (does it re-derive shared mechanics?
does it invent gate semantics? does the stage table match the confirmed
state machine? does the prefix appear consistently?). Iterate until the
user approves the full draft. Nothing is written to disk or installed
before that approval.

### 6. Place and install it

Ask where the skill lives. No opinion → project scope
(`<workspace>/.pi/skills/<name>/SKILL.md`). An opinion → exactly where
the user says it. For `my-agent-skills` (system-wide): the skill goes to
`skills/<name>/SKILL.md` — the directory name must match the frontmatter
`name`, there is no separate registry — then the standing recipe:

```
uv tool install -e . --force
bash install.sh --update skills   # plain install.sh SKIPS already-installed skills
# re-set both ui_hosts (the CLI install wipes them; current values:
# `genesis config show` and `gac config show`)
```

Verify the installed `~/.agents/skills/<name>/SKILL.md` carries the
approved content, then smoke-check the generated skill (a failed check is
not done: fix it and re-check):

- the frontmatter `name` matches the directory name
- the "runs on the `coordinate-pipeline` protocol" header is present and
  names the inherited mechanics
- the stage table matches the confirmed state machine
- the prefix is used consistently in the activity records and journal
  naming
- every human-gate state has a gate-queue block
- no re-derived shared mechanics, no invented side-state or gate
  semantics

## The shape of a generated skill (nine sections)

1. Header: "runs on the `coordinate-pipeline` protocol, which MUST be
   loaded first", naming the inherited mechanics.
2. The coordinator's role for this domain: what it does, and what it
   does not do, concretely.
3. Scope: the unit of work, the project (found by its backlog
   designation), the prefix.
4. The lifecycle: the stage table (stage / who runs it / output / state
   tag, human gates marked) plus the side-state attachments.
5. Working directories / artefact layout.
6. Setup guides, if any.
7. Stage playbooks: per stage, the dispatch prompt (verbatim) plus the
   coordinator's verify / record / state-flip steps.
8. The verification table: one row per stage output.
9. Intake, plus the domain additions to "what the coordinator does not
   do".

Frontmatter: `name: coordinate-<domain>` (the user may override the
name), and a description with the trigger phrases.

## Reference shapes (offer when the user has no ideas)

Distilled from `coordinate-software-engineering` and
`coordinate-content-creation`:

- **A linear stage chain**: one subagent-run stage per work product
  (investigate + plan → implement → review, or investigate + outline →
  write → publish → distribute-prep), each ending in its state tag.
- **A human gate after every content stage the human must see.** The gate
  exits: approve (flip the state tag), reject (the shared
  `state:rework` flow — rework the same stage, or re-plan back to an
  earlier stage), small-direct-fix-in-session (allowed or not, per
  gate), cancel.
- **Side states attached to stages**: `state:blocked` (waiting on another
  task or an external condition), `state:failed` (setup or tooling
  failure; re-check the condition; the human unblocks it),
  `state:rework` (human rejection at a gate).
- **The shared state set is the base**; the domain's stage states are
  added in lifecycle order. A stage is written on the task as a state
  tag — `genesis tasks tags <uid> --state <stage>` (the bare state
  name; the CLI writes `state:<stage>`).
- **Cross-repo work, if the work spans repositories (as SE does):** one
  task, multiple workstreams, each with its own branch, PR, and gate
  line; the landing order is contract-first; deployment is a named human
  step in the landing order, never a stage; the task completes when the
  last workstream is merged and the deploy step is confirmed.
- **Stages that depend on human-authored tooling or credential docs (as
  CC does):** a setup guide gates the stage; a missing or failing guide
  is `state:failed`; the pipeline follows the guide exactly and never
  improvises around it.
- **What happened to an item is an activity event**, not a line in the
  description: `genesis tasks append-event <uid> --text "<line>"`, read
  back with `genesis tasks events <uid>`.

## What not to do

- Do not assume the user knows the lifecycle up front; the process exists
  so the design is built, not extracted.
- Do not change the confirmed state set in the details step; go back to
  the state-machine step.
- Do not install before the full draft is approved, and do not skip the
  smoke check after.
- Do not re-derive the shared protocol's mechanics into the generated
  skill, and do not invent side-state or gate semantics the protocol does
  not define. If the design needs a mechanism the protocol lacks, raise
  it with the user as a design decision; do not bake it in.
- Do not create a genesis project without the user's assent.
